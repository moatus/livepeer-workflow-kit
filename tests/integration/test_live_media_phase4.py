from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping
import threading
import time

import pytest

from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.ingest import (
    AudioWindowPolicy,
    RoboflowVideoBinding,
    SourceContext,
    SyntheticAvAdapter,
)
from livepeer_roboflow_live_media import (
    LiveMediaWindowedApplication,
    execute_stock_workflow_with_runtime,
)

LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"


class _Runtime:
    def __init__(self, *, fail_on_call: int | None = None, delay_seconds: float = 0.0) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self.close_count = 0
        self.fail_on_call = fail_on_call
        self.delay_seconds = delay_seconds

    async def execute_capability(
        self,
        capability_id: str,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        assert capability_id == "audio.transcription"
        self.calls.append(deepcopy(dict(inputs)))
        path = Path(str(inputs["audio_path"]))
        assert path.is_file()
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_on_call is not None and len(self.calls) == self.fail_on_call:
            raise FiniteWorkflowError("provider_transport_failed", "failed")
        return {
            "status": "completed",
            "data": {
                "text": path.name,
                "chunks": [{"audio_path": str(path), "ordinal": len(self.calls)}],
            },
            "usage": {"calls": 1},
            "events": [],
            "provider_metadata": {"provider": "test"},
        }

    async def aclose(self) -> None:
        self.close_count += 1


class _FakeEngine:
    completions: list[int] = []

    def __init__(self, delay_by_window: Mapping[int, float] | None = None) -> None:
        self.delay_by_window = dict(delay_by_window or {})

    def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        path = Path(str(runtime_parameters["audio_path"]))
        sequence = int(path.stem.rsplit("-", 1)[1])
        assert path.is_file()
        time.sleep(self.delay_by_window.get(sequence, 0.0))
        self.completions.append(sequence)
        return [{"domain": {"sequence": sequence, "path": path.name}}]


def _context(tmp_path: Path) -> SourceContext:
    return SourceContext(
        session_id="phase4",
        session_dir=tmp_path,
        source_id="source-a",
        timebase={
            "kind": "media",
            "timeline_id": "timeline-phase4",
            "origin_utc": "2026-08-23T00:00:00Z",
        },
    )


def _audio_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "audio_path", "default_value": ""},
        ],
        "steps": [
            {
                "type": LIVEPEER_AUDIO,
                "name": "audio",
                "audio_path": "$inputs.audio_path",
                "chunk_size_seconds": 10,
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.audio.text"},
            {"type": "JsonField", "name": "chunks", "selector": "$steps.audio.chunks"},
            {"type": "JsonField", "name": "result", "selector": "$steps.audio.result"},
        ],
    }


def _native_video_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {"type": "WorkflowParameter", "name": "label", "default_value": "phase4"},
        ],
        "steps": [
            {
                "type": "roboflow_core/property_definition@v1",
                "name": "frame_number",
                "data": "$inputs.image",
                "operations": [
                    {"type": "ExtractFrameMetadata", "property_name": "frame_number"}
                ],
            },
            {
                "type": "roboflow_core/buffer@v1",
                "name": "history",
                "data": "$steps.frame_number.output",
                "length": 3,
                "pad": False,
            },
            {
                "type": "roboflow_core/property_definition@v1",
                "name": "history_len",
                "data": "$steps.history.output",
                "operations": [{"type": "SequenceLength"}],
            },
        ],
        "outputs": [
            {"type": "JsonField", "name": "label", "selector": "$inputs.label"},
            {
                "type": "JsonField",
                "name": "frame_number",
                "selector": "$steps.frame_number.output",
            },
            {
                "type": "JsonField",
                "name": "history_len",
                "selector": "$steps.history_len.output",
            },
        ],
    }


def _bounded_visual_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "label", "default_value": "snapshot"}
        ],
        "steps": [],
        "outputs": [
            {"type": "JsonField", "name": "label", "selector": "$inputs.label"}
        ],
    }


