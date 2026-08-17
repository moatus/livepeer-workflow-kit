from __future__ import annotations

import io
import json
import multiprocessing
import os
import signal
import shutil
import struct
import subprocess
import sys
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from livepeer_roboflow.ingest import (
    BrowserAdapter,
    AudioTap,
    AVInferencePipelineRunner,
    CommandAdapter,
    DeviceAdapter,
    FileAdapter,
    FfmpegFanoutAdapter,
    HlsAdapter,
    HttpAdapter,
    InferencePipelineWorkflowRunner,
    MediaMtxAdapter,
    MediaPtsTracker,
    MicrophoneAdapter,
    ObsAdapter,
    ResolvedSource,
    RtmpPullAdapter,
    RuntimeAudioTranscriptionRunner,
    RtspAdapter,
    ScreenAdapter,
    SourceAdapterRegistry,
    SourceContext,
    SourceResolutionError,
    SourcePlan,
    TemplateValidationError,
    default_registry,
    load_template_adapter,
    validate_template_definition,
)
from livepeer_roboflow.session_runtime.timebase import MediaTimebase, SharedAVTimebase
from livepeer_roboflow.session_runtime.normalize import normalize_result
from livepeer_roboflow.ingest.audio import _validated_bounded_transcription
from roboflow_livepeer_blocks.image_blocks import (
    Batch,
    LivepeerImageScreenUnderstandingV1,
)
from roboflow_livepeer_blocks.nemo_client import NemoDiarizedTranscriptionClient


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


def _stubborn_bounded_process(
    connection: Any,
    runner_url: str,
    request: dict[str, Any],
) -> None:
    """Simulate a synchronous HTTP client whose close does not unblock it."""

    del connection, runner_url
    audio_path = Path(request["audio_path"])
    started_path = audio_path.with_suffix(".started")
    close_path = audio_path.with_suffix(".close-called")
    started_path.write_text("started\n", encoding="utf-8")

    def _close_without_unblocking(*_: Any) -> None:
        close_path.write_text("close did not unblock\n", encoding="utf-8")

    signal.signal(signal.SIGTERM, _close_without_unblocking)
    while True:
        time.sleep(0.05)


def _blocking_bounded_process(
    connection: Any,
    runner_url: str,
    request: dict[str, Any],
) -> None:
    """Simulate a request that exits normally when the process is terminated."""

    del connection, runner_url
    Path(request["audio_path"]).with_suffix(".started").write_text(
        "started\n",
        encoding="utf-8",
    )
    while True:
        time.sleep(0.05)


def _real_conformer_bounded_result() -> dict[str, Any]:
    return {
        "status": "success",
        "api_endpoint": "/v1/audio/transcriptions",
        "actual_units": 1,
        "mode": "local-direct",
        "text": "real bounded transcript",
        "segments": [
            {
                "start": 0.0,
                "end": 0.1,
                "text": "real bounded transcript",
                "speaker": "speaker_0",
            }
        ],
        "words": [
            {
                "start": 0.0,
                "end": 0.1,
                "word": "real",
                "speaker": "speaker_0",
            }
        ],
        "models": {"asr": "stt_en_conformer_ctc_large"},
    }


class _StaticVerboseResponse:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body
        self.status_code = 200
        self.headers = {"X-Livepeer-Work-Units": "1"}
        self.text = json.dumps(body)

    def json(self) -> dict[str, Any]:
        return self._body


class _StaticNemoHttpClient:
    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body
        self.calls = 0

    def post(self, *_: Any, **__: Any) -> _StaticVerboseResponse:
        self.calls += 1
        return _StaticVerboseResponse(self.body)


def _verbose_conformer_body(
    text: str,
    *,
    status: str = "success",
) -> dict[str, Any]:
    return {
        "status": status,
        "task": "transcribe",
        "language": "english",
        "duration": 0.1,
        "text": text,
        "transcription_id": "dtx_test",
        "capability": "openai:audio-transcriptions",
        "mode": "local-direct",
        "models": {"asr": "stt_en_conformer_ctc_large"},
        "usage": {"work_units": 1},
        "speaker_labeled_text": text,
        "diarization": {
            "speaker_count": 1,
            "speakers": [{"id": "speaker_0", "talk_seconds": 0.1}],
            "segments": [
                {
                    "speaker": "speaker_0",
                    "start": 0.0,
                    "end": 0.1,
                    "text": text,
                }
            ],
            "words": [
                {
                    "speaker": "speaker_0",
                    "start": 0.0,
                    "end": 0.1,
                    "word": text.split()[0],
                }
            ],
        },
        "artifacts": {},
    }


@pytest.fixture
def context(tmp_path: Path) -> SourceContext:
    mapping = MediaTimebase(
        session_started_at="2026-07-19T12:00:00.000Z",
        media_time_zero_wallclock="2026-07-19T12:00:01.000Z",
    )
    return SourceContext("sess_ingest", tmp_path, mapping.as_dict())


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

    device = DeviceAdapter()
    assert device.matches("0")
    assert device.preflight("device://2").ok
    assert device.start("device://2", context).video_uri == 2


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


def test_single_upstream_ffmpeg_fanout_exposes_runtime_audio_reader(
    context: SourceContext,
) -> None:
    factory = ProcessFactory()
    adapter = FfmpegFanoutAdapter(
        process_factory=factory,
        binary_resolver=lambda _: "/usr/bin/ffmpeg",
    )
    upstream = "rtmp://upstream.test/live/key"
    uri = f"fanout://local?source={quote(upstream, safe='')}"
    plan = adapter.start(uri, context)
    argv = factory.processes[0].argv
    assert argv.count("-i") == 1
    assert argv[argv.index("-i") + 1] == upstream
    assert plan.metadata["upstream_open_count"] == 1
    assert plan.metadata["finite_source"] is False
    assert plan.video_uri != upstream
    assert adapter.open_audio_tap().read() == b"pcm"


def test_shared_pts_timebase_sync_fixture_stays_within_drift_budget() -> None:
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "av-sync-markers.json").read_text(
            encoding="utf-8"
        )
    )
    clock = SharedAVTimebase(
        MediaTimebase("2026-07-19T12:00:00.000Z")
    )
    drifts = [
        clock.marker_drift_seconds(
            audio_pts_seconds=marker["audio_pts_seconds"],
            video_pts_seconds=marker["video_pts_seconds"],
        )
        for marker in fixture["markers"]
    ]
    assert max(drifts) <= fixture["max_allowed_drift_seconds"]
    assert clock.observe("video", 1.0) == 1.0
    assert clock.observe("audio", 1.008) == pytest.approx(1.008)
    assert clock.snapshot()["clock_source"] == "shared_upstream_pts"


