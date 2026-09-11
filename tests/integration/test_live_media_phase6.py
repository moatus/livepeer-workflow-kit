from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any, Mapping

import pytest

from livepeer_roboflow.capabilities.bundles import (
    CapabilityBundle,
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    InterfaceProfileDeclaration,
)
from livepeer_roboflow.runtime import CancellationState, LivepeerRuntime, RunLimits
from livepeer_roboflow.ingest import AudioFrame
from livepeer_roboflow_live_media import (
    MeetingFlowConfig,
    StreamingAudioProfile,
    TimelineEvent,
    event_to_jsonl,
    make_fake_capability_runtime,
    make_offline_pipeline_factory,
    normalized_event_families,
    normalized_event_signature,
    run_streaming_fixture_application,
    run_windowed_source_application,
    validate_meeting_flow,
)
import livepeer_roboflow_live_media.cli as live_media_cli
import livepeer_roboflow_live_media.streaming_audio as streaming_audio_module

_PLUGIN_SRC = Path(__file__).resolve().parents[2] / "extensions/moatus-workflows-plugin/src"
if str(_PLUGIN_SRC) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_SRC))


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"


class _Spec004FakeDriver:
    driver_id = "phase6.diarized-stream@v1"

    async def prepare_stream(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> Mapping[str, Any]:
        del deadline
        return dict(inputs)

    async def open_stream(self, application: Any, prepared: Mapping[str, Any]) -> Any:
        return await application.open_stream(prepared)


class _Spec004FakeApplication:
    def __init__(self) -> None:
        self.streams: list[Any] = []

    def status(self) -> Mapping[str, Any]:
        return {
            "connection_type": "persistent_websocket",
            "executable": True,
            "state": "supported_with_application_protocol",
        }

    async def open_stream(self, prepared: Mapping[str, Any]) -> Any:
        assert prepared["connection_type"] == "persistent_websocket"
        from livepeer_roboflow_live_media import FakeStreamingAudioStream

        stream = FakeStreamingAudioStream()
        self.streams.append(stream)
        return stream


def _stream_bundle() -> CapabilityBundle:
    profile = InterfaceProfileDeclaration(
        manifest="phase6-diarized-stream.interface-profile.json",
        app="moatus/audio-diarized-transcription-stream",
        api_profile_id="livepeer.audio-diarized-transcription.websocket@v1",
        offering_id="moatus/audio-diarized-transcription-stream",
        connection_type="persistent_websocket",
    )
    return CapabilityBundle(
        capability_id="audio.diarized_transcription.stream",
        driver_id=_Spec004FakeDriver.driver_id,
        block_type="phase6/audio_diarized_stream@v1",
        providers=("gateway_sdk",),
        profiles=(profile,),
        default_profile_app=profile.app,
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=lambda _profile: _Spec004FakeDriver(),
    )


def _native_video_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
        ],
        "steps": [],
        "outputs": [
            {"type": "JsonField", "name": "ok", "selector": "$inputs.video_metadata"}
        ],
    }


def _audio_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "audio_path", "default_value": ""}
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
            {
                "type": "JsonField",
                "name": "chunks",
                "selector": "$steps.audio.chunks",
            },
            {
                "type": "JsonField",
                "name": "result",
                "selector": "$steps.audio.result",
            },
        ],
    }


def _config(tmp_path: Path, *, mode: str = "windowed") -> MeetingFlowConfig:
    return MeetingFlowConfig(
        source="synthetic-av://aligned",
        video_workflow_path=tmp_path / "video.workflow.json",
        audio_workflow_path=tmp_path / "audio.workflow.json",
        audio_mode=mode,
        provider="gateway_sdk",
        run_id=f"phase6-{mode}",
        session_dir=tmp_path / f"session-{mode}",
        fake_capability_client=True,
        streaming_profile=StreamingAudioProfile(),
    )