def test_window_results_are_emitted_by_source_time_without_mutating_payload(tmp_path: Path):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    runtime = _Runtime()
    _FakeEngine.completions = []

    app = LiveMediaWindowedApplication(
        run_id="phase4-order",
        runtime=runtime,
        temp_dir=tmp_path,
        engine_factory=lambda _workflow, _init: _FakeEngine({0: 0.04, 1: 0.02, 2: 0.0}),
    )

    result = asyncio.run(
        app.run_audio_windows(
            audio_port=session.audio,
            timeline=session.timeline,
            workflow=_audio_workflow(),
            policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
            max_concurrency=3,
        )
    )

    assert _FakeEngine.completions == [2, 1, 0]
    assert [(event.start_ns, event.end_ns) for event in result.events] == [
        (0, 80_000_000),
        (80_000_000, 160_000_000),
        (160_000_000, 200_000_000),
    ]
    assert [event.payload["outputs"][0]["domain"]["sequence"] for event in result.events] == [
        0,
        1,
        2,
    ]
    assert runtime.close_count == 1
    assert not list((tmp_path / "audio-windows").glob("*.wav"))
    asyncio.run(session.aclose())


def test_audio_windows_execute_through_stock_execution_engine_and_cleanup(tmp_path: Path):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    runtime = _Runtime()
    app = LiveMediaWindowedApplication(
        run_id="phase4-stock-audio",
        runtime=runtime,
        temp_dir=tmp_path,
    )

    result = asyncio.run(
        app.run_audio_windows(
            audio_port=session.audio,
            timeline=session.timeline,
            workflow=_audio_workflow(),
            policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
        )
    )

    assert len(result.events) == 3
    assert len(runtime.calls) == 3
    assert all(event.event_type == "audio.window.completed" for event in result.events)
    assert all(event.payload["outputs"][0]["text"].endswith(".wav") for event in result.events)
    for call in runtime.calls:
        assert not Path(str(call["audio_path"])).exists()
    assert runtime.close_count == 1
    asyncio.run(session.aclose())


def test_audio_consumer_runs_beside_stock_inference_pipeline_with_persistent_state(
    tmp_path: Path,
):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    assert session.video is not None
    runtime = _Runtime(delay_seconds=0.01)
    app = LiveMediaWindowedApplication(
        run_id="phase4-pipeline",
        runtime=runtime,
        temp_dir=tmp_path,
    )

    audio, predictions = asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            audio_workflow=_audio_workflow(),
            policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
            max_audio_concurrency=1,
            video_binding=RoboflowVideoBinding(producer_supported=True),
            min_video_predictions=3,
        )
    )

    assert len(audio.events) == 3
    assert len(runtime.calls) == 3
    assert runtime.close_count == 1
    assert len(predictions) >= 3
    assert [item["prediction"]["history_len"] for item in predictions[:3]] == [1, 2, 3]
    assert all(item["event_type"] == "visual.prediction" for item in predictions)
    asyncio.run(session.aclose())


def test_inference_pipeline_start_failure_closes_runtime_and_pipeline(tmp_path: Path):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    assert session.video is not None
    runtime = _Runtime()
    calls: list[str] = []

    class FailingStartPipeline:
        def start(self, *, use_main_thread: bool) -> None:
            calls.append(f"start:{use_main_thread}")
            raise RuntimeError("pipeline start failed")

        def terminate(self) -> None:
            calls.append("terminate")

        def join(self) -> None:
            calls.append("join")

    app = LiveMediaWindowedApplication(
        run_id="phase4-pipeline-start-fail",
        runtime=runtime,
        temp_dir=tmp_path,
    )

    with pytest.raises(FiniteWorkflowError):
        asyncio.run(
            app.run_beside_inference_pipeline(
                video_port=session.video,
                video_workflow=_native_video_workflow(),
                audio_port=session.audio,
                timeline=session.timeline,
                audio_workflow=_audio_workflow(),
                policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
                video_binding=RoboflowVideoBinding(producer_supported=True),
                pipeline_factory=lambda **_kwargs: FailingStartPipeline(),
            )
        )

    assert calls == ["start:False", "terminate", "join"]
    assert runtime.close_count == 1
    assert not list(tmp_path.rglob("*.wav"))
    asyncio.run(session.aclose())


def test_inference_pipeline_status_updates_project_media_discontinuity(tmp_path: Path):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    assert session.video is not None
    runtime = _Runtime()
    media_statuses: list[Any] = []
    captured_handlers: list[Any] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class StatusPipeline:
        def __init__(self, handlers: list[Any]) -> None:
            self.handlers = handlers

        def start(self, *, use_main_thread: bool) -> None:
            del use_main_thread
            for handler in self.handlers:
                handler(Update())

        def terminate(self) -> None:
            pass

        def join(self) -> None:
            pass

    def factory(**kwargs: Any) -> StatusPipeline:
        captured_handlers.extend(kwargs["status_update_handlers"])
        return StatusPipeline(kwargs["status_update_handlers"])

    app = LiveMediaWindowedApplication(
        run_id="phase4-pipeline-status",
        runtime=runtime,
        temp_dir=tmp_path,
    )

    asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            audio_workflow=_audio_workflow(),
            policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=factory,
            on_media_status=media_statuses.append,
        )
    )

    assert captured_handlers
    assert any(
        status.event_type == "media.discontinuity"
        and status.metadata["reason"] == "stock_source_error"
        for status in media_statuses
    )
    assert runtime.close_count == 1
    asyncio.run(session.aclose())


