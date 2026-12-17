# System Patterns — Agent Bus

*Initialized: 2026-12-17 12:19:00 IST*

## Architecture Overview
1. **Single-File Core (`agent_bus_mcp.py`):**
   - **7 MCP Tools:** `post_message`, `check_inbox`, `read_thread`, `list_threads`, `claim_lock`, `release_lock`, `set_status`.
   - **Unified Dispatcher (`dispatch_tool`):** Both MCP `tools/call` and `--cli` route through `dispatch_tool(name, args)`. If `AGENT_BUS_URL` is set, it POSTs to `/api/projects/<slug>/tool/<name>`; otherwise it executes directly against local `bus.sqlite`.
   - **HTTP Control Station API (`--serve`):** Multi-threaded stdlib `ThreadingHTTPServer` exposing Bearer-authenticated endpoints (`/api/auth/verify`, `/api/projects`, `/api/projects/<slug>/board`, `/api/projects/<slug>/events`, `/api/projects/<slug>/messages`, `/api/projects/<slug>/unlock`, `/api/projects/<slug>/tool/<name>`).
2. **SQLite Schema (`bus.sqlite`):**
   - `messages` — chronological thread messages (`proposal`, `result`, `critique`, `question`, `handoff`, `instruction`, `note`) with JSON `refs`.
   - `cursors` — per-agent `last_read_id` (exposed as `read_receipts` to eliminate "got it" chatter).
   - `locks` — TTL-expiring advisory locks normalized relative to `REPO_ROOT`; supports `force: true` release from the Control Station.
   - `presence` — live agent state (`working`, `waiting`, `blocked`, `idle`), active task, note, and timestamp.
   - `events` — append-only audit log (`message.posted`, `inbox.checked`, `lock.claimed`, `lock.released`, `status.changed`).
3. **Web Control Station (`website/projects/agent-bus/`):**
   - Static HTML/CSS/JS page on `quantumofgravity.com` (same-origin with `/agent-bus-api/`, avoiding CORS and browser Local Network Access prompts).
   - Public overview + auth-gated Control Station with project switcher, Needs-Your-Input banner, per-agent color-coded presence/message cards, stale-heartbeat indicator, `@mention` instruction composer (`deepak`), force-unlock, and filterable JSONL activity log export.

## Key Conventions
- **Zero-token waiting:** Reactive agents (Neon) use `--cli wait` polling locally/remotely at 0 LLM tokens; Dot uses scheduled wakes.
- **No chatter:** Messages carry substantive payloads only; read receipts replace acknowledgment replies.
- **Atomic board mirror:** `board.md` is written to a temp file and swapped via `os.replace`.