def test_pts_side_channel_preserves_track_offset_and_normalizes_common_origin() -> None:
    tracker = MediaPtsTracker(
        io.BytesIO(
            b"[Parsed_ashowinfo_2 @ x] n:0 pts:100820 pts_time:100.82 "
            b"nb_samples:1024\n"
            b"[Parsed_showinfo_1 @ x] n: 0 pts:100000 pts_time:100.0 duration:40\n"
        )
    )
    assert tracker.video_pts(0) == 0.0
    assert tracker.audio_pts(0) == pytest.approx(0.82)
    assert tracker.snapshot()["origin_input_pts_seconds"] == 100.0


def test_pts_side_channel_parses_coalesced_audio_and_video_records() -> None:
    tracker = MediaPtsTracker(
        io.BytesIO(
            b"[Parsed_ashowinfo_2 @ x] n:0 pts:0 pts_time:0 nb_samples:1024 "
            b"[Parsed_showinfo_1 @ x] n: 0 pts:0 pts_time:0 duration:40 "
            b"[Parsed_ashowinfo_2 @ x] n:1 pts:1024 pts_time:0.064 "
            b"nb_samples:1024\n"
        )
    )
    assert tracker.audio_pts(1_500) == pytest.approx(1_500 / 16_000)
    assert tracker.video_pts(0) == 0.0
    assert tracker.snapshot()["audio_span_count"] == 2
    assert tracker.snapshot()["audio_sample_count"] == 2_048


def test_pts_side_channel_does_not_join_interleaved_incomplete_records() -> None:
    tracker = MediaPtsTracker(
        io.BytesIO(
            b"[Parsed_ashowinfo_2 @ x] n:0 pts:0 pts_time:0 "
            b"[Parsed_showinfo_1 @ x] n: 0 pts:0 pts_time:0 duration:40 "
            b"[Parsed_ashowinfo_2 @ x] n:1 pts:1024 pts_time:0.064 "
            b"nb_samples:1024\n"
        )
    )
    assert tracker.video_pts(0) == 0.0
    assert tracker.audio_pts(1_500) == pytest.approx(1_500 / 16_000)
    assert tracker.snapshot()["audio_span_count"] == 1
    assert tracker.snapshot()["audio_sample_count"] == 2_048


def test_pts_side_channel_missing_log_record_does_not_shift_later_pcm_offsets() -> None:
    tracker = MediaPtsTracker(
        io.BytesIO(
            b"[Parsed_ashowinfo_3 @ x] n:0 pts:0 pts_time:0 nb_samples:1024 "
            b"[Parsed_showinfo_1 @ x] n: 0 pts:0 pts_time:0 duration:40 "
            # FFmpeg stderr can lose/coalesce a log record under concurrent filters.
            # n:1 is deliberately absent; n:2 must still map to PCM sample 2048.
            b"[Parsed_ashowinfo_3 @ x] n:2 pts:2048 pts_time:0.128 "
            b"nb_samples:1024\n"
        )
    )
    assert tracker.audio_pts(1_500) == pytest.approx(1_500 / 16_000)
    assert tracker.audio_pts(2_500) == pytest.approx(2_500 / 16_000)
    assert tracker.snapshot()["audio_span_count"] == 2
    assert tracker.snapshot()["audio_sample_count"] == 3_072


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is required")
def test_real_ffmpeg_fanout_preserves_generated_av_sync(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    """Demux one generated input and measure its real flash/tone marker drift."""

    source = tmp_path / "synchronized-source.mp4"
    video_capture = tmp_path / "fanout-video.ts"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            (
                "color=c=black:s=160x120:r=25:d=3,"
                "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:"
                "enable='between(t,1,1.12)'"
            ),
            "-f",
            "lavfi",
            "-i",
            (
                "aevalsrc=if(between(t\\,1\\,1.12)\\,"
                "0.8*sin(2*PI*1000*t)\\,0):s=16000:d=3"
            ),
            "-shortest",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(source),
        ],
        check=True,
    )

    adapter = FfmpegFanoutAdapter()
    plan = adapter.start(
        f"fanout://local?source={quote(str(source), safe='')}",
        context,
    )
    consumer: subprocess.Popen[bytes] | None = None
    try:
        # ffmpeg creates the TCP listener asynchronously. Retry only connection-refused
        # consumers; every attempt still consumes the fanout's single local branch.
        for _ in range(30):
            consumer = subprocess.Popen(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(plan.video_uri),
                    "-map",
                    "0:v:0",
                    "-c",
                    "copy",
                    str(video_capture),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )
            time.sleep(0.08)
            if consumer.poll() is None:
                break
            time.sleep(0.05)
        assert consumer is not None and consumer.poll() is None

        pcm_reader = adapter.open_audio_tap()
        pcm = pcm_reader.read()
        consumer.wait(timeout=10)
        assert consumer.returncode == 0
    finally:
        if consumer is not None and consumer.poll() is None:
            consumer.terminate()
            consumer.wait(timeout=3)
        adapter.stop()

    assert plan.metadata["upstream_open_count"] == 1
    assert plan.metadata["finite_source"] is True
    argv = plan.metadata["argv"]
    assert argv.count("-i") == 1
    assert video_capture.is_file()
    assert pcm

    metadata = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(video_capture),
            "-vf",
            "signalstats,metadata=print:file=-",
            "-an",
            "-f",
            "null",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    video_marker: float | None = None
    video_marker_frame: int | None = None
    current_pts: float | None = None
    current_frame: int | None = None
    for line in metadata.splitlines():
        if line.startswith("frame:"):
            current_frame = int(line.split()[0].split(":", 1)[1])
            current_pts = float(line.split("pts_time:", 1)[1])
        elif line.startswith("lavfi.signalstats.YAVG="):
            if float(line.split("=", 1)[1]) > 200:
                video_marker = current_pts
                video_marker_frame = current_frame
                break
    assert video_marker is not None and video_marker_frame is not None

    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    audio_sample = next(
        index for index, value in enumerate(samples) if abs(value) > 4_000
    )
    # The product interface derives both values from ffmpeg filter PTS. PCM byte zero
    # is never treated as an upstream timestamp.
    audio_marker = pcm_reader.pts_for_sample(audio_sample)
    video_marker_pts = adapter.media_pts_tracker.video_pts(video_marker_frame)
    assert audio_marker is not None and video_marker_pts is not None
    drift = abs(audio_marker - video_marker_pts)
    # AAC and ffmpeg's 16 kHz ashowinfo path are quantized in 1,024-sample
    # spans (64 ms).  The product gate's explicit bound is 100 ms.
    assert drift <= 0.1


