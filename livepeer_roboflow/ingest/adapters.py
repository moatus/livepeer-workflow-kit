"""Built-in source adapters for direct, sidecar, and listener ingest."""

from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable
from urllib.parse import parse_qs, unquote, urlparse
from urllib.request import urlopen

from .models import (
    AdapterRequirements,
    AudioTap,
    ListenerPlan,
    PreflightResult,
    SourceContext,
    SourcePlan,
)
from .pts import MediaPtsTracker, TimestampedPcmReader

ProcessFactory = Callable[..., subprocess.Popen[Any]]
BinaryResolver = Callable[[str], Optional[str]]
UrlProbe = Callable[[str, float], bool]
PortProbe = Callable[[str, int], bool]


@runtime_checkable
class SourceAdapter(Protocol):
    """Contract owned by the session runtime."""

    adapter_id: str
    tier: int

    def matches(self, uri: str) -> bool: ...

    def requirements(self) -> AdapterRequirements: ...

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult: ...

    def start(self, uri: str, context: SourceContext) -> SourcePlan: ...

    def stop(self) -> None: ...


def _scheme(uri: str) -> str:
    return urlparse(str(uri).strip()).scheme.lower()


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

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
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

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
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

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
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
            checks=({"check": "manifest", "ok": reachable, "uri": normalized},),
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
            checks=({"check": "http", "ok": reachable, "uri": uri},),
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
    """Single-upstream AV fanout for live inputs.

    One ffmpeg process opens the upstream exactly once. Video is published to a
    local MPEG-TS TCP branch consumed by ``InferencePipeline``; PCM is exposed
    through the same process' stdout to the runtime audio path.
    """

    adapter_id = "ffmpeg-fanout"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._pts_tracker: Optional[MediaPtsTracker] = None

    def matches(self, uri: str) -> bool:
        return _scheme(uri) == "fanout"

    @staticmethod
    def upstream(uri: str) -> str:
        parsed = urlparse(uri)
        value = (parse_qs(parsed.query).get("source") or [""])[0]
        if not value:
            raise ValueError("fanout URI requires source=<upstream-uri>")
        return unquote(value)

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        binary = super().preflight(uri, context)
        try:
            upstream = self.upstream(uri)
        except ValueError as exc:
            return PreflightResult(False, self.adapter_id, checks=binary.checks, error=str(exc))
        return PreflightResult(
            binary.ok,
            self.adapter_id,
            checks=(*binary.checks, {"check": "upstream", "ok": True, "uri": upstream}),
            error=binary.error,
            actions=binary.actions,
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise FileNotFoundError(ready.error)
        upstream = self.upstream(uri)
        video_output_uri, video_uri = _free_tcp_listener_uris()
        parsed_upstream = urlparse(upstream)
        upstream_path = Path(
            unquote(parsed_upstream.path) if parsed_upstream.scheme == "file" else upstream
        )
        finite_source = (
            parsed_upstream.scheme in {"", "file"} and upstream_path.is_file()
        )
        argv = [
            self._binary(),
            "-nostdin",
            *(["-re"] if finite_source else []),
            "-i",
            upstream,
            "-map",
            "0:v:0",
            "-vf",
            "settb=AVTB,showinfo",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-f",
            "mpegts",
            video_output_uri,
            "-map",
            "0:a:0?",
            "-vn",
            "-af",
            (
                "aresample=16000,"
                "aformat=sample_fmts=s16:channel_layouts=mono,"
                "asetnsamples=n=1024:p=1,"
                "ashowinfo"
            ),
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
        ]
        self._spawn(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert self._process is not None
        self._pts_tracker = MediaPtsTracker(getattr(self._process, "stderr", None))
        return SourcePlan(
            self.adapter_id,
            2,
            upstream,
            video_uri,
            AudioTap(
                uri=f"process://{self._process.pid}/stdout",
                transport="pipe",
                metadata={
                    "pid": self._process.pid,
                    "clock_source": "ffmpeg_filter_pts",
                    "timestamp_interface": "TimestampedPcmReader.pts_for_sample",
                },
            ),
            dict(context.timebase),
            metadata={
                "argv": argv,
                "managed_process": True,
                "upstream_open_count": 1,
                # The TCP relay itself looks live to OpenCV, but a file-backed
                # producer is one-shot.  The stock pipeline runner consumes this
                # marker to prevent reconnecting to the listener after file EOF.
                "finite_source": finite_source,
                "pts_side_channel": "ffmpeg_showinfo",
                "fanout": {
                    "video": video_uri,
                    "video_output": video_output_uri,
                    "audio": "pipe:1",
                },
            },
        )

    def open_audio_tap(self) -> Any:
        if (
            self._process is None
            or self._process.stdout is None
            or self._pts_tracker is None
        ):
            raise RuntimeError("fanout audio tap is not running")
        return TimestampedPcmReader(self._process.stdout, self._pts_tracker)

    @property
    def media_pts_tracker(self) -> Optional[MediaPtsTracker]:
        return self._pts_tracker

    def stop(self) -> None:
        super().stop()
        if self._pts_tracker is not None:
            self._pts_tracker.close()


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
    "MediaMtxAdapter",
    "MicrophoneAdapter",
    "ObsAdapter",
    "RtmpPullAdapter",
    "RtspAdapter",
    "ScreenAdapter",
    "SourceAdapter",
]
