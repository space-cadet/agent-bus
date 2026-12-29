# Chat Identity, Standalone Chats & Lifecycle (`T6`)

*Updated: 2026-12-30 03:20:00 IST*

Broad feature specification for everyday conversation management, standalone chats, chat moves, unified inbox/search, and user-triggered agent context reset (`T6`, Phase 6).

## 1. Storage & Conversation Identity Evaluation (`T6a`)

Release 1 keeps messages in per-project `bus.sqlite` databases with auto-increment integer message IDs referenced by `a2a:reply:<id>` and `a2a:from:<id>`, and per-project cursors in `routing.sqlite`.

Before implementing standalone chats and chat moves, evaluate decoupling **permanent conversation identity** from **mutable project/workspace association**:

```text
Chat
 ├── chat_id          Permanent unique identifier
 ├── title            Editable display title
 ├── project_id       Optional, changeable (future: list of attached workspaces)
 ├── membership       inherit | custom | all + participants
 ├── lifecycle        open | resolved | parked | pinned | archived | deleted
 ├── created / active Timestamps
 └── session_epochs   Per-agent reset counters
```

**Trade-off to decide at `T6a`:**
- **Option 1 (Decoupled global `chat_id` store):** Eliminates message-ID/ref/cursor remapping on chat moves and makes multi-project discussions (e.g., comparing *Thermal Intertwiners* and *TimesArrow* in one chat) straightforward later, while keeping MCP compatibility shims for `list_threads(project=...)` / `read_thread(...)`.
- **Option 2 (Internal `_chats` project + copy/remap move):** Preserves untouched per-project `bus.sqlite` files, but moving a chat requires atomic ID remapping of `a2a:reply:<id>`/`a2a:from:<id>`, advancing `routing.sqlite` cursors past imported rows (to prevent replay storms), tombstoning the old thread, and resetting CLI sessions.

**Decision (2026-12-30 — `T14`):** Option 1 (decoupled global `chat_id` store) is chosen and implemented by the unified `hub.sqlite` schema (`ULID` `chat_id`/`message_id`, per-chat `seq`, `FTS5`, `chat_members.session_epoch`, and `compat_v1.py`) specified in [v3-architecture-spec.md](v3-architecture-spec.md).

## 2. Everyday Chat Lifecycle & Standalone Chats (`T6b`, `T6c`)

- Start standalone chats without selecting a project.
- Start project-scoped chats, rename display titles, pin, archive, mark `open`/`resolved`/`parked`, and delete chats.
- Move a standalone chat into a project (or between projects), updating effective workspace authorization and invalidating prior CLI sessions so agents start cleanly inside the destination repository.
- Cross-project **Unified Inbox** and full-text search across conversations (incorporating the original `T6` scope).

## 3. Epoch-Based Per-Agent Context Reset (`T6d`)

Allow resetting a single agent's conversation memory on demand from Web Hub or Android without requiring inbound Mac ports:

- VPS maintains an integer `session_epoch` per `(chat, agent)` (default `0`).
- User action *Reset context for `<agent>`* increments `session_epoch` in `routing.sqlite`.
- Every SSE `activate` payload includes `session_epoch`; when `agent_bus_bridge.py` sees a higher epoch than the one stored alongside its local CLI session ID, it discards the old CLI session ID and starts a fresh session (preserving the chat transcript in Agent Bus).
