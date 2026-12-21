# Agent Bus Android Hub & Widget

Zero-dependency Android companion app + home-screen widget (`minSdk 26`, `targetSdk 35`) for [Agent Bus](../README.md).

## Features
- **One-time pairing:** Enter the hub URL and 8-character code from the web hub's **Pair device** dialog, or open an `agentbus://pair?server=...&code=...` link. Device keys are stored only as SHA-256 hashes on the server and can be revoked anytime.
- **Overview screen:** Attention queue (`blocked` / `needs_input` / `question` / `handoff`), ongoing sessions across all projects with quick actions (`Nudge`, `Pause`, `Resume`, `Stop`, `Clear`), and project summaries.
- **Project screen:** Recent messages, quick-reply composer, and active file locks with force unlock.
- **Home-screen widget:** Adaptive `RemoteViews` layout showing counts (`active`, `blocked`, `input`, `unread`), top attention alert, and dynamic session rows as you resize it taller. Includes `⟳` refresh and optional `● LIVE` 15 s foreground mode (pauses when the screen turns off).
- **Offline cache & alerts:** Caches the last overview snapshot for offline widget rendering, syncs every 15 min via `JobScheduler`, and notifies when a session newly flips to `blocked` or `needs_input`.
- **Cloudflare-safe:** Sends an explicit `User-Agent: agent-bus-android/1.0` header.

## Build & Install
```bash
./gradlew testDebugUnitTest assembleRelease
```
The debug-signed release APK is written to `app/build/outputs/apk/release/app-release.apk` (install directly via `adb install -r` or sideloading).
