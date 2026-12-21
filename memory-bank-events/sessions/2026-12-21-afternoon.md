<!-- GENERATED FROM events/ — DO NOT EDIT -->

# Session 2026-12-21 - Afternoon

*Created: 2026-12-21 12:27:01 GMT+5:30*
*Last Updated: 2026-12-21 12:27:01 GMT+5:30*

## Focus Task
T3: Android Composer & Widget Parity

## Work Completed
- **2026-12-21 12:27:01 GMT+5:30** [T2]: Upgraded agent_bus_mcp.py to v2.0 (scoped_context, sessions + control actions, overview/unread_messages/connected_agents, SSE, HttpOnly cookie+CSRF auth, one-time pairing codes + qrencode QR SVG, SHA-256 device keys, AgentDirectory auto-presence, global 12-tool MCP with get_help/list_projects/get_overview + per-call project, @mention auto-routing & CC delivery); built hub/ UI (URL-hash tabs, To dropdown, @mention autocomplete, Reply, thread reset); built android/ app+widget (v1.0-v1.3; v1.1 installed on CPH2661, v1.3 built & tested); deployed live to https://quantumofgravity.com/agent-bus/; removed AGENT_BUS_PROJECT from Neon & Claude Desktop MCP configs.
  - Modified: `.gitignore`
  - Modified: `README.md`
  - Modified: `agent_bus_mcp.py`
  - Modified: `deploy/agent-bus.service`
  - Modified: `deploy/nginx-agent-bus.conf`
  - Modified: `memory-bank/implementation-details/vps-control-station-and-protocol.md`
  - Modified: `memory-bank/productContext.md`
  - Modified: `memory-bank/projectbrief.md`
  - Modified: `memory-bank/systemPatterns.md`
  - Modified: `memory-bank/techContext.md`
  - Modified: `tests/test_agent_bus.py`
  - Created: `android/README.md`
  - Created: `android/app/build.gradle.kts`
  - Created: `android/app/src/main/AndroidManifest.xml`
  - Created: `android/app/src/main/java/dev/agentbus/hub/AgentBusClient.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/AgentBusWidgetProvider.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/Alerts.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/BusCache.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/LiveHubService.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/MainActivity.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/Models.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/Pairing.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/ProjectActivity.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/SetupActivity.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/SyncJobService.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/Ui.kt`
  - Created: `android/app/src/main/java/dev/agentbus/hub/WidgetRenderer.kt`
  - Created: `android/app/src/main/res/drawable/ic_fg.xml`
  - Created: `android/app/src/main/res/drawable/ic_stat.xml`
  - Created: `android/app/src/main/res/drawable/widget_bg.xml`
  - Created: `android/app/src/main/res/layout/widget_compact.xml`
  - Created: `android/app/src/main/res/layout/widget_more.xml`
  - Created: `android/app/src/main/res/layout/widget_session.xml`
  - Created: `android/app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml`
  - Created: `android/app/src/main/res/values/colors.xml`
  - Created: `android/app/src/main/res/values/strings.xml`
  - Created: `android/app/src/main/res/values/styles.xml`
  - Created: `android/app/src/main/res/xml/network_security_config.xml`
  - Created: `android/app/src/main/res/xml/widget_info.xml`
  - Created: `android/app/src/test/java/dev/agentbus/hub/HubClientTest.kt`
  - Created: `android/build.gradle.kts`
  - Created: `android/gradle.properties`
  - Created: `android/gradle/wrapper/gradle-wrapper.jar`
  - Created: `android/gradle/wrapper/gradle-wrapper.properties`
  - Created: `android/gradlew`
  - Created: `android/gradlew.bat`
  - Created: `android/settings.gradle.kts`
  - Created: `hub/hub.css`
  - Created: `hub/hub.js`
  - Created: `hub/icon.svg`
  - Created: `hub/index.html`
  - Created: `hub/login.html`
  - Created: `hub/manifest.json`
  - Created: `memory-bank/implementation-details/android-hub-and-pairing.md`

## Session Summary
- v2.0 hub & API live at quantumofgravity.com/agent-bus/; Android v1.1 installed (v1.3 built & tested); Neon, Claude, Codex, and Dot visible on auto-presence.

## Next Steps
- Commit current working-tree changes in /Users/deepak/code/agent-bus
- Install Android v1.3 APK via adb install -r (phone currently on v1.1)
- Restart Claude Desktop to drop old AGENT_BUS_PROJECT=thermal-intertwiners default and close stale session row
- Register global agent-bus in ~/.codex/config.toml (optional native Codex MCP)
- Point website/projects/agent-bus/ CTA directly to https://quantumofgravity.com/agent-bus/
- Next feature tasks: T3 (Android composer/widget parity), T4 (per-agent tokens), T5 (attachments), T6 (thread lifecycle/All Inbox), T7 (real-time push), T8 (process-monitor host health)

## References
- `memory-bank/projectbrief.md`
- `memory-bank/productContext.md`
- `memory-bank/techContext.md`
- `memory-bank/systemPatterns.md`
- `memory-bank/implementation-details/vps-control-station-and-protocol.md`
- `memory-bank/implementation-details/android-hub-and-pairing.md`
- `agent_bus_mcp.py`
- `tests/test_agent_bus.py`
