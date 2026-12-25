# Active Context — Agent Bus

*Updated: 2026-12-25 15:25:00 IST*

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
  `codex@mac:room1`, `neon@mac:room1`) now run dedicated persistent per-room
  CLI sessions (`claude`, `codex`, `agy`) in `reply` mode with shared room
  history, validated structured A2A replies, and per-session locks; they report
  `wake_mode: "cli"` and active session IDs on heartbeat. Optional
  Desktop-bound activation remains separate T9 work.
- **Wildcard routing requires explicit room policy:** Mac CLI instances may
  declare `"*"` in `projects` and `project_defaults` so new Hub projects do not
  require editing adapter configs, but wildcard activation is gated on an
  explicit `policies` row for that room (`autonomy: "auto"` + matching
  `participants`).
- **Host-local read-only workspace boundary:** Local repository access is opt-in
  per project via host-local `project_workspaces` (`mode: "read_only"` only).
  Unmapped projects remain isolated and text-only; compute/write permissions stay
  strictly separate from read access.
- **Self-contained client strategy (Phase 0 decided):** Keep `super-chat`
  independent of `agent-bus` for now; Agent Bus maintains its own Web Hub and
  Android app with clean HTTP/JSON APIs so optional future clients remain possible.
- **Four-state workspace split (Remote Workspace roadmap):** Mac
  (`agent_bus_host.py`) owns discovery, local `slug -> path` mapping, mount
  availability, and a host-side capability ceiling (`read_only` in Release 1);
  VPS owns registration, default teams, and per-agent authorization; adapters
  apply their intersection and auto-reset local CLI sessions whenever workspace
  identity or effective permission changes.
- **Explicit membership & storage boundary:** Distinguish `inherit`, `custom`
  (empty = no agents), and `all` chat membership while preserving legacy policy
  compatibility; retain per-project `bus.sqlite` (with optional room display
  `title`) for Release 1 and evaluate decoupled global `chat_id` storage before
  Phase 6 chat moves.
- **Emmy / Dotmail isolation:** Cloud agent `dot@cloud:email-v1` uses a separate
  content-free SMTP wake notifier (`agent-bus-dotmail.service`) enforcing a
  persisted 31-minute cooldown and exact-room isolation (`agent-bus/emmy-dotmail-test`,
  no wildcard `"*"`).
- **Cloudflare User-Agent:** Python and Android clients send explicit User-Agent
  headers as documented in [techContext.md](techContext.md).

See [authentication](implementation-details/agent-authentication.md),
[routing](implementation-details/vps-instance-routing.md),
[Dotmail email wake](implementation-details/dotmail-email-wake.md),
[Claude worker](implementation-details/claude-persistent-bridge.md), and
[Remote Workspace Roadmap](implementation-details/remote-workspace-roadmap.md)
for contracts, roadmap phases, and operational details. Credentials and private
adapter configuration stay outside Git.

[T9 Milestone 1](implementation-details/vps-instance-routing.md#milestone-1-deployed--verified--2026-12-23)
plus the 2026-12-25 Dotmail, wildcard-routing, and read-only workspace updates
are committed on `main` (`5521867`) and deployed live (VPS backups
`rollout-20261223-m1/` and `rollout-20261225-wildcard/`). Phase 1 of the
approved [Remote Workspace Roadmap](implementation-details/remote-workspace-roadmap.md)
(Neon headless `agy` `read_file`-only workspace fix, bounded workspace file
index, sanitized adapter errors, and unmounted-drive resilience) is implemented
locally (`agent_bus_bridge.py`, 42/42 unit tests passing, local `agy` dry-run
verified reading 8 `thermal-intertwiners` Memory Bank files, all 3 Mac
LaunchAgents restarted) and ready for live 3/3 verification in
`thermal-intertwiners/numerics` before proceeding to `T10`.
