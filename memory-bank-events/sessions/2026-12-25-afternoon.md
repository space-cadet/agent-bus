<!-- GENERATED FROM events/ — DO NOT EDIT -->

# Session 2026-12-25 - Afternoon

*Created: 2026-12-25 14:06:25 GMT+5:30*
*Last Updated: 2026-12-25 14:06:25 GMT+5:30*

## Focus Task
T9: VPS Instance Routing & Autonomous A2A/U2A Bridge

## Work Completed
- **2026-12-25 14:06:25 GMT+5:30** [T9]: Recorded Emmy/Dotmail email-wake bridge (agent_bus_dotmail.py, agent_bus_dotmail_client.py, deploy/agent-bus-dotmail.service, tests/test_dotmail.py — verified #109->#110, #111->#112-114, #116->#117 in agent-bus/emmy-dotmail-test), implemented and deployed wildcard '*' project routing with explicit room-policy gating (agent_bus_router.py, agent_bus_bridge.py, tests/test_router.py; VPS rollout-20261225-wildcard/ backup; thermal-intertwiners/numerics policy), and added host-local read-only project_workspaces access (agent_bus_bridge.py, tests/test_bridge.py — 41/41 passing; mapped thermal-intertwiners on Mac adapters). Live #47 verified claude (#48-#49) and codex (#50-#51) reading Memory Bank directly; traced neon delivery #67 failure to headless agy MCP permission denial on agy-fast_fast/batch_search. Documented Dotmail in memory-bank/implementation-details/dotmail-email-wake.md and updated knowledge docs.
  - Modified: `agent_bus_bridge.py`
  - Modified: `agent_bus_router.py`
  - Modified: `memory-bank/activeContext.md`
  - Modified: `memory-bank/implementation-details/vps-instance-routing.md`
  - Modified: `memory-bank/systemPatterns.md`
  - Modified: `memory-bank/techContext.md`
  - Modified: `tests/test_bridge.py`
  - Modified: `tests/test_router.py`
  - Created: `agent_bus_dotmail.py`
  - Created: `agent_bus_dotmail_client.py`
  - Created: `deploy/agent-bus-dotmail.service`
  - Created: `memory-bank/implementation-details/dotmail-email-wake.md`
  - Created: `tests/test_dotmail.py`

## Session Summary
- Dotmail email-wake bridge (isolated to agent-bus/emmy-dotmail-test, 31-min cooldown), wildcard '*' routing with explicit room-policy gate, and host-local read-only workspace access are deployed live (41/41 unit tests passing). Claude and Codex verified reading thermal-intertwiners Memory Bank directly on #47; Neon failed delivery #67 due to headless agy invoking MCP agy-fast_fast/batch_search. All source/doc changes remain uncommitted on main (3da0888). Broader Hub/Android self-service architecture (accessing existing projects, standalone/project-less chats, add/remove projects/chats/agents, agent discovery, Emmy multi-room) needs further alignment before implementation.

## Next Steps
- Fix Neon headless agy MCP permission-denial failure on read-only workspace turns and re-verify 3/3 Memory Bank reads in thermal-intertwiners/numerics.
- Align on the user-facing mental model and plan for Hub/Android self-service management (existing projects, project-less chats, add/remove chats/projects/agents, agent discovery, Emmy multi-room, and super-chat alignment).
- Review and commit the pending working-tree changes (Dotmail, wildcard routing, read-only workspaces, and Memory Bank updates).

## Open Questions
- What exact workflow should 'access my existing projects' support from phone/Web Hub (auto-discovered Mac folders, read-only vs compute/write, fresh sessions vs existing Desktop chats)?
- How should obsidian-ai and super-chat UX/patterns inform or integrate with agent-bus?

## References
- `memory-bank/implementation-details/dotmail-email-wake.md`
- `memory-bank/implementation-details/vps-instance-routing.md`
- `memory-bank/activeContext.md`
- `memory-bank/systemPatterns.md`
- `memory-bank/techContext.md`
