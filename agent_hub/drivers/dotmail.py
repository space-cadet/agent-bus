"""Content-free email wake notifier and scoped cloud client for Dot/Emmy on /api/v2/."""

from __future__ import annotations

import contextlib
import fcntl
import json
import re
import signal
import subprocess
import time
import urllib.parse
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from pathlib import Path
from typing import Any, Callable

from agent_hub.clients.http import HubClient, HubHttpError, atomic_write_json, read_token_file

MIN_INTERVAL = 31 * 60
SUBJECT = "AGENT-BUS-EMMY-WAKE-V1"
EMAIL_RE = re.compile(r"[a-zA-Z0-9_.+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\Z")
DEFAULT_OWNER = "deepak"
DEFAULT_OWNER_ONLY_ROOMS = frozenset({"agent-bus/emmy-dotmail-test"})
DOTMAIL_USER_AGENT = "agent-hub-dotmail/3.0"


def _room_key(project_id: str | None, chat_slug: str | None, chat_id: str) -> str:
    proj = project_id or "standalone"
    room = chat_slug or chat_id
    return f"{proj}/{room}"


def allowed_senders_for_room(
    cfg: dict[str, Any],
    project_id: str | None,
    room: str,
) -> set[str]:
    owner = str(cfg.get("owner") or DEFAULT_OWNER)
    mode = str(cfg.get("mode") or "single_room")
    if mode != "room_aware":
        return {owner}
    key = f"{project_id or 'standalone'}/{room}"
    owner_only = set(cfg.get("owner_only_rooms") or DEFAULT_OWNER_ONLY_ROOMS)
    if key in owner_only:
        return {owner}
    room_senders = cfg.get("room_senders") if isinstance(cfg.get("room_senders"), dict) else {}
    if key in room_senders:
        return set(room_senders[key])
    return set(cfg.get("senders") or [owner])


def wake_mail(sender: str, recipient: str, now: float, *, subject: str = SUBJECT) -> bytes:
    if not EMAIL_RE.fullmatch(sender) or not EMAIL_RE.fullmatch(recipient):
        raise ValueError("Invalid configured mail address")
    msg = EmailMessage(policy=SMTP)
    msg["From"] = sender
    msg["To"] = recipient
    msg["Subject"] = subject
    msg["Date"] = formatdate(now, usegmt=True)
    msg.set_content("Agent Hub wake hint. Retrieve authorised work from the authenticated bus.\n")
    return msg.as_bytes()


def maybe_send(
    state_file: Path,
    ids: list[str],
    sender: str,
    recipient: str,
    send_fn: Callable[[bytes], Any],
    *,
    now: float | None = None,
    subject: str = SUBJECT,
) -> bool:
    """Coalesce queued job IDs into one content-free wake mail; reserve cooldown BEFORE SMTP."""
    ts = time.time() if now is None else float(now)
    if not ids:
        return False
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    last = state.get("last_attempt")
    if last is not None and (ts - float(last)) < MIN_INTERVAL:
        return False
    atomic_write_json(
        state_file,
        {"last_attempt": ts, "pending_count": len(ids)},
        mode=0o600,
    )
    send_fn(wake_mail(sender, recipient, ts, subject=subject))
    return True


def cooldown_telemetry_item(state_file: Path, *, now: float | None = None) -> dict[str, Any]:
    ts = time.time() if now is None else float(now)
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.is_file() else {}
    last = state.get("last_attempt")
    if last is None:
        return {"label": "31m email wake", "window_mins": 31, "used_percent": 0.0, "status": "ready"}
    elapsed = max(0.0, ts - float(last))
    if elapsed >= MIN_INTERVAL:
        return {"label": "31m email wake", "window_mins": 31, "used_percent": 0.0, "status": "ready"}
    rem_sec = MIN_INTERVAL - elapsed
    return {
        "label": "31m email wake",
        "window_mins": 31,
        "used_percent": round((rem_sec / MIN_INTERVAL) * 100.0, 1),
        "resets_at": float(last) + MIN_INTERVAL,
        "remaining": f"{max(1, int(round(rem_sec / 60.0)))}m",
        "status": "cooldown",
    }


def _make_client(cfg: dict[str, Any], token_key: str, *, base_url_override: str | None = None) -> HubClient:
    url = base_url_override or str(cfg.get("server_url") or "")
    tok_file_key = f"{token_key}_file"

    def _tok() -> str:
        if cfg.get(tok_file_key):
            return read_token_file(cfg[tok_file_key])
        raw = str(cfg.get(token_key) or "").strip()
        if not raw:
            raise RuntimeError(f"Missing {token_key} in dotmail config")
        return raw

    return HubClient(url, _tok, user_agent=DOTMAIL_USER_AGENT, timeout=20.0)


