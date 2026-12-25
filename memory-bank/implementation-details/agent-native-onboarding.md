# Agent-Native Public Onboarding & Installer (`T12`)

*Created: 2026-12-25 19:40:00 IST*

Specification for the post-`T11` public distribution milestone proposed by Deepak and Emmy ([emmy-handoff-2026-12-25.md](emmy-handoff-2026-12-25.md)).

## Vision

A new user should be able to hand their coding agent this repository URL and ask it to set up Agent Bus with minimal manual configuration—backed by a **supported, documented, idempotent installer** that humans can also run directly without an AI.

## Target Platforms (v1)

- **First-class:** macOS (`launchd` LaunchAgents) and Linux (`systemd` user/system services).
- **Documented (not promised as tested in v1):** Windows (WSL2 recommended path + explicit limitations).

## Staged Idempotent Installer Architecture

1. **Stage 1 — Environment & Adapter Detection (`detect`):**
   - Detect OS, Python 3.11+, installed AI CLIs (`claude`, `codex`, `agy`, optional `qrencode`), and existing `~/.agent-bus` / service files.
   - Report supported vs. missing adapters clearly without silently replacing existing user configuration or CLI settings.
2. **Stage 2 — Hub Topology & Secret-Safe Bootstrap (`init`):**
   - Let the user choose **local-only** (`127.0.0.1` / LAN) or **remote VPS** hosting.
   - Bootstrap server storage (`~/.agent-bus`), admin auth, scoped per-agent credentials (`credentials/<agent>.json`, `0600`), and explicit Android/Web Hub pairing.
   - Keep all secrets strictly outside Git and require explicit human confirmation before provider sign-in, filesystem permissions, or external hosting costs.
3. **Stage 3 — Independent Workers & Safe Defaults (`setup-workers`, `setup-host`):**
   - Configure independent persistent agent workers (`claude`, `codex`, `neon`/etc.) without disturbing pre-existing sessions or unrelated configs.
   - Register the host scanner (`agent_bus_host.py`), select initial scan roots/projects, and default safely to `chat_only` / `read_only` with `read_write` strictly opt-in.
4. **Stage 4 — Diagnostics & Disposable E2E Smoke Test (`doctor`, `smoke-test`):**
   - `doctor`: verify service health, SQLite WAL integrity, credential permissions (`0600`), host catalog freshness, and worker heartbeats.
   - `smoke-test`: spin up an isolated disposable project/room verifying human → agent 1 → agent 2 → correlated replies, plus mid-queue worker restart recovery without message loss or duplicate replies.
5. **Stage 5 — Operations Lifecycle (`backup`, `restore`, `upgrade`, `uninstall`):**
   - Clear log paths, consistent SQLite backup/restore commands (safe WAL snapshot), reproducible upgrades, and clean uninstall/rollback that preserves user repositories and message archives by default.

## Failure Domains & Reliability Scope (v1)

- Prioritize **visibility and recoverability** over mandatory distributed HA for v1:
  - Restartable independent services (single VPS communication hub; independent per-agent workers on each host).
  - Isolated test instance support for safe dry runs.
  - Multi-host redundancy and HA remain optional future work.
