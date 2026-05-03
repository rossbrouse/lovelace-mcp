"""
lovelace-mcp — FastMCP server for Home Assistant entity & device discovery.

Designed for the Lovelace YAML editing workflow:
    "Fix the entities for my X2D printer in this dashboard page."
    -> Claude calls search_device("X2D")
    -> gets device + every entity (entity_id, friendly_name, state, unit, device_class)
    -> updates the YAML in one pass.

Uses HA REST API for states, WebSocket API for the device/entity/area registries
(which aren't exposed via REST). Streamable HTTP transport, API-key middleware.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import httpx
import uvicorn
import websockets
from fastmcp import FastMCP
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ha_url: str = "http://homeassistant.local:8123"
    ha_token: str                      # HA long-lived access token
    api_key: str                       # incoming MCP auth
    host: str = "0.0.0.0"
    port: int = 8765
    request_timeout: float = 10.0


settings = Settings()


# ---------------------------------------------------------------------------
# HA REST client
# ---------------------------------------------------------------------------

def _rest_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.ha_token}",
        "Content-Type": "application/json",
    }


async def ha_get_states() -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=settings.request_timeout) as c:
        r = await c.get(f"{settings.ha_url}/api/states", headers=_rest_headers())
        r.raise_for_status()
        return r.json()


async def ha_get_state(entity_id: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=settings.request_timeout) as c:
        r = await c.get(
            f"{settings.ha_url}/api/states/{entity_id}",
            headers=_rest_headers(),
        )
        r.raise_for_status()
        return r.json()


# ---------------------------------------------------------------------------
# HA WebSocket client (registries only — REST doesn't expose them)
# ---------------------------------------------------------------------------

async def ha_ws_command(command_type: str) -> Any:
    """Connect, authenticate, send one registry command, return result."""
    ws_url = settings.ha_url.replace("https://", "wss://").replace("http://", "ws://")
    ws_url = f"{ws_url}/api/websocket"

    async with websockets.connect(ws_url) as ws:
        await ws.recv()  # auth_required
        await ws.send(json.dumps({"type": "auth", "access_token": settings.ha_token}))
        auth_resp = json.loads(await ws.recv())
        if auth_resp.get("type") != "auth_ok":
            raise RuntimeError(f"HA WS auth failed: {auth_resp}")
        await ws.send(json.dumps({"id": 1, "type": command_type}))
        while True:
            msg = json.loads(await ws.recv())
            if msg.get("id") == 1 and msg.get("type") == "result":
                if not msg.get("success"):
                    raise RuntimeError(f"HA WS command failed: {msg}")
                return msg.get("result", [])


async def ha_devices() -> list[dict[str, Any]]:
    return await ha_ws_command("config/device_registry/list")


async def ha_entity_registry() -> list[dict[str, Any]]:
    return await ha_ws_command("config/entity_registry/list")


async def ha_areas() -> list[dict[str, Any]]:
    return await ha_ws_command("config/area_registry/list")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _matches(text: Optional[str], query: str) -> bool:
    return query.lower() in (text or "").lower()


def _enrich_entity(
    er_entry: dict[str, Any],
    state: dict[str, Any],
) -> dict[str, Any]:
    attrs = state.get("attributes", {}) if state else {}
    return {
        "entity_id": er_entry["entity_id"],
        "friendly_name": er_entry.get("name") or attrs.get("friendly_name"),
        "original_name": er_entry.get("original_name"),
        "state": state.get("state") if state else None,
        "unit_of_measurement": attrs.get("unit_of_measurement"),
        "device_class": attrs.get("device_class"),
        "icon": er_entry.get("icon") or attrs.get("icon"),
        "disabled": er_entry.get("disabled_by") is not None,
        "hidden": er_entry.get("hidden_by") is not None,
        "platform": er_entry.get("platform"),
    }


# ---------------------------------------------------------------------------
# FastMCP server + tools
# ---------------------------------------------------------------------------

mcp = FastMCP("lovelace-mcp")


@mcp.tool()
async def search_device(query: str) -> dict[str, Any]:
    """
    Find a device by name and return ALL of its entities with live state.

    Primary tool for the Lovelace-edit workflow. Given a query like "X2D",
    "Bambu", or "Living Room TV", returns matched device(s) plus every entity
    associated with each, ready to drop into a dashboard YAML.

    Match is fuzzy across: name, name_by_user, manufacturer, model.
    """
    devices = await ha_devices()
    matched = [
        d for d in devices
        if any(
            _matches(d.get(field), query)
            for field in ("name", "name_by_user", "manufacturer", "model")
        )
    ]
    if not matched:
        return {
            "matched_devices": [],
            "hint": f"No device matched '{query}'. Try search_entities() with a substring.",
        }

    entity_reg = await ha_entity_registry()
    states_by_id = {s["entity_id"]: s for s in await ha_get_states()}

    result = []
    for device in matched:
        device_id = device["id"]
        entities = [
            _enrich_entity(er, states_by_id.get(er["entity_id"], {}))
            for er in entity_reg
            if er.get("device_id") == device_id
        ]
        result.append({
            "device_id": device_id,
            "name": device.get("name_by_user") or device.get("name"),
            "manufacturer": device.get("manufacturer"),
            "model": device.get("model"),
            "area_id": device.get("area_id"),
            "entity_count": len(entities),
            "entities": sorted(entities, key=lambda e: e["entity_id"]),
        })
    return {"matched_devices": result}


@mcp.tool()
async def search_entities(
    query: str,
    domain: Optional[str] = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """
    Substring search across all entities. Matches entity_id and friendly_name.

    Use when the device-registry approach won't work (e.g. helpers, template
    sensors, or integrations that don't register a device). For physical
    devices, prefer search_device().
    """
    states = await ha_get_states()
    out: list[dict[str, Any]] = []
    for s in states:
        eid = s["entity_id"]
        if domain and not eid.startswith(f"{domain}."):
            continue
        attrs = s.get("attributes", {})
        fname = attrs.get("friendly_name", "")
        if _matches(eid, query) or _matches(fname, query):
            out.append({
                "entity_id": eid,
                "friendly_name": fname,
                "state": s.get("state"),
                "unit_of_measurement": attrs.get("unit_of_measurement"),
                "device_class": attrs.get("device_class"),
            })
            if len(out) >= limit:
                break
    return out


@mcp.tool()
async def get_entity(entity_id: str) -> dict[str, Any]:
    """Get full state + all attributes for a single entity."""
    return await ha_get_state(entity_id)


@mcp.tool()
async def list_areas() -> list[dict[str, Any]]:
    """List all areas (rooms) in Home Assistant."""
    areas = await ha_areas()
    return [
        {"area_id": a["area_id"], "name": a["name"], "icon": a.get("icon")}
        for a in areas
    ]


@mcp.tool()
async def entities_in_area(area_query: str) -> dict[str, Any]:
    """
    Find an area by name and return every entity assigned to it,
    either directly or via a device that belongs to that area.
    """
    areas = await ha_areas()
    matched_area = next(
        (a for a in areas if _matches(a.get("name"), area_query)),
        None,
    )
    if not matched_area:
        return {"error": f"No area matched '{area_query}'"}

    area_id = matched_area["area_id"]
    devices = await ha_devices()
    device_ids_in_area = {d["id"] for d in devices if d.get("area_id") == area_id}

    entity_reg = await ha_entity_registry()
    states_by_id = {s["entity_id"]: s for s in await ha_get_states()}

    entities = [
        _enrich_entity(er, states_by_id.get(er["entity_id"], {}))
        for er in entity_reg
        if er.get("area_id") == area_id or er.get("device_id") in device_ids_in_area
    ]
    return {
        "area": matched_area["name"],
        "area_id": area_id,
        "entity_count": len(entities),
        "entities": sorted(entities, key=lambda e: e["entity_id"]),
    }


@mcp.tool()
async def list_devices(query: Optional[str] = None) -> list[dict[str, Any]]:
    """
    List all devices, optionally filtered by a substring match on
    name/manufacturer/model. Useful for discovery.
    """
    devices = await ha_devices()
    if query:
        devices = [
            d for d in devices
            if any(
                _matches(d.get(f), query)
                for f in ("name", "name_by_user", "manufacturer", "model")
            )
        ]
    return [
        {
            "device_id": d["id"],
            "name": d.get("name_by_user") or d.get("name"),
            "manufacturer": d.get("manufacturer"),
            "model": d.get("model"),
            "area_id": d.get("area_id"),
        }
        for d in devices
    ]


# ---------------------------------------------------------------------------
# API key middleware
# ---------------------------------------------------------------------------

class ApiKeyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path in ("/health", "/healthz"):
            return await call_next(request)

        provided = (
            request.headers.get("x-api-key")
            or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        )
        if provided != settings.api_key:
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    app = mcp.http_app()
    app.add_middleware(ApiKeyMiddleware)
    uvicorn.run(app, host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
