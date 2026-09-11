"""Normalized source resolution and typed media ingress contracts."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Literal, Optional, Protocol, Union

VideoReference = Union[str, int, Callable[[], Any]]
AdapterTier = Literal[1, 2, 3]
TimestampQuality = Literal["source_pts", "fixed_rate", "wall_clock"]
MediaResolutionMode = Literal["auto", "finite", "live"]
MediaStatusType = Literal[
    "media.started",
    "media.discontinuity",
    "media.gap",
    "media.ended",
    "media.closed",
    "media.error",
]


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
    error_code: Optional[str] = None
    suggested_fix: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        payload = {
            "ok": self.ok,
            "adapter_id": self.adapter_id,
            "checks": list(self.checks),
            "error": self.error,
            "actions": list(self.actions),
        }
        if self.error_code is not None:
            payload["error_code"] = self.error_code
        if self.suggested_fix is not None:
            payload["suggested_fix"] = self.suggested_fix
        return payload


@dataclass(frozen=True)
class MediaSelectionPolicy:
    """Application-owned public-platform media selection policy."""

    mode: MediaResolutionMode = "auto"
    require_video: bool = True
    require_audio: bool = False
    max_height: int | None = None
    allow_download: bool = True
    max_download_bytes: int | None = None
    max_duration_seconds: int | None = None


@dataclass(frozen=True)
class AudioTap:
    """Deprecated audio stream description kept for source preflight compatibility.

    New synchronized media paths should consume ``SourcePlan.audio_port`` or
    ``MediaSession.audio`` instead of this URI-shaped sidecar description.
    """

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
    """Deprecated compatibility source plan plus typed media contract handles.

    ``video_uri``, ``audio_tap``, and ``timebase`` remain serialized for the
    existing preflight/resolve-source surface. New synchronized media code
    should use ``timeline``, ``video_port``, ``audio_port``, or a
    context-managed ``MediaSession`` returned by the same adapter registry.
    """

    adapter_id: str
    tier: AdapterTier
    source_uri: str
    video_uri: Optional[VideoReference] = field(
        metadata={"deprecated": "use video_port.roboflow_reference"}
    )
    audio_tap: Optional[AudioTap] = field(metadata={"deprecated": "use audio_port"})
    timebase: dict[str, Any] = field(metadata={"deprecated": "use timeline"})
    listener: Optional[ListenerPlan] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    timeline: Optional["MediaTimeline"] = None
    video_port: Optional["VideoPort"] = field(default=None, repr=False, compare=False)
    audio_port: Optional["AudioPort"] = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {
            "adapter_id": self.adapter_id,
            "tier": self.tier,
            "source_uri": self.source_uri,
            "video_uri": _video_reference_descriptor(self.video_uri),
            "audio_tap": self.audio_tap.as_dict() if self.audio_tap else None,
            "timebase": dict(self.timebase),
            "listener": self.listener.as_dict() if self.listener else None,
            "metadata": dict(self.metadata),
            "timeline": self.timeline.as_dict() if self.timeline else None,
            "media_ports": {
                "video": self.video_port is not None,
                "audio": self.audio_port is not None,
            },
        }


@dataclass(frozen=True)
class SourceContext:
    """Runtime context passed to adapter preflight/start/open operations."""

    session_id: str
    session_dir: Path
    timebase: dict[str, Any]
    source_id: str = "source"
    timeline: Optional["MediaTimeline"] = None
    source_policy: Optional[MediaSelectionPolicy] = None

    def media_timeline(self) -> "MediaTimeline":
        if self.timeline is not None:
            return self.timeline
        origin = _parse_context_origin(self.timebase)
        if origin is None:
            raise ValueError(
                "SourceContext.timebase must include media_time_zero_wallclock, "
                "session_started_at, or origin_utc"
            )
        return MediaTimeline(
            timeline_id=str(self.timebase.get("timeline_id") or self.session_id),
            origin_utc=origin,
            time_base=Fraction(1, 1_000_000_000),
        )


@dataclass(frozen=True)
class MediaTimeline:
    """Common exact timeline for synchronized media from one external source."""

    timeline_id: str
    origin_utc: datetime
    time_base: Fraction = Fraction(1, 1_000_000_000)

    def as_dict(self) -> dict[str, Any]:
        origin = self.origin_utc.astimezone(timezone.utc)
        text = origin.isoformat(timespec="milliseconds")
        if text.endswith("+00:00"):
            text = text[:-6] + "Z"
        return {
            "timeline_id": self.timeline_id,
            "origin_utc": text,
            "time_base": {
                "numerator": self.time_base.numerator,
                "denominator": self.time_base.denominator,
            },
        }


@dataclass(frozen=True)
class TimedVideoFrame:
    """A video frame with authoritative common-timeline timing."""

    source_id: str
    sequence: int
    start_ns: int
    end_ns: int
    discontinuity_id: int
    width: int
    height: int
    pixel_format: str
    data: bytes
    original_pts: Optional[int] = None
    original_time_base: Optional[Fraction] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "sequence": self.sequence,
            "start_ns": self.start_ns,
            "end_ns": self.end_ns,
            "discontinuity_id": self.discontinuity_id,
            "width": self.width,
            "height": self.height,
            "pixel_format": self.pixel_format,
            "data_bytes": len(self.data),
            "original_pts": self.original_pts,
            "original_time_base": _fraction_dict(self.original_time_base),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class VideoFrameTiming:
    """Payload-free source timing sidecar for a decoded video frame."""

    source_id: str
    sequence: int
    start_ns: int
    end_ns: int
    discontinuity_id: int
    width: int
    height: int
    pixel_format: str
    original_pts: Optional[int] = None
    original_time_base: Optional[Fraction] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_frame(cls, frame: TimedVideoFrame) -> "VideoFrameTiming":
        return cls(
            source_id=frame.source_id,
            sequence=frame.sequence,
            start_ns=frame.start_ns,
            end_ns=frame.end_ns,
            discontinuity_id=frame.discontinuity_id,
            width=frame.width,
            height=frame.height,
            pixel_format=frame.pixel_format,
            original_pts=frame.original_pts,
            original_time_base=frame.original_time_base,
            metadata=dict(frame.metadata),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "sequence": self.sequence,
            "start_ns": self.start_ns,
            "end_ns": self.end_ns,
            "discontinuity_id": self.discontinuity_id,
            "width": self.width,
            "height": self.height,
            "pixel_format": self.pixel_format,
            "original_pts": self.original_pts,
            "original_time_base": _fraction_dict(self.original_time_base),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class AudioFrame:
    """An audio frame with authoritative common-timeline timing.

    ``sample_format`` names the normalized PCM encoding, for example
    ``pcm_s16le``.
    """

    source_id: str
    sequence: int
    start_ns: int
    end_ns: int
    discontinuity_id: int
    pcm: bytes
    sample_rate: int
    channels: int
    sample_format: str
    original_pts: Optional[int] = None
    original_time_base: Optional[Fraction] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "sequence": self.sequence,
            "start_ns": self.start_ns,
            "end_ns": self.end_ns,
            "discontinuity_id": self.discontinuity_id,
            "pcm_bytes": len(self.pcm),
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "sample_format": self.sample_format,
            "original_pts": self.original_pts,
            "original_time_base": _fraction_dict(self.original_time_base),
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class MediaStatus:
    """Typed source/session status emitted by synchronized media sessions."""

    event_type: MediaStatusType
    source_id: str
    timeline_id: str
    sequence: int
    discontinuity_id: int = 0
    start_ns: Optional[int] = None
    end_ns: Optional[int] = None
    message: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "source_id": self.source_id,
            "timeline_id": self.timeline_id,
            "sequence": self.sequence,
            "discontinuity_id": self.discontinuity_id,
            "start_ns": self.start_ns,
            "end_ns": self.end_ns,
            "message": self.message,
            "metadata": dict(self.metadata),
        }


class FrameTimestampMapper(Protocol):
    """Correlate stock Roboflow frame metadata with source timeline bounds."""

    def frame_timing(self, frame_id: int) -> VideoFrameTiming | None: ...

    def map_frame_id(self, frame_id: int) -> VideoFrameTiming | None: ...


class VideoPort(Protocol):
    """Typed video port from one media session."""

    source_id: str
    timeline_id: str
    roboflow_reference: VideoReference
    timestamp_quality: TimestampQuality
    timestamp_mapper: FrameTimestampMapper

    def frames(self) -> AsyncIterator[TimedVideoFrame]: ...


class AudioPort(Protocol):
    """Typed audio port from one media session."""

    source_id: str
    timeline_id: str

    def frames(self) -> AsyncIterator[AudioFrame]: ...


class MediaSession(Protocol):
    """One context-managed synchronized media source open."""

    timeline: MediaTimeline
    video: VideoPort | None
    audio: AudioPort | None

    @property
    def status(self) -> AsyncIterator[MediaStatus]: ...

    async def aclose(self) -> None: ...

    async def __aenter__(self) -> "MediaSession": ...

    async def __aexit__(self, *_: Any) -> None: ...


@dataclass(frozen=True)
class DoctorResult:
    """Aggregate adapter/template validation result."""

    ok: bool
    adapters: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "adapters": list(self.adapters)}


class SourceResolutionError(RuntimeError):
    """Raised when no source adapter can resolve a URI or preflight fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "source_resolution_failed",
    ) -> None:
        super().__init__(message)
        self.code = code