def _match_room_filter(
    cfg: dict[str, Any],
    *,
    project_id: str | None,
    chat_slug: str | None,
    chat_id: str,
) -> tuple[bool, str]:
    mode = str(cfg.get("mode") or "single_room")
    room = chat_slug or chat_id
    if mode == "single_room":
        exp_proj = str(cfg.get("project") or "")
        exp_room = str(cfg.get("room") or "")
        if project_id == exp_proj and (chat_slug == exp_room or chat_id == exp_room):
            return True, room
        return False, room
    if mode == "room_aware":
        allowed_projects = cfg.get("allowed_projects")
        if isinstance(allowed_projects, list) and "*" not in allowed_projects:
            if (project_id or "standalone") not in allowed_projects:
                return False, room
        allowed_rooms = cfg.get("allowed_rooms")
        if isinstance(allowed_rooms, list):
            keys = {_room_key(project_id, chat_slug, chat_id), f"{project_id or 'standalone'}/{chat_id}"}
            if not (keys & set(allowed_rooms)):
                return False, room
        return True, room
    raise ValueError(f"Unsupported dotmail mode: {mode}")


class DotmailNotifier:
    """Polls /api/v2/jobs for a cloud email-wake worker and emits one 31m-cooldown SMTP hint."""

    def __init__(
        self,
        config: dict[str, Any],
        state_file: Path,
        *,
        worker_client: HubClient | None = None,
        agent_client: HubClient | None = None,
        send_fn: Callable[[bytes], Any] | None = None,
    ) -> None:
        self.cfg = dict(config)
        self.state_file = Path(state_file).expanduser()
        self.worker_id = str(self.cfg.get("worker_id") or self.cfg.get("instance_id") or "dot@cloud:email-v1")
        self.agent_id = str(self.cfg.get("agent_id") or self.cfg.get("agent") or "dot")
        self.worker_client = worker_client or _make_client(self.cfg, "worker_token" if "worker_token" in self.cfg or "worker_token_file" in self.cfg else "instance_credential")
        self.agent_client = agent_client or (
            _make_client(self.cfg, "agent_token")
            if ("agent_token" in self.cfg or "agent_token_file" in self.cfg)
            else self.worker_client
        )
        self._send_fn = send_fn or self._default_sendmail
        self._chat_cache: dict[str, dict[str, Any]] = {}

    def _default_sendmail(self, data: bytes) -> None:
        subprocess.run(
            ["/usr/sbin/sendmail", "-i", "-f", self.cfg["sender"], self.cfg["recipient"]],
            input=data,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=30,
        )

    def _get_chat(self, chat_id: str) -> dict[str, Any] | None:
        cached = self._chat_cache.get(chat_id)
        if cached and (time.time() - float(cached.get("_fetched_at") or 0)) < 60.0:
            return cached
        enc = urllib.parse.quote(chat_id, safe="")
        try:
            data = self.agent_client.get(f"/api/v2/chats/{enc}")
        except HubHttpError:
            return None
        chat = data.get("chat") if isinstance(data, dict) else None
        if isinstance(chat, dict):
            chat["_fetched_at"] = time.time()
            self._chat_cache[chat_id] = chat
            return chat
        return None

    def eligible_job_ids(self) -> list[str]:
        res = self.worker_client.get(
            "/api/v2/jobs",
            params={"state": "queued", "agent_id": self.agent_id, "limit": 200},
        )
        jobs = res.get("jobs") if isinstance(res, dict) else []
        eligible: list[str] = []
        for job in jobs or []:
            if not isinstance(job, dict) or job.get("state") != "queued":
                continue
            cid = str(job.get("chat_id") or "")
            pid = job.get("project_id")
            sender_id = str(job.get("sender_id") or "")
            chat = self._get_chat(cid)
            if not chat:
                continue
            if chat.get("autonomy") != "auto":
                continue
            if self.agent_id not in (chat.get("effective_members") or []):
                continue
            if int(job.get("hops") or 0) > int(chat.get("max_a2a_hops") or 6):
                continue
            chat_slug = chat.get("slug")
            ok, room = _match_room_filter(self.cfg, project_id=pid, chat_slug=chat_slug, chat_id=cid)
            if not ok:
                continue
            allowed = allowed_senders_for_room(self.cfg, pid, room)
            if sender_id not in allowed:
                continue
            eligible.append(str(job["job_id"]))
        return eligible

    def heartbeat(self, state: str = "idle", *, now: float | None = None) -> None:
        enc = urllib.parse.quote(self.worker_id, safe="")
        item = cooldown_telemetry_item(self.state_file, now=now)
        self.worker_client.post(
            f"/api/v2/workers/{enc}/heartbeat",
            {
                "state": state,
                "capabilities": {"wake_mode": "email"},
                "telemetry": {"quotas": [item], "quota_source": "dotmail_cooldown"},
            },
        )

    def tick(self, *, now: float | None = None) -> bool:
        self.heartbeat("idle", now=now)
        ids = self.eligible_job_ids()
        subject = str(self.cfg.get("subject") or SUBJECT)
        return maybe_send(
            self.state_file,
            ids,
            self.cfg["sender"],
            self.cfg["recipient"],
            self._send_fn,
            now=now,
            subject=subject,
        )

    def run(self, *, once: bool = False, poll_interval_sec: float = 15.0) -> None:
        def _stop(*_args: Any) -> None:
            raise KeyboardInterrupt

        signal.signal(signal.SIGTERM, _stop)
        self.state_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.state_file.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                while True:
                    try:
                        sent = self.tick()
                        if sent:
                            print("Dotmail wake hint sent", flush=True)
                    except (OSError, subprocess.SubprocessError, HubHttpError) as exc:
                        print(f"Dotmail tick error: {exc}", flush=True)
                    if once:
                        return
                    time.sleep(max(1.0, poll_interval_sec))
            except KeyboardInterrupt:
                pass
            finally:
                with contextlib.suppress(Exception):
                    self.heartbeat("offline")


