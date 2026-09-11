"""Gateway SDK spend-control detection and fail-closed tests."""


from __future__ import annotations

import asyncio
import os
from pathlib import Path
import time
from types import SimpleNamespace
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
from livepeer_roboflow.capabilities.image_analysis import IMAGE_ANALYSIS_TASK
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


def test_gateway_sdk_spend_controls_are_feature_detected_by_signature() -> None:
    detected = detect_gateway_sdk_spend_controls(BranchSpendSDK())
    stock = detect_gateway_sdk_spend_controls(StockSDK())

    assert detected.available is True
    assert detected.missing_capabilities == ()
    assert stock.available is False
    assert "call_runner(max_price, payment_authorizer)" in stock.missing_capabilities
    assert "reserve_session(max_price, payment_authorizer)" in stock.missing_capabilities
    assert "start_scope(max_price, payment_authorizer)" in stock.missing_capabilities


def test_gateway_catalog_executability_is_decoupled_from_spend_controls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: BranchSpendSDK())
    detected = describe_installed_block(LIVEPEER_TEXT)
    assert detected["livepeer"]["executability"]["gateway_sdk"] == {
        "executable": True,
        "reason": "provider_binding_available",
    }
    detected_image = describe_installed_block(LIVEPEER_IMAGE)
    assert detected_image["livepeer"]["executability"]["gateway_sdk"] == {
        "executable": True,
        "reason": "provider_binding_available",
    }

    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: StockSDK())
    stock = describe_installed_block(LIVEPEER_TEXT)
    assert stock["livepeer"]["executability"]["gateway_sdk"] == {
        "executable": True,
        "reason": "provider_binding_available",
    }


def test_detection_on_text_workflow_uses_one_authorizer_and_refuses_before_signer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK()
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _mixed_text_workflow(),
            provider="gateway_sdk",
            max_price_wei=10,
            timeout_seconds=30,
        )

    assert exc_info.value.code == "native_budget_exceeded"
    assert [call["max_price"] for call in sdk.call_runner_calls] == [10, 10]
    assert len(set(sdk.authorizer_ids)) == 1
    assert sdk.signer_io_count == 1
    assert len(sdk.call_runner_calls) == 2


def test_detection_on_refuses_missing_attempt_price_before_signer_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=None)
    _install_gateway_fixture(monkeypatch, sdk)
    client = _GatewaySDKTextClient(
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        asyncio.run(
            client.complete_chat(
                {
                    "model": "test",
                    "messages": [{"role": "user", "content": "hello"}],
                },
                timeout_seconds=30,
            )
        )

    assert exc_info.value.code == "native_authorization_invalid"
    assert sdk.signer_io_count == 0


class _ImageBranchSpendSDK(BranchSpendSDK):
    async def call_runner(
        self,
        *,
        runner: Any,
        payload: Mapping[str, Any],
        method: str = "POST",
        runner_url: str = "",
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        timeout: float = 5.0,
        stream: bool = False,
    ) -> Any:
        del runner, method, signer_url, signer_headers, timeout, stream
        self.call_runner_calls.append(
            {
                "payload": dict(payload),
                "runner_url": runner_url,
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        self.authorizer_ids.append(id(payment_authorizer))
        if payment_authorizer is not None:
            authorized = await payment_authorizer(
                SimpleNamespace(
                    max_price_wei=max_price,
                    max_price=max_price,
                    currency="wei",
                    unit="seconds",
                    is_initial=True,
                )
            )
            if authorized is not True:
                raise self.PaymentNotAuthorized("refused before signer I/O")
        self.signer_io_count += 1
        return self.LiveRunnerCallResult(
            {
                "response": "a screen",
                "model": "florence-2-large",
                "usage": {"images": 1, "work_units": 1},
            }
        )


def test_detection_on_gateway_image_analysis_uses_bounded_remote_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = tmp_path / "local-image.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    sdk = _ImageBranchSpendSDK()
    _install_gateway_fixture(monkeypatch, sdk)
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
    )

    try:
        result = runtime_module.run_async_sync(
            runtime.execute_capability(
                IMAGE_ANALYSIS_TASK,
                {
                    "image_path": str(image),
                    "tasks": ["<CAPTION>"],
                    "max_total_units": 1,
                },
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["status"] == "completed"
    assert result["provider_metadata"]["cost"]["native"]["authorized_wei"] == "10"
    assert sdk.call_runner_calls[0]["max_price"] == 10
    assert sdk.call_runner_calls[0]["runner_url"].endswith("/v1/vision/analyze")
    assert sdk.call_runner_calls[0]["payload"]["image"].startswith(
        "data:image/png;base64,"
    )
    assert str(tmp_path) not in str(sdk.call_runner_calls[0]["payload"])
    assert sdk.signer_io_count == 1


def test_detection_on_price_ceiling_error_maps_to_distinct_safe_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = PriceRejectingBranchSDK()
    _install_gateway_fixture(monkeypatch, sdk)
    client = _GatewaySDKTextClient(
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        asyncio.run(
            client.complete_chat(
                {
                    "model": "test",
                    "messages": [{"role": "user", "content": "hello"}],
                },
                timeout_seconds=30,
            )
        )

    assert exc_info.value.code == "gateway_price_ceiling_exceeded"
    assert sdk.signer_io_count == 0


def test_detection_on_price_ceiling_falls_through_to_next_candidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FirstCandidatePriceRejectingBranchSDK()
    _install_gateway_fixture(monkeypatch, sdk)
    client = _GatewaySDKTextClient(
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
    )

    result = asyncio.run(
        client.complete_chat(
            {
                "model": "test",
                "messages": [{"role": "user", "content": "hello"}],
            },
            timeout_seconds=30,
        )
    )

    assert result["choices"][0]["message"]["content"] == "completion:hello"
    assert sdk.price_rejections == 1
    assert sdk.signer_io_count == 1
    assert [call["max_price"] for call in sdk.call_runner_calls] == [10]


def test_detection_off_keeps_requested_ceiling_fail_closed_without_sdk_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockSDK()
    _install_gateway_fixture(monkeypatch, sdk)
    client = _GatewaySDKTextClient(
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        asyncio.run(client.complete_chat({"messages": []}, timeout_seconds=30))

    assert exc_info.value.code == "sdk_spend_controls_unavailable"
    assert "max_price/payment_authorizer" in str(exc_info.value)
    assert sdk.selector_calls == 0
    assert sdk.runner_calls == []
