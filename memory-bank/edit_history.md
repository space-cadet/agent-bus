# Edit History — Agent Bus

*Last Updated: 2026-12-30 03:23:31 IST*

## 2026-12-30
- **03:23 IST (T14, T11):** Audited live Hub failure on `periapsis / shuttle-dock-087` (duplicate `neon` lock, silent 180s timeout, unvalidated `to="gemini"` / missing directory tool), locked all 9 `/grill-me` v3 decisions in `v3-architecture-spec.md`, updated knowledge docs, paused `T11` (`T11d` folded into `T14`), and synced both Memory Banks. See [edits/2026-12-30/2026-12-30-0323-T14.md](edits/2026-12-30/2026-12-30-0323-T14.md).

## 2026-12-29
- **15:52 IST (T13):** Added secret-free agent telemetry (activity, models, quotas across Codex/AGY/Claude/Dot), owner-only native App Chats control (`codex`, `agy-desktop` via `SessionStart` hook, `agy-cli`, `claude`) with `transcript.jsonl` reading, Web Hub (`hub.css?v=13`, `hub.js?v=17`) and Android (`Apps` tab + `AppChatActivity`) Markdown+KaTeX views and local caching; deployed to VPS, restarted LaunchAgents, installed APK, and synced both Memory Banks. See [edits/2026-12-29/2026-12-29-1552-T13.md](edits/2026-12-29/2026-12-29-1552-T13.md).

## 2026-12-21
- **13:17 IST (T2):** Completed Agent Bus v2.0 Control Hub (`hub/`), Android app + widget (`android/`, `v1.0`–`v1.3`), thread-safe sessions/SSE/pairing backend, global 12-tool multi-project MCP (`get_help`, `list_projects`, `get_overview`, auto-presence, `@mention` routing), VPS deploy at `/agent-bus/`, and updated both Memory Banks (`T2` completed, `T3`–`T8` pending). See [edits/2026-12-21/2026-12-21-1317-T2.md](edits/2026-12-21/2026-12-21-1317-T2.md).

## 2026-12-17
- **12:55 IST (T1):** Initialized full text-based `memory-bank/` (with parallel `memory-bank-events/`).
- **12:05 IST (T1):** Verified Claude's Cloudflare `User-Agent` fix in `agent_bus_mcp.py`, updated `~/.agent-bus/auth.json` to VPS token, and verified live HTTPS CLI.
- **11:41 IST (T1):** Repointed Antigravity (`mcp_config.json`) and Claude Desktop (`claude_desktop_config.json`) to `/Users/deepak/code/agent-bus/agent_bus_mcp.py` + `AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api`.
- **11:36 IST (T1):** Migrated `thermal-intertwiners/bus.sqlite` (29 messages) to VPS via SQLite online backup.
- **11:28 IST (T1):** Deployed `agent-bus.service` on `cloudy@<vps-host>` + Apache2 `ProxyPass /agent-bus-api/` + progressive `fail2ban` config.
- **10:47 IST (T1):** Generalized `agent_bus_mcp.py` (`--project`, `events` log, `--serve`, `AGENT_BUS_URL` remote client), added `deploy/` configs and `tests/test_agent_bus.py`.
- **10:36 IST (T1):** Added Agent Bus card and `projects/agent-bus/` landing page + Control Station in `website` repo.
