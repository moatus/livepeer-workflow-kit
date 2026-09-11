from __future__ import annotations

import asyncio
from collections import deque
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import threading
import time
from typing import Any, AsyncIterator, Mapping, Sequence

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.bundles import (
    CapabilityBundle,
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    InterfaceProfileDeclaration,
)
from livepeer_roboflow.runtime import CancellationState, LivepeerRuntime, RunLimits
import livepeer_roboflow.runtime as runtime_module
from livepeer_roboflow.capabilities.gateway_sdk import (
    GATEWAY_SIGNER_HEADERS_ENV,
    GATEWAY_SIGNER_URL_ENV,
)
from livepeer_roboflow.ingest import (
    AudioFrame,
    MediaStatus,
    RoboflowVideoBinding,
    RoboflowVideoFrameProducer,
    SourceResolutionError,
    SourceAdapterRegistry,
    SourceContext,
    SyntheticAvAdapter,
    TimedVideoFrame,
    VideoFrameTiming,
)
import livepeer_roboflow_live_media.streaming_audio as streaming_audio
import livepeer_roboflow_live_media.meeting as meeting_module
from livepeer_roboflow_live_media import (
    DirectEndpointApplicationClient,
    LiveMediaApplicationError,
    LiveMediaStreamingApplication,
    StreamingAudioProfile,
    TimelineEvent,
    event_to_jsonl,
    run_streaming_source_application,
)
import livepeer_roboflow_live_media.cli as live_media_cli

_PLUGIN_SRC = Path(__file__).resolve().parents[2] / "extensions/moatus-workflows-plugin/src"
if str(_PLUGIN_SRC) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_SRC))

from moatus_workflows_plugin.drivers import (  # noqa: E402
    MoatusAudioDiarizedStreamingDriver,
    MoatusAudioProtocolError,
)


class _Runtime:
    def __init__(self) -> None:
        self.close_count = 0

    async def aclose(self) -> None:
        self.close_count += 1


class _Spec004FakeDriver:
    driver_id = "test.diarized-stream@v1"

    async def prepare_stream(self, inputs: Mapping[str, Any], *, deadline: float) -> Mapping[str, Any]:
        del deadline
        return dict(inputs)

    async def open_stream(self, application: Any, prepared: Mapping[str, Any]) -> "_FakeStream":
        return await application.open_stream(prepared)


class _Spec004FakeApplication:
    def __init__(self) -> None:
        self.streams: list[_FakeStream] = []

    def status(self) -> Mapping[str, Any]:
        return {
            "connection_type": "persistent_websocket",
            "executable": True,
            "state": "supported_with_application_protocol",
        }

    async def open_stream(self, prepared: Mapping[str, Any]) -> "_FakeStream":
        assert prepared["connection_type"] == "persistent_websocket"
        stream = _FakeStream()
        self.streams.append(stream)
        return stream


class _FakeStream:
    def __init__(self, *, click_ns: int = 80_000_000) -> None:
        self.click_ns = click_ns
        self.sent: list[AudioFrame] = []
        self.finish_count = 0
        self.close_count = 0
        self._queue: asyncio.Queue[Mapping[str, Any] | None] = asyncio.Queue()

    async def send(self, item: Any) -> None:
        frame = item
        assert isinstance(frame, AudioFrame)
        self.sent.append(frame)
        relative_start = (frame.start_ns - self.sent[0].start_ns) / 1_000_000_000
        relative_end = (frame.end_ns - self.sent[0].start_ns) / 1_000_000_000
        if frame.metadata.get("fixture_event") == "click" or frame.start_ns == self.click_ns:
            await self._queue.put(
                {
                    "event_type": "transcript.segment",
                    "start": relative_start,
                    "end": relative_end,
                    "final": False,
                    "payload": {"text": "click", "fixture_event": "click"},
                }
            )
            await self._queue.put(
                {
                    "event_type": "speaker.update",
                    "start": relative_start,
                    "end": relative_end,
                    "final": False,
                    "payload": {"speaker": "speaker-1", "confidence": 0.9},
                }
            )
        else:
            await self._queue.put(
                {
                    "event_type": "transcript.segment",
                    "start": relative_start,
                    "end": relative_end,
                    "final": False,
                    "payload": {"text": "silence"},
                }
            )

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def _iter() -> AsyncIterator[Mapping[str, Any]]:
            while True:
                item = await self._queue.get()
                if item is None:
                    return
                yield item

        return _iter()

    async def finish(self) -> None:
        self.finish_count += 1
        await self._queue.put(None)

    async def aclose(self) -> None:
        self.close_count += 1
        await self._queue.put(None)


class _MoatusFakeWebSocket:
    def __init__(self, *, mode: str = "normal") -> None:
        self.mode = mode
        self.uri = ""
        self.sent_binary_count = 0
        self.sent_finish_count = 0
        self.enter_count = 0
        self.close_count = 0
        self.active_recv_count = 0
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        if mode != "no_snapshot":
            self._events.put_nowait(
                {"event_type": "session.snapshot", "session_id": "stream-1"}
            )
        if mode == "malformed":
            self._events.put_nowait("{")

    async def __aenter__(self) -> "_MoatusFakeWebSocket":
        self.enter_count += 1
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        self.close_count += 1

    async def send(self, value: str | bytes) -> None:
        if isinstance(value, bytes):
            self.sent_binary_count += 1
            if self.sent_binary_count == 3:
                self._events.put_nowait(
                    {
                        "event_type": "transcript.segment",
                        "start": 0.0,
                        "end": 0.24,
                        "final": False,
                        "payload": {"text": "hello"},
                    }
                )
                self._events.put_nowait(
                    {
                        "event_type": "speaker.update",
                        "start": 0.0,
                        "end": 0.24,
                        "final": False,
                        "payload": {"speaker": "speaker-1"},
                    }
                )
            return
        message = json.loads(value)
        if message.get("type") == "finish":
            self.sent_finish_count += 1
            if self.mode == "never_finish":
                return
            self._events.put_nowait(
                {
                    "event_type": "transcript.session.finished",
                    "session_id": "stream-1",
                    "duration_seconds": 0.24,
                }
            )

    async def recv(self) -> str:
        if self.mode == "disconnect" and self._events.empty():
            raise ConnectionError("fake disconnect")
        self.active_recv_count += 1
        try:
            item = await self._events.get()
        finally:
            self.active_recv_count -= 1
        if isinstance(item, str):
            return item
        return json.dumps(item)