def test_phase6_meeting_config_is_policy_only_and_labels_optional_composition(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    report = validate_meeting_flow(config).as_dict()
    serialized_config = json.dumps(report["config"], sort_keys=True)

    assert report["ok"] is True
    assert report["video_host"] == "stock_inference_pipeline"
    assert report["audio_style"] == "windowed_stock_execution_engine"
    assert report["composition_layer"] == "optional_live_media_application_above_stock_hosts"
    for forbidden in (
        "credential",
        "provider_object",
        "runtime_recipe",
        "block_registry",
        "source_capture_block",
        "transport_implementation",
    ):
        assert forbidden not in serialized_config


def test_phase6_public_config_strips_forbidden_runtime_and_secret_fields(
    tmp_path: Path,
) -> None:
    class DirtyConfig(MeetingFlowConfig):
        def as_dict(self) -> dict[str, Any]:
            value = super().as_dict()
            value["credentials"] = {"token": "secret"}
            value["nested"] = {"provider_object": object()}
            value["runtime_recipe"] = {"transport_implementation": "websocket"}
            return value

    report = validate_meeting_flow(
        DirtyConfig(
            source="synthetic-av://aligned",
            video_workflow_path=tmp_path / "video.workflow.json",
            audio_workflow_path=tmp_path / "audio.workflow.json",
            fake_capability_client=True,
        )
    ).as_dict()
    serialized_config = json.dumps(report["config"], sort_keys=True)

    assert "secret" not in serialized_config
    assert "provider_object" not in serialized_config
    assert "runtime_recipe" not in serialized_config
    assert "transport_implementation" not in serialized_config


def test_phase6_public_config_sanitizes_credentialed_source_uri(
    tmp_path: Path,
) -> None:
    report = validate_meeting_flow(
        MeetingFlowConfig(
            source="rtsp://alice:hunter2@cam.local/s1?token=query-secret#frag-secret",
            video_workflow_path=tmp_path / "video.workflow.json",
            audio_workflow_path=tmp_path / "audio.workflow.json",
            fake_capability_client=True,
        )
    ).as_dict()
    serialized = json.dumps(report, sort_keys=True)

    assert report["config"]["source"] == "rtsp://cam.local/s1"
    assert "alice" not in serialized
    assert "hunter2" not in serialized
    assert "token=query-secret" not in serialized
    assert "frag-secret" not in serialized


def test_phase6_public_config_keeps_fixture_source_reference_useful(
    tmp_path: Path,
) -> None:
    report = validate_meeting_flow(_config(tmp_path)).as_dict()

    assert report["config"]["source"] == "synthetic-av://aligned"


def test_phase6_windowed_fixture_runs_without_credentials_and_projects_events(
    tmp_path: Path,
) -> None:
    runtime = make_fake_capability_runtime()
    result = asyncio.run(
        run_windowed_source_application(
            config=_config(tmp_path),
            video_workflow=_native_video_workflow(),
            audio_workflow=_audio_workflow(),
            runtime=runtime,
            pipeline_factory=make_offline_pipeline_factory(),
        )
    )

    event_types = [event.event_type for event in result.events]
    assert event_types.index("media.started") < event_types.index("media.ended")
    assert event_types.index("transcript.segment") < event_types.index("media.summary")
    assert {
        "media.started",
        "visual.prediction",
        "audio.window.completed",
        "transcript.segment",
        "speaker.update",
        "media.ended",
        "media.summary",
    } <= set(event_types)
    assert normalized_event_families(result.events) == (
        "audio_semantics",
        "audio_window",
        "media_lifecycle",
        "summary",
        "visual",
    )
    assert all(
        event_types.index(event_type) < event_types.index("media.ended")
        for event_type in (
            "visual.prediction",
            "audio.window.completed",
            "transcript.segment",
            "speaker.update",
        )
    )
    summary = [event for event in result.events if event.event_type == "media.summary"][-1]
    assert summary.payload["summary_status"] == "degraded"
    assert summary.payload["transcript_excerpt"] == "silence click silence"
    assert "action_items" not in summary.payload
    assert summary.payload["degraded_reason"] == "fixture_or_offline_input"
    assert runtime.close_count == 1
    assert not (tmp_path / "session-windowed" / "audio-windows").exists()


def test_phase6_streaming_contract_same_source_has_same_normalized_families(
    tmp_path: Path,
) -> None:
    application = _Spec004FakeApplication()
    bundle = _stream_bundle()
    runtime = LivepeerRuntime(
        provider="gateway_sdk",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
        ),
        text_client=object(),
        audio_transcription_client=object(),
        image_analysis_client=object(),
        application_clients={_Spec004FakeDriver.driver_id: application},
        extra_bundles=(bundle,),
    )
    windowed = asyncio.run(
        run_windowed_source_application(
            config=_config(tmp_path, mode="windowed"),
            video_workflow=_native_video_workflow(),
            audio_workflow=_audio_workflow(),
            runtime=make_fake_capability_runtime(),
            pipeline_factory=make_offline_pipeline_factory(),
        )
    )
    streaming = asyncio.run(
        run_streaming_fixture_application(
            config=_config(tmp_path, mode="stream"),
            video_workflow=_native_video_workflow(),
            runtime=runtime,
            pipeline_factory=make_offline_pipeline_factory(),
            extra_bundles=(bundle,),
        )
    )

    assert normalized_event_families(windowed.events) == (
        "audio_semantics",
        "audio_window",
        "media_lifecycle",
        "summary",
        "visual",
    )
    assert normalized_event_families(streaming.events) == (
        "audio_semantics",
        "media_lifecycle",
        "summary",
        "visual",
    )
    assert _semantic_event_types(streaming.events) == _semantic_event_types(windowed.events)
    assert any(
        item[1] == "audio.window.completed"
        for item in normalized_event_signature(windowed.events)
    )
    assert not any(
        item[1] == "audio.window.completed"
        for item in normalized_event_signature(streaming.events)
    )
    assert any(event.event_type == "speaker.update" for event in streaming.events)
    assert len(application.streams) == 1
    assert runtime.close_count == 1


