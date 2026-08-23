from pathlib import Path
from typing import Any

import pytest

from roboflow_livepeer_blocks.ingest import RollingSegment
from roboflow_livepeer_blocks.streaming import (
    LivepeerStreamingEvent,
    LivepeerStreamingSessionConfig,
    LivepeerStreamingSessionRunner,
    LivepeerVDONinjaAudioSegmentSource,
)


class FakeEngine:
    def __init__(self, output: Any = None, error: Exception | None = None) -> None:
        self.output = output if output is not None else {"actual_units": 3}
        self.error = error
        self.runtime_parameters: list[dict[str, Any]] = []

    def run(self, *, runtime_parameters: dict[str, Any]) -> Any:
        self.runtime_parameters.append(runtime_parameters)
        if self.error is not None:
            raise self.error
        return self.output


class FakeStreamSource:
    stream_id = "stream_abc"

    def __init__(
        self,
        *,
        segments: list[RollingSegment] | None = None,
        open_error: Exception | None = None,
    ) -> None:
        self._segments = segments or []
        self.open_error = open_error
        self.open_calls = 0
        self.segments_calls = 0
        self.stop_calls = 0
        self.close_calls = 0

    def open(self) -> None:
        self.open_calls += 1
        if self.open_error is not None:
            raise self.open_error

    def segments(self) -> list[RollingSegment]:
        self.segments_calls += 1
        return self._segments

    def stop(self) -> None:
        self.stop_calls += 1

    def close(self) -> None:
        self.close_calls += 1


def _segment(tmp_path: Path, index: int = 0) -> RollingSegment:
    return RollingSegment(
        index=index,
        stream_id="stream_abc",
        recording_path=tmp_path / f"segment-{index}.webm",
        audio_path=tmp_path / f"segment-{index}.wav",
        log_path=tmp_path / f"segment-{index}.log",
        started_at_epoch=10.0,
        completed_at_epoch=11.5,
        requested_duration_seconds=2.0,
        audio_duration_seconds=1.5,
    )


def _runner(
    *,
    stream_source: FakeStreamSource | None = None,
    session_config: LivepeerStreamingSessionConfig | None = None,
) -> LivepeerStreamingSessionRunner:
    return LivepeerStreamingSessionRunner(
        workflow_definition={"version": "1.0", "steps": []},
        init_parameters={},
        stream_source=stream_source or FakeStreamSource(),
        session_config=session_config
        or LivepeerStreamingSessionConfig(session_id="session_test"),
    )


def _queued_event_types(runner: LivepeerStreamingSessionRunner) -> list[str]:
    return [event.event_type for event in list(runner._events.queue)]


def test_streaming_config_rejects_invalid_queue_and_audio_windows():
    default_config = LivepeerStreamingSessionConfig()

    assert default_config.session_id.startswith("session_")
    assert default_config.backpressure_policy == "block"
    assert default_config.source_reconnect_policy == "none"
    assert default_config.runner_mode == "livepeer-vdo-audio"

    with pytest.raises(ValueError, match="max_queue_size must be positive"):
        LivepeerStreamingSessionConfig(max_queue_size=0)
    with pytest.raises(ValueError, match="audio_chunk_seconds must be positive"):
        LivepeerStreamingSessionConfig(audio_chunk_seconds=0)
    with pytest.raises(ValueError, match="overlap_seconds must not be negative"):
        LivepeerStreamingSessionConfig(audio_chunk_overlap_seconds=-0.1)


def test_streaming_event_serializes_payload_without_normalization():
    event = LivepeerStreamingEvent(
        event_type="source.audio_chunk",
        session_id="session_test",
        stream_id="stream_abc",
        segment_id="stream_abc:0",
        segment_index=0,
        timestamp=123.4,
        payload={"path": "/tmp/audio.wav"},
    )

    assert event.as_dict() == {
        "event_type": "source.audio_chunk",
        "session_id": "session_test",
        "stream_id": "stream_abc",
        "segment_id": "stream_abc:0",
        "segment_index": 0,
        "timestamp": 123.4,
        "payload": {"path": "/tmp/audio.wav"},
    }


def test_vdo_audio_segment_source_records_bounded_segments(monkeypatch, tmp_path: Path):
    calls: list[dict[str, Any]] = []

    def fake_record_vdo_segment(**kwargs: Any) -> RollingSegment:
        calls.append(kwargs)
        return _segment(tmp_path, index=kwargs["segment_index"])

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.streaming.record_vdo_segment",
        fake_record_vdo_segment,
    )
    source = LivepeerVDONinjaAudioSegmentSource(
        source="https://vdo.ninja/?view=stream_abc",
        output_dir=tmp_path,
        segment_duration_seconds=5.0,
        startup_seconds=1.5,
        password="bridge-password",
        signaling_server="wss://bridge.test:9443",
        buffer_ms=250,
        audio_only=True,
        max_segments=2,
        raspberry_ninja_path=tmp_path / "publish.py",
    )

    source.open()
    segments = list(source.segments())

    assert source.stream_id == "stream_abc"
    assert [segment.index for segment in segments] == [0, 1]
    assert [call["startup_seconds"] for call in calls] == [1.5, 0.0]
    assert calls[0] | {"segment_index": 1, "startup_seconds": 0.0} == calls[1]


