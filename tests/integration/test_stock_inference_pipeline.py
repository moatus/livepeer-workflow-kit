"""Stock ``InferencePipeline`` host coverage."""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import ast
import hashlib
import inspect
import json
import os
from pathlib import Path
from fractions import Fraction
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Mapping
from typing import get_args
import zipfile

import pytest

from livepeer_roboflow import cli
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_pipeline as workflow_pipeline_module
from livepeer_roboflow.agent_step import agent_run_context
from livepeer_roboflow.block_catalog import (
    describe_installed_block,
    livepeer_runtime_init_parameters,
)
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.goldens import build_golden_workflow
from livepeer_roboflow.inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from livepeer_roboflow.ingest import (
    FfmpegFanoutAdapter,
    RoboflowVideoBinding,
    SourceContext,
    TimedVideoFrame,
)
from livepeer_roboflow.workflow_pipeline import run_workflow_pipeline
from roboflow_livepeer_blocks import load_blocks
from roboflow_livepeer_blocks.image_blocks import LivepeerImageScreenUnderstandingV1
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
LIVEPEER_AUDIO_ASR = "roboflow_livepeer_blocks/livepeer_audio_asr@v1"
LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_AUDIO_STEM = "roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1"
LIVEPEER_AUDIO_TTS = "roboflow_livepeer_blocks/livepeer_text_to_speech@v1"
LIVEPEER_GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
LIVEPEER_IMAGE_BACKGROUND = (
    "roboflow_livepeer_blocks/livepeer_image_background_removal@v1"
)
LIVEPEER_IMAGE = "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
LIVEPEER_IMAGE_UPSCALE = "roboflow_livepeer_blocks/livepeer_image_upscale@v1"
LIVEPEER_LOCAL_MEDIA_TRIM = "roboflow_livepeer_blocks/livepeer_local_media_trim@v1"
LIVEPEER_TEXT_TO_IMAGE = "roboflow_livepeer_blocks/livepeer_text_to_image@v1"

PIPELINE_INPUT_MATRIX = {
    LIVEPEER_AUDIO_ASR: "bounded_media_path",
    LIVEPEER_AUDIO_STEM: "bounded_media_path",
    LIVEPEER_AUDIO: "bounded_media_path",
    LIVEPEER_GATEWAY_CALL: "constant_workflow_parameter",
    LIVEPEER_IMAGE_BACKGROUND: "bounded_media_path",
    LIVEPEER_IMAGE: "per_frame_image",
    LIVEPEER_IMAGE_UPSCALE: "bounded_media_path",
    LIVEPEER_LOCAL_MEDIA_TRIM: "bounded_media_path",
    LIVEPEER_TEXT_TO_IMAGE: "constant_workflow_parameter",
    LIVEPEER_AUDIO_TTS: "constant_workflow_parameter",
    LIVEPEER_TEXT: "constant_workflow_parameter",
}
EXPECTED_BOUNDED_MEDIA_FIELDS = {
    LIVEPEER_AUDIO_ASR: ["audio_base64", "audio_path", "audio_url"],
    LIVEPEER_AUDIO_STEM: ["audio_base64", "audio_path", "audio_url"],
    LIVEPEER_AUDIO: ["audio_path"],
    LIVEPEER_IMAGE_BACKGROUND: ["image_base64", "image_path", "image_url"],
    LIVEPEER_IMAGE_UPSCALE: ["image_base64", "image_path", "image_url"],
    LIVEPEER_LOCAL_MEDIA_TRIM: ["media_path"],
}


