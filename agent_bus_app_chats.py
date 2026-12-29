"""Local app-chat discovery and control drivers for agent_bus_host.py.

Supports:
  - codex        (codex app-server JSON-RPC: Desktop + CLI threads)
  - agy-desktop  (Antigravity Desktop ConversationService + agentapi via 0600 file)
  - agy-cli      (Antigravity CLI ~/.local/bin/agy)
  - claude       (Claude Code CLI ~/.local/bin/claude)

All actions are strictly allowlisted, never execute arbitrary shell commands,
and default to safe read-only / plan mode unless explicitly elevated within
the host's max_mode ceiling.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import os
import re
import select
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from agent_bus_agy_sync import default_state_path as default_agy_desktop_path

DEFAULT_CODEX_BINS = (
    "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    "codex",
)
DEFAULT_AGY_BINS = (
    str(Path.home() / ".local" / "bin" / "agy"),
    "agy",
)
DEFAULT_CLAUDE_BINS = (
    str(Path.home() / ".local" / "bin" / "claude"),
    "claude",
)
DEFAULT_AGENTAPI_BIN = str(Path.home() / ".gemini" / "antigravity" / "bin" / "agentapi")

MAX_TEXT = 40000
MAX_CHATS_PER_APP = 30

# Track active subprocesses started through this host so `stop` can interrupt them cleanly.
_ACTIVE_GUARD = threading.Lock()
_ACTIVE_PROCS: dict[tuple[str, str], subprocess.Popen[str]] = {}


def _find_bin(candidates: tuple[str, ...]) -> str:
    for c in candidates:
        if os.path.isabs(c) and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
        found = shutil.which(c)
        if found:
            return found
    return ""


def _trim(text: Any, limit: int = 240) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: max(0, limit - 3)].rstrip() + "..."


def _parse_iso_ts(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        with contextlib.suppress(ValueError):
            dt = datetime.datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.timezone.utc)
            return dt.timestamp()
        with contextlib.suppress(ValueError):
            dt = datetime.datetime.strptime(raw, "%Y-%m-%d %H:%M")
            return dt.timestamp()
    return None


def _register_proc(app: str, cid: str, proc: subprocess.Popen[str]) -> None:
    with _ACTIVE_GUARD:
        _ACTIVE_PROCS[(app, cid)] = proc


def _unregister_proc(app: str, cid: str) -> None:
    with _ACTIVE_GUARD:
        _ACTIVE_PROCS.pop((app, cid), None)


def _stop_proc(app: str, cid: str) -> bool:
    with _ACTIVE_GUARD:
        proc = _ACTIVE_PROCS.pop((app, cid), None)
    if proc is None:
        return False
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
    return True


def _resolve_workspace_cwd(base_dir: Path, app: str, project_slug: str | None) -> tuple[str, bool]:
    """Return (cwd, is_registered_workspace) constrained to known host workspaces."""
    if project_slug:
        ws_file = base_dir / "workspaces.json"
        if ws_file.is_file():
            with contextlib.suppress(OSError, ValueError):
                reg = json.loads(ws_file.read_text(encoding="utf-8"))
                projects = reg.get("projects") if isinstance(reg, dict) else None
                entry = projects.get(project_slug) if isinstance(projects, dict) else None
                if isinstance(entry, dict) and entry.get("path"):
                    p = Path(str(entry["path"]))
                    if p.is_dir():
                        return str(p), True
    scratch = base_dir / "app-chats" / app
    scratch.mkdir(parents=True, mode=0o700, exist_ok=True)
    return str(scratch), False


def _match_project_slug(base_dir: Path, cwd: str) -> str:
    if not cwd:
        return ""
    ws_file = base_dir / "workspaces.json"
    if not ws_file.is_file():
        return ""
    with contextlib.suppress(OSError, ValueError):
        reg = json.loads(ws_file.read_text(encoding="utf-8"))
        projects = reg.get("projects") if isinstance(reg, dict) else None
        if not isinstance(projects, dict):
            return ""
        target = os.path.realpath(cwd)
        for slug, entry in projects.items():
            if not isinstance(entry, dict) or not entry.get("path"):
                continue
            rp = os.path.realpath(str(entry["path"]))
            if target == rp or target.startswith(rp + os.sep):
                return str(slug)
    return ""


# =====================================================================
# Codex app-server driver (Desktop + CLI threads)
# =====================================================================


class _CodexRpc:
    def __init__(self, codex_bin: str, mode: str = "read_only", timeout: float = 15.0) -> None:
        sandbox = "workspace-write" if mode == "read_write" else "read-only"
        self.timeout = timeout
        self.proc = subprocess.Popen(
            [codex_bin, "-s", sandbox, "-a", "never", "app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._next_id = 1

    def __enter__(self) -> "_CodexRpc":
        self.call(
            "initialize",
            {"clientInfo": {"name": "agent-bus-host", "version": "1.0"}},
            timeout=min(10.0, self.timeout),
        )
        self._send({"method": "initialized"})
        return self

    def __exit__(self, *_exc: Any) -> None:
        with contextlib.suppress(OSError):
            self.proc.terminate()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                self.proc.kill()

    def _send(self, obj: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        cid = self._next_id
        self._next_id += 1
        self._send({"id": cid, "method": method, "params": params or {}})
        deadline = time.time() + (timeout if timeout is not None else self.timeout)
        assert self.proc.stdout is not None
        while time.time() < deadline:
            wait = max(0.05, min(0.5, deadline - time.time()))
            r, _, _ = select.select([self.proc.stdout], [], [], wait)
            if not r:
                continue
            line = self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == cid:
                if "error" in msg:
                    err = msg["error"]
                    raise RuntimeError(str(err.get("message") if isinstance(err, dict) else err))
                res = msg.get("result")
                return res if isinstance(res, dict) else {}
        raise TimeoutError(f"codex {method} timed out")

    def wait_turn_done(self, timeout: float = 35.0) -> str:
        deadline = time.time() + timeout
        last_text = ""
        assert self.proc.stdout is not None
        while time.time() < deadline:
            wait = max(0.05, min(0.5, deadline - time.time()))
            r, _, _ = select.select([self.proc.stdout], [], [], wait)
            if not r:
                continue
            line = self.proc.stdout.readline()
            if not line:
                break
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            method = str(msg.get("method") or "")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method == "item/completed":
                item = params.get("item") if isinstance(params.get("item"), dict) else {}
                if item.get("type") == "agentMessage" and isinstance(item.get("text"), str):
                    last_text = item["text"]
                elif isinstance(item.get("content"), list):
                    for part in item["content"]:
                        if isinstance(part, dict) and isinstance(part.get("text"), str):
                            last_text = part["text"]
            elif method == "item/agentMessage/delta":
                delta = params.get("delta")
                if isinstance(delta, str):
                    last_text += delta
            elif method == "turn/completed":
                break
        return last_text.strip()


def _codex_status_str(raw: Any) -> str:
    if isinstance(raw, dict):
        return str(raw.get("type") or "idle")
    return str(raw or "idle")


def list_codex_chats(base_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    codex_bin = _find_bin(DEFAULT_CODEX_BINS)
    if not codex_bin:
        return [], {"available": False, "error": "codex CLI not found", "count": 0}
    try:
        with _CodexRpc(codex_bin, mode="read_only", timeout=15.0) as rpc:
            res = rpc.call("thread/list", {"limit": MAX_CHATS_PER_APP})
        rows = res.get("data") or res.get("threads") or []
        chats: list[dict[str, Any]] = []
        for r in rows[:MAX_CHATS_PER_APP]:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            preview = str(r.get("preview") or "")
            title = str(r.get("name") or "").strip() or _trim(preview, 90) or str(r["id"])
            cwd = str(r.get("cwd") or "")
            chats.append(
                {
                    "app": "codex",
                    "id": str(r["id"]),
                    "title": _trim(title, 120),
                    "preview": _trim(preview, 220),
                    "cwd": cwd,
                    "project": _match_project_slug(base_dir, cwd),
                    "model": str(r.get("model") or ""),
                    "status": _codex_status_str(r.get("status")),
                    "updated_at": _parse_iso_ts(r.get("updatedAt") or r.get("recencyAt")),
                }
            )
        return chats, {"available": True, "error": "", "count": len(chats), "updated_at": time.time()}
    except Exception as exc:
        return [], {"available": False, "error": _trim(f"codex list failed: {exc}", 160), "count": 0}


def _extract_codex_turns(res: dict[str, Any]) -> list[dict[str, str]]:
    turns_out: list[dict[str, str]] = []
    thread = res.get("thread") if isinstance(res.get("thread"), dict) else res
    turns = thread.get("turns") if isinstance(thread.get("turns"), list) else []
    for turn in turns[-25:]:
        if not isinstance(turn, dict):
            continue
        items = turn.get("items") if isinstance(turn.get("items"), list) else []
        for it in items:
            if not isinstance(it, dict):
                continue
            t = str(it.get("type") or "")
            text = ""
            role = "assistant"
            if t == "userMessage":
                role = "user"
                content = it.get("content")
                if isinstance(content, list):
                    text = " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
                elif isinstance(content, str):
                    text = content
            elif t == "agentMessage":
                role = "assistant"
                text = str(it.get("text") or "")
            elif t == "commandExecution":
                role = "tool"
                text = f"$ {it.get('command', '')}"
            text = text.strip()
            if text:
                turns_out.append({"role": role, "text": text[:2000]})
    return turns_out[-40:]


def _codex_action(base_dir: Path, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    codex_bin = _find_bin(DEFAULT_CODEX_BINS)
    if not codex_bin:
        raise RuntimeError("codex CLI not found")
    mode = str(payload.get("mode") or "read_only")
    tid = str(payload.get("id") or "")
    prompt = str(payload.get("prompt") or "").strip()
    model = str(payload.get("model") or "").strip()

    if action == "stop":
        stopped = _stop_proc("codex", tid)
        return {"ok": True, "stopped": stopped}

    with _CodexRpc(codex_bin, mode=mode, timeout=20.0) as rpc:
        if action == "read":
            if not tid:
                raise ValueError("Missing thread id")
            res = rpc.call("thread/read", {"threadId": tid, "includeTurns": True})
            thread = res.get("thread") if isinstance(res.get("thread"), dict) else res
            return {
                "app": "codex",
                "id": tid,
                "title": _trim(thread.get("name") or thread.get("preview") or tid, 120),
                "model": str(thread.get("model") or ""),
                "status": _codex_status_str(thread.get("status")),
                "cwd": str(thread.get("cwd") or ""),
                "messages": _extract_codex_turns(res),
            }
        if action == "archive":
            if not tid:
                raise ValueError("Missing thread id")
            rpc.call("thread/archive", {"threadId": tid})
            return {"id": tid, "archived": True}
        if action == "rename":
            if not tid or not payload.get("title"):
                raise ValueError("Missing thread id or title")
            rpc.call("thread/name/set", {"threadId": tid, "name": _trim(payload["title"], 120)})
            return {"id": tid, "title": _trim(payload["title"], 120)}
        if action == "start":
            cwd, _ = _resolve_workspace_cwd(base_dir, "codex", payload.get("project"))
            params: dict[str, Any] = {"cwd": cwd}
            if model:
                params["model"] = model
            started = rpc.call("thread/start", params)
            thread = started.get("thread") if isinstance(started.get("thread"), dict) else started
            new_id = str(thread.get("id") or "")
            reply = ""
            if new_id and prompt:
                _register_proc("codex", new_id, rpc.proc)
                try:
                    rpc.call("turn/start", {"threadId": new_id, "input": [{"type": "text", "text": prompt}]})
                    reply = rpc.wait_turn_done(timeout=35.0)
                finally:
                    _unregister_proc("codex", new_id)
            return {"app": "codex", "id": new_id, "cwd": cwd, "reply": reply[:8000]}
        if action == "send":
            if not tid or not prompt:
                raise ValueError("Missing thread id or prompt")
            rpc.call("thread/resume", {"threadId": tid})
            _register_proc("codex", tid, rpc.proc)
            try:
                t_params: dict[str, Any] = {"threadId": tid, "input": [{"type": "text", "text": prompt}]}
                if model:
                    t_params["model"] = model
                rpc.call("turn/start", t_params)
                reply = rpc.wait_turn_done(timeout=35.0)
            finally:
                _unregister_proc("codex", tid)
            return {"app": "codex", "id": tid, "reply": reply[:8000]}
    raise ValueError(f"Unsupported codex action: {action}")


# =====================================================================
# Antigravity Desktop driver (via 0600 file refreshed by SessionStart hook)
# =====================================================================


def _load_agy_desktop_creds(base_dir: Path) -> tuple[str, str]:
    # Prefer env vars if host was somehow started inside Desktop; otherwise read the 0600 hook file.
    addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if addr and csrf:
        return re.sub(r"^https?://", "", addr).rstrip("/"), csrf
    path = default_agy_desktop_path(base_dir)
    if not path.is_file():
        return "", ""
    with contextlib.suppress(OSError, ValueError):
        d = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return str(d.get("ls_address") or "").strip(), str(d.get("csrf_token") or "").strip()
    return "", ""


def _agy_desktop_rpc(base_dir: Path, method: str, body: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
    addr, csrf = _load_agy_desktop_creds(base_dir)
    if not addr or not csrf:
        raise RuntimeError("Antigravity Desktop hook not refreshed yet (restart Desktop or run sync-agy-desktop)")
    url = f"http://{addr}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": csrf,
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise RuntimeError("Antigravity Desktop token expired (restart Desktop session)")
        raise RuntimeError(f"Antigravity Desktop HTTP {exc.code}")
    except urllib.error.URLError:
        raise RuntimeError("Antigravity Desktop is offline or unreachable")


def list_agy_desktop_chats(base_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    try:
        res = _agy_desktop_rpc(base_dir, "ListConversations", {"pageSize": MAX_CHATS_PER_APP, "includeArchived": False})
        convs = res.get("conversations") if isinstance(res.get("conversations"), list) else []
        chats: list[dict[str, Any]] = []
        for c in convs[:MAX_CHATS_PER_APP]:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            ann = c.get("annotations") if isinstance(c.get("annotations"), dict) else {}
            st = c.get("state") if isinstance(c.get("state"), dict) else {}
            run_state = str(st.get("runState") or "RUN_STATE_IDLE")
            status = "running" if "RUNNING" in run_state else ("cancelling" if "CANCEL" in run_state else "idle")
            title = str(ann.get("title") or st.get("summary") or c["id"]).strip()
            chats.append(
                {
                    "app": "agy-desktop",
                    "id": str(c["id"]),
                    "title": _trim(title, 120),
                    "preview": _trim(st.get("summary") or "", 220),
                    "cwd": "",
                    "project": "",
                    "model": "",
                    "status": status,
                    "updated_at": _parse_iso_ts(st.get("updateTime")),
                    "archived": bool(ann.get("archived")),
                }
            )
        return chats, {"available": True, "error": "", "count": len(chats), "updated_at": time.time()}
    except Exception as exc:
        return [], {"available": False, "error": _trim(str(exc), 160), "count": 0}


def _clean_agy_user_text(raw: str) -> str:
    m = re.search(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>", raw)
    if m:
        return m.group(1).strip()
    return raw.strip()


def _read_agy_transcript(brain_root: Path, conv_id: str, max_messages: int = 40) -> list[dict[str, str]]:
    if not conv_id or "/" in conv_id or "\\" in conv_id or ".." in conv_id:
        return []
    path = brain_root / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    if not path.is_file():
        return []
    out: list[dict[str, str]] = []
    with contextlib.suppress(OSError):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                evt = json.loads(line)
            except ValueError:
                continue
            tp = evt.get("type")
            content = str(evt.get("content") or "").strip()
            if not content:
                continue
            if tp == "USER_INPUT":
                text = _clean_agy_user_text(content)
                if text:
                    out.append({"role": "user", "text": text[:2000]})
            elif tp == "PLANNER_RESPONSE":
                out.append({"role": "assistant", "text": content[:2500]})
    return out[-max_messages:]


def _agy_desktop_action(base_dir: Path, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    cid = str(payload.get("id") or "")
    prompt = str(payload.get("prompt") or "").strip()
    model = str(payload.get("model") or "").strip()
    title = str(payload.get("title") or "").strip()

    if action == "read":
        if not cid:
            raise ValueError("Missing conversation id")
        c = _agy_desktop_rpc(base_dir, "GetConversation", {"conversationId": cid})
        ann = c.get("annotations") if isinstance(c.get("annotations"), dict) else {}
        st = c.get("state") if isinstance(c.get("state"), dict) else {}
        summary = str(st.get("summary") or "")
        msgs = _read_agy_transcript(Path.home() / ".gemini" / "antigravity" / "brain", cid)
        if not msgs and summary:
            msgs = [{"role": "assistant", "text": summary}]
        return {
            "app": "agy-desktop",
            "id": cid,
            "title": _trim(ann.get("title") or summary or cid, 120),
            "status": str(st.get("runState") or "idle"),
            "messages": msgs,
            "note": "" if msgs else "No transcript saved for this conversation yet.",
        }
    if action == "start":
        body: dict[str, Any] = {}
        if title:
            body["title"] = _trim(title, 120)
        if model:
            body["model"] = model
        if prompt:
            body["prompt"] = [{"text": prompt}]
        res = _agy_desktop_rpc(base_dir, "CreateConversation", body, timeout=20.0)
        conv = res.get("conversation") if isinstance(res.get("conversation"), dict) else res
        return {"app": "agy-desktop", "id": str(conv.get("id") or ""), "status": "started"}
    if action == "send":
        if not cid or not prompt:
            raise ValueError("Missing conversation id or prompt")
        addr, csrf = _load_agy_desktop_creds(base_dir)
        if not addr or not csrf:
            raise RuntimeError("Antigravity Desktop hook not refreshed yet")
        if not os.path.isfile(DEFAULT_AGENTAPI_BIN):
            raise RuntimeError("agentapi binary not found")
        env = dict(os.environ, ANTIGRAVITY_LS_ADDRESS=addr, ANTIGRAVITY_CSRF_TOKEN=csrf)
        argv = [DEFAULT_AGENTAPI_BIN, "send-message", "--as-user"]
        if model:
            argv.append(f"--model={model}")
        argv.extend([cid, prompt])
        p = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=25)
        if p.returncode != 0:
            raise RuntimeError(_trim(p.stderr or f"agentapi exited {p.returncode}", 160))
        return {"app": "agy-desktop", "id": cid, "status": "sent"}
    if action == "archive":
        if not cid:
            raise ValueError("Missing conversation id")
        _agy_desktop_rpc(base_dir, "UpdateConversation", {"conversationId": cid, "annotations": {"archived": True}})
        return {"app": "agy-desktop", "id": cid, "archived": True}
    if action == "rename":
        if not cid or not title:
            raise ValueError("Missing conversation id or title")
        _agy_desktop_rpc(base_dir, "UpdateConversation", {"conversationId": cid, "annotations": {"title": _trim(title, 120)}})
        return {"app": "agy-desktop", "id": cid, "title": _trim(title, 120)}
    if action == "stop":
        raise RuntimeError("Cancel is not supported for Antigravity Desktop via ConversationService")
    raise ValueError(f"Unsupported agy-desktop action: {action}")


# =====================================================================
# Antigravity CLI driver (~/.local/bin/agy)
# =====================================================================


def _parse_agy_conversations_list(text: str) -> list[dict[str, Any]]:
    chats: list[dict[str, Any]] = []
    # Format: ID  SIZE  MODIFIED  STATUS  TITLE
    row_re = re.compile(
        r"^([0-9a-f]{8}-[0-9a-f-]{27})\s+\S+\s+\S+\s+(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+(\S+)\s*(.*)$",
        re.IGNORECASE,
    )
    for line in text.splitlines():
        m = row_re.match(line.strip())
        if not m:
            continue
        cid, mod_str, status, title = m.groups()
        chats.append(
            {
                "app": "agy-cli",
                "id": cid,
                "title": _trim(title or "(untitled)", 120),
                "preview": "",
                "cwd": "",
                "project": "",
                "model": "",
                "status": status.lower(),
                "updated_at": _parse_iso_ts(mod_str),
            }
        )
    return chats[:MAX_CHATS_PER_APP]


def list_agy_cli_chats() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    agy_bin = _find_bin(DEFAULT_AGY_BINS)
    if not agy_bin:
        return [], {"available": False, "error": "agy CLI not found", "count": 0}
    try:
        p = subprocess.run(
            [agy_bin, "conversations", "list", "--limit", str(MAX_CHATS_PER_APP), "--sort", "age"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
        if p.returncode != 0:
            err = _trim(p.stderr or f"agy exited {p.returncode}", 160)
            return [], {"available": False, "error": err, "count": 0}
        chats = _parse_agy_conversations_list(p.stdout)
        return chats, {"available": True, "error": "", "count": len(chats), "updated_at": time.time()}
    except Exception as exc:
        return [], {"available": False, "error": _trim(str(exc), 160), "count": 0}


def _run_agy_turn(agy_bin: str, cwd: str, prompt: str, mode: str, model: str, conv_id: str | None) -> dict[str, Any]:
    agy_mode = "accept-edits" if mode == "read_write" else "plan"
    argv = [
        agy_bin,
        "--no-server",
        "--sandbox",
        "--mode",
        agy_mode,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--print-timeout",
        "60s",
        "--add-dir",
        cwd,
    ]
    if model:
        argv.extend(["--model", model])
    if conv_id:
        argv.extend(["--conversation", conv_id])
    payload = json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}) + "\n"
    track_id = conv_id or f"new-{uuid.uuid4().hex[:8]}"
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    _register_proc("agy-cli", track_id, proc)
    try:
        stdout, stderr = proc.communicate(payload, timeout=70)
    finally:
        _unregister_proc("agy-cli", track_id)
    out_id = conv_id or ""
    reply = ""
    err = ""
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        with contextlib.suppress(ValueError):
            evt = json.loads(line)
            if isinstance(evt.get("conversation_id"), str):
                out_id = evt["conversation_id"]
            if evt.get("event") == "result" and isinstance(evt.get("result"), dict):
                r = evt["result"]
                if isinstance(r.get("conversation_id"), str):
                    out_id = r["conversation_id"]
                if r.get("status") == "ERROR":
                    err = str(r.get("error") or "agy error")
                elif isinstance(r.get("response"), str):
                    reply = r["response"].strip()
    if err:
        raise RuntimeError(_trim(err, 160))
    if proc.returncode != 0 and not reply:
        raise RuntimeError(_trim(stderr or f"agy exited {proc.returncode}", 160))
    return {"app": "agy-cli", "id": out_id, "cwd": cwd, "reply": reply[:8000]}


def _agy_cli_action(base_dir: Path, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    agy_bin = _find_bin(DEFAULT_AGY_BINS)
    if not agy_bin:
        raise RuntimeError("agy CLI not found")
    cid = str(payload.get("id") or "")
    prompt = str(payload.get("prompt") or "").strip()
    model = str(payload.get("model") or "").strip()
    mode = str(payload.get("mode") or "read_only")

    if action == "stop":
        return {"ok": True, "stopped": _stop_proc("agy-cli", cid)}
    if action == "read":
        chats, _ = list_agy_cli_chats()
        match = next((c for c in chats if c["id"] == cid), None)
        msgs = _read_agy_transcript(Path.home() / ".gemini" / "antigravity-cli" / "brain", cid)
        return {
            "app": "agy-cli",
            "id": cid,
            "title": (match or {}).get("title") or cid,
            "status": (match or {}).get("status") or "idle",
            "messages": msgs,
            "note": "" if msgs else "No transcript saved for this CLI conversation yet.",
        }
    if action == "start":
        if not prompt:
            raise ValueError("Prompt is required to start an agy CLI chat")
        cwd, _ = _resolve_workspace_cwd(base_dir, "agy-cli", payload.get("project"))
        return _run_agy_turn(agy_bin, cwd, prompt, mode, model, conv_id=None)
    if action == "send":
        if not cid or not prompt:
            raise ValueError("Missing conversation id or prompt")
        cwd, _ = _resolve_workspace_cwd(base_dir, "agy-cli", payload.get("project"))
        return _run_agy_turn(agy_bin, cwd, prompt, mode, model, conv_id=cid)
    if action == "archive":
        raise RuntimeError("Use `agy conversations clean` locally to delete CLI conversations")
    if action == "rename":
        raise RuntimeError("Rename is not supported by agy CLI")
    raise ValueError(f"Unsupported agy-cli action: {action}")


# =====================================================================
# Claude Code driver (~/.local/bin/claude — ready when sub renews)
# =====================================================================


def list_claude_chats() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    claude_bin = _find_bin(DEFAULT_CLAUDE_BINS)
    if not claude_bin:
        return [], {"available": False, "error": "claude CLI not found", "count": 0}
    chats: list[dict[str, Any]] = []
    err = ""
    with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
        p = subprocess.run(
            [claude_bin, "agents", "--json", "--all"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if p.returncode == 0 and p.stdout.strip().startswith("["):
            for r in json.loads(p.stdout)[:MAX_CHATS_PER_APP]:
                if not isinstance(r, dict):
                    continue
                sid = str(r.get("id") or r.get("session_id") or "")
                if not sid:
                    continue
                chats.append(
                    {
                        "app": "claude",
                        "id": sid,
                        "title": _trim(r.get("name") or r.get("summary") or sid, 120),
                        "preview": _trim(r.get("prompt") or r.get("summary") or "", 220),
                        "cwd": str(r.get("cwd") or ""),
                        "project": "",
                        "model": str(r.get("model") or ""),
                        "status": str(r.get("status") or r.get("state") or "idle"),
                        "updated_at": _parse_iso_ts(r.get("updated_at") or r.get("created_at")),
                    }
                )
        elif p.returncode != 0:
            err = _trim(p.stderr or f"claude agents exited {p.returncode}", 160)
    return chats, {"available": True, "error": err, "count": len(chats), "updated_at": time.time()}


def _claude_action(base_dir: Path, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    claude_bin = _find_bin(DEFAULT_CLAUDE_BINS)
    if not claude_bin:
        raise RuntimeError("claude CLI not found")
    sid = str(payload.get("id") or "")
    prompt = str(payload.get("prompt") or "").strip()
    model = str(payload.get("model") or "").strip()
    mode = str(payload.get("mode") or "read_only")

    if action == "stop":
        stopped = _stop_proc("claude", sid)
        if not stopped and sid:
            p = subprocess.run([claude_bin, "stop", sid], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
            stopped = p.returncode == 0
        return {"ok": True, "stopped": stopped}
    if action == "read":
        if not sid:
            raise ValueError("Missing session id")
        p = subprocess.run([claude_bin, "logs", sid], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        text = (p.stdout or "").strip()
        return {
            "app": "claude",
            "id": sid,
            "title": sid,
            "messages": [{"role": "assistant", "text": text[-8000:]}] if text else [],
            "note": "" if text else "No background logs available for this Claude session.",
        }
    if action in ("start", "send"):
        if not prompt:
            raise ValueError("Prompt is required")
        cwd, _ = _resolve_workspace_cwd(base_dir, "claude", payload.get("project"))
        tools_val = "Read,Glob,Grep,Edit,Write" if mode == "read_write" else "Read,Glob,Grep"
        argv = [claude_bin, "-p", "--output-format", "json", "--tools", tools_val]
        if mode == "read_write":
            argv.extend(["--permission-mode", "acceptEdits"])
        if model:
            argv.extend(["--model", model])
        if action == "start":
            sid = str(uuid.uuid4())
            argv.extend(["--session-id", sid])
        else:
            if not sid:
                raise ValueError("Missing session id")
            argv.extend(["--resume", sid])
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        _register_proc("claude", sid, proc)
        try:
            stdout, stderr = proc.communicate(prompt + "\n", timeout=70)
        finally:
            _unregister_proc("claude", sid)
        if stdout.strip().startswith("{"):
            d = json.loads(stdout)
            if d.get("is_error"):
                code = str(d.get("api_error_code") or "")
                if code == "oauth_not_allowed_for_organization":
                    raise RuntimeError("Claude subscription expired or OAuth disallowed (renew at claude.ai/settings/billing)")
                raise RuntimeError(_trim(d.get("result") or code or "claude error", 180))
            return {"app": "claude", "id": str(d.get("session_id") or sid), "cwd": cwd, "reply": str(d.get("result") or "")[:8000]}
        if proc.returncode != 0:
            raise RuntimeError(_trim(stderr or f"claude exited {proc.returncode}", 160))
        return {"app": "claude", "id": sid, "cwd": cwd, "reply": stdout.strip()[:8000]}
    raise RuntimeError(f"Action '{action}' is not supported for Claude CLI")


# =====================================================================
# Public entry points
# =====================================================================


def collect_all_app_chats(base_dir: Path) -> dict[str, Any]:
    all_chats: list[dict[str, Any]] = []
    status: dict[str, dict[str, Any]] = {}

    for key, fn in (
        ("codex", lambda: list_codex_chats(base_dir)),
        ("agy-desktop", lambda: list_agy_desktop_chats(base_dir)),
        ("agy-cli", list_agy_cli_chats),
        ("claude", list_claude_chats),
    ):
        chats, st = fn()
        status[key] = st
        all_chats.extend(chats)

    all_chats.sort(key=lambda c: float(c.get("updated_at") or 0.0), reverse=True)
    return {"status": status, "chats": all_chats[:160], "updated_at": time.time()}


def execute_app_chat_action(base_dir: Path, app: str, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action == "refresh":
        return collect_all_app_chats(base_dir)
    if app == "codex":
        return _codex_action(base_dir, action, payload)
    if app == "agy-desktop":
        return _agy_desktop_action(base_dir, action, payload)
    if app == "agy-cli":
        return _agy_cli_action(base_dir, action, payload)
    if app == "claude":
        return _claude_action(base_dir, action, payload)
    raise ValueError(f"Unsupported app: {app}")