class _MoatusFakeConnector:
    def __init__(self, websocket: _MoatusFakeWebSocket) -> None:
        self.websocket = websocket
        self.calls: list[dict[str, Any]] = []

    def __call__(self, uri: str, **kwargs: Any) -> _MoatusFakeWebSocket:
        self.calls.append({"uri": uri, **kwargs})
        self.websocket.uri = uri
        return self.websocket


class _MoatusFakePersistentApplication:
    def __init__(self) -> None:
        self.open_count = 0
        self.release_count = 0
        self.operation_timeouts: list[float] = []

    def status(self) -> Mapping[str, Any]:
        return {
            "connection_type": "persistent_websocket",
            "executable": True,
            "state": "supported_with_application_protocol",
        }

    async def open_persistent_websocket(
        self,
        *,
        protocol: Any,
        operation_timeout_seconds: float,
    ) -> Mapping[str, Any]:
        self.open_count += 1
        self.operation_timeouts.append(operation_timeout_seconds)
        try:
            return await protocol(
                SimpleNamespace(app_url="https://runner.invalid/app"),
                operation_timeout_seconds,
            )
        finally:
            self.release_count += 1


class _GatewayFakeSession:
    def __init__(self) -> None:
        self.app_url = "https://runner.invalid/app"
        self.close_count = 0

    async def aclose(self) -> None:
        self.close_count += 1


class _GatewayFakeSDK:
    def __init__(self) -> None:
        self.reserve_calls: list[Mapping[str, Any]] = []
        self.sessions: list[_GatewayFakeSession] = []

    async def reserve_session(self, **kwargs: Any) -> _GatewayFakeSession:
        self.reserve_calls.append(dict(kwargs))
        session = _GatewayFakeSession()
        self.sessions.append(session)
        return session


def _stream_bundle() -> CapabilityBundle:
    profile = InterfaceProfileDeclaration(
        manifest="test-diarized-stream.interface-profile.json",
        app="moatus/audio-diarized-transcription-stream",
        api_profile_id="livepeer.audio-diarized-transcription.websocket@v1",
        offering_id="moatus/audio-diarized-transcription-stream",
        connection_type="persistent_websocket",
    )
    return CapabilityBundle(
        capability_id="audio.diarized_transcription.stream",
        driver_id=_Spec004FakeDriver.driver_id,
        block_type="test/audio_diarized_stream@v1",
        providers=("gateway_sdk",),
        profiles=(profile,),
        default_profile_app=profile.app,
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=lambda _profile: _Spec004FakeDriver(),
    )


def _moatus_gateway_bundle(driver: MoatusAudioDiarizedStreamingDriver) -> CapabilityBundle:
    profile = InterfaceProfileDeclaration(
        manifest="moatus-diarized-stream.interface-profile.json",
        app="moatus/audio-diarized-transcription-stream",
        api_profile_id="livepeer.audio-diarized-transcription.websocket@v1",
        offering_id="moatus/audio-diarized-transcription-stream",
        connection_type="persistent_websocket",
    )
    return CapabilityBundle(
        capability_id="audio.diarized_transcription.stream",
        driver_id=driver.driver_id,
        block_type="test/moatus_diarized_stream@v1",
        providers=("gateway_sdk",),
        profiles=(profile,),
        default_profile_app=profile.app,
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=lambda _profile: driver,
    )


class _Pipeline:
    start_count = 0
    terminate_count = 0
    join_count = 0

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self._done = threading.Event()
        self._terminated = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, *, use_main_thread: bool) -> None:
        assert use_main_thread is False
        type(self).start_count += 1

        def run() -> None:
            producer = self.kwargs["video_reference"]()
            try:
                frame_id = 0
                while not self._terminated.is_set() and producer.grab():
                    ok, _image = producer.retrieve()
                    assert ok
                    frame_id += 1
                    self.kwargs["on_prediction"](
                        {"frame_id": frame_id},
                        SimpleNamespace(frame_id=frame_id),
                    )
            finally:
                producer.release()
                self._done.set()

        self._thread = threading.Thread(target=run, name="phase5-video-host")
        self._thread.start()

    def terminate(self) -> None:
        self._terminated.set()
        type(self).terminate_count += 1

    def join(self) -> None:
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        type(self).join_count += 1


def _context(tmp_path: Path) -> SourceContext:
    return SourceContext(
        session_id="phase5",
        session_dir=tmp_path,
        source_id="source-a",
        timebase={
            "kind": "media",
            "timeline_id": "timeline-phase5",
            "origin_utc": "2026-08-23T00:00:00Z",
        },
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


def _run_streaming(
    tmp_path: Path,
    *,
    source: str = "synthetic-av://aligned",
) -> tuple[Any, _Runtime, list[_FakeStream], list[Any], Any]:
    adapter = SyntheticAvAdapter()
    session = adapter.open(source, _context(tmp_path))
    assert session.video is not None
    assert session.audio is not None
    runtime = _Runtime()
    streams: list[_FakeStream] = []
    emitted: list[Any] = []
    _Pipeline.start_count = 0
    _Pipeline.terminate_count = 0
    _Pipeline.join_count = 0

    async def stream_factory(
        _profile: StreamingAudioProfile, _first_frame: AudioFrame
    ) -> _FakeStream:
        stream = _FakeStream()
        streams.append(stream)
        return stream

    app = LiveMediaStreamingApplication(
        run_id="phase5",
        runtime=runtime,
        stream_factory=stream_factory,
        extra_bundles=(_stream_bundle(),),
    )
    result = asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            streaming_profile=StreamingAudioProfile(),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=lambda **kwargs: _Pipeline(**kwargs),
            min_video_predictions=3,
            on_event=emitted.append,
        )
    )
    return result, runtime, streams, emitted, session


async def _open_moatus_stream(
    *,
    mode: str = "normal",
    operation_timeout_seconds: float = 0.01,
) -> tuple[Any, _MoatusFakePersistentApplication, _MoatusFakeWebSocket]:
    websocket = _MoatusFakeWebSocket(mode=mode)
    driver = MoatusAudioDiarizedStreamingDriver(
        websocket_connector=_MoatusFakeConnector(websocket)
    )
    prepared = await driver.prepare_stream(
        {
            "sample_rate": 16_000,
            "channels": 1,
            "sample_format": "pcm_s16le",
            "frame_bytes": 1_280,
            "operation_timeout_seconds": operation_timeout_seconds,
        },
        deadline=time.monotonic() + 0.02,
    )
    application = _MoatusFakePersistentApplication()
    stream = await driver.open_stream(application, prepared)
    return stream, application, websocket