def test_normalization_merges_video_frames_and_runtime_audio_result() -> None:
    session = type("Session", (), {"session_id": "sess_merge"})()
    normalized = normalize_result(
        session,
        [
            {
                "visual_events": [
                    {"event_type": "meeting.visual.context", "payload": {"text": "one"}}
                ]
            },
            {
                "visual_events": [
                    {"event_type": "meeting.visual.context", "payload": {"text": "two"}}
                ]
            },
            {
                "transcript_events": [
                    {
                        "event_type": "meeting.transcript.segment",
                        "session_id": "foreign",
                        "payload": {"text": "hello"},
                    }
                ],
                "transcript_text_path": "/tmp/transcript.txt",
            },
        ],
    )
    assert len(normalized["events"]) == 3
    assert {event["session_id"] for event in normalized["events"]} == {"sess_merge"}
    assert normalized["artifacts"][0]["result_field"] == "transcript_text_path"


def test_inference_pipeline_runner_uses_stock_constructor_contract() -> None:
    calls: dict[str, Any] = {}

    class FakePipeline:
        def start(self, use_main_thread: bool) -> None:
            calls["use_main_thread"] = use_main_thread
            calls["kwargs"]["on_prediction"]({"frame": "ok"}, object())

        def join(self) -> None:
            calls["joined"] = True

        def terminate(self) -> None:
            calls["terminated"] = True

    def factory(**kwargs: Any) -> FakePipeline:
        calls["kwargs"] = kwargs
        return FakePipeline()

    workflow = json.loads(
        (Path(__file__).parents[1] / "workflow-packs/meeting-memory/workflow.json").read_text()
    )
    runner = InferencePipelineWorkflowRunner(
        video_reference="/tmp/synthetic.mp4",
        pipeline_factory=factory,
    )
    result = runner(
        workflow,
        {
            "session_id": "sess",
            "provider": "endpoint",
            "source": "ignored",
            "vision_backend": "remote",
            "florence2_runner_url": "http://vision.local:18081",
            "vision_livepeer_capability": "florence-2",
            "vision_livepeer_offering": "florence-2-large",
            "capability_bindings": {"vision": {"url": "https://runner.invalid"}},
        },
    )
    assert result == [{"frame": "ok"}]
    assert calls["kwargs"]["video_reference"] == "/tmp/synthetic.mp4"
    assert calls["kwargs"]["workflow_specification"] == workflow
    assert calls["kwargs"]["image_input_name"] == "image"
    assert calls["kwargs"]["workflows_parameters"] == {
        "session_id": "sess",
        "provider": "endpoint",
    }
    expected_init_parameters = {
        "vision_backend": "remote",
        "florence2_runner_url": "http://vision.local:18081",
        "vision_capability": "florence-2",
        "vision_offering": "florence-2-large",
    }
    assert calls["kwargs"]["workflow_init_parameters"] == {
        **expected_init_parameters,
        **{
            f"roboflow_livepeer_blocks.{key}": value
            for key, value in expected_init_parameters.items()
        },
    }
    assert calls["use_main_thread"] is True
    assert calls["joined"] is True


def test_finite_fanout_pipeline_disables_stock_stream_reconnection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, Any] = {}

    @dataclass(frozen=True)
    class FakeSourceProperties:
        is_file: bool = False
        is_reconnectable: bool | None = None

    class FakeProducer:
        def discover_source_properties(self) -> FakeSourceProperties:
            return FakeSourceProperties()

        def isOpened(self) -> bool:
            return True

    def open_producer(video_reference: str) -> FakeProducer:
        calls["opened_reference"] = video_reference
        return FakeProducer()

    monkeypatch.setattr(
        "livepeer_roboflow.ingest.pipeline._open_stock_video_producer",
        open_producer,
    )

    class FakePipeline:
        def __init__(self, kwargs: dict[str, Any]) -> None:
            self.kwargs = kwargs

        def start(self, use_main_thread: bool) -> None:
            assert use_main_thread is True
            # The producer must open only when stock InferencePipeline starts,
            # after the workflow engine has finished initialising.
            reference = self.kwargs["video_reference"]
            assert callable(reference)
            assert "opened_reference" not in calls
            producer = reference()
            properties = producer.discover_source_properties()
            assert properties.is_file is False
            assert properties.is_reconnectable is False
            self.kwargs["on_prediction"]({"frame": "ok"}, object())

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            return None

    def factory(**kwargs: Any) -> FakePipeline:
        calls["factory_reference"] = kwargs["video_reference"]
        return FakePipeline(kwargs)

    workflow = json.loads(
        (Path(__file__).parents[1] / "workflow-packs/meeting-memory/workflow.json").read_text()
    )
    runner = InferencePipelineWorkflowRunner(
        video_reference="tcp://127.0.0.1:43210",
        pipeline_factory=factory,
        finite_source=True,
    )

    assert runner(workflow, {}) == [{"frame": "ok"}]
    assert callable(calls["factory_reference"])
    assert calls["opened_reference"] == "tcp://127.0.0.1:43210"


def test_stock_pipeline_factory_configures_livepeer_plugin(monkeypatch: Any) -> None:
    monkeypatch.delenv("WORKFLOWS_PLUGIN_ONLY_CORE", raising=False)
    monkeypatch.delenv("WORKFLOWS_PLUGINS", raising=False)

    class FakeInferencePipeline:
        @staticmethod
        def init_with_workflow(**kwargs: Any) -> dict[str, Any]:
            return kwargs

    fake_module = type("FakeInferenceModule", (), {"InferencePipeline": FakeInferencePipeline})
    monkeypatch.setitem(sys.modules, "inference", fake_module)

    result = InferencePipelineWorkflowRunner._stock_factory(marker="ok")

    assert result == {"marker": "ok"}
    assert os.environ["WORKFLOWS_PLUGIN_ONLY_CORE"] == "true"
    assert os.environ["WORKFLOWS_PLUGINS"] == "roboflow_livepeer_blocks"


