"""Zero-dependency monotonic Crockford Base32 ULID helpers."""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
_LOCK = threading.Lock()
_LAST_MS = -1
_LAST_RAND = 0
_RAND_MASK = (1 << 80) - 1


def _encode_base32(value: int, length: int) -> str:
    chars = ["0"] * length
    for idx in range(length - 1, -1, -1):
        chars[idx] = _ALPHABET[value & 0x1F]
        value >>= 5
    return "".join(chars)


def _pack_ulid(ts_ms: int, rand80: int) -> str:
    ts_clamped = max(0, min(int(ts_ms), (1 << 48) - 1))
    return _encode_base32(ts_clamped, 10) + _encode_base32(rand80 & _RAND_MASK, 16)


def new_ulid(ts_ms: int | None = None) -> str:
    """Return a time-sortable 26-char ULID, strictly monotonic within the same ms."""
    global _LAST_MS, _LAST_RAND
    now_ms = int(time.time() * 1000) if ts_ms is None else max(0, int(ts_ms))
    with _LOCK:
        if now_ms <= _LAST_MS and ts_ms is None:
            now_ms = _LAST_MS
            _LAST_RAND = (_LAST_RAND + 1) & _RAND_MASK
            if _LAST_RAND == 0:
                now_ms += 1
                _LAST_MS = now_ms
        elif ts_ms is None:
            _LAST_MS = now_ms
            _LAST_RAND = int.from_bytes(os.urandom(10), "big")
        else:
            rand = int.from_bytes(os.urandom(10), "big")
            return _pack_ulid(now_ms, rand)
        return _pack_ulid(now_ms, _LAST_RAND)


def ulid_from_timestamp_and_seed(ts_ms: int, seed: str) -> str:
    """Deterministic time-sortable ULID derived from timestamp ms and seed string."""
    digest = hashlib.sha256(seed.encode("utf-8")).digest()
    rand80 = int.from_bytes(digest[:10], "big")
    return _pack_ulid(ts_ms, rand80)


def is_valid_ulid(value: str) -> bool:
    """Validate canonical 26-character Crockford Base32 ULID syntax."""
    return isinstance(value, str) and bool(_ULID_RE.match(value))