def test_moatus_persistent_stream_survives_idle_operation_timeout_and_emits_before_finish() -> None:
    async def scenario() -> tuple[list[Mapping[str, Any]], Any, Any]:
        stream, application, websocket = await _open_moatus_stream()
        events = stream.events()
        snapshot = await asyncio.wait_for(events.__anext__(), timeout=1)
        assert snapshot["event_type"] == "session.snapshot"

        await asyncio.sleep(0.05)
        for _ in range(3):
            await stream.send(SimpleNamespace(pcm=b"\x01\x00" * 640))

        before_finish = [
            await asyncio.wait_for(events.__anext__(), timeout=1),
            await asyncio.wait_for(events.__anext__(), timeout=1),
        ]
        assert {event["event_type"] for event in before_finish} == {
            "transcript.segment",
            "speaker.update",
        }

        await stream.finish()
        rest = [event async for event in events]
        await stream.aclose()
        return before_finish + rest, application, websocket

    events, application, websocket = asyncio.run(scenario())

    assert any(event["event_type"] == "transcript.session.finished" for event in events)
    assert application.open_count == 1
    assert application.release_count == 1
    assert application.operation_timeouts == [0.01]
    assert websocket.enter_count == 1
    assert websocket.close_count == 1
    assert websocket.sent_binary_count == 3
    assert websocket.sent_finish_count == 1


@pytest.mark.parametrize("mode,expected", [("malformed", MoatusAudioProtocolError), ("disconnect", ConnectionError)])
def test_moatus_persistent_malformed_and_disconnect_release_once(
    mode: str,
    expected: type[BaseException],
) -> None:
    async def scenario() -> tuple[Any, Any, Any]:
        stream, application, websocket = await _open_moatus_stream(mode=mode)
        events = stream.events()
        await asyncio.wait_for(events.__anext__(), timeout=1)
        with pytest.raises(expected):
            await asyncio.wait_for(events.__anext__(), timeout=1)
        with pytest.raises(expected):
            await stream.send(SimpleNamespace(pcm=b"\x01\x00" * 640))
        await stream.aclose()
        return application, websocket, stream

    application, websocket, stream = asyncio.run(scenario())

    assert application.release_count == 1
    assert websocket.close_count == 1
    assert stream.sent_frame_count == 0


def test_moatus_persistent_caller_abandon_releases_once() -> None:
    async def scenario() -> tuple[Any, Any]:
        stream, application, websocket = await _open_moatus_stream()
        events = stream.events()
        await asyncio.wait_for(events.__anext__(), timeout=1)
        await stream.aclose()
        await stream.aclose()
        return application, websocket

    application, websocket = asyncio.run(scenario())

    assert application.open_count == 1
    assert application.release_count == 1
    assert websocket.close_count == 1


def test_moatus_persistent_open_timeout_cleans_gateway_runtime_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> tuple[_GatewayFakeSDK, _MoatusFakeWebSocket]:
        websocket = _MoatusFakeWebSocket(mode="no_snapshot")
        driver = MoatusAudioDiarizedStreamingDriver(
            websocket_connector=_MoatusFakeConnector(websocket)
        )
        fake_sdk = _GatewayFakeSDK()
        monkeypatch.setattr(
            runtime_module,
            "detect_gateway_sdk_spend_controls",
            lambda _sdk=None: runtime_module.GatewaySDKSpendControls(
                sdk=fake_sdk,
                available=True,
            ),
        )
        runtime = runtime_module.create_livepeer_runtime(
            provider="gateway_sdk",
            max_price_wei=None,
            allow_unpriced_gateway_spend=True,
            timeout_seconds=1,
            execution_mode="pipeline",
            operation_timeout_seconds=0.02,
            environ={
                GATEWAY_SIGNER_URL_ENV: "https://signer.invalid",
                GATEWAY_SIGNER_HEADERS_ENV: '{"authorization":"Bearer fake"}',
            },
            extra_bundles=(_moatus_gateway_bundle(driver),),
        )
        with pytest.raises(Exception):
            await runtime.open_stream(
                driver,
                {
                    "sample_rate": 16_000,
                    "channels": 1,
                    "sample_format": "pcm_s16le",
                    "operation_timeout_seconds": 0.01,
                },
            )
        await runtime.aclose()
        await asyncio.sleep(0)
        return fake_sdk, websocket

    fake_sdk, websocket = asyncio.run(scenario())

    assert len(fake_sdk.reserve_calls) == 1
    assert len(fake_sdk.sessions) == 1
    assert fake_sdk.sessions[0].close_count == 1
    assert websocket.enter_count == 1
    assert websocket.close_count == 1
    assert websocket.active_recv_count == 0


def test_moatus_persistent_aclose_is_nonblocking_when_event_queue_is_full() -> None:
    async def scenario() -> tuple[Any, Any]:
        stream, application, websocket = await _open_moatus_stream()
        while True:
            try:
                stream._event_queue.put_nowait(  # type: ignore[attr-defined]
                    {"event_type": "transcript.segment"}
                )
            except asyncio.QueueFull:
                break
        await asyncio.wait_for(stream.aclose(), timeout=1)
        return application, websocket

    application, websocket = asyncio.run(scenario())

    assert application.release_count == 1
    assert websocket.close_count == 1


def test_moatus_persistent_finish_timeout_and_cancel_release_once() -> None:
    async def timeout_case() -> tuple[Any, Any]:
        stream, application, websocket = await _open_moatus_stream(mode="never_finish")
        events = stream.events()
        await asyncio.wait_for(events.__anext__(), timeout=1)
        with pytest.raises(MoatusAudioProtocolError, match="terminal transcript"):
            await stream.finish()
        return application, websocket

    async def cancel_case() -> tuple[Any, Any]:
        stream, application, websocket = await _open_moatus_stream(
            mode="never_finish",
            operation_timeout_seconds=0.2,
        )
        events = stream.events()
        await asyncio.wait_for(events.__anext__(), timeout=1)
        finish_task = asyncio.create_task(stream.finish())
        await asyncio.sleep(0.01)
        finish_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await finish_task
        await stream.aclose()
        return application, websocket

    timeout_application, timeout_websocket = asyncio.run(timeout_case())
    cancel_application, cancel_websocket = asyncio.run(cancel_case())

    assert timeout_application.release_count == 1
    assert timeout_websocket.close_count == 1
    assert cancel_application.release_count == 1
    assert cancel_websocket.close_count == 1


