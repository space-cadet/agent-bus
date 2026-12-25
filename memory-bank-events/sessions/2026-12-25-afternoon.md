<!-- GENERATED FROM events/ — DO NOT EDIT -->

# Session 2026-12-25 - Afternoon

*Created: 2026-12-25 14:06:25 GMT+5:30*
*Last Updated: 2026-12-25 16:36:25 GMT+5:30*

## Focus Task
T11: Remote Workspace Web Hub & Android Client (Release 1)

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
- **2026-12-25 15:25:33 GMT+5:30** [T9]: Aligned Remote Workspace multi-phase roadmap (Phases 0-9; Release 1 = Phases 1-5) with 4-state host/workspace split, Release 1 additions A-C (session auto-invalidation on permission change, explicit inherit/custom/all membership modes, team propagation), optional room titles, and decision to keep super-chat independent for now. Created remote-workspace-roadmap.md and refreshed activeContext/projectbrief/productContext.
  - Modified: `memory-bank/activeContext.md`
  - Modified: `memory-bank/productContext.md`
  - Modified: `memory-bank/projectbrief.md`
  - Created: `memory-bank/implementation-details/remote-workspace-roadmap.md`
- **2026-12-25 15:31:53 GMT+5:30** [T9]: Implemented Phase 1 fix for Neon headless agy read-only workspace failure and sanitized adapter errors (agent_bus_bridge.py, tests/test_bridge.py — 42/42 passing). Added bounded read-only workspace file index (summarize_workspace_files), explicit read_file-only sandbox guidance for agy, denied-tool/empty-reply detection in extract_agy_json(), path-redacted sanitize_adapter_error() for ack('failed'), and ValueError handling in Bridge.run() for unmounted drives. Verified locally reading 8 thermal-intertwiners Memory Bank files via headless agy; cleared stale neon room session and restarted all three Mac LaunchAgents.
  - Modified: `agent_bus_bridge.py`
  - Modified: `memory-bank/activeContext.md`
  - Modified: `memory-bank/implementation-details/vps-instance-routing.md`
  - Modified: `memory-bank/productContext.md`
  - Modified: `memory-bank/projectbrief.md`
  - Modified: `memory-bank/techContext.md`
  - Modified: `tests/test_bridge.py`
  - Created: `memory-bank/implementation-details/chat-identity-and-lifecycle.md`
  - Created: `memory-bank/implementation-details/host-workspace-and-teams.md`
  - Created: `memory-bank/implementation-details/remote-execution-and-cloud-agents.md`
  - Created: `memory-bank/implementation-details/remote-workspace-roadmap.md`
- **2026-12-25 16:06:05 GMT+5:30** [T10]: Implemented T10a-T10d locally (47/47 unit tests passing): agent_bus_host.py (Mac project discovery across scan roots with collision disambiguation, unmounted-drive preservation, host-side read_only ceiling, workspaces.json, sanitized VPS catalog push, and add-root/add-project/scan/serve CLI), agent_bus_bridge.py (shared workspaces.json lookup by mtime, VPS/host capability intersection, automatic CLI session invalidation on workspace/permission change, and closed-set predefined sanitize_adapter_error descriptions), agent_bus_router.py & agent_bus_mcp.py (WAL-mode routing.sqlite hosts/host_catalog/projects tables, 4-state catalog/registration/auth APIs, explicit inherit/custom/all room membership with backward-compatible legacy rows, team propagation, room display titles, auto-seeded room policies, and live workspace_access on SSE claims), plus tests/test_host.py and expanded test_bridge.py & test_router.py. Dry-run discovered 155 projects on Deepak's Mac including timesarrow, thermal-intertwiners, and arxivite.
  - Modified: `agent_bus_bridge.py`
  - Modified: `agent_bus_mcp.py`
  - Modified: `agent_bus_router.py`
  - Modified: `memory-bank/implementation-details/host-workspace-and-teams.md`
  - Modified: `tests/test_bridge.py`
  - Modified: `tests/test_router.py`
  - Created: `agent_bus_host.py`
  - Created: `tests/test_host.py`
