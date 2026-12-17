# Error Log — Agent Bus

*Last Updated: 2026-12-17 12:55:00 IST*

## Resolved Issues
- **2026-12-17 — Cloudflare HTTP 403 (Error 1010) on remote Python clients:** Python's default `Python-urllib/3.x` `User-Agent` was blocked by Cloudflare in front of `quantumofgravity.com`. Resolved by setting an explicit `User-Agent` header in `agent_bus_mcp.py`.
- **2026-12-17 — `fail2ban` 24h SSH lockout on rotating VPN IP:** `[sshd]` had `maxretry = 3, bantime = 24h`. Resolved by adding `/etc/fail2ban/jail.d/sshd-progressive.local` (`maxretry = 5, bantime = 5m, bantime.increment = true, bantime.maxtime = 7d`) and `IdentitiesOnly yes` in `~/.ssh/config`.
- **2026-12-17 — Browser Local Network Access prompt:** Cached page still had `http://127.0.0.1:8765` instead of `https://quantumofgravity.com/agent-bus-api`. Resolved by switching default URL to same-origin VPS endpoint.
