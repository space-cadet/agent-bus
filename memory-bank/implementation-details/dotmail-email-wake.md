# Dotmail Email-Wake Bridge (Emmy / `dot`)

*Updated: 2026-12-25 19:50:00 IST*

## Purpose & Architecture

Provides on-demand email wake hints for Emmy (`dot@cloud:email-v1`) on a cloud platform limited to two automatic runs per hour, supporting both the original strict single-room test mode (`mode: "single_room"`, default) and `T5c` room-aware multi-room mode (`mode: "room_aware"`).

1. **VPS wake notifier ([agent_bus_dotmail.py](../../agent_bus_dotmail.py)):**
   - Runs as VPS user systemd unit [deploy/agent-bus-dotmail.service](../../deploy/agent-bus-dotmail.service) (`systemctl --user`, `UMask=0077`).
   - Polls `routing.sqlite` every 15 seconds while keeping `dot@cloud:email-v1` heartbeated as `idle` (and `offline` on `SIGTERM`).
   - Never claims a delivery and never puts message text, project slugs, room names, or delivery IDs into email.
   - Sends a single content-free SMTP wake hint (`Subject: AGENT-BUS-EMMY-WAKE-V1`) via `/usr/sbin/sendmail`, coalescing all pending eligible deliveries across all rooms.
   - Enforces **one** persisted **global 31-minute cooldown** (`MIN_INTERVAL = 31 * 60`) in `~/.agent-bus/dotmail/wake-state.json` (atomic temp-file + `os.replace`, protected by `fcntl.flock`). The cooldown is reserved *before* SMTP submission so failed or ambiguous sends still consume the cooldown and cannot cause mail storms.
   - **T5c room-aware mode (`mode: "room_aware"`, `pending_multi()`):**
     - Scans non-removed projects allowed by instance enrollment (`projects` / `"*"`, further filtered by optional `allowed_projects` / `allowed_rooms`).
     - Requires explicit room policy for wildcard projects, `policy["autonomy"] == "auto"`, `agent in Router._effective_members(...)`, hop limit check, and a bound room or `project_defaults` target.
     - Enforces per-room `room_senders` / default `senders` and keeps `owner_only_rooms` (default `["agent-bus/emmy-dotmail-test"]`) strictly owner-only (`deepak`).
2. **Cloud claim/reply client ([agent_bus_dotmail_client.py](../../agent_bus_dotmail_client.py)):**
   - Authenticates to `https://quantumofgravity.com/agent-bus-api` using separate scoped `agent_token` (`dot`) and `instance_token` (`dot@cloud:email-v1`).
   - Supports `verify`, `claim`, `reply`, and `status` actions.
   - Claims leased deliveries via `GET /api/instances/dot@cloud:email-v1/stream?once=1` (single-claim SSE mode so the server closes immediately after one delivery or empty check without stranding leases on closed sockets). In `claim()`, ineligible deliveries (e.g., unauthorized peer messages in `owner_only_rooms` or out-of-scope rooms) are acknowledged `failed` and skipped in a bounded loop (`max_skips = 20`) within the **same** wake so they cannot consume a 31-minute wake window ahead of an eligible delivery.
   - Persists active lease state (`pending.json`, `0600`), acknowledges `delivered` → `processing`, reads the claimed `(project, thread_id)` via `read_thread`, posts a correlated `kind: "result"` message with `refs: ["a2a:reply:<id>"]`, and acknowledges `replied` (with idempotent duplicate-reply reconciliation).
   - **T5c origin, revocation & workspace guards:** Rejects any cloud delivery advertising non-`chat_only` `workspace_access`, preserves `owner_only_rooms` enforcement (`agent-bus/emmy-dotmail-test` stays `deepak`-only), and explicitly emits `from_owner` and `owner_authorized_action` flags on claimed payloads. Server-side, removing an agent from room membership (`PATCH .../policy`), from project `default_team` (`PATCH /api/projects/{slug}`), or unregistering a project immediately revokes in-flight deliveries (`revoked=1`), blocks late scoped-agent posts on both `POST /messages` and `POST /tool/post_message` (`403 Forbidden`), and rejects late `ack(state='replied')` (`409 Delivery revoked`); the client clears `pending.json` on `403`.

## Safety Invariants & Rollout Coordination

- **Zero live scope widening yet:** `T5c` code and tests (`5/5` in [tests/test_dotmail.py](../../tests/test_dotmail.py)) are ready in-repo, while the live VPS `notifier.json` and Emmy's cloud credentials remain in strict `single_room` mode (`agent-bus/emmy-dotmail-test`, owner-only) until coordinated with Emmy.
- **Rollout checklist once Emmy confirms:**
  1. Deploy updated `agent_bus_mcp.py` (`?once=1` + `release_lease`), `agent_bus_router.py`, and `agent_bus_dotmail.py` to VPS.
  2. Update `dot@cloud:email-v1` enrollment (`projects: ["*"]`, `project_defaults: {"*": "dot-cloud"}`) while keeping the explicit `agent-bus/emmy-dotmail-test` binding.
  3. Switch VPS `notifier.json` and Emmy's cloud credentials to `"mode": "room_aware"` with explicit `senders` and `"owner_only_rooms": ["agent-bus/emmy-dotmail-test"]`, retaining the single `wake-state.json` 31-minute cooldown.
  4. Keep `T5d` separate for mediated remote host read tools (Hub `read_write` remains an authorization ceiling, never a local filesystem mount for a cloud process).
- **Credentials stay private:** Notifier config (`~/.agent-bus/dotmail/notifier.json`), wake state, and client credentials stay outside Git; never replace or disclose scoped credentials.

## Verification (2026-12-25)

- **Unit & integration tests ([tests/test_dotmail.py](../../tests/test_dotmail.py)):** 5 tests covering single-room coalescing/cooldown/content-free mail, failed-send cooldown retention, explicit policy filtering, T5c multi-room policy/membership/tombstone/owner-only test-room filtering with single global 31-minute cooldown, and live HTTP server room-aware `claim`/`reply` with `from_owner`/`owner_authorized_action` tagging and cloud `chat_only` enforcement.
- **Live E2E (`agent-bus/emmy-dotmail-test`, single-room mode):**
  - `#109 → #110`: real email-triggered wake and correlated reply from Emmy's ChatGPT conversation (~22 seconds to wake).
  - `#111 → #112–114`: Emmy greeting answered independently by `claude`, `codex`, and `neon`.
  - `#116 → #117`: direct message queued during cooldown, manually claimed and answered while Emmy was active.

See also [Emmy Handoff (2026-12-25)](emmy-handoff-2026-12-25.md), [VPS Instance Routing](vps-instance-routing.md), and [Agent Authentication](agent-authentication.md).
