# Agent Telemetry & Native App Chats Control (`T13`)

*Updated: 2026-12-29 15:05:00 IST*

Covers live agent status/model/quota telemetry across `agent_bus_router.py`, `agent_bus_mcp.py`, `agent_bus_bridge.py`, Web Hub, and Android, plus owner-only control of native chats inside **Codex**, **Antigravity Desktop**, **Antigravity CLI (`agy`)**, and **Claude Code** via `agent_bus_host.py`.

## 1. Live Agent Telemetry (Activity, Models & Quotas)

### Heartbeat & Overview Contract
- `Router.register()` (`agent_bus_router.py`) accepts optional sanitized fields persisted on `instances.info`:
  - `activity` (auto-cleared when `state == "idle"` and omitted): `{project, thread_id, message_id, sender, workspace_access, model, effort, started_at, phase}`.
  - `last_turn`: `{project, thread_id, message_id, model, effort, duration_sec, status, error, finished_at, usage}`.
  - `telemetry` (partial updates preserve previously reported fields): `{models, default_model, models_source, models_updated_at, quotas, plan, ordinary_usage_allowed, credits_balance, quota_source, quota_updated_at, usage_summary, probe_error, updated_at}`.
- Sanitizers (`_sanitize_activity`, `_sanitize_last_turn`, `_sanitize_telemetry`, `_sanitize_quota_item`, `_sanitize_usage`, `_sanitize_usage_summary`) enforce type/size bounds, clamp `used_percent` to `[0, 100]`, and strip unknown keys (`accountId`, emails, tokens).
- `GET /api/overview` (`agent_bus_mcp.py`) adds `active_deliveries` (from `Router.active_deliveries()`), `queued_by_agent` (from `Router.queued_counts_by_agent()`), and attaches `dot@cloud:email-v1`'s content-free 31-minute wake cooldown from `~/.agent-bus/dotmail/wake-state.json` (`_read_dotmail_cooldown()`).

### Per-Agent Collectors (`agent_bus_bridge.py`)
`Bridge.telemetry_loop()` runs in a background daemon thread (300s interval, 90s backoff on error, `telemetry: false` opt-out, skipped in `--once` mode):

| Agent / Driver | Models source | Quota / usage source | Verified live notes |
| :--- | :--- | :--- | :--- |
| **Codex** (`codex`) | `codex -s read-only -a never app-server` → `model/list` (fallback `~/.codex/models_cache.json` + `config.toml`) | `account/rateLimits/read` (`primary`/`secondary`, `planType`, `credits`, `ordinaryUsageAllowed`) + `account/usage/read` | `timeout=20s`; returns 9 live models, 5h/7d quotas, lifetime/peak/streak stats |
| **Neon** (`agy`) | `agy models` (tab-separated `<id>\t<label>`) | `agy usage --json` nested `command.data.groups[].buckets[]` with ISO-8601 `reset_time` (`_parse_iso_or_epoch()`) | `timeout=35s`; returns 23 models and 4 windows (Gemini 5h/7d, Claude/GPT 5h/7d). Reports `agy CLI not signed in (run agy login)` if unauthenticated. |
| **Claude** (`claude`) | Newest `~/.claude/cache/model-catalog/*-cc.json` (`config.models`, `state.model`) | Optional `~/.agent-bus/telemetry/claude.json` (`statusLine` hook dump) or `stream-json` `rate_limit_event`; cumulative `~/.claude/stats-cache.json` labeled as non-quota | `claude auth status` (`timeout=15s`, `plan` + `loggedIn` only). `statusLine` does not fire in `-p` headless mode; subscription expired (`403 oauth_not_allowed_for_organization`) as of 2026-12-27. |
| **Dot / Emmy** (`email`) | Not locally queryable | VPS `wake-state.json` 31m email-wake cooldown | Ready / remaining cooldown minutes injected at overview time |

Turn-level extractors (`extract_codex_json_with_meta`, `extract_claude_json_with_meta`, `extract_agy_json_with_meta`) preserve legacy 2-tuple `extract_codex_json` / `extract_agy_json` signatures.

## 2. Native App Chats Control (`agent_bus_app_chats.py`, `agent_bus_host.py`)

### Router Schema & API Contract
- **Tables in `routing.sqlite`:**
  - `host_app_chats(host, data, updated)` — sanitized latest snapshot per host (up to 160 chats across `codex`, `agy-desktop`, `agy-cli`, `claude`).
  - `host_commands(id, host, app, action, payload, state, result, error, created, updated, expires)` — short-lived owner-issued queue (`queued` → `running` → `done`/`failed`, auto-expired).