def _chat_completion(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-pipeline-test",
        "object": "chat.completion",
        "created": 1,
        "model": payload["model"],
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _native_pipeline_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {
                "type": "WorkflowParameter",
                "name": "label",
                "default_value": "default-label",
            },
        ],
        "steps": [
            {
                "type": "roboflow_core/property_definition@v1",
                "name": "frame_number",
                "data": "$inputs.image",
                "operations": [
                    {
                        "type": "ExtractFrameMetadata",
                        "property_name": "frame_number",
                    }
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
            {
                "type": "JsonField",
                "name": "label",
                "selector": "$inputs.label",
            },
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


def _mixed_pipeline_workflow() -> dict[str, Any]:
    workflow = _native_pipeline_workflow()
    workflow["steps"].append(
        {
            "type": LIVEPEER_TEXT,
            "name": "completion",
            "prompt": "$inputs.label",
            "max_tokens": 1,
            "temperature": 0.0,
        }
    )
    workflow["outputs"].append(
        {
            "type": "JsonField",
            "name": "completion",
            "selector": "$steps.completion.text",
        }
    )
    return workflow


class PipelineTextClient:
    application = "test/openai-compatible"
    request_model = application

    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self.close_count = 0

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        self.calls.append(
            {
                "payload": dict(payload),
                "timeout_seconds": timeout_seconds,
            }
        )
        prompt = payload["messages"][0]["content"]
        return _chat_completion(payload, f"completion:{prompt}")

    async def aclose(self) -> None:
        self.close_count += 1


class SlowPipelineTextClient(PipelineTextClient):
    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        await asyncio.sleep(0.05)
        return await super().complete_chat(payload, timeout_seconds=timeout_seconds)


class LoopBoundAuthorizingTextClient(PipelineTextClient):
    def __init__(self) -> None:
        super().__init__()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.loop_lock = threading.Lock()
        self.limits: Any = None
        self.in_flight = 0
        self.max_in_flight = 0

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        loop = asyncio.get_running_loop()
        with self.loop_lock:
            if self.loop is None:
                self.loop = loop
            elif self.loop is not loop:
                raise RuntimeError("shared text client used from multiple event loops")
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.limits is not None:
                self.limits.authorize(1)
            await asyncio.sleep(0.05)
            return await super().complete_chat(
                payload,
                timeout_seconds=timeout_seconds,
            )
        finally:
            with self.loop_lock:
                self.in_flight -= 1


class PipelineImageClient:
    application = "test/image-analysis"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.close_count = 0

    async def analyze_image(
        self,
        *,
        image_path: str,
        meeting_context_prompt: str = "",
        tasks: tuple[str, ...] = ("<CAPTION>",),
        timeout_seconds: float,
        capability: str = "",
        offering: str = "",
        max_total_units: int | None = None,
    ) -> Mapping[str, Any]:
        del meeting_context_prompt, tasks, timeout_seconds, capability, offering
        path = Path(image_path)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.calls.append(
            {
                "image_path": str(path),
                "digest": digest,
                "exists_during_call": path.is_file(),
                "max_total_units": max_total_units,
            }
        )
        return {
            "status": "completed",
            "data": {
                "caption": f"caption:{digest[:12]}",
                "actual_units": 1,
            },
            "usage": {"images": 1, "digest": digest},
            "events": [{"event_type": "vision.frame", "digest": digest}],
        }

    async def aclose(self) -> None:
        self.close_count += 1


class CloseCountingRuntime:
    def __init__(self, *, fail_code: str | None = None) -> None:
        self.fail_code = fail_code
        self.calls = 0
        self.cancel_count = 0
        self.close_count = 0

    async def execute_capability(
        self, capability_id: str, inputs: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        del capability_id, inputs
        self.calls += 1
        if self.fail_code is not None:
            raise FiniteWorkflowError(
                self.fail_code,
                "fake Livepeer provider failed",
            )
        return {
            "status": "completed",
            "data": {"text": "ok"},
            "usage": {},
            "events": [],
            "provider_metadata": {"provider": "endpoint"},
        }

    def cancel(self) -> None:
        self.cancel_count += 1

    async def aclose(self) -> None:
        self.close_count += 1


@pytest.fixture()
def finite_video_source(tmp_path: Path) -> Path:
    cv2 = pytest.importorskip("cv2", reason="stock pipeline integration uses video fixtures")
    np = pytest.importorskip("numpy", reason="stock pipeline integration builds video frames")
    path = tmp_path / "three-frames.avi"
    writer = cv2.VideoWriter(
        str(path),
        cv2.VideoWriter_fourcc(*"MJPG"),
        4.0,
        (16, 16),
    )
    if not writer.isOpened():
        pytest.fail("OpenCV could not create the finite video fixture")
    try:
        for index in range(3):
            frame = np.full((16, 16, 3), index * 64, dtype=np.uint8)
            frame[:, index : index + 2, :] = 255 - index
            writer.write(frame)
    finally:
        writer.release()
    assert path.is_file()
    return path


class _TypedBindingVideoPort:
    source_id = "camera-a"
    timeline_id = "timeline-a"
    timestamp_quality = "source_pts"
    roboflow_reference = None

    def __init__(self, frames: list[TimedVideoFrame]) -> None:
        self._frames = tuple(frames)
        self.roboflow_reference = self.frames
        self.source_properties = {
            "total_frames": len(frames),
            "is_file": True,
            "is_reconnectable": False,
            "fps": 25.0,
        }

    @property
    def timestamp_mapper(self) -> Any:
        class Mapper:
            def frame_timing(self, _frame_id: int) -> None:
                return None

            def map_frame_id(self, _frame_id: int) -> None:
                return None

        return Mapper()

    async def frames(self) -> Any:
        for frame in self._frames:
            yield frame


class _RestartingBindingVideoPort:
    source_id = "camera-a"
    timeline_id = "timeline-a"
    timestamp_quality = "source_pts"
    roboflow_reference = None

    def __init__(self, batches: list[list[TimedVideoFrame | BaseException]]) -> None:
        self._batches = batches
        self._calls = 0
        self.roboflow_reference = self.frames
        self.source_properties = {
            "width": 16,
            "height": 16,
            "total_frames": 0,
            "is_file": False,
            "fps": 25.0,
            "is_reconnectable": True,
            "timestamp_created": None,
        }

    @property
    def timestamp_mapper(self) -> Any:
        class Mapper:
            def frame_timing(self, _frame_id: int) -> None:
                return None

            def map_frame_id(self, _frame_id: int) -> None:
                return None

        return Mapper()

    async def frames(self) -> Any:
        if self._calls >= len(self._batches):
            return
        batch = self._batches[self._calls]
        self._calls += 1
        for item in batch:
            if isinstance(item, BaseException):
                raise item
            yield item


def _typed_binding_frame(sequence: int, *, start_ns: int, end_ns: int) -> TimedVideoFrame:
    pixels = _numpy_frame(sequence + 1)
    return TimedVideoFrame(
        source_id="camera-a",
        sequence=sequence,
        start_ns=start_ns,
        end_ns=end_ns,
        discontinuity_id=0,
        width=int(pixels.shape[1]),
        height=int(pixels.shape[0]),
        pixel_format="rgb24",
        data=pixels.tobytes(),
        original_pts=start_ns,
        original_time_base=Fraction(1, 1_000_000_000),
    )


def test_native_pipeline_processes_three_frames_and_reaches_eof(
    finite_video_source: Path,
) -> None:
    predictions: list[dict[str, Any]] = []
    statuses: list[Any] = []

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        input_entries=('label="phase-1"',),
        max_fps=30,
        on_prediction=lambda prediction, _frame: predictions.append(deepcopy(prediction)),
        status_update_handlers=(statuses.append,),
    )

    assert result.contains_livepeer_blocks is False
    assert result.inputs == {"label": "phase-1"}
    assert result.prediction_count == 3
    assert predictions == [
        {"label": "phase-1", "frame_number": 1, "history_len": 1},
        {"label": "phase-1", "frame_number": 2, "history_len": 2},
        {"label": "phase-1", "frame_number": 3, "history_len": 3},
    ]
    assert "VIDEO_CONSUMPTION_FINISHED" in {_status_event_name(item) for item in statuses}
    assert any(_status_payload_state(item) == "ENDED" for item in statuses)


def test_pinned_stock_pipeline_accepts_roboflow_video_binding_producer() -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference import InferencePipeline

    frames = [
        _typed_binding_frame(0, start_ns=0, end_ns=40_000_000),
        _typed_binding_frame(1, start_ns=40_000_000, end_ns=120_000_000),
        _typed_binding_frame(2, start_ns=120_000_000, end_ns=160_000_000),
    ]
    port = _TypedBindingVideoPort(frames)
    bound = RoboflowVideoBinding().bind(port)  # type: ignore[arg-type]
    records: list[dict[str, Any]] = []

    pipeline = InferencePipeline.init_with_workflow(
        video_reference=bound.video_reference,
        workflow_specification=_native_pipeline_workflow(),
        image_input_name="image",
        video_metadata_input_name="video_metadata",
        workflows_parameters={"label": "producer"},
        workflow_init_parameters={},
        on_prediction=lambda prediction, frame: records.append(
            bound.enrich_prediction(prediction, frame)
        ),
        max_fps=30,
        serialize_results=True,
    )
    try:
        pipeline.start(use_main_thread=False)
        deadline = time.monotonic() + 15
        while len(records) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(records) >= 3
    finally:
        _terminate_and_join_pipeline(pipeline)

    assert bound.mode == "producer"
    assert bound.producer_count == 1
    assert [record["prediction"]["frame_number"] for record in records] == [1, 2, 3]
    assert [record["prediction"]["history_len"] for record in records] == [1, 2, 3]
    assert [record["source_timing"]["start_ns"] for record in records] == [
        0,
        40_000_000,
        120_000_000,
    ]
    assert records[2]["source_timing"]["original_pts"] == 120_000_000
    assert records[2]["prediction"] == {
        "label": "producer",
        "frame_number": 3,
        "history_len": 3,
    }


def test_stock_pipeline_pyav_finite_file_binding_is_non_reconnectable(
    finite_video_source: Path,
    tmp_path: Path,
) -> None:
    pytest.importorskip("av", reason="PyAV-backed media session is required")
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference import InferencePipeline

    context = SourceContext(
        session_id="phase3-pyav-stock",
        session_dir=tmp_path,
        timebase={
            "timeline_id": "phase3-pyav-stock",
            "origin_utc": "2026-08-23T00:00:00Z",
        },
        source_id="camera-a",
    )
    session = FfmpegFanoutAdapter(
        require_audio=False,
        require_video=True,
        video_queue_frames=8,
    ).open(str(finite_video_source), context)
    assert session.video is not None
    assert session.video.source_properties["is_file"] is True
    assert session.video.source_properties["is_reconnectable"] is False
    assert session.video.source_properties["width"] >= 0
    assert session.video.source_properties["height"] >= 0
    assert session.video.source_properties["fps"] > 0

    bound = RoboflowVideoBinding().bind(session.video)  # type: ignore[arg-type]
    records: list[dict[str, Any]] = []
    stock_statuses: list[Any] = []
    pipeline = InferencePipeline.init_with_workflow(
        video_reference=bound.video_reference,
        workflow_specification=_native_pipeline_workflow(),
        image_input_name="image",
        video_metadata_input_name="video_metadata",
        workflows_parameters={"label": "pyav-file"},
        workflow_init_parameters={},
        on_prediction=lambda prediction, frame: records.append(
            bound.enrich_prediction(prediction, frame)
        ),
        max_fps=30,
        serialize_results=True,
        status_update_handlers=[stock_statuses.append],
    )
    joined = False
    try:
        pipeline.start(use_main_thread=False)
        deadline = time.monotonic() + 15
        while (
            (
                len(records) < 3
                or "VIDEO_CONSUMPTION_FINISHED"
                not in {_status_event_name(item) for item in stock_statuses}
            )
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        join_thread = threading.Thread(target=pipeline.join)
        join_thread.start()
        join_thread.join(timeout=10)
        joined = not join_thread.is_alive()
        if not joined:
            pipeline.terminate()
            join_thread.join(timeout=5)
    finally:
        if not joined:
            _terminate_and_join_pipeline(pipeline)
        asyncio.run(session.aclose())

    assert joined is True
    assert bound.producer_count == 1
    assert [record["prediction"]["frame_number"] for record in records] == [1, 2, 3]
    assert [record["prediction"]["history_len"] for record in records] == [1, 2, 3]
    assert [record["source_timing"]["sequence"] for record in records] == [0, 1, 2]
    assert "VIDEO_CONSUMPTION_FINISHED" in {
        _status_event_name(item) for item in stock_statuses
    }
    assert "SOURCE_ERROR" not in {_status_event_name(item) for item in stock_statuses}


def test_stock_video_source_restart_recreated_producer_emits_discontinuity() -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference.core.interfaces.camera.exceptions import EndOfStreamError
    from inference.core.interfaces.camera.video_source import (
        BufferConsumptionStrategy,
        BufferFillingStrategy,
        VideoSource,
    )

    port = _RestartingBindingVideoPort(
        [
            [OSError("first producer dropped")],
            [
                _typed_binding_frame(
                    1,
                    start_ns=200_000_000,
                    end_ns=240_000_000,
                ),
                _typed_binding_frame(
                    2,
                    start_ns=240_000_000,
                    end_ns=280_000_000,
                ),
            ],
        ]
    )
    media_statuses: list[Any] = []
    stock_statuses: list[Any] = []
    bound = RoboflowVideoBinding().bind(  # type: ignore[arg-type]
        port,
        on_media_status=media_statuses.append,
    )
    source = VideoSource.init(
        video_reference=bound.video_reference,
        status_update_handlers=[bound.status_update_handler, stock_statuses.append],
        buffer_size=4,
        buffer_filling_strategy=BufferFillingStrategy.WAIT,
        buffer_consumption_strategy=BufferConsumptionStrategy.LAZY,
    )
    try:
        source.start()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                source.read_frame(timeout=0.2)
            except EndOfStreamError:
                break
        source.restart(wait_on_frames_consumption=False, purge_frames_buffer=True)
        restarted_frame = None
        deadline = time.monotonic() + 15
        while restarted_frame is None and time.monotonic() < deadline:
            try:
                restarted_frame = source.read_frame(timeout=0.2)
            except EndOfStreamError:
                time.sleep(0.05)
    finally:
        try:
            source.terminate(wait_on_frames_consumption=False, purge_frames_buffer=True)
        except Exception:
            pass

    assert bound.producer_count >= 2
    assert any(
        status.event_type == "media.discontinuity"
        and status.metadata["reason"] == "stock_producer_recreated"
        for status in media_statuses
    )
    assert "SOURCE_ERROR" not in {_status_event_name(item) for item in stock_statuses}
    assert restarted_frame is not None
    record = bound.enrich_prediction({"ok": True}, restarted_frame)
    assert record["source_timing"]["start_ns"] >= 200_000_000


def test_native_pipeline_never_invokes_livepeer_runtime_factory(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"factory": 0}

    def factory(**_kwargs: Any) -> Any:
        calls["factory"] += 1
        raise AssertionError("native-only pipeline must not create Livepeer runtime")

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", factory)

    run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        on_prediction=lambda _prediction, _frame: None,
    )

    assert calls == {"factory": 0}


def test_native_pipeline_outputs_match_with_livepeer_plugin_loaded_and_absent(
    finite_video_source: Path,
    tmp_path: Path,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    loaded = _run_pipeline_subprocess(
        workflow_path, finite_video_source, load_livepeer_plugin=True
    )
    absent = _run_pipeline_subprocess(
        workflow_path, finite_video_source, load_livepeer_plugin=False
    )

    assert loaded == absent == [
        {"label": "subprocess", "frame_number": 1, "history_len": 1},
        {"label": "subprocess", "frame_number": 2, "history_len": 2},
        {"label": "subprocess", "frame_number": 3, "history_len": 3},
    ]


def test_real_stock_pipeline_invalid_video_fatal_status_raises_safely(
    tmp_path: Path,
) -> None:
    pytest.importorskip("cv2", reason="stock pipeline invalid-video path uses OpenCV")
    bad_video = tmp_path / "bad.avi"
    bad_video.write_bytes(b"not a valid video")
    statuses: list[Any] = []

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=bad_video,
            max_fps=30,
            on_prediction=lambda _prediction, _frame: None,
            status_update_handlers=(statuses.append,),
        )

    assert exc_info.value.code == "workflow_pipeline_failed"
    assert str(exc_info.value) == "stock Roboflow pipeline reported INFERENCE_ERROR"
    assert any(
        _status_severity_name(item) == "ERROR"
        and _status_event_name(item) == "INFERENCE_ERROR"
        for item in statuses
    )


def test_mixed_pipeline_processes_frames_with_one_runtime_and_persistent_blocks(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[PipelineTextClient] = []
    runtimes: list[Any] = []
    predictions: list[dict[str, Any]] = []
    real_create = runtime_module.create_livepeer_runtime

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: clients.append(PipelineTextClient()) or clients[-1],
    )

    result = run_workflow_pipeline(
        _mixed_pipeline_workflow(),
        source=finite_video_source,
        input_entries=('label="phase-2"',),
        provider="endpoint",
        operation_timeout_seconds=30,
        max_fps=30,
        on_prediction=lambda prediction, _frame: predictions.append(deepcopy(prediction)),
    )

    assert result.contains_livepeer_blocks is True
    assert result.prediction_count == 3
    assert len(runtimes) == 1
    assert runtimes[0].execution_mode == "pipeline"
    assert runtimes[0].close_count == 1
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert len(clients[0].calls) == 3
    assert predictions == [
        {
            "label": "phase-2",
            "frame_number": 1,
            "history_len": 1,
            "completion": "completion:phase-2",
        },
        {
            "label": "phase-2",
            "frame_number": 2,
            "history_len": 2,
            "completion": "completion:phase-2",
        },
        {
            "label": "phase-2",
            "frame_number": 3,
            "history_len": 3,
            "completion": "completion:phase-2",
        },
    ]


def test_pipeline_factory_receives_stock_public_init_shape(
    finite_video_source: Path,
) -> None:
    calls: dict[str, Any] = {}

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls["use_main_thread"] = use_main_thread
            calls["kwargs"]["on_prediction"]({"ok": True}, object())

        def join(self) -> None:
            calls["joined"] = True

        def terminate(self) -> None:
            calls["terminated"] = True

    def factory(**kwargs: Any) -> FakePipeline:
        calls["kwargs"] = kwargs
        return FakePipeline()

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        input_entries=('label="factory"',),
        image_input_name="image",
        video_metadata_input_name="video_metadata",
        max_fps=2.5,
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=factory,
    )

    assert result.prediction_count == 1
    assert calls["use_main_thread"] is True
    assert calls["joined"] is True
    assert "terminated" not in calls
    assert calls["kwargs"] == {
        "video_reference": str(finite_video_source),
        "workflow_specification": _native_pipeline_workflow(),
        "image_input_name": "image",
        "video_metadata_input_name": "video_metadata",
        "workflows_parameters": {"label": "factory"},
        "workflow_init_parameters": {},
        "on_prediction": calls["kwargs"]["on_prediction"],
        "status_update_handlers": calls["kwargs"]["status_update_handlers"],
        "max_fps": 2.5,
        "serialize_results": True,
    }


def test_mixed_pipeline_injects_deferred_runtime_and_closes_once_on_eof(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: dict[str, Any] = {}

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls["use_main_thread"] = use_main_thread
            calls["kwargs"]["on_prediction"]({"ok": True}, object())

        def join(self) -> None:
            calls["joined"] = True

        def terminate(self) -> None:
            calls["terminated"] = True

    def factory(**kwargs: Any) -> FakePipeline:
        calls["kwargs"] = kwargs
        return FakePipeline()

    def create_runtime(**kwargs: Any) -> CloseCountingRuntime:
        calls["runtime_kwargs"] = kwargs
        return runtime

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", create_runtime)

    result = run_workflow_pipeline(
        _mixed_pipeline_workflow(),
        source=finite_video_source,
        provider="endpoint",
        operation_timeout_seconds=12,
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=factory,
    )

    init_parameters = calls["kwargs"]["workflow_init_parameters"]
    assert result.contains_livepeer_blocks is True
    assert result.prediction_count == 1
    assert init_parameters
    assert len({id(value) for value in init_parameters.values()}) == 1
    assert calls["runtime_kwargs"]["execution_mode"] == "pipeline"
    assert calls["runtime_kwargs"]["operation_timeout_seconds"] == 12
    assert calls["joined"] is True
    assert "terminated" not in calls
    assert runtime.cancel_count == 0
    assert runtime.close_count == 1


def test_pipeline_error_status_records_before_raising_status_handler(
    finite_video_source: Path,
) -> None:
    calls: list[str] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_CONNECTION_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            self._status_handler(Update())

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["status_update_handlers"][0])

    def raising_handler(_update: Any) -> None:
        calls.append("handler")
        raise RuntimeError("caller status handler failed")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            status_update_handlers=(raising_handler,),
            pipeline_factory=factory,
    )

    assert exc_info.value.code == "workflow_pipeline_failed"
    assert (
        str(exc_info.value)
        == "stock Roboflow pipeline reported SOURCE_CONNECTION_ERROR"
    )
    assert calls[0] == "start:True"
    assert calls.count("handler") == 1
    assert calls.count("terminate") == 1
    assert calls.count("join") == 1


def test_mixed_pipeline_status_error_cancels_terminates_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: list[str] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_CONNECTION_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            self._status_handler(Update())

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **kwargs: FakePipeline(
                kwargs["status_update_handlers"][0]
            ),
        )

    assert exc_info.value.code == "workflow_pipeline_failed"
    assert calls[0] == "start:True"
    assert calls.count("terminate") == 1
    assert calls.count("join") == 1
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_pipeline_source_error_from_worker_thread_remains_recoverable(
    finite_video_source: Path,
) -> None:
    calls: list[tuple[str, str]] = []
    updates: list[Any] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append((f"start:{use_main_thread}", threading.current_thread().name))

            def emit_status() -> None:
                calls.append(("status", threading.current_thread().name))
                self._status_handler(Update())

            worker = threading.Thread(
                target=emit_status,
                name="stock-video-source-consumption",
            )
            worker.start()
            worker.join()

        def join(self) -> None:
            calls.append(("join", threading.current_thread().name))

        def terminate(self) -> None:
            calls.append(("terminate", threading.current_thread().name))

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["status_update_handlers"][0])

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        on_prediction=lambda _prediction, _frame: None,
        status_update_handlers=(updates.append,),
        pipeline_factory=factory,
    )

    assert result.state == "completed"
    terminate_threads = [thread for action, thread in calls if action == "terminate"]
    assert terminate_threads == []
    assert ("status", "stock-video-source-consumption") in calls
    assert ("join", threading.current_thread().name) in calls
    assert len(updates) == 1
    assert updates[0].event_type.name == "SOURCE_ERROR"