def _parse_context_origin(timebase: dict[str, Any]) -> Optional[datetime]:
    raw = (
        timebase.get("media_time_zero_wallclock")
        or timebase.get("session_started_at")
        or timebase.get("origin_utc")
    )
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            pass
        else:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
    return None


def _video_reference_descriptor(value: Optional[VideoReference]) -> Any:
    if value is None or isinstance(value, (str, int)):
        return value
    if callable(value):
        return {
            "kind": "callable",
            "module": getattr(value, "__module__", type(value).__module__),
            "qualname": getattr(
                value,
                "__qualname__",
                getattr(value, "__name__", type(value).__qualname__),
            ),
        }
    value_type = type(value)
    return {
        "kind": "object",
        "type": f"{value_type.__module__}.{value_type.__qualname__}",
    }


def _fraction_dict(value: Optional[Fraction]) -> Optional[dict[str, int]]:
    if value is None:
        return None
    return {"numerator": value.numerator, "denominator": value.denominator}


__all__ = [
    "AdapterRequirements",
    "AdapterTier",
    "AudioFrame",
    "AudioPort",
    "AudioTap",
    "DoctorResult",
    "FrameTimestampMapper",
    "ListenerPlan",
    "MediaResolutionMode",
    "MediaSession",
    "MediaSelectionPolicy",
    "MediaStatus",
    "MediaStatusType",
    "MediaTimeline",
    "PreflightResult",
    "SourceContext",
    "SourcePlan",
    "SourceResolutionError",
    "TimedVideoFrame",
    "TimestampQuality",
    "VideoFrameTiming",
    "VideoPort",
    "VideoReference",
]