def test_pipeline_interruption_waits_for_audio_thread_before_runtime_close(
    tmp_path: Path,
):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    assert session.video is not None
    started = threading.Event()
    completed = threading.Event()
    close_observed_completion: list[bool] = []

    class Runtime(_Runtime):
        async def aclose(self) -> None:
            close_observed_completion.append(completed.is_set())
            await super().aclose()

    class SlowEngine:
        def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
            assert Path(str(runtime_parameters["audio_path"])).is_file()
            started.set()
            time.sleep(0.08)
            completed.set()
            return [{"ok": True}]

    class IdlePipeline:
        def __init__(self) -> None:
            self._terminated = threading.Event()
            self._thread: threading.Thread | None = None

        def start(self, *, use_main_thread: bool) -> None:
            del use_main_thread
            self._thread = threading.Thread(
                target=self._terminated.wait,
                name="phase4-idle-stock-video-host",
            )
            self._thread.start()

        def terminate(self) -> None:
            self._terminated.set()

        def join(self) -> None:
            if self._thread is not None:
                self._thread.join(timeout=1)

    runtime = Runtime()
    app = LiveMediaWindowedApplication(
        run_id="phase4-pipeline-interrupt",
        runtime=runtime,
        temp_dir=tmp_path,
        engine_factory=lambda _workflow, _init: SlowEngine(),
    )

    async def scenario() -> None:
        task = asyncio.create_task(
            app.run_beside_inference_pipeline(
                video_port=session.video,
                video_workflow=_native_video_workflow(),
                audio_port=session.audio,
                timeline=session.timeline,
                audio_workflow=_audio_workflow(),
                policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
                video_binding=RoboflowVideoBinding(producer_supported=True),
                pipeline_factory=lambda **_kwargs: IdlePipeline(),
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 20)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())

    assert close_observed_completion == [True]
    assert runtime.close_count == 1
    assert not list(tmp_path.rglob("*.wav"))
    asyncio.run(session.aclose())


def test_same_consumer_runs_beside_one_bounded_visual_execution(tmp_path: Path):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    runtime = _Runtime()
    app = LiveMediaWindowedApplication(
        run_id="phase4-visual",
        runtime=runtime,
        temp_dir=tmp_path,
    )

    result = asyncio.run(
        app.run_beside_bounded_visual(
            visual_workflow=_bounded_visual_workflow(),
            visual_inputs={"label": "one-frame"},
            visual_timing={
                "source_id": "source-a",
                "start_ns": 80_000_000,
                "end_ns": 120_000_000,
                "discontinuity_id": 0,
            },
            audio_port=session.audio,
            timeline=session.timeline,
            audio_workflow=_audio_workflow(),
            policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
        )
    )

    assert result.visual_outputs == [{"label": "one-frame"}]
    assert result.visual_event.event_type == "visual.prediction"
    assert len(result.audio.events) == 3
    assert len(runtime.calls) == 3
    assert runtime.close_count == 1
    asyncio.run(session.aclose())