def test_phase6_stock_host_windowed_fixture_without_credentials_projects_jsonl(
    tmp_path: Path,
    capsys: Any,
) -> None:
    runtime = make_fake_capability_runtime()
    result = asyncio.run(
        run_windowed_source_application(
            config=_config(tmp_path),
            video_workflow=_native_video_workflow(),
            audio_workflow=_audio_workflow(),
            runtime=runtime,
        )
    )

    visual = [event for event in result.events if event.event_type == "visual.prediction"]
    assert visual
    roboflow_payload = visual[0].payload["roboflow"]
    prediction = roboflow_payload["prediction"]
    assert "ok" in prediction
    assert "frame_timestamp" in prediction["ok"]
    assert "video_identifier" in prediction["ok"]
    assert all(json.loads(event_to_jsonl(event)) for event in result.events)
    assert runtime.close_count == 1


def test_phase6_cli_real_stock_host_serializes_file_and_stdout_jsonl(
    tmp_path: Path,
    capsys: Any,
) -> None:
    video = tmp_path / "video.workflow.json"
    audio = tmp_path / "audio.workflow.json"
    output = tmp_path / "events.jsonl"
    video.write_text(json.dumps(_native_video_workflow()), encoding="utf-8")
    audio.write_text(json.dumps(_audio_workflow()), encoding="utf-8")

    validate_rc = live_media_cli.main(
        [
            "synthetic-av://aligned",
            str(video),
            "--audio-workflow",
            str(audio),
            "--fake-capability-client",
            "--validate-only",
        ]
    )
    validate_report = json.loads(capsys.readouterr().out)

    run_rc = live_media_cli.main(
        [
            "synthetic-av://aligned",
            str(video),
            "--audio-workflow",
            str(audio),
            "--fake-capability-client",
            "--jsonl-output",
            str(output),
        ]
    )
    run_report = json.loads(capsys.readouterr().out)
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]

    assert validate_rc == 0
    assert validate_report["ok"] is True
    assert validate_report["audio_style"] == "windowed_stock_execution_engine"
    assert run_rc == 0
    assert run_report["ok"] is True
    assert {row["event_type"] for row in rows} >= {
        "visual.prediction",
        "transcript.segment",
        "media.summary",
    }
    assert any(
        row["event_type"] == "visual.prediction"
        and "frame_timestamp" in row["payload"]["roboflow"]["prediction"]["ok"]
        for row in rows
    )

    stdout_rc = live_media_cli.main(
        [
            "synthetic-av://aligned",
            str(video),
            "--audio-workflow",
            str(audio),
            "--fake-capability-client",
        ]
    )
    stdout_capture = capsys.readouterr()
    stdout_lines = [
        json.loads(line) for line in stdout_capture.out.splitlines() if line.startswith("{")
    ]
    assert stdout_rc == 0
    assert stdout_lines[0]["ok"] is True
    assert "Traceback" not in stdout_capture.err
    assert any(row.get("event_type") == "visual.prediction" for row in stdout_lines[1:])


