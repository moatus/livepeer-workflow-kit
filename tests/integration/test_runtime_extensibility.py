"""Driver extensibility and transport neutrality of the Livepeer runtime."""

from __future__ import annotations

import asyncio
import ast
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
from tests.support.paths import repo_root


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
    request_model = application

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
        provider="endpoint",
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
        provider="endpoint",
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
        repo_root(__file__)
        / "livepeer_roboflow"
        / "capabilities"
        / "adapters.py"
    )
    assert adapters_path.is_absolute()
    legacy_source = adapters_path.read_text(encoding="utf-8")
    legacy_tree = ast.parse(legacy_source, filename=str(adapters_path))
    for token in (
        "importlib",
        "livepeer_roboflow.capabilities.text_completion",
        ".text_completion",
        "TextCompletionCapabilityAdapter",
        "_execute_persistent_transcription",
        "materialize_pcm16_mono_16khz",
        "stream_transcription_protocol",
        "GATEWAY_AUDIO_APPLICATION",
        "setattr(",
        "_pad_runner_price",
        "LivePaymentSession",
        "TEXT_COMPLETION_TASK",
        "from .text_completion import",
        "_gateway_application_payload",
    ):
        assert token not in legacy_source

    assert not any(
        isinstance(node, ast.ImportFrom)
        and node.module == "text_completion"
        and node.level == 1
        for node in ast.walk(legacy_tree)
    )
    assert not any(
        isinstance(node, ast.Import)
        and any(alias.name == "importlib" for alias in node.names)
        for node in ast.walk(legacy_tree)
    )
    assert '"TEXT" "_COMPLETION' not in legacy_source
    def constant_text(node: ast.AST) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return constant_text(node.left) + constant_text(node.right)
        if isinstance(node, ast.JoinedStr):
            return "".join(constant_text(value) for value in node.values)
        if isinstance(node, ast.FormattedValue):
            return constant_text(node.value)
        return ""

    assert not any(
        isinstance(node, ast.Call)
        and _call_name(node.func) in {"getattr", "importlib.import_module", "__import__"}
        and len(node.args) >= 2
        and any(
            marker in constant_text(arg)
            for arg in node.args
            for marker in ("TEXT_COMPLETION", "text_completion")
        )
        for node in ast.walk(legacy_tree)
    )


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def test_official_sdk_object_is_unmodified_after_runtime_client_construction() -> None:
    livepeer_gateway = pytest.importorskip(
        "livepeer_gateway",
        reason="runtime SDK transport neutrality check requires SDK 1.x",
    )
    import livepeer_gateway.live_runner as sdk_runner

    module_before = {
        "LivePaymentSession": sdk_runner.LivePaymentSession,
        "_pad_runner_price": sdk_runner._pad_runner_price,
    }
    GatewaySDKSessionTransport(sdk=livepeer_gateway)

    async def runner_selector(**_kwargs: Any) -> Any:
        return SimpleNamespace(candidates=[])

    async def call_runner(
        *,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        **_kwargs: Any,
    ) -> Any:
        del max_price, payment_authorizer
        return SimpleNamespace(data={})

    async def reserve_session(
        *,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        **_kwargs: Any,
    ) -> Any:
        del max_price, payment_authorizer
        return SimpleNamespace(aclose=lambda: None)

    async def start_scope(
        _orch_url: Any,
        _req: Any,
        *,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        **_kwargs: Any,
    ) -> Any:
        del max_price, payment_authorizer
        return SimpleNamespace()

    sdk = SimpleNamespace(
        runner_selector=runner_selector,
        call_runner=call_runner,
        reserve_session=reserve_session,
        start_scope=start_scope,
        marker=object(),
    )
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
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=30,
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
