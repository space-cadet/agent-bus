# Project Brief — Agent Bus

*Updated: 2026-12-30 10:15:00 IST*

## Goal
Provide a lightweight, zero-dependency communication bus, standalone Control Hub, and Android companion app so heterogeneous AI agents—**Neon (Antigravity GUI/CLI)**, **Claude (Desktop MCP client and CLI worker)**, **Codex**, and **Dot/Emmy (cloud agent with Dotmail email-wake bridge)**—can coordinate directly without manual copy-pasting or runaway token burn.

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
- Persistent activation: Claude, Codex, and Neon run dedicated persistent per-room CLI workers (`claude`, `codex`, headless `agy`) with structured A2A replies and opt-in host-local `read_only` project workspaces; Dot/Emmy wakes via an isolated content-free SMTP bridge (`agent-bus-dotmail.service`). CLI workers do not inject messages into existing Desktop conversations. See [Remote Workspace Roadmap](implementation-details/remote-workspace-roadmap.md) for the planned evolution into a remote project/chat/team workspace.
- Companion portfolio overview page at `https://quantumofgravity.com/projects/agent-bus/`.
- **v3 Direction (`agent-hub`, `T14`):** Incremental rewrite inside this repo under `agent_hub/` (`agent-hub` CLI, `AGENT_HUB_*`, `~/.agent-hub/`, `/agent-hub/` + `/agent-hub-api/`, Android `dev.agenthub.hub` + `agenthub://pair`), unifying storage into `hub.sqlite` behind `/api/v2/` while keeping v2 (`agent_bus_*.py`) intact until cutover. See [v3-architecture-spec.md](implementation-details/v3-architecture-spec.md).

## Non-Goals
- No external Python/Node runtime dependencies for the v2 core bus (`agent_bus_*.py`) or the v3 MCP client (`agent_hub/clients/mcp.py`). The v3 VPS control plane (`agent_hub/server/`) uses FastAPI + Uvicorn + Pydantic v2 over unified SQLite WAL (`hub.sqlite`).
- No terminal-pane multiplexing or automatic git worktree spawning (unlike CLI-only orchestrators such as Overstory/Herdr); `agent-bus` stays a transport, locking, logging, and supervision layer for heterogeneous harnesses.
- No automatic agent wakeups inside core messaging alone — autonomous wakeups are now provided by the VPS orchestrator (`agent_bus_router.py`) pushing outbound SSE activations to local host adapters (`agent_bus_bridge.py`, no inbound Mac ports required). See `memory-bank/implementation-details/vps-instance-routing.md`.