def test_mixed_pipeline_source_error_does_not_cancel_runtime(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            assert use_main_thread is True
            self._status_handler(Update())

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            raise AssertionError("recoverable source error must not terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    result = run_workflow_pipeline(
        _mixed_pipeline_workflow(),
        source=finite_video_source,
        provider="endpoint",
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=lambda **kwargs: FakePipeline(
            kwargs["status_update_handlers"][0]
        ),
    )

    assert result.state == "completed"
    assert runtime.cancel_count == 0
    assert runtime.close_count == 1


def test_pipeline_status_error_preserves_nested_livepeer_safe_code(
    finite_video_source: Path,
) -> None:
    calls: list[str] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "INFERENCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()
        payload = {
            "exception": FiniteWorkflowError(
                "provider_credentials_missing",
                "provider credentials are not configured",
            )
        }

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            self._status_handler(Update())

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **kwargs: FakePipeline(
                kwargs["status_update_handlers"][0]
            ),
        )

    assert exc_info.value.code == "provider_credentials_missing"
    assert str(exc_info.value) == "provider credentials are not configured"
    assert calls == ["start:True", "terminate", "join"]


def test_pipeline_finite_workflow_error_terminates_and_joins_before_reraise(
    finite_video_source: Path,
) -> None:
    calls: list[str] = []
    error = FiniteWorkflowError(
        "workflow_pipeline_failed",
        "stock Roboflow pipeline reported inference error",
    )

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            raise error

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **_kwargs: FakePipeline(),
        )

    assert exc_info.value is error
    assert calls == ["start:True", "terminate", "join"]


