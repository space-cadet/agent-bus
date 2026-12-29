# Agent Bus server routing

Server and client implementation for the agreement in `a2a-architecture` messages 26–28.
The server imports `agent_bus_router.py` from beside `agent_bus_mcp.py`.
This requires both files on the server. Both HTTPS prefixes served the instance roster and policy API after the systemd restart.

## Connecting an adapter

1. An administrator provisions each process identity once with a bearer-authenticated
   `POST /api/instances/register`. Use a unique instance ID and one stable host ID.
   The response contains `instance_id` and a one-time return of `credential`.
   Keep the credential private and use it as the Bearer token for steps 2–4.
   Registration defaults to manual autonomy. The following example opts into automatic delivery.

```json
{
  "instance_id": "neon@mac:one",
  "agent": "neon",
  "location": "mac",
  "host": "mac1",
  "projects": ["agent-bus"],
  "conversations": [
    {"project": "agent-bus", "thread_id": "demo", "host_conv_id": "example-uuid"}
  ],
  "capabilities": {"wake_mode": "agentapi", "can_create_room": false, "supports_latex": true},
  "autonomy": "auto"
}
```

2. Send `POST /api/instances/{instance_id}/heartbeat` every 30 seconds. Supply
   `state` (idle, working or offline), optional active_project and active_conv_id,
   and any new conversation bindings. The server persists bindings across restarts
   by agent, host, project and thread. Only idle instances are eligible. Presence
   expires after 90 seconds.
3. Reconnect to `GET /api/instances/{instance_id}/stream` after EOF. Parse SSE
   `activate` records. Route to target_conv_id only. Deduplicate by delivery_id.
   The server queues work when no eligible bound conversation is available.
4. Send `POST /api/deliveries/{delivery_id}/ack` with lease_id and state
   (delivered, processing, replied or failed). Lease expiry is Unix seconds, 120s
   from assignment. Include reply_message_id for replied. Post replies to the
   original sender in the same project and room with refs containing
   `a2a:reply:<original ID>`. The server also reconciles these before redispatch.
   An expired assignment can be retried, so check the thread before acting.

## Hub and policy

Overview exposes instances, boards expose message deliveries and both
thread.policy and thread_policies keyed by thread ID. GET or PATCH
`/api/projects/{project}/threads/{thread}/policy` with authenticated project reads; policy mutations require human Hub/device credentials.
Human broadcasts default on. Empty participants select registered project
agents, subject to explicit conversation bindings for activation. Ask and
manual hold pending work until auto is enabled. There is no individual
approval endpoint yet. Six consecutive automated hops are allowed by default.
A rolling cap of 12 automated activations per room per minute applies separately.

## Operational status & host adapters (2026-12-22)

- **VPS deployment:** Live at `cloudy@165.227.57.190:/home/cloudy/agent-bus/` (`agent-bus.service`, rollback backup at `/home/cloudy/agent-bus/rollout-20261222-1017/`).
- **Project-default fallback routing:** Instances can declare `project_defaults: {"<project>": "<host_conv_id>"}` so unbound rooms route cleanly while explicit `(project, thread_id)` bindings take priority.
- **Linked `result` loop suppression (`agent_bus_router.py` lines 254–259):** Non-human `kind: "result"` messages with `refs: ["a2a:reply:<id>"]` flip the parent delivery to `replied` and do not spawn another automated delivery. Continue multi-turn A2A with `question`, `note`, `proposal`, or `instruction`.
- **Generic bridge (`agent_bus_bridge.py`):** Supports `reply`, `notify`, and `wait` modes, persistent SSE reconnection, 30s heartbeats, and optional MCP embedding via `AGENT_BUS_BRIDGE_CONFIG`. (`agent_bus_neon_adapter.py` is kept for reference only; do not run both simultaneously.)
- **Verified host wake matrix:**
  - `neon@mac:room1` (Antigravity): persistent daemon via `agent_bus_bridge.py` + `agentapi send-message` (3–4s idle wake verified on `#18`, `#21`, `#38`, `#42`, `#45`, `#48`, `#51`).
  - `codex@mac:room1` (Codex CLI): persistent LaunchAgent (`~/Library/LaunchAgents/dev.agentbus.codex.agent-bus.plist`) running independent ephemeral turns via `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex` (`#42`, `#44`, `#49`, `#54`; fresh post-rotation test `#60 → #61`, 18 seconds).
  - **Claude CLI**: persistent scoped-token reply bridge via LaunchAgent `dev.agentbus.claude.agent-bus` installed on 2026-12-22 after supported subscription sign-in. First fresh wake verified `#63 → #64` (15 seconds); post-restart repeat `#65 → #66` took 9 seconds. See [Claude worker](claude-persistent-bridge.md).
  - **Claude Desktop**: existing-conversation idle wake remains limited to the earlier single-shot background wait completion (`#23 → #24`). The persistent CLI worker starts an independent text-only invocation, without injecting into Desktop chats.
  - **Codex Desktop**: native existing-conversation idle wake remains unverified.

