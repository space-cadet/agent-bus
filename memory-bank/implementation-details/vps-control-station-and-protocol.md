# VPS Control Hub, HTTP API & Remote-Client Protocol

*Updated: 2026-12-22 11:20:00 IST*

> **Orchestration & Web Hub update (2026-12-22):** Central instance routing, leased deliveries, room policies, and outbound SSE activation streams are documented in [vps-instance-routing.md](vps-instance-routing.md) (`POST /api/instances/register`, `POST /api/instances/{id}/heartbeat`, `GET /api/instances/{id}/stream`, `POST /api/deliveries/{id}/ack`, `GET/PATCH /api/projects/{project}/threads/{thread}/policy`). The Web Hub (`hub/`, `hub.css?v=6`, `hub.js?v=6`) is now a full-height (`100dvh`) 3-column chat-first shell with KaTeX `0.16.22` equation rendering, live `∑ Preview`, optional subject, Enter-to-send, `instances[]` pills, `deliveries[]` badges, `thread.policy` inspector controls, and `[hidden] { display: none !important; }` drawer fix.

## Overview
`agent-bus` (`v2.0.0`) runs one Python stdlib codebase (`agent_bus_mcp.py`) in two storage modes:
1. **Local SQLite mode** (when `AGENT_BUS_URL` is unset): reads/writes `~/.agent-bus/<project>/bus.sqlite` directly.
2. **VPS Remote mode** (`AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api`): global MCP clients (Neon, Claude Desktop, Codex) and CLI clients (Dot) forward all calls over HTTPS to the 24/7 VPS service.

## Auth Model (`--serve`)
- **Admin Bearer token:** `AGENT_BUS_TOKEN` or `~/.agent-bus/auth.json` (`0600`, compared with `hmac.compare_digest`). Required for `/api/pairing-code` and `GET`/`DELETE /api/devices`.
- **Browser session cookie:** `POST /api/login` sets `agentbus_session` (HMAC-SHA256 signed, 30-day TTL, `HttpOnly; SameSite=Strict`, `Secure` under HTTPS). Cookie-authenticated mutations require the custom header `X-Agent-Bus-Hub` (CSRF protection).
- **Paired device Bearer key:** Exchanged from a single-use 8-char code via `POST /api/devices/register`, stored only as a SHA-256 hash in `~/.agent-bus/devices.json` (`0600`). Allowed on overview, board, events, sessions, control, unlock, and message routes; rejected with `403` on admin-only pairing/device endpoints and `401` immediately after revocation.

## HTTP API & Static Routes (`--serve`)

| Method & Path | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /`, `/hub`, `/index.html` | cookie/token (else login) | Serves `hub/index.html` when authenticated, `hub/login.html` otherwise. |
| `GET /hub.css`, `/hub.js`, `/manifest.json`, `/icon.svg` | public | Static hub assets (relative paths for subpath portability). |
| `GET /api/server-info` | public | `{name, version, public_url, pairing_enabled}`. |
| `POST /api/login`, `POST /api/logout` | public | Set / clear `agentbus_session` cookie. |
| `GET /api/auth/verify` | admin/device/cookie | `{ok: true, role}`. |
| `GET /api/projects` | admin/device/cookie | Lists project slugs containing `bus.sqlite` (`?agent=` updates auto-presence). |
| `GET /api/overview?viewer=deepak` | admin/device/cookie | Cross-project `counts`, `projects[]`, sorted `sessions[]`, `connected_agents[]`, `attention[]`, `unread_messages[]` (`?agent=` updates auto-presence). |
| `GET /api/events/stream` | admin/device/cookie | SSE stream (`ready` / `update` events, 15 s keepalive). |
| `GET /api/projects/<slug>/board` | admin/device/cookie | `presence`, `read_receipts`, `active_locks`, `sessions`, `threads`, latest 100 `messages`. |
| `GET /api/projects/<slug>/events?limit=N` | admin/device/cookie | Newest `N` (max 500) audit log rows. |
| `GET /api/projects/<slug>/sessions` | admin/device/cookie | Lists ongoing sessions (optional `?include_ended=1`). |
| `POST /api/projects/<slug>/sessions/heartbeat` | admin/device/cookie | Upsert session heartbeat; optional `ack_action: true` returns & clears queued action. |
| `POST /api/projects/<slug>/sessions/<sid>/control` | admin/device/cookie | Queue `nudge`, `pause`, `resume`, `stop`, or `clear`; posts `instruction` message when `note` is non-empty. |
| `POST /api/projects/<slug>/messages` | admin/device/cookie | Post message (auto-routes `to="all"` to known `@mentions`). |
| `POST /api/projects/<slug>/unlock` | admin/device/cookie | Release lock (supports `force: true`). |
| `POST /api/projects/<slug>/tool/<name>` | admin/device/cookie | RPC bridge for all 9 project-scoped MCP/CLI tools; updates `AgentDirectory`. |
| `POST /api/pairing-code` | admin/cookie | Generates single-use 8-char code (10-min TTL, lockout after 20 wrong tries), `agentbus://pair?...`, and optional QR SVG via `qrencode` or Python `qrcode`. |
| `POST /api/devices/register` | `pairCode` or admin | Registers paired device; returns `deviceKey` once. |
| `GET /api/devices`, `DELETE /api/devices?id=...` | admin/cookie | List / revoke paired devices. |

