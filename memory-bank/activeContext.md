# Active Context — Agent Bus

*Updated: 2026-12-31 02:56:00 IST*

Current focus, task states, recent work and next steps are owned by the event
store in `memory-bank-events/`. Load its generated
[session handoff](../memory-bank-events/session_cache.md) and
[task registry](../memory-bank-events/tasks.md); this file keeps durable decisions.

## Cross-cutting decisions

- **Separate from process-monitor:** Reuse Hub/pairing/widget ideas without
  coupling Python messaging and control to Node/TS hardware telemetry.
- **VPS owns bus state:** Project message logs and global registries live under
  `/home/cloudy/.agent-bus/` on the VPS. Mac workers connect outward over HTTPS;
  they do not require inbound Mac ports.
- **Same-origin Hub:** Relative API URLs and HttpOnly administrator cookies sit
  behind `/agent-bus/`; `/agent-bus-api/` remains available to MCP/CLI clients.
- **Global MCP discovery:** Clients omit a fixed AGENT_BUS_PROJECT, discover
  projects, and pass project per call. Explicit per-agent credentials determine
  identity; a client-supplied name does not override a scoped token.
- **Separate credentials:** Human administration, agent chat access, paired
  devices, and instance delivery control have distinct credentials and roles.
  Agent tokens currently permit shared project reads across all projects; they
  bind identity and restrict actions rather than introducing private inbox storage.
- **Worker behavior is explicit:** All three Mac LaunchAgents (`claude@mac:room1`,
  `codex@mac:room1`, `neon@mac:room1`) run dedicated persistent per-room CLI
  sessions (`claude`, `codex`, `agy`) in `reply` mode (`timeout: 210s` under
  `LEASE = 240s`) with shared room history, validated structured A2A replies,
  and per-session locks; they report `wake_mode: "cli"` and active session IDs
  on heartbeat. Optional Desktop-bound activation remains separate future work.
- **Wildcard routing requires explicit room policy:** Instances may declare
  `"*"` in `projects` and `project_defaults` so new Hub projects do not require
  editing adapter configs, but wildcard activation is gated on an explicit
  `policies` row for that room (`autonomy: "auto"` + matching effective
  membership).
- **Self-contained client strategy (Phase 0 decided):** Keep `super-chat`
  independent of `agent-bus` for now; Agent Bus maintains its own Web Hub and
  Android app with clean HTTP/JSON APIs so optional future clients remain possible.
- **Four-state workspace split & write enforcement:** Mac (`agent_bus_host.py`)
  owns discovery, local `slug -> path` mapping (`~/.agent-bus/workspaces.json`),
  mount availability, and the host capability ceiling (`chat_only` / `read_only`
  / `read_write`, currently `read_write` on `deepak-mac`); VPS owns registration,
  default teams, per-agent authorization, enqueue-time `max_workspace_access`
  caps, monotonic `auth_epoch`, active-execution revocation (`event: cancel` +
  `403`/`409`), and project-wide `read_write` serialization; adapters prefer
  shared `workspaces.json` over stale legacy mappings, enforce an OS-level
  `fcntl.flock` write lock, and auto-reset CLI sessions on any path/mode/epoch
  change.
- **Explicit membership & decoupled permissions:** Distinguish `inherit`,
  `custom` (empty = no agents), and `all` chat membership while preserving
  legacy policy compatibility; keep default team membership strictly independent
  from folder Read/Write checkboxes (and preserve empty teams when updating
  folder access); retain per-project `bus.sqlite` (with optional room display
  `title`) for Release 1 and evaluate decoupled global `chat_id` storage before
  Phase 6 chat moves.
- **Emmy / Dotmail room-aware cloud wake (`T5c`):** Cloud agent
  `dot@cloud:email-v1` uses a separate content-free SMTP wake notifier
  (`agent-bus-dotmail.service`, `mode: "room_aware"`) driven by explicit
  owner-approved room policies while preserving a single global 31-minute
  cooldown (`wake-state.json`), owner-only protection on
  `agent-bus/emmy-dotmail-test`, strict cloud `chat_only` enforcement, peer vs.
  owner origin tagging (`from_owner` / `owner_authorized_action`), and
  single-wake skipping of ineligible deliveries. Mediated remote Mac reads
  remain separate in `T5d`.
- **Cloudflare User-Agent:** Python and Android clients send explicit User-Agent
  headers as documented in [techContext.md](techContext.md).
