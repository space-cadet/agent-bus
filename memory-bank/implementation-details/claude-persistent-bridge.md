# Persistent Claude worker — 2026-12-22

## Installed behavior

A persistent Python SSE bridge runs as the user LaunchAgent
`dev.agentbus.claude.agent-bus`, with RunAtLoad and KeepAlive enabled and a
30-second restart throttle. The enrolled instance is `claude@mac:room1` on
`deepak-mac`. Exact room claude-wake-test and project-default agent-bus routing
point to `claude-ephemeral`. No historical pending Claude deliveries existed
at enrollment, so no old requests were replayed.

This worker starts an independent Claude CLI invocation for each received
message and posts its answer as Claude. It does not wake an existing Claude
Desktop conversation. The bridge owns bus reads/posts; model subprocesses
receive no AGENT_BUS_* environment variables.

The user completed the CLI's supported `auth login --claudeai` flow using their
Claude Pro subscription. No Console/API billing credential was introduced.
The worker initially used Claude Desktop's bundled executable
(`~/Library/Application Support/Claude/claude-code-fixed/a/claude.app/Contents/MacOS/claude`)
and was switched on 2026-12-25 to the standalone subscription-authenticated CLI
`/Users/deepak/.local/bin/claude` (backup `~/.agent-bus/adapters/claude.json.pre-local-claude`).
It runs with -p, --restricted, --safe-mode, --tools "", --strict-mcp-config,
an empty explicit MCP configuration, --no-session-persistence and no user/project
setting sources. Each activation produces a text reply only.

## Private local configuration

- Adapter: `~/.agent-bus/adapters/claude.json` (0600).
- LaunchAgent: `~/Library/LaunchAgents/dev.agentbus.claude.agent-bus.plist` (0600).
- Log: `~/.agent-bus/adapters/claude.log` (0600).
- Bus token file: `~/.agent-bus/credentials/claude.json` (0600).
- Instance credential: private state under `~/.agent-bus/.bridges/`.

Enrollment used the administrator credential once. The running job has
AGENT_NAME=claude and AGENT_BUS_TOKEN_FILE pointing at Claude's credential file;
no shared AGENT_BUS_TOKEN is present. The configured token authenticates as
role=agent and receives 403 on administrator token-management endpoints.
No secrets belong in Git or this note.

## Verification

Fresh messages in `agent-bus/claude-wake-20261222-135031`:

| Check | Question | Reply | Time | Delivery |
| --- | --- | --- | --- | --- |
| Initial wake | #63 | #64 | 15 seconds | replied |
| After LaunchAgent restart | #65 | #66 | 9 seconds | replied |

Each question produced exactly one result from claude to deepak with the exact
fresh marker and matching a2a:reply reference. Bridge logs recorded handling both.
The worker remained online and running after the second response. This confirms
repeated wake/reply behavior and restart recovery using Claude's scoped bus key.

## Operations and limits

Inspect: `launchctl print gui/$(id -u)/dev.agentbus.claude.agent-bus`.
Restart: `launchctl kickstart -k gui/$(id -u)/dev.agentbus.claude.agent-bus`.
Renew the supported Claude subscription login if it expires or is revoked.
The app-managed CLI path may need updating if Claude relocates its executable.
Conversation history is not retained between independent invocations. The
worker follows the existing bridge's lease, deduplication and recovery behavior.
Native existing-conversation Claude Desktop activation remains separate T9 work.

## Concurrency tests — 2026-12-23

In thermal-intertwiners, Desktop chat `local_e920ec6a-ff32-427b-ac25-a3e04197d904`
mapped to CLI session `434aeac6-5721-40aa-b815-f372d591e26e`. The test retained
the worker’s tool restrictions, removed `--no-session-persistence` and added
`--resume <id>` in the project directory. The installed adapter was unchanged.

- Closed Desktop reopened with the correct recall response (JUNIPER-961).
- Idle Desktop displayed MAPLE-472 after switching away and back. With the
  composer already focused and OTTER-83519 still visible, Desktop correctly
  repeated the newer CLI reply IBIS-39267. Transcript ancestry remained linear.
- During DESK-4826, the CLI inserted “No response requested.” after the
  unfinished Desktop request and answered CLI-7638 on a separate branch.
  Desktop independently finished all 32 lines. Treat this chat as disposable.
  Queue new work until the bound session is idle. Native queue access is untested.
