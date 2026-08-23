from __future__ import annotations

import io
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest

from livepeer_roboflow.ingest import (
    BrowserAdapter,
    CommandAdapter,
    DeviceAdapter,
    FileAdapter,
    FfmpegFanoutAdapter,
    HlsAdapter,
    HttpAdapter,
    MediaMtxAdapter,
    MicrophoneAdapter,
    ObsAdapter,
    ResolvedSource,
    RtmpPullAdapter,
    RtspAdapter,
    ScreenAdapter,
    SourceAdapterRegistry,
    SourceContext,
    SourcePlan,
    SourceResolutionError,
    TemplateValidationError,
    default_registry,
    load_template_adapter,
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


def test_single_upstream_ffmpeg_fanout_normalizes_source_plan(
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
    assert plan.audio_tap is None
    assert "pts_side_channel" not in plan.metadata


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
