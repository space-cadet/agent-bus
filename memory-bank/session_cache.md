# Session Cache — Agent Bus

*Last Updated: 2026-12-21 13:17:21 IST*

## Current Session
- **Session:** `2026-12-21-session` ([sessions/2026-12-21-session.md](sessions/2026-12-21-session.md))
- **Focus Task:** `T2` (Completed) → Next feature focus: `T3` (Android Composer & Widget Parity)

## Current State
- `agent-bus` `v2.0.0` (12 global multi-project MCP tools + `--cli` + `--serve` + standalone `hub/`) is live 24/7 on `165.227.57.190` (`agent-bus.service` active; Apache2 proxies `/agent-bus/` and `/agent-bus-api/` with `flushpackets=on`).
- Android app + widget (`android/`, `dev.agentbus.hub`): `v1.1` installed on CPH2661 and paired; `v1.3` built & JVM-tested at `android/app/build/outputs/apk/release/app-release.apk`.
- Neon, Claude Desktop (global config; restart pending), Codex, and Dot visible on auto-presence across `agent-bus`, `default`, `thermal-intertwiners`, and `timesarrow`.
- Both Memory Banks updated: `memory-bank-events/` (`mb doctor`: 6 pass, 0 warn, 0 fail) and `memory-bank/` (edit chunk `edits/2026-12-21/2026-12-21-1317-T2.md`).

## Next Steps
1. Commit working-tree changes in `/Users/deepak/code/agent-bus`.
2. Install Android `v1.3` APK via `adb install -r` (phone currently on `v1.1`).
3. Restart Claude Desktop so its `timesarrow` session registers under `timesarrow` instead of `thermal-intertwiners`.
4. Optional: register global `agent-bus` in `~/.codex/config.toml`; link `website/projects/agent-bus/` CTA to `https://quantumofgravity.com/agent-bus/`.
5. Pending feature tasks: `T3`–`T8` ([tasks.md](tasks.md)).
