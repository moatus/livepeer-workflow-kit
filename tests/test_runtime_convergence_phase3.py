"""Phase 3 runtime-convergence coverage for transcription drivers."""

from __future__ import annotations

import asyncio
import ast
from pathlib import Path
import inspect
import time
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow.capabilities import audio_transcription
from livepeer_roboflow.capabilities.adapters import (
    GatewaySDKConfig,
    GatewaySDKSessionTransport,
)
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    GatewaySDKPersistentApplicationClient,
    LivepeerRuntime,
    RunLimits,
)
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"


def _chat_completion(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-phase3",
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


class AuthorizingTextClient:
    application = "test/openai-compatible"

    def __init__(self, limits: RunLimits) -> None:
        self.limits = limits
        self.calls: list[str] = []

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del timeout_seconds
        self.limits.authorize(4)
        prompt = str(payload["messages"][0]["content"])
        self.calls.append(prompt)
        return _chat_completion(payload, f"text:{prompt}")


class AuthorizingAudioClient:
    application = "test/realtime-transcription"

    def __init__(self, limits: RunLimits) -> None:
        self.limits = limits
        self.pcm_lengths: list[int] = []

    async def transcribe_pcm(
        self,
        pcm: bytes,
        *,
        timeout_seconds: float,
        **_kwargs: Any,
    ) -> Mapping[str, Any]:
        del timeout_seconds
        self.limits.authorize(3)
        self.pcm_lengths.append(len(pcm))
        return {
            "status": "completed",
            "text": "spoken words",
            "segments": [{"text": "spoken words", "start": 0, "end": 1.0}],
            "actual_units": 1,
            "job_ids": ["job_1"],
            "work_ids": ["work_1"],
            "raw_responses": [{"id": "raw_1"}],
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
                    "default": {
                        "type": "StaticCaseResult",
                        "value": audio_path,
                    },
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
        ],
    }


def test_transcription_and_text_blocks_share_runtime_and_run_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio_file = tmp_path / "audio.wav"
    audio_file.write_bytes(b"fixture")
    limits = RunLimits(
        deadline=time.monotonic() + 30,
        cancellation=CancellationState(),
        max_price_wei=10,
    )
    text_client = AuthorizingTextClient(limits)
    audio_client = AuthorizingAudioClient(limits)
    runtime = LivepeerRuntime(
        provider="gateway_sdk",
        limits=limits,
        text_client=text_client,
        audio_transcription_client=audio_client,
    )

    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0" * 1600,
    )
    monkeypatch.setattr(
        runtime_module, "create_livepeer_runtime", lambda **_kwargs: runtime
    )

    result = workflow_executor.run_workflow(
        _mixed_audio_text_workflow(str(audio_file)),
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
    )

    assert result.contains_livepeer_blocks is True
    assert list(result.outputs) == [
        {"transcript": "spoken words", "completion": "text:spoken words"}
    ]
    assert limits.authorized_wei == 7
    assert text_client.calls == ["spoken words"]
    assert audio_client.pcm_lengths == [3200]
    assert runtime.close_count == 1


def test_gateway_sdk_transports_have_no_task_protocol_or_module_coupling() -> None:
    for cls in (GatewaySDKSessionTransport, GatewaySDKPersistentApplicationClient):
        source = inspect.getsource(cls)
        forbidden = (
            "invocation.task ==",
            "TEXT_COMPLETION_TASK",
            "livepeer-example/realtime-transcription",
            "materialize_pcm16_mono_16khz",
            "stream_transcription_protocol",
            "setattr(",
            "_pad_runner_price",
            "LivePaymentSession",
            "roboflow_livepeer_blocks",
        )
        for token in forbidden:
            assert token not in source

    adapters_path = (
        Path(__file__).resolve().parents[1]
        / "livepeer_roboflow"
        / "capabilities"
        / "adapters.py"
    )
    legacy_source = adapters_path.read_text(encoding="utf-8")
    legacy_tree = ast.parse(legacy_source, filename=str(adapters_path))
    for token in (
        "_execute_persistent_transcription",
        "materialize_pcm16_mono_16khz",
        "stream_transcription_protocol",
        "GATEWAY_AUDIO_APPLICATION",
        "setattr(",
        "_pad_runner_price",
        "LivePaymentSession",
    ):
        assert token not in legacy_source

    explicit_text_imports = {
        alias.name
        for node in ast.walk(legacy_tree)
        if isinstance(node, ast.ImportFrom)
        and node.module == "text_completion"
        and node.level == 1
        for alias in node.names
    }
    assert {
        "TEXT_COMPLETION_BLOCK_DISCRIMINATOR",
        "TEXT_COMPLETION_OPERATION",
        "TEXT_COMPLETION_REQUEST_PROFILE",
        "TEXT_COMPLETION_TASK",
        "TextCompletionApplicationContract",
        "TextCompletionInputs",
        "TextCompletionProfileError",
        "normalize_text_completion_response",
    } <= explicit_text_imports
    assert not any(
        isinstance(node, ast.ImportFrom)
        and node.level == 1
        and node.module is None
        and any(alias.name == "text_completion" for alias in node.names)
        for node in ast.walk(legacy_tree)
    )
    assert '"TEXT" "_COMPLETION' not in legacy_source
    def constant_text(node: ast.AST) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return constant_text(node.left) + constant_text(node.right)
        return ""

    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and "TEXT_COMPLETION" in constant_text(node.args[1])
        for node in ast.walk(legacy_tree)
    )
    assert "_gateway_application_payload" in legacy_source


