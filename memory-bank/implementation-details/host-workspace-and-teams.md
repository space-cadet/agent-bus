# Host Discovery, Workspaces & Team Policies (`T10`, `T11`)

*Updated: 2026-12-25 17:38:00 IST*

Broad feature specification covering Release 1 backend, host service, adapter, Web Hub, and Android work for project discovery, workspace authorization, and team/room membership (`T10`, `T11`).

> **Implementation status (2026-12-25):**
> - `T10` (`agent_bus_host.py`, `agent_bus_bridge.py`, `agent_bus_router.py`, `agent_bus_mcp.py`) is committed (`8476465`) and **deployed live** on VPS (`rollout-20261225-t10/` backup) and Mac LaunchAgent `dev.agentbus.host.agent-bus` (`host_id: "deepak-mac"`, ceiling raised to `read_write`, ~153–155 discovered projects synced with zero leaked host paths).
> - Follow-up hardening + 3-way `chat_only`/`read_only`/`read_write` permissions, tombstoned removals, retained unavailable slugs (`forget-project`), `LEASE = 240` + SQLite WAL non-blocking reads, and Mac-matched legacy workspace metadata are **deployed live** (`54/54` Python tests passing).
> - `T11` Web Hub (`hub/index.html`, `hub/hub.css?v=9`, `hub/hub.js?v=13`) and Android (`Models.kt`, `BusCache.kt`, `AgentBusClient.kt`, `ChatHtml.kt`, `Ui.kt`, `MainActivity.kt`, `ProjectActivity.kt`; `4/4` JVM tests) are deployed/installed (`CPH2661`); pending an Android WebView chat-rendering regression fix and `T11d` phone acceptance (`timesarrow-articles` → *Section 10 review*).

## Implemented HTTP API & Schema (`T10`)

- **SQLite tables in `routing.sqlite`:**
  - `hosts(id, label, credential, max_mode, seen)` — host enrollment with SHA-256 credentials (`HOST_TTL = 180s`).
  - `host_catalog(host, slug, name, indicators, available, max_mode, updated)` — sanitized discovered projects (no host paths).
  - `projects(slug, title, host, kind, archived, team, auth, created, updated, removed)` — registered workspace/discussion projects, default teams, per-agent `workspace_auth` (`chat_only`, `read_only`, `read_write`), and `removed` tombstone flag (auto-migrated via `ALTER TABLE`).
  - `routing.sqlite` uses `PRAGMA journal_mode=WAL` + non-blocking read transactions (`db(write=False)`) and `LEASE = 240` (4 min).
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

- **Shared registry lookup:** Reload `~/.agent-bus/workspaces.json` by `mtime` on each turn (zero LaunchAgent restarts), with optional per-adapter `project_workspaces` overrides.
- **Effective access per turn:** Compute `effective_mode = intersect(vps_agent_authorization, host_ceiling, local_availability)`. Supports `chat_only`, `read_only`, and `read_write` across all three drivers (`claude`: `--restricted --safe-mode --tools Read,Glob,Grep,Edit,Write --permission-mode acceptEdits`; `codex`: `--sandbox workspace-write`; `agy`: `--mode accept-edits --sandbox --add-dir`). Returns closed-set predefined error descriptions via `sanitize_adapter_error()`.
- **Automatic CLI session invalidation & safe persistence:** Store `{driver, id, workspace_path, effective_mode}` in `state["sessions"][session_key]` only *after* reply validation succeeds. Whenever `workspace_path` or `effective_mode` changes (granting *or* revoking read/write access), drop the cached CLI session ID before invoking `resolve_session_command()` so the agent starts cleanly in the new sandbox. (Distinct from user-initiated reset in `T6d`.)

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
- **Project Workspace detail view:** Clicking a project opens its dedicated workspace screen listing all chats, `+ New chat`, inline **Folder Access & Team** controls (`Chat` / `Read` / `✎ Write` — including auto-registration for Mac-matched legacy projects), and Rename/Archive/Remove settings.
- **In-chat access, rendering & availability:** XSS-safe DOM Markdown + KaTeX renderer (headings, lists, tables, code blocks, `http(s)` links, styled `file://`/local path chips, `trust: false`), inline folder-access controls inside Web Hub Details Inspector and Android `⚙` dialog, amber `✎ Write enabled` / unavailable workspace banners, project-aware New Chat membership defaults, and explicit `no active agents` display on empty teams.
