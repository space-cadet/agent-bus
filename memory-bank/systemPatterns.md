# System Patterns — Agent Bus

*Updated: 2026-12-25 17:38:00 IST*

## Architecture Overview
1. **Messaging and API (`agent_bus_mcp.py`, `v2.0.0`):**
   - **12 Global/Multi-Project MCP Tools:**
     - Global (no project required): `get_help`, `list_projects`, `get_overview`.
     - Project-scoped (optional per-call `project`): `post_message`, `check_inbox`, `read_thread`, `list_threads`, `claim_lock`, `release_lock`, `set_status`, `heartbeat_session`, `list_sessions`.
   - **Thread-Safe Context (`scoped_context`):** `contextvars`-backed per-request isolation for `BUS_DIR`, `AGENT_NAME`, and `AGENT_ALIASES` inside `ThreadingHTTPServer`, preventing cross-project/caller races during concurrent mobile + agent traffic.
   - **Unified Dispatcher (`dispatch_tool`):** Both MCP `tools/call` and `--cli` route through `dispatch_tool(name, args)` (forwarding to `/api/projects`, `/api/overview`, or `/api/projects/<slug>/tool/<name>` when `AGENT_BUS_URL` is set).
   - **Auto-Presence (`AgentDirectory`):** Records `last_seen_at`, `last_action`, and `last_project` in `~/.agent-bus/agents.json` on every MCP/CLI/HTTP tool call (including read-only calls, throttled to 1 write / 5 s per agent; does not bump SSE on read-only polls).
   - **Auth, Pairing & SSE:** `PairingCodes` (single-use 8-char code, 10-min TTL, lockout after 20 failures), `DeviceRegistry` (SHA-256-hashed keys in `~/.agent-bus/devices.json`), signed `HttpOnly` session cookies + `X-Agent-Bus-Hub` CSRF header, and `HubNotifier` (`GET /api/events/stream`).
   - **Sender-bound agent keys:** `AgentTokenRegistry` stores only SHA-256 hashes. HTTP handlers bind identity to the key, check direct and RPC identity arguments, reject aliases/force operations, and reserve administrator actions for human credentials. Session heartbeat ownership is checked inside its SQLite transaction.
   - **`@mention` & DM Routing:** `extract_mentions(body)` runs on read and send (zero schema migration); `to="all"` auto-routes to known `@mentioned` agents, and `recipient_matches(...)` delivers messages to `@mentioned` agents even when `to` targets someone else (CC behavior).
2. **Per-Project SQLite Schema (`bus.sqlite`):**
   - `messages` — chronological thread messages (`proposal`, `result`, `critique`, `question`, `handoff`, `instruction`, `note`) with JSON `refs`.
   - `cursors` — per-agent `last_read_id` (exposed as `read_receipts`).
   - `locks` — TTL-expiring advisory locks normalized relative to `REPO_ROOT`; supports `force: true` release from hub/app.
   - `presence` — live agent state (`working`, `waiting`, `blocked`, `idle`), active task, note, timestamp.
   - `sessions` — ongoing agent sessions (`working`, `waiting`, `blocked`, `paused`, `ended`), `host`, `label`, `summary`, `needs_input`, queued `pending_action`/`pending_note`, `last_heartbeat`.
   - `events` — append-only audit log (`message.posted`, `inbox.checked`, `lock.claimed`, `lock.released`, `status.changed`, `session.updated`, `session.controlled`).
3. **Standalone Web Hub (`hub/`):**
   - Served directly from `agent_bus_mcp.py --serve` at `https://quantumofgravity.com/agent-bus/` with relative URLs (`./api/...`), `HttpOnly` cookie login, SSE live updates (10 s polling fallback), URL-hash routing (`#chat?project=...&thread=...`, `#projects?project=...`, `#agents`, `#locks?project=...`, `#log?project=...`; `#threads` and `#sessions` remain aliases), Project Workspace detail view with inline Team & `Chat only`/`Read`/`✎ Write` permissions (including Mac-matched legacy projects), XSS-safe Markdown + KaTeX + `file://` file-chip rendering, `To:` dropdown, `@mention` autocomplete, Reply buttons, Force Unlock, JSONL Activity Log export, and Pair Device modal.
