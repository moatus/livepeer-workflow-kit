"""Normalized source resolution contracts for the session runtime."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal, Optional, Union

VideoReference = Union[str, int]
AdapterTier = Literal[1, 2, 3]


@dataclass(frozen=True)
class AdapterRequirements:
    """External resources an adapter needs before it can start."""

    binaries: tuple[str, ...] = ()
    network: tuple[str, ...] = ()
    listeners: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "binaries": list(self.binaries),
            "network": list(self.network),
            "listeners": list(self.listeners),
        }


@dataclass(frozen=True)
class PreflightResult:
    """Actionable, side-effect-free adapter readiness result."""

    ok: bool
    adapter_id: str
    checks: tuple[dict[str, Any], ...] = ()
    error: Optional[str] = None
    actions: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "adapter_id": self.adapter_id,
            "checks": list(self.checks),
            "error": self.error,
            "actions": list(self.actions),
        }


@dataclass(frozen=True)
class AudioTap:
    """Runtime-owned audio stream description, outside the Roboflow graph."""

    uri: str
    transport: Literal["demux", "device", "pipe", "network", "listener"]
    format: str = "pcm_s16le"
    sample_rate: int = 16_000
    channels: int = 1
    start_media_seconds: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ListenerPlan:
    """Tier-3 listener endpoints exposed by an in-process or managed server."""

    kind: str
    publish_uri: str
    video_uri: str
    control_uri: Optional[str] = None
    endpoints: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SourcePlan:
    """Normalized ``{video_uri, audio_tap, timebase}`` source plan."""

    adapter_id: str
    tier: AdapterTier
    source_uri: str
    video_uri: Optional[VideoReference]
    audio_tap: Optional[AudioTap]
    timebase: dict[str, Any]
    listener: Optional[ListenerPlan] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "tier": self.tier,
            "source_uri": self.source_uri,
            "video_uri": self.video_uri,
            "audio_tap": self.audio_tap.as_dict() if self.audio_tap else None,
            "timebase": dict(self.timebase),
            "listener": self.listener.as_dict() if self.listener else None,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class SourceContext:
    """Runtime context passed to adapter preflight/start operations."""

    session_id: str
    session_dir: Path
    timebase: dict[str, Any]


@dataclass(frozen=True)
class DoctorResult:
    """Aggregate adapter/template validation result."""

    ok: bool
    adapters: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "adapters": list(self.adapters)}


class SourceResolutionError(RuntimeError):
    """Raised when no source adapter can resolve a URI or preflight fails."""


__all__ = [
    "AdapterRequirements",
    "AdapterTier",
    "AudioTap",
    "DoctorResult",
    "ListenerPlan",
    "PreflightResult",
    "SourceContext",
    "SourcePlan",
    "SourceResolutionError",
    "VideoReference",
]
