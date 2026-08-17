"""Stable, sortable-ish identifiers for sessions, descriptors, events, artifacts.

IDs look like ``sess_01J7Z9Q...`` (a short prefix + 26 Crockford base32 chars). The
generator is deterministic-friendly: pass ``seed`` (and/or ``ts_ms``) so unit tests can
assert exact IDs. With no seed, a process-random value is used.
"""

from __future__ import annotations

import os
import struct
import time
from typing import Optional

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _b32_crockford(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_id(prefix: str, *, seed: Optional[int] = None, ts_ms: Optional[int] = None) -> str:
    """Return ``{prefix}_{26 char base32}``.

    The first 48 bits encode a millisecond timestamp (so ids sort roughly by time);
    the remaining bits are random unless ``seed`` is given for reproducibility.
    """

    if ts_ms is None:
        ts_ms = int(time.time() * 1000) if seed is None else 0
    if seed is None:
        rand = int.from_bytes(os.urandom(10), "big")
    else:
        # Deterministic pseudo-random from the seed; stable across runs/platforms.
        rand = (seed * 0x9E3779B97F4A7C15) & ((1 << 80) - 1)
    value = ((ts_ms & ((1 << 48) - 1)) << 80) | (rand & ((1 << 80) - 1))
    return f"{prefix}_{_b32_crockford(value, 26)}"


def session_id(*, seed: Optional[int] = None) -> str:
    return new_id("sess", seed=seed)


def event_id(*, seed: Optional[int] = None) -> str:
    return new_id("evt", seed=seed)


def descriptor_id(*, seed: Optional[int] = None) -> str:
    return new_id("desc", seed=seed)


def artifact_id(*, seed: Optional[int] = None) -> str:
    return new_id("art", seed=seed)


def index_id(*, seed: Optional[int] = None) -> str:
    return new_id("idx", seed=seed)


def document_id(*, seed: Optional[int] = None) -> str:
    return new_id("doc", seed=seed)


__all__ = [
    "new_id",
    "session_id",
    "event_id",
    "descriptor_id",
    "artifact_id",
    "index_id",
    "document_id",
]