- **2026-12-25 16:11:46 GMT+5:30** [T10]: Resolved all 6 Astra T10 review findings with regression tests (50/50 tests passing): (1) two-pass slug reservation in agent_bus_host.py so new earlier-root projects never steal existing slugs, (2) symlink skip + root containment check during automatic discovery, (3) preserve VPS bus.sqlite on DELETE /api/projects/{slug} and return 404 when unregistered, (4) bind workspace authorization strictly to the project's registered host in Router._workspace_access_for(), (5) reject duplicate create_thread (policy or existing messages) with 409 Conflict, (6) unify room-policy builder and treat explicit empty participants: [] as membership='custom'. Also fixed latent SQLite WAL/init_db concurrency race in agent_bus_mcp.py (10/10 concurrent token stress runs passing).
  - Modified: `agent_bus_bridge.py`
  - Modified: `agent_bus_mcp.py`
  - Modified: `agent_bus_router.py`
  - Modified: `memory-bank/implementation-details/host-workspace-and-teams.md`
  - Modified: `tests/test_bridge.py`
  - Modified: `tests/test_router.py`
  - Created: `agent_bus_host.py`
  - Created: `tests/test_host.py`
- **2026-12-25 16:21:01 GMT+5:30** [T11]: Deployed T10 (8476465) live to VPS (rollout-20261225-t10/ backup) and installed Mac LaunchAgent dev.agentbus.host.agent-bus (host_id=deepak-mac, 155 discovered projects synced with zero leaked host paths; restarted neon/claude/codex adapters). Implemented and deployed T11a-T11b Web Hub UI (hub/index.html, hub/hub.css?v=7, hub/hub.js?v=8; node --check OK) with Projects tab, host health strip, searchable Mac project catalog browser, discussion-only project creation, project team & Read/Chat-only settings, titled chat creation, explicit inherit/custom/all room policies, and workspace unavailability banner. Implemented T11c Android app parity (Models.kt, BusCache.kt, AgentBusClient.kt, MainActivity.kt, ProjectActivity.kt, HubClientTest.kt) — testDebugUnitTest, lintVitalRelease, assembleDebug, and assembleRelease all passed; ADB to 192.168.0.9:42337 returned No route to host.
  - Modified: `android/app/src/main/java/dev/agentbus/hub/AgentBusClient.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/BusCache.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/MainActivity.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/Models.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/ProjectActivity.kt`
  - Modified: `android/app/src/test/java/dev/agentbus/hub/HubClientTest.kt`
  - Modified: `hub/hub.css`
  - Modified: `hub/hub.js`
  - Modified: `hub/index.html`
  - Modified: `memory-bank/implementation-details/android-hub-and-pairing.md`
  - Modified: `memory-bank/implementation-details/host-workspace-and-teams.md`
