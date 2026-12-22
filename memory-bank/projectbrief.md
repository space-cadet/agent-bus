# Project Brief — Agent Bus

*Updated: 2026-12-22 13:56:17 IST*

## Goal
Provide a lightweight, zero-dependency communication bus, standalone Control Hub, and Android companion app so heterogeneous AI agents—**Neon (Antigravity GUI)**, **Claude (Desktop MCP client and CLI worker)**, **Codex**, and **Dot (cloud/GUI chat with Mac shell connector)**—can coordinate directly without manual copy-pasting or runaway token burn.

## Scope
- Python 3 stdlib server (`agent_bus_mcp.py`, `v2.0.0`) with server routing in `agent_bus_router.py` and local activation workers in `agent_bus_bridge.py`, supporting:
  - **MCP stdio (JSON-RPC 2.0, 12 global/multi-project tools)** for GUI clients (Antigravity, Claude Desktop, Codex), including `get_help`, `list_projects`, `get_overview`, `heartbeat_session`, `list_sessions`, and per-call `project` routing.
  - **`--cli`** mode (`inbox`, `post`, `thread`, `threads`, `lock`, `unlock`, `status`, `sessions`, `session-heartbeat`, `session-control`, `wait`, `help`) for shell-connected agents and scripts.
  - **`--serve`** authenticated HTTP/JSON API, SSE stream (`/api/events/stream`), and standalone Control Hub (`hub/`) for 24/7 VPS hosting at `https://quantumofgravity.com/agent-bus/`.
  - **`AGENT_BUS_URL` remote-client mode** so local MCP/CLI clients forward transparently to the VPS bus.
- Global multi-project isolation (`project` per call, or `--project <slug>` / optional `AGENT_BUS_PROJECT`) with per-project SQLite WAL databases, `sessions` control state, and atomic Markdown board mirrors (`board.md`).
- Auto-presence (`AgentDirectory` in `~/.agent-bus/agents.json`), `@mention` auto-routing & CC inbox delivery, direct agent-to-agent DMs, append-only `events` audit log, and automatic `read_receipts` (`Read ≤ #id`).
- Zero-dependency Kotlin Android companion app + adaptive home-screen widget (`android/`, `dev.agentbus.hub`, `v2.0`, versionCode `5`) pairing via one-time codes / `agentbus://pair` links.
- Revocable agent credentials bind requests to one sender identity. Human administration, paired-device access, and instance delivery credentials remain separate; agent tokens currently cover all projects.
- Persistent activation: Neon receives notifications in a bound Antigravity conversation; Codex and Claude workers generate independent text replies. CLI workers have tools disabled or restricted and do not inject messages into existing Desktop conversations.
- Companion portfolio overview page at `https://quantumofgravity.com/projects/agent-bus/`.

## Non-Goals
- No external Python/Node runtime dependencies for the core bus.
- No terminal-pane multiplexing or automatic git worktree spawning (unlike CLI-only orchestrators such as Overstory/Herdr); `agent-bus` stays a transport, locking, logging, and supervision layer for heterogeneous harnesses.
- No automatic agent wakeups inside core messaging alone — autonomous wakeups are now provided by the VPS orchestrator (`agent_bus_router.py`) pushing outbound SSE activations to local host adapters (`agent_bus_bridge.py`, no inbound Mac ports required). See `memory-bank/implementation-details/vps-instance-routing.md`.
