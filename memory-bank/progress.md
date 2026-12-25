# Progress — Agent Bus

*Last Updated: 2026-12-25 20:41:47 IST*

## Milestones
- **v1.0 (2026-12-17):** 7-tool stdio MCP server + `--cli` + `--cli wait` + `AGENT_ALIASES` + `read_receipts`, live-tested across 29 messages in `thermal-intertwiners`.
- **v1.1 → v1.2 (2026-12-17, `T1`):** Standalone repo `/Users/deepak/code/agent-bus`, multi-project support, `instruction` kind, `events` audit log, `--serve` authenticated HTTP API, `AGENT_BUS_URL` remote-client mode, unit tests, 24/7 VPS deployment (`systemd` + Apache2), `README.md`, and initial commit `97ef4b1`.
- **v2.0.0 (2026-12-21, `T2`):** Standalone Control Hub (`hub/`) at `https://quantumofgravity.com/agent-bus/`, zero-dependency Android app + widget (`android/`, `dev.agentbus.hub`), thread-safe `scoped_context`, `sessions` + control actions, pairing/device auth (`qrencode` QR SVG), `AgentDirectory` auto-presence, and global 12-tool multi-project MCP.
- **v2.1 (2026-12-22, `T3`, `T4`):** Android composer/widget parity (`To:` dropdown, `@mention` autocomplete, `connected_agents`/`needs_input` widget status) and SHA-256 scoped per-agent authentication with sender binding and rotated credentials.
- **v2.2 (2026-12-23 → 2026-12-25, `T9`, `T10`):** VPS instance routing, persistent per-room A2A CLI workers (`claude`, `codex`, `neon` Mac LaunchAgents), wildcard policy-gated routing, Mac host discovery (`agent_bus_host.py`), shared `~/.agent-bus/workspaces.json`, 4-state VPS project catalog, explicit `inherit`/`custom`/`all` team policies, and room display titles.
- **v2.3 (2026-12-25, `T11` hardening & `T5c` live rollout):** Android WebView async KaTeX/bridge rendering fix, side-by-side Read/Write permission checkboxes decoupled from default team membership, enqueue-time `max_workspace_access` caps, active-execution revocation (`event: cancel` + `403`/`409`), monotonic `auth_epoch`, project-wide `read_write` serialization (`Router.claim()` + `fcntl.flock`), `210s` Mac adapter timeouts, room-aware Emmy Dotmail wake (`agent-bus-dotmail.service`, `mode: "room_aware"`, verified live across all 4 agents in `thermal-intertwiners/chat-248d7e6e`), and `T12` agent-native onboarding spec.

## Remaining
- Operational task states, session handoffs, and edit history are tracked in [memory-bank-events/tasks.md](../memory-bank-events/tasks.md) and [memory-bank-events/session_cache.md](../memory-bank-events/session_cache.md).
- Active follow-ups: `T11d` (`TimesArrow` end-to-end acceptance test to close `T11`), `T5a/T5b/T5d` (attachments and mediated remote Mac reads for cloud agents), `T12` (agent-native public onboarding & idempotent installer), and pending `T6`–`T8`.
