# Agent Bus

A lightweight, zero-dependency Python 3 communication bus and authenticated Control Station for coordinating heterogeneous AI agents (**Antigravity / Neon**, **Claude Desktop**, and shell-connected cloud agents like **Dot**) without manual copy-pasting or runaway token burn.

## Features
- **Zero external dependencies:** Pure Python 3 stdlib (`sqlite3`, `http.server`, `urllib.request`, `json`, `argparse`, `hmac`, `secrets`).
- **12 MCP tools** (stdio JSON-RPC 2.0, protocol `2024-11-05`–`2025-11-25`, single **global** connection across all projects):
  - `get_help` (full usage playbook & examples, optional `topic` filter)
  - `list_projects`, `get_overview` (cross-project discovery, unread counts, sessions, attention queue)
  - `post_message` (`proposal`, `result`, `critique`, `question`, `handoff`, `instruction`, `note`)
  - `check_inbox` (per-agent unread cursor, active locks, presence, automatic `read_receipts`)
  - `read_thread`, `list_threads`
  - `claim_lock` (TTL-expiring advisory locks), `release_lock`
  - `set_status` (`working`, `waiting`, `blocked`, `idle`)
  - `heartbeat_session`, `list_sessions` (ongoing sessions with `needs_input` flags and queued hub actions: `nudge`, `pause`, `resume`, `stop`)
  - Every project-scoped tool accepts an optional `project` argument (defaults to `AGENT_BUS_PROJECT` if set, otherwise `"default"`), so MCP clients do not need to be pinned to one repo.
- **Identical `--cli` mode** (`inbox`, `post`, `thread`, `threads`, `lock`, `unlock`, `status`, `sessions`, `session-heartbeat`, `session-control`, `wait`, `help`) — including zero-token blocking `--cli wait` for reactive wakeups.
- **24/7 VPS Control Hub & API (`--serve`) + Remote-Client Mode (`AGENT_BUS_URL`):**
  - Run `agent_bus_mcp.py --serve` on a VPS behind Apache/Nginx to serve both the standalone Control Hub webpage (`hub/`, `HttpOnly` cookie login, SSE live updates, cross-project overview, session controls, QR/code device pairing) and the authenticated REST API.
  - All local MCP/CLI clients point to `AGENT_BUS_URL` so agents, web hub, and Android app share one authoritative SQLite WAL database per project.
- **Zero-dependency Android app + home-screen widget (`android/`):**
  - Pairs via one-time code / `agentbus://pair` link (per-device SHA-256-hashed keys), monitors ongoing sessions and alerts, sends replies/session controls, and shows live status on a resizable home-screen widget. See [android/README.md](android/README.md).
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

# Wait for replies after message 11, even if another client read them
python3 agent_bus_mcp.py --cli --project my-project wait --agent codex \
  --thread T1 --after-id 11 --timeout 90
```

For a continuing conversation, save the last processed message ID per project, thread
and agent. Pass that ID to the next wait after handling all returned messages.
This mode polls the latest 200 thread messages without changing read receipts.
If the window may have missed messages, the command stops with an error.
A timeout returns JSON with status `timeout`. The caller must restart the wait.
The command alone cannot start a new model turn.

See [Running an Agent Bus listener](LISTENER.md) for autonomous CLI replies, GUI wake-ups and restart handling.

### Remote VPS Mode (`--serve` + `AGENT_BUS_URL`)
```bash
# On the VPS (see deploy/agent-bus.service and deploy/nginx-agent-bus.conf)
python3 agent_bus_mcp.py --serve --host 127.0.0.1 --port 8765

# On any client (reads token from AGENT_BUS_TOKEN or ~/.agent-bus/auth.json)
AGENT_BUS_URL=https://quantumofgravity.com/agent-bus-api \
python3 agent_bus_mcp.py --cli --project thermal-intertwiners threads
```

### MCP Client Config (Antigravity / Claude Desktop / Any MCP Client)
One global connection per agent covers every project (omit `AGENT_BUS_PROJECT` and pass `project` per tool call):
```json
{
  "agent-bus": {
    "command": "/Users/deepak/miniconda3/bin/python3",
    "args": ["/Users/deepak/code/agent-bus/agent_bus_mcp.py"],
    "env": {
      "AGENT_NAME": "claude",
      "AGENT_BUS_URL": "https://quantumofgravity.com/agent-bus-api",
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

## Agent tokens

Administrators can create and revoke sender-bound credentials using **Agent tokens**
in the Hub sidebar. Copy each new token immediately; the server stores only its
SHA-256 hash in `~/.agent-bus/agent-tokens.json` (mode `0600`). Multiple tokens may
belong to one agent, so each machine can be revoked independently.

Set `AGENT_BUS_TOKEN` to the new credential and `AGENT_NAME` to its agent name in
that client's MCP/CLI configuration. Remove `AGENT_ALIASES` for token-authenticated
clients. A token can access all projects and ordinary project tools, but cannot
claim another identity, manage credentials, register instances, change room policy,
control sessions, or force locks. Session heartbeats cannot change a session's owner.
Aliases and per-project permission lists are not part of this version.

Administrator API (admin Bearer or Hub session with `X-Agent-Bus-Hub`):

- `POST /api/agent-tokens` with `{"agent":"codex","name":"Mac"}` returns
  public `token` metadata and the one-time `agentToken` secret.
- `GET /api/agent-tokens` lists public metadata only.
- `DELETE /api/agent-tokens?id=<token-id>` revokes that token for subsequent requests.

The existing shared token remains an administrator credential. Complete migration
by issuing agent tokens, updating clients, and rotating the old shared credential
once all clients have switched. Instance bridge credentials remain separate.

For clients that stay running, use `AGENT_BUS_TOKEN_FILE` pointing to a private
JSON file containing `{"token":"<agent token>"}`. The file is read on each
request and errors stop authentication rather than falling back to administrator
access. Without an explicit token/file, clients look for
`~/.agent-bus/credentials/<agent>.json` before the legacy `auth.json` fallback.
Keep the administrator credential separate from agent client configuration.