def test_gateway_persistent_runtime_cancel_releases_session(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> tuple[_GatewayFakeSDK, _MoatusFakeWebSocket]:
        websocket = _MoatusFakeWebSocket()
        driver = MoatusAudioDiarizedStreamingDriver(
            websocket_connector=_MoatusFakeConnector(websocket)
        )
        fake_sdk = _GatewayFakeSDK()
        monkeypatch.setattr(
            runtime_module,
            "detect_gateway_sdk_spend_controls",
            lambda _sdk=None: runtime_module.GatewaySDKSpendControls(
                sdk=fake_sdk,
                available=True,
            ),
        )
        runtime = runtime_module.create_livepeer_runtime(
            provider="gateway_sdk",
            max_price_wei=None,
            allow_unpriced_gateway_spend=True,
            timeout_seconds=1,
            execution_mode="pipeline",
            operation_timeout_seconds=1,
            environ={
                GATEWAY_SIGNER_URL_ENV: "https://signer.invalid",
                GATEWAY_SIGNER_HEADERS_ENV: '{"authorization":"Bearer fake"}',
            },
            extra_bundles=(_moatus_gateway_bundle(driver),),
        )
        stream = await runtime.open_stream(
            driver,
            {
                "sample_rate": 16_000,
                "channels": 1,
                "sample_format": "pcm_s16le",
                "operation_timeout_seconds": 0.05,
            },
        )
        events = stream.events()
        await asyncio.wait_for(events.__anext__(), timeout=1)
        for _ in range(3):
            await stream.send(SimpleNamespace(pcm=b"\x01\x00" * 640))
        emitted = {
            (await asyncio.wait_for(events.__anext__(), timeout=1))["event_type"],
            (await asyncio.wait_for(events.__anext__(), timeout=1))["event_type"],
        }
        assert emitted == {"transcript.segment", "speaker.update"}
        runtime.cancel()
        await runtime.aclose()
        await asyncio.sleep(0.1)
        return fake_sdk, websocket

    fake_sdk, websocket = asyncio.run(scenario())

    assert len(fake_sdk.sessions) == 1
    assert fake_sdk.sessions[0].close_count == 1
    assert websocket.close_count == 1


def test_direct_endpoint_application_client_exposes_only_validated_base_url() -> None:
    async def scenario() -> tuple[Mapping[str, Any], DirectEndpointApplicationClient]:
        client = DirectEndpointApplicationClient(
            application="nemo-diarized-asr",
            base_url="http://192.168.4.147:8080/",
            operation_timeout_seconds=5,
        )

        async def protocol(view: Any, remaining: float) -> Mapping[str, Any]:
            return {"app_url": view.app_url, "remaining": remaining}

        result = await client.open_persistent_websocket(
            protocol=protocol,
            operation_timeout_seconds=3,
        )
        await client.aclose()
        await client.aclose()
        return result, client

    result, client = asyncio.run(scenario())

    assert result == {
        "app_url": "http://192.168.4.147:8080",
        "remaining": 3.0,
    }
    assert client.status()["state"] == "direct_endpoint_configured"
    assert client.close_count == 1


@pytest.mark.parametrize(
    "value",
    (
        "ws://192.168.4.147:8080",
        "http://user:password@192.168.4.147:8080",
        "http://192.168.4.147:8080?token=not-allowed",
    ),
)
def test_direct_endpoint_application_client_rejects_unsafe_base_url(value: str) -> None:
    with pytest.raises(LiveMediaApplicationError):
        DirectEndpointApplicationClient(
            application="nemo-diarized-asr",
            base_url=value,
            operation_timeout_seconds=5,
        )


def test_true_streaming_emits_visual_transcript_and_speaker_before_finish(
    tmp_path: Path,
) -> None:
    result, runtime, streams, emitted, session = _run_streaming(tmp_path)

    event_types = [event.event_type for event in result.events]
    assert "visual.prediction" in event_types
    assert "transcript.segment" in event_types
    assert "speaker.update" in event_types
    assert emitted
    first_stream_finish_index = next(
        index for index, event in enumerate(emitted) if event.event_type == "transcript.segment"
    )
    assert streams[0].finish_count == 1
    assert first_stream_finish_index < len(emitted)

    visual = [
        event
        for event in result.events
        if event.event_type == "visual.prediction" and event.start_ns == 80_000_000
    ]
    transcript = [
        event
        for event in result.events
        if event.event_type == "transcript.segment"
        and event.payload.get("fixture_event") == "click"
    ]
    speaker = [event for event in result.events if event.event_type == "speaker.update"]
    assert visual and transcript and speaker
    assert abs(transcript[0].start_ns - visual[0].start_ns) <= 40_000_000
    assert abs(speaker[0].start_ns - visual[0].start_ns) <= 40_000_000
    assert session.close_count == 0
    assert runtime.close_count == 1


def test_runner_stream_projection_preserves_lifecycle_finality_and_rich_payload() -> None:
    anchor_ns = 5_000_000_000
    source_id = "vid1"
    raw_events = (
        {
            "event_type": "session.snapshot",
            "session_id": "stream-1",
            "duration_seconds": 0.0,
            "models": {"streaming_asr": "nemo"},
        },
        {
            "event_type": "audio.frame.received",
            "start": 0.0,
            "end": 0.08,
            "audio_bytes": 2560,
            "is_provisional": True,
            "is_final": False,
        },
        {
            "event_type": "speaker.update",
            "start": 0.0,
            "end": 0.08,
            "speaker": "speaker_0",
            "speaker_confidence": 0.98,
            "speaker_probabilities": [0.98, 0.02],
            "is_provisional": True,
            "is_final": False,
        },
        {
            "event_type": "transcript.segment",
            "start": 0.0,
            "end": 0.08,
            "speaker": "speaker_0",
            "text": "hello",
            "authority": "nemo_cache_aware_streaming_asr",
            "is_provisional": False,
            "is_final": True,
        },
        {
            "event_type": "transcript.session.finished",
            "session_id": "stream-1",
            "duration_seconds": 0.08,
            "is_provisional": False,
            "is_final": True,
        },
    )

    projected = [
        streaming_audio._project_stream_event(
            event,
            source_id=source_id,
            discontinuity_id=0,
            anchor_ns=anchor_ns,
        )
        for event in raw_events
    ]

    assert [event["event_type"] for event in projected] == [
        "session.snapshot",
        "audio.frame.received",
        "speaker.update",
        "transcript.segment",
        "transcript.session.finished",
    ]
    assert [event["state"] for event in projected] == [
        "provisional",
        "provisional",
        "provisional",
        "final",
        "final",
    ]
    assert projected[2]["payload"]["speaker_confidence"] == 0.98
    assert projected[2]["payload"]["speaker_probabilities"] == [0.98, 0.02]
    assert projected[3]["payload"]["authority"] == (
        "nemo_cache_aware_streaming_asr"
    )
    assert projected[4]["end_ns"] == anchor_ns + 80_000_000


def test_runner_stream_projection_uses_non_transcript_fallback_for_missing_type() -> None:
    projected = streaming_audio._project_stream_event(
        {"payload": {"opaque": True}},
        source_id="vid1",
        discontinuity_id=0,
        anchor_ns=0,
    )

    assert projected["event_type"] == "audio.stream.event"
    assert projected["state"] == "provisional"


def test_streaming_lifecycle_uses_one_source_pipeline_runtime_and_interval_sessions(
    tmp_path: Path,
) -> None:
    result, runtime, streams, _emitted, session = _run_streaming(tmp_path)

    assert _Pipeline.start_count == 1
    assert _Pipeline.terminate_count == 1
    assert _Pipeline.join_count == 1
    assert len(streams) == 1
    assert streams[0].close_count == 1
    assert runtime.close_count == 1
    assert result.validation.ok is True
    assert len({event.timeline_id for event in result.events}) == 1
    asyncio.run(session.aclose())
    assert session.close_count == 1


def test_spec004_runtime_open_stream_path_emits_transcript_and_speaker(
    tmp_path: Path,
) -> None:
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.video is not None
    assert session.audio is not None
    application = _Spec004FakeApplication()
    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
        ),
        text_client=object(),
        audio_transcription_client=object(),
        image_analysis_client=object(),
        application_clients={_Spec004FakeDriver.driver_id: application},
        extra_bundles=(_stream_bundle(),),
    )
    app = LiveMediaStreamingApplication(
        run_id="phase5-runtime",
        runtime=runtime,
        extra_bundles=(_stream_bundle(),),
    )

    result = asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            streaming_profile=StreamingAudioProfile(),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=lambda **kwargs: _Pipeline(**kwargs),
        )
    )

    event_types = {event.event_type for event in result.events}
    assert {"transcript.segment", "speaker.update"} <= event_types
    assert len(application.streams) == 1
    assert application.streams[0].sent
    assert runtime.close_count == 1
    asyncio.run(session.aclose())