def test_vdo_audio_segment_source_rejects_invalid_bounds_and_stops(tmp_path: Path):
    with pytest.raises(ValueError, match="max_segments must be positive"):
        LivepeerVDONinjaAudioSegmentSource(
            source="https://vdo.ninja/?view=stream_abc",
            output_dir=tmp_path,
            max_segments=0,
        )

    source = LivepeerVDONinjaAudioSegmentSource(
        source="https://vdo.ninja/?view=stream_abc",
        output_dir=tmp_path,
    )

    source.close()

    assert list(source.segments()) == []


def test_runner_init_supplies_default_session_config():
    runner = LivepeerStreamingSessionRunner.init(
        workflow_definition={"version": "1.0", "steps": []},
        stream_source=FakeStreamSource(),
    )

    assert runner.init_parameters == {}
    assert runner.session_config.session_id.startswith("session_")
    assert runner.session_config.backpressure_policy == "block"


def test_runner_start_join_events_and_close_cover_session_lifecycle(tmp_path: Path):
    source = FakeStreamSource(segments=[_segment(tmp_path)])
    config = LivepeerStreamingSessionConfig(
        session_id="session_lifecycle",
        max_segment_latency_seconds=2.5,
        artifact_root=str(tmp_path),
        emit_billing_events=False,
        source_reconnect_policy="manual",
        runner_mode="unit-test",
    )
    runner = LivepeerStreamingSessionRunner.init(
        workflow_definition={"version": "1.0", "steps": []},
        init_parameters={"init": "value"},
        stream_source=source,
        session_config=config,
        workflow_runtime_parameters={"tenant_id": "tenant_1"},
    )
    runner._execution_engine = FakeEngine(output={"text": "done"})

    runner.pause()
    assert runner._pause_requested.is_set()
    runner.resume()
    assert not runner._pause_requested.is_set()

    runner.start()
    runner.join(timeout=2.0)

    assert runner._thread is not None
    assert not runner._thread.is_alive()
    assert source.open_calls == 1
    assert source.segments_calls == 1
    assert source.close_calls == 1
    events = list(runner.events())
    assert [event.event_type for event in events] == [
        "session.started",
        "source.connected",
        "source.audio_chunk",
        "artifact.created",
        "artifact.created",
        "artifact.created",
        "workflow.output",
        "session.ended",
    ]
    assert events[0].payload["config"] == {
        "session_id": "session_lifecycle",
        "backpressure_policy": "block",
        "max_queue_size": 64,
        "audio_chunk_seconds": 30.0,
        "audio_chunk_overlap_seconds": 0.0,
        "max_segment_latency_seconds": 2.5,
        "artifact_root": str(tmp_path),
        "emit_billing_events": False,
        "stop_on_step_error": True,
        "source_reconnect_policy": "manual",
        "runner_mode": "unit-test",
    }
    workflow_event = events[-2]
    assert workflow_event.payload["runtime_parameters"]["tenant_id"] == "tenant_1"
    assert events[-1].payload == {"stopped": False}


def test_runner_processes_segment_and_emits_workflow_and_billing_events(
    tmp_path: Path,
):
    runner = _runner()
    engine = FakeEngine(output=[{"actual_units": 9, "text": "hello"}])

    runner._process_segment(engine=engine, segment=_segment(tmp_path))

    assert engine.runtime_parameters == [
        {
            "audio_path": str(tmp_path / "segment-0.wav"),
            "stream_id": "stream_abc",
            "segment_id": "stream_abc:0",
            "segment_index": 0,
            "segment_started_at_epoch": 10.0,
            "segment_completed_at_epoch": 11.5,
            "audio_duration_seconds": 1.5,
        }
    ]
    assert _queued_event_types(runner) == [
        "source.audio_chunk",
        "artifact.created",
        "artifact.created",
        "artifact.created",
        "workflow.output",
        "billing.usage",
    ]
    assert list(runner._events.queue)[-1].payload == {"actual_units": 9}


def test_runner_stops_source_after_step_error_when_configured(tmp_path: Path):
    source = FakeStreamSource()
    runner = _runner(stream_source=source)

    runner._process_segment(
        engine=FakeEngine(error=RuntimeError("step failed")),
        segment=_segment(tmp_path),
    )

    assert source.stop_calls == 1
    event = list(runner._events.queue)[-1]
    assert event.event_type == "error"
    assert event.payload == {"error_type": "RuntimeError", "message": "step failed"}


def test_runner_backpressure_drop_policies_are_explicit():
    drop_newest = _runner(
        session_config=LivepeerStreamingSessionConfig(
            session_id="drop_newest",
            max_queue_size=1,
            backpressure_policy="drop_newest",
        )
    )
    drop_newest._emit("first")
    drop_newest._emit("second")

    drop_oldest = _runner(
        session_config=LivepeerStreamingSessionConfig(
            session_id="drop_oldest",
            max_queue_size=1,
            backpressure_policy="drop_oldest",
        )
    )
    drop_oldest._emit("first")
    drop_oldest._emit("second")

    assert _queued_event_types(drop_newest) == ["first"]
    assert _queued_event_types(drop_oldest) == ["second"]


def test_runner_unknown_backpressure_policy_fails_closed():
    runner = _runner(
        session_config=LivepeerStreamingSessionConfig(
            session_id="unknown_policy",
            backpressure_policy="discard",
        )
    )

    with pytest.raises(ValueError, match="Unknown backpressure policy: discard"):
        runner._emit("event")
