"""Session lifecycle state + ``status.json`` writer.

A :class:`Session` is the runtime's view of one workflow execution against a live media
session: its state machine, identifiers, timebase, and rolling counts. The session owns
``status.json`` (see the spec "Runtime-Owned Persistence"). The :class:`SessionState`
enum is the lifecycle from the spec "Session Lifecycle".
"""

from __future__ import annotations

import enum
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

from .timebase import utc_now_iso


class SessionState(str, enum.Enum):
    """Explicit session lifecycle states (spec "Session Lifecycle")."""

    CREATED = "created"
    STARTING = "starting"
    RUNNING = "running"
    DRAINING = "draining"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    EXPIRED = "expired"

    def __str__(self) -> str:  # pragma: no cover - trivial
        return self.value


# Terminal states a session cannot transition out of.
TERMINAL_STATES = frozenset(
    {
        SessionState.COMPLETED,
        SessionState.CANCELLED,
        SessionState.FAILED,
        SessionState.EXPIRED,
    }
)


@dataclass
class Session:
    """Runtime view of a single workflow execution / media session."""

    session_id: str
    pack_id: Optional[str] = None
    state: SessionState = SessionState.CREATED
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: Optional[str] = None
    heartbeat_at: Optional[str] = None
    timebase: Dict[str, Any] = field(default_factory=dict)
    counts: Dict[str, Any] = field(default_factory=dict)
    budget: Dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    degradation_reasons: list[str] = field(default_factory=list)
    error: Optional[str] = None

    def __post_init__(self) -> None:
        if self.updated_at is None:
            self.updated_at = self.created_at
        # Normalize a string state into the enum for convenience.
        if not isinstance(self.state, SessionState):
            self.state = SessionState(str(self.state))

    # ------------------------------------------------------------------ state

    def transition(self, state: SessionState, *, clock: Optional[Any] = None) -> "Session":
        """Move to ``state`` and bump ``updated_at``."""

        if not isinstance(state, SessionState):
            state = SessionState(str(state))
        self.state = state
        self.touch(clock=clock)
        return self

    def touch(self, *, clock: Optional[Any] = None) -> str:
        """Update ``updated_at`` to now; return the new timestamp."""

        self.updated_at = utc_now_iso(clock=clock)
        return self.updated_at

    def heartbeat(self, *, clock: Optional[Any] = None) -> str:
        """Record a liveness heartbeat; returns the heartbeat timestamp."""

        stamp = utc_now_iso(clock=clock)
        self.heartbeat_at = stamp
        self.updated_at = stamp
        return stamp

    def set_error(self, message: str, *, clock: Optional[Any] = None) -> None:
        """Record a failure message and bump ``updated_at``."""

        self.error = message
        self.touch(clock=clock)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    # ------------------------------------------------------------------ output

    def to_status_dict(self) -> Dict[str, Any]:
        """Serialize the session to the ``status.json`` payload."""

        status: Dict[str, Any] = {
            "session_id": self.session_id,
            "pack_id": self.pack_id,
            "state": str(self.state),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "heartbeat_at": self.heartbeat_at,
            "timebase": dict(self.timebase),
            "budget": dict(self.budget),
            "counts": dict(self.counts),
            "degraded": self.degraded,
            "degradation_reasons": list(self.degradation_reasons),
        }
        if self.error is not None:
            status["error"] = self.error
        return status

    def write_status(self, path: Any) -> Path:
        """Write ``status.json`` to ``path`` (atomically) and return the path."""

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_status_dict(), indent=2, sort_keys=False)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(payload + "\n", encoding="utf-8")
        tmp.replace(target)
        return target


__all__ = ["Session", "SessionState", "TERMINAL_STATES"]