def test_phase6_cli_stream_fake_capability_client_uses_persistent_stream_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    video = tmp_path / "video.workflow.json"
    output = tmp_path / "stream-events.jsonl"
    video.write_text(json.dumps(_native_video_workflow()), encoding="utf-8")
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "moatus_workflows_plugin")

    rc = live_media_cli.main(
        [
            "synthetic-av://aligned",
            str(video),
            "--audio-mode",
            "stream",
            "--fake-capability-client",
            "--offline-fixture-host",
            "--jsonl-output",
            str(output),
        ]
    )

    report = json.loads(capsys.readouterr().out)
    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    event_types = {row["event_type"] for row in rows}

    assert rc == 0
    assert report["ok"] is True
    assert report["audio_style"] == "persistent_capability_stream"
    assert event_types >= {
        "media.started",
        "visual.prediction",
        "transcript.segment",
        "speaker.update",
    }
    assert any(
        row["event_type"] == "transcript.segment"
        and row["payload"].get("text") == "click"
        for row in rows
    )


def test_phase6_stream_mode_rejects_runtime_without_open_stream_before_source_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "moatus_workflows_plugin")

    class RegistryMustNotOpen:
        def open_media_session(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("source acquisition must not happen")

    with pytest.raises(
        streaming_audio_module.LiveMediaApplicationError,
        match="persistent streaming capability entrypoint",
    ):
        asyncio.run(
            streaming_audio_module.run_streaming_source_application(
                run_id="missing-stream-entrypoint",
                source="https://www.twitch.tv/channel",
                video_workflow=_native_video_workflow(),
                runtime=object(),
                streaming_profile=StreamingAudioProfile(),
                session_dir=tmp_path,
                registry=RegistryMustNotOpen(),
            )
        )


def test_phase6_cli_stream_runtime_preflight_prints_not_ok_without_source_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
) -> None:
    video = tmp_path / "video.workflow.json"
    video.write_text(json.dumps(_native_video_workflow()), encoding="utf-8")
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "moatus_workflows_plugin")
    runtime_options: dict[str, Any] = {}

    def create_runtime(**kwargs: Any) -> object:
        runtime_options.update(kwargs)
        return object()

    monkeypatch.setattr(live_media_cli, "create_livepeer_runtime", create_runtime)

    def fail_registry(_source: str) -> Any:
        raise AssertionError("source registry must not be opened")

    monkeypatch.setattr(live_media_cli, "_registry_for_source", fail_registry)

    rc = live_media_cli.main(
        [
            "https://www.twitch.tv/channel",
            str(video),
            "--audio-mode",
            "stream",
            "--allow-unpriced-gateway-spend",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert report["ok"] is False
    assert report["reason"] == (
        "runtime does not expose a persistent streaming capability entrypoint"
    )
    assert report["source_adapter"] == "runtime_preflight"
    assert runtime_options["allow_unpriced_gateway_spend"] is True


def test_phase6_cli_binds_direct_endpoint_client_before_source_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    video = tmp_path / "video.workflow.json"
    video.write_text(json.dumps(_native_video_workflow()), encoding="utf-8")
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "moatus_workflows_plugin")
    runtime_options: dict[str, Any] = {}

    def create_runtime(**kwargs: Any) -> object:
        runtime_options.update(kwargs)
        return object()

    monkeypatch.setattr(live_media_cli, "create_livepeer_runtime", create_runtime)

    def fail_registry(_source: str) -> Any:
        raise AssertionError("source registry must not be opened")

    monkeypatch.setattr(live_media_cli, "_registry_for_source", fail_registry)

    rc = live_media_cli.main(
        [
            "https://www.twitch.tv/channel",
            str(video),
            "--audio-mode",
            "stream",
            "--provider",
            "endpoint",
            "--audio-application",
            "nemo-diarized-asr",
            "--audio-endpoint-url",
            "http://192.168.4.147:8080",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert report["reason"] == (
        "runtime does not expose a persistent streaming capability entrypoint"
    )
    assert runtime_options["provider"] == "endpoint"
    clients = runtime_options["application_clients"]
    assert len(clients) == 1
    client = next(iter(clients.values()))
    assert client.application == "nemo-diarized-asr"
    assert client.status()["state"] == "direct_endpoint_configured"


def test_phase6_missing_stream_entrypoint_is_not_paid_work_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "moatus_workflows_plugin")
    app = streaming_audio_module.LiveMediaStreamingApplication(
        run_id="missing-entrypoint",
        runtime=object(),
    )
    first_frame = AudioFrame(
        source_id="source",
        sequence=0,
        start_ns=0,
        end_ns=80_000_000,
        discontinuity_id=0,
        pcm=b"\0" * 320,
        sample_rate=16_000,
        channels=1,
        sample_format="pcm_s16le",
    )

    with pytest.raises(
        streaming_audio_module.LiveMediaApplicationError,
        match="persistent streaming capability entrypoint",
    ):
        asyncio.run(app._open_stream(StreamingAudioProfile(), first_frame))

    assert app._paid_work_started is False


def test_phase6_jsonl_serializer_projects_nested_datetime_iso8601() -> None:
    event = TimelineEvent(
        schema_version="livepeer.live_media.event.v1",
        run_id="phase6-jsonl",
        source_id="source",
        timeline_id="timeline",
        discontinuity_id=0,
        event_sequence=0,
        event_type="visual.prediction",
        start_ns=0,
        end_ns=1,
        state="final",
        payload={
            "roboflow": {
                "prediction": {
                    "ok": {
                        "frame_timestamp": datetime(
                            2026, 8, 24, 12, 0, tzinfo=timezone.utc
                        )
                    }
                }
            }
        },
    )

    row = json.loads(event_to_jsonl(event))

    assert row["payload"]["roboflow"]["prediction"]["ok"]["frame_timestamp"] == (
        "2026-08-24T12:00:00Z"
    )


def test_phase6_jsonl_serializer_stringifies_remaining_unknown_values() -> None:
    class Marker:
        def __str__(self) -> str:
            return "phase6-marker"

    marker = Marker()
    event = _event("transcript.segment", 0, 0, 1, {"marker": marker})

    row = json.loads(event_to_jsonl(event))

    assert row["payload"]["marker"] == "phase6-marker"


def test_phase6_untimed_media_error_sorts_after_timed_predictions() -> None:
    events = (
        _event("media.started", 0, None, None, {}, sequence=0),
        _event("media.error", 0, None, None, {"message": "late"}, sequence=3),
        _event("visual.prediction", 0, 10, 20, {"roboflow": {"ok": True}}, sequence=1),
        _event("media.ended", 0, None, None, {}, sequence=4),
        _event("media.summary", 0, None, None, {"summary_status": "degraded"}, sequence=5),
    )

    meeting_order = [item[1] for item in normalized_event_signature(events)]
    streaming_order = [
        event.event_type for event in streaming_audio_module._normalized_event_order(events)
    ]

    assert meeting_order == [
        "media.started",
        "visual.prediction",
        "media.error",
        "media.ended",
        "media.summary",
    ]
    assert streaming_order == meeting_order


def test_phase6_summary_is_partitioned_by_discontinuity() -> None:
    events = (
        _event("transcript.segment", 0, 0, 1, {"text": "before"}),
        _event("media.discontinuity", 1, 2, 2, {"reason": "fixture"}),
        _event("transcript.segment", 1, 3, 4, {"text": "after"}),
        _event("media.ended", 1, 2, 2, {}),
    )

    summarized = [
        event for event in __import__("livepeer_roboflow_live_media").append_media_summary(events)
        if event.event_type == "media.summary"
    ]

    assert [event.discontinuity_id for event in summarized] == [0, 1]
    assert summarized[0].payload["transcript_excerpt"] == "before"
    assert summarized[1].payload["transcript_excerpt"] == "after"
    assert summarized[-1].event_sequence > events[-1].event_sequence


def test_phase6_core_hosts_remain_run_and_stream_only() -> None:
    from livepeer_roboflow import cli

    parser = cli.build_parser()
    subparsers_action = next(
        action for action in parser._actions if getattr(action, "choices", None)
    )
    commands = set(subparsers_action.choices)

    assert {"run", "stream"} <= commands
    for retired in ("meeting", "live-media", "session-run", "coordinator"):
        assert retired not in commands


def _semantic_event_types(events: tuple[TimelineEvent, ...]) -> set[str]:
    return {
        event.event_type
        for event in events
        if event.event_type
        in {"media.started", "visual.prediction", "transcript.segment", "speaker.update", "media.summary"}
    }


def _event(
    event_type: str,
    discontinuity_id: int,
    start_ns: int | None,
    end_ns: int | None,
    payload: Mapping[str, Any],
    *,
    sequence: int | None = None,
) -> TimelineEvent:
    return TimelineEvent(
        schema_version="livepeer.live_media.event.v1",
        run_id="phase6-summary",
        source_id="source",
        timeline_id="timeline",
        discontinuity_id=discontinuity_id,
        event_sequence=discontinuity_id if sequence is None else sequence,
        event_type=event_type,
        start_ns=start_ns,
        end_ns=end_ns,
        state="final",
        payload=payload,
    )
