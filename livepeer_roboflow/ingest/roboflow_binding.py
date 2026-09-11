"""Roboflow video-source binding for synchronized media video ports."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable as AbcCallable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
import threading
from typing import Any, AsyncIterator, Callable, Literal, Mapping, get_args, get_origin
from urllib.parse import unquote, urlparse

from .models import (
    MediaStatus,
    TimedVideoFrame,
    VideoFrameTiming,
    VideoPort,
)

BindingMode = Literal["producer", "local_uri"]
MediaStatusHandler = Callable[[MediaStatus], None]
_DEFAULT_TIMING_SIDECAR_SIZE = 2048
_DEFAULT_SOURCE_DISCOVERY_TIMEOUT_SECONDS = 1.0
_LOCAL_RELAY_SCHEMES = {"http", "https", "rtmp", "rtsp", "tcp", "udp"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class RoboflowVideoBindingError(RuntimeError):
    """Raised when a video port cannot be bound before stock pipeline start."""


@dataclass(frozen=True)
class RoboflowVideoBindingSelection:
    """Side-effect-free binding decision made before execution."""

    ok: bool
    mode: BindingMode | None
    reason: str
    producer_supported: bool
    local_uri: str | int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mode": self.mode,
            "reason": self.reason,
            "producer_supported": self.producer_supported,
            "local_uri": self.local_uri,
        }


@dataclass
class BoundRoboflowVideo:
    """A selected stock Roboflow video reference plus prediction enrichment."""

    mode: BindingMode
    video_reference: str | int | Callable[[], Any]
    source_id: str
    timeline_id: str
    timestamp_quality: str
    selected_before_execution: bool
    _sidecar: "_RoboflowFrameTimingSidecar" = field(repr=False, compare=False)
    producer_count: int = 0
    source_discontinuity_id: int = 0
    _media_status_handler: MediaStatusHandler | None = field(
        default=None,
        repr=False,
        compare=False,
    )
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _status_sequence: int = 0
    _pending_source_error_reconnect: bool = False
    _pending_recreated_producer_id: int | None = None
    _last_recreated_producer_signal_id: int = 1

    def enrich_prediction(
        self,
        prediction: Any,
        video_frame: Any,
    ) -> dict[str, Any]:
        """Wrap a stock prediction without mutating the Roboflow output payload."""

        frame_id = _frame_id(video_frame)
        timing = self._sidecar.map_frame_id(frame_id) if frame_id is not None else None
        return {
            "event_type": "visual.prediction",
            "source_id": self.source_id,
            "timeline_id": self.timeline_id,
            "discontinuity_id": timing.discontinuity_id
            if timing is not None
            else self.source_discontinuity_id,
            "start_ns": timing.start_ns if timing is not None else None,
            "end_ns": timing.end_ns if timing is not None else None,
            "timestamp_quality": self.timestamp_quality,
            "roboflow_frame_id": frame_id,
            "binding": {
                "mode": self.mode,
                "selected_before_execution": self.selected_before_execution,
            },
            "source_timing": timing.as_dict() if timing is not None else None,
            "prediction": prediction,
        }

    def status_update_handler(self, update: Any) -> None:
        """Project stock recoverable source failures into media discontinuities."""

        if not _is_source_error_status(update):
            return
        with self._lock:
            if self._pending_source_error_reconnect:
                return
            previous = self.source_discontinuity_id
            self.source_discontinuity_id += 1
            current = self.source_discontinuity_id
            self._pending_source_error_reconnect = True
        self._emit_media_status(
            "media.discontinuity",
            discontinuity_id=current,
            message="stock Roboflow source reconnect",
            metadata={
                "reason": "stock_source_error",
                "previous_discontinuity_id": previous,
                "new_discontinuity_id": current,
                "producer_count": self.producer_count,
            },
        )

    def _emit_media_status(
        self,
        event_type: Literal["media.error", "media.discontinuity"],
        *,
        discontinuity_id: int | None = None,
        message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        with self._lock:
            self._status_sequence += 1
            sequence = self._status_sequence
            current_discontinuity_id = (
                self.source_discontinuity_id
                if discontinuity_id is None
                else discontinuity_id
            )
        if self._media_status_handler is None:
            return
        self._media_status_handler(
            MediaStatus(
                event_type=event_type,
                source_id=self.source_id,
                timeline_id=self.timeline_id,
                sequence=sequence,
                discontinuity_id=current_discontinuity_id,
                message=message,
                metadata=dict(metadata or {}),
            )
        )

    def _producer_recreated(self, producer_id: int) -> None:
        with self._lock:
            self._pending_recreated_producer_id = producer_id

    def _producer_yielded_frame(self, producer_id: int) -> None:
        with self._lock:
            if producer_id <= 1:
                return
            if self._pending_source_error_reconnect:
                self._pending_source_error_reconnect = False
                self._pending_recreated_producer_id = None
                self._last_recreated_producer_signal_id = max(
                    self._last_recreated_producer_signal_id,
                    producer_id,
                )
                return
            if (
                self._pending_recreated_producer_id != producer_id
                or self._last_recreated_producer_signal_id >= producer_id
            ):
                return
            previous = self.source_discontinuity_id
            self.source_discontinuity_id += 1
            current = self.source_discontinuity_id
            self._last_recreated_producer_signal_id = producer_id
            self._pending_recreated_producer_id = None
        self._emit_media_status(
            "media.discontinuity",
            discontinuity_id=current,
            message="stock Roboflow recreated video producer",
            metadata={
                "reason": "stock_producer_recreated",
                "previous_discontinuity_id": previous,
                "new_discontinuity_id": current,
                "producer_id": producer_id,
                "producer_count": self.producer_count,
            },
        )

    def _producer_not_open(self, producer_id: int) -> None:
        with self._lock:
            if (
                producer_id <= 1
                or self._pending_recreated_producer_id != producer_id
                or self._pending_source_error_reconnect
            ):
                return
            self._pending_recreated_producer_id = None
            self._last_recreated_producer_signal_id = max(
                self._last_recreated_producer_signal_id,
                producer_id,
            )
        self._emit_media_status(
            "media.error",
            message="stock Roboflow recreated video producer ended before yielding a frame",
            metadata={
                "reason": "stock_producer_recreated_not_open",
                "producer_id": producer_id,
                "producer_count": self.producer_count,
            },
        )


class RoboflowVideoBinding:
    """Select a stock Roboflow-compatible reference for one typed video port."""

    def __init__(
        self,
        *,
        producer_supported: bool | None = None,
        fallback_local_uri: str | int | None = None,
        source_discovery_timeout_seconds: float = _DEFAULT_SOURCE_DISCOVERY_TIMEOUT_SECONDS,
    ) -> None:
        self._producer_supported = producer_supported
        self._fallback_local_uri = fallback_local_uri
        self._source_discovery_timeout_seconds = max(
            0.001,
            float(source_discovery_timeout_seconds),
        )

    def validate(self, video_port: VideoPort) -> RoboflowVideoBindingSelection:
        producer_supported = self._supports_producer()
        if producer_supported:
            return RoboflowVideoBindingSelection(
                ok=True,
                mode="producer",
                reason="installed Roboflow accepts callable VideoFrameProducer sources",
                producer_supported=True,
            )
        local_uri = self._fallback_local_uri
        if local_uri is not None:
            validation_error = _local_uri_validation_error(local_uri)
            if validation_error is not None:
                return RoboflowVideoBindingSelection(
                    ok=False,
                    mode=None,
                    reason=f"declared local URI fallback is invalid: {validation_error}",
                    producer_supported=False,
                )
            return RoboflowVideoBindingSelection(
                ok=True,
                mode="local_uri",
                reason="producer seam unavailable; declared local URI fallback selected",
                producer_supported=False,
                local_uri=local_uri,
            )
        return RoboflowVideoBindingSelection(
            ok=False,
            mode=None,
            reason="installed Roboflow producer seam is unavailable and no local URI fallback was declared",
            producer_supported=False,
        )

    def bind(
        self,
        video_port: VideoPort,
        *,
        on_media_status: MediaStatusHandler | None = None,
    ) -> BoundRoboflowVideo:
        selection = self.validate(video_port)
        if not selection.ok or selection.mode is None:
            raise RoboflowVideoBindingError(selection.reason)
        sidecar = _RoboflowFrameTimingSidecar(max_entries=_DEFAULT_TIMING_SIDECAR_SIZE)
        bound = BoundRoboflowVideo(
            mode=selection.mode,
            video_reference=selection.local_uri
            if selection.mode == "local_uri"
            else lambda: self._producer(video_port, sidecar, bound),
            source_id=video_port.source_id,
            timeline_id=video_port.timeline_id,
            timestamp_quality=video_port.timestamp_quality,
            selected_before_execution=True,
            _sidecar=sidecar,
            _media_status_handler=on_media_status,
        )
        return bound

    def _producer(
        self,
        video_port: VideoPort,
        sidecar: "_RoboflowFrameTimingSidecar",
        bound: BoundRoboflowVideo,
    ) -> "RoboflowVideoFrameProducer":
        with bound._lock:
            bound.producer_count += 1
            producer_id = bound.producer_count
        if producer_id > 1:
            bound._producer_recreated(producer_id)
        return RoboflowVideoFrameProducer(
            frames=video_port.frames,
            sidecar=sidecar,
            producer_id=producer_id,
            on_media_status=bound._emit_media_status,
            on_frame_accepted=bound._producer_yielded_frame,
            on_not_open=bound._producer_not_open,
            source_properties=_source_properties_hint(video_port),
            source_discovery_timeout_seconds=self._source_discovery_timeout_seconds,
        )

    def _supports_producer(self) -> bool:
        if self._producer_supported is not None:
            return self._producer_supported
        return installed_roboflow_supports_callable_video_reference()


class RoboflowVideoFrameProducer:
    """Synchronous stock ``VideoFrameProducer`` facade over a typed video port."""

    def __init__(
        self,
        *,
        frames: Callable[[], AsyncIterator[TimedVideoFrame]],
        sidecar: "_RoboflowFrameTimingSidecar",
        producer_id: int,
        on_media_status: Callable[..., None] | None = None,
        on_frame_accepted: Callable[[int], None] | None = None,
        on_not_open: Callable[[int], None] | None = None,
        source_properties: Mapping[str, Any] | None = None,
        source_discovery_timeout_seconds: float = _DEFAULT_SOURCE_DISCOVERY_TIMEOUT_SECONDS,
    ) -> None:
        self.producer_id = producer_id
        self._frames_factory = frames
        self._sidecar = sidecar
        self._on_media_status = on_media_status
        self._on_frame_accepted = on_frame_accepted
        self._on_not_open = on_not_open
        self._source_properties_hint = dict(source_properties or {})
        self._source_discovery_timeout_seconds = max(
            0.001,
            float(source_discovery_timeout_seconds),
        )
        self._loop = asyncio.new_event_loop()
        self._iterator: AsyncIterator[TimedVideoFrame] | None = None
        self._pending_read_task: asyncio.Task[TimedVideoFrame] | None = None
        self._pending: TimedVideoFrame | None = None
        self._current: TimedVideoFrame | None = None
        self._released = False
        self._ended = False
        self._error_reported = False
        self._yielded_frame = False
        self._properties: dict[str, Any] | None = None

    def isOpened(self) -> bool:  # noqa: N802 - stock Roboflow contract
        return not self._released and not self._ended

    def grab(self) -> bool:
        if self._released or self._ended:
            return False
        frame = self._take_next_frame()
        if frame is None:
            return False
        if not self._yielded_frame:
            self._yielded_frame = True
            if self._on_frame_accepted is not None:
                self._on_frame_accepted(self.producer_id)
        self._current = frame
        self._properties = self._properties or _source_properties_from_frame(
            frame,
            self._source_properties_hint,
        )
        frame_id = self._sidecar.next_frame_id()
        self._sidecar.record(frame_id, VideoFrameTiming.from_frame(frame))
        return True

    def retrieve(self) -> tuple[bool, Any]:
        frame = self._current
        if frame is None:
            return False, None
        self._current = None
        return True, _numpy_image(frame)

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if self._pending_read_task is not None and not self._pending_read_task.done():
            self._pending_read_task.cancel()
            if not self._loop.is_closed():
                try:
                    self._loop.run_until_complete(self._pending_read_task)
                except BaseException:
                    pass
            self._pending_read_task = None
        iterator = self._iterator
        aclose = getattr(iterator, "aclose", None)
        if callable(aclose) and not self._loop.is_closed():
            try:
                self._loop.run_until_complete(aclose())
            except BaseException:
                pass
        if not self._loop.is_closed():
            try:
                self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            except BaseException:
                pass
            self._loop.close()

    def discover_source_properties(self) -> Any:
        if self._properties is None:
            if _is_complete_source_properties(self._source_properties_hint):
                self._properties = dict(self._source_properties_hint)
            else:
                frame = self._peek_next_frame()
                self._properties = _source_properties_from_frame(
                    frame,
                    self._source_properties_hint,
                )
        from inference.core.interfaces.camera.entities import SourceProperties

        return SourceProperties(**self._properties)

    def initialize_source_properties(self, properties: dict[str, float]) -> None:
        del properties

    def _peek_next_frame(self) -> TimedVideoFrame | None:
        if self._pending is None and not self._ended and not self._released:
            self._pending = self._read_next_frame(
                timeout_seconds=self._source_discovery_timeout_seconds
            )
        return self._pending

    def _take_next_frame(self) -> TimedVideoFrame | None:
        if self._pending is not None:
            frame = self._pending
            self._pending = None
            return frame
        return self._read_next_frame()

    def _read_next_frame(
        self, *, timeout_seconds: float | None = None
    ) -> TimedVideoFrame | None:
        if self._iterator is None:
            self._iterator = self._frames_factory()
        if self._pending_read_task is None:
            self._pending_read_task = self._loop.create_task(anext(self._iterator))
        try:
            if timeout_seconds is not None:
                done, _pending = self._loop.run_until_complete(
                    asyncio.wait(
                        {self._pending_read_task},
                        timeout=max(0.001, float(timeout_seconds)),
                    )
                )
                if not done:
                    return None
            frame = self._loop.run_until_complete(self._pending_read_task)
            self._pending_read_task = None
            return frame
        except StopAsyncIteration:
            self._ended = True
            self._pending_read_task = None
            if not self._yielded_frame and self._on_not_open is not None:
                self._on_not_open(self.producer_id)
            self.release()
            return None
        except Exception as error:
            self._ended = True
            self._pending_read_task = None
            self._report_source_error(error)
            self.release()
            return None

    def _report_source_error(self, error: BaseException) -> None:
        if self._error_reported:
            return
        self._error_reported = True
        if self._on_media_status is None:
            return
        self._on_media_status(
            "media.error",
            message="Roboflow video producer source ended after upstream error",
            metadata={
                "reason": "video_port_error",
                "producer_id": self.producer_id,
                "error_type": error.__class__.__name__,
                "error_message": str(error),
            },
        )


class _RoboflowFrameTimingSidecar:
    """Bounded stock-frame-id to source-timing sidecar.

    Keys are Roboflow frame ids allocated in successful ``grab()`` order, not
    source frame sequence numbers. Missing/expired entries intentionally return
    ``None`` so late prediction callbacks remain safe.
    """

    def __init__(self, *, max_entries: int) -> None:
        self._lock = threading.Lock()
        self._max_entries = max(1, int(max_entries))
        self._next_frame_id = 1
        self._by_frame_id: dict[int, VideoFrameTiming] = {}
        self._order: deque[int] = deque()

    def next_frame_id(self) -> int:
        with self._lock:
            frame_id = self._next_frame_id
            self._next_frame_id += 1
            return frame_id

    def record(self, frame_id: int, timing: VideoFrameTiming) -> None:
        with self._lock:
            if frame_id not in self._by_frame_id:
                self._order.append(frame_id)
            self._by_frame_id[frame_id] = timing
            while len(self._order) > self._max_entries:
                expired = self._order.popleft()
                self._by_frame_id.pop(expired, None)

    def frame_timing(self, frame_id: int) -> VideoFrameTiming | None:
        with self._lock:
            return self._by_frame_id.get(frame_id)

    def map_frame_id(self, frame_id: int) -> VideoFrameTiming | None:
        return self.frame_timing(frame_id)

    @property
    def retained_count(self) -> int:
        with self._lock:
            return len(self._by_frame_id)

    @property
    def max_entries(self) -> int:
        return self._max_entries


def installed_roboflow_supports_callable_video_reference() -> bool:
    """Return whether the installed stock package declares callable sources."""

    try:
        from inference.core.interfaces.camera.entities import VideoSourceIdentifier
    except Exception:
        return False
    return _annotation_accepts_callable(VideoSourceIdentifier)


def _annotation_accepts_callable(annotation: Any) -> bool:
    origin = get_origin(annotation)
    if origin in {Callable, AbcCallable}:
        return True
    return any(_annotation_accepts_callable(item) for item in get_args(annotation))


def _numpy_image(frame: TimedVideoFrame) -> Any:
    import numpy as np

    pixel_format = frame.pixel_format.lower()
    if pixel_format in {"gray", "gray8"}:
        channels = 1
    elif pixel_format in {"rgb24", "bgr24"}:
        channels = 3
    else:
        raise ValueError(f"unsupported video frame pixel format: {frame.pixel_format}")
    expected = frame.width * frame.height * channels
    if len(frame.data) < expected:
        raise ValueError("video frame payload is smaller than declared dimensions")
    image = np.frombuffer(frame.data[:expected], dtype=np.uint8).copy()
    if channels == 1:
        gray = image.reshape((frame.height, frame.width, 1))
        return np.ascontiguousarray(np.repeat(gray, 3, axis=2))
    image = image.reshape((frame.height, frame.width, channels))
    if pixel_format == "rgb24":
        image = np.ascontiguousarray(image[:, :, ::-1])
    return image


def _source_properties_hint(video_port: VideoPort) -> dict[str, Any]:
    raw = getattr(video_port, "source_properties", None)
    if isinstance(raw, Mapping):
        return dict(raw)
    hint: dict[str, Any] = {}
    if getattr(video_port, "finite_source", False):
        hint["is_file"] = True
        hint["is_reconnectable"] = False
    total_frames = getattr(video_port, "total_frames", None)
    if isinstance(total_frames, int) and total_frames >= 0:
        hint["total_frames"] = total_frames
    fps = getattr(video_port, "fps", None)
    if isinstance(fps, (int, float)) and fps >= 0:
        hint["fps"] = float(fps)
    return hint


def _is_complete_source_properties(value: Mapping[str, Any]) -> bool:
    required = {"width", "height", "total_frames", "is_file", "fps"}
    if not required.issubset(value):
        return False
    return (
        isinstance(value.get("width"), int)
        and value["width"] >= 0
        and isinstance(value.get("height"), int)
        and value["height"] >= 0
        and isinstance(value.get("total_frames"), int)
        and value["total_frames"] >= 0
        and isinstance(value.get("is_file"), bool)
        and isinstance(value.get("fps"), (int, float))
        and value["fps"] >= 0
    )


def _source_properties_from_frame(
    frame: TimedVideoFrame | None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if frame is None:
        properties = {
            "width": 0,
            "height": 0,
            "total_frames": 0,
            "is_file": False,
            "fps": 0.0,
            "is_reconnectable": True,
            "timestamp_created": None,
        }
    else:
        duration_ns = max(1, frame.end_ns - frame.start_ns)
        properties = {
            "width": frame.width,
            "height": frame.height,
            "total_frames": 0,
            "is_file": False,
            "fps": 1_000_000_000 / duration_ns,
            "is_reconnectable": True,
            "timestamp_created": datetime.now(timezone.utc),
        }
    for key, value in dict(overrides or {}).items():
        if key in properties:
            properties[key] = value
    return properties


def _local_uri_validation_error(value: str | int) -> str | None:
    if isinstance(value, bool):
        return "camera index must be a non-negative integer"
    if isinstance(value, int):
        if value >= 0:
            return None
        return "camera index must be a non-negative integer"
    if not isinstance(value, str) or not value.strip():
        return "fallback URI must be a non-empty string or camera index"
    text = value.strip()
    parsed = urlparse(text)
    scheme = parsed.scheme.lower()
    if scheme == "synthetic-av":
        return "synthetic-av is a test source, not an executable local URI fallback"
    if scheme == "file":
        path = Path(unquote(parsed.path))
        if path.is_file():
            return None
        return f"file URI does not point to an existing file: {path}"
    if scheme in _LOCAL_RELAY_SCHEMES:
        host = parsed.hostname
        if host not in _LOCAL_HOSTS:
            return f"{scheme} fallback must target a loopback host"
        if parsed.port is None:
            return f"{scheme} fallback must include a port"
        return None
    if scheme:
        return f"unsupported fallback URI scheme: {scheme}"
    path = Path(text).expanduser()
    if path.is_file():
        return None
    return f"local fallback path does not point to an existing file: {path}"


def _frame_id(video_frame: Any) -> int | None:
    value = getattr(video_frame, "frame_id", None)
    if value is None and isinstance(video_frame, dict):
        value = video_frame.get("frame_id")
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_source_error_status(update: Any) -> bool:
    event_type = getattr(update, "event_type", None)
    event_name = str(getattr(event_type, "name", event_type or "")).upper()
    if event_name != "SOURCE_ERROR":
        return False
    severity = getattr(update, "severity", None)
    severity_name = str(getattr(severity, "name", severity or "")).upper()
    return severity_name in {"", "ERROR"}


__all__ = [
    "BindingMode",
    "BoundRoboflowVideo",
    "RoboflowVideoBinding",
    "RoboflowVideoBindingError",
    "RoboflowVideoBindingSelection",
    "RoboflowVideoFrameProducer",
    "installed_roboflow_supports_callable_video_reference",
]