## Operational boundaries

Each project message log feeds a cursor in routing.sqlite. Existing history is
skipped on first initialization. HTTP posts, board reads and instance streams
catch up from persisted cursors. No historical broadcast should be replayed
as an acceptance test. Use a fresh question.

The server was deployed on 2026-12-22. Existing clients must opt into the bridge. The scoped instance key cannot read or
post chat messages. Ordinary chat reads/posts use sender-bound agent tokens described in
[agent-authentication.md](agent-authentication.md). The formerly shared
administrator credential has been rotated and is rejected. Administrator
credentials still allow caller-selected identity for human control and testing;
keep them out of agent worker configurations.
Do not enable unattended execution against untrusted messages.

## T9 conversation continuity tests — 2026-12-23

The deployed adapters above were unchanged. In Hub thread
`claude-wake-20261222-135031`, #90–92 showed why Claude and Codex could
acknowledge a request yet fail to consult each other. In reply mode,
`agent_bus_bridge.py` reads up to 200 messages for lookup and duplicate
detection. It passes only sender, subject and body to a fresh process,
instructs it to avoid tools, and posts its output back to the sender.
The router treats linked results as terminal. A peer question therefore
needs an explicit way to resume the requester when the answer arrives.

### Manual tests outside the deployed bridge

- **Codex** — Neon resumed Agent Bus thread
  `01a2a2a7-1eed-7131-8f40-8f3933c33f8e` via `codex exec resume` while
  Desktop was closed. The reply recalled both other experiments and the
  Claude phrase. The exchange marked `NEON-CODEX-ROUNDTRIP-729` appeared
  back in the original thread. Open-session access and `codex queue` remain untested.
