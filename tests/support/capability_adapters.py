"""Shared fixtures for capability adapter unit-test splits."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict

from livepeer_roboflow.capabilities import (
    CapabilityInvocation,
    CapabilityRegistry,
    EndpointProvider,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    HandlerEndpointTransport,
    LivepeerCapabilityClient,
)
from tests.support.paths import repo_root


REPO_ROOT = repo_root(__file__)


RECORDED_LOC_FIXTURE = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "loc-capabilities-2026-07-19.sanitized.json"
)


ENVELOPE_FIELDS = {
    "capability",
    "offering",
    "provider",
    "status",
    "data",
    "events",
    "artifacts",
    "usage",
    "provider_metadata",
    "session",
}


GATEWAY_BUDGET_OPTIONS = {
    "budget": {"max_price_wei": 10, "expected_units": 1, "max_total_units": 1}
}


def _offering(
    offering: str,
    *,
    mode: str,
    task: str,
    app: str,
    price: str = "1",
) -> Dict[str, Any]:
    return {
        "id": offering,
        "work_unit": "requests",
        "price_per_work_unit_wei": price,
        "extra": {
            "interaction_mode": mode,
            "task": task,
            "runner_app": app,
            "features": [task, "livepeer"],
        },
    }


def _loc_catalog() -> Dict[str, Any]:
    return {
        "items": [
            {
                "name": "openai:audio-transcriptions",
                "offerings": [
                    _offering(
                        "meeting-batch",
                        mode="http-multipart@v0",
                        task="transcription",
                        app="apps/audio",
                    ),
                    _offering(
                        "meeting-stream",
                        mode="ws-realtime@v0",
                        task="transcription",
                        app="apps/audio-stream",
                    ),
                ],
            },
            {
                "name": "openai:vision",
                "offerings": [
                    _offering(
                        "vision-general",
                        mode="http-reqresp@v0",
                        task="analyze",
                        app="apps/vision",
                    )
                ],
            },
            {
                "name": "object-detection",
                "offerings": [
                    _offering(
                        "rf-detr",
                        mode="http-reqresp@v0",
                        task="detect",
                        app="apps/detect",
                    )
                ],
            },
            {
                "name": "livepeer:session",
                "offerings": [
                    _offering(
                        "native-session",
                        mode="http-reqresp@v0",
                        task="session",
                        app="apps/session",
                    )
                ],
            },
            {
                "name": "openai:text-to-speech",
                "offerings": [
                    _offering(
                        "kokoro",
                        mode="http-reqresp@v0",
                        task="speech",
                        app="apps/tts",
                    )
                ],
            },
        ]
    }


def _configured_registry() -> CapabilityRegistry:
    return CapabilityRegistry.from_loc(
        _loc_catalog(),
        endpoint_configured=True,
        gateway_configured=True,
    )


def _result(invocation: Any) -> Dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "operation": invocation.operation,
            "received": dict(invocation.input),
        },
        "events": [{"event_type": f"{invocation.operation}.completed"}],
        "artifacts": [{"kind": "result", "uri": "artifact://result"}],
        "usage": {
            "work_units": 1,
            "billed_value_wei": "25",
            "budget": {"max_total_units": 1},
        },
        "provider_metadata": {"transport_test": True},
        "session": {"session_id": "session-test"},
    }


def _endpoint_client(registry: CapabilityRegistry) -> LivepeerCapabilityClient:
    handler = lambda *, invocation, entry: _result(invocation)
    transport = HandlerEndpointTransport(
        {
            "transcribe": handler,
            "stream_transcription": handler,
            "analyze_image": handler,
            "detect_objects": handler,
            "run_session": handler,
        }
    )
    return LivepeerCapabilityClient(
        registry=registry,
        providers={"endpoint": EndpointProvider(transport)},
    )


@dataclass
class _FakeGatewaySession:
    session_id: str = "gateway-session"
    app_url: str = "https://runner.test/app"
    runner_url: str = "https://runner.test"
    control_url: str = "https://runner.test/session/gateway-session"
    runner: Any = None
    status: str = "active"

    async def aclose(self):
        self.status = "closed"


@dataclass(frozen=True)
class _FakeGatewayPrice:
    price: int = 1
    currency: str = "wei"
    unit: str = "fixed"


@dataclass(frozen=True)
class _FakeGatewayRunner:
    url: str
    app: str
    runner_id: str = "runner-test"
    mode: str = "persistent"
    orchestrator_url: str = "https://orch.test"
    raw: Dict[str, Any] | None = None
    price_info: _FakeGatewayPrice = _FakeGatewayPrice()


@dataclass(frozen=True)
class _FakeGatewayCallResult:
    data: Dict[str, Any]
    runner_url: str
    runner: Any = None
    session_id: str = ""
    payment_session: Any = None
    content: bytes | None = None
    content_type: str = ""


class _FakeGatewayCursor:
    def __init__(self, candidates):
        self.candidates = tuple(candidates)
        self.rejections = []


class _FakeGateway:
    LiveRunnerCallResult = _FakeGatewayCallResult
    LiveRunnerInstance = _FakeGatewayRunner
    LiveRunnerSession = _FakeGatewaySession

    def __init__(self) -> None:
        self.selector_calls = []
        self.runner_calls = []
        self.closed = []
        self.call_error = None
        self.fail_on_call_number = None
        self.selector_error = None
        self.invalid_reservation = False
        self.cleanup_error = None

    async def runner_selector(self, **kwargs):
        self.selector_calls.append(kwargs)
        if self.selector_error is not None:
            raise self.selector_error
        app = kwargs["app"]
        return _FakeGatewayCursor(
            [_FakeGatewayRunner(url="https://runner.test/session", app=app)]
        )

    async def call_runner(self, **kwargs):
        self.runner_calls.append(kwargs)
        if self.call_error is not None and (
            self.fail_on_call_number is None
            or len(self.runner_calls) == self.fail_on_call_number
        ):
            raise self.call_error
        runner = kwargs.get("runner")
        if runner is not None:
            data = (
                {"ok": True}
                if self.invalid_reservation
                else {
                    "session_id": "gateway-session",
                    "app_url": "https://runner.test/app",
                    "control_url": "https://runner.test/session/gateway-session",
                }
            )
            return _FakeGatewayCallResult(
                data=data,
                runner_url=runner.url,
                runner=runner,
                session_id="gateway-session",
            )
        invocation = kwargs["payload"]
        return _FakeGatewayCallResult(data={
            "status": "success",
            "data": {
                "operation": invocation["operation"],
                "received": invocation["input"],
            },
            "events": [{"event_type": f"{invocation['operation']}.completed"}],
            "artifacts": [{"kind": "result", "uri": "artifact://result"}],
            "usage": {
                "work_units": 1,
                "billed_value_wei": "25",
                "budget": {"max_total_units": 1},
            },
            "provider_metadata": {"transport_test": True},
            "session": {"session_id": "session-test"},
        }, runner_url=kwargs["runner_url"])


def _gateway_client(
    registry: CapabilityRegistry,
    gateway: _FakeGateway,
) -> LivepeerCapabilityClient:
    transport = GatewaySDKSessionTransport(sdk=gateway)
    provider = GatewaySDKProvider(
        GatewaySDKConfig(
            signer_url="https://signer.test",
            signer_headers={"Authorization": "Bearer secret-test-token"},
            discovery_url="https://discovery.test",
            discovery_headers={"X-Discovery": "discovery-secret-token"},
            orchestrators=("https://orch-a.test",),
        ),
        transport=transport,
    )
    return LivepeerCapabilityClient(
        registry=registry,
        providers={"gateway_sdk": provider},
    )
