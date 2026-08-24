"""Stock InferencePipeline integration tests for the Spec 005 video binding.

Extracted from the pre-split ``test_stock_inference_pipeline.py`` monolith
when Spec 006 sharded that suite; covers the Roboflow video-binding producer
path, PyAV finite-file binding, and source-restart discontinuity behavior.
"""

from __future__ import annotations

import asyncio
from fractions import Fraction
from pathlib import Path
import threading
import time
from typing import Any

import pytest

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
from tests.support.stock_pipeline import (
    _native_pipeline_workflow,
    _numpy_frame,
    _status_event_name,
    _status_payload_state,
    _terminate_and_join_pipeline,
)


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