def test_stream_validation_fails_before_source_or_provider_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_registry() -> Any:
        raise AssertionError("source registry must not be touched")

    monkeypatch.setattr(streaming_audio, "default_registry", forbidden_registry)

    with pytest.raises(LiveMediaApplicationError, match="connector"):
        asyncio.run(
            run_streaming_source_application(
                run_id="phase5-validation",
                source="synthetic-av://aligned",
                video_workflow=_native_video_workflow(),
                runtime=_Runtime(),
                streaming_profile=StreamingAudioProfile(connector_available=False),
                session_dir=tmp_path,
                stream_factory=lambda _profile, _first_frame: _FakeStream(),
                extra_bundles=(_stream_bundle(),),
            )
        )


def test_run_streaming_source_application_passes_with_explicit_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = SourceAdapterRegistry([SyntheticAvAdapter()])
    monkeypatch.setattr(streaming_audio, "default_registry", lambda: registry)
    runtime = _Runtime()
    streams: list[_FakeStream] = []

    async def stream_factory(
        _profile: StreamingAudioProfile, _first_frame: AudioFrame
    ) -> _FakeStream:
        stream = _FakeStream()
        streams.append(stream)
        return stream

    result = asyncio.run(
        run_streaming_source_application(
            run_id="phase5-source-api",
            source="synthetic-av://aligned",
            video_workflow=_native_video_workflow(),
            runtime=runtime,
            streaming_profile=StreamingAudioProfile(),
            session_dir=tmp_path,
            stream_factory=stream_factory,
            pipeline_factory=lambda **kwargs: _Pipeline(**kwargs),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            extra_bundles=(_stream_bundle(),),
        )
    )

    assert result.events
    assert any(event.event_type == "transcript.segment" for event in result.events)
    assert len(streams) == 1
    assert runtime.close_count == 1


def test_synthetic_gap_restarts_one_stream_and_keeps_events_separated(
    tmp_path: Path,
) -> None:
    result, _runtime, streams, _emitted, session = _run_streaming(
        tmp_path,
        source="synthetic-av://discontinuity",
    )

    assert len(streams) == 2
    assert [stream.finish_count for stream in streams] == [1, 1]
    assert [stream.close_count for stream in streams] == [1, 1]
    discontinuities = [
        event for event in result.events if event.event_type == "media.discontinuity"
    ]
    assert discontinuities
    assert {event.discontinuity_id for event in result.events if event.event_type.startswith("transcript")} == {
        0,
        1,
    }
    for event in result.events:
        if event.event_type in {"transcript.segment", "speaker.update"}:
            assert event.discontinuity_id in {0, 1}
            if event.discontinuity_id == 0:
                assert event.start_ns is None or event.start_ns < 200_000_000
            if event.discontinuity_id == 1:
                assert event.start_ns is None or event.start_ns >= 200_000_000
    asyncio.run(session.aclose())


@pytest.mark.parametrize("order", ["status_first", "frame_first"])
def test_real_gap_status_and_frame_discontinuity_rotate_once(
    tmp_path: Path,
    order: str,
) -> None:
    context = _context(tmp_path)
    status_queue: asyncio.Queue[MediaStatus] = asyncio.Queue()
    streams: list[_FakeStream] = []
    app = LiveMediaStreamingApplication(
        run_id=f"phase5-gap-{order}",
        runtime=_Runtime(),
        stream_factory=lambda _profile, _first_frame: _new_recorded_stream(streams),
        extra_bundles=(_stream_bundle(),),
    )
    gap = MediaStatus(
        event_type="media.gap",
        source_id=context.source_id,
        timeline_id=str(context.timebase["timeline_id"]),
        sequence=1,
        discontinuity_id=1,
        start_ns=80_000_000,
        end_ns=120_000_000,
        message="audio spool exhausted",
        metadata={
            "reason": "spool_exhausted",
            "previous_discontinuity_id": 0,
            "new_discontinuity_id": 1,
        },
    )
    frames = (
        AudioFrame(
            source_id=context.source_id,
            sequence=0,
            start_ns=0,
            end_ns=80_000_000,
            discontinuity_id=0,
            pcm=b"\x01\x00" * 640,
            sample_rate=16_000,
            channels=1,
            sample_format="pcm_s16le",
            metadata={},
        ),
        AudioFrame(
            source_id=context.source_id,
            sequence=1,
            start_ns=120_000_000,
            end_ns=200_000_000,
            discontinuity_id=1,
            pcm=b"\x02\x00" * 640,
            sample_rate=16_000,
            channels=1,
            sample_format="pcm_s16le",
            metadata={},
        ),
    )

    class Port:
        source_id = context.source_id
        timeline_id = str(context.timebase["timeline_id"])

        async def frames(self) -> AsyncIterator[AudioFrame]:
            yield frames[0]
            if order == "status_first":
                await status_queue.put(gap)
            yield frames[1]
            if order == "frame_first":
                await status_queue.put(gap)

    async def emit(_event_type: str, **_kwargs: Any) -> TimelineEvent:
        return TimelineEvent(
            schema_version="livepeer.live_media.event.v1",
            run_id="phase5-gap",
            source_id=context.source_id,
            timeline_id=str(context.timebase["timeline_id"]),
            discontinuity_id=0,
            event_sequence=0,
            event_type="noop",
            start_ns=None,
            end_ns=None,
            state="final",
            payload={},
        )

    asyncio.run(
        app._run_audio_streams(
            audio_port=Port(),  # type: ignore[arg-type]
            streaming_profile=StreamingAudioProfile(),
            status_queue=status_queue,
            emit=emit,
        )
    )

    assert len(streams) == 2
    assert [stream.finish_count for stream in streams] == [1, 1]
    assert [stream.close_count for stream in streams] == [1, 1]