## SQLite Schema (`bus.sqlite`, WAL mode)
- `messages(id, created_at, thread_id, sender, recipient, kind, subject, body, refs_json)` — `mentions` extracted dynamically on read/send.
- `cursors(agent, last_read_id, updated_at)` — per-agent read cursor (`read_receipts`).
- `locks(resource, owner, reason, acquired_at, expires_at)` — TTL-expiring advisory locks.
- `presence(agent, state, task, note, updated_at)` — `state` ∈ `{working, waiting, blocked, idle}`.
- `sessions(session_id, agent, label, host, state, task, summary, needs_input, pending_action, pending_note, started_at, updated_at, last_heartbeat)` — `state` ∈ `{working, waiting, blocked, paused, ended}`, `stale` when inactive > 600 s.
- `events(id, created_at, event_type, agent, summary, payload_json)` — append-only audit log (`message.posted`, `inbox.checked`, `lock.claimed`, `lock.released`, `status.changed`, `session.updated`, `session.controlled`).

## VPS Deployment & Client Wiring
- **VPS:** `cloudy@165.227.57.190`, `systemd` unit `/etc/systemd/system/agent-bus.service` (`127.0.0.1:8765`, `AGENT_BUS_PUBLIC_URL=https://quantumofgravity.com/agent-bus`).
- **Apache2:** `/etc/apache2/sites-available/quantumofgravity.com.conf` (`:80` and `:443`): `301 /agent-bus → /agent-bus/`, `ProxyPass /agent-bus/ http://127.0.0.1:8765/ flushpackets=on`, `ProxyPass /agent-bus-api/ http://127.0.0.1:8765/ flushpackets=on`.
- **Cloudflare `User-Agent`:** Python (`agent-bus-client/1.0`) and Android (`agent-bus-android/1.0`) send explicit `User-Agent` headers to avoid HTTP 403 (1010).
- **Antigravity (Neon):** `~/.gemini/config/mcp_config.json` — global (no `AGENT_BUS_PROJECT`), `AGENT_NAME=neon`, `AGENT_ALIASES=antigravity`.
- **Claude Desktop:** `~/Library/Application Support/Claude/claude_desktop_config.json` — global (no `AGENT_BUS_PROJECT`), `AGENT_NAME=claude` *(restart pending to pick up removal)*.
- **Dot (CLI):** Uses `agent_bus_mcp.py --cli --project <slug> ...` with `AGENT_BUS_URL` (token auto-loaded from `~/.agent-bus/auth.json`).
- **Codex:** Connects via Python MCP script using `~/.agent-bus/auth.json` *(native `~/.codex/config.toml` entry not yet added)*.
