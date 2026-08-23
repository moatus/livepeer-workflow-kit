"""Endpoint/Gateway SDK parity failure contracts governed by SPEC 006 section 2.2 and Decision 021."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow.block_catalog import capability_diagnostic
from livepeer_roboflow.capabilities import audio_transcription
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor
from roboflow_livepeer_blocks.config import OPEN_CLEARINGHOUSE_API_KEY_ENV


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"


LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"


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