def test_inference_pipeline_error_status_fails_runner() -> None:
    class Severity:
        name = "ERROR"

    class Update:
        severity = Severity()
        event_type = "INFERENCE_ERROR"
        payload = {"error_message": "frame failed"}

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self.status_handler = status_handler

        def start(self, use_main_thread: bool) -> None:
            del use_main_thread
            self.status_handler(Update())

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            return None

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["status_update_handlers"][0])

    workflow = json.loads(
        (Path(__file__).parents[1] / "workflow-packs/meeting-memory/workflow.json").read_text()
    )
    runner = InferencePipelineWorkflowRunner(
        video_reference="/tmp/synthetic.mp4", pipeline_factory=factory
    )
    with pytest.raises(RuntimeError, match="frame failed"):
        runner(workflow, {})


def test_av_runner_waits_for_finite_bounded_audio_after_fast_video_completion(
    context: SourceContext,
) -> None:
    lifecycle: list[str] = []
    opens = {"count": 0}

    class Adapter:
        def open_audio_tap(self) -> io.BytesIO:
            opens["count"] += 1
            lifecycle.append("audio.open")
            return io.BytesIO(b"\x00\x00" * 1600)

        def stop(self) -> None:
            lifecycle.append("source.stop")

    resolved = ResolvedSource(
        Adapter(),  # type: ignore[arg-type]
        SourcePlan(
            "finite-fixture",
            2,
            "fixture://finite",
            "udp://127.0.0.1:1",
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
            metadata={"finite_source": True, "upstream_open_count": 1},
        ),
    )

    class FastVideo:
        def __call__(self, workflow: Any, params: dict[str, Any]) -> dict[str, Any]:
            del workflow, params
            lifecycle.append("video.done")
            return {"frame": 1}

        def cancel(self, reason: str = "") -> None:
            lifecycle.append(f"video.cancel:{reason}")

    class DelayedBoundedAudio:
        def __call__(
            self,
            source: ResolvedSource,
            *,
            runtime_parameters: dict[str, Any],
            shared_timebase: SharedAVTimebase,
        ) -> dict[str, Any]:
            del runtime_parameters, shared_timebase
            assert source.open_audio_tap().read()
            assert "source.stop" not in lifecycle
            lifecycle.append("audio.eof")
            time.sleep(0.08)
            assert "source.stop" not in lifecycle
            lifecycle.append("audio.http.done")
            return {"text": "bounded"}

        def cancel(self, reason: str = "") -> None:
            lifecycle.append(f"audio.cancel:{reason}")

    runner = AVInferencePipelineRunner(
        video_runner=FastVideo(),  # type: ignore[arg-type]
        resolved_source=resolved,
        audio_runner=DelayedBoundedAudio(),
        timebase=MediaTimebase("2026-07-19T12:00:00.000Z"),
        cancellation_grace_seconds=0.01,
    )
    started_at = time.monotonic()
    result = runner(
        {},
        {
            "provider": "runner",
            "audio_transcription_mode": "bounded_http_at_eof",
        },
    )

    assert time.monotonic() - started_at >= 0.07
    assert opens["count"] == 1
    assert result[-1] == {"text": "bounded"}
    assert lifecycle.index("video.done") < lifecycle.index("audio.http.done")
    assert lifecycle.index("audio.http.done") < lifecycle.index("source.stop")


def test_av_runner_cancellation_stops_finite_bounded_audio_and_source(
    context: SourceContext,
    tmp_path: Path,
) -> None:
    video_cancelled: list[str] = []
    stop_count = {"value": 0}

    class Adapter:
        def open_audio_tap(self) -> io.BytesIO:
            return io.BytesIO(b"\x00\x00" * 1600)

        def stop(self) -> None:
            stop_count["value"] += 1

    resolved = ResolvedSource(
        Adapter(),  # type: ignore[arg-type]
        SourcePlan(
            "finite-fixture",
            2,
            "fixture://finite",
            "udp://127.0.0.1:1",
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
            metadata={"finite_source": True, "upstream_open_count": 1},
        ),
    )

    class FastVideo:
        def __call__(self, workflow: Any, params: dict[str, Any]) -> dict[str, Any]:
            del workflow, params
            return {"frame": 1}

        def cancel(self, reason: str = "") -> None:
            video_cancelled.append(reason)

    audio_runner = RuntimeAudioTranscriptionRunner(
        bounded_process_target=_blocking_bounded_process,
        bounded_shutdown_grace_seconds=0.1,
    )
    runner = AVInferencePipelineRunner(
        video_runner=FastVideo(),  # type: ignore[arg-type]
        resolved_source=resolved,
        audio_runner=audio_runner,
        timebase=MediaTimebase("2026-07-19T12:00:00.000Z"),
        cancellation_grace_seconds=0.1,
    )
    failures: list[BaseException] = []

    def execute() -> None:
        try:
            runner(
                {},
                {
                    "provider": "runner",
                    "audio_transcription_mode": "bounded_http_at_eof",
                    "audio_runner_url": "http://runner.test",
                    "session_id": "sess_cancel",
                    "output_dir": str(tmp_path),
                },
            )
        except BaseException as error:  # noqa: BLE001 - thread handoff assertion
            failures.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    started_path = tmp_path / "runtime-audio" / "finite-source-pcm.started"
    deadline = time.monotonic() + 2.0
    while not started_path.is_file() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert started_path.is_file()
    runner.cancel("budget expired")
    worker.join(timeout=1.0)

    assert not worker.is_alive()
    assert failures and "cancelled" in str(failures[0])
    assert video_cancelled == ["budget expired"]
    assert stop_count["value"] >= 1


