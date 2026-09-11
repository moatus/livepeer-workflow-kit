from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
from types import SimpleNamespace
from typing import Any, AsyncIterator, Mapping

import aiohttp
import pytest

import livepeer_roboflow.runtime as runtime_module
from livepeer_roboflow.cli import _gateway_doctor_reviewed_application
from livepeer_roboflow.block_catalog import (
    describe_installed_block,
    list_installed_blocks,
)
from livepeer_roboflow.capabilities.audio_transcription import (
    AudioTranscriptionDriver,
    VLLM_REALTIME_APPLICATION,
    VLLM_REALTIME_PROFILE,
)
from livepeer_roboflow.capabilities.audio_transcription_contract import (
    VLLM_TRICKLE_TRANSCRIPT_EVENTS,
    contract_for_manifest,
)
from livepeer_roboflow.capabilities.audio_trickle_transcription import (
    TrickleTranscriptionError,
)
from livepeer_roboflow.capabilities.gateway_session_adapters import (
    GatewaySessionAdapterError,
    GatewaySessionConfig,
    TrickleSessionAdapter,
    TrickleSessionDescriptor,
)
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    GatewaySDKSpendControls,
    LivepeerRuntime,
    RunLimits,
    create_streaming_capability_driver,
    resolve_streaming_capability_profile,
)
from livepeer_roboflow_live_media.streaming_audio import (
    LiveMediaStreamingApplication,
    StreamingAudioProfile,
    _close_media_session_after,
)
from livepeer_roboflow_live_media.cli import build_parser as build_live_media_parser


MANIFEST = "livepeer-sample-vllm-realtime.interface-profile.json"


def _run(awaitable: Any) -> Any:
    return asyncio.run(awaitable)


def _frame(pcm: bytes) -> Any:
    return SimpleNamespace(
        pcm=pcm,
        sample_rate=16_000,
        channels=1,
        sample_format="pcm_s16le",
    )


class FakeDomainConnection:
    def __init__(self, *, acknowledge: bool = True, malformed: bool = False) -> None:
        self.acknowledge = acknowledge
        self.malformed = malformed
        self.segments: list[bytes] = []
        self._events: asyncio.Queue[Any] = asyncio.Queue()
        self.close_count = 0
        self.finish_count = 0

    async def send_segment(self, payload: bytes) -> None:
        self.segments.append(bytes(payload))
        consumed = sum(len(item) for item in self.segments)
        if self.acknowledge:
            await self._events.put({"type": "progress", "audio_bytes": consumed})
            if len(self.segments) == 1:
                if self.malformed:
                    await self._events.put({"type": "delta", "delta": 7})
                else:
                    await self._events.put(
                        {
                            "type": "delta",
                            "delta": " hello",
                            "transcript": "hello",
                            "word_count": 1,
                            "sentiment": "neu",
                        }
                    )

    async def finish_input(self) -> None:
        self.finish_count += 1
        await self._events.put(
            {
                "type": "done",
                "transcript": "hello world",
                "word_count": 2,
                "sentiment": "neu",
            }
        )
        await self._events.put(
            {
                "type": "stats",
                "transcription": {"audio_seconds": 1.0},
                "trickle": {"segments_delivered": len(self.segments)},
            }
        )
        await self._events.put(None)

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def iterate() -> AsyncIterator[Mapping[str, Any]]:
            while True:
                item = await self._events.get()
                if item is None:
                    return
                yield item

        return iterate()

    async def aclose(self) -> None:
        if self.close_count:
            return
        self.close_count += 1
        await self._events.put(None)


class FakeApplication:
    application = VLLM_REALTIME_APPLICATION
    connection_type = "trickle_session"

    def __init__(self, connection: FakeDomainConnection) -> None:
        self.connection = connection
        self.calls: list[Mapping[str, Any]] = []

    async def open_trickle_session(self, **kwargs: Any) -> FakeDomainConnection:
        self.calls.append(dict(kwargs))
        return self.connection


