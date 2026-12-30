"""Zero-dependency stdlib HTTP/SSE client and local config helpers for Agent Hub v3."""

from __future__ import annotations

import json
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

DEFAULT_USER_AGENT = "agent-hub-client/3.0"


class HubHttpError(RuntimeError):
    """HTTP error raised by HubClient preserving the full server error payload."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code or f"http_{status_code}")
        self.message = str(message or f"HTTP {status_code}")
        if isinstance(payload, dict):
            self.payload = payload
        else:
            self.payload = {"error": {"code": self.code, "message": self.message}}

    def to_dict(self) -> dict[str, Any]:
        return dict(self.payload)


def default_base_dir(override: Path | str | None = None) -> Path:
    if override is not None and str(override).strip():
        return Path(override).expanduser().resolve()
    env_val = os.environ.get("AGENT_HUB_BASE_DIR", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()
    return (Path.home() / ".agent-hub").resolve()


def atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    """Atomically write JSON to `path` with restrictive permissions and fsync."""
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def validate_server_url(url: str) -> str:
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        raise ValueError("Missing Agent Hub server URL (set AGENT_HUB_URL)")
    if os.environ.get("AGENT_HUB_ALLOW_INSECURE_HTTP") == "1" and clean.startswith("http://"):
        return clean
    if clean.startswith(("https://", "http://127.0.0.1:", "http://localhost:", "http://127.0.0.1/", "http://localhost/")):
        return clean
    if clean in ("http://127.0.0.1", "http://localhost"):
        return clean
    raise ValueError(f"Refusing insecure non-local server URL: {clean}")


def read_token_file(path: Path | str) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        raise RuntimeError(f"Token file not found: {p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Invalid token file: {p}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid token file structure: {p}")
    tok = str(data.get("token") or data.get("credential") or "").strip()
    if not tok:
        raise RuntimeError(f"Token file missing 'token'/'credential': {p}")
    return tok


def resolve_token(
    *,
    token: str | None = None,
    token_file: Path | str | None = None,
    agent: str | None = None,
    base_dir: Path | str | None = None,
    admin: bool = False,
) -> str:
    """Resolve a bearer token fail-closed without silent fallback on explicit sources."""
    if token is not None and str(token).strip():
        return str(token).strip()

    if token_file is not None and str(token_file).strip():
        return read_token_file(token_file)

    file_env_name = "AGENT_HUB_ADMIN_TOKEN_FILE" if admin else "AGENT_HUB_TOKEN_FILE"
    env_file = os.environ.get(file_env_name, "").strip()
    if env_file:
        return read_token_file(env_file)

    tok_env_name = "AGENT_HUB_ADMIN_TOKEN" if admin else "AGENT_HUB_TOKEN"
    env_tok = os.environ.get(tok_env_name, "").strip()
    if env_tok:
        return env_tok

    bdir = default_base_dir(base_dir)
    if admin:
        admin_path = bdir / "admin-auth.json"
        if admin_path.is_file():
            return read_token_file(admin_path)
        raise RuntimeError(
            f"No admin token configured (set {tok_env_name}, {file_env_name}, or create {admin_path})"
        )

    eff_agent = (agent or os.environ.get("AGENT_NAME") or "").strip().lower()
    if eff_agent:
        cred_path = bdir / "credentials" / f"{eff_agent}.json"
        if cred_path.is_file():
            return read_token_file(cred_path)
    raise RuntimeError(
        f"No bearer token configured (set {file_env_name}, {tok_env_name}, or credentials/{eff_agent or '<agent>'}.json)"
    )


def _parse_http_error(exc: urllib.error.HTTPError) -> HubHttpError:
    raw = ""
    try:
        raw = exc.read().decode("utf-8", errors="replace")
    except OSError:
        pass
    parsed: Any = None
    if raw.strip().startswith("{"):
        try:
            parsed = json.loads(raw)
        except ValueError:
            parsed = None
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
        err_obj = parsed["error"]
        code = str(err_obj.get("code") or f"http_{exc.code}")
        msg = str(err_obj.get("message") or raw.strip() or f"HTTP {exc.code}")
        return HubHttpError(exc.code, code, msg, payload=parsed)
    if isinstance(parsed, dict) and "detail" in parsed:
        detail = str(parsed["detail"])
        return HubHttpError(exc.code, f"http_{exc.code}", detail, payload={"error": {"code": f"http_{exc.code}", "message": detail}})
    msg = " ".join(raw.split())[:300] or f"HTTP {exc.code}"
    return HubHttpError(exc.code, f"http_{exc.code}", msg)


def iter_sse_events(stream: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """Parse SSE frames yielding `(event_name, json_data)` while skipping comments."""
    event_name = "message"
    data_lines: list[str] = []

    def _flush() -> tuple[str, dict[str, Any]] | None:
        nonlocal event_name, data_lines
        if not data_lines:
            event_name = "message"
            return None
        joined = "\n".join(data_lines).strip()
        cur_event = event_name
        event_name = "message"
        data_lines = []
        if not joined:
            return None
        try:
            parsed = json.loads(joined)
        except ValueError:
            return (cur_event, {"raw": joined})
        if isinstance(parsed, dict):
            return (cur_event, parsed)
        return (cur_event, {"data": parsed})

    for raw_line in stream:
        line = raw_line.decode("utf-8", errors="replace") if isinstance(raw_line, (bytes, bytearray)) else str(raw_line)
        line = line.rstrip("\r\n")
        if not line:
            frame = _flush()
            if frame is not None:
                yield frame
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event_name = line[6:].strip() or "message"
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    frame = _flush()
    if frame is not None:
        yield frame


class HubClient:
    """Zero-dependency HTTP/SSE client for Agent Hub v3 /api/v2/."""

    def __init__(
        self,
        base_url: str,
        token_provider: str | Callable[[], str] | None = None,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = validate_server_url(base_url)
        self._token_provider = token_provider
        self.user_agent = user_agent or DEFAULT_USER_AGENT
        self.timeout = float(timeout)

    def _auth_header(self) -> dict[str, str]:
        if self._token_provider is None:
            return {}
        tok = self._token_provider() if callable(self._token_provider) else self._token_provider
        tok = str(tok or "").strip()
        if not tok:
            raise RuntimeError("Empty bearer token")
        return {"Authorization": f"Bearer {tok}"}

    def _build_url(self, path: str, params: dict[str, Any] | None = None) -> str:
        rel = "/" + str(path or "").lstrip("/")
        url = self.base_url + rel
        if params:
            pairs = [
                (k, "true" if v is True else "false" if v is False else str(v))
                for k, v in params.items()
                if v is not None and v != ""
            ]
            if pairs:
                url = f"{url}?{urllib.parse.urlencode(pairs)}"
        return url

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        authenticated: bool = True,
    ) -> Any:
        url = self._build_url(path, params)
        req_headers = {"User-Agent": self.user_agent, "Accept": "application/json"}
        if authenticated:
            req_headers.update(self._auth_header())
        if headers:
            req_headers.update(headers)
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method.upper(), headers=req_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout if timeout is not None else self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                if not raw.strip():
                    return {}
                ctype = resp.headers.get("Content-Type", "")
                if "json" in ctype or raw.lstrip().startswith(("{", "[")):
                    return json.loads(raw)
                return raw
        except urllib.error.HTTPError as exc:
            raise _parse_http_error(exc) from exc

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        authenticated: bool = True,
    ) -> Any:
        return self.request("GET", path, params=params, timeout=timeout, authenticated=authenticated)

    def post(
        self,
        path: str,
        body: Any = None,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        authenticated: bool = True,
    ) -> Any:
        return self.request("POST", path, params=params, body=body, timeout=timeout, authenticated=authenticated)

    def patch(
        self,
        path: str,
        body: Any = None,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return self.request("PATCH", path, params=params, body=body, timeout=timeout)

    def delete(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        return self.request("DELETE", path, params=params, timeout=timeout)

    def open_sse(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        url = self._build_url(path, params)
        req_headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
        }
        req_headers.update(self._auth_header())
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(url, method="GET", headers=req_headers)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise _parse_http_error(exc) from exc

    def stream_sse(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> Iterator[tuple[str, dict[str, Any]]]:
        with self.open_sse(path, params=params, headers=headers, timeout=timeout) as resp:
            yield from iter_sse_events(resp)
