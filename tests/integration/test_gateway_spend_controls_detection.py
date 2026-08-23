"""Gateway SDK spend-control detection and fail-closed tests."""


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
        "executable": False,
        "reason": "gateway_image_payload_unsupported",
        "message": (
            "gateway_sdk image analysis is not executable until a remote-safe "
            "image bytes or URL payload contract is available"
        ),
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


def test_detection_on_gateway_image_analysis_remains_fail_closed_without_path_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK()
    _install_gateway_fixture(monkeypatch, sdk)
    client = runtime_module._GatewaySDKUnavailableImageAnalysisClient(
        limits=RunLimits(
            deadline=time.monotonic() + 30,
            cancellation=CancellationState(),
            max_price_wei=10,
        ),
        sdk=sdk,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        asyncio.run(
            client.analyze_image(
                image_path="/tmp/local-image.png",
                timeout_seconds=30,
            )
        )

    assert exc_info.value.code == "gateway_image_payload_unsupported"
    assert sdk.selector_calls == []
    assert sdk.call_runner_calls == []
    assert sdk.signer_io_count == 0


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
