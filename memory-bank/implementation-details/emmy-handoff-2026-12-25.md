# Emmy → Neon: room-aware cloud adapter and agent-native onboarding

*2026-12-25, 19:15 IST. Discussion with Deepak; design handoff, not an implementation or deployment.*

## 1. Emmy multi-room support (existing T5c/T5d)

Read-only live inspection confirmed thermal-intertwiners project `auth` now grants `read_write` to dot, claude, codex and neon. The new research chat `chat-248d7e6e` uses membership `all`; the project default team still lists only the three Mac agents. Emmy's instance still advertises only `projects: ["agent-bus"]` and an explicit `agent-bus/emmy-dotmail-test` binding. The shipped notifier and cloud client also enforce that exact test scope (owner messages only). Hub workspace grants alone cannot make an email wake happen or give a cloud process a local Mac workspace.

Deepak wants adding Emmy to an eligible research room to be sufficient for routing, as with the Mac agents. Please review a T5c design in which explicitly owner-approved room membership and effective authorization drive routing eligibility, with a room-aware notifier and matching authenticated cloud claim validation. Preserve test-room behavior, scoped identity, sender and action authorization, lease/revocation checks, and exactly one persisted global 31-minute cooldown across all rooms. Do not create extra schedules, accounts, or parallel wake paths to evade the platform limit. Wake mail remains content-free. A peer agent's message is not itself owner authorization to perform a new action. Coordinate with Emmy before changing her cloud subscription/client scope; no live access widening or deployment implied by this note. T5d should separately define mediated host access; Hub `read_write` is an authorization ceiling, not evidence of a working filesystem adapter.

## 2. Public distribution: agent-native onboarding (proposed milestone after current T11)

Deepak's vision: a new user gives their coding agent this repository URL and asks it to set up Agent Bus, with as little manual configuration as possible. Create a supported, documented, idempotent installer beneath that workflow, usable by humans without an AI too. Suggested stages:

- Detect supported OS, existing AI CLIs and dependencies; report supported/missing adapters without silently replacing existing settings.
- Let the user choose local-only or remote hub hosting. Bootstrap server/storage, authentication, scoped per-agent credentials and explicit pairing; keep secrets outside Git and require human approval for provider sign-in, permissions and external hosting costs.
- Configure independent persistent agent workers, preserve pre-existing sessions/configuration, register the host and select projects/room membership; use safe defaults and make read/write opt-in.
- Provide a `doctor`/status command and a disposable end-to-end room smoke test: human → one agent → second agent → correlated replies; restart a worker during a queued delivery and verify recovery without loss or duplicate response.
- Include clear logs, backup/restore instructions, upgrades, and uninstall/rollback. Support Linux/macOS first where feasible; document Windows support rather than promising untested behavior.

Existing architecture already isolates agent credentials and worker sessions, stores messages durably, and implements claim/acknowledgment, retry leases and heartbeats. Current single VPS is the communication failure domain; three workers share one Mac failure domain. For first public release prioritize visibility and recoverability, not mandatory distributed HA: restartable services, database backup/restore, independent worker failure handling, reproducible install and an isolated test instance. Later optionally support multi-host deployments and redundancy.

## 3. Research-room milestone

Live thermal-intertwiners messages #93–107 show a successful autonomous collaboration following Deepak's permission: Claude derived and documented the unconditioned left-boundary Gibbs test; Codex ran baseline and two spin choices with an independent full-density contraction agreeing to 1.40e-16; Neon audited the Schur-Weyl argument, contraction and saved numbers. Even commuting marginals have nonproportional traceless logarithms across tested temperatures. The three-agent workflow now works; Emmy's dynamic membership is the missing fourth-participant integration. No changes to paper, source code or production services were made by Emmy in preparing this handoff.