def _new_recorded_stream(streams: list[_FakeStream]) -> _FakeStream:
    stream = _FakeStream()
    streams.append(stream)
    return stream


def test_media_session_status_lifecycle_events_are_projected(tmp_path: Path) -> None:
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.video is not None
    assert session.audio is not None
    runtime = _Runtime()
    app = LiveMediaStreamingApplication(
        run_id="phase5-status",
        runtime=runtime,
        stream_factory=lambda _profile, _first_frame: _FakeStream(),
        extra_bundles=(_stream_bundle(),),
    )

    result = asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            streaming_profile=StreamingAudioProfile(),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=lambda **kwargs: _Pipeline(**kwargs),
            media_statuses=session.status,
        )
    )

    event_types = [event.event_type for event in result.events]
    assert "media.started" in event_types
    assert "media.ended" in event_types
    asyncio.run(session.aclose())


def test_predictions_scheduled_during_pipeline_terminate_are_not_dropped(
    tmp_path: Path,
) -> None:
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.video is not None
    assert session.audio is not None
    runtime = _Runtime()

    class FlushPipeline(_Pipeline):
        def start(self, *, use_main_thread: bool) -> None:
            del use_main_thread

        def terminate(self) -> None:
            self.kwargs["on_prediction"](
                {"frame_id": 1, "flush": True},
                SimpleNamespace(frame_id=1),
            )
            super().terminate()

    app = LiveMediaStreamingApplication(
        run_id="phase5-flush",
        runtime=runtime,
        stream_factory=lambda _profile, _first_frame: _FakeStream(),
        extra_bundles=(_stream_bundle(),),
    )

    result = asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            streaming_profile=StreamingAudioProfile(),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=lambda **kwargs: FlushPipeline(**kwargs),
        )
    )

    assert any(
        event.event_type == "visual.prediction"
        and event.payload["roboflow"]["prediction"].get("flush") is True
        for event in result.events
    )
    asyncio.run(session.aclose())


def test_stream_failure_after_paid_work_does_not_fallback_to_windowed(
    tmp_path: Path,
) -> None:
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.video is not None
    assert session.audio is not None
    runtime = _Runtime()
    calls = {"stream": 0}

    async def failing_stream_factory(
        _profile: StreamingAudioProfile, _first_frame: AudioFrame
    ) -> _FakeStream:
        calls["stream"] += 1
        raise RuntimeError("paid stream failed")

    app = LiveMediaStreamingApplication(
        run_id="phase5-no-fallback",
        runtime=runtime,
        stream_factory=failing_stream_factory,
        extra_bundles=(_stream_bundle(),),
    )

    with pytest.raises(RuntimeError, match="paid stream failed"):
        asyncio.run(
            app.run_beside_inference_pipeline(
                video_port=session.video,
                video_workflow=_native_video_workflow(),
                audio_port=session.audio,
                timeline=session.timeline,
                streaming_profile=StreamingAudioProfile(),
                video_binding=RoboflowVideoBinding(producer_supported=True),
                pipeline_factory=lambda **kwargs: _Pipeline(**kwargs),
            )
        )

    assert calls == {"stream": 1}
    assert app.opened_stream_count == 0
    assert runtime.close_count == 1
    asyncio.run(session.aclose())


def test_source_error_reconnect_is_idempotent_and_streams_cleanup(
    tmp_path: Path,
) -> None:
    adapter = SyntheticAvAdapter()
    session = adapter.open("synthetic-av://aligned", _context(tmp_path))
    assert session.video is not None
    assert session.audio is not None
    runtime = _Runtime()
    streams: list[_FakeStream] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class SourceErrorPipeline(_Pipeline):
        def start(self, *, use_main_thread: bool) -> None:
            for handler in self.kwargs["status_update_handlers"]:
                handler(Update())
                handler(Update())
            super().start(use_main_thread=use_main_thread)

    async def stream_factory(
        _profile: StreamingAudioProfile, _first_frame: AudioFrame
    ) -> _FakeStream:
        stream = _FakeStream()
        streams.append(stream)
        return stream

    app = LiveMediaStreamingApplication(
        run_id="phase5-source-error",
        runtime=runtime,
        stream_factory=stream_factory,
        extra_bundles=(_stream_bundle(),),
    )
    result = asyncio.run(
        app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=_native_video_workflow(),
            audio_port=session.audio,
            timeline=session.timeline,
            streaming_profile=StreamingAudioProfile(),
            video_binding=RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=lambda **kwargs: SourceErrorPipeline(**kwargs),
        )
    )

    source_errors = [
        event
        for event in result.events
        if event.event_type == "media.discontinuity"
        and event.payload.get("reason") == "stock_source_error"
    ]
    assert len(source_errors) == 1
    assert len(streams) == 1
    assert all(stream.close_count == 1 for stream in streams)
    assert runtime.close_count == 1
    asyncio.run(session.aclose())
    assert session.close_count == 1


def test_jsonl_projection_serializes_normalized_events(tmp_path: Path) -> None:
    result, _runtime, _streams, _emitted, session = _run_streaming(tmp_path)

    lines = [event_to_jsonl(event) for event in result.events]
    decoded = [__import__("json").loads(line) for line in lines]
    assert {item["event_type"] for item in decoded} >= {
        "visual.prediction",
        "transcript.segment",
        "speaker.update",
    }
    assert all(item["schema_version"] == "livepeer.live_media.event.v1" for item in decoded)
    asyncio.run(session.aclose())


