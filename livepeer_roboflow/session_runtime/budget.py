"""Budget policy + tracker for bounded and unbounded sessions.

Unbounded streaming is unbounded spend unless the runtime enforces a stop policy (see the
spec "Bounded And Unbounded Sessions"). :class:`BudgetPolicy` captures the configured
limits; :class:`BudgetTracker` accumulates usage and reports whether a limit has been
exceeded along with an agent-actionable reason.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple


class BudgetExceededError(RuntimeError):
    """Raised when a session crosses a configured runtime budget limit."""


@dataclass
class BudgetPolicy:
    """Configured stop policy / spend limits for a session."""

    max_duration_seconds: Optional[float] = None
    max_cost_usd: Optional[float] = None
    max_gpu_seconds: Optional[float] = None
    max_artifact_mb: Optional[float] = None
    idle_timeout_seconds: Optional[float] = None
    bounded: bool = True

    def __post_init__(self) -> None:
        # An unbounded session with no stop condition is unbounded spend. Require at
        # least one hard limit so the runtime can always terminate it.
        if not self.bounded and not self._has_stop_condition():
            raise ValueError("unbounded session requires a stop policy")

    def _has_stop_condition(self) -> bool:
        return any(
            limit is not None and limit > 0
            for limit in (
                self.max_duration_seconds,
                self.max_cost_usd,
                self.max_gpu_seconds,
            )
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "bounded": self.bounded,
            "max_duration_seconds": self.max_duration_seconds,
            "max_cost_usd": self.max_cost_usd,
            "max_gpu_seconds": self.max_gpu_seconds,
            "max_artifact_mb": self.max_artifact_mb,
            "idle_timeout_seconds": self.idle_timeout_seconds,
        }

    @classmethod
    def from_pack_budget(
        cls,
        budget: Any,
        *,
        bounded: bool = True,
        max_duration_seconds: Optional[float] = None,
        idle_timeout_seconds: Optional[float] = None,
    ) -> "BudgetPolicy":
        """Build a policy from a ``PackBudget``-like object (or mapping / None)."""

        def _get(name: str) -> Optional[float]:
            if budget is None:
                return None
            if isinstance(budget, dict):
                value = budget.get(name)
            else:
                value = getattr(budget, name, None)
            return None if value is None else float(value)

        return cls(
            max_duration_seconds=(
                float(max_duration_seconds) if max_duration_seconds is not None else None
            ),
            max_cost_usd=_get("max_cost_usd"),
            max_gpu_seconds=_get("max_gpu_seconds"),
            max_artifact_mb=_get("max_artifact_mb"),
            idle_timeout_seconds=(
                float(idle_timeout_seconds) if idle_timeout_seconds is not None else None
            ),
            bounded=bounded,
        )


@dataclass
class BudgetTracker:
    """Accumulates usage against a :class:`BudgetPolicy`."""

    policy: BudgetPolicy
    started_at: Optional[float] = None
    cost_usd: float = 0.0
    gpu_seconds: float = 0.0
    artifact_mb: float = 0.0
    last_activity_at: Optional[float] = None
    _clock: Any = field(default=time.monotonic, repr=False)

    def start(self, *, now: Optional[float] = None) -> "BudgetTracker":
        """Mark the budget window as started."""

        moment = now if now is not None else self._clock()
        self.started_at = moment
        self.last_activity_at = moment
        return self

    # ----------------------------------------------------------- accumulation

    def add_cost(self, usd: float) -> None:
        self.cost_usd += float(usd)
        self.mark_activity()

    def add_gpu_seconds(self, seconds: float) -> None:
        self.gpu_seconds += float(seconds)
        self.mark_activity()

    def add_artifact_mb(self, megabytes: float) -> None:
        self.artifact_mb += float(megabytes)
        self.mark_activity()

    def mark_activity(self, *, now: Optional[float] = None) -> None:
        self.last_activity_at = now if now is not None else self._clock()

    # --------------------------------------------------------------- enforce

    def elapsed_seconds(self, *, now: Optional[float] = None) -> float:
        if self.started_at is None:
            return 0.0
        moment = now if now is not None else self._clock()
        return max(0.0, moment - self.started_at)

    def idle_seconds(self, *, now: Optional[float] = None) -> float:
        if self.last_activity_at is None:
            return 0.0
        moment = now if now is not None else self._clock()
        return max(0.0, moment - self.last_activity_at)

    def check(self, *, now: Optional[float] = None) -> Tuple[bool, Optional[str]]:
        """Return ``(exceeded, reason)``. ``reason`` is ``None`` when within budget."""

        policy = self.policy
        moment = now if now is not None else self._clock()

        if policy.max_duration_seconds is not None and policy.max_duration_seconds > 0:
            elapsed = self.elapsed_seconds(now=moment)
            if elapsed >= policy.max_duration_seconds:
                return (
                    True,
                    "max_duration_seconds exceeded "
                    f"({elapsed:.1f}s >= {policy.max_duration_seconds:.1f}s)",
                )

        if policy.max_cost_usd is not None and policy.max_cost_usd > 0:
            if self.cost_usd >= policy.max_cost_usd:
                return (
                    True,
                    "max_cost_usd exceeded "
                    f"(${self.cost_usd:.4f} >= ${policy.max_cost_usd:.4f})",
                )

        if policy.max_gpu_seconds is not None and policy.max_gpu_seconds > 0:
            if self.gpu_seconds >= policy.max_gpu_seconds:
                return (
                    True,
                    "max_gpu_seconds exceeded "
                    f"({self.gpu_seconds:.1f}s >= {policy.max_gpu_seconds:.1f}s)",
                )

        if policy.max_artifact_mb is not None and policy.max_artifact_mb > 0:
            if self.artifact_mb >= policy.max_artifact_mb:
                return (
                    True,
                    "max_artifact_mb exceeded "
                    f"({self.artifact_mb:.2f}MB >= {policy.max_artifact_mb:.2f}MB)",
                )

        if policy.idle_timeout_seconds is not None and policy.idle_timeout_seconds > 0:
            idle = self.idle_seconds(now=moment)
            if idle >= policy.idle_timeout_seconds:
                return (
                    True,
                    "idle_timeout_seconds exceeded "
                    f"({idle:.1f}s >= {policy.idle_timeout_seconds:.1f}s)",
                )

        return (False, None)

    def exceeded(self, *, now: Optional[float] = None) -> Tuple[bool, Optional[str]]:
        """Alias of :meth:`check` for readability at call sites."""

        return self.check(now=now)

    def snapshot(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        """Return a JSON-serializable snapshot of usage + limits."""

        exceeded, reason = self.check(now=now)
        snap: Dict[str, Any] = dict(self.policy.as_dict())
        snap.update(
            {
                "elapsed_seconds": round(self.elapsed_seconds(now=now), 3),
                "idle_seconds": round(self.idle_seconds(now=now), 3),
                "cost_usd": round(self.cost_usd, 6),
                "gpu_seconds": round(self.gpu_seconds, 3),
                "artifact_mb": round(self.artifact_mb, 3),
                "exceeded": exceeded,
                "reason": reason,
            }
        )
        return snap


__all__ = ["BudgetExceededError", "BudgetPolicy", "BudgetTracker"]
