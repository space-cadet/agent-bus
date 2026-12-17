# Edit History — Agent Bus

*Last Updated: 2026-12-17 12:55:00 IST*

## 2026-12-17
- **12:55 IST (T1):** Initialized full text-based `memory-bank/` (with parallel `memory-bank-events/`).
- **12:05 IST (T1):** Verified Claude's Cloudflare `User-Agent` fix in `agent_bus_mcp.py`, updated `~/.agent-bus/auth.json` to VPS token, and verified live HTTPS CLI.
- **11:41 IST (T1):** Repointed Antigravity (`mcp_config.json`) and Claude Desktop (`claude_desktop_config.json`) to `/Users/deepak/code/agent-bus/agent_bus_mcp.py` + `AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api`.
- **11:36 IST (T1):** Migrated `thermal-intertwiners/bus.sqlite` (29 messages) to VPS via SQLite online backup.
- **11:28 IST (T1):** Deployed `agent-bus.service` on `cloudy@<vps-host>` + Apache2 `ProxyPass /agent-bus-api/` + progressive `fail2ban` config.
- **10:47 IST (T1):** Generalized `agent_bus_mcp.py` (`--project`, `events` log, `--serve`, `AGENT_BUS_URL` remote client), added `deploy/` configs and `tests/test_agent_bus.py`.
- **10:36 IST (T1):** Added Agent Bus card and `projects/agent-bus/` landing page + Control Station in `website` repo.
