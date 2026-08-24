from __future__ import annotations

import asyncio
import io
import json
import os
import threading
import time
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from livepeer_roboflow.ingest import (
    BrowserAdapter,
    ChainedResolvedSource,
    CommandAdapter,
    DeviceAdapter,
    FileAdapter,
    FfmpegFanoutAdapter,
    HlsAdapter,
    HttpAdapter,
    AudioWindowPolicy,
    MediaTimeline,
    MediaMtxAdapter,
    MissingMediaTrackError,
    PreflightResult,
    MicrophoneAdapter,
    ObsAdapter,
    ResolvedSource,
    RoboflowVideoBinding,
    RoboflowVideoBindingError,
    RtmpPullAdapter,
    RtspAdapter,
    ScreenAdapter,
    SourceAdapterRegistry,
    SourceContext,
    SourcePlan,
    SourceResolutionError,
    SyntheticAvAdapter,
    TemplateValidationError,
    TimedVideoFrame,
    VideoFrameTiming,
    default_registry,
    load_template_adapter,
    materialize_audio_windows,
    open_media_session,
    validate_template_definition,
)
from roboflow_livepeer_blocks.image_blocks import (
    Batch,
    LivepeerImageScreenUnderstandingV1,
)
from tests.support.paths import repo_root


class FakeProcess:
    next_pid = 41_000

    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        self.argv = argv
        self.kwargs = kwargs
        self.pid = FakeProcess.next_pid
        FakeProcess.next_pid += 1
        self.stdout = io.BytesIO(b"pcm")
        self.returncode = None
        self.wait_calls: list[float] = []

    def poll(self) -> Any:
        return self.returncode

    def wait(self, timeout: float) -> int:
        self.wait_calls.append(timeout)
        self.returncode = 0
        return 0


class ProcessFactory:
    def __init__(self) -> None:
        self.processes: list[FakeProcess] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> FakeProcess:
        process = FakeProcess(argv, **kwargs)
        self.processes.append(process)
        return process


class FakeStream:
    def __init__(
        self,
        kind: str,
        *,
        width: int = 0,
        height: int = 0,
        frames: int = 0,
    ) -> None:
        self.type = kind
        self.time_base = Fraction(1, 1_000)
        self.average_rate = Fraction(25, 1)
        self.width = width
        self.height = height
        self.frames = frames


class FakeStreams(list[FakeStream]):
    @property
    def audio(self) -> tuple[FakeStream, ...]:
        return tuple(stream for stream in self if stream.type == "audio")

    @property
    def video(self) -> tuple[FakeStream, ...]:
        return tuple(stream for stream in self if stream.type == "video")


class FakeVideoFrame:
    width = 2
    height = 2
    duration = 40

    def __init__(self, pts: int, marker: int = 0) -> None:
        self.pts = pts
        self.time_base = Fraction(1, 1_000)
        self.data = bytes([marker]) * self.width * self.height * 3
        self.format = type("Format", (), {"name": "rgb24"})()


class FakeAudioFrame:
    duration = 40
    samples = 640

    def __init__(self, pts: int, marker: int = 0) -> None:
        self.pts = pts
        self.time_base = Fraction(1, 1_000)
        self.pcm = bytes([marker, 0]) * self.samples


class FakePacket:
    def __init__(
        self,
        stream: FakeStream,
        frames: list[FakeVideoFrame | FakeAudioFrame],
    ) -> None:
        self.stream = stream
        self._frames = frames

    def decode(self) -> list[FakeVideoFrame | FakeAudioFrame]:
        return list(self._frames)


class FakeContainer:
    def __init__(
        self,
        packets: list[FakePacket],
        *,
        streams: list[FakeStream],
        fail_after_packets: int | None = None,
        wait_for_close: bool = False,
    ) -> None:
        self.streams = FakeStreams(streams)
        self.packets = packets
        self.fail_after_packets = fail_after_packets
        self.wait_for_close = wait_for_close
        self.close_count = 0
        self.demux_calls = 0
        self.demux_streams: tuple[FakeStream, ...] = ()

    def demux(self, *streams: FakeStream) -> Any:
        self.demux_calls += 1
        self.demux_streams = tuple(streams)
        for index, packet in enumerate(self.packets):
            if self.fail_after_packets is not None and index >= self.fail_after_packets:
                raise OSError("fake source failure")
            yield packet
        while self.wait_for_close and self.close_count == 0:
            time.sleep(0.01)

    def close(self) -> None:
        self.close_count += 1


class FakeResampler:
    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.frames: list[FakeAudioFrame] = []
        self.flush_count = 0

    def resample(self, frame: FakeAudioFrame | None) -> list[FakeAudioFrame]:
        if frame is None:
            self.flush_count += 1
            return []
        self.frames.append(frame)
        return [frame]


class FakeAvModule:
    def __init__(self, containers: dict[str, FakeContainer]) -> None:
        self.containers = containers
        self.open_calls: list[str] = []
        self.resampler_calls: list[dict[str, Any]] = []
        self.resamplers: list[FakeResampler] = []

    def open(self, uri: str) -> FakeContainer:
        self.open_calls.append(uri)
        return self.containers[uri]

    def AudioResampler(self, **kwargs: Any) -> FakeResampler:
        self.resampler_calls.append(dict(kwargs))
        resampler = FakeResampler(**kwargs)
        self.resamplers.append(resampler)
        return resampler


def _fake_av_fixture(
    *,
    video_count: int = 5,
    audio_count: int = 5,
    fail_after_packets: int | None = None,
    wait_for_close: bool = False,
) -> tuple[FakeAvModule, str, FakeContainer]:
    video_stream = FakeStream("video")
    audio_stream = FakeStream("audio")
    packets: list[FakePacket] = []
    for index in range(max(video_count, audio_count)):
        if index < audio_count:
            packets.append(
                FakePacket(audio_stream, [FakeAudioFrame(index * 40, marker=index + 1)])
            )
        if index < video_count:
            packets.append(
                FakePacket(video_stream, [FakeVideoFrame(index * 40, marker=index + 1)])
            )
    uri = "http://127.0.0.1/local/stream.mkv"
    container = FakeContainer(
        packets,
        streams=[video_stream, audio_stream],
        fail_after_packets=fail_after_packets,
        wait_for_close=wait_for_close,
    )
    return FakeAvModule({uri: container}), uri, container


def _wav_frames(path: Path) -> int:
    with wave.open(str(path), "rb") as wav_file:
        return wav_file.getnframes()


@pytest.fixture
def context(tmp_path: Path) -> SourceContext:
    return SourceContext(
        "source_preflight",
        tmp_path,
        {
            "kind": "media",
            "session_started_at": "2026-07-19T12:00:00.000Z",
            "media_time_zero_wallclock": "2026-07-19T12:00:01.000Z",
        },
    )


def test_tier1_file_and_device_are_process_free(
    tmp_path: Path, context: SourceContext
) -> None:
    media = tmp_path / "fixture.mp4"
    media.write_bytes(b"fixture")
    file_adapter = FileAdapter()
    assert file_adapter.matches(str(media))
    assert file_adapter.preflight(str(media)).ok
    plan = file_adapter.start(str(media), context)
    assert plan.tier == 1
    assert plan.video_uri == str(media.resolve())
    assert plan.audio_tap is not None
    assert plan.audio_tap.transport == "demux"
    assert "deprecated_fields" not in plan.as_dict()

    device = DeviceAdapter()
    assert device.matches("0")
    assert device.preflight("device://2").ok
    assert device.start("device://2", context).video_uri == 2


def test_default_registry_does_not_expose_synthetic_conformance_adapter() -> None:
    registry = default_registry(
        binary_resolver=lambda _: None,
        mediamtx_url_probe=lambda *_: False,
    )

    assert "synthetic-av" not in {adapter.adapter_id for adapter in registry.adapters}
    assert not registry.doctor("synthetic-av://aligned").adapters


