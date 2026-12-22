# Android Hub App & Pairing Subsystem

*Updated: 2026-12-22 11:20:00 IST*

## Overview
Zero-runtime-dependency Kotlin Android companion app and adaptive home-screen widget under `android/` (`dev.agentbus.hub`, `minSdk 26`, `targetSdk 35`, `compileSdk 35`, `android.useAndroidX=false`). Modeled on `process-monitor/android/` while staying completely independent from SysMon telemetry.

## Current State
- `v2.0` (`versionCode = 5`) built, JVM-tested (`testDebugUnitTest assembleRelease`), and installed on `CPH2661` (`OnePlus Nord 4`) paired with `https://quantumofgravity.com/agent-bus`.

## Key Components (`android/app/src/main/java/dev/agentbus/hub/`)
- **`AgentBusClient.kt`:** `HttpURLConnection` client with explicit `User-Agent: agent-bus-android/1.0` and `X-Agent-Bus-Hub: 1`; handles pairing, overview, board, message posting, session control, force-unlock, `JobScheduler` (15-min periodic sync requiring `ACCESS_NETWORK_STATE`), and `NotifyPrefs`.
- **`Pairing.kt`:** Defaults to `https://quantumofgravity.com/agent-bus` (asks only for the 8-char code unless the user toggles **Change URL**). Also handles `agentbus://pair?server=...&code=...` deep links with confirmation dialog.
- **`BusCache.kt` & `Models.kt`:** Persists last `/api/overview` JSON in `SharedPreferences` for offline widget rendering and tracks `seen_alerts` deduplication keys. Parses `counts`, `sessions`, `projects`, `attention`, `unread_messages`, `connected_agents`, `instances`, and `message.deliveries`.
- **`ChatHtml.kt`:** Self-contained dark-mode `WebView` chat renderer with **KaTeX `0.16.22`** (inline `$...$`/`\(...\)`, display `$$...$$`/`\[...\]`, inline code, escaped `\$`, `@mention` pills, `trust: false`, offline fallback), delivery state pills (`sent`/`delivered`/`processing`/`replied`/`failed`/`queued_offline`), and Reply JS bridge.
- **`Alerts.kt`:** Creates `agent_bus_alerts` channel, handles Android 13+ runtime `POST_NOTIFICATIONS` checks/prompts, and evaluates 5 independently toggleable categories (all enabled by default): blocked sessions, needs-input sessions, questions/handoffs/critiques, all other unread messages, and stale sessions. Deep-links to `ProjectActivity` for single-project alerts.
- **`Ui.kt`:** Programmatic dark UI applying Android 15 edge-to-edge `WindowInsets` (`systemBars | displayCutout`) padding, plus reusable `pill`, `card`, `button`, `iconButton`, and `link` helpers.
- **`MainActivity.kt` / `ProjectActivity.kt` / `SetupActivity.kt`:** Chat-first home with default **`Chats`** tab across all projects, `+` new chat dialog, `instances[]` live dots (fallback to `connected_agents`), `Sessions` & `Projects` tabs. `ProjectActivity` uses `adjustResize` with a full-height `ChatHtml` `WebView`, thread switcher, Locks dialog, and sticky bottom composer (`To:` Spinner, `@mention` chip bar, Reply banner, auto-derived subject).
- **`AgentBusWidgetProvider.kt`, `WidgetRenderer.kt`, `SyncJobService.kt`, `LiveHubService.kt`:** Adaptive `RemoteViews` widget (`SizeF` map on Android 12+) showing `live` connected agent count alongside active/blocked/`needs_input`/unread counts, manual `⟳` refresh, 15-min background sync, and optional `● LIVE` 15 s foreground service (pauses on `ACTION_SCREEN_OFF`).
