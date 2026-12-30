"""Isolated resilient worker runner consuming /api/v2/ SSE jobs with renewable leases."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import re
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from agent_hub.clients.http import (
    HubClient,
    HubHttpError,
    atomic_write_json,
    default_base_dir,
    read_token_file,
)
from agent_hub.drivers import AgentDriver, DriverError, DriverTurnRequest, ExecutionCancelledError, SessionState, get_driver
from agent_hub.drivers.base import command_model_and_effort, parse_rate_limits_dict, sanitize_public_error
from agent_hub.worker.prompt import build_prompt, parse_reply
from agent_hub.worker.workspaces import (
    load_shared_workspaces,
    resolve_workspace,
    session_matches_workspace,
    workspace_session_fingerprint,
    workspace_write_lock,
)

MAX_REPLY_CHARS = 16000
DEFAULT_CHAT_READ_TIMEOUT = 600
DEFAULT_READ_WRITE_TIMEOUT = 1800
WORKER_USER_AGENT = "agent-hub-worker/3.0"


def worker_state_path(base_dir: Path, server_url: str, worker_id: str) -> Path:
    scope = hashlib.sha256(f"{server_url.rstrip('/')}|{worker_id}".encode("utf-8")).hexdigest()[:24]
    return base_dir / "state" / f"worker-{scope}.json"


def _make_worker_token_provider(cfg: dict[str, Any], key: str) -> Any:
    file_key = f"{key}_file"
    if cfg.get(file_key):
        path = Path(str(cfg[file_key])).expanduser()
        return lambda p=path: read_token_file(p)
    raw = str(cfg.get(key) or "").strip()
    if raw:
        return raw
    return None


class WorkerRunner:
    """Runs one isolated agent worker connected outbound to Agent Hub /api/v2/."""

    def __init__(
        self,
        config: dict[str, Any],
        *,
        driver: AgentDriver | None = None,
        worker_client: HubClient | None = None,
        agent_client: HubClient | None = None,
        lease_renew_interval_sec: float = 15.0,
        worker_heartbeat_interval_sec: float = 25.0,
        telemetry_interval_sec: float = 300.0,
    ) -> None:
        self.cfg = dict(config)
        self.worker_id = str(self.cfg["worker_id"]).strip()
        self.agent_id = str(self.cfg["agent_id"]).strip().lower()
        self.server_url = str(self.cfg["server_url"]).strip().rstrip("/")
        self.base_dir = default_base_dir(self.cfg.get("base_dir"))
        self.state_file = Path(
            self.cfg.get("state_file") or worker_state_path(self.base_dir, self.server_url, self.worker_id)
        ).expanduser()
        self._ws_lock_dir = self.base_dir / "state" / "ws-locks"
        self.lease_renew_interval_sec = max(0.05, float(lease_renew_interval_sec))
        self.worker_heartbeat_interval_sec = max(0.05, float(worker_heartbeat_interval_sec))
        self.telemetry_interval_sec = max(0.2, float(telemetry_interval_sec))

        if driver is not None:
            self.driver = driver
        else:
            drv_name = str(self.cfg.get("driver") or self.cfg.get("session_driver") or "")
            self.driver = get_driver(drv_name, command=list(self.cfg.get("command") or []), base_dir=self.base_dir)

        if worker_client is not None:
            self.worker_client = worker_client
        else:
            tok_prov = _make_worker_token_provider(self.cfg, "worker_token") or _make_worker_token_provider(self.cfg, "token")
            if tok_prov is None:
                raise RuntimeError("Worker config requires worker_token or worker_token_file")
            self.worker_client = HubClient(self.server_url, tok_prov, user_agent=WORKER_USER_AGENT, timeout=40.0)

        if agent_client is not None:
            self.agent_client = agent_client
        else:
            agent_prov = _make_worker_token_provider(self.cfg, "agent_token")
            self.agent_client = (
                HubClient(self.server_url, agent_prov, user_agent=WORKER_USER_AGENT, timeout=40.0)
                if agent_prov is not None
                else self.worker_client
            )

        self.stop = threading.Event()
        self._state_lock = threading.Lock()
        self.state: dict[str, Any] = self._load_state()
        self._chat_locks_guard = threading.Lock()
        self._chat_locks: dict[str, threading.Lock] = {}
        self._active_guard = threading.Lock()
        self._active_cancels: dict[str, threading.Event] = {}
        self._active_meta: dict[str, dict[str, Any]] = {}
        self._last_turn: dict[str, Any] | None = None
        self._telemetry_guard = threading.Lock()
        self._telemetry: dict[str, Any] | None = None
        self._telemetry_dirty = False
        self._telemetry_last_sent = 0.0
        self._workspace_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self._auth_required = False
        self._auth_error = ""

    def _load_state(self) -> dict[str, Any]:
        if self.state_file.is_file():
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        return {"worker_id": self.worker_id, "agent_id": self.agent_id, "sessions": {}, "pending_jobs": {}}

    def _save_state(self) -> None:
        with self._state_lock:
            atomic_write_json(self.state_file, self.state, mode=0o600)

    def _chat_lock(self, chat_id: str) -> threading.Lock:
        with self._chat_locks_guard:
            lk = self._chat_locks.get(chat_id)
            if lk is None:
                lk = threading.Lock()
                self._chat_locks[chat_id] = lk
            return lk

    def _session_dir(self, project_id: str | None, chat_id: str) -> Path:
        configured = self.cfg.get("session_dir")
        safe_proj = re.sub(r"[^a-zA-Z0-9_.-]+", "_", project_id or "standalone")[:40]
        safe_chat = re.sub(r"[^a-zA-Z0-9_.-]+", "_", chat_id)[:40]
        digest = hashlib.sha256(f"{project_id or ''}|{chat_id}".encode("utf-8")).hexdigest()[:12]
        base = Path(configured).expanduser() if configured else (self.base_dir / "state" / "sessions" / self.agent_id)
        return base / f"{safe_proj}__{safe_chat}__{digest}"

    def _register_active(self, job_id: str, meta: dict[str, Any]) -> threading.Event:
        ev = threading.Event()
        with self._active_guard:
            self._active_cancels[job_id] = ev
            self._active_meta[job_id] = dict(meta)
        return ev

    def _unregister_active(self, job_id: str) -> None:
        with self._active_guard:
            self._active_cancels.pop(job_id, None)
            self._active_meta.pop(job_id, None)

    def _cancel_job(self, job_id: str) -> None:
        with self._active_guard:
            ev = self._active_cancels.get(job_id)
        if ev is not None:
            ev.set()

    def _active_count(self) -> int:
        with self._active_guard:
            return len(self._active_cancels)

    def _current_activity(self) -> dict[str, Any] | None:
        with self._active_guard:
            if not self._active_meta:
                return None
            latest = max(self._active_meta.values(), key=lambda m: float(m.get("started_at") or 0.0))
            return dict(latest)

    def _merge_telemetry(self, update: dict[str, Any] | None) -> None:
        if not isinstance(update, dict):
            return
        with self._telemetry_guard:
            cur = dict(self._telemetry) if isinstance(self._telemetry, dict) else {}
            cur.update(update)
            self._telemetry = cur
            self._telemetry_dirty = True

    def _refresh_telemetry(self) -> bool:
        try:
            snap = self.driver.collect_telemetry()
        except Exception as exc:
            print(f"[{self.worker_id}] Telemetry probe failed: {exc}", file=sys.stderr, flush=True)
            return False
        if isinstance(snap, dict):
            self._merge_telemetry(snap)
            return not bool(snap.get("probe_error"))
        return False

    def heartbeat(self, state: str | None = None) -> dict[str, Any]:
        if state is None:
            if self._auth_required:
                state = "auth_required"
            elif self._active_count() > 0:
                state = "busy"
            else:
                state = "idle"
        tel_payload: dict[str, Any] = {}
        now = time.time()
        with self._telemetry_guard:
            if self._telemetry and (self._telemetry_dirty or (now - self._telemetry_last_sent) >= 180.0):
                tel_payload.update(self._telemetry)
                self._telemetry_dirty = False
                self._telemetry_last_sent = now
        activity = self._current_activity()
        if activity is not None:
            tel_payload["activity"] = activity
        with self._active_guard:
            if self._last_turn is not None:
                tel_payload["last_turn"] = dict(self._last_turn)
        body: dict[str, Any] = {
            "state": state,
            "auth_required": self._auth_required,
            "auth_error": self._auth_error,
        }
        if isinstance(self.cfg.get("capabilities"), dict):
            body["capabilities"] = self.cfg["capabilities"]
        if isinstance(self.cfg.get("projects"), list) and self.cfg["projects"]:
            body["projects"] = self.cfg["projects"]
        if tel_payload:
            body["telemetry"] = tel_payload
        enc_w = urllib.parse.quote(self.worker_id, safe="")
        res = self.worker_client.post(f"/api/v2/workers/{enc_w}/heartbeat", body)
        if isinstance(res, dict):
            for item in res.get("cancelled_jobs") or []:
                jid = item.get("job_id") if isinstance(item, dict) else item
                if jid:
                    self._cancel_job(str(jid))
        return res if isinstance(res, dict) else {}

    def _heartbeat_loop(self) -> None:
        while not self.stop.is_set():
            wait_sec = min(self.worker_heartbeat_interval_sec, 2.0) if self._active_count() > 0 else self.worker_heartbeat_interval_sec
            if self.stop.wait(wait_sec):
                break
            try:
                self.heartbeat()
            except Exception as exc:
                print(f"[{self.worker_id}] Heartbeat failed: {exc}", file=sys.stderr, flush=True)

    def _telemetry_loop(self) -> None:
        while not self.stop.is_set():
            ok = self._refresh_telemetry()
            wait_sec = self.telemetry_interval_sec if ok else min(self.telemetry_interval_sec, 90.0)
            if self.stop.wait(wait_sec):
                break

    def _effective_timeout(self, job: dict[str, Any], eff_mode: str) -> int:
        srv_cap = int(job.get("run_timeout_sec") or 0)
        if srv_cap > 0:
            return srv_cap
        cfg_cap = self.cfg.get("timeout")
        if cfg_cap is not None and int(cfg_cap) > 0:
            return int(cfg_cap)
        return DEFAULT_READ_WRITE_TIMEOUT if eff_mode == "read_write" else DEFAULT_CHAT_READ_TIMEOUT

    def _fail_job(
        self,
        job: dict[str, Any],
        *,
        error_class: str,
        error_code: str,
        error_message: str,
        pre_execution: bool = False,
        retry_after: float | None = None,
    ) -> None:
        enc_j = urllib.parse.quote(str(job["job_id"]), safe="")
        payload: dict[str, Any] = {
            "worker_id": self.worker_id,
            "lease_token": job["lease_token"],
            "error_class": error_class,
            "error_code": error_code[:60],
            "error_message": " ".join(str(error_message).split())[:280],
            "pre_execution": bool(pre_execution),
        }
        if retry_after is not None:
            payload["retry_after"] = float(retry_after)
        with contextlib.suppress(HubHttpError, OSError):
            self.worker_client.post(f"/api/v2/jobs/{enc_j}/fail", payload)

    def _start_lease_renewer(
        self,
        job: dict[str, Any],
        cancel_event: threading.Event,
        stop_renew: threading.Event,
        lease_box: list[float],
        progress_note: str,
    ) -> threading.Thread:
        enc_j = urllib.parse.quote(str(job["job_id"]), safe="")

        def _renew_once(state: str = "running") -> None:
            try:
                res = self.worker_client.post(
                    f"/api/v2/jobs/{enc_j}/heartbeat",
                    {
                        "worker_id": self.worker_id,
                        "lease_token": job["lease_token"],
                        "state": state,
                        "progress_note": progress_note,
                    },
                )
            except HubHttpError as exc:
                if exc.status_code == 409:
                    cancel_event.set()
                return
            except OSError:
                return
            if isinstance(res, dict):
                if res.get("cancel_requested"):
                    cancel_event.set()
                    return
                new_exp = res.get("lease_expires_at")
                if isinstance(new_exp, (int, float)):
                    lease_box[0] = float(new_exp)

        # Transition claimed -> running immediately before launching the subprocess.
        _renew_once("running")

        def _loop() -> None:
            while not stop_renew.wait(self.lease_renew_interval_sec):
                if cancel_event.is_set() or self.stop.is_set():
                    return
                _renew_once("running")

        t = threading.Thread(target=_loop, daemon=True)
        t.start()
        return t

    def handle_job(self, job: dict[str, Any]) -> bool:
        job_id = str(job["job_id"])
        chat_id = str(job["chat_id"])
        project_id = job.get("project_id")
        message_id = str(job["message_id"])
        sender_id = str(job.get("sender_id") or "")
        lease_box = [float(job.get("lease_expires_at") or (time.time() + 90.0))]

        if str(job.get("agent_id") or "") != self.agent_id:
            self._fail_job(
                job,
                error_class="revoked",
                error_code="agent_mismatch",
                error_message="Job agent_id does not match worker identity",
                pre_execution=True,
            )
            return False

        enc_c = urllib.parse.quote(chat_id, safe="")
        enc_j = urllib.parse.quote(job_id, safe="")
        with self._chat_lock(chat_id):
            try:
                chat_data = self.agent_client.get(f"/api/v2/chats/{enc_c}")
                chat = chat_data["chat"] if isinstance(chat_data, dict) and "chat" in chat_data else chat_data
                msg_data = self.agent_client.get(f"/api/v2/chats/{enc_c}/messages", params={"limit": 200})
                rows = list((msg_data or {}).get("messages") or [])
            except HubHttpError as exc:
                if exc.status_code == 403:
                    self._fail_job(
                        job,
                        error_class="revoked",
                        error_code="chat_forbidden",
                        error_message="Agent no longer authorized for this chat",
                        pre_execution=True,
                    )
                    return False
                self._fail_job(
                    job,
                    error_class="transient" if exc.status_code >= 500 else "internal",
                    error_code=exc.code,
                    error_message=exc.message,
                    pre_execution=True,
                )
                return False

            existing_reply = next(
                (
                    r for r in rows
                    if r.get("sender_id") == self.agent_id
                    and r.get("reply_to_message_id") == message_id
                ),
                None,
            )
            if existing_reply is not None:
                self.worker_client.post(
                    f"/api/v2/jobs/{enc_j}/complete",
                    {
                        "worker_id": self.worker_id,
                        "lease_token": job["lease_token"],
                        "result_message_id": existing_reply["message_id"],
                    },
                )
                with self._state_lock:
                    self.state.setdefault("pending_jobs", {}).pop(chat_id, None)
                self._save_state()
                return True

            trigger_msg = next((r for r in rows if r.get("message_id") == message_id), None)
            if trigger_msg is None:
                self._fail_job(
                    job,
                    error_class="internal",
                    error_code="message_not_found",
                    error_message="Trigger message unavailable in chat history",
                    pre_execution=True,
                )
                return False

            with self._state_lock:
                self.state.setdefault("pending_jobs", {})[chat_id] = job_id
                sessions_map = self.state.setdefault("sessions", {})
                raw_session = sessions_map.get(chat_id)
            self._save_state()

            cmd_model, cmd_effort = command_model_and_effort(self.driver.command)
            with self._telemetry_guard:
                known_default = str((self._telemetry or {}).get("default_model") or "")
            turn_model = cmd_model or known_default
            turn_started = time.time()
            cancel_event = self._register_active(
                job_id,
                {
                    "project_id": project_id or "",
                    "chat_id": chat_id,
                    "job_id": job_id,
                    "message_id": message_id,
                    "sender_id": sender_id,
                    "workspace_access": str(job.get("workspace_access") or "chat_only"),
                    "model": turn_model,
                    "effort": cmd_effort,
                    "started_at": turn_started,
                    "phase": "running",
                },
            )
            stop_renew = threading.Event()
            renew_thread: threading.Thread | None = None
            pre_exec = True
            existing_session = SessionState.from_dict(raw_session)
            try:
                ws_file = self.cfg.get("workspaces_file") or (self.base_dir / "workspaces.json")
                shared_registry = load_shared_workspaces(ws_file, cache=self._workspace_cache)
                workspace = resolve_workspace(
                    self.cfg,
                    project_id,
                    vps_access=job.get("workspace_access"),
                    shared_registry=shared_registry,
                )
                eff_mode = workspace.mode if workspace else "chat_only"
                auth_epoch = job.get("auth_epoch")
                session_epoch = job.get("session_epoch")
                if existing_session is not None and not session_matches_workspace(
                    existing_session,
                    workspace,
                    auth_epoch=int(auth_epoch) if auth_epoch is not None else None,
                    session_epoch=int(session_epoch) if session_epoch is not None else None,
                ):
                    with self._state_lock:
                        self.state.setdefault("sessions", {}).pop(chat_id, None)
                    self._save_state()
                    existing_session = None

                prompt = build_prompt(
                    self.agent_id,
                    self.worker_id,
                    chat,
                    trigger_msg,
                    rows,
                    self.cfg,
                    workspace=workspace,
                    driver_instructions=self.driver.workspace_prompt_instructions(workspace),
                )
                cwd = Path(workspace.path) if workspace else self._session_dir(project_id, chat_id)
                timeout_sec = self._effective_timeout(job, eff_mode)
                renew_thread = self._start_lease_renewer(
                    job, cancel_event, stop_renew, lease_box, f"Running ({eff_mode})"
                )
                lock_ctx = (
                    workspace_write_lock(
                        self._ws_lock_dir,
                        workspace.path,
                        cancel_event=cancel_event,
                        lease_expires_at_fn=lambda: lease_box[0],
                    )
                    if workspace and workspace.mode == "read_write"
                    else contextlib.nullcontext()
                )
                with lock_ctx:
                    if cancel_event.is_set():
                        raise ExecutionCancelledError("Workspace access revoked or job cancelled")
                    pre_exec = False
                    turn_result = self.driver.run_turn(
                        DriverTurnRequest(
                            prompt=prompt,
                            timeout_sec=timeout_sec,
                            cwd=cwd,
                            workspace=workspace,
                            session=existing_session,
                            cancel_event=cancel_event,
                        )
                    )
                if cancel_event.is_set():
                    raise ExecutionCancelledError("Workspace access revoked or job cancelled")

                if turn_result.model:
                    turn_model = turn_result.model
                if isinstance(turn_result.rate_limits, dict):
                    parsed_q = parse_rate_limits_dict(turn_result.rate_limits)
                    if parsed_q:
                        self._merge_telemetry(
                            {
                                "quotas": parsed_q,
                                "quota_source": f"{self.driver.name}_stream",
                                "quota_updated_at": time.time(),
                            }
                        )

                outgoing: list[dict[str, str]] = []
                if self.cfg.get("structured_replies"):
                    eff_members = set(chat.get("effective_members") or [])
                    allowed_targets = (eff_members | {"deepak"}) - {self.agent_id, "all"}
                    max_out = max(0, int(self.cfg.get("max_outgoing_messages", 2)))
                    reply_text, outgoing = parse_reply(
                        turn_result.text, self.agent_id, allowed_targets, max_messages=max_out
                    )
                else:
                    reply_text = turn_result.text.strip()

                if not reply_text or len(reply_text) > MAX_REPLY_CHARS:
                    raise DriverError("internal", "invalid_reply", "Adapter returned an invalid reply")

                res = self.agent_client.post(
                    f"/api/v2/chats/{enc_c}/messages",
                    {
                        "to": [sender_id] if sender_id else ["all"],
                        "kind": "result",
                        "subject": f"Reply to seq #{trigger_msg.get('seq', '')}",
                        "body": reply_text,
                        "reply_to_message_id": message_id,
                    },
                )
                reply_msg = res["message"]
                self.worker_client.post(
                    f"/api/v2/jobs/{enc_j}/complete",
                    {
                        "worker_id": self.worker_id,
                        "lease_token": job["lease_token"],
                        "result_message_id": reply_msg["message_id"],
                    },
                )

                if turn_result.session_id:
                    ws_path, ws_mode = workspace_session_fingerprint(workspace)
                    new_sess = SessionState(
                        driver=self.driver.name,
                        session_id=turn_result.session_id,
                        workspace_path=ws_path,
                        workspace_mode=ws_mode,
                        auth_epoch=int(auth_epoch) if auth_epoch is not None else None,
                        session_epoch=int(session_epoch) if session_epoch is not None else None,
                    )
                    with self._state_lock:
                        self.state.setdefault("sessions", {})[chat_id] = new_sess.to_dict()
                with self._state_lock:
                    self.state.setdefault("pending_jobs", {}).pop(chat_id, None)
                self._save_state()

                with self._active_guard:
                    self._last_turn = {
                        "project_id": project_id or "",
                        "chat_id": chat_id,
                        "job_id": job_id,
                        "message_id": message_id,
                        "model": turn_model,
                        "effort": cmd_effort,
                        "duration_sec": turn_result.duration_sec or round(time.time() - turn_started, 2),
                        "status": "ok",
                        "finished_at": time.time(),
                        "usage": turn_result.usage,
                    }

                for out in outgoing:
                    with contextlib.suppress(Exception):
                        self.agent_client.post(
                            f"/api/v2/chats/{enc_c}/messages",
                            {
                                "to": [out["to"]],
                                "kind": out["kind"],
                                "subject": out["subject"] or f"Follow-up from {self.agent_id}",
                                "body": out["body"],
                            },
                        )
                return True

            except ExecutionCancelledError as exc:
                with self._state_lock:
                    self.state.setdefault("sessions", {}).pop(chat_id, None)
                    self.state.setdefault("pending_jobs", {}).pop(chat_id, None)
                self._save_state()
                self._fail_job(
                    job,
                    error_class="revoked",
                    error_code=exc.error_code,
                    error_message=exc.public_message,
                    pre_execution=pre_exec,
                )
                return False
            except DriverError as exc:
                with self._state_lock:
                    self.state.setdefault("pending_jobs", {}).pop(chat_id, None)
                    if not exc.preserve_session and exc.error_class not in ("timeout", "rate_limited", "transient"):
                        self.state.setdefault("sessions", {}).pop(chat_id, None)
                self._save_state()
                if exc.error_class == "auth_required":
                    self._auth_required = True
                    self._auth_error = exc.public_message
                with self._active_guard:
                    self._last_turn = {
                        "project_id": project_id or "",
                        "chat_id": chat_id,
                        "job_id": job_id,
                        "message_id": message_id,
                        "model": turn_model,
                        "effort": cmd_effort,
                        "duration_sec": round(time.time() - turn_started, 2),
                        "status": "error",
                        "error": exc.public_message,
                        "finished_at": time.time(),
                    }
                self._fail_job(
                    job,
                    error_class=exc.error_class,
                    error_code=exc.error_code,
                    error_message=exc.public_message,
                    pre_execution=exc.pre_execution or pre_exec,
                    retry_after=exc.retry_after,
                )
                return False
            except Exception as exc:
                clean = sanitize_public_error(exc)
                with self._state_lock:
                    self.state.setdefault("pending_jobs", {}).pop(chat_id, None)
                self._save_state()
                self._fail_job(
                    job,
                    error_class="internal",
                    error_code="worker_exception",
                    error_message=clean,
                    pre_execution=pre_exec,
                )
                return False
            finally:
                stop_renew.set()
                if renew_thread is not None:
                    renew_thread.join(timeout=2.0)
                self._unregister_active(job_id)

    def run(self, *, once: bool = False) -> None:
        self.state_file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        lock_path = self.state_file.with_suffix(".lock")
        with lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.heartbeat("idle")
            hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
            hb_thread.start()
            tel_thread: threading.Thread | None = None
            if not once and self.cfg.get("telemetry", True) is not False:
                tel_thread = threading.Thread(target=self._telemetry_loop, daemon=True)
                tel_thread.start()
            enc_w = urllib.parse.quote(self.worker_id, safe="")
            try:
                while not self.stop.is_set():
                    try:
                        params = {"once": 1, "timeout_sec": 2.0} if once else {"timeout_sec": 25.0}
                        for ev_name, payload in self.worker_client.stream_sse(
                            f"/api/v2/workers/{enc_w}/stream",
                            params=params,
                            timeout=40.0,
                        ):
                            if self.stop.is_set():
                                break
                            if ev_name == "cancel":
                                jid = payload.get("job_id")
                                if jid:
                                    self._cancel_job(str(jid))
                                continue
                            if ev_name == "job":
                                if once:
                                    self.handle_job(payload)
                                    return
                                threading.Thread(target=self.handle_job, args=(payload,), daemon=True).start()
                        if once:
                            return
                    except Exception as exc:
                        if once:
                            raise
                        print(f"[{self.worker_id}] Stream interrupted: {exc}", file=sys.stderr, flush=True)
                        self.stop.wait(2.0)
            finally:
                self.stop.set()
                hb_thread.join(timeout=3.0)
                if tel_thread is not None:
                    tel_thread.join(timeout=3.0)
                with contextlib.suppress(Exception):
                    self.heartbeat("offline")