def test_synthetic_av_open_yields_aligned_typed_ports_once_and_cleans_up(
    context: SourceContext,
) -> None:
    adapter = SyntheticAvAdapter()

    async def scenario() -> tuple[list[Any], list[Any], list[Any], int]:
        async with adapter.open("synthetic-av://aligned", context) as session:
            assert session.video is not None
            assert session.audio is not None
            assert session.video.timeline_id == session.timeline.timeline_id
            assert session.audio.timeline_id == session.timeline.timeline_id
            assert session.video.roboflow_reference == "synthetic-av://source/video"
            assert session.video.timestamp_quality == "source_pts"
            video_frames = [frame async for frame in session.video.frames()]
            audio_frames = [frame async for frame in session.audio.frames()]
            assert session.video.timestamp_mapper.frame_timing(
                2
            ) == VideoFrameTiming.from_frame(video_frames[2])
            assert session.video.timestamp_mapper.map_frame_id(
                2
            ) == VideoFrameTiming.from_frame(video_frames[2])
            await session.aclose()
            await session.aclose()
            statuses = [status async for status in session.status]
            return video_frames, audio_frames, statuses, getattr(session, "close_count")

    video_frames, audio_frames, statuses, close_count = asyncio.run(scenario())

    assert adapter.open_count == 1
    assert not hasattr(adapter, "close_count")
    assert close_count == 1
    assert statuses[0].event_type == "media.started"
    assert statuses[0].metadata["open_count"] == 1
    assert statuses[-1].event_type == "media.closed"

    flash = next(
        frame for frame in video_frames if frame.metadata["fixture_event"] == "flash"
    )
    click = next(
        frame for frame in audio_frames if frame.metadata["fixture_event"] == "click"
    )
    assert abs(flash.start_ns - click.start_ns) <= adapter.frame_duration_ns
    assert flash.start_ns == adapter.flash_click_ns
    assert click.start_ns == adapter.flash_click_ns
    assert click.sample_format == "pcm_s16le"

    for items in (video_frames, audio_frames):
        assert [item.sequence for item in items] == list(range(len(items)))
        assert all(isinstance(item.start_ns, int) for item in items)
        assert all(isinstance(item.end_ns, int) for item in items)
        assert all(item.end_ns > item.start_ns for item in items)
        assert all(isinstance(item.discontinuity_id, int) for item in items)


def test_synthetic_av_discontinuity_is_explicit_and_not_continuous(
    context: SourceContext,
) -> None:
    adapter = SyntheticAvAdapter()

    async def scenario() -> tuple[list[Any], list[Any], list[Any]]:
        session = adapter.open("synthetic-av://discontinuity", context)
        assert session.video is not None
        assert session.audio is not None
        video_frames = [frame async for frame in session.video.frames()]
        audio_frames = [frame async for frame in session.audio.frames()]
        await session.aclose()
        statuses = [status async for status in session.status]
        return video_frames, audio_frames, statuses

    video_frames, audio_frames, statuses = asyncio.run(scenario())
    discontinuities = [
        status for status in statuses if status.event_type == "media.discontinuity"
    ]

    assert len(discontinuities) == 1
    discontinuity = discontinuities[0]
    assert discontinuity.start_ns == 80_000_000
    assert discontinuity.end_ns == 200_000_000
    assert {frame.discontinuity_id for frame in video_frames} == {0, 1}
    assert {frame.discontinuity_id for frame in audio_frames} == {0, 1}

    for items in (video_frames, audio_frames):
        last_before_gap = max(item.end_ns for item in items if item.discontinuity_id == 0)
        first_after_gap = min(item.start_ns for item in items if item.discontinuity_id == 1)
        assert last_before_gap == discontinuity.start_ns
        assert first_after_gap == discontinuity.end_ns
        assert first_after_gap > last_before_gap


