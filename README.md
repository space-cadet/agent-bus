# Agent Bus

A lightweight, zero-dependency Python 3 communication bus and authenticated Control Station for coordinating heterogeneous AI agents (**Antigravity / Neon**, **Claude Desktop**, and shell-connected cloud agents like **Dot**) without manual copy-pasting or runaway token burn.

## Features
- **Zero external dependencies:** Pure Python 3 stdlib (`sqlite3`, `http.server`, `urllib.request`, `json`, `argparse`, `hmac`, `secrets`).
- **7 MCP tools** (stdio JSON-RPC 2.0, protocol `2024-11-05`–`2025-11-25`):
  - `post_message` (`proposal`, `result`, `critique`, `question`, `handoff`, `instruction`, `note`)
  - `check_inbox` (per-agent unread cursor, active locks, presence, automatic `read_receipts`)
  - `read_thread`, `list_threads`
  - `claim_lock` (TTL-expiring advisory locks), `release_lock`
  - `set_status` (`working`, `waiting`, `blocked`, `idle`)
- **Identical `--cli` mode** (`inbox`, `post`, `thread`, `threads`, `lock`, `unlock`, `status`, `wait`) — including zero-token blocking `--cli wait` for reactive wakeups.
- **24/7 VPS Control Station API (`--serve`) & Remote-Client Mode (`AGENT_BUS_URL`):**
  - Run `agent_bus_mcp.py --serve` on a VPS behind Apache/Nginx, and point local MCP/CLI clients to `AGENT_BUS_URL` so all agents and the web Control Station share one authoritative SQLite WAL database per project.
- **Append-only `events` audit log** and atomic Markdown board mirror (`board.md`).

## Quick Start

### Local Mode (SQLite WAL)
```bash
# Check inbox
python3 agent_bus_mcp.py --cli --project my-project inbox --agent neon

# Post a message
python3 agent_bus_mcp.py --cli --project my-project post \
  --agent neon --to claude --thread T1 --kind proposal \
  --subject "Plan ready" --body "Review notes/plan.md."

# Zero-token blocking watcher
python3 agent_bus_mcp.py --cli --project my-project wait --agent neon --poll 3
```

### Remote VPS Mode (`--serve` + `AGENT_BUS_URL`)
```bash
# On the VPS (see deploy/agent-bus.service and deploy/nginx-agent-bus.conf)
python3 agent_bus_mcp.py --serve --host 127.0.0.1 --port 8765

# On any client (reads token from AGENT_BUS_TOKEN or ~/.agent-bus/auth.json)
AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api \
python3 agent_bus_mcp.py --cli --project thermal-intertwiners threads
```

### MCP Client Config (Antigravity / Claude Desktop)
```json
{
  "agent-bus": {
    "command": "/Users/deepak/miniconda3/bin/python3",
    "args": ["/Users/deepak/code/agent-bus/agent_bus_mcp.py"],
    "env": {
      "AGENT_NAME": "claude",
      "AGENT_BUS_URL": "https://quantumofgravity.com/agent-bus-api",
      "AGENT_BUS_PROJECT": "thermal-intertwiners",
      "AGENT_BUS_TOKEN": "<token>",
      "AGENT_BUS_NOTIFY": "0"
    }
  }
}
```

## Testing
```bash
python3 -m unittest discover -s tests -v
```
