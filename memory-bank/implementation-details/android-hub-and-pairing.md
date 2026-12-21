# Android Hub App & Pairing Subsystem

*Created: 2026-12-21 12:25:00 IST*

## Overview
Zero-runtime-dependency Kotlin Android companion app and adaptive home-screen widget under `android/` (`dev.agentbus.hub`, `minSdk 26`, `targetSdk 35`, `compileSdk 35`, `android.useAndroidX=false`). Modeled on `process-monitor/android/` while staying completely independent from SysMon telemetry.

## Current State
- `v1.1` installed on CPH2661 (OnePlus Nord 4) and paired with `https://quantumofgravity.com/agent-bus`.
- `v1.3` (`versionCode = 4`) built and JVM-tested at `android/app/build/outputs/apk/release/app-release.apk` (adds `v1.2` decluttered tabs/pills + `v1.3` `connected_agents` strip; install via `adb install -r` pending).

## Key Components (`android/app/src/main/java/dev/agentbus/hub/`)
- **`AgentBusClient.kt`:** `HttpURLConnection` client with explicit `User-Agent: agent-bus-android/1.0` and `X-Agent-Bus-Hub: 1`; handles pairing, overview, board, message posting, session control, force-unlock, `JobScheduler` (15-min periodic sync requiring `ACCESS_NETWORK_STATE`), and `NotifyPrefs`.
- **`Pairing.kt`:** Defaults to `https://quantumofgravity.com/agent-bus` (asks only for the 8-char code unless the user toggles **Change URL**). Also handles `agentbus://pair?server=...&code=...` deep links with confirmation dialog.
- **`BusCache.kt` & `Models.kt`:** Persists last `/api/overview` JSON in `SharedPreferences` for offline widget rendering and tracks `seen_alerts` deduplication keys. Parses `counts`, `sessions`, `projects`, `attention`, `unread_messages`, and `connected_agents`.
- **`Alerts.kt`:** Creates `agent_bus_alerts` channel, handles Android 13+ runtime `POST_NOTIFICATIONS` checks/prompts, and evaluates 5 independently toggleable categories (all enabled by default): blocked sessions, needs-input sessions, questions/handoffs/critiques, all other unread messages, and stale sessions. Deep-links to `ProjectActivity` for single-project alerts.
- **`Ui.kt`:** Programmatic dark UI applying Android 15 edge-to-edge `WindowInsets` (`systemBars | displayCutout`) padding, plus reusable `pill`, `card`, `button`, `iconButton`, and `link` helpers.
- **`MainActivity.kt` / `ProjectActivity.kt` / `SetupActivity.kt`:** Segmented `Sessions | Projects` tabs, compact summary pills, `Agents:` online strip, session control dialog, project locks/messages + reply composer, and per-category notification toggles + live permission indicator.
- **`AgentBusWidgetProvider.kt`, `WidgetRenderer.kt`, `SyncJobService.kt`, `LiveHubService.kt`:** Adaptive `RemoteViews` widget (`SizeF` map on Android 12+), manual `⟳` refresh, 15-min background sync, and optional `● LIVE` 15 s foreground service (pauses on `ACTION_SCREEN_OFF`).
