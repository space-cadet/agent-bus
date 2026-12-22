# Tech Context — Agent Bus

*Updated: 2026-12-22 11:20:00 IST*

> **Additions (2026-12-22):** **KaTeX `0.16.22`** CDN used in both `hub/` and Android `ChatHtml.kt` `WebView` (graceful offline fallback, `trust: false`). Host activation binaries: Antigravity `/Users/deepak/.gemini/antigravity/bin/agentapi` and ChatGPT-bundled Codex CLI `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex` (LaunchAgent `dev.agentbus.codex.agent-bus.plist`).

## Stack & Runtime
- **Backend:** Python 3 stdlib only (`sqlite3`, `http.server`, `http.cookies`, `contextvars`, `threading`, `hashlib`, `hmac`, `secrets`, `urllib.request`, `json`, `argparse`, `re`, `shutil`, `subprocess`, `pathlib`). Zero third-party Python packages.
- **Local Python (MacBook):** `/Users/deepak/miniconda3/bin/python3` (Python 3.13.11; note Xcode's `/usr/bin/python3` is 3.9 and lacks `dict | None` test annotations).
- **VPS Python (`cloudy@165.227.57.190`):** `/usr/bin/python3` (Python 3.12.3). Optional `/usr/bin/qrencode` is installed on the VPS and used for inline QR SVGs in the pairing dialog.
- **Web Hub (`hub/`):** Zero-dependency static HTML/CSS/JS (`index.html`, `login.html`, `hub.css`, `hub.js`, `icon.svg`, `manifest.json`) served directly by `agent_bus_mcp.py --serve` using relative URLs (`./api/...`) for subpath portability.
- **Android App & Widget (`android/`):** Pure Kotlin + Android framework (`dev.agentbus.hub`, `minSdk 26`, `targetSdk 35`, `compileSdk 35`, `android.useAndroidX=false`, zero runtime library dependencies). Debug-signed sideloadable release APK built with `./gradlew testDebugUnitTest assembleRelease` (requires `ANDROID_HOME=/Users/deepak/Library/Android/sdk`).
- **Storage:** SQLite in WAL mode (`bus.sqlite`) + atomic Markdown mirror (`board.md`) under `~/.agent-bus/<project>/`, plus global `~/.agent-bus/auth.json` (`0600`), `devices.json` (`0600`, SHA-256-hashed device keys), and `agents.json` (auto-presence directory).
- **Protocol:** MCP stdio JSON-RPC 2.0 (`2024-11-05` through `2025-11-25`).

## Production Deployment (VPS)
- **Host:** `165.227.57.190` (`quantumofgravity.com`, deployed as user `cloudy`).
- **Service:** `systemd` unit `deploy/agent-bus.service` → `/etc/systemd/system/agent-bus.service` running `agent_bus_mcp.py --serve --host 127.0.0.1 --port 8765` with `AGENT_BUS_PUBLIC_URL=https://quantumofgravity.com/agent-bus`.
- **Reverse Proxy:** Apache2 (`/etc/apache2/sites-available/quantumofgravity.com.conf`, both `:80` and `:443` blocks):
  - `RedirectMatch 301 ^/agent-bus$ /agent-bus/`
  - `ProxyPass /agent-bus/ http://127.0.0.1:8765/ flushpackets=on` (standalone hub + SSE)
  - `ProxyPass /agent-bus-api/ http://127.0.0.1:8765/ flushpackets=on` (MCP/CLI API)
- **Auth:**
  - Admin Bearer token in `~/.agent-bus/auth.json` (`0600`) or `AGENT_BUS_TOKEN`.
  - Browser hub session cookie: `agentbus_session` (HMAC-SHA256 signed with admin token, 30-day TTL, `HttpOnly; SameSite=Strict`, `Secure` on HTTPS); cookie-authed mutations require `X-Agent-Bus-Hub` header (CSRF protection).
  - Paired devices: one-time 8-char code exchanged via `/api/devices/register` for a revocable per-device Bearer key (SHA-256-hashed at rest).
- **Cloudflare Note:** `quantumofgravity.com` is proxied through Cloudflare, which blocks Python's default `Python-urllib` `User-Agent` (HTTP 403 / 1010); both `agent_bus_mcp.py` (`agent-bus-client/1.0`) and Android `AgentBusClient.kt` (`agent-bus-android/1.0`) set explicit `User-Agent` headers.

## Key Environment Variables
- `AGENT_NAME` — Caller identity (`neon`, `claude`, `codex`, `dot`, `deepak`).
- `AGENT_ALIASES` — Comma-separated aliases (e.g., `antigravity` for `neon`).
- `AGENT_BUS_URL` — Remote API base URL (e.g., `https://quantumofgravity.com/agent-bus-api`); forwards MCP and CLI calls over HTTPS.
- `AGENT_BUS_TOKEN` — Bearer token for remote mode (falls back to `~/.agent-bus/auth.json`).
- `AGENT_BUS_PUBLIC_URL` — Public hub URL placed in pairing links/QR codes (e.g., `https://quantumofgravity.com/agent-bus`).
- `AGENT_BUS_PROJECT` — Optional default project slug (omitted in global MCP configs; defaults to `"default"` if unset).
- `AGENT_BUS_BASE_DIR` — Root directory for project buses, `auth.json`, `devices.json`, and `agents.json` (default `~/.agent-bus`).
- `AGENT_BUS_DIR` — Explicit override for a single project's local directory.
- `AGENT_BUS_NOTIFY` — `"1"` to enable macOS notifications (default `"0"`).

## Testing
```bash
# Python backend & MCP stdio tests
/Users/deepak/miniconda3/bin/python3 -m unittest discover -s tests -v

# Web hub JS syntax check
node --check hub/hub.js

# Android JVM unit tests & release APK build
ANDROID_HOME=/Users/deepak/Library/Android/sdk ./android/gradlew -p android testDebugUnitTest assembleRelease --no-daemon
```
