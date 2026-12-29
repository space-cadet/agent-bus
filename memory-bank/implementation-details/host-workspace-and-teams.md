# Host Discovery, Workspaces & Team Policies (`T10`, `T11`)

*Updated: 2026-12-25 18:15:00 IST*

Broad feature specification covering Release 1 backend, host service, adapter, Web Hub, and Android work for project discovery, workspace authorization, and team/room membership (`T10`, `T11`).

> **Implementation status (2026-12-25):**
> - `T10` (`agent_bus_host.py`, `agent_bus_bridge.py`, `agent_bus_router.py`, `agent_bus_mcp.py`) is committed (`8476465`) and deployed on VPS and Mac LaunchAgent `dev.agentbus.host.agent-bus` (`host_id: "deepak-mac"`, ceiling `read_write`).
> - Astra round-3 permissions & reliability hardening is implemented locally and verified (`61/61` Python tests, `5/5` Android JVM tests, `lintVitalRelease`, `assembleDebug` + `assembleRelease`, `node --check hub/hub.js`): enqueue-time `max_workspace_access` cap preventing queued-message privilege escalation, active-execution revocation (`event: cancel` SSE + heartbeat fallback + `run_command` subprocess group kill + 409 late-ack rejection), `auth_epoch` session invalidation across revoke+regrant, project-wide writer serialization (router + OS `fcntl.flock` lock), shared-registry precedence over stale legacy local mappings, `effective_workspace_auth` reporting, decoupled team/access side-by-side checkboxes in Web Hub (`hub.js?v=14`) and Android (`Ui.kt`), empty-team preservation, unsaved-edit preservation during refresh, and resilient Android WebView rendering (`ChatHtml.kt`, `ProjectActivity.kt`).
> - Pending user authorization to deploy to VPS, restart Mac host/bridges, install the new Android APK on phone, run `T11d` end-to-end acceptance (`timesarrow-articles` → *Section 10 review*), and commit/push.

## Implemented HTTP API & Schema (`T10`)

- **SQLite tables in `routing.sqlite`:**
  - `hosts(id, label, credential, max_mode, seen)` — host enrollment with SHA-256 credentials (`HOST_TTL = 180s`).
  - `host_catalog(host, slug, name, indicators, available, max_mode, updated)` — sanitized discovered projects (no host paths).
  - `projects(slug, title, host, kind, archived, team, auth, created, updated, removed, auth_epoch)` — registered workspace/discussion projects, default teams, per-agent `workspace_auth` (`chat_only`, `read_only`, `read_write`), `removed` tombstone flag, and monotonic `auth_epoch` incremented on every authorization change / removal / re-registration (auto-migrated via `ALTER TABLE`).
  - `deliveries(..., max_workspace_access, workspace_access, revoked, cancel_notified)` — records enqueue-time least-privilege cap (`max_workspace_access`, clamping pre-existing queued messages so elevation or re-registration never upgrades them), actual granted/reported `workspace_access`, and mid-flight `revoked` cancellation state.
  - `routing.sqlite` uses `PRAGMA journal_mode=WAL` + `Router._db_lock` (`threading.RLock`) to prevent concurrent WAL connect/close checkpoint deadlocks, non-blocking read transactions (`db(write=False)`), and `LEASE = 240` (4 min).
- **Concurrency & Revocation Enforcement:**
  - `Router.claim()` serializes `read_write` deliveries project-wide across all agents and rooms, and `agent_bus_bridge.py` enforces an OS-level `fcntl.flock` exclusive lock per workspace path (`~/.agent-bus/.bridges/ws-locks/<sha256>.lock`) during `read_write` turns.
  - Downgrading or revoking an agent's workspace access (via `PATCH /api/projects/{slug}`, `DELETE /api/projects/{slug}`, or lowered host `max_mode` in `/api/hosts/{id}/catalog`) immediately marks exceeding active deliveries `revoked=1`, rejects late acks with `409`, pushes `event: cancel` on the instance SSE stream (with 2s busy-heartbeat `cancelled_deliveries` fallback), kills the adapter subprocess group (`SIGTERM` → `SIGKILL`), drops any reply, and invalidates the cached CLI session.
  - `effective_workspace_auth` (clamped by host/catalog `max_mode`) is returned on project metadata so clients display effective access accurately.
