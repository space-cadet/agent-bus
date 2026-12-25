# Host Discovery, Workspaces & Team Policies (`T10`, `T11`)

*Updated: 2026-12-25 16:08:00 IST*

Broad feature specification covering Release 1 backend, host service, adapter, Web Hub, and Android work for project discovery, workspace authorization, and team/room membership (`T10`, `T11`).

> **Implementation status (2026-12-25):** `T10` backend & Mac host components (`agent_bus_host.py`, `agent_bus_bridge.py`, `agent_bus_router.py`, `agent_bus_mcp.py`, `tests/test_host.py`, `tests/test_bridge.py`, `tests/test_router.py` — 50/50 unit tests passing, all 6 Astra review findings resolved with regression tests) are implemented locally; pending VPS rollout, Mac host LaunchAgent enrollment, and `T11` Web Hub / Android UI.

## Implemented HTTP API & Schema (`T10`)

- **SQLite tables in `routing.sqlite`:**
  - `hosts(id, label, credential, max_mode, seen)` — host enrollment with SHA-256 credentials (`HOST_TTL = 180s`).
  - `host_catalog(host, slug, name, indicators, available, max_mode, updated)` — sanitized discovered projects (no host paths).
  - `projects(slug, title, host, kind, archived, team, auth, created, updated)` — registered workspace/discussion projects, default teams, and per-agent `workspace_auth`.
- **Endpoints (`agent_bus_mcp.py`):**
  - `POST /api/hosts/register` (admin Bearer) — enrolls a host and returns one-time `credential`.
  - `POST /api/hosts/{host_id}/catalog` (host Bearer) — replaces host's discovered catalog and refreshes heartbeat.
  - `GET /api/catalog` (authenticated) — merged 4-state view (`hosts`, `discovered`, `projects`).
  - `GET /api/overview` — now includes `hosts`, `catalog`, and enriched `projects[]` metadata.
  - `POST /api/projects/register` (admin/device/cookie) — registers a discovered workspace slug (rejects undiscovered slugs) or creates a discussion-only project; initializes `bus.sqlite`.
  - `PATCH /api/projects/{slug}` (admin/device/cookie) — updates `title`, `archived`, `default_team`, `workspace_auth`.
  - `DELETE /api/projects/{slug}` (admin/device/cookie) — unregisters from Hub only (returns `404` if not registered; preserves both host files and VPS `bus.sqlite`).
  - `POST /api/projects/{slug}/threads` (admin/device/cookie) — creates/seeds a titled room policy (`title`, `membership`, `participants`, `autonomy`) with stable `thread_id`; rejects duplicate thread IDs (`409 Conflict`) and treats explicit `participants: []` as `membership: "custom"`.
  - `POST /api/projects/{slug}/messages` — auto-seeds `membership: "inherit"` + `autonomy: "auto"` on first human message in a new room of a registered project.
  - `GET /api/projects/{slug}/board` — includes `project_meta`, policy-seeded empty rooms, `title`, and `effective_participants`.

## 1. Mac Host Service (`agent_bus_host.py`, `T10a`)

Single lightweight LaunchAgent on the Mac that owns filesystem truth without exposing raw paths to the VPS:

- **Scan roots:** Configured host-locally (e.g., `~/code/`, `/Volumes/Data/owncloud/root/research/articles/`).
- **Project indicators:** `.git/`, `memory-bank/`, `memory-bank-events/`, `package.json`, `pyproject.toml`, LaTeX project files (`*.tex` / `main.tex`).
- **Shared workspace registry (`~/.agent-bus/workspaces.json`):** Atomic writes mapping `slug -> {path, name, indicators, available, last_seen_at}`.
  - Deterministic slugging with collision disambiguation when two roots contain identically named folders.
  - Disconnected external drives (e.g. `/Volumes/Data`) mark entries `available: false` without deleting registrations or losing permissions.
- **Host capability ceiling:** Enforced locally on the Mac (`max_mode: "read_only"` in Release 1; never outside configured scan roots). Even a compromised VPS cannot pass arbitrary paths or escalate above the host ceiling.
- **VPS catalog sync:** Periodic outbound HTTPS push of sanitized metadata (`slug`, `name`, `host`, `has_git`, `has_memory_bank`, `available`, `max_mode`) using a dedicated host credential; raw filesystem paths never leave the Mac.

## 2. Adapter Resolution & Auto-Invalidation (`T10b`)

Changes in `agent_bus_bridge.py`:

- **Shared registry lookup:** Reload `~/.agent-bus/workspaces.json` by `mtime` on each turn (zero LaunchAgent restarts), with optional per-adapter `project_workspaces` overrides.
- **Effective access per turn:** Compute `effective_mode = intersect(vps_agent_authorization, host_ceiling, local_availability)`. Report clear, sanitized errors when a workspace is unmounted/unavailable or unauthorized.
- **Automatic CLI session invalidation:** Store `{driver, id, workspace_path, effective_mode}` in `state["sessions"][session_key]`. Whenever `workspace_path` or `effective_mode` changes (granting *or* revoking read access), drop the cached CLI session ID before invoking `resolve_session_command()` so the agent starts cleanly in the new execution environment. (Distinct from user-initiated reset in `T6d`.)

## 3. VPS Catalog, Four-State Model & Authorization (`T10c`)

Four distinct states tracked across Mac and VPS:

| State | Owner | Meaning |
|---|---|---|
| **Discovered** | Mac | Found under configured scan roots. |
| **Registered** | VPS | Added to Agent Hub (either bound to a discovered host slug or created as a discussion-only project). |
| **Authorized** | VPS (bounded by Mac ceiling) | Per-project, per-agent workspace access level (`chat_only` or `read_only` in Release 1). |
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

- **Add project:** Browse discovered Mac projects (showing git / Memory Bank / availability badges) or create a discussion-only project; rename, archive, and remove from Hub.
- **Project team & permissions:** Toggle default team members and per-agent `read_only` vs `chat_only` workspace authorization.
- **Chat creation & participants:** Enter a human-readable title (auto-generating stable `thread_id` + seeded `membership: "inherit"`, `autonomy: "auto"`), switch between *Use project team* and *Customize participants*, and show effective workspace/agent availability banners when a drive or worker is offline.
