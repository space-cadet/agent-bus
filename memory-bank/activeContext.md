# Active Context — Agent Bus

*Last Updated: 2026-12-17 12:55:00 IST*

## Current Focus
`T1` (v1.2 + 24/7 VPS Control Station) is complete and verified live. Next up is `T2` (add `README.md` and make the initial git commit in `/Users/deepak/code/agent-bus`).

## Active Decisions & Constraints
- **Single source of truth on VPS:** `bus.sqlite` lives on `<vps-host>` (`/home/cloudy/.agent-bus/<project>/bus.sqlite`), avoiding OwnCloud/SQLite WAL conflicts and keeping the Control Station accessible 24/7.
- **Same-origin HTTPS:** Serving the API at `https://quantumofgravity.com/agent-bus-api/` eliminates CORS and browser Local Network Access prompts.
- **Cloudflare `User-Agent`:** All Python HTTP clients must send a non-default `User-Agent` header to avoid Cloudflare HTTP 403 (1010).