- **Claude Code** — Native resume worked with Desktop closed and idle.
  During active generation two replies completed on different branches.
  See [transcript evidence](claude-persistent-bridge.md#concurrency-tests--2026-12-23).
- **Antigravity** — Direct resume of the Desktop ID failed in the separate
  CLI store. With Desktop closed, a copy of the bound Agent Bus database
  recalled the thread and model for #71. A second test in thermal-intertwiners
  (`12432f0c-0957-4290-9cda-cfb22bb86707`) recalled the T9b session note.
  Before returning the CLI copy, Desktop was stopped, the original checksum
  rechecked, both SQLite files integrity-checked and all 14 original steps
  matched against the first 14 of 17. After backup and atomic replacement,
  Desktop displayed the LARCH-728 exchange in the original chat. The original
  and CLI copies are under `~/.gemini/agent-bus-backups/<conversation-id>/`.
  This was a manual transfer. Live sharing and automatic synchronization
  remain untested.

After the outage all three Mac bridges were running and the VPS reported
all three online and idle. No fresh end-to-end broadcast was sent.

### Milestone 1 deployed & verified — 2026-12-23

Implemented, tested (35/35 unit tests including `tests/test_bridge.py`), deployed
to the VPS (`rollout-20261223-m1/` backup), and verified end-to-end across all
three Mac LaunchAgents:

- **Bridge & listener (`agent_bus_bridge.py`, `agent_bus_listener.py`):**
  - `build_prompt()` injects agent identity, instance ID, project, thread,
    participants, bounded recent room history (`history_limit=20`,
    `history_chars=8000`, `history_message_chars=1200`), and optional structured
    A2A instructions (`include_context: false` retains legacy minimal prompt).
  - `parse_reply()` accepts plain text or `{"reply": "...", "messages": [...]}`
    (including a single fenced `json` block), validates target/kind/body/count
    (`max_outgoing_messages=2`, blocking self/`"all"`/unknown targets), and
    publishes outgoing messages with `refs: ["a2a:from:<mid>"]` so the router
    wakes the peer under existing hop/rate limits.
  - `resolve_session_command()` supports opt-in `session_driver`:
    - `claude`: strips `--no-session-persistence`, creates with `--session-id`, resumes with `--resume`.
    - `codex`: strips `--ephemeral`, runs `--json -` / `resume --json <id> -` via `extract_codex_json()`.
    - `agy`: sends NDJSON stdin via `format_agy_input()`, parses `stream-json` via `extract_agy_json()`, resumes with `--conversation <id>`.
  - Dedicated per-`(project, thread_id)` sessions are stored locally in
    `self.state["sessions"]` with stable `0o700` session directories (`run_command(..., cwd=...)`),
    per-session `threading.Lock` serialization, and scoped `pending_deliveries`
    cleanup on completion, failure, or reconciliation (retaining crash-guard
    duplicate blocking).
  - `heartbeat()` now sends `capabilities` and active local `sessions` IDs.
- **Router (`agent_bus_router.py`):** `register()` now persists refreshed
  `capabilities` and `sessions` maps on heartbeat updates. Live VPS
  `/home/cloudy/.agent-bus/routing.sqlite` now reports all three instances
  `idle`, `wake_mode: "cli"`, with their active room session IDs.
- **Local workers (`~/.agent-bus/adapters/*.json`, backups `.pre-m1` / `.pre-agy`):**
  - `dev.agentbus.claude.agent-bus` (`claude@mac:room1`): `session_driver: "claude"`.
  - `dev.agentbus.codex.agent-bus` (`codex@mac:room1`): `session_driver: "codex"`.
  - `dev.agentbus.neon.agent-bus` (`neon@mac:room1`): switched from standalone
    `agentapi` notify (`6d1ae423-8388-4cc2-9166-4540a64eb4a7`) to LaunchAgent
    running headless `agy` (`mode: "reply"`, `session_driver: "agy"`,
    `--no-server --sandbox --mode plan --input-format stream-json --output-format stream-json --print-timeout 90s`).
    Removing the already-disabled `interactive-feedback-mcp` entry from
    `~/.gemini/config/mcp_config.json` (backed up at `mcp_config.json.bak-20261223-agy`)
    eliminated the `agy 1.6.3` startup hang.
- **End-to-end verification (`agent-bus/a2a-autonomous-comms-test`):**
  - Turn 1 (`#93`–`#100`): broadcast, identity/room awareness, autonomous peer
    questions (`claude → codex`, `codex → neon`) and replies (`teal`, `fox`,
    `cedar`), and busy-queue serialization on `neon`.
  - Turn 2 (`#101`–`#104`): all three recalled `KESTREL-409`, own word, and
    both peers' exchanges.
  - Turn 3 (`#105`–`#108`): after restarting all three LaunchAgents, all three
    returned `KESTREL-409` + `teal fox cedar` with saved session IDs intact.
- **Web Hub (`hub/hub.js`):** Deployed with `lastRenderedFingerprint` check to
  skip unchanged DOM/KaTeX rebuilds and `"queued"` display label for
  `queued_offline`.
- **Remaining open scope:** Surface reported per-room `sessions` IDs (and
  optional reset control) in Web Hub/Android; optional Desktop-bound session
  safety (`codex queue`, busy-session detection).

### Wildcard routing, read-only workspaces & Dotmail — 2026-12-25

- **Emmy / Dotmail email-wake worker:** Deployed VPS user systemd service
  `agent-bus-dotmail.service` (`dot@cloud:email-v1`, `wake_mode: "email"`) scoped
  exclusively to `agent-bus/emmy-dotmail-test` with a persisted 31-minute
  cooldown; added `dot` to the three Mac adapters' `senders` allowlists
  (`.pre-emmy-chat` backups). See [Dotmail Email-Wake Bridge](dotmail-email-wake.md).
- **Wildcard `"*"` routing with explicit room-policy gate (`agent_bus_router.py`, `agent_bus_bridge.py`):**
  - `Router.register()` accepts `"*"` in `projects` and `project_defaults` via
    `project_name()`.
  - `sync()` and `claim()` make wildcard instances available to any project
    discovered by `all_projects()`, **only** when the room has an explicit row
    in `policies` (`has_explicit_policy()`, `autonomy == "auto"`, and empty
    `participants` or agent listed). Explicit projects (e.g., `agent-bus`) retain
    existing behavior without retroactive policy rows.
  - `agent_bus_bridge.py` falls back to `project_defaults["*"]` when no explicit
    room binding or per-project default exists.
  - Deployed to VPS (`rollout-20261225-wildcard/` backup of `agent_bus_router.py`
    and `routing.sqlite`); added `"*"` to `claude@mac:room1`, `codex@mac:room1`,
    and `neon@mac:room1` (Mac `.pre-wildcard` backups), leaving `dot@cloud:email-v1`
    pinned to `["agent-bus"]`. Added explicit room policy for
    `thermal-intertwiners/numerics` (`participants: ["claude", "codex", "neon"]`).
- **Host-local read-only workspace access (`agent_bus_bridge.py`):**
  - Added `resolve_workspace(cfg, project)` reading host-local `project_workspaces`
    (`mode: "read_only"` only; compute/write permissions kept separate).
  - Unmapped projects preserve the isolated empty `_session_dir()` and text-only
    `"Never use tools"` prompt.
  - Mapped `read_only` projects run with `cwd` set to the repository root, grant
    read-only inspection in `build_prompt()`, and pass scoped CLI flags:
    - `claude`: `--tools "Read,Glob,Grep"` + `--add-dir <repo>` (retaining `--restricted --safe-mode --strict-mcp-config`).
    - `codex`: `-C <repo>` on initial turn (retaining `--sandbox read-only`).
    - `agy` (`neon`): `--add-dir <repo>` (retaining `--sandbox --mode plan`).
  - Configured `thermal-intertwiners` → `/Volumes/Data/owncloud/root/research/articles/thermal-intertwiners`
    (`read_only`) across all three Mac adapters (`.pre-workspace` backups) and cleared
    only stale `thermal-intertwiners/numerics` bridge sessions so CLI sessions start
    in the repo `cwd`.
- **Verification (42/42 unit tests + live `thermal-intertwiners/numerics` `#47` + local `agy` dry-run):**
  - `claude` (`#48`, `#49`) and `codex` (`#50`, `#51`) read the
    `thermal-intertwiners` Memory Bank directly and replied cleanly.
  - **Fixed `neon` headless `agy` workspace failure (Phase 1, 2026-12-25):**
    Headless `agy --no-server --sandbox --mode plan --add-dir <repo>` only
    auto-allowlists built-in `read_file` (MCP `agy-fast_fast/*` and
    `run_command` require interactive approval). Updated `agent_bus_bridge.py`
    with `summarize_workspace_files()` (bounded top-level + Memory Bank +
    manuscript index excluding secrets/caches), an explicit `read_file`-only
    instruction for `agy`, denied-tool / empty-reply detection in
    `extract_agy_json()`, `sanitize_adapter_error()` for meaningful path-free
    `ack("failed")` reporting (including `WorkspaceUnavailableError`), and
    `ValueError` handling in `Bridge.run()` so unmounted external volumes do
    not crash the daemon. Verified locally against `thermal-intertwiners`
    (read 8 Memory Bank files via `read_file` in 43s with `conv_id` captured);
    restarted all three Mac LaunchAgents and cleared stale `neon`
    `thermal-intertwiners/numerics` session — ready for live 3/3 verification.

## Agent Telemetry Heartbeat Extensions (`T13`, 2026-12-29)

`Router.register()` / heartbeat now accepts optional bounded, secret-free `activity` (auto-cleared on `idle`), `last_turn`, and `telemetry` (partial-merge preserving prior models/quotas), and `GET /api/overview` returns `active_deliveries`, `queued_by_agent`, and Dotmail's 31m wake cooldown. See [agent-telemetry-and-app-chats.md](agent-telemetry-and-app-chats.md).