def test_av_runner_cancellation_kills_stubborn_bounded_http_process(
    context: SourceContext,
    tmp_path: Path,
) -> None:
    video_cancelled: list[str] = []
    stop_count = {"value": 0}

    class Adapter:
        def open_audio_tap(self) -> io.BytesIO:
            return io.BytesIO(b"\x00\x00" * 1600)

        def stop(self) -> None:
            stop_count["value"] += 1

    resolved = ResolvedSource(
        Adapter(),  # type: ignore[arg-type]
        SourcePlan(
            "finite-fixture",
            2,
            "fixture://finite",
            "udp://127.0.0.1:1",
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
            metadata={"finite_source": True, "upstream_open_count": 1},
        ),
    )

    class FastVideo:
        def __call__(self, workflow: Any, params: dict[str, Any]) -> dict[str, Any]:
            del workflow, params
            return {"frame": 1}

        def cancel(self, reason: str = "") -> None:
            video_cancelled.append(reason)

    audio_runner = RuntimeAudioTranscriptionRunner(
        bounded_process_target=_stubborn_bounded_process,
        bounded_shutdown_grace_seconds=0.05,
    )
    runner = AVInferencePipelineRunner(
        video_runner=FastVideo(),  # type: ignore[arg-type]
        resolved_source=resolved,
        audio_runner=audio_runner,
        timebase=MediaTimebase("2026-07-19T12:00:00.000Z"),
        cancellation_grace_seconds=0.5,
    )
    failures: list[BaseException] = []

    def execute() -> None:
        try:
            runner(
                {},
                {
                    "provider": "runner",
                    "audio_transcription_mode": "bounded_http_at_eof",
                    "audio_runner_url": "http://runner.test",
                    "audio_bounded_request_timeout_seconds": 60,
                    "session_id": "sess_stubborn_cancel",
                    "output_dir": str(tmp_path),
                },
            )
        except BaseException as error:  # noqa: BLE001 - thread handoff assertion
            failures.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    started_path = (
        tmp_path / "runtime-audio" / "finite-source-pcm.started"
    )
    deadline = time.monotonic() + 2.0
    while not started_path.is_file() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert started_path.is_file()

    cancelled_at = time.monotonic()
    runner.cancel("budget expired")
    worker.join(timeout=2.0)

    assert not worker.is_alive()
    assert time.monotonic() - cancelled_at < 2.0
    assert failures and "cancelled" in str(failures[0])
    assert (
        tmp_path / "runtime-audio" / "finite-source-pcm.close-called"
    ).is_file()
    assert video_cancelled == ["budget expired"]
    assert stop_count["value"] >= 1
    assert all(
        child.name != "livepeer-bounded-audio-http"
        for child in multiprocessing.active_children()
    )


def test_runtime_audio_reader_streams_pcm_and_writes_transcript_artifacts(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    class FakeTransport:
        def __init__(self) -> None:
            self.events: list[dict[str, Any]] = []
            self.frames: list[bytes] = []

        def __enter__(self) -> "FakeTransport":
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def send_audio_frame(self, frame: bytes, source_event: dict[str, Any]) -> list[dict[str, Any]]:
            self.frames.append(frame)
            event = {
                "event_type": "transcript.segment",
                "session_id": "foreign",
                "text": "hello",
                **source_event,
            }
            self.events.append(event)
            return [event]

        def finish(self) -> list[dict[str, Any]]:
            event = {"event_type": "transcript.session.finished", "status": "closed"}
            self.events.append(event)
            return [event]

    transport = FakeTransport()

    class FakeClient:
        def connect_session(self, **kwargs: Any) -> FakeTransport:
            assert kwargs["sample_rate"] == 16_000
            return transport

    class AudioAdapter:
        adapter_id = "audio-fixture"
        tier = 2

        def requirements(self) -> Any:
            return None

        def matches(self, uri: str) -> bool:
            return True

        def preflight(self, uri: str, context: Any = None) -> Any:
            return None

        def start(self, uri: str, context: Any) -> Any:
            return None

        def open_audio_tap(self) -> io.BytesIO:
            return io.BytesIO(b"\x00\x00" * 2560)

        def stop(self) -> None:
            return None

    plan = SourcePlan(
        "audio-fixture",
        2,
        "fixture://audio",
        "udp://127.0.0.1:1",
        AudioTap("process://fixture/stdout", "pipe"),
        context.timebase,
    )
    resolved = ResolvedSource(AudioAdapter(), plan)
    runner = RuntimeAudioTranscriptionRunner(client_factory=lambda _: FakeClient())
    result = runner(
        resolved,
        runtime_parameters={
            "session_id": "sess_runtime_audio",
            "output_dir": str(tmp_path),
            "audio_runner_url": "http://runner.test",
            "livepeer_api_key": "test-key",
        },
        shared_timebase=SharedAVTimebase(
            MediaTimebase("2026-07-19T12:00:00.000Z")
        ),
    )
    assert transport.frames
    assert result["text"] == "hello hello"
    assert Path(result["transcript_events_jsonl_path"]).is_file()
    assert Path(result["transcript_text_path"]).read_text().strip() == "hello hello"
    assert result["timebase"]["clock_source"] == "shared_upstream_pts"
    assert all(event["session_id"] == "sess_runtime_audio" for event in result["events"])
    assert result["provider"] == "endpoint"
    assert result["provider_metadata"]["transport"] == "injected"


def test_explicit_endpoint_audio_without_key_never_uses_direct_runner_websocket(
    tmp_path: Path,
    context: SourceContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", raising=False)
    opens = {"count": 0}

    class AudioAdapter:
        def open_audio_tap(self) -> io.BytesIO:
            opens["count"] += 1
            return io.BytesIO(b"\x00\x00" * 1600)

        def stop(self) -> None:
            return None

    resolved = ResolvedSource(
        AudioAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://audio",
            None,
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
        ),
    )
    with pytest.raises(
        RuntimeError,
        match="direct runner WebSocket fallback is forbidden",
    ):
        RuntimeAudioTranscriptionRunner(
            client_factory=lambda _: (_ for _ in ()).throw(
                AssertionError("endpoint must not construct a direct runner client")
            )
        )(
            resolved,
            runtime_parameters={
                "session_id": "sess_endpoint_no_key",
                "output_dir": str(tmp_path),
                "provider": "endpoint",
                "audio_runner_url": "http://runner.test",
            },
            shared_timebase=SharedAVTimebase(
                MediaTimebase("2026-07-19T12:00:00.000Z")
            ),
        )
    assert opens["count"] == 0


def _run_verbose_body_through_bounded_runtime(
    body: dict[str, Any],
    *,
    tmp_path: Path,
    context: SourceContext,
) -> dict[str, Any]:
    class AudioAdapter:
        def open_audio_tap(self) -> io.BytesIO:
            return io.BytesIO(b"\x00\x00" * 1600)

        def stop(self) -> None:
            return None

    resolved = ResolvedSource(
        AudioAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://audio",
            None,
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
            metadata={"finite_source": True},
        ),
    )

    def client_factory(_: str) -> NemoDiarizedTranscriptionClient:
        return NemoDiarizedTranscriptionClient(
            base_url="http://runner.test",
            http_client=_StaticNemoHttpClient(body),
        )

    return RuntimeAudioTranscriptionRunner(
        bounded_client_factory=client_factory,
    )(
        resolved,
        runtime_parameters={
            "session_id": "sess_verbose_body",
            "output_dir": str(tmp_path),
            "provider": "runner",
            "audio_runner_url": "http://runner.test",
            "audio_transcription_mode": "bounded_http_at_eof",
        },
        shared_timebase=SharedAVTimebase(
            MediaTimebase("2026-07-19T12:00:00.000Z")
        ),
    )


