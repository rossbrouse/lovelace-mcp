# lovelace-mcp

A purpose-built [MCP](https://modelcontextprotocol.io) server for editing Home Assistant Lovelace YAML with Claude.

Point Claude at a dashboard file, name a device — Claude pulls the live entity list and rewrites the YAML in one pass.

## Why this exists

Home Assistant already has several MCP server options. They mostly aim to be full smart-home control surfaces:

- The **official `mcp_server` integration** (HA 2025.2+) is built on the Assist API and only exposes entities marked as voice-assistant-exposed — frustrating when you're trying to enumerate every entity for dashboard work.
- **`voska/hass-mcp`** and **`homeassistant-ai/ha-mcp`** are full-featured: dozens of tools, device control, automation management, YAML editing built in.

`lovelace-mcp` is deliberately narrower:

- **One workflow.** Built for editing Lovelace YAML in VS Code with Claude Code or Claude Desktop. That's it.
- **Read-only by design.** Six discovery tools, no service calls, no state changes. Safe to leave running.
- **Device-registry-first.** The primary tool (`search_device`) walks HA's device registry → entity registry → live state in one call, returning everything needed to fix a dashboard page. No Assist API restrictions.
- **Lean.** Six focused tools instead of dozens of generic ones. Easier for Claude to pick the right tool, easier for you to audit the surface.

If you want full smart-home control, use one of the projects above. If you want a focused tool for the YAML-editing workflow, you're in the right place.

## What it does

Six tools, exposed over Streamable HTTP transport with API-key auth:

| Tool | Purpose |
|------|---------|
| `search_device(query)` | Find a device by name/manufacturer/model and return all its entities with live state. |
| `search_entities(query, domain?)` | Substring search across all entities. For things without a registered device. |
| `get_entity(entity_id)` | Full state and attribute dump for one entity. |
| `list_areas()` | All areas (rooms) in HA. |
| `entities_in_area(area_query)` | All entities assigned to an area, directly or via device. |
| `list_devices(query?)` | List/filter devices. Useful for discovery. |

## Architecture

```
┌────────────────┐                      ┌──────────────────────┐
│ Claude Code    │  HTTPS (API key)     │ /opt/lovelace-mcp    │
│ Claude Desktop ├────────────────────► │ FastMCP, port 8765   │
└────────────────┘                      └──────┬───────────────┘
                                               │
                                               │ REST + WebSocket
                                               │ (Long-lived token)
                                               ▼
                                        ┌──────────────┐
                                        │ Home Assist. │
                                        │ (port 8123)  │
                                        └──────────────┘
```

## Prerequisites

### LXC / server requirements
- Debian 12 or Ubuntu 22.04+ with `python3` (3.10+) and `pip`
- Network reachability to your Home Assistant instance (direct or via reverse proxy)
- Reachability from your client machine, via either Tailscale, a reverse proxy with public DNS, or both

### Home Assistant
- A long-lived access token: **Profile → Security → Long-Lived Access Tokens → Create Token**. Copy it immediately — HA only shows it once.

### Mac requirements (for client integration)
- **Homebrew** — install from <https://brew.sh>
- **Node.js** — `brew install node` (provides `npx`, required for the Claude Desktop bridge)
- **Claude Code CLI** (for VS Code extension integration) — `npm install -g @anthropic-ai/claude-code`

---

## Installation

### Part 1: Server setup

All commands run as `root` on the host (LXC, VM, bare metal — any Debian/Ubuntu install will work).

#### 1. Create the service user and project directory

```bash
useradd --system --home-dir /opt/lovelace-mcp --shell /usr/sbin/nologin lovelace-mcp
mkdir -p /opt/lovelace-mcp
chown -R lovelace-mcp:lovelace-mcp /opt/lovelace-mcp
chmod 755 /opt/lovelace-mcp
```

#### 2. Clone the repo

```bash
cd /opt/lovelace-mcp
git clone https://github.com/YOUR_USERNAME/lovelace-mcp.git .
chown -R lovelace-mcp:lovelace-mcp /opt/lovelace-mcp
```

(Replace `YOUR_USERNAME` with the repo path. If you prefer not to use git on the server, copy `server.py`, `requirements.txt`, and `.env.example` over manually.)

#### 3. Set up the Python virtual environment

If your host has `sudo`, use it. On minimal Proxmox templates without sudo, use `su -s /bin/bash <user>` — the `-s` flag overrides the user's `nologin` shell for this session.

```bash
su -s /bin/bash lovelace-mcp
cd /opt/lovelace-mcp
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
deactivate
exit
```

#### 4. Create the `.env` file

Generate an inbound API key:

```bash
openssl rand -hex 32
```

Copy `.env.example` to `.env` and fill in the values:

```bash
su -s /bin/bash lovelace-mcp
cd /opt/lovelace-mcp
cp .env.example .env
chmod 600 .env
# Now edit .env with your values:
#   HA_URL, HA_TOKEN, API_KEY
exit
```

> **Note on `HA_URL`:** Both direct (`http://homeassistant.local:8123`) and reverse-proxied (`https://homeassistant.your.domain`) URLs work. The MCP server makes both REST and WebSocket calls, so if you go through a reverse proxy, ensure it handles WebSocket upgrades on `/api/websocket` — most modern proxies (HAProxy, nginx, Caddy, Traefik) do this correctly with default configs. If you hit `Errno 113 Connect call failed` errors in the journal, try a direct URL to bypass the proxy and isolate the issue.

Verify HA is reachable from the host:

```bash
# Direct connection
nc -zv YOUR_HA_INTERNAL_IP 8123

# Or via your reverse proxy
curl -sI https://homeassistant.your.domain
```

#### 5. Manual smoke test

```bash
su -s /bin/bash lovelace-mcp
cd /opt/lovelace-mcp
source venv/bin/activate
python server.py
```

You should see:

```
INFO:     Started server process [...]
INFO:     Application startup complete.
INFO:     Uvicorn running on http://0.0.0.0:8765
```

In a second SSH session:

```bash
# Should return 401 (no API key)
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -X POST http://localhost:8765/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

# Should return MCP initialize response
curl -s -X POST http://localhost:8765/mcp \
  -H "x-api-key: YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"curl-test","version":"1.0"}}}'
```

`Ctrl+C` to stop, then `deactivate` and `exit`.

#### 6. Install the systemd unit

The repo includes a ready-to-use unit file. Copy it into place:

```bash
cp /opt/lovelace-mcp/lovelace-mcp.service /etc/systemd/system/
systemd-analyze verify /etc/systemd/system/lovelace-mcp.service
systemctl daemon-reload
```

#### 7. Enable and start

```bash
systemctl enable lovelace-mcp
systemctl start lovelace-mcp
systemctl status lovelace-mcp
journalctl -u lovelace-mcp -f
```

The service should be `Active: active (running)`.

### Part 2: Network access

Two reasonable options:

**Option A — Tailscale-only (simplest, recommended for personal use)**

If your client machine is on the same tailnet as the server, no further work needed. Use the host's tailnet hostname for client config:

```
http://your-host.your-tailnet.ts.net:8765/mcp
```

The API key remains the only authentication layer, but exposure is limited to your tailnet.

**Option B — Public reverse proxy**

If you want the MCP reachable from devices off the tailnet, front it with HAProxy / nginx / Caddy + TLS. Specific notes for Streamable HTTP transport:

- `timeout tunnel` set high (3600s+) for SSE streams
- HTTP/1.1 backend with the `Host` header preserved
- For HAProxy specifically: `option http-no-delay`

Resulting URL: `https://lovelace-mcp.your.domain/mcp`

Consider Cloudflare Access, Authelia, or similar IdP gating in front of this for defense in depth.

---

## Client setup

### Claude Code (CLI and VS Code extension)

The `claude` CLI and the VS Code Claude Code extension share the same config file (`~/.claude.json` on macOS). The CLI is the canonical way to add MCP servers; the extension reads the same config on startup.

```bash
brew install node                          # if not already
npm install -g @anthropic-ai/claude-code
claude --version                            # verify
```

Add the server at **user scope** (critical — without `-s user`, the server is only visible from the current working directory):

```bash
claude mcp add lovelace --transport http https://lovelace-mcp.your.domain/mcp \
  --header "x-api-key: YOUR_API_KEY" \
  -s user
```

Verify:

```bash
claude mcp list
```

You should see:

```
lovelace: https://lovelace-mcp.your.domain/mcp (HTTP) - ✓ Connected
```

In VS Code, after any CLI changes to MCP config, reload the window: `Cmd+Shift+P` → **Developer: Reload Window**.

Then in the Claude Code chat panel, ask:

> "Use the lovelace server to list all areas in my home assistant."

Watch `journalctl -u lovelace-mcp -f` on the server to confirm requests arrive.

### Claude Desktop

Claude Desktop's `claude_desktop_config.json` doesn't natively support remote HTTP MCP servers — only stdio commands. To bridge a remote HTTP MCP, use [`mcp-remote`](https://www.npmjs.com/package/mcp-remote), a small Node-based proxy that Claude Desktop launches as a subprocess.

Open the config via **Settings → Developer → Edit Config**, or directly at:

```
~/Library/Application Support/Claude/claude_desktop_config.json
```

Add the server (merge with any existing config — don't replace the whole file):

```json
{
  "mcpServers": {
    "lovelace": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-remote",
        "https://lovelace-mcp.your.domain/mcp",
        "--header",
        "x-api-key:${LOVELACE_MCP_KEY}"
      ],
      "env": {
        "LOVELACE_MCP_KEY": "YOUR_API_KEY"
      }
    }
  }
}
```

**Important details:**

- `-y` auto-confirms the `npx` install of `mcp-remote` on first run. Without it, the subprocess hangs.
- **No space after the colon** in `x-api-key:${LOVELACE_MCP_KEY}`. `mcp-remote` tokenizes header args by space.
- The env-var indirection is intentional. Putting the API key directly in the `--header` argument can fail because of how Claude Desktop tokenizes args.
- **PATH issue on macOS.** Claude Desktop launches subprocesses with a minimal PATH that may not include Homebrew's `/opt/homebrew/bin` (Apple Silicon) or `/usr/local/bin` (Intel). If `npx` isn't found, use the absolute path: `"command": "/opt/homebrew/bin/npx"` (find yours with `which npx`).

**Fully quit Claude Desktop** (Cmd+Q, or right-click dock → Quit; closing the window doesn't quit) and reopen. The first invocation triggers `mcp-remote` to install (10–30 seconds). After that, the tool indicator at the bottom of the chat input should show the `lovelace` tools.

---

## Troubleshooting

### `OSError: [Errno 113] Connect call failed` in the journal

The server can't reach Home Assistant at the URL in `.env`. Verify connectivity:

```bash
# Direct
nc -zv YOUR_HA_INTERNAL_IP 8123

# Or via reverse proxy
curl -sI https://homeassistant.your.domain
```

If you're going through a reverse proxy, try a direct URL to the HA host's native port to isolate whether the proxy is the issue. Most modern proxies handle WebSocket upgrades on `/api/websocket` correctly, but a misconfigured one will pass REST through fine while breaking the registry calls.

### Claude Code says the MCP server doesn't exist

Almost always a scope issue. Check the indentation in `~/.claude.json`:

```bash
grep -B 2 -A 6 lovelace ~/.claude.json
```

If the entry is indented 8+ spaces (nested under `projects.<some-path>`), it's at local scope. Re-add with `-s user`:

```bash
claude mcp remove lovelace
claude mcp add lovelace --transport http https://lovelace-mcp.your.domain/mcp \
  --header "x-api-key: YOUR_API_KEY" -s user
```

Then reload the VS Code window.

### Claude Desktop shows the tool list but tools fail

Likely the npx PATH issue. Check Claude Desktop's MCP logs:

```bash
ls ~/Library/Logs/Claude/
cat ~/Library/Logs/Claude/mcp-server-lovelace.log
```

If you see "command not found", switch the config to use the absolute path of `npx`.

### `AttributeError: 'FastMCP' object has no attribute 'streamable_http_app'`

You're on an older copy of `server.py` from before the FastMCP 2.x API rename. The current code uses `mcp.http_app()`. Pull the latest from this repo or fix manually.

### MCP server is connected but tool calls do nothing

Run `claude mcp list` from the same shell to confirm `✓ Connected`. Then in Claude, be explicit about which server to use, e.g. *"Use the lovelace server to list all areas"* rather than relying on Claude to pick the right tool. Tail the journal at the same time to confirm requests arrive.

---

## Maintenance

### View logs

```bash
journalctl -u lovelace-mcp -f
```

### Restart after config changes

```bash
systemctl restart lovelace-mcp
```

### Update Python dependencies

```bash
su -s /bin/bash lovelace-mcp
cd /opt/lovelace-mcp
source venv/bin/activate
pip install --upgrade -r requirements.txt
deactivate
exit
systemctl restart lovelace-mcp
```

### Update from the repo

```bash
su -s /bin/bash lovelace-mcp
cd /opt/lovelace-mcp
git pull
exit
systemctl restart lovelace-mcp
```

### Rotate the API key

1. Generate a new key: `openssl rand -hex 32`
2. Update `API_KEY` in `/opt/lovelace-mcp/.env`
3. `systemctl restart lovelace-mcp`
4. Update Claude Code: `claude mcp remove lovelace && claude mcp add lovelace ... -s user`
5. Update Claude Desktop config and fully quit / reopen the app

### Rotate the HA long-lived token

1. Create a new token in HA (**Profile → Security → Long-Lived Access Tokens**)
2. Update `HA_TOKEN` in `/opt/lovelace-mcp/.env`
3. `systemctl restart lovelace-mcp`
4. Revoke the old token in HA

---

## Security notes

- The MCP server is **read-only by design** — none of the tools call HA services or modify state. If you ever fork and add write tools (e.g. `call_service`), reconsider the auth model and consider IdP-gating any public endpoint.
- API key + HTTPS is the minimum bar. For internet-exposed deployments, consider Cloudflare Access, mTLS, or restricting source IPs at the proxy.
- The HA long-lived token grants full HA API access if compromised. Treat it like a root credential — store only in `/opt/lovelace-mcp/.env` (mode 600) and rotate if it ever leaks.

---

## License

MIT — see [LICENSE](LICENSE).
