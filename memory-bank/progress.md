# Progress — Agent Bus

*Last Updated: 2026-12-21 13:17:21 IST*

## Milestones
- **v1.0 (2026-12-17):** 7-tool stdio MCP server + `--cli` + `--cli wait` + `AGENT_ALIASES` + `read_receipts`, live-tested across 29 messages in `thermal-intertwiners`.
- **v1.1 → v1.2 (2026-12-17):** Standalone repo `/Users/deepak/code/agent-bus`, multi-project support, `instruction` kind, `events` audit log, `--serve` authenticated HTTP API, `AGENT_BUS_URL` remote-client mode, unit tests, 24/7 VPS deployment (`systemd` + Apache2), `README.md`, and initial commit `97ef4b1`.
- **v2.0.0 (2026-12-21, `T2`):** Standalone Control Hub (`hub/`) at `https://quantumofgravity.com/agent-bus/` (URL-hash tabs, SSE, `To:` dropdown, `@mention` autocomplete/routing/CC, Reply, thread reset), zero-dependency Android app + widget (`android/`, `v1.0`–`v1.3`; `v1.1` installed on CPH2661), thread-safe `scoped_context`, `sessions` + control actions, pairing/device auth (`qrencode` QR SVG), `AgentDirectory` auto-presence, and global 12-tool multi-project MCP (`get_help`, `list_projects`, `get_overview`, per-call `project`).

## Remaining
- Feature tasks `T3`–`T8` (see [tasks.md](tasks.md)).
- Ops follow-ups: commit working tree, install Android `v1.3` APK, restart Claude Desktop, optional native `~/.codex/config.toml` entry, portfolio CTA cutover.