def test_mixed_pipeline_explicit_termination_cancels_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: list[str] = []
    error = FiniteWorkflowError(
        "workflow_pipeline_terminated",
        "explicit pipeline termination requested",
    )

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            raise error

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **_kwargs: FakePipeline(),
        )

    assert exc_info.value is error
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_mixed_pipeline_provider_failure_terminates_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime(fail_code="provider_transport_failed")
    calls: list[str] = []

    class FakePipeline:
        def __init__(self, runtime_ref: Any) -> None:
            self._runtime_ref = runtime_ref

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            runtime_module.run_async_sync(
                self._runtime_ref.execute_capability(
                    "text.completion",
                    {"prompt": "fail"},
                )
            )

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["workflow_init_parameters"]["livepeer_runtime"])

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "provider_transport_failed"
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.calls == 1
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_mixed_pipeline_operation_timeout_terminates_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[SlowPipelineTextClient] = []
    runtimes: list[Any] = []
    calls: list[str] = []
    real_create = runtime_module.create_livepeer_runtime

    class FakePipeline:
        def __init__(self, runtime_ref: Any) -> None:
            self._runtime_ref = runtime_ref

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            runtime_module.run_async_sync(
                self._runtime_ref.execute_capability(
                    "text.completion",
                    {
                        "prompt": "slow",
                        "max_tokens": 1,
                        "temperature": 0.0,
                    },
                )
            )

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["workflow_init_parameters"]["livepeer_runtime"])

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: clients.append(SlowPipelineTextClient()) or clients[-1],
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=0.001,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "livepeer_runtime_timeout"
    assert calls == ["start:True", "terminate", "join"]
    assert len(runtimes) == 1
    assert runtimes[0].limits.cancellation.cancelled is True
    assert runtimes[0].close_count == 1
    assert clients[0].close_count == 1


def test_stock_stringified_runtime_error_preserves_safe_product_code(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[SlowPipelineTextClient] = []
    runtimes: list[Any] = []
    calls: list[str] = []
    real_create = runtime_module.create_livepeer_runtime

    class Severity:
        name = "ERROR"

    class EventType:
        name = "INFERENCE_ERROR"

    class FakePipeline:
        def __init__(self, runtime_ref: Any, status_handler: Any) -> None:
            self._runtime_ref = runtime_ref
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            try:
                runtime_module.run_async_sync(
                    self._runtime_ref.execute_capability(
                        "text.completion",
                        {
                            "prompt": "slow",
                            "max_tokens": 1,
                            "temperature": 0.0,
                        },
                    )
                )
            except FiniteWorkflowError as error:
                self._status_handler(
                    SimpleNamespace(
                        severity=Severity(),
                        event_type=EventType(),
                        payload={
                            "error_type": type(error).__name__,
                            "error_message": str(error),
                            "error_context": "inference_thread",
                        },
                    )
                )

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(
            kwargs["workflow_init_parameters"]["livepeer_runtime"],
            kwargs["status_update_handlers"][0],
        )

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: clients.append(SlowPipelineTextClient()) or clients[-1],
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=0.001,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "livepeer_runtime_timeout"
    assert calls == ["start:True", "terminate", "join"]
    assert len(runtimes) == 1
    assert runtimes[0].first_safe_error() is exc_info.value
    assert runtimes[0].close_count == 1


def test_mixed_pipeline_start_failure_after_runtime_creation_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: list[str] = []

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            raise RuntimeError("pipeline start failed after runtime creation")

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **_kwargs: FakePipeline(),
        )

    assert exc_info.value.code == "workflow_graph_invalid"
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_pipeline_rejects_invalid_local_source(tmp_path: Path) -> None:
    missing = tmp_path / "missing.mp4"

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=missing,
            on_prediction=lambda _prediction, _frame: None,
        )

    assert exc_info.value.code == "workflow_pipeline_source_invalid"
    assert (
        str(exc_info.value)
        == "stock pipeline tracer requires one local video file source"
    )


@pytest.mark.parametrize("source", [0, "0"])
def test_pipeline_preserves_stock_camera_device_reference(source: Any) -> None:
    captured: dict[str, Any] = {}

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            assert use_main_thread is True

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            raise AssertionError("successful camera pipeline must not terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        captured.update(kwargs)
        return FakePipeline()

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=source,
        require_local_file_source=False,
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=factory,
    )

    assert result.state == "completed"
    assert captured["video_reference"] == 0
    assert type(captured["video_reference"]) is int


def test_pipeline_requires_declared_image_input(finite_video_source: Path) -> None:
    workflow = _native_pipeline_workflow()
    workflow["inputs"] = [
        item for item in workflow["inputs"] if item.get("type") != "WorkflowImage"
    ]

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            workflow,
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
        )

    assert exc_info.value.code == "workflow_image_input_missing"


def test_pipeline_factory_exception_uses_safe_stock_graph_error(
    finite_video_source: Path,
) -> None:
    def factory(**_kwargs: Any) -> Any:
        raise RuntimeError("factory failed before stock pipeline was created")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "workflow_graph_invalid"


def test_pipeline_counts_list_prediction_records(finite_video_source: Path) -> None:
    predictions: list[Any] = []

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            assert use_main_thread is True
            self.on_prediction([{"frame": 1}, {"frame": 2}], object())

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            raise AssertionError("successful finite pipeline should not terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        pipeline = FakePipeline()
        pipeline.on_prediction = kwargs["on_prediction"]
        return pipeline

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        on_prediction=lambda prediction, _frame: predictions.append(prediction),
        pipeline_factory=factory,
    )

    assert result.prediction_count == 1
    assert predictions == [[{"frame": 1}, {"frame": 2}]]