@pytest.mark.parametrize("body_status", ["failed", "error"])
def test_2xx_failed_verbose_body_reaches_runtime_validator_and_fails(
    tmp_path: Path,
    context: SourceContext,
    body_status: str,
) -> None:
    with pytest.raises(RuntimeError, match="did not report success"):
        _run_verbose_body_through_bounded_runtime(
            _verbose_conformer_body("real transcript", status=body_status),
            tmp_path=tmp_path,
            context=context,
        )


@pytest.mark.parametrize(
    "placeholder_text",
    [
        "placeholder transcription",
        "placeholder output",
        "mock ASR output",
        "fake ASR text",
        "mock transcription",
        "synthetic output text",
        "synthetic response",
        "this is placeholder",
        "This is a placeholder transcription.",
        "test synthetic ASR output",
        "faketranscript",
        "mockoutput",
        "placeholdertext",
        "syntheticresponse",
    ],
)
def test_placeholder_variants_fail_through_client_normalizer_and_runtime(
    tmp_path: Path,
    context: SourceContext,
    placeholder_text: str,
) -> None:
    with pytest.raises(RuntimeError, match="placeholder transcript text"):
        _run_verbose_body_through_bounded_runtime(
            _verbose_conformer_body(placeholder_text),
            tmp_path=tmp_path,
            context=context,
        )


@pytest.mark.parametrize(
    "real_text",
    [
        "We reviewed the ASR output during the meeting.",
        "The transcription label was removed before launch.",
        "Generated voices can produce useful accessibility transcripts.",
    ],
)
@pytest.mark.parametrize("body_status", ["success", "completed"])
def test_placeholder_filter_preserves_plausible_real_speech_end_to_end(
    tmp_path: Path,
    context: SourceContext,
    real_text: str,
    body_status: str,
) -> None:
    result = _run_verbose_body_through_bounded_runtime(
        _verbose_conformer_body(real_text, status=body_status),
        tmp_path=tmp_path,
        context=context,
    )

    normalized = normalize_result(
        type("Session", (), {"session_id": "sess_verbose_body"})(),
        result,
    )
    assert result["text"] == real_text
    assert result["models"]["asr"] == "stt_en_conformer_ctc_large"
    assert len(normalized["events"]) == 1
    assert normalized["events"][0]["payload"]["text"] == real_text
    assert normalized["search_documents"][0]["text"] == real_text


@pytest.mark.parametrize(
    "nested",
    [
        {"x_livepeer": {"status": "failed"}},
        {"x_livepeer": {"lifecycle": {"status": "error"}}},
        {"lifecycle": {"status": "failed"}},
        {"livepeer": {"execution": {"status": "error"}}},
    ],
)
def test_top_success_nested_failure_reaches_runtime_and_fails(
    tmp_path: Path,
    context: SourceContext,
    nested: dict[str, Any],
) -> None:
    body = _verbose_conformer_body("genuine meeting transcript", status="success")
    body.update(nested)

    with pytest.raises(RuntimeError, match="did not report success"):
        _run_verbose_body_through_bounded_runtime(
            body,
            tmp_path=tmp_path,
            context=context,
        )


