"""Gateway SDK spend-control runtime and session tests."""


from __future__ import annotations

import asyncio
import os
from pathlib import Path
import time
from typing import Any, Mapping

import pytest

from livepeer_roboflow.capabilities import audio_transcription
from livepeer_roboflow.block_catalog import describe_installed_block
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    GatewaySDKPersistentApplicationClient,
    RunLimits,
    _GatewaySDKTextClient,
    detect_gateway_sdk_spend_controls,
)
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor
from tests.support.gateway_spend import (
    LIVEPEER_IMAGE,
    LIVEPEER_TEXT,
    BranchSpendSDK,
    FirstCandidatePriceRejectingBranchSDK,
    PriceRejectingBranchSDK,
    StockSDK,
    ThreadedAuthorizerBranchSDK,
    _audio_workflow,
    _install_gateway_fixture,
    _mixed_text_workflow,
)


def test_pipeline_mode_first_over_ceiling_operation_refuses_before_signer_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=11)
    _install_gateway_fixture(monkeypatch, sdk)
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=None,
        execution_mode="pipeline",
        operation_timeout_seconds=30,
    )

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            asyncio.run(
                runtime.execute(
                    runtime_module.OpenAITextCompletionDriver(),
                    {
                        "prompt": "hello",
                        "max_tokens": 1,
                        "temperature": 0.0,
                    },
                )
            )
    finally:
        asyncio.run(runtime.aclose())

    assert exc_info.value.code == "native_budget_exceeded"
    assert sdk.signer_io_count == 0
    assert len(sdk.call_runner_calls) == 1
    assert sdk.call_runner_calls[0]["max_price"] == 10
    assert runtime.limits.authorized_wei == 0
    assert runtime.close_count == 1


def test_pipeline_mode_omitted_gateway_ceiling_remains_unlimited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=11)
    _install_gateway_fixture(monkeypatch, sdk)
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=None,
        timeout_seconds=None,
        execution_mode="pipeline",
        operation_timeout_seconds=30,
    )

    try:
        result = asyncio.run(
            runtime.execute(
                runtime_module.OpenAITextCompletionDriver(),
                {
                    "prompt": "hello",
                    "max_tokens": 1,
                    "temperature": 0.0,
                },
            )
        )
    finally:
        asyncio.run(runtime.aclose())

    assert result["status"] == "completed"
    assert sdk.signer_io_count == 1
    assert sdk.call_runner_calls[0]["max_price"] is None
    assert runtime.limits.authorized_wei == 11
    assert result["provider_metadata"]["cost"]["native"]["authorized_wei"] == "11"
    assert runtime.close_count == 1


def test_pipeline_mode_threaded_authorizer_reports_shared_spend_delta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = ThreadedAuthorizerBranchSDK(attempt_price_wei=4)
    _install_gateway_fixture(monkeypatch, sdk)
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=None,
        execution_mode="pipeline",
        operation_timeout_seconds=30,
    )

    try:
        result = asyncio.run(
            runtime.execute(
                runtime_module.OpenAITextCompletionDriver(),
                {
                    "prompt": "hello",
                    "max_tokens": 1,
                    "temperature": 0.0,
                },
            )
        )
    finally:
        asyncio.run(runtime.aclose())

    assert result["status"] == "completed"
    assert sdk.signer_io_count == 1
    assert runtime.limits.authorized_wei == 4
    assert result["provider_metadata"]["cost"]["native"]["authorized_wei"] == "4"
    assert runtime.close_count == 1


def test_gateway_text_runtime_routes_by_app_but_sends_served_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=1)
    _install_gateway_fixture(monkeypatch, sdk)
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
    )

    try:
        result = asyncio.run(
            runtime.execute(
                runtime_module.OpenAITextCompletionDriver(),
                {
                    "prompt": "hello",
                    "max_tokens": 1,
                    "temperature": 0.0,
                },
            )
        )
    finally:
        asyncio.run(runtime.aclose())

    assert result["status"] == "completed"
    assert sdk.selector_calls[0]["app"] == "vllm/qwen3-coder-30b"
    assert sdk.call_runner_calls[0]["payload"]["model"] == "qwen3-coder-30b"
    assert result["provider_metadata"]["cost"]["native"]["authorized_wei"] == "1"


def test_workflow_runtime_uses_pre_stock_import_gateway_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK()
    _install_gateway_fixture(monkeypatch, sdk)

    class Engine:
        def __init__(self, runtime_ref: Any) -> None:
            self._runtime_ref = runtime_ref

        def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
            del runtime_parameters
            result = runtime_module.run_async_sync(
                self._runtime_ref.execute(
                    runtime_module.OpenAITextCompletionDriver(),
                    {
                        "prompt": "hello",
                        "max_tokens": 1,
                        "temperature": 0.0,
                    },
                )
            )
            return [{"text": result["data"]["text"]}]

    def engine_factory(
        _workflow: Mapping[str, Any],
        init_parameters: Mapping[str, Any],
        _load_livepeer_plugin: bool,
    ) -> Engine:
        monkeypatch.setenv("LIVEPEER_GATEWAY_TOKEN", "late-dotenv-token")
        return Engine(init_parameters[workflow_executor.LIVEPEER_RUNTIME_INIT_PARAMETER])

    result = workflow_executor.run_workflow(
        _mixed_text_workflow(),
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
        engine_factory=engine_factory,
    )

    assert result.outputs == [{"text": "completion:hello"}]
    assert os.environ["LIVEPEER_GATEWAY_TOKEN"] == "late-dotenv-token"
    assert sdk.signer_io_count == 1


def test_detection_on_session_closes_once_after_metered_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK()
    _install_gateway_fixture(monkeypatch, sdk)
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0" * 1600,
    )

    async def refuse_after_reservation(
        _session: Any, _pcm: bytes, **_kwargs: Any
    ) -> Any:
        raise sdk.PaymentNotAuthorized("metered tick refused")

    monkeypatch.setattr(
        audio_transcription,
        "stream_transcription_protocol",
        refuse_after_reservation,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _audio_workflow(str(audio_path)),
            provider="gateway_sdk",
            max_price_wei=10,
            timeout_seconds=30,
        )

    assert exc_info.value.code == "gateway_payment_not_authorized"
    assert len(sdk.sessions) == 1
    assert sdk.sessions[0].close_count == 1
    assert sdk.reserve_session_calls[0]["max_price"] == 10


def test_persistent_client_uses_sdk_reservation_spend_controls() -> None:
    sdk = BranchSpendSDK(attempt_price_wei=5)
    client = GatewaySDKPersistentApplicationClient(
        application="test/application",
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
        config=runtime_module.GatewaySDKConfig(
            signer_url="https://signer.invalid",
            signer_headers={"Authorization": "fixture"},
        ),
    )

    first_session = asyncio.run(client.reserve_session(timeout_seconds=30))
    second_session = asyncio.run(client.reserve_session(timeout_seconds=30))
    asyncio.run(client.aclose())
    asyncio.run(client.aclose())

    assert first_session is sdk.sessions[0]
    assert second_session is sdk.sessions[1]
    assert [call["max_price"] for call in sdk.reserve_session_calls] == [10, 10]
    assert [session.close_count for session in sdk.sessions] == [1, 1]