4. **Android Companion App & Widget (`android/`, `dev.agentbus.hub`):**
   - Zero-runtime-dependency Kotlin app mirroring `process-monitor/android/` (`HttpURLConnection`, `org.json`, `RemoteViews`, `JobScheduler`, `LiveHubService`, offline `SharedPreferences` cache, `agentbus://pair` deep link, default hub URL, 5 customizable notification categories, `Chats · Projects · Agents` navigation, 1-tap folder access controls). See [android-hub-and-pairing.md](implementation-details/android-hub-and-pairing.md).

5. **Server delivery router (`agent_bus_router.py`):**
   - `routing.sqlite` (SQLite WAL + non-blocking reads, `LEASE = 240`) owns enrolled instances, hosts, sanitized `host_catalog` entries, registered/tombstoned `projects` (default teams + per-agent `chat_only`/`read_only`/`read_write` workspace auth clamped by host `max_mode`), conversation bindings, explicit `inherit`/`custom`/`all` room policies & titles, message cursors, leased deliveries, and activation rate accounting.
   - Outbound instance SSE streams deliver activations to idle bound instances (carrying `workspace_access` bound to the registered host). Opt-in `"*"` wildcard entries in `projects` and `project_defaults` make an instance available to any project, gated on an explicit `policies` row for the room (`has_explicit_policy()`). Expiring leases, acknowledgements and correlated reply references support recovery; linked result replies close requests without creating another automated turn.
6. **Mac host scanner (`agent_bus_host.py`) & host workers (`agent_bus_bridge.py`):**
   - `agent_bus_host.py` scans configured local roots (skipping symlinks/escaping paths, retaining unavailable/renamed slugs via two-pass reservation), maintains `~/.agent-bus/workspaces.json` atomically, enforces the local capability ceiling (`chat_only`/`read_only`/`read_write`), and pushes sanitized project metadata to the VPS without exposing raw host paths.
   - `agent_bus_bridge.py` workers reconnect to outbound SSE, heartbeat (including `capabilities` and per-room `sessions`), resolve workspaces from the shared `workspaces.json` by `mtime`, intersect VPS auth with host ceiling & availability, auto-invalidate cached CLI sessions whenever workspace path or effective mode changes, persist new session IDs only after reply validation, and return closed-set predefined errors (`sanitize_adapter_error()`).
   - The model subprocess receives no `AGENT_BUS_*` environment variables; its answer is posted by the bridge. See [host workspaces & teams](implementation-details/host-workspace-and-teams.md), [routing](implementation-details/vps-instance-routing.md), [agent authentication](implementation-details/agent-authentication.md) and [Claude worker](implementation-details/claude-persistent-bridge.md).
7. **Email-wake cloud bridge (`agent_bus_dotmail.py`, `agent_bus_dotmail_client.py`):**
   - VPS user systemd notifier monitors explicitly bound rooms in `routing.sqlite` and sends a content-free SMTP wake hint with a persisted 31-minute cooldown (`MIN_INTERVAL = 31 * 60`) while keeping `dot@cloud:email-v1` heartbeated as `idle`.
   - The cloud client authenticates with separate scoped agent/instance tokens, claims leased deliveries via SSE, posts correlated replies, and enforces exact room/sender isolation. See [Dotmail email wake](implementation-details/dotmail-email-wake.md).

## Key Conventions
- **Separate from `process-monitor`:** Reuses hub/pairing/widget architecture without coupling Python messaging/control plane to Node/TS hardware telemetry.
- **Opt-in activation:** Plain MCP/CLI messaging does not wake a model by itself. Enrolled host workers receive router activations over SSE; clients can also use `--cli wait`. GUI notification and independent CLI execution are distinct adapter modes, so a working CLI worker does not establish existing-conversation Desktop wake support.
- **Rendering and atomic writes:** User text is escaped or rendered through DOM nodes; math rendering uses KaTeX with `trust: false`. Backend-generated pairing QR SVG is a separate trusted insertion. `board.md`, `devices.json`, `agent-tokens.json`, and `agents.json` use temp-file + `os.replace`.
