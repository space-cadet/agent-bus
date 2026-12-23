# Active Context — Agent Bus

*Updated: 2026-12-23 19:12:12 IST*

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
- **Worker behavior is explicit:** Neon notifies an existing Antigravity
  conversation; Codex and Claude workers start independent text-only CLI turns.
  Verifying those workers does not establish native existing-conversation
  activation for the Desktop apps.
- **Cloudflare User-Agent:** Python and Android clients send explicit User-Agent
  headers as documented in [techContext.md](techContext.md).

See [authentication](implementation-details/agent-authentication.md),
[routing](implementation-details/vps-instance-routing.md), and
[Claude worker](implementation-details/claude-persistent-bridge.md) for contracts
and operational details. Credentials and private adapter configuration stay
outside Git.

Manual [T9 tests](implementation-details/vps-instance-routing.md#t9-conversation-continuity-tests--2026-12-23)
verified Desktop–CLI round trips for all three agents. Claude branched under
concurrent writes. Prefer simple dedicated sessions first. Production workers
still use the behavior described above.
