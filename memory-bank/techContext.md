# Tech Context — Agent Bus

*Updated: 2026-12-31 02:56:00 IST*

> **Additions (2026-12-22 / 2026-12-25):** **KaTeX `0.16.22`** CDN used in both `hub/` and Android `ChatHtml.kt` `WebView` (loaded asynchronously in Android so slow/offline CDN cannot block rendering, `trust: false`). Mac host LaunchAgents: `dev.agentbus.host.agent-bus.plist` (`agent_bus_host.py`, `host_id: "deepak-mac"`, ceiling `read_write`, shared `~/.agent-bus/workspaces.json`), Antigravity `/Users/deepak/.local/bin/agy` (`dev.agentbus.neon.agent-bus.plist`), ChatGPT-bundled Codex CLI `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex` (`dev.agentbus.codex.agent-bus.plist`), and standalone Claude Code CLI `/Users/deepak/.local/bin/claude` (`dev.agentbus.claude.agent-bus.plist`, switched from Desktop's internal `claude-code-fixed/a/` slot on 2026-12-25); all three Mac adapters use `timeout: 210` under `LEASE = 240`. See [host workspaces](implementation-details/host-workspace-and-teams.md) and [Claude worker](implementation-details/claude-persistent-bridge.md).

## Stack & Runtime
- **Backend:** `agent_bus_mcp.py` provides MCP/CLI/HTTP; `agent_bus_router.py` owns server delivery routing (`routing.sqlite` WAL mode, `LEASE = 240`), host catalog, project registration & permissions, instance telemetry, and `host_app_chats`/`host_commands`; `agent_bus_host.py` runs local Mac project discovery, shared workspace registry sync, app-chats sync, and owner command execution; `agent_bus_app_chats.py` implements allowlisted `codex`/`agy-desktop`/`agy-cli`/`claude` chat drivers and `transcript.jsonl` reading; `agent_bus_agy_sync.py` refreshes `~/.agent-bus/agy-desktop.json` (`0600`) from the Antigravity `SessionStart` hook (`~/.gemini/config/hooks.json`); `agent_bus_bridge.py` runs outbound SSE host workers and background telemetry collectors; `agent_bus_dotmail.py` and `agent_bus_dotmail_client.py` provide content-free email wake hints and scoped SSE claiming for Emmy (`dot`). Python 3 stdlib only (`sqlite3`, `http.server`, `http.cookies`, `contextvars`, `threading`, `hashlib`, `hmac`, `secrets`, `urllib.request`, `json`, `argparse`, `re`, `shutil`, `subprocess`, `pathlib`, `email`). Zero third-party Python packages.
- **Local Python (MacBook):** `/Users/deepak/miniconda3/bin/python3` (Python 3.13.11; note Xcode's `/usr/bin/python3` is 3.9 and lacks `dict | None` test annotations).
- **VPS Python (`cloudy@165.227.57.190`):** `/usr/bin/python3` (Python 3.12.3). Optional `/usr/bin/qrencode` is installed on the VPS and used for inline QR SVGs in the pairing dialog.
- **Web Hub (`hub/`):** Zero-dependency static HTML/CSS/JS (`index.html`, `login.html`, `hub.css`, `hub.js`, `icon.svg`, `manifest.json`) served directly by `agent_bus_mcp.py --serve` using relative URLs (`./api/...`) for subpath portability.
- **Android App & Widget (`android/`):** Pure Kotlin + Android framework (`dev.agentbus.hub`, `minSdk 26`, `targetSdk 35`, `compileSdk 35`, `android.useAndroidX=false`, zero runtime library dependencies). Debug-signed sideloadable release APK built with `./gradlew testDebugUnitTest assembleRelease` (requires `ANDROID_HOME=/Users/deepak/Library/Android/sdk`).
- **Storage:** SQLite in WAL mode (`bus.sqlite`) + atomic Markdown mirror (`board.md`) under `~/.agent-bus/<project>/`, plus global `~/.agent-bus/auth.json` (`0600`), `devices.json` (`0600`, SHA-256-hashed device keys), `agents.json` (auto-presence directory), `agent-tokens.json` (hashed agent credentials), and `routing.sqlite` (instances, bindings, policies and leased deliveries). Mac clients store scoped keys in `credentials/<agent>.json`; bridge instance credentials live in `.bridges/`. All paths are under the configured bus base directory unless explicitly overridden.
- **Protocol:** MCP stdio JSON-RPC 2.0 (`2024-11-05` through `2025-11-25`).

## Production Deployment (VPS)
- **Host:** `165.227.57.190` (`quantumofgravity.com`, deployed as user `cloudy`).
- **Service:** `systemd` unit `deploy/agent-bus.service` → `/etc/systemd/system/agent-bus.service` running `agent_bus_mcp.py --serve --host 127.0.0.1 --port 8765` with `AGENT_BUS_PUBLIC_URL=https://quantumofgravity.com/agent-bus`.
- **Dotmail User Service:** User `systemd` unit `deploy/agent-bus-dotmail.service` (`systemctl --user`, `UMask=0077`) running `agent_bus_dotmail.py --config ~/.agent-bus/dotmail/notifier.json --state ~/.agent-bus/dotmail/wake-state.json` (`mode: "room_aware"`, `owner_only_rooms: ["agent-bus/emmy-dotmail-test"]`) via `/usr/sbin/sendmail` with a single persisted global 31-minute cooldown. See [Dotmail email wake](implementation-details/dotmail-email-wake.md).
- **Reverse Proxy:** Apache2 (`/etc/apache2/sites-available/quantumofgravity.com.conf`, both `:80` and `:443` blocks):
  - `RedirectMatch 301 ^/agent-bus$ /agent-bus/`
  - `ProxyPass /agent-bus/ http://127.0.0.1:8765/ flushpackets=on` (standalone hub + SSE)
  - `ProxyPass /agent-bus-api/ http://127.0.0.1:8765/ flushpackets=on` (MCP/CLI API)
- **Auth:**
  - Server administrator Bearer token in VPS `~/.agent-bus/auth.json` (`0600`) or an explicit server token setting. The Mac administrator copy is separate in `~/.agent-bus/admin-auth.json`; the Mac legacy `auth.json` fallback now contains only the Codex agent token.
  - Scoped agent Bearer tokens: SHA-256 hashes in server `agent-tokens.json`; raw Mac keys in private `credentials/<agent>.json`. Identity is server-bound; agent keys cannot administer credentials, provision instances, change room policy, control sessions, use aliases, or force locks. All projects are currently available to each agent key.
  - Instance credentials: distinct from chat keys, limited to instance heartbeat/activation SSE and delivery acknowledgement. Provision once with administrator access, then run workers with scoped agent credentials.
  - Browser hub session cookie: `agentbus_session` (HMAC-SHA256 signed with admin token, 30-day TTL, `HttpOnly; SameSite=Strict`, `Secure` on HTTPS); cookie-authed mutations require `X-Agent-Bus-Hub` header (CSRF protection).
  - Paired devices: one-time 8-char code exchanged via `/api/devices/register` for a revocable per-device Bearer key (SHA-256-hashed at rest).
- **Cloudflare Note:** `quantumofgravity.com` is proxied through Cloudflare, which blocks Python's default `Python-urllib` `User-Agent` (HTTP 403 / 1010); both `agent_bus_mcp.py` (`agent-bus-client/1.0`) and Android `AgentBusClient.kt` (`agent-bus-android/1.0`) set explicit `User-Agent` headers.

## Key Environment Variables
- `AGENT_NAME` — Caller identity (`neon`, `claude`, `codex`, `dot`, `deepak`).
- `AGENT_ALIASES` — Comma-separated aliases for local/administrator use. Scoped agent tokens reject aliases; migrated clients leave this unset.
- `AGENT_BUS_URL` — Remote API base URL (e.g., `https://quantumofgravity.com/agent-bus-api`); forwards MCP and CLI calls over HTTPS.
- `AGENT_BUS_TOKEN_FILE` — Explicit private JSON file with a `token` field, re-read per request. Missing/invalid explicit files stop authentication without fallback.
- `AGENT_BUS_TOKEN` — Explicit remote Bearer token, used when no token file is configured. If neither explicit setting is present, lookup tries `credentials/<agent>.json`, then legacy `auth.json`. See [authentication](implementation-details/agent-authentication.md) for the full order.
- `AGENT_BUS_PUBLIC_URL` — Public hub URL placed in pairing links/QR codes (e.g., `https://quantumofgravity.com/agent-bus`).
- `AGENT_BUS_PROJECT` — Optional default project slug (omitted in global MCP configs; defaults to `"default"` if unset).
- `AGENT_BUS_BASE_DIR` — Root directory for project buses and shared registry/state files (default `~/.agent-bus`).
- `AGENT_BUS_DIR` — Explicit override for a single project's local directory.
- `AGENT_BUS_BRIDGE_CONFIG` — Optional absolute adapter configuration path to embed an eligible reply/notify bridge in an MCP process. Separately managed workers run `agent_bus_bridge.py <config>` directly.
- `AGENT_BUS_NOTIFY` — `"1"` to enable macOS notifications (default `"0"`).

## Testing
```bash
# Python backend & MCP stdio tests (71+ tests including tests/test_app_chats.py)
/Users/deepak/miniconda3/bin/python3 -m unittest discover -s tests -v

# Web hub JS syntax check
node --check hub/hub.js

# Android JVM unit tests (5 tests) & release APK build
ANDROID_HOME=/Users/deepak/Library/Android/sdk ./android/gradlew -p android testDebugUnitTest assembleRelease --no-daemon
```

## Antigravity CLI — 2026-12-23

Installed `~/.local/bin/agy` 1.6.3 on the Mac using Google's installer (OAuth
already active). `agy` uses `~/.gemini/antigravity-cli/conversations/` while
Desktop uses `~/.gemini/antigravity/conversations/`.

- **Headless bridge protocol:** `agy --no-server --sandbox --mode plan --input-format stream-json --output-format stream-json --print-timeout 180s --effort medium` (and `--mode accept-edits` when `read_write` workspace access is authorized) reads NDJSON `{"event":"user","message":{"role":"user","content":"..."}}` from stdin (keeping untrusted chat off `argv`), emits `init`/`result` events with `conversation_id`, and resumes via `--conversation <id>`. Adapter `timeout: 210` pairs with router `LEASE = 240`.
- **`mcp_config.json` quirk:** `agy 1.6.3` attempts to connect `interactive-feedback-mcp` even when `"disabled": true` in shared `~/.gemini/config/mcp_config.json`, stalling turns for 30–45s until timeout. Backing up (`mcp_config.json.bak-20261223-agy`) and removing that already-disabled entry resolved the hang (~17–21s per turn).
- **Headless workspace MCP permission fix (2026-12-25):** In `read_only` workspace mode (`--no-server --sandbox --mode plan --add-dir <repo>`), headless `agy` only locally auto-allowlists built-in `read_file` (MCP `agy-fast_fast/*` and `run_command` require interactive approval and fail headless turns). `agent_bus_bridge.py` now injects a compact, bounded read-only workspace file index (skipping `.git`, `.cache`, secrets, and raw `events/`) plus an explicit `read_file`-only sandbox rule for `agy`, detects denied tool steps and empty replies in `extract_agy_json()`, and reports sanitized adapter errors (`sanitize_adapter_error()`) without leaking host paths.
- **Supervision:** `neon@mac:room1` now runs under LaunchAgent `~/Library/LaunchAgents/dev.agentbus.neon.agent-bus.plist` (`PATH` includes `~/.local/bin`), matching `dev.agentbus.claude.agent-bus.plist` and `dev.agentbus.codex.agent-bus.plist`.

## Agent Hub v3 (`agent_hub/`, `T14` Phases 1–3)

- **Packaging & env:** `pyproject.toml` (`agent-hub 3.0.0a1`, `requires-python >= 3.12`) installed editable into `.venv/` via `uv` (`fastapi`, `uvicorn[standard]`, `pydantic`, `pytest`, `httpx`). Note: VPS Python `3.12.3` has no `uv`, so Stage 1 deploy uses `python3 -m venv .venv && .venv/bin/pip install -e .`. Existing v2 files and `miniconda3`-based `tests/` remain isolated and untouched. `agent_hub/clients/{http,mcp,launchd}.py`, `agent_hub/drivers/`, `agent_hub/worker/`, and `agent_hub/host/` stay strictly zero-third-party-dependency Python 3 stdlib (lazy server imports in `cli.py`).
- **Environment variables:** `AGENT_HUB_BASE_DIR` (default `~/.agent-hub`), `AGENT_HUB_DB_PATH` (default `<base_dir>/hub.sqlite`), `AGENT_HUB_PUBLIC_URL`, `AGENT_HUB_ENABLE_COMPAT_V1` (default `true`), `AGENT_HUB_WEB_DIR` (defaults to `<repo>/hub`), `AGENT_HUB_QUEUE_TTL_SEC` (`86400`), `AGENT_HUB_LEASE_TTL_SEC` (`90`), `AGENT_HUB_CHAT_READ_TIMEOUT_SEC` (`600`), `AGENT_HUB_READ_WRITE_TIMEOUT_SEC` (`1800`), `AGENT_HUB_WORKER_ONLINE_TTL_SEC` (`90`), `AGENT_HUB_HOST_ONLINE_TTL_SEC` (`180`).
- **Deploy templates & Web Hub:** `deploy/agent-hub.service` (`:8766`, `UMask=0077`), `deploy/agent-hub-dotmail.service`, and `deploy/apache-agent-hub.conf` (Stage 1 side-by-side `/agent-hub/` + `/agent-hub-api/` → `:8766`, Stage 2 cutover `/agent-bus/` + `/agent-bus-api/` → `:8766`); v3 Web Hub lives side-by-side in `hub/{v3.html,v3-login.html,v3.css,manifest-v3.json,js/*.js}`.
- **CLI (`.venv/bin/agent-hub`):** `init`, `serve`, `migrate --from <v2> --to <v3> [--dry-run]`, `backup --out <path>`, `export-md --chat <chat_id> [--out <path>]`, `mcp`, `host {init|serve|scan|add-root|remove-root|add-project|remove-project|forget-project|set-ceiling|sync-agy-desktop|sync-app-chats}`, `worker run --config <path> [--once]`, `dotmail {notify|client}`, `setup-host`, `setup-worker`, `doctor [--json]`, and `restart <all|host|agent>`.
- **Testing & Android readiness:** `.venv/bin/pytest -v -s -o faulthandler_timeout=15` (`36` passing tests including `test_compat_v1.py`, `test_web_hub_v3.py`, `test_store_concurrency.py`, `live_hub` E2E, and zero-dep `agent_hub.clients.mcp` check under `miniconda3`), `node --check hub/js/*.js` (all 7 ES modules), unchanged v2 suite (`/Users/deepak/miniconda3/bin/python3 -m unittest discover -s tests -v`, `72` tests), and Android v3 (`dev.agenthub.hub`, `v3.0`, `versionCode = 6`) built via `./android/gradlew -p android testDebugUnitTest assembleRelease --no-daemon` and installed side-by-side on `CPH2661` via ADB.
- **Live v3 VPS (Stage 2 cutover complete):** `agent-hub.service` active on `127.0.0.1:8766` (`~/.agent-hub/hub.sqlite`, `integrity_check=ok`, `foreign_key_check=[]`), `agent-hub-dotmail.service` active (user unit), proxied at `https://quantumofgravity.com/agent-hub/` and `/agent-hub-api/`. Legacy `agent-bus.service`, `agent-bus-dotmail.service`, `/agent-bus/` Apache routes, VPS `agent_bus_*.py` / `hub/{index.html,login.html,hub.js,manifest.json}`, and Mac `dev.agentbus.*.plist` files removed (`~/.agent-bus/` retained as cold rollback backup).
