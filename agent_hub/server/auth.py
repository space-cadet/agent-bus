"""Authentication, credentials, cookies (with v2 cutover compat), and device pairing."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Request

from agent_hub.server.errors import ApiError
from agent_hub.server.store import OWNER_AGENT_ID, OWNER_PRINCIPAL_ID, HubStore
from agent_hub.ulid import new_ulid

SESSION_COOKIE_NAME = "agenthub_session"
LEGACY_SESSION_COOKIE_NAME = "agentbus_session"
CSRF_HEADER_NAME = "x-agent-hub"
LEGACY_CSRF_HEADER_NAME = "x-agent-bus-hub"
SESSION_TTL_SEC = 30 * 24 * 3600
PAIR_CODE_TTL_SEC = 600.0
PAIR_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{3,80}$")
VALID_ROLES = ("admin", "device", "agent", "worker", "host")
MUTATING_METHODS = {"POST", "PATCH", "PUT", "DELETE"}


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sign_session(secret: str, issued_at: int, *, legacy: bool = False) -> str:
    prefix = "agentbus-session" if legacy else "agenthub-session"
    payload = str(int(issued_at))
    sig = hmac.new(
        secret.encode("utf-8"),
        f"{prefix}:{payload}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{sig}"


def verify_session_value(secret: str, value: str, *, legacy: bool = False) -> bool:
    if not value or "." not in value:
        return False
    issued_s, sig = value.split(".", 1)
    try:
        issued_at = int(issued_s)
    except ValueError:
        return False
    now_s = int(time.time())
    if issued_at > now_s + 300 or (now_s - issued_at) > SESSION_TTL_SEC:
        return False
    expected = sign_session(secret, issued_at, legacy=legacy).split(".", 1)[1]
    return hmac.compare_digest(sig, expected)


@dataclass(frozen=True)
class AuthPrincipal:
    principal_id: str
    role: str
    display_name: str
    agent_id: str | None = None
    host_id: str | None = None
    auth_method: str = "bearer"
    credential_id: str | None = None

    @property
    def is_owner(self) -> bool:
        return self.role in ("admin", "device")

    def to_public(self) -> dict[str, Any]:
        return {
            "principal_id": self.principal_id,
            "role": self.role,
            "display_name": self.display_name,
            "agent_id": self.agent_id,
            "host_id": self.host_id,
            "auth_method": self.auth_method,
            "is_owner": self.is_owner,
        }


class PairingCodes:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._codes: dict[str, float] = {}
        self._failures: list[float] = []

    def _prune(self, now_t: float) -> None:
        self._codes = {k: exp for k, exp in self._codes.items() if exp > now_t}
        self._failures = [t for t in self._failures if now_t - t < PAIR_CODE_TTL_SEC]

    def create(self) -> tuple[str, float]:
        with self._lock:
            now_t = time.time()
            self._prune(now_t)
            code = "".join(secrets.choice(PAIR_CODE_ALPHABET) for _ in range(8))
            exp = now_t + PAIR_CODE_TTL_SEC
            self._codes[code] = exp
            return code, exp

    def locked(self) -> bool:
        with self._lock:
            self._prune(time.time())
            return len(self._failures) >= 20

    def consume(self, raw_code: str) -> bool:
        clean = raw_code.strip().upper().replace("-", "").replace(" ", "")
        with self._lock:
            now_t = time.time()
            self._prune(now_t)
            if len(self._failures) >= 20:
                return False
            exp = self._codes.pop(clean, None)
            if exp is not None and exp > now_t:
                return True
            self._failures.append(now_t)
            return False


class AuthService:
    def __init__(self, store: HubStore, session_secret: str) -> None:
        self.store = store
        self.session_secret = session_secret
        self.pairing = PairingCodes()

    def ensure_admin_token(self) -> str | None:
        """Create an admin credential if none exists; return raw token only when newly created."""
        with self.store.read_conn() as conn:
            existing = conn.execute(
                """SELECT c.credential_id
                   FROM credentials c
                   JOIN principals p ON p.principal_id = c.principal_id
                   WHERE p.role = 'admin' AND c.revoked_at IS NULL
                   LIMIT 1"""
            ).fetchone()
            if existing:
                return None
        raw = secrets.token_urlsafe(32)
        now = time.time()
        with self.store.write_tx() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO principals
                   (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at)
                   VALUES (?, 'admin', 'Deepak', ?, NULL, '{}', 0, ?)""",
                (OWNER_PRINCIPAL_ID, OWNER_AGENT_ID, now),
            )
            conn.execute(
                """INSERT INTO credentials
                   (credential_id, principal_id, token_hash, label, scopes_json, created_at)
                   VALUES (?, ?, ?, 'admin', '["*"]', ?)""",
                (new_ulid(), OWNER_PRINCIPAL_ID, sha256_hex(raw), now),
            )
        return raw

    def authenticate_bearer(self, raw_token: str) -> AuthPrincipal | None:
        token = raw_token.strip()
        if not token:
            return None
        digest = sha256_hex(token)
        now = time.time()
        with self.store.read_conn() as conn:
            row = conn.execute(
                """SELECT c.credential_id, c.revoked_at, p.principal_id, p.role,
                          p.display_name, p.agent_id, p.host_id, p.disabled
                   FROM credentials c
                   JOIN principals p ON p.principal_id = c.principal_id
                   WHERE c.token_hash = ?""",
                (digest,),
            ).fetchone()
        if not row or row["revoked_at"] is not None or int(row["disabled"] or 0) == 1:
            return None
        with self.store.write_tx() as conn:
            conn.execute(
                "UPDATE credentials SET last_used_at = ? WHERE credential_id = ?",
                (now, row["credential_id"]),
            )
            conn.execute(
                "UPDATE principals SET last_seen_at = ? WHERE principal_id = ?",
                (now, row["principal_id"]),
            )
        return AuthPrincipal(
            principal_id=str(row["principal_id"]),
            role=str(row["role"]),
            display_name=str(row["display_name"]),
            agent_id=row["agent_id"],
            host_id=row["host_id"],
            auth_method="bearer",
            credential_id=str(row["credential_id"]),
        )

    def authenticate_login_token(self, raw_token: str) -> AuthPrincipal:
        principal = self.authenticate_bearer(raw_token)
        if not principal or principal.role != "admin":
            raise ApiError(401, "unauthorized", "Invalid administrator token")
        return principal

    def authenticate_request(self, request: Request) -> AuthPrincipal:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            raw = auth_header[7:].strip()
            principal = self.authenticate_bearer(raw)
            if not principal:
                raise ApiError(401, "unauthorized", "Invalid or revoked bearer token")
            return principal

        cookie_val = request.cookies.get(SESSION_COOKIE_NAME, "")
        valid_cookie = bool(cookie_val and verify_session_value(self.session_secret, cookie_val, legacy=False))
        if not valid_cookie:
            legacy_val = request.cookies.get(LEGACY_SESSION_COOKIE_NAME, "")
            valid_cookie = bool(legacy_val and verify_session_value(self.session_secret, legacy_val, legacy=True))

        if valid_cookie:
            if request.method.upper() in MUTATING_METHODS:
                csrf = request.headers.get(CSRF_HEADER_NAME) or request.headers.get(LEGACY_CSRF_HEADER_NAME)
                if not csrf:
                    raise ApiError(403, "csrf_required", "Missing CSRF header for cookie-authenticated mutation")
            return AuthPrincipal(
                principal_id=OWNER_PRINCIPAL_ID,
                role="admin",
                display_name="Deepak",
                agent_id=OWNER_AGENT_ID,
                auth_method="cookie",
            )

        raise ApiError(401, "unauthorized", "Authentication required")

    def issue_session_cookie_value(self) -> str:
        return sign_session(self.session_secret, int(time.time()), legacy=False)

    def create_credential(
        self,
        *,
        role: str,
        display_name: str = "",
        agent_id: str | None = None,
        host_id: str | None = None,
        principal_id: str | None = None,
        label: str = "",
        scopes: list[str] | None = None,
    ) -> tuple[dict[str, Any], str]:
        if role not in VALID_ROLES:
            raise ApiError(400, "invalid_role", f"Unsupported role: {role}")
        now = time.time()
        raw = secrets.token_urlsafe(32)
        cred_id = new_ulid()
        with self.store.write_tx() as conn:
            pid = principal_id
            if not pid:
                if role == "admin":
                    pid = OWNER_PRINCIPAL_ID
                elif role == "agent":
                    if not agent_id:
                        raise ApiError(400, "invalid_request", "agent_id is required for agent credentials")
                    arow = conn.execute("SELECT agent_id FROM agents WHERE agent_id = ?", (agent_id,)).fetchone()
                    if not arow:
                        raise ApiError(404, "agent_not_found", f"Unknown agent: {agent_id}")
                    pid = f"agent:{agent_id}"
                elif role == "host":
                    if not host_id:
                        raise ApiError(400, "invalid_request", "host_id is required for host credentials")
                    pid = f"host:{host_id}"
                elif role == "worker":
                    pid = f"worker:{new_ulid()}"
                else:
                    pid = f"device:{new_ulid()}"
            conn.execute(
                """INSERT OR IGNORE INTO principals
                   (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at)
                   VALUES (?, ?, ?, ?, ?, '{}', 0, ?)""",
                (pid, role, display_name or pid, agent_id, host_id, now),
            )
            conn.execute(
                """INSERT INTO credentials
                   (credential_id, principal_id, token_hash, label, scopes_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    cred_id,
                    pid,
                    sha256_hex(raw),
                    (label or display_name or role)[:80],
                    json.dumps(scopes or []),
                    now,
                ),
            )
            rec = {
                "credential_id": cred_id,
                "principal_id": pid,
                "role": role,
                "agent_id": agent_id,
                "host_id": host_id,
                "label": (label or display_name or role)[:80],
                "created_at": now,
            }
        return rec, raw

    def list_credentials(self) -> list[dict[str, Any]]:
        with self.store.read_conn() as conn:
            rows = conn.execute(
                """SELECT c.credential_id, c.principal_id, c.label, c.scopes_json,
                          c.created_at, c.last_used_at, c.revoked_at,
                          p.role, p.display_name, p.agent_id, p.host_id
                   FROM credentials c
                   JOIN principals p ON p.principal_id = c.principal_id
                   ORDER BY c.created_at DESC"""
            ).fetchall()
        return [
            {
                "credential_id": r["credential_id"],
                "principal_id": r["principal_id"],
                "role": r["role"],
                "display_name": r["display_name"],
                "agent_id": r["agent_id"],
                "host_id": r["host_id"],
                "label": r["label"],
                "scopes": json.loads(r["scopes_json"] or "[]"),
                "created_at": float(r["created_at"]),
                "last_used_at": float(r["last_used_at"]) if r["last_used_at"] is not None else None,
                "revoked_at": float(r["revoked_at"]) if r["revoked_at"] is not None else None,
            }
            for r in rows
        ]

    def revoke_credential(self, credential_id: str) -> dict[str, Any]:
        now = time.time()
        with self.store.write_tx() as conn:
            cur = conn.execute(
                "UPDATE credentials SET revoked_at = ? WHERE credential_id = ? AND revoked_at IS NULL",
                (now, credential_id),
            )
            if cur.rowcount == 0:
                row = conn.execute(
                    "SELECT credential_id FROM credentials WHERE credential_id = ?",
                    (credential_id,),
                ).fetchone()
                if not row:
                    raise ApiError(404, "credential_not_found", f"Credential not found: {credential_id}")
        return {"ok": True, "credential_id": credential_id, "revoked_at": now}

    def register_device(
        self,
        *,
        code: str,
        device_id: str,
        name: str = "",
        platform: str = "unknown",
        version: str = "",
    ) -> tuple[dict[str, Any], str]:
        if self.pairing.locked():
            raise ApiError(429, "pairing_locked", "Too many invalid pairing codes; try again in 10 minutes")
        if not code or not self.pairing.consume(code):
            raise ApiError(401, "invalid_pairing_code", "Invalid or expired pairing code")
        clean_id = device_id.strip()
        if not DEVICE_ID_RE.match(clean_id):
            raise ApiError(400, "invalid_device_id", "Invalid device id")
        raw = secrets.token_urlsafe(32)
        now = time.time()
        pid = f"device:{clean_id}"
        meta = {
            "device_id": clean_id,
            "platform": (platform.strip() or "unknown")[:40],
            "version": version.strip()[:80],
        }
        disp = (name.strip() or clean_id)[:80]
        with self.store.write_tx() as conn:
            conn.execute(
                """INSERT INTO principals
                   (principal_id, role, display_name, agent_id, host_id, meta_json, disabled, created_at, last_seen_at)
                   VALUES (?, 'device', ?, NULL, NULL, ?, 0, ?, ?)
                   ON CONFLICT(principal_id) DO UPDATE SET
                     display_name = excluded.display_name,
                     meta_json = excluded.meta_json,
                     disabled = 0,
                     last_seen_at = excluded.last_seen_at""",
                (pid, disp, json.dumps(meta), now, now),
            )
            conn.execute(
                "UPDATE credentials SET revoked_at = ? WHERE principal_id = ? AND revoked_at IS NULL",
                (now, pid),
            )
            cred_id = new_ulid()
            conn.execute(
                """INSERT INTO credentials
                   (credential_id, principal_id, token_hash, label, scopes_json, created_at, last_used_at)
                   VALUES (?, ?, ?, ?, '["owner"]', ?, ?)""",
                (cred_id, pid, sha256_hex(raw), disp, now, now),
            )
        return (
            {
                "id": clean_id,
                "principal_id": pid,
                "name": disp,
                "platform": meta["platform"],
                "version": meta["version"],
                "created_at": now,
                "last_seen_at": now,
            },
            raw,
        )

    def list_devices(self) -> list[dict[str, Any]]:
        with self.store.read_conn() as conn:
            rows = conn.execute(
                """SELECT principal_id, display_name, meta_json, disabled, created_at, last_seen_at
                   FROM principals
                   WHERE role = 'device' AND disabled = 0
                   ORDER BY created_at DESC"""
            ).fetchall()
        out = []
        for r in rows:
            meta = json.loads(r["meta_json"] or "{}")
            dev_id = meta.get("device_id") or str(r["principal_id"]).removeprefix("device:")
            out.append(
                {
                    "id": dev_id,
                    "principal_id": r["principal_id"],
                    "name": r["display_name"],
                    "platform": meta.get("platform", "unknown"),
                    "version": meta.get("version", ""),
                    "created_at": float(r["created_at"]),
                    "last_seen_at": float(r["last_seen_at"]) if r["last_seen_at"] is not None else None,
                }
            )
        return out

    def remove_device(self, device_id: str) -> dict[str, Any]:
        pid = f"device:{device_id}"
        now = time.time()
        with self.store.write_tx() as conn:
            row = conn.execute(
                "SELECT principal_id FROM principals WHERE principal_id = ? AND role = 'device'",
                (pid,),
            ).fetchone()
            if not row:
                raise ApiError(404, "device_not_found", f"Device not found: {device_id}")
            conn.execute("UPDATE principals SET disabled = 1 WHERE principal_id = ?", (pid,))
            conn.execute(
                "UPDATE credentials SET revoked_at = ? WHERE principal_id = ? AND revoked_at IS NULL",
                (now, pid),
            )
        return {"ok": True, "id": device_id}


def require_owner(principal: AuthPrincipal) -> None:
    if not principal.is_owner:
        raise ApiError(403, "forbidden", "Owner access required")


def require_admin(principal: AuthPrincipal) -> None:
    if principal.role != "admin":
        raise ApiError(403, "forbidden", "Administrator access required")


def require_worker_or_owner(principal: AuthPrincipal, worker_id: str) -> None:
    if principal.is_owner:
        return
    if principal.role == "worker" and principal.principal_id in (f"worker:{worker_id}", worker_id):
        return
    if principal.role == "worker" and principal.display_name == worker_id:
        return
    raise ApiError(403, "forbidden", "Worker credential does not match worker_id")


def require_host_or_owner(principal: AuthPrincipal, host_id: str) -> None:
    if principal.is_owner:
        return
    if principal.role == "host" and principal.host_id == host_id:
        return
    raise ApiError(403, "forbidden", "Host credential does not match host_id")
