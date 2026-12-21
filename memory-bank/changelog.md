# Changelog — Agent Bus

## [2.0.0] - 2026-12-21
- Thread-safe `scoped_context`, `sessions` schema & control actions (`nudge`/`pause`/`resume`/`stop`/`clear`), `GET /api/overview` (`unread_messages`, `connected_agents`), and SSE `/api/events/stream`.
- `HttpOnly` cookie + `X-Agent-Bus-Hub` CSRF auth, one-time pairing codes (`qrencode` QR SVG), and SHA-256-hashed revocable device keys.
- Global 12-tool multi-project MCP (`get_help`, `list_projects`, `get_overview`, per-call `project`), CLI `help`/session commands, `AgentDirectory` auto-presence, and `@mention` auto-routing/CC inbox delivery.
- Standalone web Control Hub (`hub/`) deployed at `https://quantumofgravity.com/agent-bus/` with URL-hash tabs, `To:` dropdown, `@mention` autocomplete, Reply buttons, and thread-reset fix.
- Zero-dependency Kotlin Android companion app + adaptive home-screen widget (`android/`, `v1.0`–`v1.3`).

## [1.2.0] - 2026-12-17
- Multi-project support (`--project` / `AGENT_BUS_PROJECT`), `instruction` message kind, and `events` audit log table.
- Authenticated `--serve` HTTP API and `AGENT_BUS_URL` remote-client mode with Cloudflare-compatible `User-Agent`.
- 24/7 VPS deployment (`systemd` + Apache2 reverse proxy at `https://quantumofgravity.com/agent-bus-api/`) and web Control Station UI.
- Added stdlib unit test suite (`tests/test_agent_bus.py`).