async def _open_domain_stream(
    application: FakeApplication,
    *,
    operation_timeout_seconds: float = 0.2,
) -> Any:
    driver = create_streaming_capability_driver(
        capability="audio.transcription",
        profile_id=VLLM_REALTIME_PROFILE,
        application=VLLM_REALTIME_APPLICATION,
    )
    prepared = await driver.prepare_stream(
        {
            "sample_rate": 16_000,
            "channels": 1,
            "sample_format": "pcm_s16le",
            "operation_timeout_seconds": operation_timeout_seconds,
        },
        deadline=time.monotonic() + 2,
    )
    return await driver.open_stream(application, prepared)


def test_profile_selects_existing_semantic_driver_and_honest_hybrid_contract() -> None:
    driver = create_streaming_capability_driver(
        capability="audio.transcription",
        profile_id=VLLM_REALTIME_PROFILE,
        application=VLLM_REALTIME_APPLICATION,
    )
    contract = contract_for_manifest(MANIFEST)

    assert isinstance(driver, AudioTranscriptionDriver)
    assert driver.app == VLLM_REALTIME_APPLICATION
    assert driver.profile == VLLM_REALTIME_PROFILE
    assert driver.contract == contract
    assert contract.connection_type == "trickle_session"
    assert contract.event_schema == VLLM_TRICKLE_TRANSCRIPT_EVENTS
    assert contract.input_mime_type == "audio/raw"


def test_one_session_carries_ordered_audio_and_emits_delta_before_finish() -> None:
    async def scenario() -> None:
        connection = FakeDomainConnection()
        application = FakeApplication(connection)
        stream = await _open_domain_stream(application)
        try:
            first_event = asyncio.create_task(stream.events().__anext__())
            await stream.send(_frame(b"\x00\x00" * 8_000))
            incremental = await asyncio.wait_for(first_event, timeout=0.2)
            assert incremental["event_type"] == "transcript.segment"
            assert incremental["text"] == "hello"
            await stream.send(_frame(b"\x01\x00" * 8_000))
            await stream.finish()
        finally:
            await stream.aclose()
            await stream.aclose()

        assert len(application.calls) == 1
        descriptor = application.calls[0]["descriptor"]
        assert descriptor.start_path == "/transcribe"
        assert descriptor.websocket_path == "/ws"
        assert descriptor.input_mime_type == "audio/raw"
        assert connection.segments == [b"\x00\x00" * 8_000, b"\x01\x00" * 8_000]
        assert connection.finish_count == 1
        assert connection.close_count == 1

    _run(scenario())


def test_missing_progress_applies_bounded_backpressure_and_abandonment_closes_once() -> None:
    async def scenario() -> None:
        connection = FakeDomainConnection(acknowledge=False)
        stream = await _open_domain_stream(
            FakeApplication(connection), operation_timeout_seconds=0.02
        )
        with pytest.raises(TrickleTranscriptionError) as failure:
            await stream.send(_frame(b"\x00\x00" * 8_000))
        assert failure.value.code == "audio_stream_input_backpressure"
        await stream.aclose()
        await stream.aclose()
        assert connection.close_count == 1

    _run(scenario())


def test_malformed_event_fails_closed_and_cleanup_is_exact_once() -> None:
    async def scenario() -> None:
        connection = FakeDomainConnection(malformed=True)
        stream = await _open_domain_stream(FakeApplication(connection))
        await stream.send(_frame(b"\x00\x00" * 8_000))
        with pytest.raises(TrickleTranscriptionError) as failure:
            await stream.events().__anext__()
        assert failure.value.code == "malformed_result"
        await stream.aclose()
        await stream.aclose()
        assert connection.close_count == 1

    _run(scenario())


class FakeReservedSession:
    app_url = "https://orch.invalid/apps/runner/session/session-1/app"

    def __init__(self) -> None:
        self.close_count = 0

    async def aclose(self) -> None:
        self.close_count += 1


