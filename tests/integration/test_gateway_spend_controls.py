"""Gateway SDK spend-control feature detection and payment authorization."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import threading
from types import SimpleNamespace
import time
from typing import Any, Mapping

import pytest

from livepeer_roboflow.capabilities import audio_transcription
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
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


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
LIVEPEER_IMAGE = "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
_DEFAULT_ATTEMPT_PRICE = object()


class BranchSpendSDK:
    class PriceCeilingExceeded(Exception):
        pass

    class PaymentNotAuthorized(Exception):
        pass

    class LiveRunnerCallResult:
        def __init__(self, data: Mapping[str, Any]) -> None:
            self.data = dict(data)

    def __init__(self, *, attempt_price_wei: Any = _DEFAULT_ATTEMPT_PRICE) -> None:
        self.attempt_price_wei = attempt_price_wei
        self.selector_calls: list[Mapping[str, Any]] = []
        self.call_runner_calls: list[Mapping[str, Any]] = []
        self.reserve_session_calls: list[Mapping[str, Any]] = []
        self.signer_io_count = 0
        self.authorizer_ids: list[int] = []
        self.sessions: list[FakeSession] = []

    def parse_token(self, _token: str) -> Mapping[str, Any]:
        raise AssertionError("token parsing is not used by decomposed fixtures")

    async def runner_selector(
        self,
        *,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        orchestrators: list[str] | None = None,
        app: str | None = None,
        timeout: float = 5.0,
    ) -> Any:
        self.selector_calls.append(
            {
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
                "discovery_url": discovery_url,
                "discovery_headers": dict(discovery_headers or {}),
                "orchestrators": list(orchestrators or []),
                "app": app,
                "timeout": timeout,
            }
        )
        return SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    url="https://runner.invalid",
                    app=app,
                    mode="single-shot",
                    runner_id="runner-fixture",
                )
            ]
        )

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
    ) -> Any:
        del runner, method, runner_url, signer_url, signer_headers, timeout
        self.call_runner_calls.append(
            {
                "payload": dict(payload),
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        self.authorizer_ids.append(id(payment_authorizer))
        attempt = SimpleNamespace(
            max_price_wei=self.attempt_price_wei
            if self.attempt_price_wei is not _DEFAULT_ATTEMPT_PRICE
            else max_price,
            max_price=max_price,
            currency="wei" if max_price is not None else "",
            unit="seconds",
            is_initial=True,
        )
        if payment_authorizer is not None:
            authorized = await payment_authorizer(attempt)
            if authorized is not True:
                raise self.PaymentNotAuthorized("refused before signer I/O")
        self.signer_io_count += 1
        prompt = str(payload["messages"][0]["content"])
        return self.LiveRunnerCallResult(
            {
                "id": "chatcmpl-phase10",
                "object": "chat.completion",
                "created": 1,
                "model": payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": f"completion:{prompt}",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )

    async def reserve_session(
        self,
        *,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        orchestrators: list[str] | None = None,
        app: str | None = None,
        gpu: str | None = None,
        timeout: float = 5.0,
    ) -> Any:
        del signer_url, signer_headers, discovery_url, discovery_headers, orchestrators, gpu, timeout
        self.reserve_session_calls.append(
            {
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
                "app": app,
            }
        )
        self.authorizer_ids.append(id(payment_authorizer))
        attempt = SimpleNamespace(
            max_price_wei=self.attempt_price_wei
            if self.attempt_price_wei is not _DEFAULT_ATTEMPT_PRICE
            else max_price,
            max_price=max_price,
            currency="wei",
            unit="seconds",
            is_initial=True,
        )
        if payment_authorizer is not None:
            authorized = await payment_authorizer(attempt)
            if authorized is not True:
                raise self.PaymentNotAuthorized("refused before signer I/O")
        self.signer_io_count += 1
        session = FakeSession()
        self.sessions.append(session)
        return session

    async def start_scope(
        self,
        orch_url: Any,
        req: Any,
        *,
        token: str | None = None,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Any:
        del (
            orch_url,
            req,
            token,
            signer_url,
            signer_headers,
            max_price,
            payment_authorizer,
            discovery_url,
            discovery_headers,
            timeout,
        )
        return SimpleNamespace()


class ThreadedAuthorizerBranchSDK(BranchSpendSDK):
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
    ) -> Any:
        del runner, method, runner_url, signer_url, signer_headers, timeout
        self.call_runner_calls.append(
            {
                "payload": dict(payload),
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        self.authorizer_ids.append(id(payment_authorizer))
        attempt = SimpleNamespace(
            max_price_wei=self.attempt_price_wei
            if self.attempt_price_wei is not _DEFAULT_ATTEMPT_PRICE
            else max_price,
            max_price=max_price,
            currency="wei" if max_price is not None else "",
            unit="seconds",
            is_initial=True,
        )
        if payment_authorizer is not None:
            authorizer_result: dict[str, Any] = {}

            def authorize_from_plain_thread() -> None:
                try:
                    authorizer_result["authorized"] = asyncio.run(
                        payment_authorizer(attempt)
                    )
                except BaseException as exc:  # noqa: BLE001
                    authorizer_result["error"] = exc

            thread = threading.Thread(target=authorize_from_plain_thread)
            thread.start()
            thread.join()
            error = authorizer_result.get("error")
            if isinstance(error, BaseException):
                raise error
            if authorizer_result.get("authorized") is not True:
                raise self.PaymentNotAuthorized("refused before signer I/O")
        self.signer_io_count += 1
        prompt = str(payload["messages"][0]["content"])
        return self.LiveRunnerCallResult(
            {
                "id": "chatcmpl-threaded-authorizer",
                "object": "chat.completion",
                "created": 1,
                "model": payload["model"],
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": f"completion:{prompt}",
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )


class StockSDK:
    def __init__(self) -> None:
        self.selector_calls = 0
        self.runner_calls: list[Mapping[str, Any]] = []

    async def runner_selector(self, **_kwargs: Any) -> Any:
        self.selector_calls += 1
        return SimpleNamespace(candidates=[])

    async def call_runner(
        self,
        *,
        runner: Any,
        payload: Mapping[str, Any],
        method: str = "POST",
        runner_url: str = "",
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Any:
        del runner, method, runner_url, signer_url, signer_headers, timeout
        self.runner_calls.append(dict(payload))
        return {}

    async def reserve_session(
        self,
        *,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        orchestrators: list[str] | None = None,
        app: str | None = None,
        gpu: str | None = None,
        timeout: float = 5.0,
    ) -> Any:
        del signer_url, signer_headers, discovery_url, discovery_headers
        del orchestrators, app, gpu, timeout
        return SimpleNamespace()

    async def start_scope(
        self,
        orch_url: Any,
        req: Any,
        *,
        token: str | None = None,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Any:
        del orch_url, req, token, signer_url, signer_headers
        del discovery_url, discovery_headers, timeout
        return SimpleNamespace()


class PriceRejectingBranchSDK(BranchSpendSDK):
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
    ) -> Any:
        del runner, payload, method, runner_url, signer_url, signer_headers
        del max_price, payment_authorizer, timeout
        raise self.PriceCeilingExceeded("too expensive")


class FirstCandidatePriceRejectingBranchSDK(BranchSpendSDK):
    def __init__(self) -> None:
        super().__init__()
        self.price_rejections = 0

    async def runner_selector(
        self,
        *,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        orchestrators: list[str] | None = None,
        app: str | None = None,
        timeout: float = 5.0,
    ) -> Any:
        self.selector_calls.append(
            {
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
                "discovery_url": discovery_url,
                "discovery_headers": dict(discovery_headers or {}),
                "orchestrators": list(orchestrators or []),
                "app": app,
                "timeout": timeout,
            }
        )
        return SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    url="https://expensive.invalid",
                    app=app,
                    mode="single-shot",
                    runner_id="expensive",
                ),
                SimpleNamespace(
                    url="https://runner.invalid",
                    app=app,
                    mode="single-shot",
                    runner_id="runner-fixture",
                ),
            ]
        )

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
    ) -> Any:
        if getattr(runner, "runner_id", "") == "expensive":
            del payload, method, runner_url, signer_url, signer_headers
            del max_price, payment_authorizer, timeout
            self.price_rejections += 1
            raise self.PriceCeilingExceeded("too expensive")
        return await super().call_runner(
            runner=runner,
            payload=payload,
            method=method,
            runner_url=runner_url,
            signer_url=signer_url,
            signer_headers=signer_headers,
            max_price=max_price,
            payment_authorizer=payment_authorizer,
            timeout=timeout,
        )


class FakeSession:
    app_url = "https://runner.invalid"

    def __init__(self) -> None:
        self.close_count = 0

    async def aclose(self) -> None:
        self.close_count += 1


def _mixed_text_workflow() -> dict[str, Any]:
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
                    "default": {"type": "StaticCaseResult", "value": "seed"},
                },
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "first",
                "prompt": "$steps.stock_seed.output",
                "max_tokens": 1,
                "temperature": 0.0,
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "second",
                "prompt": "$steps.first.text",
                "max_tokens": 1,
                "temperature": 0.0,
            },
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.second.text"}
        ],
    }


def _audio_workflow(audio_path: str) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_AUDIO,
                "name": "transcribe",
                "audio_path": audio_path,
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "transcript",
                "selector": "$steps.transcribe.text",
            }
        ],
    }


def _install_gateway_fixture(
    monkeypatch: pytest.MonkeyPatch,
    sdk: Any,
) -> None:
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_URL", "https://signer.invalid")
    monkeypatch.setenv(
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        json.dumps({"Authorization": "Bearer fixture"}),
    )
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)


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

    async def refuse_after_reservation(_session: Any, _pcm: bytes) -> Any:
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