- **Endpoints (`agent_bus_mcp.py`):**
  - `POST /api/hosts/register` (admin Bearer) — enrolls a host and returns one-time `credential`.
  - `POST /api/hosts/{host_id}/catalog` (host Bearer) — replaces host's discovered catalog and refreshes heartbeat.
  - `GET /api/catalog` (authenticated) — merged 4-state view (`hosts`, `discovered`, `projects`).
  - `GET /api/overview` — filters tombstoned `removed=1` projects, includes `hosts`, `discovered_count`, enriched `projects[]` metadata (`max_mode`), and matches unregistered legacy projects against `host_catalog` so UI can link and configure their Mac folder access directly.
  - `POST /api/projects/register` (admin/device/cookie) — registers (or cleanly re-registers a tombstoned) discovered workspace slug (rejects undiscovered slugs) or creates a discussion-only project; initializes `bus.sqlite`; defaults newly registered workspace projects safely to `read_only` even when host ceiling is `read_write`.
  - `PATCH /api/projects/{slug}` (admin/device/cookie) — updates `title`, `archived`, `default_team`, `workspace_auth` (validated and clamped against host `max_mode` via `WORKSPACE_RANK`).
  - `DELETE /api/projects/{slug}` (admin/device/cookie) — tombstones the project (`removed=1`), suspending routing across all rooms, returning `chat_only` (preventing legacy workspace fallback), hiding it from `/api/overview`, and preserving both host files and VPS `bus.sqlite`.
  - `POST /api/projects/{slug}/threads` (admin/device/cookie) — creates/seeds a titled room policy (`title`, `membership`, `participants`, `autonomy`) with stable `thread_id`; rejects duplicate thread IDs (`409 Conflict`) and treats explicit `participants: []` as `membership: "custom"`.
  - `POST /api/projects/{slug}/messages` — auto-seeds `membership: "inherit"` + `autonomy: "auto"` on first human message in a new room of a registered project.
  - `GET /api/projects/{slug}/board` — includes `project_meta` (populated for both registered projects and Mac-matched legacy projects), policy-seeded empty rooms, `title`, and `effective_participants`.

## 1. Mac Host Service (`agent_bus_host.py`, `T10a`)

Single lightweight LaunchAgent on the Mac that owns filesystem truth without exposing raw paths to the VPS:

- **Scan roots:** Configured host-locally (e.g., `~/code/`, `/Volumes/Data/owncloud/root/research/articles/`).
- **Project indicators:** `.git/`, `memory-bank/`, `memory-bank-events/`, `package.json`, `pyproject.toml`, LaTeX project files (`*.tex` / `main.tex`).
- **Shared workspace registry (`~/.agent-bus/workspaces.json`):** Atomic writes mapping `slug -> {path, name, indicators, available, last_seen_at}`.
  - Two-pass slug reservation retains existing and disappeared/renamed slugs (`available: false`) before assigning slugs to newly discovered projects (preventing slug hijacking); `agent_bus_host.py forget-project <slug>` explicitly releases a missing slug.
  - Skips symlinks and enforces `resolved.is_relative_to(resolved_root)` during automatic discovery (explicitly pinned projects remain separate).
  - Disconnected external drives (e.g. `/Volumes/Data`) mark entries `available: false` without deleting registrations or losing permissions.
- **Host capability ceiling:** Enforced locally on the Mac (`ALLOWED_HOST_MODES = ("chat_only", "read_only", "read_write")`; managed via `agent_bus_host.py set-ceiling <mode>`, currently `read_write` on `deepak-mac`; never outside configured scan roots). Even a compromised VPS cannot pass arbitrary paths or escalate above the host ceiling.
- **VPS catalog sync:** Periodic outbound HTTPS push of sanitized metadata (`slug`, `name`, `host`, `has_git`, `has_memory_bank`, `available`, `max_mode`) using a dedicated host credential; raw filesystem paths never leave the Mac.

## 2. Adapter Resolution & Auto-Invalidation (`T10b`)

Changes in `agent_bus_bridge.py`:

- **Shared registry lookup:** Reload `~/.agent-bus/workspaces.json` by `mtime` on each turn (zero LaunchAgent restarts). For VPS-registered projects (`vps_access` provided), prefer the host-managed shared registry first so stale legacy `project_workspaces` `read_only` entries cannot silently override authorized `read_write` access (falling back to `project_workspaces` only when absent from shared registry or for unregistered legacy projects).
- **Effective access per turn:** Compute `effective_mode = intersect(vps_agent_authorization, host_ceiling, local_availability)`. Supports `chat_only`, `read_only`, and `read_write` across all three drivers (`claude`: `--restricted --safe-mode --tools Read,Glob,Grep,Edit,Write --permission-mode acceptEdits`; `codex`: `--sandbox workspace-write`; `agy`: `--mode accept-edits --sandbox --add-dir`). Returns closed-set predefined error descriptions via `sanitize_adapter_error()`.
- **Automatic CLI session invalidation & safe persistence:** Store `{driver, id, workspace_path, workspace_mode, workspace_auth_epoch}` in `state["sessions"][session_key]` only *after* reply validation succeeds. Whenever `workspace_path`, `workspace_mode`, or `workspace_auth_epoch` changes (including revoke-and-regrant between turns), drop the cached CLI session ID before invoking `resolve_session_command()` so the agent starts cleanly in the new sandbox. (Distinct from user-initiated reset in `T6d`.)