class FakeSegmentWriter:
    def __init__(self, sink: list[bytes]) -> None:
        self.sink = sink

    async def __aenter__(self) -> "FakeSegmentWriter":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    async def write(self, payload: bytes) -> None:
        self.sink.append(bytes(payload))


class FakePublisher:
    instances: list["FakePublisher"] = []

    def __init__(self, url: str, mime_type: str, *, start_seq: int = -1, connection_close: bool = False, max_consecutive_failures: int = 3) -> None:
        del start_seq, connection_close, max_consecutive_failures
        self.url = url
        self.mime_type = mime_type
        self.payloads: list[bytes] = []
        self.close_count = 0
        self.instances.append(self)

    async def next(self) -> FakeSegmentWriter:
        return FakeSegmentWriter(self.payloads)

    async def close(self) -> None:
        self.close_count += 1


class FakeSDK:
    TricklePublisher = FakePublisher

    def __init__(self, session: FakeReservedSession) -> None:
        self.session = session
        self.reserve_calls: list[Mapping[str, Any]] = []

    async def reserve_session(
        self,
        *,
        signer_url=None,
        signer_headers=None,
        discovery_url=None,
        discovery_headers=None,
        orchestrators=None,
        app=None,
        gpu=None,
        timeout=5.0,
    ) -> FakeReservedSession:
        del gpu
        self.reserve_calls.append(
            {
                "signer_url": signer_url,
                "signer_headers": signer_headers,
                "discovery_url": discovery_url,
                "discovery_headers": discovery_headers,
                "orchestrators": orchestrators,
                "app": app,
                "timeout": timeout,
            }
        )
        return self.session


class FakeHTTPResponse:
    status = 200
    content_length = 51

    async def read(self) -> bytes:
        return json.dumps({"in": "https://orch.invalid/trickle/in", "ws": "/ws"}).encode()

    def release(self) -> None:
        return None


class FakeWebSocket:
    def __init__(self) -> None:
        self.close_count = 0
        self.controls: list[str] = []

    async def send_str(self, value: str) -> None:
        self.controls.append(value)

    async def receive(self) -> Any:
        return SimpleNamespace(
            type=aiohttp.WSMsgType.TEXT,
            data=json.dumps({"type": "progress", "audio_bytes": 2}),
        )

    async def close(self) -> None:
        self.close_count += 1


class FakeHTTPSession:
    def __init__(self) -> None:
        self.posts: list[tuple[str, Mapping[str, Any]]] = []
        self.ws_urls: list[str] = []
        self.websocket = FakeWebSocket()
        self.close_count = 0

    async def post(self, url: str, *, json: Mapping[str, Any], timeout: float) -> FakeHTTPResponse:
        del timeout
        self.posts.append((url, dict(json)))
        return FakeHTTPResponse()

    async def ws_connect(self, url: str, **_kwargs: Any) -> FakeWebSocket:
        self.ws_urls.append(url)
        return self.websocket

    async def close(self) -> None:
        self.close_count += 1


