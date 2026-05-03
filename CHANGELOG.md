# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-05-03

### Added
- Initial release.
- Six read-only tools: `search_device`, `search_entities`, `get_entity`,
  `list_areas`, `entities_in_area`, `list_devices`.
- Streamable HTTP transport via FastMCP 2.x.
- API-key middleware for inbound auth.
- systemd unit, `.env.example`, and full setup documentation in README.
