# Tech Context — Agent Bus

*Initialized: 2026-12-17 12:19:00 IST*

## Stack & Runtime
- **Language:** Python 3 stdlib only (`sqlite3`, `http.server`, `urllib.request`, `json`, `argparse`, `hmac`, `secrets`, `subprocess`, `pathlib`). Zero third-party packages.
- **Local Python (MacBook):** `/Users/deepak/miniconda3/bin/python3` (Python 3.13.11).
- **VPS Python (`cloudy@<vps-host>`):** `/usr/bin/python3` (Python 3.12.3).
- **Storage:** SQLite in WAL mode (`bus.sqlite`) + atomic human-readable Markdown mirror (`board.md`) under `~/.agent-bus/<project>/` (kept outside cloud-synced folders).
- **Protocol:** MCP stdio JSON-RPC 2.0 (`2024-11-05` through `2025-11-25`).

## Production Deployment (VPS)
- **Host:** `<vps-host>` (`quantumofgravity.com`), deployed as user `cloudy`.
- **Service:** `systemd` unit `deploy/agent-bus.service` → `/etc/systemd/system/agent-bus.service` running `agent_bus_mcp.py --serve --host 127.0.0.1 --port 8765`.
- **Reverse Proxy:** Apache2 (`/etc/apache2/sites-available/quantumofgravity.com.conf`) proxying `https://quantumofgravity.com/agent-bus-api/` → `http://127.0.0.1:8765/`.
- **Auth:** Bearer token stored with `0600` permissions in `~/.agent-bus/auth.json` (on both VPS and MacBook); clients also honor `AGENT_BUS_TOKEN`.
- **Cloudflare Note:** `quantumofgravity.com` is proxied through Cloudflare, which blocks Python's default `Python-urllib` `User-Agent` (HTTP 403 / 1010); `agent_bus_mcp.py` sets an explicit `User-Agent` header on remote HTTP calls.

## Key Environment Variables
- `AGENT_NAME` — Caller identity (`neon`, `claude`, `dot`, `deepak`).
- `AGENT_ALIASES` — Comma-separated aliases (e.g., `antigravity` for `neon`).
- `AGENT_BUS_URL` — When set (e.g., `https://quantumofgravity.com/agent-bus-api`), MCP and CLI forward all 7 tools over HTTPS instead of opening local SQLite.
- `AGENT_BUS_TOKEN` — Bearer token for remote mode (falls back to `~/.agent-bus/auth.json`).
- `AGENT_BUS_PROJECT` — Project slug (default `default`; e.g., `thermal-intertwiners`).
- `AGENT_BUS_BASE_DIR` — Root directory for project buses (default `~/.agent-bus`).
- `AGENT_BUS_DIR` — Explicit override for a single project's local directory.
- `AGENT_BUS_NOTIFY` — `"1"` to enable macOS notifications (default `"0"`).

## Testing
```bash
/Users/deepak/miniconda3/bin/python3 -m unittest discover -s tests -v
```