def test_public_sdk_shaped_adapter_reserves_exact_app_and_releases_every_resource_once() -> None:
    async def scenario() -> None:
        FakePublisher.instances.clear()
        reserved = FakeReservedSession()
        sdk = FakeSDK(reserved)
        http = FakeHTTPSession()
        adapter = TrickleSessionAdapter(sdk=sdk, session_factory=lambda: http)
        connection = await adapter.open_persistent(
            application=VLLM_REALTIME_APPLICATION,
            config=GatewaySessionConfig(deadline=time.monotonic() + 2),
            descriptor=TrickleSessionDescriptor(
                start_path="/transcribe",
                websocket_path="/ws",
                input_url_field="in",
                websocket_path_field="ws",
                input_mime_type="audio/raw",
            ),
            operation_timeout_seconds=0.2,
        )
        await connection.send_segment(b"first")
        await connection.send_segment(b"second")
        await connection.finish_input()
        await connection.aclose()
        await connection.aclose()

        assert [call["app"] for call in sdk.reserve_calls] == [VLLM_REALTIME_APPLICATION]
        assert http.posts == [
            (
                "https://orch.invalid/apps/runner/session/session-1/app/transcribe",
                {},
            )
        ]
        assert http.ws_urls == [
            "wss://orch.invalid/apps/runner/session/session-1/app/ws"
        ]
        publisher = FakePublisher.instances[0]
        assert publisher.mime_type == "audio/raw"
        assert publisher.payloads == [b"first", b"second"]
        assert publisher.close_count == 1
        assert http.websocket.close_count == 1
        assert http.close_count == 1
        assert reserved.close_count == 1

    _run(scenario())


def test_paid_sdk_without_public_spend_hooks_refuses_before_reservation() -> None:
    reserved = FakeReservedSession()
    sdk = FakeSDK(reserved)
    adapter = TrickleSessionAdapter(sdk=sdk, session_factory=FakeHTTPSession)
    with pytest.raises(GatewaySessionAdapterError) as failure:
        _run(
            adapter.open_persistent(
                application=VLLM_REALTIME_APPLICATION,
                config=GatewaySessionConfig(
                    signer_url="https://signer.invalid",
                    max_price=1,
                    deadline=time.monotonic() + 2,
                ),
                descriptor=TrickleSessionDescriptor(
                    start_path="/transcribe",
                    websocket_path="/ws",
                    input_url_field="in",
                    websocket_path_field="ws",
                    input_mime_type="audio/raw",
                ),
                operation_timeout_seconds=0.2,
            )
        )
    assert failure.value.code == "sdk_session_spend_controls_unavailable"
    assert sdk.reserve_calls == []


def test_retained_adapter_cancellation_releases_resources_exactly_once() -> None:
    class BlockingWebSocket(FakeWebSocket):
        async def receive(self) -> Any:
            await asyncio.Event().wait()

    async def scenario() -> None:
        FakePublisher.instances.clear()
        reserved = FakeReservedSession()
        sdk = FakeSDK(reserved)
        http = FakeHTTPSession()
        http.websocket = BlockingWebSocket()
        cancellation = asyncio.Event()
        adapter = TrickleSessionAdapter(sdk=sdk, session_factory=lambda: http)
        connection = await adapter.open_persistent(
            application=VLLM_REALTIME_APPLICATION,
            config=GatewaySessionConfig(
                deadline=time.monotonic() + 2,
                cancellation=cancellation,
            ),
            descriptor=TrickleSessionDescriptor(
                start_path="/transcribe",
                websocket_path="/ws",
                input_url_field="in",
                websocket_path_field="ws",
                input_mime_type="audio/raw",
            ),
            operation_timeout_seconds=0.2,
        )
        receive = asyncio.create_task(connection.events().__anext__())
        await asyncio.sleep(0)
        cancellation.set()
        with pytest.raises(GatewaySessionAdapterError) as failure:
            await receive
        assert failure.value.code == "gateway_session_cancelled"
        await connection.aclose()
        await connection.aclose()
        assert FakePublisher.instances[0].close_count == 1
        assert http.websocket.close_count == 1
        assert http.close_count == 1
        assert reserved.close_count == 1

    _run(scenario())


