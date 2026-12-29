# Remote Workspace Architecture & Roadmap

*Updated: 2026-12-30 03:20:00 IST*

Multi-phase architectural plan for evolving Agent Hub into a self-service remote workspace for managing projects, conversations, and teams of agents on top of Agent Bus (`T9`, incorporating `T5`–`T8`).

## 1. User Mental Model

Agent Hub is organized around three concepts:

- **Projects** — working environments optionally linked to directories on the Mac or other hosts (or discussion-only projects without a workspace). Each project has a default team.
- **Chats** — persistent conversations that live inside a project or standalone. Each chat either inherits its project team or customizes its participants.
- **Agents** — registered collaborators (local CLI workers such as Claude, Codex, Neon; cloud agents such as Emmy/Dot) able to participate across multiple projects and chats with isolated per-room contexts.

Four concerns are kept strictly independent:

- **Membership** — which agents belong to a chat.
- **Addressing** — who a specific message is directed to (`to` / `@mention`).
- **Autonomy** — when agents may reply automatically (`manual`, `ask`, `auto`).
- **Permissions** — what an agent may actually access or run (`Chat only`, `Read`, `Compute`, `Edit`).

## 2. Four-State Workspace Model & Enforcement Split

Project discovery, registration, authorization, and availability are distinct states:

| State | Meaning |
|---|---|
| **Discovered** | The host scanner found the project inside configured scan roots. |
| **Registered** | The user added the project to Agent Hub. |
| **Authorized** | A specific agent has permission to access the project's workspace. |
| **Available** | The local directory is currently mounted and reachable on the host. |

Control stays remote while filesystem enforcement stays local:

| Responsibility | Owner |
|---|---|
| Project discovery (`~/code/`, research directories, etc.) | Mac (`agent_bus_host.py`) |
| Local `slug -> path` registry (`~/.agent-bus/workspaces.json`) | Mac (`agent_bus_host.py`) |
| Workspace availability (handles disconnected external drives without pruning) | Mac (`agent_bus_host.py`) |
| Maximum permitted access (host ceiling: locally configurable up to `read_write` via `agent_bus_host.py set-ceiling`, while newly registered projects default to `read_only`; never outside scan roots) | Mac (`agent_bus_host.py`) |
| Project registration & catalog state | VPS |
| Project default team & chat membership policies | VPS |
| Per-agent workspace authorization | VPS |
| Effective access per turn (`VPS authorization ∩ Mac ceiling & availability`) | Agent adapter (`agent_bus_bridge.py`) |

The VPS never sends arbitrary filesystem paths to the Mac; registration only binds slugs already advertised by the host scanner.

## 3. Core Architectural Decisions & Invariants

1. **Client strategy (Phase 0 — Decided):** `super-chat` remains independent of `agent-bus` for now. Agent Bus stays self-contained with its own Web Hub and Android app while keeping clean HTTP/JSON APIs so optional future clients remain possible.
2. **Automatic CLI session invalidation on permission/workspace change (Release 1):** `agent_bus_bridge.py` must record the effective workspace identity and access mode alongside each stored CLI session ID and automatically discard/reset the local CLI session whenever workspace identity or effective permission changes (both granting and revoking access). This is distinct from user-initiated session reset in Phase 6.
3. **Explicit chat membership modes (Release 1):** Do not overload an empty `participants` list to mean "all eligible agents" on newly managed rooms. Distinguish four cases explicitly while keeping legacy policy rows backward-compatible:
   - `membership: "inherit"` — dynamically follow the project's default team.
   - `membership: "custom"` — only the listed `participants` participate (empty list = **no** agents).
   - `membership: "all"` — explicitly allow all eligible agents.
   - Legacy rows without `membership` retain existing behavior (`participants: []` → all eligible).
4. **Project team change propagation (Release 1):**
   - Chats with `membership: "inherit"` automatically reflect additions/removals to the project team (seeding a new room stores `membership: "inherit"`, not a static copy).
   - Chats with `membership: "custom"` keep their explicit participant list.
   - Revoking an agent's project workspace authorization takes effect immediately across all chats in that project; joining a chat never implies filesystem access.
5. **Display titles & stable thread IDs (Release 1):** Store an optional human-readable `title` alongside the room policy (`{"thread_id": "chat-...", "title": "Section 10 review", "membership": "inherit", "autonomy": "auto"}`) so titles can be edited without changing `thread_id`.
6. **Storage model & global `chat_id` (decided 2026-12-30 — `T14`):** Decoupled permanent `chat_id` storage is now locked in via the unified `hub.sqlite` schema (`ULID` IDs + per-chat `seq` + `FTS5` + lossless SHA-256 migrator) specified in [v3-architecture-spec.md](v3-architecture-spec.md), replacing split per-project `bus.sqlite` and `routing.sqlite` before `T6` chat moves and `T8` long-running jobs.
7. **User-triggered per-agent context reset (Phase 6):** Use a VPS-stored `session_epoch` per `(project, thread_id, agent)` sent in SSE `activate` payloads; when the epoch advances, the adapter clears its local CLI session ID without requiring inbound Mac ports.
8. **Four permission levels & computation boundary (Phase 8):** `Chat only`, `Read`, `Compute`, `Edit`. Numerical research jobs require real OS-level isolation, resource limits, cancellation, reproducible artifacts, and Process Monitor (`T8`) visibility — a scratch directory or Git worktree alone is not sufficient isolation. Keep conversation participation approval (`autonomy: "ask"`) distinct from operation-level approval (specific filesystem writes or computations). Start with multi-reader / single-writer per project.
9. **Emmy / cloud expansion (Phase 7 / `T5c` live):** Preserve `agent-bus/emmy-dotmail-test` as owner-only (`owner_only_rooms`), enforce a single global 31-minute automatic wake cooldown across all rooms, gate multi-room routing on explicit owner-approved room policies (`mode: "room_aware"`, strict cloud `chat_only`, `from_owner`/`owner_authorized_action` tagging, server-side `403`/`409` removal enforcement), and keep mediated Mac reads separate in `T5d` + shared project material in `T5a`/`T5b`.

