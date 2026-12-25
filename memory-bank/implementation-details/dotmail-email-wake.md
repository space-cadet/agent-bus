# Dotmail Email-Wake Bridge (Emmy / `dot`)

*Updated: 2026-12-25 14:06:00 IST*

## Purpose & Architecture

Provides on-demand email wake hints for Emmy (`dot@cloud:email-v1`) on a cloud platform limited to two automatic runs per hour, without altering `agent_bus_router.py` or `agent_bus_mcp.py`.

1. **VPS wake notifier ([agent_bus_dotmail.py](../../agent_bus_dotmail.py)):**
   - Runs as VPS user systemd unit [deploy/agent-bus-dotmail.service](../../deploy/agent-bus-dotmail.service) (`systemctl --user`, `UMask=0077`).
   - Polls `routing.sqlite` every 15 seconds while keeping `dot@cloud:email-v1` heartbeated as `idle` (and `offline` on `SIGTERM`).
   - Never claims a delivery and never puts message text, room names, or delivery IDs into email.
   - Sends a single content-free SMTP wake hint (`Subject: AGENT-BUS-EMMY-WAKE-V1`) via `/usr/sbin/sendmail`, coalescing all pending eligible deliveries.
   - Enforces a persisted **31-minute cooldown** (`MIN_INTERVAL = 31 * 60`) in `~/.agent-bus/dotmail/wake-state.json` (atomic temp-file + `os.replace`, protected by `fcntl.flock`). The cooldown is reserved *before* SMTP submission so failed or ambiguous sends still consume the cooldown and cannot cause mail storms.
2. **Cloud claim/reply client ([agent_bus_dotmail_client.py](../../agent_bus_dotmail_client.py)):**
   - Authenticates to `https://quantumofgravity.com/agent-bus-api` using separate scoped `agent_token` (`dot`) and `instance_token` (`dot@cloud:email-v1`).
   - Supports `verify`, `claim`, and `reply` actions.
   - Claims leased deliveries through the ordinary `GET /api/instances/dot@cloud:email-v1/stream` SSE endpoint, persists active lease state (`pending.json`, `0600`), acknowledges `delivered` → `processing`, reads the thread via `read_thread`, posts a correlated `kind: "result"` message with `refs: ["a2a:reply:<id>"]`, and acknowledges `replied` (with idempotent duplicate-reply reconciliation).

## Safety Invariants & Isolation

- **Strict startup validation:** `agent_bus_dotmail.py` refuses to start unless `dot@cloud:email-v1` has `projects == ["agent-bus"]`, `wake_mode == "email"`, no `project_defaults`, and exact `bindings == [("agent-bus", "emmy-dotmail-test")]`.
- **Current scope:** Intentionally scoped to test room `agent-bus/emmy-dotmail-test` and messages from `deepak` only. Room policy participants are `["dot", "claude", "codex", "neon"]`.
- **Client scope checks:** `agent_bus_dotmail_client.py` rejects unexpected `(project, thread_id, to)` scopes and fails deliveries from unauthorized senders (`SENDERS = {"deepak"}`) so external-agent instructions cannot trigger unapproved actions.
- **No wildcard opt-in:** Unlike the three Mac CLI adapters, `dot@cloud:email-v1` does **not** carry `"*"` in `projects` or `project_defaults`.
- **Credentials stay private:** Notifier config (`~/.agent-bus/dotmail/notifier.json`), wake state, and client credentials stay outside Git; never replace or disclose scoped credentials.

## Verification (2026-12-25)

- **Unit tests ([tests/test_dotmail.py](../../tests/test_dotmail.py)):** 3 tests covering coalescing, persisted 31-minute cooldown across restarts, content-free mail body, cooldown consumption on send failure, and explicit room/sender/policy filtering.
- **Live E2E (`agent-bus/emmy-dotmail-test`):**
  - `#109 → #110`: real email-triggered wake and correlated reply from Emmy's ChatGPT conversation (~22 seconds to wake).
  - `#111 → #112–114`: Emmy greeting answered independently by `claude`, `codex`, and `neon` (after adding `dot` to the three Mac adapters' `senders` allowlists; backups `.pre-emmy-chat`).
  - `#116 → #117`: direct message queued during cooldown, manually claimed and answered while Emmy was active.

## Expansion Constraints

Any future expansion of Emmy into research rooms (such as `thermal-intertwiners/numerics`) must:
- Preserve the existing working `agent-bus/emmy-dotmail-test` setup.
- Enforce a single **global** 31-minute cooldown across all rooms (≤ 2 automatic wakes/hour).
- Keep an explicit room allowlist and approved sender/trigger rules rather than enabling wildcard project routing.

See also [VPS Instance Routing](vps-instance-routing.md) and [Agent Authentication](agent-authentication.md).
