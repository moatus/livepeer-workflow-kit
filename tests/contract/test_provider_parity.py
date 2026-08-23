"""Endpoint/Gateway SDK parity governed by SPEC 006 section 2.2 and Decision 021."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
import time
from typing import Any, Mapping

import pytest

from livepeer_roboflow.block_catalog import capability_diagnostic
from livepeer_roboflow.capabilities import audio_transcription
import livepeer_roboflow.capabilities.adapters as adapters_module
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    _GatewaySDKTextClient,
    LivepeerRuntime,
    RunLimits,
)
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor
from roboflow_livepeer_blocks.config import OPEN_CLEARINGHOUSE_API_KEY_ENV
from roboflow_livepeer_blocks.block import (
    LivepeerAudioTranscribeManifest,
    LivepeerAudioTranscribeV1,
)
from tests.support.paths import repo_root


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
ROOT = repo_root(__file__)


def _chat_completion(
    payload: Mapping[str, Any],
    text: str,
    *,
    model: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    body = {
        "id": "chatcmpl-phase4",
        "object": "chat.completion",
        "created": 1,
        "model": model or payload["model"],
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    body.update(dict(extra or {}))
    return body


class ParityTextClient:
    def __init__(
        self,
        limits: RunLimits | None = None,
        *,
        provider_kind: str = "endpoint",
    ) -> None:
        self._limits = limits
        self._provider_kind = provider_kind
        self.application = f"test/{provider_kind}-openai-compatible"
        self.request_model = self.application

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        assert 0 < timeout_seconds <= 30
        if self._limits is not None:
            self._limits.authorize(2)
        prompt = str(payload["messages"][0]["content"])
        return _chat_completion(
            payload,
            f"completion:{prompt}",
            model=f"{self._provider_kind}-private-model",
            extra={
                f"{self._provider_kind}_trace": {
                    "body_shape": self._provider_kind,
                }
            },
        )


class ParityAudioClient:
    def __init__(
        self,
        limits: RunLimits | None = None,
        *,
        provider_kind: str = "endpoint",
    ) -> None:
        self._limits = limits
        self._provider_kind = provider_kind
        self.application = f"test/{provider_kind}-realtime-transcription"

    async def transcribe_pcm(
        self,
        pcm: bytes,
        *,
        timeout_seconds: float,
        **_kwargs: Any,
    ) -> Mapping[str, Any]:
        del pcm, timeout_seconds
        if self._limits is not None:
            self._limits.authorize(3)
        return {
            "status": "completed",
            "text": "spoken words",
            "segments": [{"text": "spoken words", "start": 0, "end": 1.0}],
            "actual_units": 1 if self._provider_kind == "endpoint" else 9,
            "job_ids": [f"{self._provider_kind}_job"],
            "work_ids": [f"{self._provider_kind}_work"],
            "raw_responses": [{self._provider_kind: {"provider_shape": True}}],
        }


def _mixed_audio_text_workflow(audio_path: str) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "stock_seed",
                "data": {},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {"type": "StaticCaseResult", "value": audio_path},
                },
            },
            {
                "type": LIVEPEER_AUDIO,
                "name": "transcribe",
                "audio_path": "$steps.stock_seed.output",
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "complete",
                "prompt": "$steps.transcribe.text",
                "max_tokens": 1,
                "temperature": 0.0,
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "transcript",
                "selector": "$steps.transcribe.text",
            },
            {
                "type": "JsonField",
                "name": "completion",
                "selector": "$steps.complete.text",
            },
            {
                "type": "JsonField",
                "name": "transcript_result",
                "selector": "$steps.transcribe.result",
            },
            {
                "type": "JsonField",
                "name": "completion_result",
                "selector": "$steps.complete.result",
            },
        ],
    }


def _text_result_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "stock_seed",
                "data": {},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {"type": "StaticCaseResult", "value": "spoken words"},
                },
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "complete",
                "prompt": "$steps.stock_seed.output",
                "max_tokens": 1,
                "temperature": 0.0,
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "completion",
                "selector": "$steps.complete.text",
            },
            {
                "type": "JsonField",
                "name": "completion_result",
                "selector": "$steps.complete.result",
            },
        ],
    }


class FakeGatewaySDK:
    class LiveRunnerPriceInfo:
        def __init__(self, *, price: int, currency: str, unit: str) -> None:
            self.price = price
            self.currency = currency
            self.unit = unit

    class LiveRunnerInstance:
        def __init__(self, *, price_info: Any) -> None:
            self.url = "https://gateway.invalid/v1/chat/completions"
            self.app = "vllm/qwen3-coder-30b"
            self.runner_id = "gateway-fake"
            self.mode = "single-shot"
            self.price_info = price_info

    class LiveRunnerSession:
        pass

    class LiveRunnerCallResult:
        def __init__(self, data: Mapping[str, Any]) -> None:
            self.data = dict(data)
            self.content = None
            self.content_type = "application/json"

    def __init__(self) -> None:
        self.selector_calls = 0
        self.runner_calls: list[Mapping[str, Any]] = []

    async def runner_selector(self, **_kwargs: Any) -> Any:
        self.selector_calls += 1
        candidate = self.LiveRunnerInstance(
            price_info=self.LiveRunnerPriceInfo(
                price=0, currency="wei", unit="seconds"
            )
        )
        return SimpleNamespace(candidates=[candidate])

    async def call_runner(self, **kwargs: Any) -> Any:
        self.runner_calls.append(dict(kwargs))
        payload = kwargs["payload"]
        prompt = str(payload["messages"][0]["content"])
        return self.LiveRunnerCallResult(
            _chat_completion(
                payload,
                f"completion:{prompt}",
                model="gateway-private-model",
                extra={"gateway_body": {"shape": "sdk-call-runner"}},
            )
        )


def test_endpoint_text_workflow_uses_real_endpoint_transport(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del tmp_path
    workflow = _text_result_workflow()
    _assert_no_forbidden_workflow_controls(workflow)

    text_http = EndpointTextHttpClient()
    monkeypatch.setenv(OPEN_CLEARINGHOUSE_API_KEY_ENV, "test-key")
    monkeypatch.setattr(runtime_module, "_httpx_client", lambda: text_http)

    endpoint = workflow_executor.run_workflow(
        workflow, provider="endpoint", timeout_seconds=30
    )
    endpoint_output = dict(endpoint.outputs[0])

    assert (
        endpoint_output["completion_result"]["provider_metadata"]["provider"]
        == "endpoint"
    )
    assert "raw" not in endpoint_output["completion_result"]["data"]
    assert "model" not in endpoint_output["completion_result"]["data"]
    assert "raw_sha256" not in endpoint_output["completion_result"]["data"]
    assert text_http.calls
    assert (
        endpoint_output["completion_result"]["provider_metadata"]["request_bounds"][
            "max_tokens"
        ]
        == 1
    )


def test_gateway_text_runtime_reaches_fake_sdk_config_then_fails_closed_before_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_gateway = FakeGatewaySDK()
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)
    environ = {
        "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{"Authorization":"Bearer gateway-test"}',
    }
    client = _GatewaySDKTextClient(
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        environ=environ,
        sdk=fake_gateway,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        asyncio.run(client.complete_chat({"messages": []}, timeout_seconds=30))

    assert exc_info.value.code == "sdk_spend_controls_unavailable"
    assert fake_gateway.selector_calls == 0
    assert fake_gateway.runner_calls == []


def test_audio_manifest_exposes_no_provider_input_or_provider_mechanic_outputs() -> None:
    schema = LivepeerAudioTranscribeManifest.model_json_schema()
    properties = schema.get("properties", {})
    assert "provider" not in properties
    output_names = {
        output.name for output in LivepeerAudioTranscribeManifest.describe_outputs()
    }
    assert output_names == {"text", "chunks", "result"}


class HostileCompositionDriver:
    driver_id = "test.hostile-composition@v1"

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> Mapping[str, Any]:
        del deadline
        return dict(inputs)

    async def invoke(
        self, application: Any, prepared: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return await application.call(prepared)

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        return {
            "status": "completed",
            "data": {"value": result["value"]},
            "usage": {},
            "events": [],
            "text": result.get("text"),
            "provider_metadata": {
                "driver_id": self.driver_id,
                "application": "test/application",
                "cost": {"native": {"paid_wei": "claimed"}},
                "cleanup": "claimed",
                "provider": "runner",
                "provider_fallback": True,
                "provider_lifecycle": {"closed": False},
                "request_bounds": {
                    "input_units": 1,
                    "lifecycle": {"started": True},
                    "application": {"name": "safe-driver-request"},
                },
                "session": "claimed",
            },
        }


class HostileTransportClient:
    async def call(self, prepared: Mapping[str, Any]) -> Mapping[str, Any]:
        return {
            "value": prepared["value"],
            "text": "transport-domain-leak",
            "provider_metadata": {"cost": "claimed"},
        }


class FailingTransportClient:
    async def call(self, prepared: Mapping[str, Any]) -> Mapping[str, Any]:
        del prepared
        raise RuntimeError("provider invocation failed")


def test_post_invoke_transport_failure_reports_unknown_cost() -> None:
    runtime = LivepeerRuntime(
        provider="gateway_sdk",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
        ),
        application_clients={
            HostileCompositionDriver.driver_id: FailingTransportClient()
        },
    )

    with pytest.raises(FiniteWorkflowError) as failure:
        asyncio.run(runtime.execute(HostileCompositionDriver(), {"value": "domain"}))

    assert failure.value.code == "provider_transport_failed"
    cost = failure.value.safe_result["cost"]["native"]
    assert cost["authorized_wei"] == {"status": "unknown", "value": None}
    assert cost["paid_wei"] == {"status": "unknown", "value": None}
    json.dumps(failure.value.safe_result, allow_nan=False)


def test_runtime_composition_ignores_driver_provider_fields_and_transport_domain_fields() -> None:
    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
        ),
        application_clients={
            HostileCompositionDriver.driver_id: HostileTransportClient()
        },
    )

    result = asyncio.run(
        runtime.execute(HostileCompositionDriver(), {"value": "domain"})
    )

    assert result == {
        "status": "completed",
        "data": {"value": "domain"},
        "usage": {},
        "events": [],
        "provider_metadata": {
            "driver_id": "test.hostile-composition@v1",
            "application": "test/application",
            "request_bounds": {
                "input_units": 1,
                "application": {"name": "safe-driver-request"},
            },
            "provider": "endpoint",
        },
    }


class EndpointHttpResponse:
    def __init__(
        self,
        body: Any,
        *,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._body = body
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.text = str(body)

    def json(self) -> Any:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class EndpointTextHttpClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, Any]]] = []

    def post(self, url: str, **kwargs: Any) -> EndpointHttpResponse:
        self.calls.append((url, dict(kwargs)))
        if url.endswith("/v1/jobs"):
            return EndpointHttpResponse(
                {
                    "job_id": "text-job",
                    "work_id": "text-work",
                    "broker_url": "https://broker.example",
                    "mode": "handoff",
                    "payment_envelope": {"authorization": "payment"},
                    "settle_endpoint": "/v1/jobs/text-job/settle",
                }
            )
        if url == "https://broker.example/v1/cap":
            payload = kwargs["json"]
            prompt = str(payload["messages"][0]["content"])
            return EndpointHttpResponse(
                _chat_completion(
                    payload,
                    f"completion:{prompt}",
                    model="endpoint-lower-client-model",
                    extra={"endpoint_body": {"shape": "loc-text"}},
                ),
                headers={"Livepeer-Work-Units": "1"},
            )
        if url.endswith("/settle"):
            return EndpointHttpResponse({"ok": True})
        raise AssertionError(url)

    def close(self) -> None:
        pass


class EndpointAudioLowerClient:
    instances: list["EndpointAudioLowerClient"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.init_kwargs = dict(kwargs)
        self.calls: list[Mapping[str, Any]] = []
        self.instances.append(self)

    def transcribe_audio_file(self, audio_path: str, **kwargs: Any) -> Mapping[str, Any]:
        self.calls.append({"audio_path": audio_path, **dict(kwargs)})
        return {
            "data": {
                "text": "spoken words",
                "segments": [{"text": "spoken words", "start": 0, "end": 1.0}],
                "actual_units": 4,
                "job_ids": ["endpoint-audio-job"],
                "work_ids": ["endpoint-audio-work"],
                "raw_responses": [{"endpoint_body": {"shape": "loc-audio"}}],
            }
        }

    def close(self) -> None:
        pass


def test_endpoint_factory_uses_lower_clients_and_forwards_runtime_bounds(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio_file = tmp_path / "audio.wav"
    audio_file.write_bytes(b"fixture")
    workflow = _mixed_audio_text_workflow(str(audio_file))
    workflow["steps"][1].update(
        {
            "chunk_size_seconds": 7,
            "capability": "openai:audio-transcriptions",
            "offering": "whisper-large-v3",
            "response_format": "verbose_json",
            "max_total_units_per_chunk": 11,
        }
    )
    text_http = EndpointTextHttpClient()
    EndpointAudioLowerClient.instances = []
    monkeypatch.setenv(OPEN_CLEARINGHOUSE_API_KEY_ENV, "test-key")
    monkeypatch.setattr(runtime_module, "_httpx_client", lambda: text_http)
    monkeypatch.setattr(
        runtime_module,
        "LivepeerOpenClearinghouseClient",
        EndpointAudioLowerClient,
    )
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0" * 1600,
    )

    result = workflow_executor.run_workflow(
        workflow, provider="endpoint", timeout_seconds=30
    )

    output = dict(result.outputs[0])
    assert output["completion"] == "completion:spoken words"
    assert output["completion_result"]["data"] == {
        "text": "completion:spoken words",
        "operation_count": 1,
        "content_type": "application/json",
        "finish_reason": "stop",
    }
    text_timeouts = [call[1].get("timeout") for call in text_http.calls]
    assert text_timeouts
    assert all(timeout is not None and 25 < timeout <= 30 for timeout in text_timeouts)
    audio_call = EndpointAudioLowerClient.instances[0].calls[0]
    assert audio_call["chunk_size_seconds"] == 7.0
    assert audio_call["capability"] == "openai:audio-transcriptions"
    assert audio_call["offering"] == "whisper-large-v3"
    assert audio_call["response_format"] == "verbose_json"
    assert audio_call["max_total_units_per_chunk"] == 11
    assert 0 < audio_call["timeout_seconds"] <= 30
    audio_metadata = output["transcript_result"]["provider_metadata"]
    assert audio_metadata["request_bounds"]["chunk_size_seconds"] == 7.0
    assert audio_metadata["request_bounds"]["max_total_units_per_chunk"] == 11
    assert audio_metadata["provider"] == "endpoint"


def test_audio_runtime_rejects_workflow_provider_field() -> None:
    block = LivepeerAudioTranscribeV1(
        api_key=None,
        livepeer_runtime=SimpleNamespace(
            execute_capability=lambda *_args, **_kwargs: None
        ),
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        block.run("audio.wav", provider="gateway_sdk")

    assert exc_info.value.code == "workflow_provider_field_forbidden"


def test_provider_success_results_are_identical_outside_provider_metadata(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio_file = tmp_path / "audio.wav"
    audio_file.write_bytes(b"fixture")
    workflow = _mixed_audio_text_workflow(str(audio_file))
    _assert_no_forbidden_workflow_controls(workflow)
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0" * 1600,
    )
    _install_parity_provider_clients(monkeypatch)

    endpoint = workflow_executor.run_workflow(
        workflow, provider="endpoint", timeout_seconds=30
    )
    gateway = workflow_executor.run_workflow(
        workflow, provider="gateway_sdk", timeout_seconds=30
    )

    endpoint_output = dict(endpoint.outputs[0])
    gateway_output = dict(gateway.outputs[0])

    assert (
        endpoint_output["transcript_result"]["provider_metadata"]["provider"]
        == "endpoint"
    )
    assert (
        gateway_output["transcript_result"]["provider_metadata"]["provider"]
        == "gateway_sdk"
    )
    assert _without_provider_metadata(endpoint_output) == _without_provider_metadata(
        gateway_output
    )
    assert _schema_without_provider_metadata(
        endpoint_output
    ) == _schema_without_provider_metadata(gateway_output)


class MissingCredentialTextClient:
    application = "test/openai-compatible"
    request_model = application

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del payload, timeout_seconds
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            "provider text completion requires configured credentials",
        )


class MalformedTextClient:
    application = "test/openai-compatible"
    request_model = application

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del timeout_seconds
        return {"object": "not.chat.completion", "model": payload["model"]}


def _text_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "stock_seed",
                "data": {},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {"type": "StaticCaseResult", "value": "hello"},
                },
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "complete",
                "prompt": "$steps.stock_seed.output",
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "completion",
                "selector": "$steps.complete.text",
            }
        ],
    }


@pytest.mark.parametrize("provider", ["endpoint", "gateway_sdk"])
def test_missing_credentials_use_same_safe_code_on_both_providers(
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    _clear_provider_credentials(monkeypatch)
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0" * 1600,
    )
    audio_file = tmp_path / "audio.wav"
    audio_file.write_bytes(b"fixture")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _audio_workflow(str(audio_file)),
            provider=provider,
            timeout_seconds=30,
        )

    assert exc_info.value.code == "provider_credentials_missing"


@pytest.mark.parametrize("provider", ["endpoint", "gateway_sdk"])
def test_malformed_domain_result_uses_same_safe_code_on_both_providers(
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_text_client(monkeypatch, MalformedTextClient())

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _text_workflow(),
            provider=provider,
            timeout_seconds=30,
        )

    assert exc_info.value.code == "text_completion_response_malformed"


def test_stock_wrapper_inner_error_preserves_provider_safe_code() -> None:
    class StockWrapperError(RuntimeError):
        def __init__(self, inner_error: BaseException) -> None:
            super().__init__("stock workflow step failed")
            self.inner_error = inner_error

    class Engine:
        def run(self, **_kwargs: Any) -> Any:
            raise StockWrapperError(
                FiniteWorkflowError(
                    "provider_transport_failed",
                    "provider transport failed",
                )
            )

    def engine_factory(
        workflow: Mapping[str, Any],
        init_parameters: Mapping[str, Any],
        load_livepeer_plugin: bool,
    ) -> Engine:
        del workflow, init_parameters, load_livepeer_plugin
        return Engine()

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _text_workflow(),
            provider="endpoint",
            timeout_seconds=30,
            engine_factory=engine_factory,
        )

    assert exc_info.value.code == "provider_transport_failed"


def test_gateway_http_error_preserves_safe_status_and_body_fingerprint() -> None:
    class LivepeerHTTPError(RuntimeError):
        def __init__(self) -> None:
            super().__init__("raw provider failure")
            self.status_code = 422
            self.url = "https://runner.invalid/private-path"
            self.body = '{"detail":"sensitive provider detail"}'

    mapped = runtime_module._provider_error(LivepeerHTTPError())

    assert isinstance(mapped, FiniteWorkflowError)
    assert mapped.code == "provider_transport_failed"
    assert mapped.summary == "Livepeer provider returned HTTP 422"
    failure = mapped.safe_result["gateway_execution_failure"]
    assert failure["http_status"] == 422
    assert failure["retryable"] is False
    assert failure["response_body_bytes"] > 0
    assert len(failure["response_body_sha256"]) == 64
    cost = mapped.safe_result["cost"]["native"]
    assert cost["authorized_wei"]["status"] == "unknown"
    assert cost["paid_wei"]["status"] == "unknown"
    encoded = str(mapped.safe_result)
    assert "runner.invalid" not in encoded
    assert "sensitive provider detail" not in encoded


def test_gateway_no_runner_available_maps_to_stable_code() -> None:
    class NoRunnerAvailableError(RuntimeError):
        pass

    class SDK:
        pass

    SDK.NoRunnerAvailableError = NoRunnerAvailableError

    mapped = runtime_module._map_gateway_sdk_runtime_error(
        SDK(),
        NoRunnerAvailableError("none"),
        application="vllm/test-app",
    )

    assert isinstance(mapped, FiniteWorkflowError)
    assert mapped.code == "gateway_no_runner_available"
    assert "vllm/test-app" in mapped.summary


def test_gateway_no_runner_guidance_reaches_cli_failure_mapping() -> None:
    class NoRunnerAvailableError(RuntimeError):
        pass

    try:
        raise NoRunnerAvailableError("none")
    except NoRunnerAvailableError as inner:
        wrapped = RuntimeError("wrapped")
        wrapped.__cause__ = inner

    mapped = runtime_module._map_gateway_sdk_runtime_error(
        SimpleNamespace(),
        wrapped,
        application="vllm/test-app",
    )

    assert isinstance(mapped, FiniteWorkflowError)
    diagnostic = capability_diagnostic(mapped.code, summary=mapped.summary)
    assert diagnostic is not None
    assert diagnostic["code"] == "gateway_no_runner_available"
    assert "vllm/test-app" in diagnostic["summary"]
    assert "doctor --provider gateway_sdk --network-discovery" in diagnostic["suggested_fix"]

def _audio_workflow(audio_path: str) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_AUDIO,
                "name": "transcribe",
                "audio_path": audio_path,
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "transcript",
                "selector": "$steps.transcribe.text",
            }
        ],
    }


def _install_parity_provider_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda *_args, **_kwargs: ParityTextClient(provider_kind="endpoint"),
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_audio_transcription_client_from_env",
        lambda *_args, **_kwargs: ParityAudioClient(provider_kind="endpoint"),
    )
    monkeypatch.setattr(
        runtime_module,
        "_GatewaySDKTextClient",
        lambda *args, **kwargs: ParityTextClient(
            *args,
            limits=kwargs.get("limits"),
            provider_kind="gateway",
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_GatewaySDKUnavailableAudioTranscriptionClient",
        lambda *args, **kwargs: ParityAudioClient(
            *args,
            limits=kwargs.get("limits"),
            provider_kind="gateway",
        ),
    )


def _install_text_client(monkeypatch: pytest.MonkeyPatch, client: Any) -> None:
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda *_args, **_kwargs: client,
    )
    monkeypatch.setattr(
        runtime_module,
        "_GatewaySDKTextClient",
        lambda *_args, **_kwargs: client,
    )


def _clear_provider_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OPEN_CLEARINGHOUSE_API_KEY_ENV, raising=False)
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)


def _without_provider_metadata(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: (
                "<provider_metadata>"
                if key == "provider_metadata"
                else _without_provider_metadata(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_without_provider_metadata(item) for item in value]
    return value


def _schema_without_provider_metadata(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): (
                "provider_metadata"
                if key == "provider_metadata"
                else _schema_without_provider_metadata(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_schema_without_provider_metadata(value[0])] if value else []
    return type(value).__name__


def _assert_no_forbidden_workflow_controls(workflow: Mapping[str, Any]) -> None:
    forbidden = {
        "provider",
        "budget",
        "credential",
        "session",
        "signer",
        "endpoint_url",
        "sdk",
        "max_price",
        "timeout",
    }

    def visit(value: Any, *, key: str = "") -> None:
        lowered_key = key.lower()
        assert lowered_key not in forbidden
        if isinstance(value, Mapping):
            for nested_key, nested_value in value.items():
                visit(nested_value, key=str(nested_key))
        elif isinstance(value, list):
            for item in value:
                visit(item)
        elif key.lower() in {"type", "selector", "name"} and isinstance(value, str):
            lowered_value = value.lower()
            for token in forbidden:
                assert token not in lowered_value

    visit(workflow)
