# Active Context — Agent Bus

*Updated: 2026-12-25 14:06:00 IST*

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
- **Emmy / Dotmail isolation:** Cloud agent `dot@cloud:email-v1` uses a separate
  content-free SMTP wake notifier (`agent-bus-dotmail.service`) enforcing a
  persisted 31-minute cooldown and exact-room isolation (`agent-bus/emmy-dotmail-test`,
  no wildcard `"*"`).
- **Cloudflare User-Agent:** Python and Android clients send explicit User-Agent
  headers as documented in [techContext.md](techContext.md).

See [authentication](implementation-details/agent-authentication.md),
[routing](implementation-details/vps-instance-routing.md),
[Dotmail email wake](implementation-details/dotmail-email-wake.md), and
[Claude worker](implementation-details/claude-persistent-bridge.md) for contracts
and operational details. Credentials and private adapter configuration stay
outside Git.

[T9 Milestone 1](implementation-details/vps-instance-routing.md#milestone-1-deployed--verified--2026-12-23)
plus the 2026-12-25 Dotmail, wildcard-routing, and read-only workspace updates
are deployed live (VPS backups `rollout-20261223-m1/` and `rollout-20261225-wildcard/`,
41/41 unit tests passing). `claude` and `codex` verified live read-only repo
access in `thermal-intertwiners/numerics` (`#47 → #48–#51`); `neon` hit a
headless `agy` MCP permission denial (`agy-fast_fast/batch_search`) that still
needs a fix. Eight working-tree files (4 modified, 4 untracked Dotmail files)
remain uncommitted on `main` (`3da0888`), and broader Hub/Android self-service
project/chat/agent management architecture is deferred to the next planning session.
