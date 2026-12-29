# Session Cache — Agent Bus

*Last Updated: 2026-12-30 03:23:31 IST*

## Current Session
- **Session:** `2026-12-30-session` ([sessions/2026-12-30-session.md](sessions/2026-12-30-session.md))
- **Focus Task:** `T14` (Pending — spec locked; `T11` paused)

## Current State
- `T13` (telemetry, native App Chats, Markdown+KaTeX views, transcript caching) is committed & pushed at `1fbea41` and live on `cloudy@165.227.57.190` (`hub.css?v=13`, `hub.js?v=17`) + Mac LaunchAgents.
- Live Hub audit (`periapsis / shuttle-dock-087`) found 3 issues: duplicate `neon` lock (`AGENT_BUS_BRIDGE_CONFIG` in `~/.gemini/antigravity/mcp_config.json` vs. `dev.agentbus.neon.agent-bus` `BlockingIOError` loop), silent 180s `read_write` timeout (`184.77s`, no thread error notice), and unvalidated `to="gemini"` accepted with `200 OK` (no agent directory MCP tool).
- `/grill-me` completed: all 9 v3 rewrite decisions locked in [implementation-details/v3-architecture-spec.md](implementation-details/v3-architecture-spec.md) (`T14`); `T11` paused with `T11d` folded into `T14` cutover verification.
- Both Memory Banks synced: `memory-bank-events/` (`mb doctor`: 6 pass, 0 warn, 0 fail, 158 events, 0 conflicts) and legacy `memory-bank/` (edit chunk `edits/2026-12-30/2026-12-30-0323-T14.md`).

## Next Steps
1. Remove `AGENT_BUS_BRIDGE_CONFIG` from `~/.gemini/antigravity/mcp_config.json` (live v2 band-aid for `dev.agentbus.neon.agent-bus` `BlockingIOError` crash-loop).
2. Start `T14` Phase 1: scaffold `agent_bus/server/`, unified 11-table `hub.sqlite` schema + migrations, FastAPI control plane, lossless VPS migrator, and test suite.
3. Renew Claude Code subscription (`403 oauth_not_allowed_for_organization`) before multi-agent `T14`/`T11d` E2E verification.