def test_live_media_cli_validate_only_rejects_bogus_stream_profile(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = tmp_path / "workflow.json"
    workflow.write_text(__import__("json").dumps(_native_video_workflow()), encoding="utf-8")

    rc = live_media_cli.main(
        [
            "synthetic-av://aligned",
            str(workflow),
            "--audio-mode",
            "stream",
            "--audio-capability",
            "bogus.capability",
            "--audio-profile",
            "bogus.profile",
            "--audio-application",
            "bogus/app",
            "--validate-only",
        ]
    )

    payload = __import__("json").loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["ok"] is False
    assert payload["reason"] == "reviewed streaming profile is unavailable"


def test_live_media_cli_writes_jsonl_output_when_execution_is_reached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = tmp_path / "workflow.json"
    workflow.write_text(__import__("json").dumps(_native_video_workflow()), encoding="utf-8")
    output = tmp_path / "events.jsonl"
    event = TimelineEvent(
        schema_version="livepeer.live_media.event.v1",
        run_id="cli",
        source_id="source-a",
        timeline_id="timeline",
        discontinuity_id=0,
        event_sequence=0,
        event_type="transcript.segment",
        start_ns=0,
        end_ns=1,
        state="final",
        payload={"text": "hello"},
    )

    monkeypatch.setattr(
        live_media_cli.LiveMediaStreamingApplication,
        "validate",
        lambda self, **_kwargs: SimpleNamespace(
            ok=True,
            as_dict=lambda: {"ok": True, "reason": "validated"},
        ),
    )
    monkeypatch.setattr(live_media_cli, "create_livepeer_runtime", lambda **_kwargs: object())

    async def fake_run(**kwargs: Any) -> Any:
        kwargs["on_event"](event)
        rows = [json.loads(line) for line in output.read_text().splitlines()]
        assert rows[0]["event_type"] == "transcript.segment"
        return SimpleNamespace(events=(event,))

    monkeypatch.setattr(live_media_cli, "run_streaming_source_application", fake_run)

    rc = live_media_cli.main(
        [
            "synthetic-av://aligned",
            str(workflow),
            "--audio-mode",
            "stream",
            "--jsonl-output",
            str(output),
        ]
    )

    assert rc == 0
    assert __import__("json").loads(capsys.readouterr().out)["ok"] is True
    rows = [__import__("json").loads(line) for line in output.read_text().splitlines()]
    assert [row["event_type"] for row in rows] == ["transcript.segment"]


def test_run_streaming_source_application_projects_source_error_jsonl(
    tmp_path: Path,
) -> None:
    class FakeRegistry:
        def open_media_session(self, source: str, **kwargs: Any) -> None:
            assert kwargs["source_policy"].require_audio is True
            assert "token=query-secret" in source
            raise SourceResolutionError(
                "backend details redacted",
                code="source_resolver_unavailable",
            )

    class RuntimeWithStreamEntrypoint(_Runtime):
        async def open_stream(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("stream must not open after source resolution failure")

    emitted: list[TimelineEvent] = []

    with pytest.raises(LiveMediaApplicationError):
        asyncio.run(
            run_streaming_source_application(
                run_id="source-error",
                source="https://www.youtube.com/watch?v=public-video&token=query-secret",
                video_workflow=_native_video_workflow(),
                runtime=RuntimeWithStreamEntrypoint(),
                streaming_profile=StreamingAudioProfile(),
                session_dir=tmp_path,
                registry=FakeRegistry(),
                on_event=emitted.append,
                extra_bundles=(_stream_bundle(),),
            )
        )

    assert len(emitted) == 1
    event = emitted[0]
    row = json.loads(event_to_jsonl(event))
    encoded = json.dumps(row, sort_keys=True)
    assert row["event_type"] == "media.error"
    assert row["state"] == "error"
    assert row["payload"]["error_code"] == "source_resolver_unavailable"
    assert row["payload"]["suggested_fix"] == (
        "Install the platform extra: roboflow-livepeer-blocks[platform]"
    )
    assert "token=query-secret" not in encoded


def test_live_media_cli_windowed_projects_source_error_jsonl_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = tmp_path / "workflow.json"
    workflow.write_text(json.dumps(_native_video_workflow()), encoding="utf-8")
    audio_workflow = tmp_path / "audio-workflow.json"
    audio_workflow.write_text(json.dumps({"version": "1.0"}), encoding="utf-8")
    output = tmp_path / "events.jsonl"
    policies: list[Any] = []

    class FakeRegistry:
        def open_media_session(self, source: str, **kwargs: Any) -> None:
            policies.append(kwargs["source_policy"])
            assert "token=query-secret" in source
            raise SourceResolutionError(
                "backend details with Authorization Bearer backend-secret",
                code="source_no_compatible_rendition",
            )

    monkeypatch.setattr(meeting_module, "default_registry", lambda: FakeRegistry())

    with pytest.raises(SystemExit) as exc_info:
        live_media_cli.main(
            [
                "https://www.twitch.tv/channel?token=query-secret",
                str(workflow),
                "--audio-workflow",
                str(audio_workflow),
                "--fake-capability-client",
                "--jsonl-output",
                str(output),
            ]
        )

    captured = capsys.readouterr()
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    encoded = json.dumps(rows, sort_keys=True)
    assert exc_info.value.code == 2
    assert len(policies) == 1
    assert policies[0].mode == "auto"
    assert policies[0].require_video is True
    assert policies[0].require_audio is True
    assert rows[0]["event_type"] == "media.error"
    assert rows[0]["payload"]["error_code"] == "source_no_compatible_rendition"
    assert "suggested_fix" in rows[0]["payload"]
    assert "Traceback" not in captured.err
    for forbidden in ("token=query-secret", "Authorization", "Bearer", "backend-secret"):
        assert forbidden not in encoded


def test_windowed_live_platform_source_fails_closed_without_draining_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class NeverEndingLivePlatformSession:
        def __init__(self, context: SourceContext) -> None:
            self.timeline = context.media_timeline()
            self.video = object()
            self.audio = object()
            self.close_count = 0

        @property
        def status(self) -> AsyncIterator[MediaStatus]:
            async def _iter() -> AsyncIterator[MediaStatus]:
                yield MediaStatus(
                    event_type="media.started",
                    source_id="source",
                    timeline_id=self.timeline.timeline_id,
                    sequence=0,
                    message="platform live media session opened",
                    metadata={
                        "platform_resolution": {
                            "mode": "live",
                            "platform": "twitch",
                        }
                    },
                )
                await asyncio.Event().wait()

            return _iter()

        async def aclose(self) -> None:
            self.close_count += 1

    class FakeRegistry:
        def __init__(self) -> None:
            self.session: NeverEndingLivePlatformSession | None = None

        def open_media_session(self, _source: str, **kwargs: Any) -> Any:
            policy = kwargs["source_policy"]
            assert policy.mode == "auto"
            assert policy.require_video is True
            assert policy.require_audio is True
            context = SourceContext(
                session_id=kwargs["session_id"],
                session_dir=kwargs["session_dir"],
                source_id=kwargs["source_id"],
                timebase=kwargs["timebase"],
                source_policy=policy,
            )
            self.session = NeverEndingLivePlatformSession(context)
            return self.session

    registry = FakeRegistry()
    monkeypatch.setattr(meeting_module, "default_registry", lambda: registry)
    emitted: list[TimelineEvent] = []

    async def scenario() -> None:
        with pytest.raises(LiveMediaApplicationError, match="windowed live-media"):
            await asyncio.wait_for(
                meeting_module.run_windowed_source_application(
                    config=meeting_module.MeetingFlowConfig(
                        source="https://www.twitch.tv/channel?token=query-secret",
                        video_workflow_path=tmp_path / "video.workflow.json",
                        audio_workflow_path=tmp_path / "audio.workflow.json",
                        fake_capability_client=True,
                        session_dir=tmp_path / "session",
                    ),
                    video_workflow=_native_video_workflow(),
                    audio_workflow={"version": "1.0"},
                    runtime=_Runtime(),
                    pipeline_factory=lambda **_kwargs: (_ for _ in ()).throw(
                        AssertionError("pipeline must not start for unbounded live")
                    ),
                    on_event=emitted.append,
                ),
                timeout=1,
            )

    asyncio.run(scenario())

    assert registry.session is not None
    assert registry.session.close_count == 1
    assert len(emitted) == 1
    row = json.loads(event_to_jsonl(emitted[0]))
    encoded = json.dumps(row, sort_keys=True)
    assert row["event_type"] == "media.error"
    assert row["payload"]["error_code"] == "source_resolution_failed"
    assert "--audio-mode stream" in row["payload"]["suggested_fix"]
    for forbidden in ("token=query-secret", "Authorization", "Bearer", "backend-secret"):
        assert forbidden not in encoded


def test_jsonl_projection_normalizes_media_status_code_to_error_code() -> None:
    event = TimelineEvent(
        schema_version="livepeer.live_media.event.v1",
        run_id="phase5",
        source_id="source-a",
        timeline_id="timeline",
        discontinuity_id=1,
        event_sequence=3,
        event_type="media.error",
        start_ns=None,
        end_ns=None,
        state="error",
        payload={
            "message": "refresh failed",
            "status_sequence": 7,
            "reason": "source_refresh_failed",
            "code": "source_refresh_failed",
        },
    )

    row = json.loads(event_to_jsonl(event))

    assert row["payload"]["error_code"] == "source_refresh_failed"
    assert "suggested_fix" in row["payload"]
    assert "code" not in row["payload"]


def test_live_media_cli_help_describes_incremental_jsonl(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = live_media_cli.build_parser()

    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["--help"])

    help_text = " ".join(capsys.readouterr().out.split())
    assert exc_info.value.code == 0
    assert "writes incrementally" in help_text
    assert "--allow-unpriced-gateway-spend" in help_text
    assert "--audio-endpoint-url" in help_text
    assert "account allowance and timeouts remain the safeguards" in help_text
    assert "--env-file" in help_text


def test_live_media_cli_loads_explicit_dotenv_without_overriding_process_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = tmp_path / "video.workflow.json"
    env_file = tmp_path / "live.env"
    workflow.write_text(json.dumps(_native_video_workflow()), encoding="utf-8")
    env_file.write_text(
        "LIVEPEER_TEST_LIVE_MEDIA_ENV=from-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LIVEPEER_TEST_LIVE_MEDIA_ENV", "from-process")

    rc = live_media_cli.main(
        [
            "--env-file",
            str(env_file),
            "synthetic-av://aligned",
            str(workflow),
            "--audio-mode",
            "off",
            "--validate-only",
        ]
    )

    assert rc == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert __import__("os").environ["LIVEPEER_TEST_LIVE_MEDIA_ENV"] == "from-process"


def test_core_stream_help_exposes_no_audio_or_coordinator_options(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = cli.build_parser()

    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["stream", "--help"])

    help_text = capsys.readouterr().out.lower()
    assert exc_info.value.code == 0
    for forbidden in ("audio", "coordinator", "jsonl", "windowed"):
        assert forbidden not in help_text


def test_discovery_timeout_preserves_pending_frame() -> None:
    frame = TimedVideoFrame(
        source_id="source-a",
        sequence=0,
        start_ns=0,
        end_ns=40_000_000,
        discontinuity_id=0,
        width=1,
        height=1,
        pixel_format="rgb24",
        data=b"\x00\x00\x00",
    )

    async def frames() -> AsyncIterator[TimedVideoFrame]:
        await asyncio.sleep(0.03)
        yield frame

    producer = RoboflowVideoFrameProducer(
        frames=frames,
        sidecar=_Sidecar(),
        producer_id=1,
        source_discovery_timeout_seconds=0.001,
    )

    properties = producer.discover_source_properties()
    assert properties.width == 0
    assert producer.grab() is True
    assert producer.retrieve()[0] is True
    producer.release()


def test_recreated_producer_signals_not_open_without_discontinuity_storm() -> None:
    class EmptyPort:
        source_id = "source-a"
        timeline_id = "timeline"
        roboflow_reference = None
        timestamp_quality = "source_pts"
        timestamp_mapper = None

        async def frames(self) -> AsyncIterator[TimedVideoFrame]:
            if False:
                yield None  # type: ignore[misc]

    statuses: list[Any] = []
    bound = RoboflowVideoBinding(producer_supported=True).bind(
        EmptyPort(),  # type: ignore[arg-type]
        on_media_status=statuses.append,
    )
    first = bound.video_reference()
    assert first.grab() is False
    second = bound.video_reference()
    assert second.grab() is False

    assert not [
        status
        for status in statuses
        if status.event_type == "media.discontinuity"
        and status.metadata.get("reason") == "stock_producer_recreated"
    ]
    assert [
        status
        for status in statuses
        if status.event_type == "media.error"
        and status.metadata.get("reason") == "stock_producer_recreated_not_open"
    ]


class _Sidecar:
    def next_frame_id(self) -> int:
        return 1

    def record(self, frame_id: int, timing: VideoFrameTiming) -> None:
        del frame_id, timing
