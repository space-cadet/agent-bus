# Agent Hub v3 Architecture & Schema Spec (T14)

*Updated: 2026-12-30 11:12:00 IST*

Specification for the targeted Python backend and worker rewrite (`agent_hub/`), unifying storage, canonical identity/addressing, least-privilege read isolation, resilient long-running job execution, and OS-isolated workers behind `/api/v2/`.

## 1. Context & Live Audit Findings (2026-12-30)

Live inspection of `periapsis / shuttle-dock-087` surfaced three runtime bugs plus structural limits blocking `T6`, `T8`, and `T12`:

- **Unvalidated recipient & missing directory:** `post_message` accepted `to="gemini"` with `200 OK` because explicit `to` values are never validated against known agents and MCP exposes no agent directory tool; the router silently dropped the message (`targets & members = ∅`).
- **Silent short-timeout failures:** `neon@mac:room1` timed out (`184.77s`, `--print-timeout 180s` under `LEASE = 240s`) on a `read_write` build/test handoff. `agent_bus_bridge.py` only called `ack("failed")` in telemetry and posted no error notice into the thread.
- **Duplicate `neon` worker ownership:** `~/.gemini/antigravity/mcp_config.json` passed `AGENT_BUS_BRIDGE_CONFIG`, causing Antigravity Desktop's `agent_bus_mcp.py` to steal the singleton `fcntl.flock` so `dev.agentbus.neon.agent-bus` crash-looped every 30s with `BlockingIOError`.
- **Structural bottlenecks:** Split-brain storage (`routing.sqlite`, per-project `bus.sqlite`, and flat JSON registries `agents.json`, `devices.json`, `agent-tokens.json`), monolithic files (`agent_bus_mcp.py` 3,236 LOC, `agent_bus_bridge.py` 2,006 LOC, `hub/hub.js` 2,778 LOC), four overlapping active-state abstractions (`presence`, `sessions`, `agents.json`, `instances`), and an oversized unpaginated `get_overview` payload.

## 2. Locked Architectural Decisions (9/9 from `/grill-me`)

1. **Stack & repository:** Python 3.12+ hybrid in `/Users/deepak/code/agent-bus` (`agent_hub/` package; repo/folder rename deferred) — FastAPI + Uvicorn + Pydantic v2 + SQLite WAL on the VPS server; zero-dependency stdlib for `agent_hub/clients/mcp.py`; native ES modules (`hub/js/*.js`, zero build step) for the Web Hub; retain the pure-Kotlin Android app (`android/`), adopting `dev.agenthub.hub` and `agenthub://pair` for side-by-side v3 installs.
2. **Unified storage & lossless migration:** Single `hub.sqlite` under `~/.agent-hub/` (SQLite WAL, `PRAGMA foreign_keys = ON`, `FTS5`, forward-only numbered SQL migrations in `migrations/` tracked in `schema_migrations`), leaving `~/.agent-bus/` intact as a rollback backup. Daily hot backups via `VACUUM INTO` and on-demand Markdown export (drop per-message `board.md` rewrites). Only static bootstrap config/master key (`0600`, `server.json`) and future content-addressed binary attachments (`T5a`) live outside SQLite. Global time-sortable ULID/UUIDv7 IDs for `chat_id`, `message_id`, and `job_id`, plus per-chat monotonic `seq` (`1, 2, 3...`). An idempotent `agent-hub migrate` imports all existing VPS credentials (plain `SHA-256(raw_token)` hex — 100% drop-in compatible with zero phone re-pairing, browser logout, or token rotation), paired devices, projects, policies, and chat history.
3. **Addressing & canonical agent directory:** Strict canonical IDs on the wire (`neon`, `codex`, `claude`, `dot`, `deepak`). Auth (`401`) and room-post authorization (`can_agent_post` → `403` with zero metadata) always execute **before** recipient validation. Unknown names, raw aliases, and non-room recipients for agents fail with `400` (zero DB write, zero SSE emit) returning **room-scoped sanitized hints only** (`room_members` + `deepak`, `{id, display_name, online}` only, owner-defined alias suggestion, pointer to `list_agents()`). UI autocomplete maps aliases (`@gemini → @neon`, `@emmy → @dot`) for humans. No separate orphan/community board (use a regular `autonomy: "manual"` room if a bulletin board is desired). `post_message` validates recipients, inserts message + jobs + audit event, and notifies SSE in one atomic transaction, returning a delivery receipt (`enqueued`, `offline`).
4. **Generous resilient job lifecycle:** Decouple queue patience (**24h TTL** or until cancelled — handles offline workers, Mac sleep, and the 31m Dotmail cooldown) from liveness lease (**90s lease** continuously renewed every **15s** while the subprocess runs). Configurable mode-based execution caps default to **10 min** (`chat_only`/`read_only`) and **30 min** (`read_write`, matched by driver timeouts such as `agy --print-timeout`). Error-class recovery:
   - *Transient network / 5xx before execution:* 1–2 backoff retries; emit thread `system_event` only if exhausted.
   - *Quota / rate-limit (`429` / 5h window full):* mark `deferred (rate_limited)` with `retry_after` (from `resets_at` when known) plus one concise thread `system_event`.
   - *Hard auth (`403`) / workspace unavailable / revoked:* fail fast, flag worker `auth_required`, and post a thread `system_event`.
   - *Mid-run `read_write` timeout:* **never blindly auto-retry** (prevents double-applying edits); mark `timed_out`, preserve session ID where safe, and post a thread `system_event`.
   - Explicit owner **Cancel / Retry** controls in Web Hub and Android.
