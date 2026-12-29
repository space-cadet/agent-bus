# Session Cache — Agent Bus

*Last Updated: 2026-12-29 15:52:20 IST*

## Current Session
- **Session:** `2026-12-29-session` ([sessions/2026-12-29-session.md](sessions/2026-12-29-session.md))
- **Focus Task:** `T13` (Completed)

## Current State
- `agent-bus` live on `cloudy@165.227.57.190` (`hub.css?v=13`, `hub.js?v=17`) and Mac LaunchAgents (`claude`, `codex`, `neon`, `host`).
- `T13` telemetry (`codex`: 9 models + 5h/7d quotas; `neon`/`agy`: 23 models + Gemini & Claude/GPT 5h/7d quotas; `dot`: 31m wake cooldown; `claude`: cached catalog/stats until sub renewed) and owner-only **App Chats** (`82` chats synced, `transcript.jsonl` reader, AGY Desktop `SessionStart` hook, Markdown+KaTeX views + local caching on Web Hub and Android) are live and installed on phone.
- Direct SSH from `deepak` to `cloudy@165.227.57.190` switched to `~/.ssh/id_ed25519_2027`.
- Both Memory Banks updated: `memory-bank-events/` (`mb doctor`: 6 pass, 0 warn, 0 fail, 150 events) and `memory-bank/` (edit chunk `edits/2026-12-29/2026-12-29-1552-T13.md`).

## Next Steps
1. Commit `T13` working-tree changes, tests, and Memory Bank updates in `/Users/deepak/code/agent-bus`.
2. Renew Claude Code subscription (`403 oauth_not_allowed_for_organization`) to restore live Claude turns and quotas.
3. Finish `T11d` TimesArrow E2E acceptance test or continue `T5a/b/d` and `T12` (see `memory-bank-events/tasks.md`).