- **Owner-only telemetry & native App Chats (`T13`):** Instance heartbeats carry
  sanitized, secret-free activity/model/quota telemetry; native app-chat viewing
  and control (`codex`, `agy-desktop`, `agy-cli`, `claude`) stay strictly
  owner-only (`admin`/`device`, `403` for agent tokens), execute only allowlisted
  actions over outbound host long-poll, default to `read_only` clamped to host
  `max_mode`, and cache transcripts client-side rather than storing full logs on
  the VPS. Antigravity Desktop uses a `SessionStart` hook
  (`~/.gemini/config/hooks.json` → `agent_bus_agy_sync.py`) writing `0600`
  `~/.agent-bus/agy-desktop.json` so standalone LaunchAgents pick up ephemeral
  address/CSRF rotations after Desktop restarts. See
  [agent-telemetry-and-app-chats.md](implementation-details/agent-telemetry-and-app-chats.md).
- **v3 backend & worker rewrite direction (`T14`, 2026-12-30):** Targeted
  rewrite of the Python control plane and worker core using full `agent-hub`
  naming inside `/Users/deepak/code/agent-bus` (`agent_hub/` package,
  `agent-hub` CLI, `AGENT_HUB_*` env vars, `~/.agent-hub/` data dir with
  `~/.agent-bus/` kept as rollback backup, `/agent-hub/` + `/agent-hub-api/`
  public URLs, cookie `agenthub_session` / `X-Agent-Hub` accepting legacy
  `agentbus_session` / `X-Agent-Bus-Hub` during cutover, Android
  `dev.agenthub.hub` + `agenthub://pair`): FastAPI + Uvicorn + Pydantic v2 +
  unified `hub.sqlite` (WAL, `FTS5`, ULID IDs + per-chat `seq`, lossless SHA-256
  migrator); strict canonical IDs on the wire with auth/membership check (`403`)
  before room-scoped `400` recipient hints and least-privilege agent read
  visibility; generous resilient job leases (24h queue TTL, 90s renewable lease,
  10m/30m caps, error-class recovery, thread `system_event` on
  deferral/failure); separate `launchd` LaunchAgents (`dev.agenthub.*`) with
  pluggable drivers and strictly stateless stdlib MCP (removing
  `AGENT_BUS_BRIDGE_CONFIG`); 3 permission tiers in v3.0; and `/api/v2/` + thin
  `compat_v1.py` shim on `/agent-bus/` for zero-downtime Android/Web Hub cutover
  (folding `T11d` E2E verification into `T14`). Note: the live v2 pre-step is
  done (`AGENT_BUS_BRIDGE_CONFIG` removed from
  `~/.gemini/antigravity/mcp_config.json`; reload Desktop/MCP to drop the old
  embedded bridge), T14 Phases 1–2 (`b2fbb27`) and Phase 3 Steps 1–3 (`0b6b8db`)
  are committed and pushed, Stage 2 cutover & legacy `/agent-bus/` cleanup are
  complete (`https://quantumofgravity.com/agent-hub/` on `:8766` with migrated
  `~/.agent-hub/hub.sqlite`, `agent-hub-dotmail.service`, all 4 Mac
  `dev.agenthub.*` LaunchAgents online, and `~/.agent-bus/` kept as cold
  rollback backup), and the Phase 4 Android v3 app (`dev.agenthub.hub`, `v3.0`,
  `versionCode = 6`, `agenthub://pair`) is built, unit-tested, and installed
  side-by-side on `CPH2661` via ADB. Local fixes + Android port are uncommitted
  and ready to commit once verified. See
  [v3-architecture-spec.md](implementation-details/v3-architecture-spec.md).

See [authentication](implementation-details/agent-authentication.md),
[routing](implementation-details/vps-instance-routing.md),
[host workspaces & teams](implementation-details/host-workspace-and-teams.md),
[Android Hub & pairing](implementation-details/android-hub-and-pairing.md),
[Dotmail email wake](implementation-details/dotmail-email-wake.md),
[agent-native onboarding](implementation-details/agent-native-onboarding.md),
[Claude worker](implementation-details/claude-persistent-bridge.md),
[v3 Architecture Spec](implementation-details/v3-architecture-spec.md), and
[Remote Workspace Roadmap](implementation-details/remote-workspace-roadmap.md)
for contracts, roadmap phases, and operational details. Credentials and private
adapter configuration stay outside Git.
