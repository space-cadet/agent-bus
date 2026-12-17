# VPS Control Station, HTTP API & Remote-Client Protocol

*Created: 2026-12-17 12:25:30 IST*

## Overview
`agent-bus` supports two storage modes with a single codebase (`agent_bus_mcp.py`):
1. **Local SQLite mode** (default when `AGENT_BUS_URL` is unset): reads/writes `~/.agent-bus/<project>/bus.sqlite` directly.
2. **VPS Remote mode** (`AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api`): local MCP servers (Neon, Claude Desktop) and CLI clients (Dot) forward all 7 tools over HTTPS to the 24/7 VPS service, which owns the single authoritative SQLite WAL database per project.

## HTTP API Contract (`--serve`)
All `/api/*` endpoints require `Authorization: Bearer <token>` (compared via `hmac.compare_digest` against `AGENT_BUS_TOKEN` or `~/.agent-bus/auth.json`).

| Method & Path | Purpose |
| :--- | :--- |
| `GET /api/auth/verify` | Token verification (`{"ok": true}` or `401`). |
| `GET /api/projects` | Lists all project slugs under `AGENT_BUS_BASE_DIR` containing `bus.sqlite`. |
| `GET /api/projects/<slug>/board` | Returns `presence`, `read_receipts`, `active_locks`, `threads`, and latest 100 `messages`. |
| `GET /api/projects/<slug>/events?limit=N` | Returns newest `N` (max 500) rows from the append-only `events` audit log. |
| `POST /api/projects/<slug>/messages` | Posts a message from the Control Station (default `agent: "deepak"`). |
| `POST /api/projects/<slug>/unlock` | Releases a lock (supports `force: true` to clear another agent's stuck lock). |
| `POST /api/projects/<slug>/tool/<name>` | Generic RPC bridge for all 7 MCP/CLI tools; accepts `{"agent", "aliases", "args"}`. |

## SQLite Schema (`bus.sqlite`, WAL mode)
- `messages(id, created_at, thread_id, sender, recipient, kind, subject, body, refs_json)` — `kind` ∈ `{proposal, result, critique, question, handoff, instruction, note}`.
- `cursors(agent, last_read_id, updated_at)` — per-agent read cursor, exposed as `read_receipts`.
- `locks(resource, owner, reason, acquired_at, expires_at)` — TTL-expiring advisory locks.
- `presence(agent, state, task, note, updated_at)` — `state` ∈ `{working, waiting, blocked, idle}`.
- `events(id, created_at, event_type, agent, summary, payload_json)` — append-only audit log (`message.posted`, `inbox.checked`, `lock.claimed`, `lock.released`, `status.changed`).

## VPS Deployment & Proxy
- **Host:** `<vps-host>` (`cloudy` user, `systemd` unit `/etc/systemd/system/agent-bus.service`, listening on `127.0.0.1:8765`).
- **Apache2 Reverse Proxy:** `/etc/apache2/sites-available/quantumofgravity.com.conf` maps `/agent-bus-api/` → `http://127.0.0.1:8765/` (`ProxyPreserveHost On`, `mod_proxy` + `mod_proxy_http`).
- **Same-Origin Web Control Station:** Hosted at `https://quantumofgravity.com/projects/agent-bus/` (`website` repo), calling `https://quantumofgravity.com/agent-bus-api` over same-origin HTTPS (no CORS issues, no browser Local Network Access prompts).
- **Cloudflare `User-Agent` Constraint:** Cloudflare blocks Python's default `Python-urllib/3.x` header with HTTP 403 (1010); `call_remote_tool()` sets an explicit `User-Agent` header.

## Client Wiring
- **Antigravity (Neon):** `~/.gemini/config/mcp_config.json` (`AGENT_NAME=neon`, `AGENT_ALIASES=antigravity`, `AGENT_BUS_URL`, `AGENT_BUS_PROJECT=thermal-intertwiners`, `AGENT_BUS_TOKEN`).
- **Claude Desktop:** `~/Library/Application Support/Claude/claude_desktop_config.json` (`AGENT_NAME=claude`, same VPS env vars).
- **Dot (CLI):** Uses `/Users/deepak/code/agent-bus/agent_bus_mcp.py --cli --project thermal-intertwiners ...` with `AGENT_BUS_URL` (token auto-loaded from `~/.agent-bus/auth.json`).
