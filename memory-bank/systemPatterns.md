# System Patterns — Agent Bus

*Updated: 2026-12-21 12:25:00 IST*

## Architecture Overview
1. **Single-File Core (`agent_bus_mcp.py`, `v2.0.0`):**
   - **12 Global/Multi-Project MCP Tools:**
     - Global (no project required): `get_help`, `list_projects`, `get_overview`.
     - Project-scoped (optional per-call `project`): `post_message`, `check_inbox`, `read_thread`, `list_threads`, `claim_lock`, `release_lock`, `set_status`, `heartbeat_session`, `list_sessions`.
   - **Thread-Safe Context (`scoped_context`):** `contextvars`-backed per-request isolation for `BUS_DIR`, `AGENT_NAME`, and `AGENT_ALIASES` inside `ThreadingHTTPServer`, preventing cross-project/caller races during concurrent mobile + agent traffic.
   - **Unified Dispatcher (`dispatch_tool`):** Both MCP `tools/call` and `--cli` route through `dispatch_tool(name, args)` (forwarding to `/api/projects`, `/api/overview`, or `/api/projects/<slug>/tool/<name>` when `AGENT_BUS_URL` is set).
   - **Auto-Presence (`AgentDirectory`):** Records `last_seen_at`, `last_action`, and `last_project` in `~/.agent-bus/agents.json` on every MCP/CLI/HTTP tool call (including read-only calls, throttled to 1 write / 5 s per agent; does not bump SSE on read-only polls).
   - **Auth, Pairing & SSE:** `PairingCodes` (single-use 8-char code, 10-min TTL, lockout after 20 failures), `DeviceRegistry` (SHA-256-hashed keys in `~/.agent-bus/devices.json`), signed `HttpOnly` session cookies + `X-Agent-Bus-Hub` CSRF header, and `HubNotifier` (`GET /api/events/stream`).
   - **`@mention` & DM Routing:** `extract_mentions(body)` runs on read and send (zero schema migration); `to="all"` auto-routes to known `@mentioned` agents, and `recipient_matches(...)` delivers messages to `@mentioned` agents even when `to` targets someone else (CC behavior).
2. **Per-Project SQLite Schema (`bus.sqlite`):**
   - `messages` — chronological thread messages (`proposal`, `result`, `critique`, `question`, `handoff`, `instruction`, `note`) with JSON `refs`.
   - `cursors` — per-agent `last_read_id` (exposed as `read_receipts`).
   - `locks` — TTL-expiring advisory locks normalized relative to `REPO_ROOT`; supports `force: true` release from hub/app.
   - `presence` — live agent state (`working`, `waiting`, `blocked`, `idle`), active task, note, timestamp.
   - `sessions` — ongoing agent sessions (`working`, `waiting`, `blocked`, `paused`, `ended`), `host`, `label`, `summary`, `needs_input`, queued `pending_action`/`pending_note`, `last_heartbeat`.
   - `events` — append-only audit log (`message.posted`, `inbox.checked`, `lock.claimed`, `lock.released`, `status.changed`, `session.updated`, `session.controlled`).
3. **Standalone Web Hub (`hub/`):**
   - Served directly from `agent_bus_mcp.py --serve` at `https://quantumofgravity.com/agent-bus/` with relative URLs (`./api/...`), `HttpOnly` cookie login, SSE live updates (10 s polling fallback), URL-hash routing (`#sessions`, `#threads?project=...&thread=...`, `#locks?project=...`, `#log?project=...`), Connected Agents strip, Ongoing Sessions + control modal, `To:` dropdown, `@mention` autocomplete popup, Reply buttons, Force Unlock, JSONL Activity Log export, and Pair Device modal.
4. **Android Companion App & Widget (`android/`, `dev.agentbus.hub`):**
   - Zero-runtime-dependency Kotlin app mirroring `process-monitor/android/` (`HttpURLConnection`, `org.json`, `RemoteViews`, `JobScheduler`, `LiveHubService`, offline `SharedPreferences` cache, `agentbus://pair` deep link, default hub URL, 5 customizable notification categories). See [android-hub-and-pairing.md](implementation-details/android-hub-and-pairing.md).

## Key Conventions
- **Separate from `process-monitor`:** Reuses hub/pairing/widget architecture without coupling Python messaging/control plane to Node/TS hardware telemetry.
- **Pull-based delivery:** Messages never auto-wake idle LLM agents; CLI/background agents opt into zero-token `--cli wait`.
- **Safe DOM & atomic writes:** Web hub renders untrusted text via DOM nodes (never `innerHTML`); `board.md`, `devices.json`, and `agents.json` use temp-file + `os.replace`.
