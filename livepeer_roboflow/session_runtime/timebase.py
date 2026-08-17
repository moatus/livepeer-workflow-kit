"""Canonical media timebase + wallclock mapping for a session.

The session runtime uses ``media_time_seconds`` as the canonical inter-block timebase
(see the spec "Timebase"). Every event/descriptor that also needs wallclock carries a
mapping back to wallclock so audio, video, transcript, frames, and search results align.

``MediaTimebase`` holds the two anchors:

- ``session_started_at``          wallclock when the session began (ISO-8601, ``...Z``)
- ``media_time_zero_wallclock``   wallclock that corresponds to ``media_time = 0.0`` (the
  instant the first media sample is observed); defaults to ``session_started_at``.

``media_to_wallclock(seconds)`` maps a media-time offset to a wallclock ISO timestamp.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional


def _parse_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp, tolerating a trailing ``Z``."""

    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _format_iso(value: datetime) -> str:
    """Format a datetime as an ISO-8601 UTC timestamp ending in ``Z``."""

    aware = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = aware.isoformat(timespec="milliseconds")
    if text.endswith("+00:00"):
        text = text[:-6] + "Z"
    return text


@dataclass
class MediaTimebase:
    """Maps canonical media time (seconds from media start) to wallclock."""

    session_started_at: str
    media_time_zero_wallclock: Optional[str] = None
    kind: str = "media"

    def __post_init__(self) -> None:
        if self.media_time_zero_wallclock is None:
            self.media_time_zero_wallclock = self.session_started_at

    @property
    def zero_wallclock(self) -> str:
        """Wallclock (ISO) that corresponds to ``media_time = 0.0``."""

        return self.media_time_zero_wallclock or self.session_started_at

    def as_dict(self) -> Dict[str, Any]:
        """Return the timebase mapping as a plain dict (spec "Timebase" shape)."""

        return {
            "kind": self.kind,
            "session_started_at": self.session_started_at,
            "media_time_zero_wallclock": self.zero_wallclock,
        }

    def media_to_wallclock(self, seconds: float) -> str:
        """Return the wallclock ISO timestamp for a media-time offset ``seconds``."""

        base = _parse_iso(self.zero_wallclock)
        return _format_iso(base + timedelta(seconds=float(seconds)))

    @classmethod
    def now(
        cls,
        *,
        clock: Optional[Any] = None,
        media_time_zero_wallclock: Optional[str] = None,
    ) -> "MediaTimebase":
        """Create a timebase anchored at the current wallclock.

        ``clock`` is an injectable callable returning a timezone-aware ``datetime``
        (defaults to ``datetime.now(timezone.utc)``) so unit tests are deterministic.
        """

        started = utc_now_iso(clock=clock)
        return cls(
            session_started_at=started,
            media_time_zero_wallclock=media_time_zero_wallclock or started,
        )


@dataclass
class SharedAVTimebase:
    """Align audio/video PTS from one demux clock onto canonical media time.

    The fanout process preserves a single upstream clock. Callers record decoded
    audio/video PTS here; both tracks are normalized against the first observed
    upstream timestamp, rather than separate process start times.
    """

    mapping: MediaTimebase
    # Runtime audio and video readers expose media-relative timestamps: sample
    # offsets and frame-number/FPS offsets already begin at zero. Anchoring to the
    # first callback would make whichever worker happens to report first own the
    # origin and can shift the other track negative.
    _origin_pts_seconds: Optional[float] = 0.0
    _latest: Dict[str, float] = field(default_factory=dict)

    def observe(self, track: str, pts_seconds: float) -> float:
        if track not in {"audio", "video"}:
            raise ValueError("track must be 'audio' or 'video'")
        pts = float(pts_seconds)
        if self._origin_pts_seconds is None:
            self._origin_pts_seconds = pts
        media_seconds = pts - self._origin_pts_seconds
        self._latest[track] = media_seconds
        return media_seconds

    def marker_drift_seconds(
        self,
        *,
        audio_pts_seconds: float,
        video_pts_seconds: float,
    ) -> float:
        """Return absolute sync-marker drift on the shared upstream PTS clock."""

        return abs(float(audio_pts_seconds) - float(video_pts_seconds))

    def snapshot(self) -> Dict[str, Any]:
        return {
            **self.mapping.as_dict(),
            "clock_source": "shared_upstream_pts",
            "origin_pts_seconds": self._origin_pts_seconds,
            "latest_media_seconds": dict(self._latest),
        }


def utc_now_iso(*, clock: Optional[Any] = None) -> str:
    """Return the current UTC wallclock as an ISO-8601 string ending in ``Z``."""

    if clock is not None:
        moment = clock()
    else:
        moment = datetime.now(timezone.utc)
    return _format_iso(moment)


__all__ = ["MediaTimebase", "SharedAVTimebase", "utc_now_iso"]