def test_bounded_visual_interruption_waits_for_stock_engine_before_runtime_close(
    tmp_path: Path,
):
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.audio is not None
    started = threading.Event()
    completed = threading.Event()
    close_observed_completion: list[bool] = []

    class Runtime(_Runtime):
        async def aclose(self) -> None:
            close_observed_completion.append(completed.is_set())
            await super().aclose()

    class SlowVisualEngine:
        def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
            del runtime_parameters
            started.set()
            time.sleep(0.08)
            completed.set()
            return [{"ok": True}]

    runtime = Runtime()
    app = LiveMediaWindowedApplication(
        run_id="phase4-visual-interrupt",
        runtime=runtime,
        temp_dir=tmp_path,
        engine_factory=lambda _workflow, _init: SlowVisualEngine(),
    )

    async def scenario() -> None:
        task = asyncio.create_task(
            app.run_beside_bounded_visual(
                visual_workflow=_bounded_visual_workflow(),
                visual_inputs={"label": "one-frame"},
                visual_timing={
                    "source_id": "source-a",
                    "start_ns": 80_000_000,
                    "end_ns": 120_000_000,
                    "discontinuity_id": 0,
                },
                audio_port=session.audio,
                timeline=session.timeline,
                audio_workflow=_audio_workflow(),
                policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
            )
        )
        assert await asyncio.to_thread(started.wait, 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert close_observed_completion == [True]
    assert runtime.close_count == 1
    assert not list(tmp_path.rglob("*.wav"))
    asyncio.run(session.aclose())


def test_temporary_windows_and_runtime_close_on_workflow_failure_and_interruption(
    tmp_path: Path,
):
    adapter = SyntheticAvAdapter()

    failing_session = adapter.open("synthetic-av://aligned", _context(tmp_path / "fail"))
    assert failing_session.audio is not None
    failing_runtime = _Runtime()
    failing_app = LiveMediaWindowedApplication(
        run_id="phase4-fail",
        runtime=failing_runtime,
        temp_dir=tmp_path / "fail",
        engine_factory=lambda _workflow, _init: _FailingEngine(),
    )

    with pytest.raises(FiniteWorkflowError):
        asyncio.run(
            failing_app.run_audio_windows(
                audio_port=failing_session.audio,
                timeline=failing_session.timeline,
                workflow=_audio_workflow(),
                policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
            )
        )
    assert failing_runtime.close_count == 1
    assert not list((tmp_path / "fail").rglob("*.wav"))
    asyncio.run(failing_session.aclose())

    interrupted_session = adapter.open(
        "synthetic-av://aligned",
        _context(tmp_path / "interrupt"),
    )
    assert interrupted_session.audio is not None
    interrupted_runtime = _Runtime()
    interrupted_app = LiveMediaWindowedApplication(
        run_id="phase4-interrupt",
        runtime=interrupted_runtime,
        temp_dir=tmp_path / "interrupt",
        engine_factory=lambda _workflow, _init: _SlowEngine(),
    )

    async def interrupt() -> None:
        task = asyncio.create_task(
            interrupted_app.run_audio_windows(
                audio_port=interrupted_session.audio,
                timeline=interrupted_session.timeline,
                workflow=_audio_workflow(),
                policy=AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0),
            )
        )
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(interrupt())
    assert interrupted_runtime.close_count == 1
    assert not list((tmp_path / "interrupt").rglob("*.wav"))
    asyncio.run(interrupted_session.aclose())


def test_execute_stock_workflow_with_runtime_uses_public_init_parameter_mapping(
    tmp_path: Path,
):
    captured: dict[str, Any] = {}
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFFplaceholder")

    class Engine:
        def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
            captured["runtime_parameters"] = dict(runtime_parameters)
            return [{"ok": True}]

    outputs = execute_stock_workflow_with_runtime(
        _audio_workflow(),
        runtime=object(),
        inputs={"audio_path": str(audio)},
        engine_factory=lambda _workflow, init_parameters: _capture_engine(
            captured,
            init_parameters,
            Engine(),
        ),
    )

    assert outputs == [{"ok": True}]
    assert captured["runtime_parameters"] == {"audio_path": str(audio)}
    assert any("livepeer_runtime" in key for key in captured["init_parameters"])


def test_live_media_stock_workflow_outputs_are_redacted(tmp_path: Path):
    captured: dict[str, Any] = {}
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"RIFFplaceholder")

    class Engine:
        def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
            captured["runtime_parameters"] = dict(runtime_parameters)
            return [
                {
                    "api_key": "secret-value",
                    "message": "Authorization: Bearer abc.def",
                }
            ]

    outputs = execute_stock_workflow_with_runtime(
        _audio_workflow(),
        runtime=object(),
        inputs={"audio_path": str(audio)},
        engine_factory=lambda _workflow, _init: Engine(),
    )

    assert outputs == [
        {
            "api_key": "[REDACTED]",
            "message": "Authorization: [REDACTED] [REDACTED]",
        }
    ]


class _FailingEngine:
    def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        del runtime_parameters
        raise FiniteWorkflowError("provider_transport_failed", "failed")


class _SlowEngine:
    def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        assert Path(str(runtime_parameters["audio_path"])).is_file()
        time.sleep(0.2)
        return [{"ok": True}]


def _capture_engine(
    captured: dict[str, Any],
    init_parameters: Mapping[str, Any],
    engine: Any,
) -> Any:
    captured["init_parameters"] = dict(init_parameters)
    return engine