def test_official_sdk_object_is_unmodified_after_runtime_client_construction() -> None:
    livepeer_gateway = pytest.importorskip("livepeer_gateway")
    import livepeer_gateway.live_runner as sdk_runner

    module_before = {
        "LivePaymentSession": sdk_runner.LivePaymentSession,
        "_pad_runner_price": sdk_runner._pad_runner_price,
    }
    GatewaySDKSessionTransport(sdk=livepeer_gateway)

    async def reserve_session(**_kwargs: Any) -> Any:
        return SimpleNamespace(aclose=lambda: None)

    sdk = SimpleNamespace(reserve_session=reserve_session, marker=object())
    before = dict(vars(sdk))

    GatewaySDKPersistentApplicationClient(
        application="test/application",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
        config=GatewaySDKConfig(
            signer_url="https://signer.invalid",
            signer_headers={"Authorization": "fixture"},
        ),
        exact_spend_ceiling=True,
    )

    assert vars(sdk) == before
    assert sdk_runner.LivePaymentSession is module_before["LivePaymentSession"]
    assert sdk_runner._pad_runner_price is module_before["_pad_runner_price"]


def test_missing_sdk_persistent_primitive_has_actionable_safe_code() -> None:
    with pytest.raises(FiniteWorkflowError) as exc_info:
        GatewaySDKPersistentApplicationClient(
            application="test/application",
            limits=RunLimits(
                deadline=time.monotonic() + 30,
                cancellation=CancellationState(),
                max_price_wei=10,
            ),
            sdk=SimpleNamespace(),
            config=GatewaySDKConfig(
                signer_url="https://signer.invalid",
                signer_headers={"Authorization": "fixture"},
            ),
        )

    assert exc_info.value.code == "sdk_persistent_session_unavailable"


class ThirdDriver:
    driver_id = "test.third-driver@v1"

    async def prepare(self, inputs: Mapping[str, Any], *, deadline: float) -> Mapping[str, Any]:
        del deadline
        return dict(inputs)

    async def invoke(self, application: Any, prepared: Mapping[str, Any]) -> Mapping[str, Any]:
        return await application.echo(prepared)

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        return {
            "status": "completed",
            "data": {"value": result["value"]},
            "provider_metadata": {"driver_id": self.driver_id},
        }


class ThirdApplicationClient:
    async def echo(self, value: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"value": value["value"]}


class ThirdDriverError(ValueError):
    code = "third_driver_malformed_result"
    summary = "third driver returned a malformed result"


def test_synthetic_third_driver_executes_without_runtime_or_transport_edits() -> None:
    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
        ),
        application_clients={
            ThirdDriver.driver_id: ThirdApplicationClient(),
        },
    )

    result = asyncio.run(runtime.execute(ThirdDriver(), {"value": "third"}))

    assert result["data"] == {"value": "third"}
    assert result["provider_metadata"]["provider"] == "endpoint"


class ThirdDriverSafeFailure:
    driver_id = "test.third-driver@v1"

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> Mapping[str, Any]:
        del deadline
        return dict(inputs)

    async def invoke(
        self, application: Any, prepared: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        return await application.echo(prepared)

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        del result
        raise ThirdDriverError


def test_synthetic_third_driver_safe_error_preserves_code_without_runtime_edits() -> None:
    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
        ),
        application_clients={
            ThirdDriverSafeFailure.driver_id: ThirdApplicationClient(),
        },
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        asyncio.run(runtime.execute(ThirdDriverSafeFailure(), {"value": "third"}))

    assert exc_info.value.code == "third_driver_malformed_result"