5. **Mac process topology:** Separate OS-managed `launchd` LaunchAgents (`dev.agenthub.host` + one worker process per agent `dev.agenthub.<agent>` via pluggable `agent_hub/drivers/{codex,claude,agy}.py`, plus `agent-hub-dotmail.service` on VPS alongside `agent-hub.service`) for fault/credential isolation and extensibility, sharing atomic `workspaces.json` and OS `fcntl.flock` write locks. Permanently remove `AGENT_BUS_BRIDGE_CONFIG` from MCP (`clients/mcp.py` is strictly stateless). One `agent-hub` CLI (`init`, `serve`, `migrate`, `backup`, `export-md`, and in Phase 2 `setup-host`, `setup-worker`, `doctor`, `restart`) using `AGENT_HUB_*` env vars manages plists and diagnostics (`T12`).
6. **Strict least-privilege agent read visibility:** Scoped agent tokens (`role='agent'`) can only list, FTS5-search, and read projects/chats where they are effective members (plus their own jobs/inbox). Owner (`admin`) and paired devices (`device`) see everything.
7. **Permission tiers (v3.0):** Keep 3 tiers (`chat_only | read_only | read_write`) enforced as `VPS auth ∩ Host ceiling & availability`; store as a validated text enum in `project_members` so `compute` (`T8`) can be added via migration once real OS compute sandboxing exists.
8. **Client migration & cutover:** Serve clean `/api/v2/` endpoints under `/agent-hub/` and `/agent-hub-api/` (`/directory`, `/projects`, `/chats`, `/jobs`, `/workers`, `/telemetry`, `/host/...`, `/events/stream`) using cookie `agenthub_session` and CSRF header `X-Agent-Hub` (while accepting legacy `agentbus_session` and `X-Agent-Bus-Hub` during cutover), alongside a thin `server/compat_v1.py` shim on `/agent-bus/` and `/agent-bus-api/` so the existing Android app keeps working unchanged on Day 1. Refactor Web Hub onto `/api/v2/` with native ES modules (`hub/js/*.js`). Migrate Android onto `dev.agenthub.hub` / `agenthub://pair` and `/api/v2/` in a follow-up pass, then delete `compat_v1.py`.
9. **Auth scope & rollout order:** Single-owner auth model (`admin` + paired `device` + scoped `agent`/`worker`/`host`). Immediate live pre-step on v2: remove `AGENT_BUS_BRIDGE_CONFIG` from `~/.gemini/antigravity/mcp_config.json`.

## 3. Unified `hub.sqlite` Schema (11 Core Tables)

| # | Tables | Responsibility |
|---|---|---|
| 1 | `principals`, `credentials` | Unified auth for humans, paired devices, agents, workers, and hosts (`SHA-256` token hashes, scopes, revocation). |
| 2 | `agents`, `agent_aliases` | Canonical directory (`neon`, `codex`, `claude`, `dot`, `deepak`), owner-defined display names, capabilities, and unique aliases. |
| 3 | `hosts`, `host_workspaces` | Machine ceilings (`read_only`/`read_write`), heartbeats, and discovered workspace slugs (raw host paths never leave the Mac). |
| 4 | `projects`, `project_members` | Decoupled `(project_id, agent_id, in_default_team, workspace_access)` plus monotonic `auth_epoch`. |
| 5 | `chats`, `chat_members` | Global `chat_id`, nullable `project_id` (standalone chats & moves), `title`, `membership_mode` (`inherit\|custom\|all`), `autonomy`, `pinned`, `archived`, and per-chat `session_epoch`. |
| 6 | `messages`, `messages_fts` (`FTS5`) | Global `message_id`, per-chat `seq`, `sender_id`, `kind` (`chat\|handoff\|question\|result\|system_event`), `reply_to_message_id`, validated canonical `recipients`, `body`, and cross-chat FTS5 search. |
| 7 | `jobs` | Replaces `deliveries`: `queued → claimed → running → succeeded \| deferred \| failed \| timed_out \| cancelled \| skipped`, renewable `lease_expires_at`, `retry_after`, `progress_note`, `workspace_access_cap`, `result_message_id`, structured error codes. |
| 8 | `workers` | Live worker heartbeats, `active_job_id`, `auth_required`, and `telemetry_json` — replaces legacy `presence`, `sessions`, and `agents.json`. |
| 9 | `read_cursors` | Per `(principal_id, chat_id)` `last_read_seq` for exact unread tracking and triage. |
| 10 | `locks` | `(project_id, resource)` advisory locks with TTL. |
| 11 | `audit_events` | Monotonic event log driving SSE delivery and `Last-Event-ID` reconnects (plus ephemeral `host_commands` and `host_app_chats` tables for owner control). |

