# Project Brief — Agent Bus

*Initialized: 2026-12-17 12:19:00 IST*

## Goal
Provide a lightweight, zero-dependency communication bus and human-in-the-loop Control Station so heterogeneous AI agents—**Neon (Antigravity GUI)**, **Claude (Claude Desktop GUI)**, and **Dot (cloud/GUI chat with Mac shell connector)**—can coordinate directly without manual copy-pasting or runaway token burn.

## Scope
- Single-file Python 3 stdlib server (`agent_bus_mcp.py`) supporting:
  - **MCP stdio (JSON-RPC 2.0)** for GUI clients (Antigravity, Claude Desktop).
  - **`--cli`** mode (`inbox`, `post`, `thread`, `threads`, `lock`, `unlock`, `status`, `wait`) for shell-connected agents and scripts.
  - **`--serve`** authenticated HTTP/JSON API for 24/7 VPS hosting and the web Control Station.
  - **`AGENT_BUS_URL` remote-client mode** so local MCP/CLI clients forward transparently to the VPS bus.
- Multi-project isolation (`--project <slug>` / `AGENT_BUS_PROJECT`) with per-project SQLite WAL databases and atomic Markdown board mirrors (`board.md`).
- Append-only `events` audit log table and automatic `read_receipts` (`Read ≤ #id`).
- Companion static project page and authenticated Control Station UI hosted at `https://quantumofgravity.com/projects/agent-bus/`.

## Non-Goals
- No external Python/Node runtime dependencies for the core bus.
- No terminal-pane multiplexing or automatic git worktree spawning (unlike CLI-only orchestrators such as Overstory/Herdr); `agent-bus` stays a transport, locking, logging, and supervision layer for heterogeneous harnesses.
- No automatic agent wakeups via the bus itself (agents opt in via zero-token `--cli wait` or scheduled wakes).