def test_stream_cli_jsonl_success_after_validate(
    finite_video_source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    assert cli.main(["validate", str(workflow_path), "--json"]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["schema_version"] == "livepeer.cli.v1"
    assert validated["command"] == "validate"
    assert validated["ok"] is True

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(finite_video_source),
            "--input",
            'label="phase-4"',
            "--max-fps",
            "30",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)

    assert rc == 0
    assert captured.out.lstrip().startswith("{")
    assert {record["schema_version"] for record in records} == {
        "livepeer.cli.event.v1"
    }
    assert [record["record_type"] for record in records] == [
        "prediction",
        "prediction",
        "prediction",
        "summary",
    ]
    assert [record["prediction"] for record in records[:-1]] == [
        {"label": "phase-4", "frame_number": 1, "history_len": 1},
        {"label": "phase-4", "frame_number": 2, "history_len": 2},
        {"label": "phase-4", "frame_number": 3, "history_len": 3},
    ]
    for index, record in enumerate(records[:-1], start=1):
        assert record["command"] == "stream"
        assert record["ok"] is True
        assert record["source"]["reference"] == str(finite_video_source)
        assert record["frame"]["callback_sequence"] == index
        assert record["frame"]["frame_id"] == index
        assert record["frame"]["source_id"] == 0
    summary = records[-1]
    assert summary["command"] == "stream"
    assert summary["ok"] is True
    assert summary["state"] == "completed"
    assert summary["prediction_count"] == 3
    assert summary["contains_livepeer_blocks"] is False
    assert "stream status:" in captured.err
    assert "livepeer.cli.v1" not in captured.out


def test_native_stateful_example_build_validate_and_streams_offline(
    finite_video_source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "stock-history.workflow.json"

    rc = cli.main(
        [
            "build",
            "stock-pipeline-frame-history",
            "--output",
            str(workflow_path),
            "--json",
        ]
    )
    build_payload = json.loads(capsys.readouterr().out)
    assert rc == 0, build_payload

    rc = cli.main(["validate", str(workflow_path), "--json"])
    validate_payload = json.loads(capsys.readouterr().out)
    assert rc == 0, validate_payload
    assert validate_payload["ok"] is True

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(finite_video_source),
            "--input",
            'label="offline-example"',
            "--max-fps",
            "30",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert [record["record_type"] for record in records] == [
        "prediction",
        "prediction",
        "prediction",
        "summary",
    ]
    assert [record["prediction"] for record in records[:-1]] == [
        {
            "label": "offline-example",
            "frame_number": 1,
            "recent_frames": [1],
            "recent_count": 1,
        },
        {
            "label": "offline-example",
            "frame_number": 2,
            "recent_frames": [2, 1],
            "recent_count": 2,
        },
        {
            "label": "offline-example",
            "frame_number": 3,
            "recent_frames": [3, 2, 1],
            "recent_count": 3,
        },
    ]
    assert records[-1]["record_type"] == "summary"
    assert records[-1]["prediction_count"] == 3
    assert records[-1]["contains_livepeer_blocks"] is False


def test_mixed_streaming_example_uses_fake_livepeer_image_client(
    finite_video_source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = build_golden_workflow(
        "rate-limited-screen-understanding-stream"
    ).workflow
    clients: list[PipelineImageClient] = []
    runtimes: list[Any] = []
    predictions: list[dict[str, Any]] = []
    real_create = runtime_module.create_livepeer_runtime

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_image_analysis_client_from_env",
        lambda environ=None: clients.append(PipelineImageClient()) or clients[-1],
    )

    with agent_run_context():
        result = run_workflow_pipeline(
            workflow,
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=30,
            max_fps=30,
            on_prediction=lambda prediction, _frame: predictions.append(
                deepcopy(prediction)
            ),
        )

    assert result.contains_livepeer_blocks is True
    assert result.prediction_count == 3
    assert len(runtimes) == 1
    assert runtimes[0].execution_mode == "pipeline"
    assert runtimes[0].close_count == 1
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert len(clients[0].calls) == 1
    assert [prediction["frame_number"] for prediction in predictions] == [1, 2, 3]
    allowed, *gated = predictions
    assert allowed["status"] == "completed"
    assert allowed["result"]["data"]["caption"].startswith("caption:")
    assert allowed["usage"]["digest"] == clients[0].calls[0]["digest"]
    assert gated == [
        {"frame_number": 2, "status": None, "result": None, "usage": None},
        {"frame_number": 3, "status": None, "result": None, "usage": None},
    ]


def test_direct_python_example_uses_stock_inference_pipeline_api() -> None:
    path = ROOT / "example-workflows/direct-python-stock-inference-pipeline.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    assert "from inference import InferencePipeline" in source
    assert "configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)" in source
    assert "livepeer_runtime_init_parameters(runtime)" in source
    assert "run_workflow_pipeline" not in source
    assert "WorkflowPipeline" not in source

    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "init_with_workflow"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "InferencePipeline"
    ]
    assert len(calls) == 1
    keywords = {keyword.arg for keyword in calls[0].keywords}
    assert "workflow_init_parameters" in keywords
    assert "workflow_specification" in keywords
    assert "video_reference" in keywords


def test_stream_cli_source_identity_does_not_leak_url_credentials_or_query(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    signed_source = (
        "rtsp://camera-user:camera-pass@example.invalid/live/"
        "stream?X-Amz-Signature=secret&token=hidden"
    )

    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"]({"ok": True}, {"frame_id": 1, "source_id": 0})
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            signed_source,
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)
    encoded = captured.out + captured.err

    assert rc == 0
    assert records[0]["source"]["reference"] == "rtsp://example.invalid/live/stream"
    assert records[-1]["source"]["reference"] == "rtsp://example.invalid/live/stream"
    assert "camera-user" not in encoded
    assert "camera-pass" not in encoded
    assert "X-Amz-Signature" not in encoded
    assert "secret" not in encoded
    assert "token=hidden" not in encoded


def test_stream_cli_prediction_redacts_configured_secrets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    configured_secret = "pipeline-output-must-not-leak"
    monkeypatch.setenv("LIVEPEER_GATEWAY_TOKEN", configured_secret)
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"](
            {
                "access_token": configured_secret,
                "message": f"provider echoed {configured_secret}",
                "ordinary": "preserved",
            },
            {"frame_id": 1, "source_id": 0},
        )
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)

    assert rc == 0
    assert records[0]["prediction"] == {
        "access_token": "[REDACTED]",
        "message": "provider echoed [REDACTED]",
        "ordinary": "preserved",
    }
    assert configured_secret not in captured.out + captured.err


def test_stream_cli_prediction_non_finite_numbers_are_json_null(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"](
            {
                "ordinary": 1.25,
                "bad": float("nan"),
                "nested": [float("inf"), float("-inf"), {"ok": 2.0}],
            },
            {"frame_id": 1, "fps": float("nan")},
        )
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert records[0]["prediction"] == {
        "ordinary": 1.25,
        "bad": None,
        "nested": [None, None, {"ok": 2.0}],
    }
    assert "fps" not in records[0]["frame"]


def test_stream_cli_fatal_source_failure_emits_one_safe_error_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("cv2", reason="stream CLI invalid-video path uses OpenCV")
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    bad_video = tmp_path / "bad.avi"
    bad_video.write_bytes(b"not a valid video")

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(bad_video),
            "--max-fps",
            "30",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)

    assert rc == 1
    assert len(records) == 1
    error = records[0]
    assert error["schema_version"] == "livepeer.cli.event.v1"
    assert error["command"] == "stream"
    assert error["record_type"] == "error"
    assert error["ok"] is False
    assert error["error_code"] == "workflow_pipeline_failed"
    assert error["error"] == "stock Roboflow pipeline reported INFERENCE_ERROR"
    assert "Traceback" not in captured.out + captured.err
    assert "livepeer.cli.v1" not in captured.out


def test_stream_cli_native_ignores_provider_options_and_runtime_factory(
    finite_video_source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    def fail_factory(**_kwargs: Any) -> Any:
        raise AssertionError("native stream must not create a Livepeer runtime")

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", fail_factory)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(finite_video_source),
            "--provider",
            "runner",
            "--max-price-wei",
            "0",
            "--allow-unpriced-gateway-spend",
            "--operation-timeout-seconds",
            "not-a-decimal",
            "--max-fps",
            "30",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert records[-1]["record_type"] == "summary"
    assert records[-1]["contains_livepeer_blocks"] is False


def test_stream_cli_mixed_missing_or_invalid_provider_uses_safe_code(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_mixed_pipeline_workflow()), encoding="utf-8")

    base = [
        "stream",
        "--workflow",
        str(workflow_path),
        "--source",
        "camera-0",
        "--json",
    ]
    for extra in ([], ["--provider", "runner"]):
        rc = cli.main([*base, *extra])
        records = _json_lines(capsys.readouterr().out)

        assert rc == 1
        assert len(records) == 1
        assert records[0]["record_type"] == "error"
        assert records[0]["error_code"] == "provider_required"
        assert (
            records[0]["error"]
            == "Livepeer workflows require --provider endpoint or --provider gateway_sdk"
        )


@pytest.mark.parametrize(
    ("signum", "expected_reason"),
    [
        (signal.SIGINT, "SIGINT requested stock pipeline termination"),
        (signal.SIGTERM, "SIGTERM requested stock pipeline termination"),
    ],
)
def test_stream_cli_signal_terminates_joins_cancels_and_closes_once(
    signum: signal.Signals,
    expected_reason: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_mixed_pipeline_workflow()), encoding="utf-8")
    runtime = CloseCountingRuntime()
    calls: list[str] = []
    workers: list[threading.Thread] = []
    stop_worker = threading.Event()

    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )
    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            worker = threading.Thread(
                target=stop_worker.wait,
                args=(5.0,),
                name="fake-stock-worker",
            )
            workers.append(worker)
            worker.start()
            signal.raise_signal(signum)

        def terminate(self) -> None:
            calls.append("terminate")
            stop_worker.set()

        def join(self) -> None:
            calls.append("join")
            for worker in workers:
                worker.join(timeout=1.0)

    monkeypatch.setattr(
        workflow_pipeline_module,
        "_stock_pipeline",
        lambda **_kwargs: FakePipeline(),
    )

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--provider",
            "endpoint",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert len(records) == 1
    summary = records[0]
    assert summary["schema_version"] == "livepeer.cli.event.v1"
    assert summary["command"] == "stream"
    assert summary["ok"] is True
    assert summary["record_type"] == "summary"
    assert summary["state"] == "terminated"
    assert summary["termination_reason"] == expected_reason
    assert summary["prediction_count"] == 0
    assert summary["contains_livepeer_blocks"] is True
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1
    assert workers and all(not worker.is_alive() for worker in workers)


