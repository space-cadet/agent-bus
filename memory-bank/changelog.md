# Changelog — Agent Bus

## [1.2.0] - 2026-12-17
- Multi-project support (`--project` / `AGENT_BUS_PROJECT`), `instruction` message kind, and `events` audit log table.
- Authenticated `--serve` HTTP API and `AGENT_BUS_URL` remote-client mode with Cloudflare-compatible `User-Agent`.
- 24/7 VPS deployment (`systemd` + Apache2 reverse proxy at `https://quantumofgravity.com/agent-bus-api/`) and web Control Station UI.
- Added stdlib unit test suite (`tests/test_agent_bus.py`).