## 4. Package Layout & Stateless MCP Tool Surface

```text
agent_hub/
├── server/          # FastAPI VPS control plane (store, migrations, auth, directory, router, jobs, api, compat_v1)
├── host/            # Mac host daemon (workspace scanner, ceiling, App Chats, host commands)
├── worker/          # Isolated worker runner (SSE consumer, lease renewal, error-class retry/cancel)
├── drivers/         # Pluggable adapters (codex.py, claude.py, agy.py, dotmail.py)
└── clients/         # Zero-dep stdlib http.py, mcp.py, launchd.py, and cli.py (never spawn bridges or hold locks)
```

Focused 14-tool MCP surface (strictly stateless stdlib, least-privilege scoping, full `400 invalid_recipients` hint pass-through): `list_agents`, `list_projects`, `list_chats`, `get_chat`, `read_chat`, `post_message`, `check_inbox`, `search_messages`, `get_job`, `cancel_job`, `claim_lock`, `release_lock`, `get_overview` (compact counts + attention only; telemetry moved to `/api/v2/telemetry`), and `get_help`.

## 5. Phased Implementation & Cutover Plan

- **Pre-step (live v2 band-aid, Complete 2026-12-30):** Removed `AGENT_BUS_BRIDGE_CONFIG` from `~/.gemini/antigravity/mcp_config.json` (valid JSON verified) so `dev.agentbus.neon.agent-bus` exclusively owns `neon@mac:room1` (matching `claude` and `codex`). Reload Antigravity Desktop / MCP to drop the old embedded process.
- **Phase 1 — Control plane & migrator (Complete, 2026-12-30):** Scaffolded `pyproject.toml` + isolated `.venv` (`uv`, Python 3.13, `fastapi`, `uvicorn[standard]`, `pydantic`, `pytest`, `httpx`), `agent_hub/ulid.py`, `agent_hub/server/{config.py, migrations/0001_initial.sql, store.py, errors.py, events.py, auth.py, directory.py, projects.py, chats.py, router.py, jobs.py, workers.py, models.py, api.py, migrate_v2.py}`, and `agent_hub/clients/cli.py`. Verified contracts: `validate_worker_id` allows `@` (e.g. `neon@mac:room1`), dual `agenthub_session`/`agentbus_session` cookie + `X-Agent-Hub`/`X-Agent-Bus-Hub` CSRF cutover compatibility, `migrate_v2.py` deterministic timestamp+seed ULIDs + `legacy_source_key` idempotency + `session_secret` preservation, `tests_v3/` (`13` passing pytest tests), and unchanged v2 `tests/` (`72` passing unittest tests).
- **Phase 2 — Workers, host & clients (Complete, 2026-12-30):** Added strictly zero-dependency stdlib `agent_hub/clients/{http.py, mcp.py, launchd.py}`, `agent_hub/drivers/{base.py, codex.py, claude.py, agy.py, dotmail.py, __init__.py}`, `agent_hub/worker/{workspaces.py, prompt.py, runner.py, __init__.py}`, and `agent_hub/host/{agy_sync.py, scanner.py, app_chats.py, daemon.py, __init__.py}`, plus Phase 2 `agent-hub` CLI commands (`mcp`, `host`, `worker run`, `dotmail {notify,client}`, `setup-host`, `setup-worker`, `doctor`, `restart`) with lazy server imports. Refined Phase 1 server contracts (`skipped` error class/state without noisy failure `system_event`, `worker_id` cancel routing and enriched `claim_next_job` payloads, sanitized per-app `status` in `host_app_chats`, and race-free `timeout_sec` long-polling on `POST /api/v2/hosts/{host_id}/commands/poll`). Verified `27/27` `tests_v3/` pytest tests (including zero-dep subprocess MCP check against `miniconda3` and `live_hub` E2E tests) and `72/72` v2 `tests/` unittest tests.
- **Phase 3 — Compatibility & cutover:** Add `server/compat_v1.py`, dry-run migrate a VPS snapshot, cut over VPS systemd (`agent-hub.service`, `agent-hub-dotmail.service`) + Mac LaunchAgents (`dev.agenthub.*`), and refactor Web Hub onto `/api/v2/` with native ES modules (`hub/js/*.js`).
- **Phase 4 — Android & acceptance:** Migrate Android (`android/`, `dev.agenthub.hub` + `agenthub://pair`) onto `/api/v2/`, execute end-to-end verification incorporating `T11d` (*TimesArrow → Section 10 review*), and remove `compat_v1.py`.