def test_stream_cli_signal_during_prediction_emit_remains_orderly_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    calls: list[str] = []
    original_json_safe = cli._json_safe_value

    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def signal_during_prediction(value: Any) -> Any:
        if isinstance(value, Mapping) and value.get("record_type") == "prediction":
            signal.raise_signal(signal.SIGINT)
        return original_json_safe(value)

    monkeypatch.setattr(cli, "_json_safe_value", signal_during_prediction)

    class FakePipeline:
        def __init__(self, on_prediction: Any) -> None:
            self._on_prediction = on_prediction

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            try:
                self._on_prediction({"trigger_signal": True}, {"frame_id": 1})
            except Exception:
                calls.append("swallowed-exception")

        def terminate(self) -> None:
            calls.append("terminate")

        def join(self) -> None:
            calls.append("join")

    monkeypatch.setattr(
        workflow_pipeline_module,
        "_stock_pipeline",
        lambda **kwargs: FakePipeline(kwargs["on_prediction"]),
    )

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert records[-1]["record_type"] == "summary"
    assert records[-1]["state"] == "terminated"
    assert records[-1]["prediction_count"] == 1
    assert calls == ["start:True", "terminate", "join"]


def test_stream_cli_broken_stdout_pipe_exits_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    class BrokenStdout:
        def write(self, _value: str) -> int:
            raise BrokenPipeError()

        def flush(self) -> None:
            raise BrokenPipeError()

    monkeypatch.setattr(cli.sys, "stdout", BrokenStdout())
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"]({"ok": True}, {"frame_id": 1})
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    assert (
        cli.main(
            [
                "stream",
                "--workflow",
                str(workflow_path),
                "--source",
                "camera-0",
                "--json",
            ]
        )
        == 0
    )


def test_stream_help_surface_is_minimal_and_identifies_stock_host(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = cli.build_parser()

    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["stream", "--help"])

    help_text = capsys.readouterr().out
    assert exc_info.value.code == 0
    assert "stock Roboflow InferencePipeline" in help_text
    assert "--workflow PATH" in help_text
    assert "--source SOURCE" in help_text
    for forbidden in (
        "session",
        "duration",
        "supervisor",
        "retry",
        "artifact",
        "search",
        "recipe",
        "runner",
        "capture",
        "backend",
    ):
        assert forbidden not in help_text.lower()


def test_default_registered_block_pipeline_input_matrix_is_complete() -> None:
    registered = _default_livepeer_block_discriminators()

    assert registered == set(PIPELINE_INPUT_MATRIX)
    for discriminator, required_input in PIPELINE_INPUT_MATRIX.items():
        entry = describe_installed_block(discriminator)
        compatibility = entry["pipeline_compatibility"]
        assert compatibility["stock_inference_pipeline"] is True
        assert compatibility["required_input"] == required_input
        assert compatibility["meaningful_per_frame"] is (
            required_input == "per_frame_image"
        )
        if required_input == "per_frame_image":
            assert compatibility["stock_supplied_inputs"] == ["WorkflowImage"]
            assert compatibility["per_frame_image_fields"] == ["image"]
        else:
            assert compatibility["stock_supplied_inputs"] == []
        if discriminator in EXPECTED_BOUNDED_MEDIA_FIELDS:
            assert compatibility["bounded_media_fields"] == (
                EXPECTED_BOUNDED_MEDIA_FIELDS[discriminator]
            )
            for field in EXPECTED_BOUNDED_MEDIA_FIELDS[discriminator]:
                assert field in compatibility["notes"]
        if discriminator in {
            LIVEPEER_AUDIO_ASR,
            LIVEPEER_AUDIO,
            LIVEPEER_AUDIO_STEM,
        }:
            assert "does not supply a live audio track" in compatibility["notes"]
        if discriminator == LIVEPEER_AUDIO:
            assert "audio_url" not in compatibility["notes"]
            assert "audio_base64" not in compatibility["notes"]


def test_default_registered_blocks_initialize_in_stock_pipeline_host(
    finite_video_source: Path,
    tmp_path: Path,
) -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference import InferencePipeline

    runtime = CloseCountingRuntime()
    init_parameters = livepeer_runtime_init_parameters(runtime)

    for discriminator in _default_livepeer_block_discriminators():
        workflow, parameters = _registered_block_pipeline_workflow(
            discriminator,
            tmp_path,
        )
        pipeline = InferencePipeline.init_with_workflow(
            video_reference=str(finite_video_source),
            workflow_specification=workflow,
            image_input_name="image",
            video_metadata_input_name="video_metadata",
            workflows_parameters=parameters,
            workflow_init_parameters=init_parameters,
            on_prediction=lambda _prediction, _frame: None,
            max_fps=30,
            serialize_results=True,
        )
        _terminate_and_join_pipeline(pipeline)

    assert runtime.calls == 0
    assert runtime.close_count == 0


def test_frame_compatible_image_block_processes_three_frames_without_stale_results(
    finite_video_source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[PipelineImageClient] = []
    runtimes: list[Any] = []
    run_instance_ids: list[int] = []
    predictions: list[dict[str, Any]] = []
    real_create = runtime_module.create_livepeer_runtime
    real_run = LivepeerImageScreenUnderstandingV1.run

    def tracking_run(self: Any, *args: Any, **kwargs: Any) -> Any:
        run_instance_ids.append(id(self))
        return real_run(self, *args, **kwargs)

    monkeypatch.setattr(LivepeerImageScreenUnderstandingV1, "run", tracking_run)
    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_image_analysis_client_from_env",
        lambda environ=None: clients.append(PipelineImageClient()) or clients[-1],
    )
    output_dir = tmp_path / "vision-output"

    with agent_run_context():
        result = run_workflow_pipeline(
            _image_pipeline_workflow(output_dir=str(output_dir)),
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=30,
            max_fps=30,
            on_prediction=lambda prediction, _frame: predictions.append(
                deepcopy(prediction)
            ),
        )

    assert result.prediction_count == 3
    assert len(runtimes) == 1
    assert runtimes[0].execution_mode == "pipeline"
    assert runtimes[0].close_count == 1
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert len(clients[0].calls) == 3
    assert all(call["exists_during_call"] for call in clients[0].calls)
    assert len(set(run_instance_ids)) == 1
    call_digests = [call["digest"] for call in clients[0].calls]
    assert len(set(call_digests)) == 3
    assert _image_prediction_digests(predictions) == call_digests
    for call in clients[0].calls:
        assert not Path(call["image_path"]).exists()
    assert not output_dir.exists()
    assert not list(tmp_path.rglob("livepeer-vision-frame-*"))


def test_stock_workflow_workers_share_pipeline_runtime_loop_and_spend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference.core.workflows.execution_engine.core import ExecutionEngine

    client = LoopBoundAuthorizingTextClient()
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: client,
    )
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=None,
        execution_mode="pipeline",
        operation_timeout_seconds=30,
    )
    client.limits = runtime.limits
    executor = ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="stock-workflow-worker",
    )
    try:
        engine = ExecutionEngine.init(
            workflow_definition=_concurrent_text_worker_workflow(),
            init_parameters=livepeer_runtime_init_parameters(runtime),
            max_concurrent_steps=2,
            executor=executor,
        )
        outputs = engine.run(
            runtime_parameters={
                "label": "threaded",
            }
        )
    finally:
        executor.shutdown(wait=True, cancel_futures=True)
        runtime_module.close_runtime_sync(runtime)

    assert outputs == [{"a": "completion:threaded", "b": "completion:threaded"}]
    assert len(client.calls) >= 2
    assert client.max_in_flight >= 2
    assert runtime.limits.authorized_wei == len(client.calls)
    assert runtime.close_count == 1
    assert client.close_count == 1


