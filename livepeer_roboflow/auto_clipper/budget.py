"""Stage-level hard-cap accounting for Auto-Clipper recipes."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .models import StageCaps, StageLimitExceeded, StageName, StageUsage


class StageLedger:
    """Accumulate stage usage and reject the operation that crosses a cap."""

    def __init__(self, caps: Mapping[StageName, StageCaps]) -> None:
        self._caps = dict(caps)
        self._usage = {stage: StageUsage() for stage in self._caps}

    def record(
        self,
        stage: StageName,
        *,
        artifacts: int = 0,
        artifact_bytes: int = 0,
        cost_usd: float = 0,
    ) -> StageUsage:
        if artifacts < 0 or artifact_bytes < 0 or cost_usd < 0:
            raise ValueError("stage usage deltas cannot be negative")
        if not math.isfinite(cost_usd):
            raise ValueError("stage cost_usd must be finite")
        if stage not in self._caps:
            raise StageLimitExceeded(f"no caps configured for stage {stage.value!r}")

        previous = self._usage[stage]
        proposed = StageUsage(
            artifacts=previous.artifacts + artifacts,
            artifact_bytes=previous.artifact_bytes + artifact_bytes,
            cost_usd=previous.cost_usd + cost_usd,
        )
        cap = self._caps[stage]
        failures: list[str] = []
        if proposed.artifacts > cap.max_artifacts:
            failures.append(f"artifacts {proposed.artifacts}>{cap.max_artifacts}")
        if proposed.artifact_bytes > cap.max_artifact_bytes:
            failures.append(
                f"artifact_bytes {proposed.artifact_bytes}>{cap.max_artifact_bytes}"
            )
        if proposed.cost_usd > cap.max_cost_usd:
            failures.append(f"cost_usd {proposed.cost_usd}>{cap.max_cost_usd}")
        if failures:
            raise StageLimitExceeded(
                f"{stage.value} stage cap exceeded: {', '.join(failures)}"
            )
        self._usage[stage] = proposed
        return proposed

    def snapshot(self) -> dict[StageName, StageUsage]:
        return dict(self._usage)


__all__ = ["StageLedger"]