def test_finite_runner_audio_materializes_pcm_once_then_calls_bounded_endpoint(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    pcm = b"\x01\x00" * 1600
    opens = {"count": 0}
    call_log = tmp_path / "bounded-call.log"

    class AudioAdapter:
        def open_audio_tap(self) -> io.BytesIO:
            opens["count"] += 1
            return io.BytesIO(pcm)

        def stop(self) -> None:
            return None

    class BoundedClient:
        def openai_transcribe_audio_file(self, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["response_format"] == "verbose_json"
            assert kwargs["include_artifacts"] is False
            with call_log.open("a", encoding="utf-8") as handle:
                handle.write("request\n")
            with wave.open(kwargs["audio_path"], "rb") as source:
                assert source.getnchannels() == 1
                assert source.getsampwidth() == 2
                assert source.getframerate() == 16_000
                assert source.readframes(source.getnframes()) == pcm
            return {
                "status": "success",
                "api_endpoint": "/v1/audio/transcriptions",
                "actual_units": 1,
                "mode": "local-direct",
                "text": "real bounded transcript",
                "segments": [
                    {
                        "start": 0.0,
                        "end": 0.1,
                        "text": "real bounded transcript",
                        "speaker": "speaker_0",
                    }
                ],
                "words": [
                    {"start": 0.0, "end": 0.1, "word": "real", "speaker": "speaker_0"}
                ],
                "models": {"asr": "stt_en_conformer_ctc_large"},
            }

        def close(self) -> None:
            return None

    resolved = ResolvedSource(
        AudioAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://audio",
            "udp://127.0.0.1:1",
            AudioTap(
                "process://fixture/stdout",
                "pipe",
                start_media_seconds=2.5,
            ),
            context.timebase,
            metadata={"finite_source": True, "upstream_open_count": 1},
        ),
    )
    runner = RuntimeAudioTranscriptionRunner(
        client_factory=lambda _: (_ for _ in ()).throw(
            AssertionError("finite runner mode must not open the streaming client")
        ),
        bounded_client_factory=lambda _: BoundedClient(),
    )
    result = runner(
        resolved,
        runtime_parameters={
            "session_id": "sess_bounded_audio",
            "output_dir": str(tmp_path),
            "provider": "runner",
            "audio_runner_url": "http://runner.test",
            "audio_transcription_mode": "bounded_http_at_eof",
            "audio_max_total_units": 2,
        },
        shared_timebase=SharedAVTimebase(
            MediaTimebase("2026-07-19T12:00:00.000Z")
        ),
    )

    assert opens["count"] == 1
    assert call_log.read_text(encoding="utf-8").splitlines() == ["request"]
    assert result["text"] == "real bounded transcript"
    assert result["provider"] == "runner"
    assert result["execution_mode"] == "self_hosted"
    assert result["payment_handling"] == "none"
    assert result["testing_tier"] == "T1"
    assert result["t2_eligible"] is False
    assert result["recorded"] is False
    assert result["provider_metadata"]["transport"] == "bounded_http_at_eof"
    assert result["provider_metadata"]["source_materialization_count"] == 1
    assert result["usage"]["actual_units"] == 1
    assert result["usage"]["payment_metadata_present"] is False
    assert result["usage"]["cost_usd"] == 0.0
    assert result["events"][0]["authority"] == "nemo_bounded_asr"
    assert result["events"][0]["is_final"] is True
    assert result["events"][0]["asr_model"] == "stt_en_conformer_ctc_large"
    assert result["events"][0]["media_start_seconds"] == 2.5
    assert result["events"][0]["media_end_seconds"] == 2.6
    assert result["events"][0]["payload"]["text"] == "real bounded transcript"
    assert result["models"]["asr"] == "stt_en_conformer_ctc_large"
    assert result["words"] == [
        {
            "start": 0.0,
            "end": 0.1,
            "word": "real",
            "speaker": "speaker_0",
        }
    ]
    assert result["timebase"]["latest_media_seconds"]["audio"] == 2.6

    normalized = normalize_result(
        type("Session", (), {"session_id": "sess_bounded_audio"})(),
        result,
    )
    assert len(normalized["events"]) == 1
    assert len(normalized["search_documents"]) == 1
    assert normalized["events"][0]["media_start_seconds"] == 2.5
    assert normalized["events"][0]["media_end_seconds"] == 2.6
    assert normalized["events"][0]["payload"]["text"] == "real bounded transcript"
    assert normalized["search_documents"][0]["text"] == "real bounded transcript"
    assert normalized["search_documents"][0]["media_start_seconds"] == 2.5
    assert normalized["search_documents"][0]["media_end_seconds"] == 2.6


@pytest.mark.parametrize(
    "overrides,error",
    [
        (
            {
                "text": "fake streaming transcript 1",
                "segments": [
                    {
                        "start": 0.0,
                        "end": 0.1,
                        "text": "fake streaming transcript 1",
                    }
                ],
            },
            "placeholder transcript text",
        ),
        (
            {"mode": "fake", "models": {"asr": "fake-asr"}},
            "fake/mock model identity",
        ),
    ],
)
def test_finite_runner_audio_rejects_placeholder_or_fake_identity(
    tmp_path: Path,
    context: SourceContext,
    overrides: dict[str, Any],
    error: str,
) -> None:
    class AudioAdapter:
        def open_audio_tap(self) -> io.BytesIO:
            return io.BytesIO(b"\x00\x00" * 1600)

        def stop(self) -> None:
            return None

    class BoundedClient:
        def openai_transcribe_audio_file(self, **kwargs: Any) -> dict[str, Any]:
            del kwargs
            result = {
                "status": "success",
                "api_endpoint": "/v1/audio/transcriptions",
                "actual_units": 1,
                "mode": "local-direct",
                "text": "real transcript",
                "segments": [{"start": 0.0, "end": 0.1, "text": "real transcript"}],
                "words": [{"start": 0.0, "end": 0.1, "word": "real"}],
                "models": {"asr": "stt_en_conformer_ctc_large"},
            }
            result.update(overrides)
            return result

        def close(self) -> None:
            return None

    resolved = ResolvedSource(
        AudioAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://audio",
            None,
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
            metadata={"finite_source": True},
        ),
    )
    with pytest.raises(RuntimeError, match=error):
        RuntimeAudioTranscriptionRunner(
            bounded_client_factory=lambda _: BoundedClient()
        )(
            resolved,
            runtime_parameters={
                "session_id": "sess_fake_audio",
                "output_dir": str(tmp_path),
                "provider": "runner",
                "audio_runner_url": "http://runner.test",
                "audio_transcription_mode": "bounded_http_at_eof",
            },
            shared_timebase=SharedAVTimebase(
                MediaTimebase("2026-07-19T12:00:00.000Z")
            ),
        )


@pytest.mark.parametrize(
    "case,error",
    [
        ("failed_status", "did not report success"),
        ("generic_placeholder", "placeholder transcript text"),
        ("compact_fake_model", "fake/mock model identity"),
        ("missing_segments", "no explicit timed segments"),
        ("empty_segments", "no explicit timed segments"),
        ("segment_missing_start", "omitted explicit start"),
        ("segment_missing_end", "omitted explicit end"),
        ("segment_nonnumeric_start", "nonnumeric start"),
        ("segment_nan_start", "non-finite start"),
        ("segment_infinite_end", "non-finite end"),
        ("missing_models", "omitted ASR model identity"),
        ("missing_asr_model", "omitted ASR model identity"),
        ("empty_asr_model", "omitted ASR model identity"),
        ("missing_words", "no explicit timed words"),
        ("word_missing_start", "omitted explicit start"),
        ("word_missing_end", "omitted explicit end"),
        ("word_nonnumeric_start", "nonnumeric start"),
        ("word_nan_start", "non-finite start"),
        ("word_infinite_end", "non-finite end"),
        ("word_outside_audio", "outside the audio"),
    ],
)
def test_bounded_runner_response_validation_fails_closed(
    case: str,
    error: str,
) -> None:
    result = _real_conformer_bounded_result()
    if case == "failed_status":
        result["status"] = "failed"
    elif case == "generic_placeholder":
        result["text"] = "placeholder transcript pending"
    elif case == "compact_fake_model":
        result["models"]["asr"] = "fakemodel"
    elif case == "missing_segments":
        result.pop("segments")
    elif case == "empty_segments":
        result["segments"] = []
    elif case == "segment_missing_start":
        result["segments"][0].pop("start")
    elif case == "segment_missing_end":
        result["segments"][0].pop("end")
    elif case == "segment_nonnumeric_start":
        result["segments"][0]["start"] = "0.0"
    elif case == "segment_nan_start":
        result["segments"][0]["start"] = float("nan")
    elif case == "segment_infinite_end":
        result["segments"][0]["end"] = float("inf")
    elif case == "missing_models":
        result.pop("models")
    elif case == "missing_asr_model":
        result["models"].pop("asr")
    elif case == "empty_asr_model":
        result["models"]["asr"] = " "
    elif case == "missing_words":
        result.pop("words")
    elif case == "word_missing_start":
        result["words"][0].pop("start")
    elif case == "word_missing_end":
        result["words"][0].pop("end")
    elif case == "word_nonnumeric_start":
        result["words"][0]["start"] = "0.0"
    elif case == "word_nan_start":
        result["words"][0]["start"] = float("nan")
    elif case == "word_infinite_end":
        result["words"][0]["end"] = float("inf")
    elif case == "word_outside_audio":
        result["words"][0]["end"] = 0.2

    with pytest.raises(RuntimeError, match=error):
        _validated_bounded_transcription(result, duration_seconds=0.1)