def test_frame_image_temporary_media_cleanup_on_success_and_failure(
    tmp_path: Path,
) -> None:
    class Runtime:
        def __init__(self) -> None:
            self.calls = 0

        async def execute_capability(
            self, _capability_id: str, inputs: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            self.calls += 1
            assert Path(str(inputs["image_path"])).is_file()
            if self.calls == 3:
                raise FiniteWorkflowError("provider_transport_failed", "failed")
            return {
                "status": "completed",
                "data": {"caption": f"ok-{self.calls}"},
                "usage": {"images": 1},
                "events": [],
                "provider_metadata": {"provider": "endpoint"},
            }

    runtime = Runtime()
    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=runtime)
    for _index in range(2):
        result = block.run(
            image=_numpy_frame(runtime.calls),
            output_dir=str(tmp_path),
            max_total_units=1,
        )
        assert result[0]["status"] == "completed"
        assert not list(tmp_path.rglob("livepeer-vision-frame-*"))

    with pytest.raises(FiniteWorkflowError) as exc_info:
        block.run(
            image=_numpy_frame(runtime.calls),
            output_dir=str(tmp_path),
            max_total_units=1,
        )

    assert exc_info.value.code == "provider_transport_failed"
    assert runtime.calls == 3
    assert not list(tmp_path.rglob("livepeer-vision-frame-*"))
    assert not any(tmp_path.iterdir())


def test_registered_blocks_do_not_own_runtime_provider_or_lifecycle() -> None:
    forbidden = {
        "create_livepeer_runtime",
        "close_runtime_sync",
        "RunLimits",
        "authorized_wei",
        "unpriced_authorization_count",
        "_paid_operations_opened",
        "LivepeerModulesProvider",
        "from_env(",
        ".aclose(",
    }
    for block in load_blocks():
        source = inspect.getsource(block)
        for term in forbidden:
            assert term not in source, f"{block.__name__} contains {term}"


def test_pipeline_integration_imports_no_forbidden_runtime_or_private_modules() -> None:
    relative = "livepeer_roboflow/workflow_pipeline.py"
    source = (ROOT / relative).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=relative)
    forbidden_terms = {
        "SessionRuntime",
        "AVInferencePipelineRunner",
        "InferencePipelineWorkflowRunner",
        "CV2VideoFrameProducer",
        "MediaSession",
        "MediaTimeline",
        "VideoPort",
        "AudioPort",
        "AudioFrame",
        "roboflow-inference",
        "references/roboflow-inference",
    }
    for term in forbidden_terms:
        assert term not in source
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for module in _import_from_names(node, package="livepeer_roboflow"):
                assert not module.startswith("inference.core")
                assert "session_runtime" not in module
                assert not module.startswith("livepeer_roboflow.ingest")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("inference.core")
                assert "session_runtime" not in alias.name
                assert "livepeer_roboflow.ingest" not in alias.name


def test_core_packages_import_no_optional_media_application_package() -> None:
    forbidden_import_fragments = {
        "livepeer_roboflow_live_media",
        "livepeer_roboflow.live_media",
        "livepeer_roboflow.media_application",
        "livepeer_roboflow.meeting_application",
        "livepeer_roboflow.media_coordinator",
        "livepeer_roboflow.meeting_coordinator",
        "livepeer_roboflow.coordinator",
    }
    scanned = [
        *sorted((ROOT / "livepeer_roboflow").rglob("*.py")),
        *sorted((ROOT / "roboflow_livepeer_blocks").rglob("*.py")),
    ]
    assert scanned
    assert (ROOT / "livepeer_roboflow_live_media").is_dir()
    assert "livepeer_roboflow_live_media" in forbidden_import_fragments

    for path in scanned:
        if "__pycache__" in path.parts:
            continue
        relative = str(path.relative_to(ROOT))
        package_name = _package_name_for_path(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.ImportFrom):
                imported.extend(_import_from_names(node, package=package_name))
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            for name in imported:
                assert not any(
                    fragment in name for fragment in forbidden_import_fragments
                ), f"{relative} imports optional application package {name}"


def test_phase6_package_imports_no_deleted_runtime_or_pipeline_modules() -> None:
    forbidden_import_fragments = {
        "livepeer_roboflow.session_runtime",
        "livepeer_roboflow.ingest.pipeline",
        "livepeer_roboflow.ingest.pts",
    }
    scanned = [
        *sorted((ROOT / "livepeer_roboflow").rglob("*.py")),
        *sorted((ROOT / "roboflow_livepeer_blocks").rglob("*.py")),
    ]
    assert scanned

    for path in scanned:
        if "__pycache__" in path.parts:
            continue
        relative = str(path.relative_to(ROOT))
        package_name = _package_name_for_path(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.ImportFrom):
                imported.extend(_import_from_names(node, package=package_name))
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            for name in imported:
                assert not any(
                    fragment in name for fragment in forbidden_import_fragments
                ), f"{relative} imports deleted Phase 6 module {name}"


def test_phase6_has_exactly_two_stock_hosts_and_no_old_pipeline_entrypoint() -> None:
    assert (ROOT / "livepeer_roboflow/workflow_executor.py").is_file()
    assert (ROOT / "livepeer_roboflow/workflow_pipeline.py").is_file()
    assert not (ROOT / "livepeer_roboflow/ingest/pipeline.py").exists()

    package_init = (ROOT / "livepeer_roboflow/ingest/__init__.py").read_text(
        encoding="utf-8"
    )
    for obsolete in (
        "AVInferencePipelineRunner",
        "InferencePipelineWorkflowRunner",
        "RuntimeAudioTranscriptionRunner",
    ):
        assert obsolete not in package_init

    host_imports = {
        "livepeer_roboflow/workflow_executor.py": "ExecutionEngine",
        "livepeer_roboflow/workflow_pipeline.py": "InferencePipeline",
    }
    for relative, expected in host_imports.items():
        source = (ROOT / relative).read_text(encoding="utf-8")
        assert expected in source
    assert "InferencePipeline" not in (
        ROOT / "livepeer_roboflow/workflow_executor.py"
    ).read_text(encoding="utf-8")


def test_phase6_cli_runtime_construction_is_shared_by_hosts() -> None:
    production = [
        path
        for path in (ROOT / "livepeer_roboflow").rglob("*.py")
        if "__pycache__" not in path.parts
    ]
    direct_factory_calls: list[str] = []
    cli_runtime_helper_calls: list[str] = []
    init_parameter_helpers: list[str] = []
    init_parameter_definitions: list[str] = []
    for path in production:
        relative = str(path.relative_to(ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.FunctionDef)
                and node.name == "livepeer_runtime_init_parameters"
            ):
                init_parameter_definitions.append(relative)
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "create_livepeer_runtime"
                ):
                    direct_factory_calls.append(relative)
                if (
                    isinstance(func, ast.Name)
                    and func.id == "create_cli_livepeer_runtime"
                ):
                    cli_runtime_helper_calls.append(relative)
                if (
                    isinstance(func, ast.Name)
                    and func.id == "livepeer_runtime_init_parameters"
                ):
                    init_parameter_helpers.append(relative)

    assert direct_factory_calls == ["livepeer_roboflow/workflow_executor.py"]
    assert sorted(set(cli_runtime_helper_calls)) == [
        "livepeer_roboflow/cli.py",
        "livepeer_roboflow/workflow_executor.py",
        "livepeer_roboflow/workflow_pipeline.py",
    ]
    assert init_parameter_definitions == ["livepeer_roboflow/block_catalog.py"]
    host_helper_calls = {
        item
        for item in init_parameter_helpers
        if item
        in {
            "livepeer_roboflow/workflow_executor.py",
            "livepeer_roboflow/workflow_pipeline.py",
        }
    }
    assert sorted(host_helper_calls) == [
        "livepeer_roboflow/workflow_executor.py",
        "livepeer_roboflow/workflow_pipeline.py",
    ]


