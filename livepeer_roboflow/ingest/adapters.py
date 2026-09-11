"""Built-in source adapters for direct, sidecar, and listener ingest."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, replace
from fractions import Fraction
import json
import os
import pickle
import queue
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import (
    Any,
    AsyncIterator,
    Callable,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    runtime_checkable,
)
from urllib.parse import parse_qs, unquote, urlparse, urlunparse
from urllib.request import urlopen

from .models import (
    AdapterRequirements,
    AudioFrame,
    AudioPort,
    AudioTap,
    FrameTimestampMapper,
    ListenerPlan,
    MediaSession,
    MediaStatus,
    MediaTimeline,
    PreflightResult,
    SourceContext,
    SourcePlan,
    TimedVideoFrame,
    VideoFrameTiming,
    VideoPort,
)

ProcessFactory = Callable[..., subprocess.Popen[Any]]
BinaryResolver = Callable[[str], Optional[str]]
UrlProbe = Callable[[str, float], bool]
PortProbe = Callable[[str, int], bool]


@runtime_checkable
class SourceAdapter(Protocol):
    """Source preflight/normalization contract."""

    adapter_id: str
    tier: int

    def matches(self, uri: str) -> bool: ...

    def requirements(self) -> AdapterRequirements: ...

    def preflight(
        self, uri: str, context: Optional[SourceContext] = None
    ) -> PreflightResult: ...

    def start(self, uri: str, context: SourceContext) -> SourcePlan: ...

    def stop(self) -> None: ...


@runtime_checkable
class MediaSourceAdapter(SourceAdapter, Protocol):
    """Source adapter that can open a typed synchronized media session."""

    def open(self, uri: str, context: SourceContext) -> MediaSession: ...


def _scheme(uri: str) -> str:
    return urlparse(str(uri).strip()).scheme.lower()


def _public_source_uri(uri: str) -> str:
    parsed = urlparse(str(uri))
    if not (parsed.scheme and parsed.netloc):
        return str(uri)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunparse(
        (
            parsed.scheme,
            netloc,
            parsed.path,
            parsed.params,
            "",
            "",
        )
    )


def _tcp_probe(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_probe(uri: str, timeout: float = 0.5) -> bool:
    try:
        with urlopen(uri, timeout=timeout) as response:
            return 200 <= int(response.status) < 500
    except OSError:
        return False


def _passthrough_plan(
    *,
    adapter_id: str,
    source_uri: str,
    video_uri: Any,
    context: SourceContext,
    audio_transport: str = "demux",
) -> SourcePlan:
    return SourcePlan(
        adapter_id=adapter_id,
        tier=1,
        source_uri=source_uri,
        video_uri=video_uri,
        audio_tap=AudioTap(uri=str(video_uri), transport=audio_transport),  # type: ignore[arg-type]
        timebase=dict(context.timebase),
    )


class DirectAdapter:
    tier = 1
    schemes: tuple[str, ...] = ()

    def matches(self, uri: str) -> bool:
        return _scheme(uri) in self.schemes

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements()

    def preflight(
        self, uri: str, context: Optional[SourceContext] = None
    ) -> PreflightResult:
        del context
        parsed = urlparse(uri)
        ok = bool(parsed.scheme and (parsed.netloc or parsed.path))
        return PreflightResult(
            ok=ok,
            adapter_id=self.adapter_id,
            checks=({"check": "uri", "ok": ok, "scheme": parsed.scheme},),
            error=None if ok else f"invalid {self.adapter_id} source URI",
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        result = self.preflight(uri, context)
        if not result.ok:
            raise ValueError(result.error)
        return _passthrough_plan(
            adapter_id=self.adapter_id,
            source_uri=uri,
            video_uri=uri,
            context=context,
        )

    def stop(self) -> None:
        return None


class FileAdapter(DirectAdapter):
    adapter_id = "file"

    def matches(self, uri: str) -> bool:
        parsed = urlparse(str(uri))
        return parsed.scheme == "file" or not parsed.scheme

    @staticmethod
    def _path(uri: str) -> Path:
        parsed = urlparse(uri)
        return Path(unquote(parsed.path) if parsed.scheme == "file" else uri).expanduser()

    def preflight(
        self, uri: str, context: Optional[SourceContext] = None
    ) -> PreflightResult:
        del context
        path = self._path(uri)
        exists = path.is_file()
        readable = exists and os.access(path, os.R_OK)
        return PreflightResult(
            ok=readable,
            adapter_id=self.adapter_id,
            checks=(
                {"check": "exists", "ok": exists, "path": str(path)},
                {"check": "readable", "ok": readable, "path": str(path)},
            ),
            error=None if readable else f"media file is not readable: {path}",
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        result = self.preflight(uri, context)
        if not result.ok:
            raise ValueError(result.error)
        path = str(self._path(uri).resolve())
        return _passthrough_plan(
            adapter_id=self.adapter_id,
            source_uri=uri,
            video_uri=path,
            context=context,
        )


class DeviceAdapter(DirectAdapter):
    adapter_id = "device"
    schemes = ("device",)

    def matches(self, uri: str) -> bool:
        text = str(uri).strip()
        return text.isdigit() or _scheme(text) == "device"

    def _index(self, uri: str) -> int:
        text = str(uri).strip()
        if text.isdigit():
            return int(text)
        parsed = urlparse(text)
        value = parsed.netloc or parsed.path.lstrip("/")
        if not value.isdigit():
            raise ValueError("device URI must contain a non-negative numeric index")
        return int(value)

    def preflight(
        self, uri: str, context: Optional[SourceContext] = None
    ) -> PreflightResult:
        del context
        try:
            index = self._index(uri)
        except ValueError as exc:
            return PreflightResult(False, self.adapter_id, error=str(exc))
        return PreflightResult(
            True,
            self.adapter_id,
            checks=({"check": "device_index", "ok": True, "index": index},),
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        index = self._index(uri)
        return SourcePlan(
            adapter_id=self.adapter_id,
            tier=1,
            source_uri=uri,
            video_uri=index,
            audio_tap=None,
            timebase=dict(context.timebase),
        )


class RtspAdapter(DirectAdapter):
    adapter_id = "rtsp"
    schemes = ("rtsp", "rtsps")

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        syntactic = super().preflight(uri, context)
        parsed = urlparse(uri)
        reachable = syntactic.ok and _tcp_probe(parsed.hostname or "", parsed.port or 554)
        return PreflightResult(
            reachable,
            self.adapter_id,
            checks=(*syntactic.checks, {"check": "tcp", "ok": reachable}),
            error=None if reachable else "RTSP endpoint is not reachable",
        )


class RtmpPullAdapter(DirectAdapter):
    adapter_id = "rtmp-pull"
    schemes = ("rtmp", "rtmps")

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        syntactic = super().preflight(uri, context)
        parsed = urlparse(uri)
        reachable = syntactic.ok and _tcp_probe(parsed.hostname or "", parsed.port or 1935)
        return PreflightResult(
            reachable,
            self.adapter_id,
            checks=(*syntactic.checks, {"check": "tcp", "ok": reachable}),
            error=None if reachable else "RTMP endpoint is not reachable",
        )


class HlsAdapter(DirectAdapter):
    adapter_id = "hls"
    schemes = ("hls",)

    def matches(self, uri: str) -> bool:
        parsed = urlparse(uri)
        return parsed.scheme == "hls" or (
            parsed.scheme in {"http", "https"} and parsed.path.lower().endswith(".m3u8")
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        normalized = "https://" + uri[6:] if uri.startswith("hls://") else uri
        return _passthrough_plan(
            adapter_id=self.adapter_id,
            source_uri=uri,
            video_uri=normalized,
            context=context,
        )

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del context
        normalized = "https://" + uri[6:] if uri.startswith("hls://") else uri
        reachable = _http_probe(normalized)
        return PreflightResult(
            reachable,
            self.adapter_id,
            checks=(
                {"check": "manifest", "ok": reachable, "uri": _public_source_uri(normalized)},
            ),
            error=None if reachable else "HLS manifest is not reachable",
        )


class HttpAdapter(DirectAdapter):
    adapter_id = "http"
    schemes = ("http", "https")

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del context
        reachable = _http_probe(uri)
        return PreflightResult(
            reachable,
            self.adapter_id,
            checks=({"check": "http", "ok": reachable, "uri": _public_source_uri(uri)},),
            error=None if reachable else "HTTP media endpoint is not reachable",
        )


class ManagedProcessAdapter:
    """Base class for shell-free Tier-2/3 child-process adapters."""

    tier = 2

    def __init__(
        self,
        *,
        process_factory: ProcessFactory = subprocess.Popen,
        binary_resolver: BinaryResolver = shutil.which,
    ) -> None:
        self._process_factory = process_factory
        self._binary_resolver = binary_resolver
        self._process: Optional[subprocess.Popen[Any]] = None

    def _binary(self) -> str:
        binary = self.requirements().binaries[0]
        resolved = self._binary_resolver(binary)
        if not resolved:
            raise FileNotFoundError(f"required binary not found: {binary}")
        return resolved

    def _spawn(
        self,
        argv: Sequence[str],
        *,
        stdout: Any = subprocess.DEVNULL,
        stderr: Any = subprocess.DEVNULL,
        cwd: Optional[Path] = None,
    ) -> None:
        if self._process is not None and self._process.poll() is None:
            raise RuntimeError(f"{self.adapter_id} adapter is already running")
        process_options = {
            "stdin": subprocess.DEVNULL,
            "stdout": stdout,
            # A managed process may be long-lived; an unread stderr pipe can fill and
            # deadlock it. Diagnostics belong in an explicit log sink, never PIPE.
            "stderr": stderr,
            "shell": False,
            "start_new_session": True,
        }
        if cwd is not None:
            process_options["cwd"] = str(cwd)
        self._process = self._process_factory(list(argv), **process_options)

    def stop(self) -> None:
        process = self._process
        self._process = None
        if process is None or process.poll() is not None:
            return
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGTERM)
            else:
                process.terminate()
            process.wait(timeout=3)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            if process.poll() is None:
                try:
                    if hasattr(os, "killpg"):
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements(binaries=("ffmpeg",))

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del uri, context
        binary = self._binary_resolver(self.requirements().binaries[0])
        return PreflightResult(
            ok=bool(binary),
            adapter_id=self.adapter_id,
            checks=({"check": "binary", "ok": bool(binary), "path": binary},),
            error=None if binary else f"required binary not found: {self.requirements().binaries[0]}",
            actions=() if binary else (f"install {self.requirements().binaries[0]}",),
        )


def _free_udp_uri() -> str:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    finally:
        sock.close()
    return f"udp://127.0.0.1:{port}?fifo_size=1000000&overrun_nonfatal=1"


def _free_tcp_listener_uris() -> tuple[str, str]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    finally:
        sock.close()
    base = f"tcp://127.0.0.1:{port}"
    return f"{base}?listen=1", base


class ScreenAdapter(ManagedProcessAdapter):
    adapter_id = "screen"

    def matches(self, uri: str) -> bool:
        return _scheme(uri) == "screen"

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise FileNotFoundError(ready.error)
        parsed = urlparse(uri)
        query = parse_qs(parsed.query)
        display = (query.get("display") or [parsed.netloc or os.getenv("DISPLAY", ":0.0")])[0]
        output_uri = (query.get("output") or [_free_udp_uri()])[0]
        argv = [
            self._binary(),
            "-nostdin",
            "-f",
            "x11grab",
            "-i",
            display,
            "-f",
            "mpegts",
            output_uri,
        ]
        self._spawn(argv)
        return SourcePlan(
            self.adapter_id,
            2,
            uri,
            output_uri,
            None,
            dict(context.timebase),
            metadata={"argv": argv, "managed_process": True},
        )


class MicrophoneAdapter(ManagedProcessAdapter):
    adapter_id = "microphone"

    def matches(self, uri: str) -> bool:
        return _scheme(uri) in {"mic", "microphone"}

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise FileNotFoundError(ready.error)
        parsed = urlparse(uri)
        query = parse_qs(parsed.query)
        device = (query.get("device") or [parsed.netloc or "default"])[0]
        argv = [
            self._binary(),
            "-nostdin",
            "-f",
            "pulse",
            "-i",
            device,
            "-f",
            "s16le",
            "-ac",
            "1",
            "-ar",
            "16000",
            "pipe:1",
        ]
        self._spawn(argv, stdout=subprocess.PIPE)
        return SourcePlan(
            self.adapter_id,
            2,
            uri,
            None,
            AudioTap(
                uri=f"process://{self._process.pid}/stdout",
                transport="pipe",
                metadata={"pid": self._process.pid},
            ),
            dict(context.timebase),
            metadata={"argv": argv, "managed_process": True},
        )


class CommandAdapter(ManagedProcessAdapter):
    """Restricted argv sidecar; never invokes a shell."""

    adapter_id = "command"
    _ALLOWED = {"ffmpeg", "gst-launch-1.0"}

    def matches(self, uri: str) -> bool:
        return _scheme(uri) == "command"

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements()

    def _argv(self, uri: str) -> list[str]:
        parsed = urlparse(uri)
        executable = parsed.netloc
        if executable not in self._ALLOWED:
            raise ValueError(f"command executable must be one of {sorted(self._ALLOWED)}")
        args = [unquote(value) for value in parse_qs(parsed.query).get("arg", [])]
        if not args:
            raise ValueError("command URI requires at least one repeated arg= query value")
        return [executable, *args]

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del context
        try:
            argv = self._argv(uri)
        except ValueError as exc:
            return PreflightResult(False, self.adapter_id, error=str(exc))
        binary = self._binary_resolver(argv[0])
        return PreflightResult(
            bool(binary),
            self.adapter_id,
            checks=({"check": "binary", "ok": bool(binary), "path": binary},),
            error=None if binary else f"required binary not found: {argv[0]}",
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise ValueError(ready.error)
        argv = self._argv(uri)
        argv[0] = self._binary_resolver(argv[0]) or argv[0]
        parsed = urlparse(uri)
        query = parse_qs(parsed.query)
        video_uri = (query.get("video_uri") or [None])[0]
        audio_uri = (query.get("audio_uri") or [None])[0]
        self._spawn(argv)
        return SourcePlan(
            self.adapter_id,
            2,
            uri,
            video_uri,
            AudioTap(audio_uri, "network") if audio_uri else None,
            dict(context.timebase),
            metadata={"argv": argv, "managed_process": True},
        )


class FfmpegFanoutAdapter(ManagedProcessAdapter):
    """PyAV-backed synchronized FFmpeg demux for explicit A/V media sessions."""

    adapter_id = "ffmpeg-fanout"
    audio_sample_rate = 16_000
    audio_channels = 1
    audio_sample_format = "pcm_s16le"

    def __init__(
        self,
        *,
        process_factory: ProcessFactory = subprocess.Popen,
        binary_resolver: BinaryResolver = shutil.which,
        av_module: Any = None,
        memory_audio_frames: int = 8,
        max_spool_bytes: int = 64 * 1024 * 1024,
        video_queue_frames: int = 32,
        timestamp_map_frames: int = 256,
        require_audio: bool = True,
        require_video: bool = False,
        demux_join_timeout: float = 3.0,
        audio_sample_rate: int | None = None,
        audio_channels: int | None = None,
        audio_sample_format: str | None = None,
    ) -> None:
        super().__init__(
            process_factory=process_factory,
            binary_resolver=binary_resolver,
        )
        self._av_module = av_module
        self._memory_audio_frames = int(memory_audio_frames)
        self._max_spool_bytes = int(max_spool_bytes)
        self._video_queue_frames = int(video_queue_frames)
        self._timestamp_map_frames = int(timestamp_map_frames)
        self._require_audio = bool(require_audio)
        self._require_video = bool(require_video)
        self._demux_join_timeout = float(demux_join_timeout)
        self.audio_sample_rate = int(audio_sample_rate or self.audio_sample_rate)
        self.audio_channels = int(audio_channels or self.audio_channels)
        self.audio_sample_format = str(audio_sample_format or self.audio_sample_format)
        self.open_count = 0

    def matches(self, uri: str) -> bool:
        scheme = _scheme(uri)
        return scheme in {"", "file", "fanout"}

    @staticmethod
    def upstream(uri: str) -> str:
        parsed = urlparse(uri)
        if parsed.scheme != "fanout":
            if parsed.scheme == "file":
                return str(Path(unquote(parsed.path)).expanduser())
            return uri
        value = (parse_qs(parsed.query).get("source") or [""])[0]
        if not value:
            raise ValueError("fanout URI requires source=<upstream-uri>")
        return unquote(value)

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del context
        try:
            upstream = self.upstream(uri)
        except ValueError as exc:
            return PreflightResult(False, self.adapter_id, error=str(exc))
        av_available = self._load_av_module() is not None
        file_ok = True
        parsed = urlparse(upstream)
        if parsed.scheme in {"", "file"}:
            path = Path(unquote(parsed.path) if parsed.scheme == "file" else upstream)
            file_ok = path.expanduser().is_file()
        ok = av_available and file_ok
        return PreflightResult(
            ok,
            self.adapter_id,
            checks=(
                {"check": "pyav", "ok": av_available},
                {
                    "check": "upstream",
                    "ok": file_ok,
                    "uri": _public_source_uri(upstream),
                },
            ),
            error=None
            if ok
            else (
                "PyAV is required for synchronized FFmpeg demux"
                if not av_available
                else f"media source is not readable: {_public_source_uri(upstream)}"
            ),
            actions=()
            if ok
            else (
                ("install PyAV to enable synchronized FFmpeg demux",)
                if not av_available
                else ()
            ),
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise FileNotFoundError(ready.error)
        upstream = self.upstream(uri)
        parsed_upstream = urlparse(upstream)
        upstream_path = Path(
            unquote(parsed_upstream.path) if parsed_upstream.scheme == "file" else upstream
        )
        finite_source = (
            parsed_upstream.scheme in {"", "file"} and upstream_path.is_file()
        )
        return SourcePlan(
            self.adapter_id,
            1,
            upstream,
            upstream,
            AudioTap(
                upstream,
                "demux",
                format=self.audio_sample_format,
                sample_rate=self.audio_sample_rate,
                channels=self.audio_channels,
            ),
            dict(context.timebase),
            metadata={
                "pyav_demux": True,
                "upstream_open_count": 0,
                "finite_source": finite_source,
                "audio_format": {
                    "sample_format": self.audio_sample_format,
                    "sample_rate": self.audio_sample_rate,
                    "channels": self.audio_channels,
                },
            },
        )

    def open(
        self,
        uri: str,
        context: SourceContext,
        *,
        request_headers: Mapping[str, str] | None = None,
        public_uri: str | None = None,
    ) -> MediaSession:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise ValueError(ready.error)
        av_module = self._load_av_module()
        if av_module is None:
            raise RuntimeError("PyAV is required for synchronized FFmpeg demux")
        upstream = self.upstream(uri)
        public_upstream = _public_source_uri(public_uri or upstream)
        private_source = public_uri is not None or bool(request_headers)
        container = _open_pyav_container(
            av_module,
            upstream,
            request_headers=request_headers,
        )
        self.open_count += 1
        try:
            audio_stream = _first_stream(container, "audio")
            video_stream = _first_stream(container, "video")
            if self._require_audio and audio_stream is None:
                raise MissingMediaTrackError("requested audio track is missing")
            if self._require_video and video_stream is None:
                raise MissingMediaTrackError("requested video track is missing")
        except Exception:
            _close_container(container)
            raise
        parsed_upstream = urlparse(upstream)
        upstream_path = Path(
            unquote(parsed_upstream.path) if parsed_upstream.scheme == "file" else upstream
        )
        finite_source = (
            parsed_upstream.scheme in {"", "file"} and upstream_path.is_file()
        )
        return _PyAvMediaSession(
            adapter_id=self.adapter_id,
            av_module=av_module,
            container=container,
            upstream=upstream,
            public_uri=public_upstream,
            private_source=private_source,
            timeline=context.media_timeline(),
            source_id=context.source_id,
            audio_stream=audio_stream,
            video_stream=video_stream,
            finite_source=finite_source,
            audio_sample_rate=self.audio_sample_rate,
            audio_channels=self.audio_channels,
            audio_sample_format=self.audio_sample_format,
            memory_audio_frames=self._memory_audio_frames,
            max_spool_bytes=self._max_spool_bytes,
            video_queue_frames=self._video_queue_frames,
            timestamp_map_frames=self._timestamp_map_frames,
            session_dir=context.session_dir,
            open_count=self.open_count,
            demux_join_timeout=self._demux_join_timeout,
        )

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements()

    def _load_av_module(self) -> Any:
        if self._av_module is not None:
            return self._av_module
        try:
            import av  # type: ignore[import-not-found]
        except Exception:
            return None
        return av


class MissingMediaTrackError(RuntimeError):
    """Raised when an explicit synchronized media request lacks a required track."""


class MediaSourceError(RuntimeError):
    """Safe source failure raised through public media ports."""


_QUEUE_END = object()


class _PyAvFrameTimestampMapper:
    def __init__(self, *, max_entries: int) -> None:
        self._lock = threading.Lock()
        self._max_entries = max(1, int(max_entries))
        self._by_frame_id: dict[int, VideoFrameTiming] = {}
        self._order: deque[int] = deque()

    def record(self, frame: TimedVideoFrame) -> None:
        timing = VideoFrameTiming.from_frame(frame)
        with self._lock:
            frame_id = frame.sequence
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


class _PyAvVideoPort:
    def __init__(
        self,
        *,
        source_id: str,
        timeline_id: str,
        queue_: queue.Queue[Any],
        mapper: _PyAvFrameTimestampMapper,
        start_demux: Callable[[], None],
        is_terminal: Callable[[], bool],
        source_properties: Mapping[str, Any],
    ) -> None:
        self.source_id = source_id
        self.timeline_id = timeline_id
        self.roboflow_reference = self.frames
        self.timestamp_quality = "source_pts"
        self.timestamp_mapper: FrameTimestampMapper = mapper
        self.source_properties = dict(source_properties)
        self._queue = queue_
        self._start_demux = start_demux
        self._is_terminal = is_terminal

    async def frames(self) -> AsyncIterator[TimedVideoFrame]:
        self._start_demux()
        while True:
            item = await _to_thread(
                _queue_get_until_available,
                self._queue,
                self._is_terminal,
            )
            if item is _QUEUE_END:
                return
            if isinstance(item, BaseException):
                raise item
            yield item


class _PyAvAudioPort:
    def __init__(
        self,
        *,
        source_id: str,
        timeline_id: str,
        spool: "_AudioSpool",
        start_demux: Callable[[], None],
        consumer_failed: Callable[[BaseException], None],
    ) -> None:
        self.source_id = source_id
        self.timeline_id = timeline_id
        self._spool = spool
        self._start_demux = start_demux
        self._consumer_failed = consumer_failed

    async def frames(self) -> AsyncIterator[AudioFrame]:
        self._start_demux()
        self._spool.reader_opened()
        try:
            while True:
                item = await self._spool.get_async()
                if item is _QUEUE_END:
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item
        except BaseException as exc:
            self._consumer_failed(exc)
            raise
        finally:
            self._spool.reader_closed()


class _AudioSpool:
    def __init__(
        self,
        *,
        source_id: str,
        timeline_id: str,
        spool_dir: Path,
        memory_frames: int,
        max_spool_bytes: int,
        status: Callable[..., None],
    ) -> None:
        self.source_id = source_id
        self.timeline_id = timeline_id
        self.spool_dir = spool_dir
        self.memory_frames = max(0, int(memory_frames))
        self.max_spool_bytes = max(0, int(max_spool_bytes))
        self.spool_dir.mkdir(parents=True, exist_ok=True)
        self._status = status
        self._condition = threading.Condition()
        self._memory: deque[AudioFrame] = deque()
        self._disk: deque[tuple[Path, int, int]] = deque()
        self._closed = False
        self._cleanup_requested = False
        self._cleaned = False
        self._active_readers = 0
        self._error: BaseException | None = None
        self._disk_bytes = 0
        self._spill_count = 0
        self._pending_gap: _AudioGapEpisode | None = None
        self._discontinuity_id = 0

    @property
    def spill_count(self) -> int:
        with self._condition:
            return self._spill_count

    @property
    def disk_bytes(self) -> int:
        with self._condition:
            return self._disk_bytes

    @property
    def discontinuity_id(self) -> int:
        with self._condition:
            return self._discontinuity_id

    def put(self, frame: AudioFrame) -> None:
        with self._condition:
            if self._closed or self._error is not None:
                return
            frame = replace(frame, discontinuity_id=self._discontinuity_id)
            if len(self._memory) < self.memory_frames:
                self._finalize_gap_locked()
                self._memory.append(frame)
                self._condition.notify_all()
                return
            payload = pickle.dumps(frame, protocol=pickle.HIGHEST_PROTOCOL)
            if self._disk_bytes + len(payload) <= self.max_spool_bytes:
                path = self.spool_dir / f"audio-{frame.sequence:012d}.pkl"
                tmp_path = path.with_suffix(".tmp")
                try:
                    tmp_path.write_bytes(payload)
                    tmp_path.replace(path)
                except OSError as exc:
                    self._record_gap_locked(
                        frame,
                        f"audio spool write failed: {exc}",
                        reason="spool_write_failed",
                    )
                    self._condition.notify_all()
                    return
                self._finalize_gap_locked()
                self._disk.append((path, len(payload), frame.sequence))
                self._disk_bytes += len(payload)
                self._spill_count += 1
                self._condition.notify_all()
                return
            self._record_gap_locked(
                frame,
                "audio spool exhausted",
                reason="spool_exhausted",
            )
            self._condition.notify_all()

    async def get_async(self) -> AudioFrame | BaseException | object:
        return await _to_thread(self.get)

    def get(self) -> AudioFrame | BaseException | object:
        while True:
            with self._condition:
                if self._memory and (
                    not self._disk or self._memory[0].sequence < self._disk[0][2]
                ):
                    return self._memory.popleft()
                if self._disk:
                    path, size, _sequence = self._disk.popleft()
                    self._disk_bytes -= size
                    break
                if self._error is not None:
                    return self._error
                if self._closed:
                    return _QUEUE_END
                self._condition.wait(timeout=0.05)
        try:
            payload = path.read_bytes()
            path.unlink(missing_ok=True)
            return pickle.loads(payload)
        except BaseException as exc:
            self.set_error(exc)
            return exc

    def finish(self) -> None:
        with self._condition:
            self._finalize_gap_locked()
            self._closed = True
            self._condition.notify_all()

    def set_error(self, error: BaseException) -> None:
        with self._condition:
            self._finalize_gap_locked()
            self._error = error
            self._closed = True
            self._condition.notify_all()

    def cleanup(self) -> None:
        with self._condition:
            self._cleanup_requested = True
            if self._active_readers:
                return
        self._cleanup_now()

    def reader_opened(self) -> None:
        with self._condition:
            self._active_readers += 1

    def reader_closed(self) -> None:
        cleanup = False
        with self._condition:
            self._active_readers = max(0, self._active_readers - 1)
            cleanup = self._cleanup_requested and self._active_readers == 0
        if cleanup:
            self._cleanup_now()

    def _cleanup_now(self) -> None:
        with self._condition:
            if self._cleaned:
                return
            self._cleaned = True
        shutil.rmtree(self.spool_dir, ignore_errors=True)

    def _record_gap_locked(
        self,
        frame: AudioFrame,
        message: str,
        *,
        reason: str,
    ) -> None:
        gap = self._pending_gap
        if gap is None:
            previous = self._discontinuity_id
            self._discontinuity_id += 1
            self._pending_gap = _AudioGapEpisode(
                previous_discontinuity_id=previous,
                new_discontinuity_id=self._discontinuity_id,
                start_ns=frame.start_ns,
                end_ns=frame.end_ns,
                first_sequence=frame.sequence,
                last_sequence=frame.sequence,
                lost_audio_frames=1,
                lost_audio_bytes=len(frame.pcm),
                reason=reason,
                message=message,
            )
            return
        gap.end_ns = max(gap.end_ns, frame.end_ns)
        gap.last_sequence = frame.sequence
        gap.lost_audio_frames += 1
        gap.lost_audio_bytes += len(frame.pcm)
        if gap.reason == reason:
            gap.message = message

    def _finalize_gap_locked(self) -> None:
        gap = self._pending_gap
        if gap is None:
            return
        self._pending_gap = None
        self._status(
            "media.gap",
            discontinuity_id=gap.new_discontinuity_id,
            start_ns=gap.start_ns,
            end_ns=gap.end_ns,
            message=gap.message,
            metadata={
                "reason": gap.reason,
                "previous_discontinuity_id": gap.previous_discontinuity_id,
                "new_discontinuity_id": gap.new_discontinuity_id,
                "first_lost_audio_sequence": gap.first_sequence,
                "last_lost_audio_sequence": gap.last_sequence,
                "lost_audio_frames": gap.lost_audio_frames,
                "lost_audio_bytes": gap.lost_audio_bytes,
                "max_spool_bytes": self.max_spool_bytes,
            },
        )
        self._status(
            "media.discontinuity",
            discontinuity_id=gap.new_discontinuity_id,
            start_ns=gap.start_ns,
            end_ns=gap.end_ns,
            message=gap.message,
            metadata={
                "reason": gap.reason,
                "previous_discontinuity_id": gap.previous_discontinuity_id,
                "new_discontinuity_id": gap.new_discontinuity_id,
            },
        )


@dataclass
class _AudioGapEpisode:
    previous_discontinuity_id: int
    new_discontinuity_id: int
    start_ns: int
    end_ns: int
    first_sequence: int
    last_sequence: int
    lost_audio_frames: int
    lost_audio_bytes: int
    reason: str
    message: str


class _PyAvMediaSession:
    def __init__(
        self,
        *,
        adapter_id: str,
        av_module: Any,
        container: Any,
        upstream: str,
        public_uri: str,
        private_source: bool,
        timeline: MediaTimeline,
        source_id: str,
        audio_stream: Any,
        video_stream: Any,
        finite_source: bool,
        audio_sample_rate: int,
        audio_channels: int,
        audio_sample_format: str,
        memory_audio_frames: int,
        max_spool_bytes: int,
        video_queue_frames: int,
        timestamp_map_frames: int,
        session_dir: Path,
        open_count: int,
        demux_join_timeout: float,
    ) -> None:
        self.timeline = timeline
        self._adapter_id = adapter_id
        self._av_module = av_module
        self._container = container
        self._upstream = upstream
        self._public_uri = public_uri
        self._private_source = private_source
        self._source_exception: BaseException | None = None
        self._source_id = source_id
        self._audio_stream = audio_stream
        self._video_stream = video_stream
        self._finite_source = finite_source
        self._audio_sample_rate = audio_sample_rate
        self._audio_channels = audio_channels
        self._audio_sample_format = audio_sample_format
        self._demux_join_timeout = max(0.0, float(demux_join_timeout))
        self._closed = False
        self._started = False
        self._finished = False
        self._close_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._status_lock = threading.Lock()
        self._status_condition = threading.Condition(self._status_lock)
        self._statuses: list[MediaStatus] = []
        self._status_terminal = False
        self._video_queue: queue.Queue[Any] = queue.Queue(
            maxsize=max(1, int(video_queue_frames))
        )
        self._mapper = _PyAvFrameTimestampMapper(max_entries=timestamp_map_frames)
        self._spool = _AudioSpool(
            source_id=source_id,
            timeline_id=timeline.timeline_id,
            spool_dir=session_dir / "ingest" / "spool" / f"{source_id}-{id(self)}",
            memory_frames=memory_audio_frames,
            max_spool_bytes=max_spool_bytes,
            status=self._append_status,
        )
        self.video = (
            _PyAvVideoPort(
                source_id=source_id,
                timeline_id=timeline.timeline_id,
                queue_=self._video_queue,
                mapper=self._mapper,
                start_demux=self._start_demux,
                is_terminal=self._is_terminal,
                source_properties=_video_source_properties(
                    upstream=upstream,
                    video_stream=video_stream,
                    finite_source=finite_source,
                ),
            )
            if video_stream is not None
            else None
        )
        self.audio = (
            _PyAvAudioPort(
                source_id=source_id,
                timeline_id=timeline.timeline_id,
                spool=self._spool,
                start_demux=self._start_demux,
                consumer_failed=self._consumer_failed,
            )
            if audio_stream is not None
            else None
        )
        self._thread = threading.Thread(
            target=self._demux,
            name=f"{adapter_id}-demux",
            daemon=True,
        )
        self.close_count = 0
        self.join_count = 0
        self._append_status(
            "media.started",
            message="synchronized media session opened",
            metadata={
                "adapter_id": adapter_id,
                "upstream": public_uri,
                "open_count": open_count,
                "audio": audio_stream is not None,
                "video": video_stream is not None,
                "audio_format": {
                    "sample_format": audio_sample_format,
                    "sample_rate": audio_sample_rate,
                    "channels": audio_channels,
                },
            },
        )
        self._start_demux()

    @property
    def status(self) -> AsyncIterator[MediaStatus]:
        async def _iter() -> AsyncIterator[MediaStatus]:
            index = 0
            while True:
                item = await _to_thread(self._next_status, index)
                if item is None:
                    return
                index += 1
                yield item

        return _iter()

    async def aclose(self) -> None:
        await _to_thread(self._close_sync, "cancelled" if not self._finished else None)

    def _is_terminal(self) -> bool:
        return self._finished or self._closed

    async def __aenter__(self) -> "_PyAvMediaSession":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    def _start_demux(self) -> None:
        with self._close_lock:
            if self._started:
                return
            self._started = True
            self._thread.start()

    def _demux(self) -> None:
        video_sequence = 0
        audio_converter = (
            _AudioFrameConverter(
                av_module=self._av_module,
                source_id=self._source_id,
                stream=self._audio_stream,
                sample_rate=self._audio_sample_rate,
                channels=self._audio_channels,
                sample_format=self._audio_sample_format,
            )
            if self._audio_stream is not None
            else None
        )
        try:
            streams = tuple(
                stream
                for stream in (self._video_stream, self._audio_stream)
                if stream is not None
            )
            for packet in self._container.demux(*streams):
                if self._stop_event.is_set():
                    self._finish("cancelled")
                    return
                for raw_frame in packet.decode():
                    if self._stop_event.is_set():
                        self._finish("cancelled")
                        return
                    stream = getattr(packet, "stream", None)
                    if stream is self._video_stream:
                        frame = _timed_video_frame(
                            raw_frame,
                            source_id=self._source_id,
                            sequence=video_sequence,
                            discontinuity_id=self._spool.discontinuity_id,
                            stream=self._video_stream,
                        )
                        video_sequence += 1
                        self._mapper.record(frame)
                        _queue_put_until_done(
                            self._video_queue,
                            frame,
                            self._stop_event,
                        )
                    elif stream is self._audio_stream:
                        assert audio_converter is not None
                        for frame in audio_converter.convert(
                            raw_frame,
                        ):
                            self._spool.put(frame)
            if audio_converter is not None:
                for frame in audio_converter.flush():
                    self._spool.put(frame)
            self._finish("file_eof" if _is_file_uri(self._upstream) else "source_eof")
        except BaseException as exc:
            if self._stop_event.is_set():
                self._finish("cancelled")
                return
            self._source_exception = exc
            port_error: BaseException = (
                MediaSourceError("media source failed: details redacted")
                if self._private_source
                else exc
            )
            self._append_status(
                "media.error",
                message="media source failed",
                metadata={
                    "reason": "source_error",
                    "error_type": type(exc).__name__,
                    "error": _safe_exception_message(
                        exc,
                        private=self._private_source,
                    ),
                },
            )
            self._spool.set_error(port_error)
            _queue_put_best_effort(self._video_queue, port_error)
            self._finish("source_error")

    def _finish(self, reason: str) -> None:
        with self._close_lock:
            if self._finished:
                return
            self._finished = True
        self._spool.finish()
        if self._stop_event.is_set() or self._closed:
            _queue_put_terminal(self._video_queue, _QUEUE_END)
        self._append_status(
            "media.ended",
            message=f"media source ended: {reason}",
            metadata={
                "reason": reason,
                "spilled_audio_frames": self._spool.spill_count,
                "remaining_spool_bytes": self._spool.disk_bytes,
            },
        )

    def _consumer_failed(self, exc: BaseException) -> None:
        if isinstance(exc, (GeneratorExit, asyncio.CancelledError)):
            return
        self._append_status(
            "media.error",
            message="audio consumer failed",
            metadata={
                "reason": "consumer_failure",
                "error_type": type(exc).__name__,
                "error": _safe_exception_message(
                    exc,
                    private=self._private_source,
                ),
            },
        )

    def _close_sync(self, reason: str | None = None) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self.close_count += 1
            if reason == "cancelled" and not self._finished:
                self._stop_event.set()
        if reason == "cancelled" and not self._finished:
            self._finish("cancelled")
        if self._thread.is_alive():
            self._thread.join(timeout=self._demux_join_timeout)
            if not self._thread.is_alive():
                self.join_count += 1
        thread_alive = self._thread.is_alive()
        if thread_alive:
            self._append_status(
                "media.error",
                message="media demux thread did not stop before close timeout",
                metadata={
                    "reason": "demux_thread_unjoined",
                    "thread_name": self._thread.name,
                },
            )
        else:
            _close_container(self._container)
            self._spool.cleanup()
        self._append_status(
            "media.closed",
            message="synchronized media session closed",
            metadata={
                "reason": reason or "closed",
                "join_count": self.join_count,
                "demux_thread_alive": thread_alive,
            },
        )

    def _append_status(
        self,
        event_type: str,
        *,
        discontinuity_id: int = 0,
        start_ns: int | None = None,
        end_ns: int | None = None,
        message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        with self._status_condition:
            self._statuses.append(
                MediaStatus(
                    event_type=event_type,  # type: ignore[arg-type]
                    source_id=self._source_id,
                    timeline_id=self.timeline.timeline_id,
                    sequence=len(self._statuses),
                    discontinuity_id=discontinuity_id,
                    start_ns=start_ns,
                    end_ns=end_ns,
                    message=message,
                    metadata=dict(metadata or {}),
                )
            )
            if event_type in {"media.ended", "media.closed"}:
                self._status_terminal = True
            self._status_condition.notify_all()

    def _next_status(self, index: int) -> MediaStatus | None:
        with self._status_condition:
            while index >= len(self._statuses) and not self._status_terminal:
                self._status_condition.wait(timeout=0.1)
            if index < len(self._statuses):
                return self._statuses[index]
            return None


async def _to_thread(function: Callable[..., Any], *args: Any) -> Any:
    try:
        return await asyncio.to_thread(function, *args)
    except AttributeError:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, function, *args)


def _first_stream(container: Any, kind: str) -> Any:
    streams = getattr(container, "streams", None)
    typed = getattr(streams, kind, None)
    if typed:
        return typed[0]
    for stream in streams or ():
        if getattr(stream, "type", None) == kind:
            return stream
    return None


def _close_container(container: Any) -> None:
    close = getattr(container, "close", None)
    if callable(close):
        close()


def _open_pyav_container(
    av_module: Any,
    upstream: str,
    *,
    request_headers: Mapping[str, str] | None,
) -> Any:
    options = _pyav_http_options(upstream, request_headers)
    if options:
        return av_module.open(upstream, options=options)
    return av_module.open(upstream)


def _pyav_http_options(
    upstream: str,
    request_headers: Mapping[str, str] | None,
) -> dict[str, str]:
    if not request_headers:
        return {}
    parsed = urlparse(upstream)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("private request headers are supported only for HTTP(S) media")
    lines: list[str] = []
    for name, value in request_headers.items():
        header_name = str(name).strip()
        header_value = str(value)
        if (
            not header_name
            or ":" in header_name
            or "\r" in header_name
            or "\n" in header_name
            or "\r" in header_value
            or "\n" in header_value
        ):
            raise ValueError("private request headers contain an invalid header field")
        lines.append(f"{header_name}: {header_value}")
    if not lines:
        return {}
    return {"headers": "\r\n".join(lines) + "\r\n"}


def _is_file_uri(uri: str) -> bool:
    parsed = urlparse(uri)
    return parsed.scheme in {"", "file"}


_URL_RE = re.compile(r"(?P<url>[a-z][a-z0-9+.-]*://[^\s'\"<>]+)", re.IGNORECASE)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]+", re.IGNORECASE)
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"\b(auth|authorization|cookie|credential|secret|sig|signature|token)"
    r"\s*[:=]\s*[^,\s;]+",
    re.IGNORECASE,
)


def _safe_exception_message(exc: BaseException, *, private: bool = False) -> str:
    if private:
        return "details redacted"
    message = str(exc)
    if not message:
        return type(exc).__name__
    return _sanitize_exception_text(message)


def _sanitize_exception_text(message: str) -> str:
    sanitized = _URL_RE.sub(
        lambda match: _public_source_uri(match.group("url")),
        message,
    )
    sanitized = _BEARER_RE.sub("Bearer [redacted]", sanitized)
    sanitized = _SENSITIVE_ASSIGNMENT_RE.sub(
        lambda match: f"{match.group(1)}=[redacted]",
        sanitized,
    )
    return sanitized


def _queue_put_until_done(
    queue_: queue.Queue[Any],
    item: Any,
    stop_event: threading.Event,
) -> None:
    while not stop_event.is_set():
        try:
            queue_.put(item, timeout=0.05)
            return
        except queue.Full:
            continue


def _queue_get_until_available(
    queue_: queue.Queue[Any],
    is_terminal: Callable[[], bool],
) -> Any:
    while True:
        try:
            return queue_.get(timeout=0.05)
        except queue.Empty:
            if is_terminal():
                return _QUEUE_END


def _queue_put_terminal(queue_: queue.Queue[Any], item: Any) -> None:
    while True:
        try:
            queue_.put_nowait(item)
            return
        except queue.Full:
            try:
                queue_.get_nowait()
            except queue.Empty:
                return


def _queue_put_best_effort(queue_: queue.Queue[Any], item: Any) -> None:
    try:
        queue_.put_nowait(item)
    except queue.Full:
        try:
            queue_.get_nowait()
        except queue.Empty:
            pass
        try:
            queue_.put_nowait(item)
        except queue.Full:
            pass


def _timed_video_frame(
    frame: Any,
    *,
    source_id: str,
    sequence: int,
    discontinuity_id: int,
    stream: Any,
) -> TimedVideoFrame:
    time_base = _frame_time_base(frame, stream)
    start_ns = _pts_to_ns(getattr(frame, "pts", None), time_base)
    if start_ns is None:
        start_ns = sequence * _default_video_duration_ns(stream)
    duration_ns = _duration_to_ns(getattr(frame, "duration", None), time_base)
    if duration_ns is None:
        duration_ns = _default_video_duration_ns(stream)
    data = _video_bytes(frame)
    return TimedVideoFrame(
        source_id=source_id,
        sequence=sequence,
        start_ns=start_ns,
        end_ns=start_ns + duration_ns,
        discontinuity_id=discontinuity_id,
        width=int(getattr(frame, "width", 0) or 0),
        height=int(getattr(frame, "height", 0) or 0),
        pixel_format="rgb24",
        data=data,
        original_pts=getattr(frame, "pts", None),
        original_time_base=time_base,
    )


class _AudioFrameConverter:
    def __init__(
        self,
        *,
        av_module: Any,
        source_id: str,
        stream: Any,
        sample_rate: int,
        channels: int,
        sample_format: str,
    ) -> None:
        self._resampler = av_module.AudioResampler(
            format="s16",
            layout=_audio_layout(channels),
            rate=sample_rate,
        )
        self._source_id = source_id
        self._stream = stream
        self._sample_rate = sample_rate
        self._channels = channels
        self._sample_format = sample_format
        self._sequence = 0
        self._next_start_ns: int | None = None

    def convert(self, frame: Any) -> tuple[AudioFrame, ...]:
        return self._convert(frame, original_frame=frame)

    def flush(self) -> tuple[AudioFrame, ...]:
        return self._convert(None, original_frame=None)

    def _convert(self, frame: Any, *, original_frame: Any) -> tuple[AudioFrame, ...]:
        converted_frames = self._resampler.resample(frame)
        if converted_frames is None:
            converted_frames = ()
        if not isinstance(converted_frames, (list, tuple)):
            converted_frames = (converted_frames,)
        original_time_base = _frame_time_base(original_frame, self._stream)
        original_start_ns = _pts_to_ns(
            getattr(original_frame, "pts", None),
            original_time_base,
        )
        items: list[AudioFrame] = []
        for converted in converted_frames:
            pcm = _audio_pcm_bytes(
                converted,
                channels=self._channels,
                sample_format=self._sample_format,
            )
            samples = int(
                getattr(converted, "samples", 0)
                or (
                    len(pcm)
                    // max(
                        1,
                        self._channels
                        * _bytes_per_audio_sample(self._sample_format),
                    )
                )
            )
            start_ns = _pts_to_ns(
                getattr(converted, "pts", None),
                _frame_time_base(converted, self._stream),
            )
            if start_ns is None:
                start_ns = self._next_start_ns
            if start_ns is None:
                start_ns = original_start_ns
            if start_ns is None:
                start_ns = self._sequence * 20_000_000
            duration_ns = samples * 1_000_000_000 // self._sample_rate
            end_ns = start_ns + max(1, duration_ns)
            items.append(
                AudioFrame(
                    source_id=self._source_id,
                    sequence=self._sequence,
                    start_ns=start_ns,
                    end_ns=end_ns,
                    discontinuity_id=0,
                    pcm=pcm,
                    sample_rate=self._sample_rate,
                    channels=self._channels,
                    sample_format=self._sample_format,
                    original_pts=getattr(original_frame, "pts", None),
                    original_time_base=original_time_base,
                )
            )
            self._sequence += 1
            self._next_start_ns = end_ns
        return tuple(items)


def _frame_time_base(frame: Any, stream: Any) -> Fraction | None:
    if frame is None and stream is None:
        return None
    value = getattr(frame, "time_base", None) or getattr(stream, "time_base", None)
    if value is None:
        return None
    try:
        return Fraction(value)
    except TypeError:
        return Fraction(value.numerator, value.denominator)


def _pts_to_ns(pts: Any, time_base: Fraction | None) -> int | None:
    if pts is None or time_base is None:
        return None
    return int(Fraction(int(pts)) * time_base * 1_000_000_000)


def _duration_to_ns(duration: Any, time_base: Fraction | None) -> int | None:
    if duration is None or time_base is None:
        return None
    return int(Fraction(int(duration)) * time_base * 1_000_000_000)


def _default_video_duration_ns(stream: Any) -> int:
    rate = getattr(stream, "average_rate", None) or getattr(stream, "base_rate", None)
    if rate:
        try:
            return int(Fraction(1, 1) / Fraction(rate) * 1_000_000_000)
        except (TypeError, ZeroDivisionError):
            pass
    return 33_333_333


def _video_source_properties(
    *,
    upstream: str,
    video_stream: Any,
    finite_source: bool,
) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "width": _stream_int(video_stream, "width", "coded_width"),
        "height": _stream_int(video_stream, "height", "coded_height"),
        "total_frames": _stream_int(video_stream, "frames", "nb_frames"),
        "is_file": bool(finite_source),
        "fps": _stream_fps(video_stream),
        # PyAV sessions in this adapter are one-shot demux containers. There is
        # no reviewed reopen path that would reattach the paired audio stream
        # on the same synchronized timeline, so live URI reconnect is not
        # advertised from this source port.
        "is_reconnectable": False,
        "timestamp_created": None,
    }
    codec_context = getattr(video_stream, "codec_context", None)
    if codec_context is not None:
        if properties["width"] <= 0:
            properties["width"] = _stream_int(codec_context, "width", "coded_width")
        if properties["height"] <= 0:
            properties["height"] = _stream_int(codec_context, "height", "coded_height")
    if properties["fps"] <= 0:
        duration_ns = _default_video_duration_ns(video_stream)
        properties["fps"] = 1_000_000_000 / max(1, duration_ns)
    if not _is_file_uri(upstream):
        properties["total_frames"] = 0
    return properties


def _stream_int(value: Any, *names: str) -> int:
    for name in names:
        raw = getattr(value, name, None)
        if raw is None:
            continue
        try:
            number = int(raw)
        except (TypeError, ValueError):
            continue
        if number >= 0:
            return number
    return 0


def _stream_fps(stream: Any) -> float:
    for name in ("average_rate", "base_rate", "guessed_rate"):
        rate = getattr(stream, name, None)
        if not rate:
            continue
        try:
            value = float(Fraction(rate))
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        if value > 0:
            return value
    return 0.0


def _video_bytes(frame: Any) -> bytes:
    if hasattr(frame, "data"):
        return bytes(frame.data)
    ndarray = frame.to_ndarray(format="rgb24")
    return ndarray.tobytes()


def _audio_pcm_bytes(
    frame: Any,
    *,
    channels: int,
    sample_format: str,
) -> bytes:
    if hasattr(frame, "pcm"):
        return bytes(frame.pcm)
    expected_bytes = (
        int(getattr(frame, "samples", 0) or 0)
        * max(1, channels)
        * _bytes_per_audio_sample(sample_format)
    )
    to_ndarray = getattr(frame, "to_ndarray", None)
    if callable(to_ndarray):
        data = to_ndarray().tobytes()
        return data[:expected_bytes] if expected_bytes else data
    planes = getattr(frame, "planes", None)
    if planes:
        data = bytes(planes[0])
        return data[:expected_bytes] if expected_bytes else data
    return b""


def _audio_layout(channels: int) -> str:
    if channels == 1:
        return "mono"
    if channels == 2:
        return "stereo"
    return f"{channels} channels"


def _bytes_per_audio_sample(sample_format: str) -> int:
    if sample_format in {"pcm_s8", "pcm_u8"}:
        return 1
    if sample_format in {"pcm_s24le", "pcm_s24be"}:
        return 3
    if sample_format in {"pcm_s32le", "pcm_s32be", "pcm_f32le", "pcm_f32be"}:
        return 4
    return 2


class _ListFrameTimestampMapper:
    def __init__(self, frames: Sequence[TimedVideoFrame]) -> None:
        self._by_frame_id = {
            frame.sequence: VideoFrameTiming.from_frame(frame) for frame in frames
        }

    def frame_timing(self, frame_id: int) -> VideoFrameTiming | None:
        return self._by_frame_id.get(frame_id)

    def map_frame_id(self, frame_id: int) -> VideoFrameTiming | None:
        return self.frame_timing(frame_id)


class _ListVideoPort:
    def __init__(
        self,
        *,
        source_id: str,
        timeline_id: str,
        frames: Sequence[TimedVideoFrame],
    ) -> None:
        self.source_id = source_id
        self.timeline_id = timeline_id
        self.roboflow_reference = f"synthetic-av://{source_id}/video"
        self.timestamp_quality = "source_pts"
        self.timestamp_mapper: FrameTimestampMapper = _ListFrameTimestampMapper(frames)
        self._frames = tuple(frames)

    async def frames(self) -> AsyncIterator[TimedVideoFrame]:
        for frame in self._frames:
            yield frame


class _ListAudioPort:
    def __init__(
        self,
        *,
        source_id: str,
        timeline_id: str,
        frames: Sequence[AudioFrame],
    ) -> None:
        self.source_id = source_id
        self.timeline_id = timeline_id
        self._frames = tuple(frames)

    async def frames(self) -> AsyncIterator[AudioFrame]:
        for frame in self._frames:
            yield frame


class _SyntheticMediaSession:
    def __init__(
        self,
        *,
        timeline: MediaTimeline,
        video: VideoPort,
        audio: AudioPort,
        initial_status: Sequence[MediaStatus],
    ) -> None:
        self.timeline = timeline
        self.video = video
        self.audio = audio
        self._status = list(initial_status)
        self._closed = False
        self.close_count = 0

    @property
    def status(self) -> AsyncIterator[MediaStatus]:
        async def _iter() -> AsyncIterator[MediaStatus]:
            for item in tuple(self._status):
                yield item

        return _iter()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.close_count += 1
        self._status.append(
            MediaStatus(
                event_type="media.closed",
                source_id=self.video.source_id,
                timeline_id=self.timeline.timeline_id,
                sequence=len(self._status),
                message="synthetic media session closed",
            )
        )

    async def __aenter__(self) -> "_SyntheticMediaSession":
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()


class SyntheticAvAdapter:
    """Deterministic finite A/V conformance source for typed media contracts."""

    adapter_id = "synthetic-av"
    tier = 1
    frame_duration_ns = 40_000_000
    audio_sample_rate = 48_000
    audio_channels = 1
    audio_sample_format = "pcm_s16le"
    flash_click_ns = 80_000_000

    def __init__(self) -> None:
        self.open_count = 0

    def matches(self, uri: str) -> bool:
        return _scheme(uri) == "synthetic-av"

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements()

    def preflight(
        self, uri: str, context: Optional[SourceContext] = None
    ) -> PreflightResult:
        del context
        scenario = self._scenario(uri)
        ok = scenario in {"aligned", "discontinuity"}
        return PreflightResult(
            ok,
            self.adapter_id,
            checks=({"check": "synthetic_fixture", "ok": ok, "scenario": scenario},),
            error=None if ok else "synthetic-av URI must select aligned or discontinuity",
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        result = self.preflight(uri, context)
        if not result.ok:
            raise ValueError(result.error)
        timeline = context.media_timeline()
        return SourcePlan(
            adapter_id=self.adapter_id,
            tier=1,
            source_uri=uri,
            video_uri=uri,
            audio_tap=AudioTap(
                uri=uri,
                transport="demux",
                format=self.audio_sample_format,
                sample_rate=self.audio_sample_rate,
                channels=self.audio_channels,
            ),
            timebase=dict(context.timebase),
            metadata={
                "synthetic": True,
                "scenario": self._scenario(uri),
                "flash_click_ns": self.flash_click_ns,
            },
            timeline=timeline,
        )

    def open(self, uri: str, context: SourceContext) -> MediaSession:
        result = self.preflight(uri, context)
        if not result.ok:
            raise ValueError(result.error)
        self.open_count += 1
        timeline = context.media_timeline()
        source_id = context.source_id
        scenario = self._scenario(uri)
        video_frames = self._video_frames(source_id, scenario)
        audio_frames = self._audio_frames(source_id, scenario)
        statuses = [
            MediaStatus(
                event_type="media.started",
                source_id=source_id,
                timeline_id=timeline.timeline_id,
                sequence=0,
                metadata={
                    "adapter_id": self.adapter_id,
                    "open_count": self.open_count,
                    "scenario": scenario,
                },
            )
        ]
        if scenario == "discontinuity":
            statuses.append(
                MediaStatus(
                    event_type="media.discontinuity",
                    source_id=source_id,
                    timeline_id=timeline.timeline_id,
                    sequence=1,
                    discontinuity_id=1,
                    start_ns=80_000_000,
                    end_ns=200_000_000,
                    message="synthetic timestamp discontinuity",
                    metadata={
                        "previous_discontinuity_id": 0,
                        "new_discontinuity_id": 1,
                    },
                )
            )
        statuses.append(
            MediaStatus(
                event_type="media.ended",
                source_id=source_id,
                timeline_id=timeline.timeline_id,
                sequence=len(statuses),
                discontinuity_id=video_frames[-1].discontinuity_id,
                start_ns=video_frames[-1].end_ns,
                end_ns=video_frames[-1].end_ns,
                message="synthetic finite source ended",
            )
        )
        session = _SyntheticMediaSession(
            timeline=timeline,
            video=_ListVideoPort(
                source_id=source_id,
                timeline_id=timeline.timeline_id,
                frames=video_frames,
            ),
            audio=_ListAudioPort(
                source_id=source_id,
                timeline_id=timeline.timeline_id,
                frames=audio_frames,
            ),
            initial_status=statuses,
        )
        return session

    def stop(self) -> None:
        return None

    def _scenario(self, uri: str) -> str:
        parsed = urlparse(uri)
        value = (parsed.netloc + parsed.path).strip("/") or "aligned"
        if value in {"fixture", "av", "default"}:
            return "aligned"
        return value

    def _video_frames(
        self, source_id: str, scenario: str
    ) -> tuple[TimedVideoFrame, ...]:
        starts = (0, 40_000_000, 80_000_000, 120_000_000, 160_000_000)
        discontinuities = (0, 0, 0, 0, 0)
        if scenario == "discontinuity":
            starts = (0, 40_000_000, 200_000_000, 240_000_000, 280_000_000)
            discontinuities = (0, 0, 1, 1, 1)
        return tuple(
            TimedVideoFrame(
                source_id=source_id,
                sequence=sequence,
                start_ns=start_ns,
                end_ns=start_ns + self.frame_duration_ns,
                discontinuity_id=discontinuities[sequence],
                width=4,
                height=4,
                pixel_format="rgb24",
                data=(
                    b"\xff\xff\xff"
                    if start_ns == self.flash_click_ns
                    else b"\x00\x00\x00"
                )
                * 16,
                original_pts=start_ns,
                original_time_base=Fraction(1, 1_000_000_000),
                metadata={
                    "fixture_event": "flash"
                    if start_ns == self.flash_click_ns
                    else "background"
                },
            )
            for sequence, start_ns in enumerate(starts)
        )

    def _audio_frames(
        self, source_id: str, scenario: str
    ) -> tuple[AudioFrame, ...]:
        starts = (0, 40_000_000, 80_000_000, 120_000_000, 160_000_000)
        discontinuities = (0, 0, 0, 0, 0)
        if scenario == "discontinuity":
            starts = (0, 40_000_000, 200_000_000, 240_000_000, 280_000_000)
            discontinuities = (0, 0, 1, 1, 1)
        samples_per_frame = (
            self.audio_sample_rate * self.frame_duration_ns // 1_000_000_000
        )
        silence = b"\x00\x00" * samples_per_frame
        click = b"\xff\x7f" + (b"\x00\x00" * (samples_per_frame - 1))
        return tuple(
            AudioFrame(
                source_id=source_id,
                sequence=sequence,
                start_ns=start_ns,
                end_ns=start_ns + self.frame_duration_ns,
                discontinuity_id=discontinuities[sequence],
                pcm=click if start_ns == self.flash_click_ns else silence,
                sample_rate=self.audio_sample_rate,
                channels=self.audio_channels,
                sample_format=self.audio_sample_format,
                original_pts=start_ns,
                original_time_base=Fraction(1, 1_000_000_000),
                metadata={
                    "fixture_event": "click"
                    if start_ns == self.flash_click_ns
                    else "silence"
                },
            )
            for sequence, start_ns in enumerate(starts)
        )


class ListenerAdapter:
    tier = 3
    scheme = ""
    kind = ""

    def matches(self, uri: str) -> bool:
        return _scheme(uri) == self.scheme

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements(listeners=(self.kind,))

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del context
        parsed = urlparse(uri)
        ok = bool(parsed.netloc or parsed.path)
        return PreflightResult(
            ok,
            self.adapter_id,
            checks=({"check": "listener_plan", "ok": ok, "kind": self.kind},),
            error=None if ok else f"{self.scheme} URI must identify a stream",
        )

    def stop(self) -> None:
        return None


class ObsAdapter(ListenerAdapter):
    adapter_id = "obs"
    scheme = "obs"
    kind = "rtmp"

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        structural = super().preflight(uri, context)
        reachable = structural.ok and _tcp_probe("127.0.0.1", 1935)
        return PreflightResult(
            reachable,
            self.adapter_id,
            checks=(*structural.checks, {"check": "rtmp_listener", "ok": reachable}),
            error=None if reachable else "no RTMP listener is running on 127.0.0.1:1935",
            actions=() if reachable else ("start the legacy RTMP listener or MediaMTX",),
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise RuntimeError(ready.error)
        parsed = urlparse(uri)
        stream = (parsed.netloc + parsed.path).strip("/") or context.session_id
        publish_uri = f"rtmp://127.0.0.1:1935/live/{stream}"
        listener = ListenerPlan("rtmp", publish_uri, publish_uri)
        return SourcePlan(
            self.adapter_id,
            3,
            uri,
            listener.video_uri,
            AudioTap(listener.video_uri, "listener"),
            dict(context.timebase),
            listener=listener,
        )


class BrowserAdapter(ListenerAdapter):
    adapter_id = "browser"
    scheme = "browser"
    kind = "whip"

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        structural = super().preflight(uri, context)
        reachable = structural.ok and _tcp_probe("127.0.0.1", 8889)
        return PreflightResult(
            reachable,
            self.adapter_id,
            checks=(*structural.checks, {"check": "whip_listener", "ok": reachable}),
            error=None if reachable else "no WHIP listener is running on 127.0.0.1:8889",
            actions=() if reachable else ("start the legacy browser receiver or MediaMTX",),
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise RuntimeError(ready.error)
        parsed = urlparse(uri)
        stream = (parsed.netloc + parsed.path).strip("/") or context.session_id
        whip = f"http://127.0.0.1:8889/{stream}/whip"
        hls = f"http://127.0.0.1:8888/{stream}/index.m3u8"
        listener = ListenerPlan("whip", whip, hls, endpoints={"whip": whip, "hls": hls})
        return SourcePlan(
            self.adapter_id,
            3,
            uri,
            hls,
            AudioTap(hls, "listener"),
            dict(context.timebase),
            listener=listener,
        )


def _default_url_probe(url: str, timeout: float) -> bool:
    try:
        with urlopen(url, timeout=timeout) as response:
            return 200 <= int(response.status) < 500
    except OSError:
        return False


def _default_port_available(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


class MediaMtxAdapter(ManagedProcessAdapter):
    """Managed MediaMTX listener; never downloads the binary."""

    adapter_id = "mediamtx"
    tier = 3

    def __init__(
        self,
        *,
        binary_path: Optional[str] = None,
        process_factory: ProcessFactory = subprocess.Popen,
        binary_resolver: BinaryResolver = shutil.which,
        url_probe: UrlProbe = _default_url_probe,
        port_probe: PortProbe = _default_port_available,
        startup_timeout_seconds: float = 3.0,
    ) -> None:
        super().__init__(process_factory=process_factory, binary_resolver=binary_resolver)
        self._explicit_binary_path = binary_path
        self._url_probe = url_probe
        self._port_probe = port_probe
        self._startup_timeout_seconds = float(startup_timeout_seconds)
        self._config_path: Optional[Path] = None
        self._process_cwd: Optional[Path] = None
        self._leases = 0

    def matches(self, uri: str) -> bool:
        return _scheme(uri) in {"mediamtx", "obs", "browser"}

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements(
            binaries=("mediamtx",),
            listeners=("rtmp:1935", "rtsp:8554", "hls:8888", "whip:8889"),
        )

    def _resolved_binary(self) -> Optional[str]:
        if self._explicit_binary_path:
            path = Path(self._explicit_binary_path).expanduser()
            return str(path) if path.is_file() and os.access(path, os.X_OK) else None
        return self._binary_resolver("mediamtx")

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        del uri, context
        binary = self._resolved_binary()
        control_ok = self._url_probe("http://127.0.0.1:9997/v3/config/global/get", 0.2)
        owned_running = self._process is not None and self._process.poll() is None
        port_checks = tuple(
            {
                "check": "port_available",
                "host": "127.0.0.1",
                "port": port,
                "ok": self._port_probe("127.0.0.1", port),
            }
            for port in (1935, 8554, 8888, 8889, 9997)
        )
        ports_ready = all(check["ok"] for check in port_checks)
        ok = owned_running or control_ok or (bool(binary) and ports_ready)
        actions = () if ok else (
            "install MediaMTX and set an explicit binary_path or ensure mediamtx is on PATH",
        )
        return PreflightResult(
            ok,
            self.adapter_id,
            checks=(
                {"check": "binary", "ok": bool(binary), "path": binary},
                {"check": "owned_process", "ok": owned_running},
                {"check": "existing_control_api", "ok": control_ok, "url": "http://127.0.0.1:9997"},
                *port_checks,
            ),
            error=None if ok else "MediaMTX is unavailable",
            actions=actions,
        )

    def _write_config(self, context: SourceContext) -> Path:
        config = context.session_dir / "ingest" / "mediamtx.yml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            "api: yes\n"
            "apiAddress: 127.0.0.1:9997\n"
            "rtmp: yes\n"
            "rtmpAddress: 127.0.0.1:1935\n"
            "rtsp: yes\n"
            "rtspAddress: 127.0.0.1:8554\n"
            "rtpAddress: 127.0.0.1:8000\n"
            "rtcpAddress: 127.0.0.1:8001\n"
            "hls: yes\n"
            "hlsAddress: 127.0.0.1:8888\n"
            "webrtc: yes\n"
            "webrtcAddress: 127.0.0.1:8889\n"
            "webrtcLocalUDPAddress: 127.0.0.1:8189\n"
            "paths:\n  all_others:\n",
            encoding="utf-8",
        )
        self._config_path = config
        return config

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        parsed = urlparse(uri)
        stream = (parsed.netloc + parsed.path).strip("/") or context.session_id
        binary = self._resolved_binary()
        control_ok = self._url_probe("http://127.0.0.1:9997/v3/config/global/get", 0.2)
        owned_running = self._process is not None and self._process.poll() is None
        if not binary and not control_ok:
            raise FileNotFoundError("MediaMTX is unavailable; install it or provide binary_path")
        if binary and not control_ok and not owned_running:
            config = self._write_config(context)
            self._process_cwd = config.parent.resolve()
            self._spawn(
                [binary, str(config)],
                cwd=self._process_cwd,
            )
            if self._startup_timeout_seconds > 0:
                deadline = time.monotonic() + self._startup_timeout_seconds
                while time.monotonic() < deadline:
                    if self._url_probe(
                        "http://127.0.0.1:9997/v3/config/global/get", 0.2
                    ):
                        control_ok = True
                        break
                    if self._process is not None and self._process.poll() is not None:
                        break
                    time.sleep(0.05)
                if not control_ok:
                    self.stop()
                    raise RuntimeError(
                        "MediaMTX did not expose its control API before startup timeout"
                    )
        self._leases += 1
        path = f"live/{stream}"
        rtmp = f"rtmp://127.0.0.1:1935/{path}"
        rtsp = f"rtsp://127.0.0.1:8554/{path}"
        hls = f"http://127.0.0.1:8888/{path}/index.m3u8"
        whip = f"http://127.0.0.1:8889/{path}/whip"
        listener = ListenerPlan(
            "mediamtx",
            rtmp if parsed.scheme != "browser" else whip,
            hls,
            control_uri="http://127.0.0.1:9997",
            endpoints={"rtmp": rtmp, "rtsp": rtsp, "hls": hls, "whip": whip},
        )
        return SourcePlan(
            self.adapter_id,
            3,
            uri,
            hls,
            AudioTap(hls, "listener"),
            dict(context.timebase),
            listener=listener,
            metadata={
                "managed_process": self._process is not None,
                "config_path": str(self._config_path) if self._config_path else None,
                "process_cwd": str(self._process_cwd) if self._process_cwd else None,
                "control_api_ready": control_ok,
                "lease_count": self._leases,
            },
        )

    def stop(self) -> None:
        if self._leases > 0:
            self._leases -= 1
        if self._leases == 0:
            super().stop()


BUILTIN_ADAPTER_TYPES = (
    FileAdapter,
    DeviceAdapter,
    RtspAdapter,
    RtmpPullAdapter,
    HlsAdapter,
    HttpAdapter,
    ScreenAdapter,
    MicrophoneAdapter,
    CommandAdapter,
    FfmpegFanoutAdapter,
    ObsAdapter,
    BrowserAdapter,
)


__all__ = [
    "BrowserAdapter",
    "BUILTIN_ADAPTER_TYPES",
    "CommandAdapter",
    "DeviceAdapter",
    "FileAdapter",
    "FfmpegFanoutAdapter",
    "HlsAdapter",
    "HttpAdapter",
    "MediaSourceAdapter",
    "MediaMtxAdapter",
    "MissingMediaTrackError",
    "MicrophoneAdapter",
    "ObsAdapter",
    "RtmpPullAdapter",
    "RtspAdapter",
    "ScreenAdapter",
    "SourceAdapter",
    "SyntheticAvAdapter",
]