class DotmailClient:
    """Scoped cloud client for Dot/Emmy claiming /api/v2/ jobs in strict chat_only mode."""

    def __init__(
        self,
        config: dict[str, Any],
        state_file: Path,
        *,
        worker_client: HubClient | None = None,
        agent_client: HubClient | None = None,
    ) -> None:
        self.cfg = dict(config)
        self.state_file = Path(state_file).expanduser()
        self.worker_id = str(self.cfg.get("worker_id") or self.cfg.get("instance_id") or "dot@cloud:email-v1")
        self.agent_id = str(self.cfg.get("agent_id") or self.cfg.get("agent") or "dot")
        self.owner = str(self.cfg.get("owner") or DEFAULT_OWNER)
        self.worker_client = worker_client or _make_client(self.cfg, "worker_token" if "worker_token" in self.cfg or "worker_token_file" in self.cfg else "instance_token")
        self.agent_client = agent_client or _make_client(self.cfg, "agent_token")

    def validate_job_scope(self, job: dict[str, Any]) -> tuple[str | None, str]:
        if str(job.get("agent_id") or "") != self.agent_id:
            raise ValueError("Unexpected delivery agent scope")
        ws = job.get("workspace_access")
        if ws is not None and ws != "chat_only":
            raise ValueError("Cloud email worker cannot accept local workspace access")
        ok, room = _match_room_filter(
            self.cfg,
            project_id=job.get("project_id"),
            chat_slug=job.get("chat_slug"),
            chat_id=str(job.get("chat_id") or ""),
        )
        if not ok:
            raise ValueError("Room outside allowed scope")
        return job.get("project_id"), room

    def _skip_job(self, job: dict[str, Any], reason: str) -> None:
        enc = urllib.parse.quote(str(job["job_id"]), safe="")
        self.worker_client.post(
            f"/api/v2/jobs/{enc}/fail",
            {
                "worker_id": self.worker_id,
                "lease_token": job["lease_token"],
                "error_class": "skipped",
                "error_code": "scope_skipped",
                "error_message": reason,
            },
        )

    def claim(self, *, max_skips: int = 20) -> dict[str, Any] | None:
        enc_w = urllib.parse.quote(self.worker_id, safe="")
        for _ in range(max_skips + 1):
            res = self.worker_client.post(f"/api/v2/workers/{enc_w}/claim", {})
            job = res.get("job") if isinstance(res, dict) else None
            if not isinstance(job, dict):
                return None
            try:
                pid, room = self.validate_job_scope(job)
            except ValueError as exc:
                msg = str(exc)
                if msg == "Room outside allowed scope":
                    self._skip_job(job, msg)
                    continue
                self._skip_job(job, msg)
                raise
            allowed = allowed_senders_for_room(self.cfg, pid, room)
            if str(job.get("sender_id") or "") not in allowed:
                self._skip_job(job, "Sender not authorised for room")
                continue
            return job
        return None

    def get_request(self) -> dict[str, Any] | None:
        job: dict[str, Any] | None = None
        if self.state_file.is_file():
            loaded = json.loads(self.state_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and time.time() < float(loaded.get("lease_expires_at") or 0):
                job = loaded
            else:
                self.state_file.unlink(missing_ok=True)
        if job is None:
            job = self.claim()
            if job is None:
                return None
            atomic_write_json(self.state_file, job, mode=0o600)
            enc_j = urllib.parse.quote(str(job["job_id"]), safe="")
            self.worker_client.post(
                f"/api/v2/jobs/{enc_j}/heartbeat",
                {"worker_id": self.worker_id, "lease_token": job["lease_token"], "state": "running"},
            )
        pid, room = self.validate_job_scope(job)
        allowed = allowed_senders_for_room(self.cfg, pid, room)
        enc_c = urllib.parse.quote(str(job["chat_id"]), safe="")
        rows = (self.agent_client.get(f"/api/v2/chats/{enc_c}/messages", params={"limit": 200}) or {}).get("messages") or []
        msg = next((x for x in rows if x.get("message_id") == job.get("message_id") and x.get("sender_id") in allowed), None)
        if msg is None:
            raise ValueError("Original message unavailable")
        from_owner = msg.get("sender_id") == self.owner
        return {
            "job_id": job["job_id"],
            "chat_id": job["chat_id"],
            "project_id": pid,
            "room": room,
            "message_id": msg["message_id"],
            "seq": msg.get("seq"),
            "sender_id": msg["sender_id"],
            "kind": msg.get("kind"),
            "subject": msg.get("subject", ""),
            "body": msg.get("body", ""),
            "from_owner": from_owner,
            "owner_authorized_action": from_owner,
            "workspace_access": "chat_only",
        }

    def reply(self, body: str) -> dict[str, Any]:
        if not self.state_file.is_file():
            raise RuntimeError("No pending claimed job")
        job = json.loads(self.state_file.read_text(encoding="utf-8"))
        pid, room = self.validate_job_scope(job)
        allowed = allowed_senders_for_room(self.cfg, pid, room)
        sender_id = str(job.get("sender_id") or "")
        if sender_id not in allowed:
            raise ValueError("Unapproved reply scope")
        cid = str(job["chat_id"])
        mid = str(job["message_id"])
        enc_c = urllib.parse.quote(cid, safe="")
        rows = (self.agent_client.get(f"/api/v2/chats/{enc_c}/messages", params={"limit": 200}) or {}).get("messages") or []
        existing = next(
            (
                r for r in rows
                if r.get("sender_id") == self.agent_id
                and r.get("reply_to_message_id") == mid
            ),
            None,
        )
        if existing:
            reply_msg = existing
        else:
            if time.time() >= float(job.get("lease_expires_at") or 0) - 5:
                raise RuntimeError("Lease expired; wait for a fresh claim")
            clean_body = str(body or "").strip()
            if not clean_body or len(clean_body) > 16000:
                raise ValueError("Invalid reply length")
            try:
                res = self.agent_client.post(
                    f"/api/v2/chats/{enc_c}/messages",
                    {
                        "to": [sender_id],
                        "kind": "result",
                        "subject": f"Reply to {mid}",
                        "body": clean_body,
                        "reply_to_message_id": mid,
                    },
                )
                reply_msg = res["message"]
            except HubHttpError as exc:
                if exc.status_code == 403:
                    self.state_file.unlink(missing_ok=True)
                    raise PermissionError("Agent is no longer authorized to reply in this room") from exc
                raise
        enc_j = urllib.parse.quote(str(job["job_id"]), safe="")
        with contextlib.suppress(HubHttpError):
            self.worker_client.post(
                f"/api/v2/jobs/{enc_j}/complete",
                {
                    "worker_id": self.worker_id,
                    "lease_token": job["lease_token"],
                    "result_message_id": reply_msg["message_id"],
                },
            )
        self.state_file.unlink(missing_ok=True)
        return {
            "project_id": pid,
            "chat_id": cid,
            "room": room,
            "request_message_id": mid,
            "reply_message_id": reply_msg["message_id"],
        }

    def status(self) -> dict[str, Any]:
        pending = json.loads(self.state_file.read_text(encoding="utf-8")) if self.state_file.is_file() else None
        return {
            "mode": str(self.cfg.get("mode") or "single_room"),
            "agent_id": self.agent_id,
            "worker_id": self.worker_id,
            "has_pending": isinstance(pending, dict),
            "pending_chat_id": pending.get("chat_id") if isinstance(pending, dict) else None,
            "pending_job_id": pending.get("job_id") if isinstance(pending, dict) else None,
        }