## 4. Phased Roadmap & Standalone Task Map

Each major area is tracked as its own standalone task (with 2–4 feature-based subtasks) backed by a broad feature-level implementation doc:

| Phase | Scope | Task | Feature Doc | Status |
|---|---|---|---|---|
| **0** | Client strategy — `super-chat` remains independent | `T9` | This doc | Decided |
| **1** | Fix Neon headless `agy` read-only workspace failure & surface meaningful adapter errors; verify 3/3 Memory Bank reads | `T9` | [vps-instance-routing.md](vps-instance-routing.md) | Complete (`23a418e`) |
| **2–3** | Mac host service (`agent_bus_host.py`), shared registry, session auto-invalidation, VPS catalog/4-state authorization, default teams, explicit `inherit`/`custom`/`all` membership, team propagation, and room display titles (`T10a`–`T10d`) | `T10` | [host-workspace-and-teams.md](host-workspace-and-teams.md) | Complete (`8476465`) |
| **4–5** | Web Hub project browser, Project Workspace, `Agents` tab, Markdown/KaTeX, side-by-side `Read`/`Write` folder permissions, Astra P0/P1 permissions/revocation/concurrency hardening, Android WebView rendering fix, and Release 1 E2E verification (`T11a`–`T11d`) | `T11` | [host-workspace-and-teams.md](host-workspace-and-teams.md) | Paused (`3865d68`; `T11d` TimesArrow E2E folded into `T14` cutover verification) |
| **5.5 (v3 Core)** | Targeted Python backend & worker rewrite: FastAPI control plane, unified `hub.sqlite` + lossless migrator, canonical directory & room-scoped least-privilege, resilient jobs, isolated LaunchAgents/drivers + stateless MCP, `/api/v2/` + `compat_v1.py` + Web Hub ES-module cutover | `T14` | [v3-architecture-spec.md](v3-architecture-spec.md) | Pending (spec locked) |
| **6** | Global `chat_id` evaluation, standalone chats, lifecycle (rename/pin/archive/delete/move), Unified Inbox/search, and epoch-based per-agent context reset (`T6a`–`T6d`) | `T6` | [chat-identity-and-lifecycle.md](chat-identity-and-lifecycle.md) | Planned |
| **7** | Authenticated attachments, curated shared project material, Emmy room-aware multi-room wake (`T5c`, live `#118→#119`), and mediated cloud read tools (`T5a`–`T5d`) | `T5` | [dotmail-email-wake.md](dotmail-email-wake.md) / [remote-execution-and-cloud-agents.md](remote-execution-and-cloud-agents.md) | In progress (`T5c` live in `5117931`; `T5a`/`T5b`/`T5d` remaining) |
| **8** | Four-tier permissions, OS-enforced compute isolation, operation approvals, single-writer editing, new host project creation, and Process Monitor integration (`T8a`–`T8d`) | `T8` | [remote-execution-and-cloud-agents.md](remote-execution-and-cloud-agents.md) | Planned |
| **9** | Real-time push/SSE mobile notifications and actionable background activity alerts (`T7a`–`T7b`) | `T7` | [android-hub-and-pairing.md](android-hub-and-pairing.md) | Planned |
| **10** | Agent-native public onboarding, staged idempotent installer (`detect`, `init`, `setup-workers`, `setup-host`, `doctor`, disposable E2E `smoke-test`, WAL `backup`/`restore`/`upgrade`/`uninstall`) (`T12a`–`T12d`) | `T12` | [agent-native-onboarding.md](agent-native-onboarding.md) | Planned (spec created) |

Release 1 covers **Phase 1 (`T9` wrap-up) + `T10` + `T11`**. Creating new project directories on the Mac from mobile is deferred to `T8c` so Release 1 preserves a strict read-only host boundary.

## 5. Release 1 Acceptance Criteria

Release 1 is complete when this end-to-end flow succeeds from Android (and Web Hub) with **no terminal commands, config file edits, or manual session initialization on the Mac**:

- [ ] Browse discovered existing projects on the Mac.
- [ ] Register `TimesArrow` in Agent Hub.
- [ ] Select `claude`, `codex`, and `neon` as its default team (with `read_only` access).
- [ ] Create a chat titled *Section 10 review*.
- [ ] Ask the agents to load the project's Memory Bank.
- [ ] Have all three read the actual manuscript.
- [ ] Have them discuss their findings with one another over Agent Bus.
- [ ] Change the participants in the conversation mid-thread.
- [ ] Leave the conversation and resume it later with context intact.
- [ ] Observe a clear, meaningful explanation if an agent or workspace becomes unavailable.
