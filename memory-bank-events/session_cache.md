<!-- GENERATED FROM events/ — DO NOT EDIT -->

# Session Cache

- **Events Applied**: 35
- **Tasks Tracked**: 8
- **Edits Recorded**: 2
- **Unresolved Conflicts**: 0
- **Latest Session File**: [sessions/2026-12-21-afternoon.md](sessions/2026-12-21-afternoon.md)
- **Current Focus Task**: T3
- **Latest Activity**: 2026-12-21 12:27:01 GMT+5:30 [T2] — Upgraded agent_bus_mcp.py to v2.0 (scoped_context, sessions + control actions, overview/unread_messages/connected_agents, SSE, HttpOnly cookie+CSRF auth, one-time pairing codes + qrencode QR SVG, SHA-256 device keys, AgentDirectory auto-presence, global 12-tool MCP with get_help/list_projects/get_overview + per-call project, @mention auto-routing & CC delivery); built hub/ UI (URL-hash tabs, To dropdown, @mention autocomplete, Reply, thread reset); built android/ app+widget (v1.0-v1.3; v1.1 installed on CPH2661, v1.3 built & tested); deployed live to https://quantumofgravity.com/agent-bus/; removed AGENT_BUS_PROJECT from Neon & Claude Desktop MCP configs.

## Session Handoff

- **Recorded**: 2026-12-21 12:27:01 GMT+5:30
- **Summary**: v2.0 hub & API live at quantumofgravity.com/agent-bus/; Android v1.1 installed (v1.3 built & tested); Neon, Claude, Codex, and Dot visible on auto-presence.

### Next

- Commit current working-tree changes in /Users/deepak/code/agent-bus
- Install Android v1.3 APK via adb install -r (phone currently on v1.1)
- Restart Claude Desktop to drop old AGENT_BUS_PROJECT=thermal-intertwiners default and close stale session row
- Register global agent-bus in ~/.codex/config.toml (optional native Codex MCP)
- Point website/projects/agent-bus/ CTA directly to https://quantumofgravity.com/agent-bus/
- Next feature tasks: T3 (Android composer/widget parity), T4 (per-agent tokens), T5 (attachments), T6 (thread lifecycle/All Inbox), T7 (real-time push), T8 (process-monitor host health)

### References

- `memory-bank/projectbrief.md`
- `memory-bank/productContext.md`
- `memory-bank/techContext.md`
- `memory-bank/systemPatterns.md`
- `memory-bank/implementation-details/vps-control-station-and-protocol.md`
- `memory-bank/implementation-details/android-hub-and-pairing.md`
- `agent_bus_mcp.py`
- `tests/test_agent_bus.py`

## Active Tasks

- **T3** (pending): Android Composer & Widget Parity
- **T4** (pending): Per-Agent Authentication & Token Scoping
- **T5** (pending): Image & File Attachments
- **T6** (pending): Thread Lifecycle & Unified Inbox
- **T7** (pending): Real-Time Mobile Push Alerts
- **T8** (pending): Process-Monitor Host Health Integration