## 3. VPS Catalog, Four-State Model & Authorization (`T10c`)

Four distinct states tracked across Mac and VPS:

| State | Owner | Meaning |
|---|---|---|
| **Discovered** | Mac | Found under configured scan roots. |
| **Registered** | VPS | Added to Agent Hub (either bound to a discovered host slug or created as a discussion-only project). |
| **Authorized** | VPS (bounded by Mac ceiling) | Per-project, per-agent workspace access level (`chat_only`, `read_only`, or `read_write`, clamped by host `max_mode`). |
| **Available** | Mac (synced to VPS) | Underlying host directory is currently mounted and reachable. |

Removing or archiving a project in Agent Hub leaves all files on the Mac untouched. Creating new directories on the Mac from mobile is deferred to `T8c`.

## 4. Project Teams, Room Membership & Display Titles (`T10d`)

Fixes the legacy ambiguity in `agent_bus_router.py` where `participants: []` meant "all eligible agents":

- **Project default team:** Stored per registered project on the VPS.
- **Explicit room membership modes:**
  - `membership: "inherit"` — dynamically resolves against the project's current default team (new chats seed `membership: "inherit"` rather than copying a static list).
  - `membership: "custom"` — only the explicitly listed `participants` participate; `participants: []` means **no** agents participate.
  - `membership: "all"` — explicitly allow all eligible agents.
  - Legacy rows lacking `membership` retain backward-compatible behavior (`participants: []` → all eligible).
- **Propagation rules:**
  - Adding/removing an agent on a project team updates `inherit` chats automatically without altering `custom` chats.
  - Revoking an agent's project workspace authorization applies across **all** chats in that project immediately; chat membership never implies filesystem access.
- **Optional room display titles:** Stored alongside the room policy with an immutable `thread_id`:
  ```json
  {
    "thread_id": "chat-a83f21",
    "title": "Section 10 review",
    "membership": "inherit",
    "autonomy": "auto"
  }
  ```

## 5. Release 1 Web Hub & Android Client UX (`T11`)

Both `hub/` (`T11a`, `T11b`) and `android/` (`T11c`, kept independent of `super-chat`) expose the same backend contracts:

- **Primary navigation (`Chats · Projects · Agents`):** Replaced the ambiguous `Sessions` tab with a live **`Agents`** directory (enrolled agents, hosts, wake modes, assigned projects; legacy manual heartbeat controls shown only when active; `#sessions` hash remains an alias to `agents`).
- **Project Workspace detail view:** Clicking a project opens its dedicated workspace screen listing all chats, `+ New chat`, inline **Folder Access & Team** controls with side-by-side **`[ ] Read` `[ ] ✎ Write`** checkboxes decoupled from Default Team checkboxes (including auto-registration for Mac-matched legacy projects, unsaved-edit preservation across background refreshes, and host-capped effective permission indicators), and Rename/Archive/Remove settings.
- **In-chat access, rendering & availability:** XSS-safe DOM Markdown + KaTeX renderer (headings, lists, tables, code blocks, `http(s)` links, styled `file://`/local path chips, `trust: false`), inline side-by-side folder-access checkboxes inside Web Hub Details Inspector and Android `⚙` dialog (patching only `workspace_auth` on registered projects so empty default teams are preserved), amber `✎ Write enabled` / unavailable workspace banners, project-aware New Chat membership defaults, and explicit `no active agents` display on empty teams.

## 6. App-Chats Sync & Owner Command Loop (`T13`, 2026-12-29)

`agent_bus_host.py serve` now runs two additional outbound daemon threads alongside workspace discovery: a 60s app-chats sync loop (`POST /api/hosts/{host}/app-chats`) and a command long-poll worker (`GET /api/hosts/{host}/commands/next?wait=18` → `agent_bus_app_chats.execute_app_chat_action()` → `POST .../result`) clamped to the host's `max_mode` ceiling, plus `agent_bus_host.py sync-agy-desktop`. See [agent-telemetry-and-app-chats.md](agent-telemetry-and-app-chats.md).