def test_livepeer_runtime_open_stream_retains_one_profile_selected_session() -> None:
    async def scenario() -> None:
        connection = FakeDomainConnection()
        application = FakeApplication(connection)
        driver = create_streaming_capability_driver(
            capability="audio.transcription",
            profile_id=VLLM_REALTIME_PROFILE,
            application=VLLM_REALTIME_APPLICATION,
        )
        runtime = LivepeerRuntime(
            provider="gateway_sdk",
            limits=RunLimits(
                deadline=time.monotonic() + 5,
                cancellation=CancellationState(),
            ),
            text_client=object(),
            audio_transcription_client=object(),
            image_analysis_client=object(),
            application_clients={driver.driver_id: application},
            environ={},
        )
        stream = await runtime.open_stream(
            driver,
            {
                "sample_rate": 16_000,
                "channels": 1,
                "sample_format": "pcm_s16le",
                "operation_timeout_seconds": 0.2,
            },
        )
        event = asyncio.create_task(stream.events().__anext__())
        await stream.send(_frame(b"\x00\x00" * 8_000))
        assert (await event)["event_type"] == "transcript.segment"
        await stream.finish()
        await runtime.aclose()
        await runtime.aclose()

        assert len(application.calls) == 1
        assert len(connection.segments) == 1
        assert connection.close_count == 1
        assert runtime.close_count == 1

    _run(scenario())


def test_static_profile_validation_and_catalog_perform_no_provider_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeSDK(FakeReservedSession())
    monkeypatch.setattr(
        runtime_module,
        "detect_gateway_sdk_spend_controls",
        lambda sdk_override=None: GatewaySDKSpendControls(
            sdk=sdk,
            available=False,
            missing_capabilities=("reserve_session(max_price, payment_authorizer)",),
        ),
    )
    status = resolve_streaming_capability_profile(
        capability="audio.transcription",
        profile_id=VLLM_REALTIME_PROFILE,
        application=VLLM_REALTIME_APPLICATION,
        provider="gateway_sdk",
    )
    report = LiveMediaStreamingApplication(run_id="static", runtime=None).validate(
        audio_mode="stream",
        streaming_profile=StreamingAudioProfile(
            capability="audio.transcription",
            profile_id=VLLM_REALTIME_PROFILE,
            application=VLLM_REALTIME_APPLICATION,
            provider="gateway_sdk",
        ),
    )
    catalog = list_installed_blocks()
    described = describe_installed_block(
        "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
    )
    profile_record = json.loads(
        (
            Path(__file__).parents[2]
            / "capability-manifests"
            / MANIFEST
        ).read_text(encoding="utf-8")
    )

    assert status.executable is True
    assert status.connection_type == "trickle_session"
    assert report.ok is True
    assert sdk.reserve_calls == []
    audio = next(
        block
        for block in catalog
        if block["discriminator"]
        == "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
    )
    profiles = audio["livepeer"]["interface_profiles"]
    assert any(item["app"] == VLLM_REALTIME_APPLICATION for item in profiles)
    assert described["livepeer"]["connection_type"] == "persistent_websocket"
    assert profile_record["networkBinding"]["pricePerUnitWei"] == "113837915753"
    assert profile_record["networkBinding"]["pricingStatus"] == "observed"
    assert (
        profile_record["networkBinding"]["extra"]["runtimeSpendReporting"]
        == "unknown"
    )
    assert (
        _gateway_doctor_reviewed_application(VLLM_REALTIME_APPLICATION)
        == VLLM_REALTIME_APPLICATION
    )
    assert (
        _gateway_doctor_reviewed_application("unreviewed/private-application")
        != "unreviewed/private-application"
    )


def test_live_media_duration_limit_is_explicit_and_closes_source_once() -> None:
    class Session:
        def __init__(self) -> None:
            self.close_count = 0

        async def aclose(self) -> None:
            if self.close_count == 0:
                self.close_count += 1

    args = build_live_media_parser().parse_args(
        [
            "https://www.twitch.tv/cakez77",
            "workflow.json",
            "--audio-mode",
            "stream",
            "--max-duration-seconds",
            "20",
            "--max-video-height",
            "360",
        ]
    )
    session = Session()
    _run(_close_media_session_after(session, max_duration_seconds=0.001))
    _run(session.aclose())

    assert args.max_duration_seconds == 20.0
    assert args.max_video_height == 360
    assert session.close_count == 1