def test_registry_uses_existing_adapter_path_for_typed_media_sessions(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    adapter = SyntheticAvAdapter()
    registry = SourceAdapterRegistry([adapter])
    session = open_media_session(
        "synthetic-av://aligned",
        registry=registry,
        session_id=context.session_id,
        session_dir=tmp_path,
        timebase=context.timebase,
        source_id="camera-a",
    )

    async def scenario() -> tuple[str, str]:
        assert session.video is not None
        assert session.audio is not None
        video = [frame async for frame in session.video.frames()]
        audio = [frame async for frame in session.audio.frames()]
        await session.aclose()
        return video[0].source_id, audio[0].source_id

    assert asyncio.run(scenario()) == ("camera-a", "camera-a")
    assert adapter.open_count == 1


def test_registry_media_session_cleanup_stops_adapter_once(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    adapter = SyntheticAvAdapter()
    stop_calls = 0

    def count_stop() -> None:
        nonlocal stop_calls
        stop_calls += 1

    adapter.stop = count_stop  # type: ignore[method-assign]
    session = SourceAdapterRegistry([adapter]).open_media_session(
        "synthetic-av://aligned",
        session_id=context.session_id,
        session_dir=tmp_path,
        timebase=context.timebase,
    )

    async def scenario() -> None:
        await session.aclose()
        await session.aclose()

    asyncio.run(scenario())

    assert stop_calls == 1


def test_registry_media_session_context_manager_stops_adapter_once(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    adapter = SyntheticAvAdapter()
    stop_calls = 0

    def count_stop() -> None:
        nonlocal stop_calls
        stop_calls += 1

    adapter.stop = count_stop  # type: ignore[method-assign]
    session = SourceAdapterRegistry([adapter]).open_media_session(
        "synthetic-av://aligned",
        session_id=context.session_id,
        session_dir=tmp_path,
        timebase=context.timebase,
    )

    async def scenario() -> None:
        async with session:
            pass

    asyncio.run(scenario())

    assert stop_calls == 1


def test_registry_rejects_open_attribute_without_media_adapter_protocol(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    class OpenOnlyAdapter:
        adapter_id = "open-only"
        tier = 1

        def matches(self, uri: str) -> bool:
            return uri == "open-only://fixture"

        def requirements(self) -> Any:
            return {}

        def preflight(
            self, uri: str, context: SourceContext | None = None
        ) -> PreflightResult:
            del uri, context
            return PreflightResult(True, self.adapter_id)

        def stop(self) -> None:
            return None

        def open(self, uri: str, context: SourceContext) -> None:
            raise AssertionError("registry should not duck-type unrelated open attrs")

    registry = SourceAdapterRegistry([OpenOnlyAdapter()])  # type: ignore[list-item]

    with pytest.raises(SourceResolutionError, match="typed media open is not supported"):
        registry.open_media_session(
            "open-only://fixture",
            session_id=context.session_id,
            session_dir=tmp_path,
            timebase=context.timebase,
        )


def test_source_plan_as_dict_serializes_callable_video_reference(
    context: SourceContext,
) -> None:
    def producer() -> object:
        return object()

    plan = SourcePlan(
        adapter_id="test",
        tier=1,
        source_uri="synthetic://fixture",
        video_uri=producer,
        audio_tap=None,
        timebase=dict(context.timebase),
        timeline=MediaTimeline(
            timeline_id="timeline-a",
            origin_utc=datetime(2026, 7, 19, 12, 0, tzinfo=timezone.utc),
            time_base=Fraction(1, 1_000_000_000),
        ),
    )

    payload = plan.as_dict()

    assert payload["video_uri"] == {
        "kind": "callable",
        "module": __name__,
        "qualname": (
            "test_source_plan_as_dict_serializes_callable_video_reference."
            "<locals>.producer"
        ),
    }
    assert json.loads(json.dumps(payload))["video_uri"]["kind"] == "callable"


def test_source_context_requires_explicit_timeline_origin(tmp_path: Path) -> None:
    context = SourceContext("session-a", tmp_path, {"kind": "media"})

    with pytest.raises(ValueError, match="timebase must include"):
        context.media_timeline()


def test_chained_resolved_source_preserves_typed_media_fields(
    context: SourceContext,
) -> None:
    class NoopAdapter:
        adapter_id = "noop"

        def stop(self) -> None:
            return None

    timeline = context.media_timeline()
    video_port = object()
    audio_port = object()
    upstream = ResolvedSource(
        NoopAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            adapter_id="upstream",
            tier=1,
            source_uri="rtmp://upstream/live",
            video_uri="rtmp://upstream/live",
            audio_tap=None,
            timebase=dict(context.timebase),
        ),
    )
    branch = ResolvedSource(
        NoopAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            adapter_id="fanout",
            tier=2,
            source_uri="fanout://local",
            video_uri="udp://127.0.0.1:9000",
            audio_tap=None,
            timebase=dict(context.timebase),
            timeline=timeline,
            video_port=video_port,  # type: ignore[arg-type]
            audio_port=audio_port,  # type: ignore[arg-type]
        ),
    )

    chained = ChainedResolvedSource(upstream, branch)

    assert chained.plan.timeline is timeline
    assert chained.plan.video_port is video_port
    assert chained.plan.audio_port is audio_port


@pytest.mark.parametrize(
    ("adapter", "uri"),
    [
        (RtspAdapter(), "rtsp://camera.test/live"),
        (RtmpPullAdapter(), "rtmp://publisher.test/live/key"),
    ],
)
def test_tier1_socket_sources_probe_reachability(
    monkeypatch: pytest.MonkeyPatch, adapter: Any, uri: str
) -> None:
    monkeypatch.setattr(
        "livepeer_roboflow.ingest.adapters._tcp_probe", lambda *_args, **_kwargs: True
    )
    assert adapter.preflight(uri).ok


@pytest.mark.parametrize(
    ("adapter", "uri"),
    [
        (HttpAdapter(), "https://media.test/video.mp4"),
        (HlsAdapter(), "https://media.test/live/index.m3u8"),
    ],
)
def test_tier1_http_sources_probe_reachability(
    monkeypatch: pytest.MonkeyPatch, adapter: Any, uri: str
) -> None:
    monkeypatch.setattr(
        "livepeer_roboflow.ingest.adapters._http_probe", lambda *_args, **_kwargs: True
    )
    assert adapter.preflight(uri).ok


@pytest.mark.parametrize(
    ("adapter", "uri", "public"),
    [
        (
            HttpAdapter(),
            "https://alice:hunter2@media.test/video.mp4?token=query-secret#frag-secret",
            "https://media.test/video.mp4",
        ),
        (
            HlsAdapter(),
            "https://bob:pa55@media.test/live/index.m3u8?sig=hidden#playlist-frag",
            "https://media.test/live/index.m3u8",
        ),
    ],
)
def test_tier1_http_preflight_does_not_leak_uri_credentials(
    monkeypatch: pytest.MonkeyPatch,
    adapter: Any,
    uri: str,
    public: str,
) -> None:
    probed: list[str] = []

    def fake_probe(probe_uri: str, *_args: Any, **_kwargs: Any) -> bool:
        probed.append(probe_uri)
        return True

    monkeypatch.setattr("livepeer_roboflow.ingest.adapters._http_probe", fake_probe)

    result = adapter.preflight(uri)
    encoded = json.dumps(result.as_dict(), sort_keys=True)

    assert result.ok is True
    assert probed == [uri]
    assert result.checks[0]["uri"] == public
    for forbidden in (
        "alice",
        "hunter2",
        "bob",
        "pa55",
        "token=query-secret",
        "sig=hidden",
        "frag",
    ):
        assert forbidden not in encoded


@pytest.mark.parametrize(
    ("adapter_type", "uri"),
    [
        (ScreenAdapter, "screen://desktop?display=:9"),
        (MicrophoneAdapter, "mic://default"),
        (
            CommandAdapter,
            "command://ffmpeg?arg=-version&video_uri=udp%3A%2F%2F127.0.0.1%3A9999",
        ),
    ],
)
def test_tier2_sidecars_use_argv_no_shell_and_cleanup_process_group(
    monkeypatch: pytest.MonkeyPatch,
    context: SourceContext,
    adapter_type: Any,
    uri: str,
) -> None:
    factory = ProcessFactory()
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    adapter = adapter_type(
        process_factory=factory,
        binary_resolver=lambda binary: f"/usr/bin/{binary}",
    )
    plan = adapter.start(uri, context)
    process = factory.processes[0]
    assert plan.tier == 2
    assert process.kwargs["shell"] is False
    assert process.kwargs["start_new_session"] is True
    assert process.kwargs["stderr"] is not __import__("subprocess").PIPE
    adapter.stop()
    assert signals and signals[0][0] == process.pid
    assert process.returncode == 0


def test_tier3_fallback_listener_plans_require_real_listener_and_are_normalized(
    context: SourceContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "livepeer_roboflow.ingest.adapters._tcp_probe", lambda *_args, **_kwargs: True
    )
    obs = ObsAdapter().start("obs://meeting/key", context)
    assert obs.listener is not None
    assert obs.listener.publish_uri.startswith("rtmp://")
    assert obs.video_uri == obs.listener.video_uri

    browser = BrowserAdapter().start("browser://meeting", context)
    assert browser.listener is not None
    assert browser.listener.endpoints["whip"].endswith("/whip")
    assert browser.listener.endpoints["hls"].endswith("/index.m3u8")


def test_mediamtx_explicit_binary_generates_config_and_normalizes_endpoints(
    tmp_path: Path,
    context: SourceContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = tmp_path / "mediamtx"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    factory = ProcessFactory()
    monkeypatch.setattr(os, "killpg", lambda *_: None)
    adapter = MediaMtxAdapter(
        binary_path=str(binary),
        process_factory=factory,
        url_probe=lambda *_: False,
        port_probe=lambda *_: True,
        startup_timeout_seconds=0,
    )
    assert adapter.preflight("mediamtx://meeting").ok
    plan = adapter.start("mediamtx://meeting", context)
    assert plan.listener is not None
    assert set(plan.listener.endpoints) == {"rtmp", "rtsp", "hls", "whip"}
    assert Path(plan.metadata["config_path"]).is_file()
    assert factory.processes[0].argv[0] == str(binary)
    expected_cwd = (context.session_dir / "ingest").resolve()
    assert factory.processes[0].kwargs["cwd"] == str(expected_cwd)
    assert plan.metadata["process_cwd"] == str(expected_cwd)
    assert Path(plan.metadata["process_cwd"]).is_relative_to(
        context.session_dir.resolve()
    )
    adapter.stop()


def test_mediamtx_unavailable_doctor_is_actionable() -> None:
    adapter = MediaMtxAdapter(
        binary_resolver=lambda _: None,
        url_probe=lambda *_: False,
        port_probe=lambda *_: True,
    )
    result = adapter.preflight("mediamtx://meeting")
    assert not result.ok
    assert result.actions
    assert "install MediaMTX" in result.actions[0]


def test_mediamtx_shared_adapter_leases_do_not_stop_active_listener(
    tmp_path: Path,
    context: SourceContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = tmp_path / "mediamtx"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    factory = ProcessFactory()
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    adapter = MediaMtxAdapter(
        binary_path=str(binary),
        process_factory=factory,
        url_probe=lambda *_: False,
        port_probe=lambda *_: True,
        startup_timeout_seconds=0,
    )
    adapter.start("mediamtx://one", context)
    adapter.start("mediamtx://two", context)
    assert len(factory.processes) == 1
    adapter.stop()
    assert factory.processes[0].returncode is None
    assert signals == []
    adapter.stop()
    assert factory.processes[0].returncode == 0
    assert signals


def test_registry_prefers_available_mediamtx_then_legacy_fallback(
    context: SourceContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "livepeer_roboflow.ingest.adapters._tcp_probe", lambda *_args, **_kwargs: True
    )
    registry = default_registry(
        binary_resolver=lambda _: None,
        mediamtx_url_probe=lambda *_: False,
    )
    resolved = registry.resolve_source(
        "obs://meeting",
        session_id=context.session_id,
        session_dir=context.session_dir,
        timebase=context.timebase,
    )
    assert resolved.plan.adapter_id == "obs"
    resolved.stop()
    with pytest.raises(SourceResolutionError, match="MediaMTX is unavailable"):
        registry.resolve_source(
            "mediamtx://meeting",
            session_id=context.session_id,
            session_dir=context.session_dir,
            timebase=context.timebase,
        )


def test_yaml_template_safe_expansion_validation_and_cleanup(
    tmp_path: Path,
    context: SourceContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "srt.yaml"
    path.write_text(
        "id: srt-pull\n"
        "tier: 2\n"
        "schemes: [srt]\n"
        "placeholders: [query_token]\n"
        "command: [ffmpeg, -nostdin, -i, '{uri}', -metadata, '{query_token}']\n"
        "video_uri: 'udp://127.0.0.1:9000'\n"
        "audio_tap:\n"
        "  uri: 'pipe://audio'\n"
        "  transport: pipe\n",
        encoding="utf-8",
    )
    factory = ProcessFactory()
    monkeypatch.setattr(os, "killpg", lambda *_: None)
    adapter = load_template_adapter(
        path,
        process_factory=factory,
        binary_resolver=lambda binary: f"/usr/bin/{binary}",
    )
    plan = adapter.start("srt://host/live?token=safe-token", context)
    process = factory.processes[0]
    assert process.kwargs["shell"] is False
    assert "safe-token" in process.argv
    assert process.argv[0] == "/usr/bin/ffmpeg"
    assert plan.video_uri == "udp://127.0.0.1:9000"
    adapter.stop()

    with pytest.raises(TemplateValidationError, match="forbidden command syntax"):
        adapter.start("srt://host/live?token=%24%28touch+pwned%29", context)

    with pytest.raises(TemplateValidationError, match="argv list"):
        validate_template_definition(
            {"id": "unsafe", "tier": 2, "schemes": ["x"], "command": "sh -c whoami"}
        )
    with pytest.raises(TemplateValidationError, match="undeclared placeholders"):
        validate_template_definition(
            {
                "id": "unsafe",
                "tier": 2,
                "schemes": ["x"],
                "command": ["ffmpeg", "{__class__}"],
            }
        )


def test_yaml_template_rejects_untrusted_config_edges(tmp_path: Path) -> None:
    base = {
        "id": "safe",
        "tier": 2,
        "schemes": ["safe"],
        "command": ["ffmpeg", "-i", "{uri}"],
    }
    with pytest.raises(TemplateValidationError, match="executable"):
        validate_template_definition({**base, "command": ["python", "-c", "pass"]})
    with pytest.raises(TemplateValidationError, match="path traversal"):
        validate_template_definition({**base, "video_uri": "../escape.ts"})
    with pytest.raises(TemplateValidationError, match="forbidden"):
        validate_template_definition({**base, "command": ["ffmpeg", "bad\narg"]})

    duplicate = tmp_path / "duplicate.yaml"
    duplicate.write_text(
        "id: one\nid: two\ntier: 2\nschemes: [x]\ncommand: [ffmpeg, -version]\n",
        encoding="utf-8",
    )
    with pytest.raises(TemplateValidationError, match="duplicate YAML key"):
        load_template_adapter(duplicate)

    tagged = tmp_path / "tagged.yaml"
    tagged.write_text("!!python/object/apply:os.system ['true']\n", encoding="utf-8")
    with pytest.raises(TemplateValidationError, match="invalid YAML"):
        load_template_adapter(tagged)

    oversized = tmp_path / "oversized.yaml"
    oversized.write_text("x" * (65 * 1024), encoding="utf-8")
    with pytest.raises(TemplateValidationError, match="exceeds"):
        load_template_adapter(oversized)

    real = tmp_path / "real.yaml"
    real.write_text(
        "id: real\ntier: 2\nschemes: [x]\ncommand: [ffmpeg, -version]\n",
        encoding="utf-8",
    )
    linked = tmp_path / "linked.yaml"
    linked.symlink_to(real)
    with pytest.raises(TemplateValidationError, match="symlink"):
        load_template_adapter(linked)


def test_ingest_public_surface_is_source_preflight_only() -> None:
    import livepeer_roboflow.ingest as ingest

    for obsolete in (
        "AVInferencePipelineRunner",
        "InferencePipelineWorkflowRunner",
        "RuntimeAudioTranscriptionRunner",
        "MediaPtsTracker",
        "TimestampedPcmReader",
        "AudioPtsSpan",
    ):
        assert not hasattr(ingest, obsolete)
    assert not (repo_root(__file__) / "livepeer_roboflow/ingest/pts.py").exists()


def test_source_normalization_has_no_session_runtime_or_audio_pts_imports() -> None:
    import ast

    root = repo_root(__file__)
    for path in sorted((root / "livepeer_roboflow" / "ingest").glob("*.py")):
        relative = str(path.relative_to(root))
        tree = ast.parse((root / relative).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert "session_runtime" not in (node.module or "")
                assert not (node.module or "").endswith(".pipeline")
                assert not (node.module or "").endswith(".pts")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "session_runtime" not in alias.name
                    assert not alias.name.endswith(".pipeline")
                    assert not alias.name.endswith(".pts")


def test_roboflow_video_binding_imports_no_private_or_vendored_pipeline_impl() -> None:
    import ast

    root = repo_root(__file__)
    relative = "livepeer_roboflow/ingest/roboflow_binding.py"
    source = (root / relative).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=relative)
    forbidden_terms = {
        "CV2VideoFrameProducer",
        "VideoSource(",
        "InferencePipelineWorkflowRunner",
        "AVInferencePipelineRunner",
        "references/",
        "roboflow-inference",
        "while True",
    }
    for term in forbidden_terms:
        assert term not in source
    for node in ast.walk(tree):
        imported: list[str] = []
        if isinstance(node, ast.ImportFrom):
            imported.extend([node.module or ""])
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        for name in imported:
            assert "references" not in name
            assert not name.startswith("inference.core.interfaces.stream")
            assert not name.startswith("inference.core.interfaces.camera.video_source")


def test_ffmpeg_fanout_source_plan_is_pyav_demux_without_process(
    context: SourceContext,
) -> None:
    factory = ProcessFactory()
    av_module, upstream, _container = _fake_av_fixture()
    adapter = FfmpegFanoutAdapter(
        process_factory=factory,
        av_module=av_module,
    )
    uri = f"fanout://local?source={quote(upstream, safe='')}"
    assert not adapter.matches(upstream)
    assert adapter.matches(uri)
    plan = adapter.start(uri, context)

    assert factory.processes == []
    assert plan.metadata["pyav_demux"] is True
    assert plan.metadata["upstream_open_count"] == 0
    assert plan.metadata["finite_source"] is False
    assert plan.video_uri == upstream
    assert plan.audio_tap is not None
    assert plan.audio_tap.format == "pcm_s16le"
    assert "pts_side_channel" not in plan.metadata


@pytest.mark.parametrize(
    ("upstream", "public"),
    (
        (
            "rtsp://alice:hunter2@cam.local:8554/s1?token=query-secret#frag-secret",
            "rtsp://cam.local:8554/s1",
        ),
        (
            "rtmp://bob:pa55@media.local/live/stream?sig=hidden#frag",
            "rtmp://media.local/live/stream",
        ),
        (
            "srt://carol:s3cr3t@srt.local:9000/input?passphrase=hidden#frag",
            "srt://srt.local:9000/input",
        ),
    ),
)
def test_ffmpeg_media_status_and_preflight_do_not_leak_upstream_uri_credentials(
    context: SourceContext,
    upstream: str,
    public: str,
) -> None:
    av_module, _fixture_uri, container = _fake_av_fixture(video_count=1, audio_count=1)
    av_module = FakeAvModule({upstream: container})
    adapter = FfmpegFanoutAdapter(av_module=av_module)
    uri = f"fanout://local?source={quote(upstream, safe='')}"

    preflight = adapter.preflight(uri)
    session = adapter.open(uri, context)

    async def collect_started() -> Any:
        status = await anext(session.status)
        await session.aclose()
        return status

    started = asyncio.run(collect_started())
    encoded = json.dumps(
        {
            "preflight": preflight.as_dict(),
            "started": started.as_dict(),
        },
        sort_keys=True,
    )

    assert av_module.open_calls == [upstream]
    assert preflight.checks[1]["uri"] == public
    assert started.metadata["upstream"] == public
    for forbidden in ("alice", "hunter2", "bob", "pa55", "carol", "s3cr3t"):
        assert forbidden not in encoded
    for forbidden in ("token=query-secret", "sig=hidden", "passphrase=hidden", "frag"):
        assert forbidden not in encoded


def test_ffmpeg_demux_file_and_local_stream_open_once_and_emit_both_ports(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    media = tmp_path / "fixture.mkv"
    media.write_bytes(b"fixture")
    file_container = _fake_av_fixture()[2]
    stream_av, stream_uri, stream_container = _fake_av_fixture()
    av_module = FakeAvModule({str(media): file_container, stream_uri: stream_container})
    adapter = FfmpegFanoutAdapter(av_module=av_module)

    async def collect(uri: str) -> tuple[list[Any], list[Any], list[Any]]:
        session = adapter.open(uri, context)
        assert session.video is not None
        assert session.audio is not None
        video = [frame async for frame in session.video.frames()]
        audio = [frame async for frame in session.audio.frames()]
        await session.aclose()
        statuses = [status async for status in session.status]
        return video, audio, statuses

    file_video, file_audio, file_statuses = asyncio.run(collect(str(media)))
    stream_video, stream_audio, stream_statuses = asyncio.run(
        collect(f"fanout://local?source={quote(stream_uri, safe='')}")
    )

    assert av_module.open_calls == [str(media), stream_uri]
    assert stream_av.open_calls == []
    assert file_container.demux_calls == 1
    assert stream_container.demux_calls == 1
    assert len(av_module.resampler_calls) == 2
    assert av_module.resampler_calls == [
        {"format": "s16", "layout": "mono", "rate": 16_000},
        {"format": "s16", "layout": "mono", "rate": 16_000},
    ]
    assert [len(resampler.frames) for resampler in av_module.resamplers] == [5, 5]
    assert [resampler.flush_count for resampler in av_module.resamplers] == [1, 1]
    assert file_video and file_audio
    assert stream_video and stream_audio
    assert file_audio[0].sample_rate == 16_000
    assert file_audio[0].channels == 1
    assert file_audio[0].sample_format == "pcm_s16le"
    assert file_audio[0].original_pts == 0
    assert file_audio[0].original_time_base == Fraction(1, 1_000)
    assert file_statuses[-2].metadata["reason"] == "file_eof"
    assert stream_statuses[-2].metadata["reason"] == "source_eof"


def test_ffmpeg_demux_real_pyav_file_smoke(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    av = pytest.importorskip("av")
    numpy = pytest.importorskip("numpy")
    media = tmp_path / "fixture.mkv"
    output = av.open(str(media), "w")
    video_stream = output.add_stream("mpeg4", rate=25)
    video_stream.width = 16
    video_stream.height = 16
    video_stream.pix_fmt = "yuv420p"
    audio_stream = output.add_stream("pcm_s16le", rate=16_000)
    audio_stream.layout = "mono"
    for index in range(5):
        pixels = numpy.zeros((16, 16, 3), dtype=numpy.uint8)
        pixels[:] = index * 30
        video_frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
        for packet in video_stream.encode(video_frame):
            output.mux(packet)
        audio_frame = av.AudioFrame(format="s16", layout="mono", samples=640)
        audio_frame.sample_rate = 16_000
        audio_frame.planes[0].update(bytes([index, 0]) * 640)
        for packet in audio_stream.encode(audio_frame):
            output.mux(packet)
    for packet in video_stream.encode():
        output.mux(packet)
    for packet in audio_stream.encode():
        output.mux(packet)
    output.close()

    async def scenario() -> tuple[list[Any], list[Any], list[Any]]:
        session = FfmpegFanoutAdapter().open(str(media), context)
        assert session.video is not None
        assert session.audio is not None
        video = [frame async for frame in session.video.frames()]
        audio = [frame async for frame in session.audio.frames()]
        await session.aclose()
        statuses = [status async for status in session.status]
        return video, audio, statuses

    video, audio, statuses = asyncio.run(scenario())

    assert len(video) >= 3
    assert len(audio) >= 1
    assert all(frame.pixel_format == "rgb24" for frame in video)
    assert all(len(frame.data) == frame.width * frame.height * 3 for frame in video)
    assert audio[0].sample_format == "pcm_s16le"
    assert all(
        len(frame.pcm)
        == (
            (frame.end_ns - frame.start_ns)
            * frame.sample_rate
            // 1_000_000_000
        )
        * frame.channels
        * 2
        for frame in audio
    )
    assert sum(len(frame.pcm) // (frame.channels * 2) for frame in audio) == 5 * 640
    assert audio[0].original_pts is not None
    assert statuses[-2].metadata["reason"] == "file_eof"


def test_ffmpeg_demux_audio_materializes_48000hz_windows(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    class ExactAudioFrame:
        samples = 1_024

        def __init__(self, pts: int, marker: int) -> None:
            self.pts = pts
            self.time_base = Fraction(1, 48_000)
            self.pcm = bytes([marker, 0]) * self.samples

    audio_stream = FakeStream("audio")
    uri = "http://127.0.0.1/local/audio-48k.mkv"
    packets = [
        FakePacket(audio_stream, [ExactAudioFrame(index * 1_024, index + 1)])
        for index in range(3)
    ]
    container = FakeContainer(packets, streams=[audio_stream])
    adapter = FfmpegFanoutAdapter(
        av_module=FakeAvModule({uri: container}),
        require_video=False,
        audio_sample_rate=48_000,
    )
    duration_ns = 1_024 * 1_000_000_000 // 48_000

    async def scenario() -> list[Any]:
        session = adapter.open(uri, context)
        assert session.audio is not None
        try:
            return [
                window
                async for window in materialize_audio_windows(
                    session.audio,
                    output_dir=tmp_path / "windows",
                    policy=AudioWindowPolicy(duration_ns=duration_ns * 2),
                )
            ]
        finally:
            await session.aclose()

    windows = asyncio.run(scenario())

    assert [window.sample_rate for window in windows] == [48_000, 48_000]
    assert [(window.start_ns, window.end_ns) for window in windows] == [
        (0, duration_ns * 2),
        (duration_ns * 2, duration_ns * 3),
    ]
    assert [_wav_frames(window.path) for window in windows] == [2_048, 1_024]


def test_ffmpeg_timestamp_mapper_is_bounded_and_payload_free(
    context: SourceContext,
) -> None:
    class LargeFakeVideoFrame(FakeVideoFrame):
        width = 96
        height = 96

        def __init__(self, pts: int, marker: int = 0) -> None:
            self.pts = pts
            self.time_base = Fraction(1, 1_000)
            self.data = bytes([marker % 256]) * self.width * self.height * 3
            self.format = type("Format", (), {"name": "rgb24"})()

    video_stream = FakeStream("video")
    audio_stream = FakeStream("audio")
    packets: list[FakePacket] = [
        FakePacket(audio_stream, [FakeAudioFrame(0, marker=1)])
    ]
    packets.extend(
        FakePacket(video_stream, [LargeFakeVideoFrame(index * 40, marker=index)])
        for index in range(48)
    )
    uri = "http://127.0.0.1/local/large-video.mkv"
    container = FakeContainer(packets, streams=[video_stream, audio_stream])
    adapter = FfmpegFanoutAdapter(
        av_module=FakeAvModule({uri: container}),
        video_queue_frames=64,
        timestamp_map_frames=7,
    )

    async def scenario() -> tuple[Any, list[Any], list[Any]]:
        session = adapter.open(uri, context)
        assert session.video is not None
        assert session.audio is not None
        video = [frame async for frame in session.video.frames()]
        audio = [frame async for frame in session.audio.frames()]
        mapper = session.video.timestamp_mapper
        await session.aclose()
        return mapper, video, audio

    mapper, video, audio = asyncio.run(scenario())

    assert len(video) == 48
    assert sum(len(frame.data) for frame in video) == 48 * 96 * 96 * 3
    assert audio
    assert mapper.retained_count == 7
    assert mapper.max_entries == 7
    assert mapper.map_frame_id(0) is None
    latest = mapper.map_frame_id(47)
    assert latest is not None
    assert latest.sequence == 47
    assert latest.start_ns == 47 * 40_000_000
    retained_values = tuple(mapper._by_frame_id.values())  # type: ignore[attr-defined]
    assert retained_values
    assert all(isinstance(item, VideoFrameTiming) for item in retained_values)
    assert all(not hasattr(item, "data") for item in retained_values)


def test_pyav_video_port_declares_finite_source_properties(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    video_stream = FakeStream("video", width=320, height=180, frames=12)
    audio_stream = FakeStream("audio")
    uri = str(tmp_path / "finite.mp4")
    Path(uri).write_bytes(b"placeholder")
    container = FakeContainer(
        [FakePacket(video_stream, [FakeVideoFrame(0)])],
        streams=[video_stream, audio_stream],
    )
    session = FfmpegFanoutAdapter(
        av_module=FakeAvModule({uri: container}),
        require_audio=False,
        require_video=True,
    ).open(uri, context)

    async def scenario() -> dict[str, Any]:
        assert session.video is not None
        properties = dict(session.video.source_properties)
        await session.aclose()
        return properties

    properties = asyncio.run(scenario())

    assert properties["is_file"] is True
    assert properties["is_reconnectable"] is False
    assert properties["width"] == 320
    assert properties["height"] == 180
    assert properties["fps"] == 25.0
    assert properties["total_frames"] == 12


class _FakeBindingVideoPort:
    source_id = "camera-a"
    timeline_id = "timeline-a"
    timestamp_quality = "source_pts"

    def __init__(
        self,
        frame_batches: list[list[TimedVideoFrame | BaseException]],
        *,
        roboflow_reference: Any = None,
    ) -> None:
        self._frame_batches = frame_batches
        self._calls = 0
        self.roboflow_reference = roboflow_reference or self.frames

    @property
    def timestamp_mapper(self) -> Any:
        class Mapper:
            def frame_timing(self, _frame_id: int) -> None:
                return None

            def map_frame_id(self, _frame_id: int) -> None:
                return None

        return Mapper()

    async def frames(self) -> Any:
        batch = self._frame_batches[self._calls]
        self._calls += 1
        for item in batch:
            if isinstance(item, BaseException):
                raise item
            yield item


def _binding_frame(
    sequence: int,
    *,
    start_ns: int,
    end_ns: int,
    marker: int = 0,
    discontinuity_id: int = 0,
) -> TimedVideoFrame:
    return TimedVideoFrame(
        source_id="camera-a",
        sequence=sequence,
        start_ns=start_ns,
        end_ns=end_ns,
        discontinuity_id=discontinuity_id,
        width=4,
        height=4,
        pixel_format="rgb24",
        data=bytes([marker]) * 4 * 4 * 3,
        original_pts=start_ns,
        original_time_base=Fraction(1, 1_000_000_000),
    )


def test_roboflow_video_binding_enriches_vfr_predictions_without_rewriting() -> None:
    frames = [
        _binding_frame(0, start_ns=0, end_ns=33_000_000, marker=1),
        _binding_frame(1, start_ns=33_000_000, end_ns=100_000_000, marker=2),
        _binding_frame(2, start_ns=100_000_000, end_ns=140_000_000, marker=3),
    ]
    port = _FakeBindingVideoPort([frames])
    bound = RoboflowVideoBinding(producer_supported=True).bind(port)  # type: ignore[arg-type]
    producer = bound.video_reference()
    original_prediction = {"frame_number": 2, "nested": {"kept": True}}

    for _ in frames:
        assert producer.grab() is True
        ok, image = producer.retrieve()
        assert ok is True
        assert image.shape == (4, 4, 3)

    record = bound.enrich_prediction(original_prediction, {"frame_id": 2})
    late_record = bound.enrich_prediction({"late": True}, {"frame_id": 999})
    producer.release()

    assert record["prediction"] is original_prediction
    assert original_prediction == {"frame_number": 2, "nested": {"kept": True}}
    assert record["source_timing"]["original_pts"] == 33_000_000
    assert record["source_timing"]["start_ns"] == 33_000_000
    assert record["source_timing"]["end_ns"] == 100_000_000
    assert record["start_ns"] == 33_000_000
    assert late_record["source_timing"] is None
    assert late_record["start_ns"] is None


def test_roboflow_video_binding_grab_advances_without_retrieve() -> None:
    frames = [
        _binding_frame(0, start_ns=0, end_ns=33_000_000, marker=11),
        _binding_frame(1, start_ns=33_000_000, end_ns=66_000_000, marker=22),
    ]
    port = _FakeBindingVideoPort([frames])
    bound = RoboflowVideoBinding(producer_supported=True).bind(port)  # type: ignore[arg-type]
    producer = bound.video_reference()

    assert producer.grab() is True
    assert producer.grab() is True
    ok, image = producer.retrieve()
    producer.release()

    assert ok is True
    assert image[0, 0].tolist() == [22, 22, 22]
    first = bound.enrich_prediction({"frame": 1}, {"frame_id": 1})
    second = bound.enrich_prediction({"frame": 2}, {"frame_id": 2})
    assert first["source_timing"]["start_ns"] == 0
    assert second["source_timing"]["start_ns"] == 33_000_000


def test_roboflow_video_binding_returns_writable_bgr_images() -> None:
    frame = TimedVideoFrame(
        source_id="camera-a",
        sequence=0,
        start_ns=0,
        end_ns=33_000_000,
        discontinuity_id=0,
        width=1,
        height=2,
        pixel_format="rgb24",
        data=bytes([1, 2, 3, 4, 5, 6]),
    )
    port = _FakeBindingVideoPort([[frame]])
    bound = RoboflowVideoBinding(producer_supported=True).bind(port)  # type: ignore[arg-type]
    producer = bound.video_reference()

    assert producer.grab() is True
    ok, image = producer.retrieve()
    producer.release()

    assert ok is True
    assert image.flags.writeable is True
    assert image.tolist() == [[[3, 2, 1]], [[6, 5, 4]]]
    image[0, 0, 0] = 99
    assert image[0, 0, 0] == 99


def test_roboflow_video_binding_returns_writable_gray_images() -> None:
    frame = TimedVideoFrame(
        source_id="camera-a",
        sequence=0,
        start_ns=0,
        end_ns=33_000_000,
        discontinuity_id=0,
        width=2,
        height=1,
        pixel_format="gray8",
        data=bytes([7, 8]),
    )
    port = _FakeBindingVideoPort([[frame]])
    bound = RoboflowVideoBinding(producer_supported=True).bind(port)  # type: ignore[arg-type]
    producer = bound.video_reference()

    assert producer.grab() is True
    ok, image = producer.retrieve()
    producer.release()

    assert ok is True
    assert image.flags.writeable is True
    assert image.tolist() == [[[7, 7, 7], [8, 8, 8]]]


def test_roboflow_video_binding_selects_declared_local_uri_fallback_before_start(
    tmp_path: Path,
) -> None:
    port = _FakeBindingVideoPort([[_binding_frame(0, start_ns=0, end_ns=1)]])
    binding = RoboflowVideoBinding(
        producer_supported=False,
        fallback_local_uri="udp://127.0.0.1:9010",
    )
    selection = binding.validate(port)  # type: ignore[arg-type]
    bound = binding.bind(port)  # type: ignore[arg-type]

    assert selection.ok is True
    assert selection.mode == "local_uri"
    assert bound.mode == "local_uri"
    assert bound.video_reference == "udp://127.0.0.1:9010"
    assert bound.selected_before_execution is True

    with pytest.raises(RoboflowVideoBindingError, match="no local URI fallback"):
        RoboflowVideoBinding(producer_supported=False).bind(port)  # type: ignore[arg-type]

    derived_reference = _FakeBindingVideoPort(
        [[_binding_frame(0, start_ns=0, end_ns=1)]],
        roboflow_reference="synthetic-av://source/video",
    )
    with pytest.raises(RoboflowVideoBindingError, match="no local URI fallback"):
        RoboflowVideoBinding(producer_supported=False).bind(  # type: ignore[arg-type]
            derived_reference
        )

    invalid = RoboflowVideoBinding(
        producer_supported=False,
        fallback_local_uri="synthetic-av://source/video",
    ).validate(port)  # type: ignore[arg-type]
    assert invalid.ok is False
    assert "synthetic-av" in invalid.reason

    fixture = tmp_path / "fallback.mp4"
    fixture.write_bytes(b"placeholder")
    file_binding = RoboflowVideoBinding(
        producer_supported=False,
        fallback_local_uri=str(fixture),
    )
    assert file_binding.validate(port).mode == "local_uri"  # type: ignore[arg-type]


def test_roboflow_video_binding_reconnect_uses_fresh_producer_and_discontinuity() -> None:
    first = _binding_frame(0, start_ns=0, end_ns=40_000_000, marker=1)
    second = _binding_frame(
        1,
        start_ns=200_000_000,
        end_ns=240_000_000,
        marker=2,
        discontinuity_id=1,
    )
    port = _FakeBindingVideoPort(
        [[first, OSError("source failed")], [second]],
    )
    statuses: list[Any] = []
    bound = RoboflowVideoBinding(producer_supported=True).bind(  # type: ignore[arg-type]
        port,
        on_media_status=statuses.append,
    )

    first_producer = bound.video_reference()
    assert first_producer.grab() is True
    assert first_producer.retrieve()[0] is True
    assert first_producer.grab() is False
    assert first_producer.isOpened() is False
    second_producer = bound.video_reference()

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    bound.status_update_handler(Update())
    assert second_producer.grab() is True
    assert second_producer.retrieve()[0] is True
    first_producer.release()
    second_producer.release()

    record = bound.enrich_prediction({"ok": True}, {"frame_id": 2})
    assert bound.producer_count == 2
    assert [status.event_type for status in statuses] == [
        "media.error",
        "media.discontinuity",
    ]
    assert statuses[0].metadata["reason"] == "video_port_error"
    assert statuses[1].metadata["reason"] == "stock_source_error"
    assert record["source_timing"]["start_ns"] == 200_000_000
    assert record["discontinuity_id"] == 1


def test_roboflow_video_binding_sidecar_is_bounded_and_late_safe() -> None:
    frames = [
        _binding_frame(i, start_ns=i, end_ns=i + 1, marker=i % 255)
        for i in range(2050)
    ]
    port = _FakeBindingVideoPort([frames])
    bound = RoboflowVideoBinding(producer_supported=True).bind(port)  # type: ignore[arg-type]
    producer = bound.video_reference()

    for _ in frames:
        assert producer.grab() is True
    producer.release()

    assert bound._sidecar.retained_count == bound._sidecar.max_entries
    assert bound.enrich_prediction({}, {"frame_id": 1})["source_timing"] is None
    latest = bound.enrich_prediction({}, {"frame_id": 2050})
    assert latest["source_timing"]["sequence"] == 2049


def test_roboflow_video_binding_declared_properties_do_not_consume_first_frame() -> None:
    frame = _binding_frame(0, start_ns=0, end_ns=40_000_000, marker=13)
    port = _FakeBindingVideoPort([[frame]])
    port.source_properties = {
        "width": 4,
        "height": 4,
        "total_frames": 1,
        "is_file": True,
        "fps": 25.0,
        "is_reconnectable": False,
        "timestamp_created": None,
    }
    bound = RoboflowVideoBinding(producer_supported=True).bind(port)  # type: ignore[arg-type]
    producer = bound.video_reference()

    properties = producer.discover_source_properties()
    assert properties.width == 4
    assert port._calls == 0
    assert producer.grab() is True
    ok, image = producer.retrieve()
    producer.release()

    assert ok is True
    assert image[0, 0].tolist() == [13, 13, 13]


def test_roboflow_video_binding_discovery_timeout_is_nonfatal() -> None:
    frame = _binding_frame(0, start_ns=0, end_ns=40_000_000, marker=17)

    class TimeoutThenFramePort:
        source_id = "camera-a"
        timeline_id = "timeline-a"
        timestamp_quality = "source_pts"
        roboflow_reference = None
        source_properties = {
            "is_file": True,
            "is_reconnectable": False,
            "fps": 25.0,
            "total_frames": 1,
        }

        def __init__(self) -> None:
            self.calls = 0
            self.roboflow_reference = self.frames

        @property
        def timestamp_mapper(self) -> Any:
            return _FakeBindingVideoPort([[frame]]).timestamp_mapper

        async def frames(self) -> Any:
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(0.05)
            yield frame

    port = TimeoutThenFramePort()
    statuses: list[Any] = []
    bound = RoboflowVideoBinding(
        producer_supported=True,
        source_discovery_timeout_seconds=0.001,
    ).bind(port, on_media_status=statuses.append)  # type: ignore[arg-type]
    producer = bound.video_reference()

    properties = producer.discover_source_properties()
    assert properties.is_file is True
    assert properties.is_reconnectable is False
    assert producer.isOpened() is True
    assert statuses == []
    assert producer.grab() is True
    ok, image = producer.retrieve()
    producer.release()

    assert ok is True
    assert image[0, 0].tolist() == [17, 17, 17]


def test_stalled_audio_consumer_spills_while_later_video_frames_continue(
    context: SourceContext,
) -> None:
    av_module, uri, _container = _fake_av_fixture(video_count=6, audio_count=6)
    adapter = FfmpegFanoutAdapter(
        av_module=av_module,
        memory_audio_frames=1,
        max_spool_bytes=100_000,
        video_queue_frames=8,
    )

    async def scenario() -> tuple[list[Any], list[Any], list[Any]]:
        session = adapter.open(uri, context)
        assert session.video is not None
        assert session.audio is not None
        first_audio_seen = asyncio.Event()
        release_audio = asyncio.Event()
        audio: list[Any] = []

        async def stalled_audio_consumer() -> None:
            async for frame in session.audio.frames():
                audio.append(frame)
                if len(audio) == 1:
                    first_audio_seen.set()
                    await release_audio.wait()

        audio_task = asyncio.create_task(stalled_audio_consumer())
        await asyncio.wait_for(first_audio_seen.wait(), timeout=1)
        video_iter = session.video.frames()
        video = [await video_iter.__anext__() for _ in range(4)]
        release_audio.set()
        await asyncio.wait_for(audio_task, timeout=1)
        await session.aclose()
        statuses = [status async for status in session.status]
        return video, audio, statuses

    video, audio, statuses = asyncio.run(scenario())

    assert [frame.sequence for frame in video] == [0, 1, 2, 3]
    assert len([frame for frame in video if frame.sequence >= 1]) >= 3
    assert [frame.sequence for frame in audio] == list(range(6))
    ended = next(status for status in statuses if status.event_type == "media.ended")
    assert ended.metadata["spilled_audio_frames"] >= 1


def test_spool_exhaustion_reports_one_bounded_gap_and_increments_discontinuity(
    context: SourceContext,
) -> None:
    av_module, uri, _container = _fake_av_fixture(video_count=4, audio_count=4)
    adapter = FfmpegFanoutAdapter(
        av_module=av_module,
        memory_audio_frames=0,
        max_spool_bytes=1,
        video_queue_frames=8,
    )

    async def scenario() -> tuple[list[Any], list[Any], list[Any]]:
        session = adapter.open(uri, context)
        assert session.video is not None
        assert session.audio is not None
        video = [frame async for frame in session.video.frames()]
        audio = [frame async for frame in session.audio.frames()]
        await session.aclose()
        statuses = [status async for status in session.status]
        return video, audio, statuses

    video, audio, statuses = asyncio.run(scenario())
    gaps = [status for status in statuses if status.event_type == "media.gap"]
    discontinuities = [
        status for status in statuses if status.event_type == "media.discontinuity"
    ]

    assert len(gaps) == 1
    assert gaps[0].start_ns == 0
    assert gaps[0].end_ns == 160_000_000
    assert gaps[0].metadata["first_lost_audio_sequence"] == 0
    assert gaps[0].metadata["last_lost_audio_sequence"] == 3
    assert gaps[0].metadata["lost_audio_frames"] == 4
    assert gaps[0].metadata["lost_audio_bytes"] == 4 * 640 * 2
    assert gaps[0].metadata["new_discontinuity_id"] == 1
    assert len(discontinuities) == 1
    assert {frame.discontinuity_id for frame in video} == {1}
    assert audio == []


def test_pyav_media_status_iterator_observes_late_gap_and_ended(
    context: SourceContext,
) -> None:
    release_demux = threading.Event()
    demux_entered = threading.Event()
    av_module, uri, container = _fake_av_fixture(video_count=4, audio_count=4)

    class GatedContainer(FakeContainer):
        def demux(self, *streams: FakeStream) -> Any:
            demux_entered.set()
            assert release_demux.wait(timeout=1)
            yield from container.demux(*streams)

        def close(self) -> None:
            container.close()

    gated = GatedContainer([], streams=list(container.streams))
    av_module = FakeAvModule({uri: gated})
    adapter = FfmpegFanoutAdapter(
        av_module=av_module,
        memory_audio_frames=0,
        max_spool_bytes=1,
        video_queue_frames=8,
    )

    async def scenario() -> list[Any]:
        session = adapter.open(uri, context)
        assert demux_entered.wait(timeout=1)
        statuses: list[Any] = []

        async def collect_statuses() -> None:
            async for status in session.status:
                statuses.append(status)

        task = asyncio.create_task(collect_statuses())
        await asyncio.sleep(0.02)
        assert [status.event_type for status in statuses] == ["media.started"]
        release_demux.set()
        await asyncio.wait_for(task, timeout=1)
        await session.aclose()
        return statuses

    statuses = asyncio.run(scenario())

    event_types = [status.event_type for status in statuses]
    assert "media.gap" in event_types
    assert "media.ended" in event_types


def test_missing_requested_audio_fails_before_paid_session_creation(
    context: SourceContext,
) -> None:
    video_stream = FakeStream("video")
    uri = "http://127.0.0.1/local/video-only.mkv"
    container = FakeContainer(
        [FakePacket(video_stream, [FakeVideoFrame(0)])],
        streams=[video_stream],
    )
    adapter = FfmpegFanoutAdapter(av_module=FakeAvModule({uri: container}))
    paid_sessions: list[str] = []

    def start_paid_session() -> None:
        session = adapter.open(uri, context)
        paid_sessions.append("reserved")
        asyncio.run(session.aclose())

    with pytest.raises(MissingMediaTrackError, match="audio track"):
        start_paid_session()

    assert paid_sessions == []
    assert container.close_count == 1


def test_video_only_resolution_keeps_direct_spec003_source_path(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    media = tmp_path / "video.mp4"
    media.write_bytes(b"fixture")
    av_module = FakeAvModule({str(media): _fake_av_fixture()[2]})
    registry = SourceAdapterRegistry(
        [FileAdapter(), FfmpegFanoutAdapter(av_module=av_module)]
    )

    resolved = registry.resolve_source(
        str(media),
        session_id=context.session_id,
        session_dir=context.session_dir,
        timebase=context.timebase,
    )

    assert resolved.plan.adapter_id == "file"
    assert resolved.plan.video_uri == str(media.resolve())
    assert av_module.open_calls == []


def test_ffmpeg_demux_cleanup_on_success_source_failure_consumer_failure_and_cancel(
    context: SourceContext,
) -> None:
    async def success_case() -> tuple[list[Any], Path, int, int]:
        av_module, uri, container = _fake_av_fixture()
        session = FfmpegFanoutAdapter(av_module=av_module).open(uri, context)
        assert session.video is not None
        assert session.audio is not None
        [frame async for frame in session.video.frames()]
        [frame async for frame in session.audio.frames()]
        spool_dir = session._spool.spool_dir  # type: ignore[attr-defined]
        await session.aclose()
        await session.aclose()
        statuses = [status async for status in session.status]
        return statuses, spool_dir, container.close_count, session.join_count  # type: ignore[attr-defined]

    async def source_failure_case() -> tuple[list[Any], Path, int, int]:
        av_module, uri, container = _fake_av_fixture(fail_after_packets=1)
        session = FfmpegFanoutAdapter(av_module=av_module).open(uri, context)
        assert session.video is not None
        with pytest.raises(OSError, match="fake source failure"):
            [frame async for frame in session.video.frames()]
        spool_dir = session._spool.spool_dir  # type: ignore[attr-defined]
        await session.aclose()
        statuses = [status async for status in session.status]
        return statuses, spool_dir, container.close_count, session.join_count  # type: ignore[attr-defined]

    async def consumer_failure_case() -> tuple[list[Any], Path, int, int]:
        av_module, uri, container = _fake_av_fixture()
        session = FfmpegFanoutAdapter(av_module=av_module).open(uri, context)
        assert session.audio is not None
        audio_iter = session.audio.frames()
        await audio_iter.__anext__()
        with pytest.raises(RuntimeError, match="consumer failed"):
            await audio_iter.athrow(RuntimeError("consumer failed"))
        spool_dir = session._spool.spool_dir  # type: ignore[attr-defined]
        await session.aclose()
        statuses = [status async for status in session.status]
        return statuses, spool_dir, container.close_count, session.join_count  # type: ignore[attr-defined]

    async def cancel_case() -> tuple[list[Any], Path, int, int]:
        av_module, uri, container = _fake_av_fixture(video_count=100, audio_count=100)
        session = FfmpegFanoutAdapter(
            av_module=av_module,
            video_queue_frames=1,
        ).open(uri, context)
        spool_dir = session._spool.spool_dir  # type: ignore[attr-defined]
        await session.aclose()
        statuses = [status async for status in session.status]
        return statuses, spool_dir, container.close_count, session.join_count  # type: ignore[attr-defined]

    success_statuses, success_spool, success_closes, success_joins = asyncio.run(
        success_case()
    )
    source_statuses, source_spool, source_closes, source_joins = asyncio.run(
        source_failure_case()
    )
    consumer_statuses, consumer_spool, consumer_closes, consumer_joins = asyncio.run(
        consumer_failure_case()
    )
    cancel_statuses, cancel_spool, cancel_closes, cancel_joins = asyncio.run(
        cancel_case()
    )

    assert not success_spool.exists()
    assert success_closes == 1
    assert success_joins == 0
    assert any(
        status.event_type == "media.ended"
        and status.metadata["reason"] in {"file_eof", "source_eof"}
        for status in success_statuses
    )
    assert not source_spool.exists()
    assert source_closes == 1
    assert source_joins == 0
    assert any(
        status.event_type == "media.error"
        and status.metadata["reason"] == "source_error"
        for status in source_statuses
    )
    assert not consumer_spool.exists()
    assert consumer_closes == 1
    assert consumer_joins <= 1
    assert any(
        status.event_type == "media.error"
        and status.metadata["reason"] == "consumer_failure"
        for status in consumer_statuses
    )
    assert not cancel_spool.exists()
    assert cancel_closes == 1
    assert cancel_joins == 1
    assert any(
        status.event_type == "media.ended"
        and status.metadata["reason"] == "cancelled"
        for status in cancel_statuses
    )


def test_ffmpeg_demux_cancel_unblocks_ports_when_demux_thread_does_not_join(
    context: SourceContext,
) -> None:
    av_module, uri, container = _fake_av_fixture(
        video_count=0,
        audio_count=0,
        wait_for_close=True,
    )
    session = FfmpegFanoutAdapter(
        av_module=av_module,
        demux_join_timeout=0.05,
    ).open(uri, context)

    async def scenario() -> tuple[list[Any], Path, int, int]:
        assert session.video is not None
        assert session.audio is not None
        video_iter = session.video.frames()
        audio_iter = session.audio.frames()
        video_task = asyncio.create_task(video_iter.__anext__())
        audio_task = asyncio.create_task(audio_iter.__anext__())
        await asyncio.sleep(0.05)
        spool_dir = session._spool.spool_dir  # type: ignore[attr-defined]
        await session.aclose()
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(video_task, timeout=1)
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(audio_task, timeout=1)
        statuses = [status async for status in session.status]
        return statuses, spool_dir, container.close_count, session.join_count  # type: ignore[attr-defined]

    statuses, spool_dir, close_count, join_count = asyncio.run(scenario())

    assert close_count == 0
    assert join_count == 0
    assert spool_dir.exists()
    assert any(
        status.event_type == "media.error"
        and status.metadata["reason"] == "demux_thread_unjoined"
        for status in statuses
    )


def test_ffmpeg_demux_aclose_defers_spool_cleanup_until_audio_reader_finishes(
    context: SourceContext,
) -> None:
    av_module, uri, _container = _fake_av_fixture(video_count=0, audio_count=4)
    session = FfmpegFanoutAdapter(
        av_module=av_module,
        memory_audio_frames=0,
        max_spool_bytes=100_000,
    ).open(uri, context)

    async def scenario() -> tuple[Path, list[Any]]:
        assert session.audio is not None
        audio_iter = session.audio.frames()
        first = await audio_iter.__anext__()
        spool_dir = session._spool.spool_dir  # type: ignore[attr-defined]
        await session.aclose()
        assert spool_dir.exists()
        remaining = [frame async for frame in audio_iter]
        return spool_dir, [first, *remaining]

    spool_dir, frames = asyncio.run(scenario())

    assert [frame.sequence for frame in frames] == [0, 1, 2, 3]
    assert not spool_dir.exists()


def test_portable_image_block_is_thin_shared_vision_adapter_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class FakeRuntime:
        async def execute_capability(
            self, capability_id: str, inputs: dict[str, Any]
        ) -> dict[str, Any]:
            calls.append({"capability_id": capability_id, "inputs": dict(inputs)})
            assert Path(inputs["image_path"]).is_file()
            return {
                "status": "completed",
                "data": {"caption": "screen"},
                "events": [{"event_type": "vision.frame"}],
                "artifacts": [],
                "usage": {"actual_units": 1},
            }

    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=FakeRuntime())

    def write_fixture(
        _image: Any,
        directory: Path,
        index: int,
        *,
        bound_for_paid: bool,
    ) -> Path:
        assert bound_for_paid is True
        path = directory / f"frame-{index}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        return path

    monkeypatch.setattr(block, "_write_image", write_fixture)
    result = block.run(
        image=object(),
        output_dir=str(tmp_path),
    )
    assert result[0]["status"] == "completed"
    assert result[0]["events"][0]["event_type"] == "vision.frame"
    assert calls[0]["capability_id"] == "image.analysis"
    assert calls[0]["inputs"]["image_path"].endswith("frame-0.jpg")


def test_portable_image_block_rejects_batched_frames(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class FakeRuntime:
        async def execute_capability(
            self, capability_id: str, inputs: dict[str, Any]
        ) -> dict[str, Any]:
            calls.append({"capability_id": capability_id, "inputs": dict(inputs)})
            return {"status": "completed", "data": {}, "events": [], "artifacts": []}

    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=FakeRuntime())

    def write_fixture(
        image: Any,
        directory: Path,
        index: int,
        *,
        bound_for_paid: bool,
    ) -> Path:
        assert bound_for_paid is True
        path = directory / f"frame-{index}-{image}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"jpeg")
        return path

    monkeypatch.setattr(block, "_write_image", write_fixture)
    image_batch = (
        Batch.init(content=["one", "two"], indices=[(0,), (1,)])
        if hasattr(Batch, "init")
        else ["one", "two"]
    )
    with pytest.raises(ValueError, match="exactly one extracted frame"):
        block.run(
            image=image_batch,
            output_dir=str(tmp_path),
        )
    assert calls == []
