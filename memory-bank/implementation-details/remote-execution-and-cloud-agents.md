# Remote Execution, Shared Material & Cloud Agents (`T5`, `T8`)

*Updated: 2026-12-25 15:30:00 IST*

Broad feature specification covering file attachments, cloud agent expansion (Emmy/Dot and additional hosts), four-tier execution permissions, isolated numerical computation, controlled editing, and Process Monitor integration (`T5`, `T8`; Phases 7–8).

## 1. Shared Material & Attachments (`T5a`, `T5b`)

- Size-capped authenticated upload/download API storing binaries and documents under `~/.agent-bus/<project>/attachments/` with metadata linked via message `refs`.
- Web Hub and Android attachment pickers with inline image/document previews.
- Curated sharing workflow allowing the user or Mac agents to publish manuscript sections, Memory Bank summaries, source files, numerical outputs, and plots into a chat so cloud agents without direct filesystem mounts can participate meaningfully.

## 2. Cloud Agents & Emmy Multi-Room Support (`T5c`, `T5d`)

Extends [dotmail-email-wake.md](dotmail-email-wake.md) while preserving all existing safety invariants:

- Keep `agent-bus/emmy-dotmail-test` working unchanged.
- Expand `agent_bus_dotmail.py` from a single pinned room to an explicit authorized room allowlist + sender/trigger policy (never wildcard `"*"`).
- Preserve a single **global** 31-minute automatic wake cooldown across all authorized rooms (≤ 2 automatic wakes/hour) and surface Emmy's live availability / cooldown-remaining state in Hub and Android.
- **Mediated remote project tools (`T5d`):** Allow authorized cloud agents to request bounded read operations (e.g., reading an approved file or fetching a calculation artifact) mediated by `agent_bus_host.py` on the Mac under the same 4-state authorization model.

## 3. Four-Tier Permissions & Sandboxed Computation (`T8a`)

| Access Level | Capabilities |
|---|---|
| **Chat only** | Conversation and shared message history |
| **Read** | Inspect authorized project files and Memory Bank (Release 1 ceiling) |
| **Compute** | Run approved numerical calculations/tests in an OS-enforced isolated environment |
| **Edit** | Modify authorized project files and persist approved results |

Requirements for physics/research numerical computation (`T8a`):
- Real **OS-level filesystem and execution isolation** (not merely a scratch directory or Git worktree, which do not prevent out-of-tree reads/writes).
- Long-running job execution with progress reporting, cancellation, and CPU/memory/timeout limits.
- Reproducible Python/LaTeX environments, persistent numerical outputs, and automatic publication of generated plots/artifacts via `T5` attachments.

## 4. Approvals, Single-Writer Editing & Host Monitoring (`T8b`–`T8d`)

- **Distinct approval classes (`T8b`):** Keep *conversation participation approval* (existing `autonomy: "ask"` on router deliveries) separate from *operation-level approval* (approving a specific compute job, file patch, or Memory Bank write). Record an audit trail of executed commands and modified files.
- **Controlled editing (`T8c`):** Start with multi-reader / single-writer per project backed by advisory file locks (`claim_lock`/`release_lock`), visible active-agent status, and remote diff/save approval. Includes host-authorized creation of new project directories (deferred from Release 1).
- **Process Monitor integration (`T8d`):** Surface live host CPU/RAM/job health from `process-monitor /api/machines` alongside running compute jobs and session cards in Web Hub and Android.
