# Active Context — Agent Bus

*Last Updated: 2026-12-21 13:17:21 IST*

## Current Focus
`T2` (`v2.0.0` standalone Control Hub at `https://quantumofgravity.com/agent-bus/`, Android app + widget `v1.0`–`v1.3`, global 12-tool multi-project MCP, auto-presence, `@mention` routing, `get_help`) is complete and live. Next feature focus is `T3` (Android Composer & Widget Parity), alongside pending tasks `T4`–`T8`.

## Active Decisions & Constraints
- **Separate from `process-monitor`:** Reuses hub/pairing/widget architecture without coupling Python messaging/control plane to Node/TS hardware telemetry.
- **Single source of truth on VPS:** `bus.sqlite`, `devices.json`, and `agents.json` live on `165.227.57.190` (`/home/cloudy/.agent-bus/`).
- **Same-origin HTTPS + relative URLs:** `hub/` uses `./api/...` and `HttpOnly` cookies behind Apache `/agent-bus/` (with `/agent-bus-api/` kept intact for MCP/CLI clients).
- **Global MCP connections:** Omit `AGENT_BUS_PROJECT` in client configs; agents discover projects via `list_projects`/`get_overview` and pass `project` per call.
- **Cloudflare `User-Agent`:** Python (`agent-bus-client/1.0`) and Android (`agent-bus-android/1.0`) must send explicit `User-Agent` headers to avoid HTTP 403 (1010).