- **Allowlists & safety:** `APP_CHAT_APPS = ("codex", "agy-cli", "agy-desktop", "claude")`, `APP_CHAT_ACTIONS = ("refresh", "read", "start", "send", "stop", "archive", "rename")`. New/follow-up turns default to `read_only` (`plan` for `agy`) and clamp any requested `read_write` against the host's `max_mode` ceiling. `cwd` resolves only to registered entries in `~/.agent-bus/workspaces.json` or scratch `~/.agent-bus/app-chats/<app>/`.
- **Host-auth endpoints (`router.authenticate_host`):**
  - `POST /api/hosts/{host}/app-chats`
  - `GET /api/hosts/{host}/commands/next?wait=18` (long-poll woken by `notifier.bump("host.command")`)
  - `POST /api/hosts/{host}/commands/{id}/result`
- **Owner-only endpoints (`role in ("admin", "device")`; `403` for `agent` tokens):**
  - `GET /api/app-chats`
  - `POST /api/hosts/{host}/app-chats/action` (sync wait up to 55s or `202` when queued/running)
  - `GET /api/host-commands/{id}`

### Drivers & Transcript Reading
- **`codex`:** `codex app-server` JSON-RPC (`thread/list` includes Desktop + CLI threads, `thread/read(includeTurns=true)`, `thread/start`, `thread/resume` + `turn/start`, `thread/archive`, `thread/name/set`, subprocess stop).
- **`agy-desktop`:** Local Connect HTTP `product.v1.ConversationService` (`ListConversations`, `GetConversation`, `CreateConversation`, `UpdateConversation`) + `agentapi send-message --as-user`, backed by `~/.agent-bus/agy-desktop.json`.
- **`agy-cli`:** `agy conversations list --limit 30 --sort age`, `stream-json` start/resume/stop.
- **`claude`:** `claude agents --json --all`, `-p --output-format json` start/resume (maps `oauth_not_allowed_for_organization`), `logs`, `stop`.
- **Antigravity transcripts (`_read_agy_transcript()`):** Reads `~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript.jsonl` (`agy-desktop`) and `~/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript.jsonl` (`agy-cli`) with path-traversal guards, unwrapping `<USER_REQUEST>` blocks and returning the last 40 `USER_INPUT` / `PLANNER_RESPONSE` messages.

### Antigravity Desktop Hook Workaround (`agent_bus_agy_sync.py`)
`ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN` are ephemeral per Desktop session and absent from standalone LaunchAgents.
- `agent_bus_agy_sync.py` (also `agent_bus_host.py sync-agy-desktop`) validates `host:port`, atomically writes `~/.agent-bus/agy-desktop.json` with `0600` permissions, never prints token values, and exits `0` quietly outside Desktop.
- Registered in `~/.gemini/config/hooks.json` under named hook `"agent-bus-agy-sync"` → `SessionStart`.

## 3. Web Hub & Android Rendering + Caching
- **Web Hub (`hub.css?v=13`, `hub.js?v=17`):** Upgraded Agents cards (status, `Doing now`, queued badge, color-coded quota bars + reset ETA, cumulative usage, last turn, collapsible model chips), added **App Chats** view (`data-view="apps"`), control/new-chat dialogs, `appendMarkdown()` + KaTeX left/right bubbles, and `localStorage` transcript caching (`ab_app_chat_cache_v1`, max 25 chats, skips host reload when `updated_at` matches, offline fallback, dialog **Refresh** button).
- **Android (`v2.0`):** Upgraded Agents tab with `Ui.FlowLayout`, `Ui.chip`, and `Ui.quotaBar` (matching Web Hub), added 4th tab **`Apps`**, full-screen `AppChatActivity.kt` reusing `ChatHtml.TEMPLATE` (Markdown + KaTeX bubbles, sticky composer, `Stop`/`Refresh`), and file-backed transcript caching (`filesDir/app_chat_cache/`, max 40 chats, instant open, skip reload when `updated_at` unchanged).

## Deployment & Verification (2026-12-29)
- Deployed VPS (`rollout-20261227-telemetry/`, `rollout-20261229-appchats/` backups), restarted `agent-bus.service` and Mac LaunchAgents (`claude`, `codex`, `neon`, `host`), verified live 4-agent telemetry and 82 synced app chats (`codex`: 30, `agy-desktop`: 30, `agy-cli`: 22, `claude`: 0).
- Verified `71/71` Python tests (plus `6/6` in `tests/test_app_chats.py` after adding `_read_agy_transcript()`), `node --check hub/hub.js`, Android `testDebugUnitTest`, `lintVitalRelease`, `assembleRelease`, and live device install.