def test_runner_audio_bounded_mode_rejects_live_source_before_opening_tap(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    class AudioAdapter:
        def open_audio_tap(self) -> io.BytesIO:
            raise AssertionError("live source must fail before the tap is opened")

        def stop(self) -> None:
            return None

    resolved = ResolvedSource(
        AudioAdapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://live",
            None,
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
            metadata={"finite_source": False},
        ),
    )
    with pytest.raises(RuntimeError, match="requires a finite source"):
        RuntimeAudioTranscriptionRunner()(
            resolved,
            runtime_parameters={
                "session_id": "sess_live_audio",
                "output_dir": str(tmp_path),
                "provider": "runner",
                "audio_runner_url": "http://runner.test",
                "audio_transcription_mode": "bounded_http_at_eof",
            },
            shared_timebase=SharedAVTimebase(
                MediaTimebase("2026-07-19T12:00:00.000Z")
            ),
        )


def test_runtime_audio_uses_budgeted_loc_stream_when_endpoint_key_is_present(
    tmp_path: Path,
    context: SourceContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Transport:
        def __init__(self) -> None:
            self.events = [
                {
                    "event_type": "payment.session.opened",
                    "billing_session_id": "billing-1",
                }
            ]

        def __enter__(self) -> "Transport":
            return self

        def __exit__(self, *_: Any) -> None:
            return None

        def send_audio_frame(
            self, frame: bytes, source_event: dict[str, Any]
        ) -> list[dict[str, Any]]:
            del frame, source_event
            event = {"event_type": "transcript.segment", "text": "network"}
            self.events.append(event)
            return [event]

        def finish(self) -> list[dict[str, Any]]:
            event = {
                "event_type": "payment.session.closed",
                "actual_units": 1,
            }
            self.events.append(event)
            return [event]

    transport = Transport()

    class Client:
        def connect_session(self, **kwargs: Any) -> Transport:
            assert kwargs["sample_rate"] == 16_000
            return transport

    class Adapter:
        def open_audio_tap(self) -> io.BytesIO:
            return io.BytesIO(b"\x00\x00" * 1280)

        def stop(self) -> None:
            return None

    resolved = ResolvedSource(
        Adapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://audio",
            "udp://127.0.0.1:1",
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
        ),
    )
    seen: dict[str, Any] = {}

    def loc_client(
        runtime_parameters: dict[str, Any], api_key: str
    ) -> Client:
        seen.update(runtime_parameters)
        seen["api_key"] = api_key
        return Client()

    monkeypatch.setattr(RuntimeAudioTranscriptionRunner, "_loc_client", staticmethod(loc_client))
    result = RuntimeAudioTranscriptionRunner()(
        resolved,
        runtime_parameters={
            "session_id": "sess_loc_audio",
            "output_dir": str(tmp_path),
            "provider": "endpoint",
            "livepeer_api_key": "test-key",
            "duration_seconds": 1,
            "audio_max_total_units": 2,
        },
        shared_timebase=SharedAVTimebase(
            MediaTimebase("2026-07-19T12:00:00.000Z")
        ),
    )
    assert seen["api_key"] == "test-key"
    assert result["provider_metadata"]["transport"] == "loc_ws_realtime"
    assert result["usage"]["actual_units"] == 1
    assert result["usage"]["payment_metadata_present"] is True
    assert result["usage"]["budget"]["max_total_units"] == 2


def test_runtime_audio_gateway_provider_never_falls_back_to_endpoint(
    tmp_path: Path,
    context: SourceContext,
) -> None:
    class Adapter:
        def open_audio_tap(self) -> io.BytesIO:
            raise AssertionError("gateway failure must occur before opening audio")

        def stop(self) -> None:
            return None

    resolved = ResolvedSource(
        Adapter(),  # type: ignore[arg-type]
        SourcePlan(
            "audio-fixture",
            2,
            "fixture://audio",
            "udp://127.0.0.1:1",
            AudioTap("process://fixture/stdout", "pipe"),
            context.timebase,
        ),
    )
    with pytest.raises(RuntimeError, match="endpoint fallback is forbidden"):
        RuntimeAudioTranscriptionRunner()(
            resolved,
            runtime_parameters={
                "session_id": "sess_gateway_audio",
                "output_dir": str(tmp_path),
                "provider": "gateway_sdk",
            },
            shared_timebase=SharedAVTimebase(
                MediaTimebase("2026-07-19T12:00:00.000Z")
            ),
        )


def test_portable_image_block_is_thin_shared_vision_adapter_wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class FakeVisionAdapter:
        def call(self, input: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            calls.append({"input": input, **kwargs})
            assert Path(input["image_path"]).is_file()
            return {
                "status": "completed",
                "data": {"caption": "screen"},
                "events": [{"event_type": "vision.frame"}],
                "artifacts": [],
                "usage": {"actual_units": 1},
            }

    block = LivepeerImageScreenUnderstandingV1(
        capability_adapter=FakeVisionAdapter()  # type: ignore[arg-type]
    )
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
        session_id="sess_image",
        output_dir=str(tmp_path),
        provider="gateway_sdk",
    )
    assert result[0]["status"] == "completed"
    assert result[0]["events"][0]["event_type"] == "vision.frame"
    assert calls[0]["session"] == {"session_id": "sess_image"}
    assert calls[0]["provider"] == "gateway_sdk"


def test_portable_image_block_unpacks_roboflow_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class FakeVisionAdapter:
        def call(self, input: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            calls.append({"input": input, **kwargs})
            return {"status": "completed", "data": {}, "events": [], "artifacts": []}

    block = LivepeerImageScreenUnderstandingV1(
        capability_adapter=FakeVisionAdapter()  # type: ignore[arg-type]
    )

    def write_fixture(
        image: Any,
        directory: Path,
        index: int,
        *,
        bound_for_paid: bool,
    ) -> Path:
        assert bound_for_paid is False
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
    result = block.run(
        image=image_batch,
        output_dir=str(tmp_path),
        vision_backend="remote",
    )

    assert len(result) == 2
    assert len(calls) == 2
    assert calls[0]["input"]["image_path"].endswith("frame-0-one.jpg")
    assert calls[1]["input"]["image_path"].endswith("frame-1-two.jpg")