- **2026-12-25 16:36:25 GMT+5:30** [T11]: Verified Neon responding live after bumping router LEASE to 240s, neon --print-timeout to 180s + --effort medium, and parallel read_file guidance (closed T9). Resolved all 6 Astra round-2 review findings with regression tests (52/52 Python tests, 4/4 Android JVM tests, node --check OK): (1) retain disappeared/renamed slugs in agent_bus_host.py as available=False before assigning new slugs + forget-project CLI, (2-3) tombstone removed projects in routing.sqlite (removed=1) suspending routing, blocking legacy workspace fallback, hiding from /api/overview while preserving bus.sqlite and allowing clean re-registration, (4) dynamic project-aware default membership (inherit for registered, all for legacy) + custom team pre-selection on both Web Hub and Android (RoomDefaults), (5) Show archived toggle in Android Projects tab, (6) Web Hub respects empty effective_participants instead of falling back to past senders. Redeployed backend + Web Hub (hub.js?v=9) to VPS, restarted Mac host LaunchAgent, and installed updated Android APK on 192.168.0.9:42337.
  - Modified: `agent_bus_bridge.py`
  - Modified: `agent_bus_host.py`
  - Modified: `agent_bus_mcp.py`
  - Modified: `agent_bus_router.py`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/AgentBusClient.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/BusCache.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/MainActivity.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/Models.kt`
  - Modified: `android/app/src/main/java/dev/agentbus/hub/ProjectActivity.kt`
  - Modified: `android/app/src/test/java/dev/agentbus/hub/HubClientTest.kt`
  - Modified: `hub/hub.css`
  - Modified: `hub/hub.js`
  - Modified: `hub/index.html`
  - Modified: `memory-bank/implementation-details/android-hub-and-pairing.md`
  - Modified: `memory-bank/implementation-details/host-workspace-and-teams.md`
  - Modified: `tests/test_host.py`
  - Modified: `tests/test_router.py`

## Session Summary
- Dotmail email-wake bridge (isolated to agent-bus/emmy-dotmail-test, 31-min cooldown), wildcard '*' routing with explicit room-policy gate, and host-local read-only workspace access are deployed live (41/41 unit tests passing). Claude and Codex verified reading thermal-intertwiners Memory Bank directly on #47; Neon failed delivery #67 due to headless agy invoking MCP agy-fast_fast/batch_search. All source/doc changes remain uncommitted on main (3da0888). Broader Hub/Android self-service architecture (accessing existing projects, standalone/project-less chats, add/remove projects/chats/agents, agent discovery, Emmy multi-room) needs further alignment before implementation.
- Committed/pushed 5521867 (Dotmail, wildcard policy-gated routing, read-only workspaces). Approved Remote Workspace roadmap (Phases 0-9; super-chat stays independent; Release 1 = Phases 1-5 with 4-state Mac/VPS split and additions A-C). Proceeding immediately to Phase 1: fixing Neon headless agy read-only workspace failure and error surfacing.
- Split Remote Workspace roadmap into standalone tasks T10 (host discovery/registry/catalog/teams), T11 (Release 1 Web Hub & Android), plus refreshed T6 (standalone chats/lifecycle), T5 (attachments/Emmy multi-room), T8 (sandboxed compute/editing/Process Monitor), and T7 (push alerts), backed by 4 broad feature-based implementation docs. Proceeding with T9 Phase 1: fixing Neon headless agy read-only workspace access.
- Phase 1 (Neon headless agy read-only workspace fix + sanitized adapter errors + unmounted-drive resilience) is implemented, unit-tested (42/42), verified locally against thermal-intertwiners (8 Memory Bank files read cleanly), and live on all three restarted Mac LaunchAgents. Standalone Remote Workspace tasks T10/T11 and refreshed T5-T8 plus 4 broad feature docs are recorded in the Memory Bank. Ready for live 3/3 verification in thermal-intertwiners/numerics, commit, and T10 start.
- T10 backend and Mac host service (T10a-T10d) are implemented and unit-tested locally (47/47 passing), including Astra's closed-set error sanitization and Release 1 additions A-C (session auto-invalidation on permission change, explicit inherit/custom/all membership, team propagation, optional room titles). Ready to commit/deploy T10 to VPS, install Mac agent_bus_host.py LaunchAgent, and start T11 (Web Hub + Android Release 1 UI).
- T10 backend and Mac host service are complete locally with all 6 Astra review findings resolved and regression-tested (50/50 unit tests + 10/10 concurrent stress runs passing). Ready for commit, VPS rollout + Mac agent_bus_host.py enrollment, and T11 (Web Hub + Android Release 1 UI).
- T10 is completed and live on VPS + Mac (deepak-mac, 155 projects). T11a-b Web Hub is live on VPS; T11c Android APK built and JVM-tested (app-debug.apk / app-release.apk ready), awaiting reachable ADB IP/subnet to install on phone and run T11d Release 1 E2E acceptance test (TimesArrow -> Section 10 review).
- T9 and T10 are completed and live. All 6 Astra round-2 review findings are fixed, regression-tested (52/52 Python, 4/4 Android JVM), deployed live to VPS + Mac, and installed on CPH2661 (192.168.0.9:42337). Ready for Deepak's T11d Release 1 end-to-end phone acceptance test on timesarrow-articles -> Section 10 review, then commit T11.

## Next Steps
- Fix Neon headless agy MCP permission-denial failure on read-only workspace turns and re-verify 3/3 Memory Bank reads in thermal-intertwiners/numerics.
- Align on the user-facing mental model and plan for Hub/Android self-service management (existing projects, project-less chats, add/remove chats/projects/agents, agent discovery, Emmy multi-room, and super-chat alignment).
- Review and commit the pending working-tree changes (Dotmail, wildcard routing, read-only workspaces, and Memory Bank updates).
- Phase 1: Fix Neon headless agy read-only workspace MCP permission denial + surface sanitized adapter errors in agent_bus_bridge.py; re-verify 3/3 Memory Bank reads in thermal-intertwiners/numerics.
- Phase 2: Build Mac host service (agent_bus_host.py), project discovery, shared ~/.agent-bus/workspaces.json, mount availability, and adapter auto-invalidation on permission change.
- Phase 3: VPS project catalogue/registration, 4-state authorization, default teams, explicit membership modes (inherit/custom/all), team propagation, and room display titles.
- Phases 4-5: Web Hub + Agent Bus Android Release 1 UI and end-to-end TimesArrow -> Section 10 review acceptance test.
- T9 (Phase 1): Fix Neon headless agy read-only workspace MCP permission denial + sanitized adapter errors in agent_bus_bridge.py; re-verify 3/3 Memory Bank reads in thermal-intertwiners/numerics and close T9.
- T10 (Phases 2-3): Implement Mac agent_bus_host.py, shared workspaces.json, adapter session auto-invalidation, VPS catalog/4-state model, default teams, inherit/custom/all membership, and room titles.
- T11 (Phases 4-5): Implement Web Hub & Android Release 1 UI and run TimesArrow -> Section 10 review acceptance test.
- Run live 3/3 verification in thermal-intertwiners/numerics from Hub/Android to confirm claude, codex, and neon all read the Memory Bank cleanly, then mark T9 completed.
- Review and commit Phase 1 bridge fix, tests, and Memory Bank roadmap/task updates.
- Start T10 (Host Project Discovery, Workspace Registry & Team Policies): build agent_bus_host.py, shared workspaces.json, session auto-invalidation, VPS catalog/4-state authorization, default teams, explicit inherit/custom/all membership, and room titles.
- Commit T10 changes and deploy updated agent_bus_mcp.py + agent_bus_router.py to VPS (with rollback backup), then initialize/enroll agent_bus_host.py on Mac and restart Mac LaunchAgents.
- Start T11 (Remote Workspace Web Hub & Android Client): T11a-T11b Web Hub project browser, team/permission manager, titled chat creation, and availability badges; T11c Android app parity; T11d TimesArrow -> Section 10 review acceptance verification.
- Commit T10 changes, deploy agent_bus_mcp.py + agent_bus_router.py to VPS (with rollback backup), enroll/start Mac agent_bus_host.py LaunchAgent, and restart Mac adapters.
- Implement T11 (Remote Workspace Web Hub & Android Client) and run the TimesArrow -> Section 10 review acceptance test.
- Install built T11c Android APK onto Deepak's phone once ADB is reachable on the local network.
- Run T11d Release 1 acceptance test from phone (browse Mac projects -> register TimesArrow -> select claude/codex/neon -> create 'Section 10 review' -> verify 3/3 Memory Bank & manuscript reads + participant toggle) and commit T11.
- Run T11d Release 1 acceptance test from phone using timesarrow-articles (/Volumes/Data/owncloud/root/research/articles/timesarrow) -> 'Section 10 review', verify 3/3 Memory Bank & manuscript reads + mid-thread participant switch.
- Commit T11 + round-2 review fixes and mark T11 completed.

## Open Questions
- What exact workflow should 'access my existing projects' support from phone/Web Hub (auto-discovered Mac folders, read-only vs compute/write, fresh sessions vs existing Desktop chats)?
- How should obsidian-ai and super-chat UX/patterns inform or integrate with agent-bus?
- Global chat_id vs per-project bus.sqlite storage decoupling (evaluate before Phase 6 chat moves / future multi-project chats).
- Exact Mac scan roots, project indicators, and slug-collision policy for agent_bus_host.py (settle at Phase 2 start).
- OS-level sandbox enforcement for Phase 8 numerical compute jobs (settle before Phase 8).

## References
- `memory-bank/implementation-details/dotmail-email-wake.md`
- `memory-bank/implementation-details/vps-instance-routing.md`
- `memory-bank/activeContext.md`
- `memory-bank/systemPatterns.md`
- `memory-bank/techContext.md`
- `memory-bank/implementation-details/remote-workspace-roadmap.md`
- `memory-bank/implementation-details/host-workspace-and-teams.md`
- `memory-bank/implementation-details/chat-identity-and-lifecycle.md`
- `memory-bank/implementation-details/remote-execution-and-cloud-agents.md`
- `memory-bank/implementation-details/android-hub-and-pairing.md`