def test_phase6_built_wheel_contains_no_deleted_pipeline_modules(
    tmp_path: Path,
) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            ".",
            "-w",
            str(tmp_path),
        ],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout
    wheels = sorted(tmp_path.glob("roboflow_livepeer_blocks-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as archive:
        names = set(archive.namelist())

    forbidden = {
        "livepeer_roboflow/session_runtime/",
        "livepeer_roboflow/ingest/pipeline.py",
        "livepeer_roboflow/ingest/pts.py",
    }
    for name in names:
        assert not any(name.startswith(item) for item in forbidden)
    assert "livepeer_roboflow/workflow_executor.py" in names
    assert "livepeer_roboflow/workflow_pipeline.py" in names
    assert any(
        name.endswith("skills/livepeer-workflow-construction/SKILL.md")
        for name in names
    )
    assert any(
        name.endswith("example-workflows/stock-pipeline-frame-history.json")
        for name in names
    )


def _default_livepeer_block_discriminators() -> set[str]:
    result: set[str] = set()
    for block in load_blocks():
        annotation = block.get_manifest().model_fields["type"].annotation
        for literal in get_args(annotation):
            text = str(literal)
            if text.startswith("roboflow_livepeer_blocks/"):
                result.add(text)
    return result


def _registered_block_pipeline_workflow(
    discriminator: str,
    tmp_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    inputs: list[dict[str, Any]] = [
        {"type": "WorkflowImage", "name": "image"},
        {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
    ]
    parameters: dict[str, Any] = {}

    def parameter(name: str, default: Any) -> str:
        inputs.append(
            {
                "type": "WorkflowParameter",
                "name": name,
                "default_value": default,
            }
        )
        parameters[name] = default
        return f"$inputs.{name}"

    media_path = str(tmp_path / "bounded-media.wav")
    image_base64 = base64.b64encode(b"not-real-image-but-not-executed").decode("ascii")
    audio_base64 = base64.b64encode(b"RIFFnot-real-audio").decode("ascii")
    step: dict[str, Any] = {"type": discriminator, "name": "livepeer"}
    output_selector = "$steps.livepeer.result"

    if discriminator == LIVEPEER_IMAGE:
        step.update({"image": "$inputs.image"})
        output_selector = "$steps.livepeer.status"
    elif discriminator == LIVEPEER_TEXT:
        step.update({"prompt": parameter("prompt", "hello")})
        output_selector = "$steps.livepeer.text"
    elif discriminator == LIVEPEER_GATEWAY_CALL:
        step.update(
            {
                "app": parameter("app", "test/app"),
                "payload": parameter("payload", {"ok": True}),
            }
        )
        output_selector = "$steps.livepeer.content"
    elif discriminator == LIVEPEER_AUDIO:
        step.update({"audio_path": parameter("audio_path", media_path)})
        output_selector = "$steps.livepeer.text"
    elif discriminator == LIVEPEER_AUDIO_ASR:
        step.update(
            {
                "audio_base64": parameter("audio_base64", audio_base64),
                "media_type": parameter("audio_media_type", "audio/wav"),
            }
        )
        output_selector = "$steps.livepeer.text"
    elif discriminator == LIVEPEER_AUDIO_STEM:
        step.update(
            {
                "audio_base64": parameter("stem_audio_base64", audio_base64),
                "media_type": parameter("stem_media_type", "audio/wav"),
            }
        )
        output_selector = "$steps.livepeer.stem_names"
    elif discriminator == LIVEPEER_AUDIO_TTS:
        step.update({"text": parameter("tts_text", "hello")})
        output_selector = "$steps.livepeer.audio_url"
    elif discriminator == LIVEPEER_IMAGE_BACKGROUND:
        step.update(
            {
                "image_base64": parameter("background_image_base64", image_base64),
                "media_type": parameter("background_media_type", "image/png"),
            }
        )
        output_selector = "$steps.livepeer.image_base64"
    elif discriminator == LIVEPEER_IMAGE_UPSCALE:
        step.update(
            {
                "image_base64": parameter("upscale_image_base64", image_base64),
                "media_type": parameter("upscale_media_type", "image/png"),
            }
        )
        output_selector = "$steps.livepeer.image_base64"
    elif discriminator == LIVEPEER_TEXT_TO_IMAGE:
        step.update({"prompt": parameter("image_prompt", "draw a fixture")})
        output_selector = "$steps.livepeer.image_url"
    elif discriminator == LIVEPEER_LOCAL_MEDIA_TRIM:
        step.update(
            {
                "media_path": parameter("trim_media_path", media_path),
                "transcript_chunks": parameter(
                    "trim_chunks",
                    [{"start": 0.0, "end": 1.0, "text": "hello"}],
                ),
                "output_dir": parameter("trim_output_dir", str(tmp_path / "clips")),
            }
        )
        output_selector = "$steps.livepeer.clip_path"
    else:  # pragma: no cover - matrix completeness should prevent this
        raise AssertionError(f"unhandled block discriminator {discriminator}")

    workflow = {
        "version": "1.0",
        "inputs": inputs,
        "steps": [step],
        "outputs": [
            {
                "type": "JsonField",
                "name": "value",
                "selector": output_selector,
            }
        ],
    }
    return workflow, parameters


def _image_pipeline_workflow(*, output_dir: str) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
        ],
        "steps": [
            {
                "type": LIVEPEER_IMAGE,
                "name": "screen",
                "image": "$inputs.image",
                "output_dir": output_dir,
                "max_total_units": 1,
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "result", "selector": "$steps.screen.result"},
            {"type": "JsonField", "name": "usage", "selector": "$steps.screen.usage"},
            {"type": "JsonField", "name": "status", "selector": "$steps.screen.status"},
        ],
    }


def _concurrent_text_pipeline_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {"type": "WorkflowParameter", "name": "label", "default_value": "default"},
        ],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "completion_a",
                "prompt": "$inputs.label",
                "max_tokens": 1,
                "temperature": 0.0,
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "completion_b",
                "prompt": "$inputs.label",
                "max_tokens": 1,
                "temperature": 0.0,
            },
        ],
        "outputs": [
            {"type": "JsonField", "name": "a", "selector": "$steps.completion_a.text"},
            {"type": "JsonField", "name": "b", "selector": "$steps.completion_b.text"},
        ],
    }


def _concurrent_text_worker_workflow() -> dict[str, Any]:
    workflow = _concurrent_text_pipeline_workflow()
    workflow["inputs"] = [
        {"type": "WorkflowParameter", "name": "label", "default_value": "default"}
    ]
    return workflow


def _single_text_pipeline_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {"type": "WorkflowParameter", "name": "label", "default_value": "default"},
        ],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "completion",
                "prompt": "$inputs.label",
                "max_tokens": 1,
                "temperature": 0.0,
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.completion.text"}
        ],
    }


def _image_prediction_digests(predictions: list[dict[str, Any]]) -> list[str]:
    digests: list[str] = []
    for prediction in predictions:
        usage = prediction.get("usage")
        if isinstance(usage, list):
            usage = usage[0] if usage else {}
        if isinstance(usage, Mapping) and isinstance(usage.get("digest"), str):
            digests.append(str(usage["digest"]))
            continue
        result = prediction.get("result")
        if isinstance(result, list):
            result = result[0] if result else {}
        if isinstance(result, Mapping):
            result_usage = result.get("usage")
            if isinstance(result_usage, Mapping) and isinstance(
                result_usage.get("digest"),
                str,
            ):
                digests.append(str(result_usage["digest"]))
    return digests


def _numpy_frame(seed: int) -> Any:
    np = pytest.importorskip("numpy", reason="stock pipeline frame fixtures use numpy")
    return np.full((16, 16, 3), (seed * 53) % 255, dtype=np.uint8)


def _terminate_and_join_pipeline(pipeline: Any) -> None:
    terminate = getattr(pipeline, "terminate", None)
    if callable(terminate):
        try:
            terminate()
        except Exception:
            pass
    join = getattr(pipeline, "join", None)
    if callable(join):
        try:
            join()
        except Exception:
            pass


def _run_pipeline_subprocess(
    workflow_path: Path, video_path: Path, *, load_livepeer_plugin: bool
) -> list[dict[str, Any]]:
    code = """
import json
import logging
import os
import sys
from copy import deepcopy
from livepeer_roboflow.workflow_pipeline import load_workflow_json, run_workflow_pipeline
logging.disable(logging.CRITICAL)
workflow = load_workflow_json(sys.argv[1])
predictions = []
result = run_workflow_pipeline(
    workflow,
    source=sys.argv[2],
    input_entries=('label="subprocess"',),
    load_livepeer_plugin=sys.argv[3] == "1",
    on_prediction=lambda prediction, _frame: predictions.append(deepcopy(prediction)),
)
print(json.dumps({"predictions": predictions, "count": result.prediction_count}, sort_keys=True))
"""
    env = os.environ.copy()
    env.pop("WORKFLOWS_PLUGINS", None)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(workflow_path),
            str(video_path),
            "1" if load_livepeer_plugin else "0",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["count"] == 3
    return payload["predictions"]


def _json_lines(output: str) -> list[dict[str, Any]]:
    lines = [line for line in output.splitlines() if line.strip()]
    assert lines
    return [json.loads(line) for line in lines]


def _status_event_name(update: Any) -> str:
    event_type = getattr(update, "event_type", "")
    return str(getattr(event_type, "name", event_type or ""))


def _status_severity_name(update: Any) -> str:
    severity = getattr(update, "severity", "")
    return str(getattr(severity, "name", severity or ""))


def _status_payload_state(update: Any) -> str:
    payload = getattr(update, "payload", {}) or {}
    if not isinstance(payload, dict):
        return ""
    state = payload.get("new_state")
    return str(getattr(state, "value", getattr(state, "name", state or "")))


def _import_from_names(node: ast.ImportFrom, *, package: str) -> list[str]:
    module = _resolve_import_from_module(node, package=package)
    if node.module:
        return [module]
    return [f"{module}.{alias.name}" for alias in node.names]


def _resolve_import_from_module(node: ast.ImportFrom, *, package: str) -> str:
    if node.level == 0:
        return node.module or ""
    package_parts = package.split(".")
    if node.level > len(package_parts):
        return node.module or ""
    base = package_parts[: len(package_parts) - node.level + 1]
    if node.module:
        base.append(node.module)
    return ".".join(base)


def _package_name_for_path(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = relative.parts
    if path.name == "__init__.py":
        return ".".join(parts)
    return ".".join(parts[:-1])
