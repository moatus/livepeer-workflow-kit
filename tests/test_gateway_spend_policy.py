"""Spend-ceiling and unpriced-spend policy with stock and branch Gateway SDKs."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import OpenAITextCompletionDriver
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
_USE_FORWARDED_MAX_PRICE = object()


def _chat_completion(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-phase11",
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


class StockExecutableSDK:
    def __init__(self) -> None:
        self.selector_calls: list[Mapping[str, Any]] = []
        self.call_runner_calls: list[Mapping[str, Any]] = []
        self.signer_io_count = 0

    def parse_token(self, _token: str) -> Mapping[str, Any]:
        raise AssertionError("token parsing is not used by decomposed fixtures")

    async def runner_selector(self, **kwargs: Any) -> Any:
        self.selector_calls.append(dict(kwargs))
        return SimpleNamespace(
            candidates=[SimpleNamespace(runner_id="stock", url="https://runner.invalid")]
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
        timeout: float = 5.0,
    ) -> Any:
        self.call_runner_calls.append(
            {
                "runner": runner,
                "payload": dict(payload),
                "method": method,
                **({"runner_url": runner_url} if runner_url else {}),
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "timeout": timeout,
            }
        )
        self.signer_io_count += 1
        prompt = str(payload["messages"][0]["content"])
        return SimpleNamespace(data=_chat_completion(payload, f"completion:{prompt}"))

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


class BranchSpendSDK(StockExecutableSDK):
    class PriceCeilingExceeded(Exception):
        pass

    class PaymentNotAuthorized(Exception):
        pass

    def __init__(
        self,
        *,
        attempt_price_wei: int | None | object = _USE_FORWARDED_MAX_PRICE,
    ) -> None:
        super().__init__()
        self.attempt_price_wei = attempt_price_wei
        self.authorizer_ids: list[int] = []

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
            candidates=[SimpleNamespace(runner_id="branch", url="https://runner.invalid")]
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
        self.call_runner_calls.append(
            {
                "runner": runner,
                "payload": dict(payload),
                "method": method,
                **({"runner_url": runner_url} if runner_url else {}),
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
                "timeout": timeout,
            }
        )
        self.authorizer_ids.append(id(payment_authorizer))
        amount = (
            max_price
            if self.attempt_price_wei is _USE_FORWARDED_MAX_PRICE
            else self.attempt_price_wei
        )
        if payment_authorizer is not None:
            authorized = await payment_authorizer(SimpleNamespace(max_price_wei=amount))
            if authorized is not True:
                raise self.PaymentNotAuthorized("refused before signer I/O")
        self.signer_io_count += 1
        prompt = str(payload["messages"][0]["content"])
        return SimpleNamespace(data=_chat_completion(payload, f"completion:{prompt}"))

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
        del signer_url, signer_headers, max_price, payment_authorizer
        del discovery_url, discovery_headers, orchestrators, app, gpu, timeout
        return SimpleNamespace()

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
        del orch_url, req, token, signer_url, signer_headers
        del max_price, payment_authorizer, discovery_url, discovery_headers, timeout
        return SimpleNamespace()


def _livepeer_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "complete",
                "prompt": "hello",
                "max_tokens": 1,
                "temperature": 0.0,
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.complete.text"}
        ],
    }


class _RuntimeEngine:
    def __init__(self, runtime_ref: Any, prompts: tuple[str, ...]) -> None:
        self._runtime_ref = runtime_ref
        self._prompts = prompts

    def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[Mapping[str, Any]]:
        del runtime_parameters
        result = None
        for prompt in self._prompts:
            result = runtime_module.run_async_sync(
                self._runtime_ref.execute(
                    OpenAITextCompletionDriver(),
                    {"prompt": prompt, "max_tokens": 1, "temperature": 0.0},
                )
            )
        assert result is not None
        return [{"text": result["data"]["text"], "result": result}]


def _engine_factory(*prompts: str) -> Any:
    def factory(
        _workflow: Mapping[str, Any],
        init_parameters: Mapping[str, Any],
        _load_livepeer_plugin: bool,
    ) -> _RuntimeEngine:
        return _RuntimeEngine(
            init_parameters[workflow_executor.LIVEPEER_RUNTIME_INIT_PARAMETER],
            prompts,
        )

    return factory


def _install_gateway_fixture(monkeypatch: pytest.MonkeyPatch, sdk: Any) -> None:
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_URL", "https://signer.invalid")
    monkeypatch.setenv(
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        json.dumps({"Authorization": "Bearer fixture"}),
    )
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)


def test_stock_sdk_blocks_json_reports_text_and_audio_gateway_executable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_gateway_fixture(monkeypatch, StockExecutableSDK())

    rc = cli.main(["blocks", "--json"])
    payload = json.loads(capsys.readouterr().out)
    blocks = {
        block["discriminator"]: block
        for block in payload["result"]["blocks"]
        if block.get("origin") == "livepeer"
    }

    assert rc == 0
    for discriminator in (LIVEPEER_TEXT, LIVEPEER_AUDIO):
        assert blocks[discriminator]["livepeer"]["executability"]["gateway_sdk"] == {
            "executable": True,
            "reason": "provider_binding_available",
        }


def test_stock_sdk_no_ceiling_reaches_call_path_without_spend_kwargs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockExecutableSDK()
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _livepeer_workflow(),
        provider="gateway_sdk",
        timeout_seconds=30,
        engine_factory=_engine_factory("hello"),
    )

    assert result.outputs[0]["text"] == "completion:hello"
    assert len(sdk.selector_calls) == 1
    assert len(sdk.call_runner_calls) == 1
    assert "max_price" not in sdk.selector_calls[0]
    assert "payment_authorizer" not in sdk.selector_calls[0]
    assert "max_price" not in sdk.call_runner_calls[0]
    assert "payment_authorizer" not in sdk.call_runner_calls[0]


def test_stock_sdk_requested_ceiling_fails_before_provider_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockExecutableSDK()
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _livepeer_workflow(),
            provider="gateway_sdk",
            max_price_wei=10,
            timeout_seconds=30,
            engine_factory=_engine_factory("hello"),
        )

    assert exc_info.value.code == "sdk_spend_controls_unavailable"
    assert sdk.selector_calls == []
    assert sdk.call_runner_calls == []
    assert sdk.signer_io_count == 0


def test_branch_sdk_requested_ceiling_keeps_shared_over_budget_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK()
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _livepeer_workflow(),
            provider="gateway_sdk",
            max_price_wei=10,
            timeout_seconds=30,
            engine_factory=_engine_factory("first", "second"),
        )

    assert exc_info.value.code == "native_budget_exceeded"
    assert [call["max_price"] for call in sdk.call_runner_calls] == [10, 10]
    assert len(set(sdk.authorizer_ids)) == 1
    assert sdk.signer_io_count == 1


def test_branch_sdk_no_ceiling_runs_unlimited_and_reports_authorized_wei(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=5)
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _livepeer_workflow(),
        provider="gateway_sdk",
        timeout_seconds=30,
        engine_factory=_engine_factory("hello"),
    )

    capability_result = result.outputs[0]["result"]
    cost = capability_result["provider_metadata"]["cost"]["native"]
    assert result.outputs[0]["text"] == "completion:hello"
    assert cost["authorized_wei"] == "5"
    assert sdk.call_runner_calls[0]["max_price"] is None
    assert sdk.call_runner_calls[0]["payment_authorizer"] is not None


def test_branch_sdk_approves_zero_wei_payment_attempt_with_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=0)
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _livepeer_workflow(),
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
        engine_factory=_engine_factory("free"),
    )

    capability_result = result.outputs[0]["result"]
    cost = capability_result["provider_metadata"]["cost"]["native"]
    assert result.outputs[0]["text"] == "completion:free"
    assert cost["authorized_wei"] == "0"
    assert sdk.signer_io_count == 1
    assert sdk.call_runner_calls[0]["max_price"] == 10
    assert sdk.call_runner_calls[0]["payment_authorizer"] is not None


def test_branch_sdk_no_ceiling_rejects_unpriced_attempt_without_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=None)
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _livepeer_workflow(),
            provider="gateway_sdk",
            timeout_seconds=30,
            engine_factory=_engine_factory("hello"),
        )

    assert exc_info.value.code == "native_authorization_invalid"
    assert "--allow-unpriced-gateway-spend" in exc_info.value.summary
    assert sdk.call_runner_calls[0]["max_price"] is None
    assert sdk.signer_io_count == 0


def test_branch_sdk_no_ceiling_accepts_and_records_explicit_unpriced_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=None)
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _livepeer_workflow(),
        provider="gateway_sdk",
        allow_unpriced_gateway_spend=True,
        timeout_seconds=30,
        engine_factory=_engine_factory("hello"),
    )

    cost = result.outputs[0]["result"]["provider_metadata"]["cost"]["native"]
    assert result.outputs[0]["text"] == "completion:hello"
    assert sdk.call_runner_calls[0]["max_price"] is None
    assert sdk.signer_io_count == 1
    assert cost["authorized_wei"] == "0"
    assert cost["unpriced_authorization_count"] == 1
    assert cost["unpriced_spend_override_used"] is True


def test_branch_sdk_requested_ceiling_rejects_unpriced_attempt_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=None)
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _livepeer_workflow(),
            provider="gateway_sdk",
            max_price_wei=10,
            timeout_seconds=30,
            engine_factory=_engine_factory("hello"),
        )

    assert exc_info.value.code == "native_authorization_invalid"
    assert sdk.call_runner_calls[0]["max_price"] == 10
    assert sdk.signer_io_count == 0


def test_explicit_unpriced_override_allows_unknown_price_and_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=None)
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _livepeer_workflow(),
        provider="gateway_sdk",
        max_price_wei=10,
        allow_unpriced_gateway_spend=True,
        timeout_seconds=30,
        engine_factory=_engine_factory("hello"),
    )

    capability_result = result.outputs[0]["result"]
    cost = capability_result["provider_metadata"]["cost"]["native"]
    assert result.outputs[0]["text"] == "completion:hello"
    assert sdk.selector_calls[0]["max_price"] is None
    assert sdk.call_runner_calls[0]["max_price"] is None
    assert sdk.signer_io_count == 1
    assert cost["authorized_wei"] == "0"
    assert cost["unpriced_authorization_count"] == 1
    assert cost["unpriced_spend_override_used"] is True


def test_unpriced_override_still_enforces_known_attempt_prices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchSpendSDK(attempt_price_wei=11)
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _livepeer_workflow(),
            provider="gateway_sdk",
            max_price_wei=10,
            allow_unpriced_gateway_spend=True,
            timeout_seconds=30,
            engine_factory=_engine_factory("hello"),
        )

    assert exc_info.value.code == "native_budget_exceeded"
    assert sdk.selector_calls[0]["max_price"] is None
    assert sdk.call_runner_calls[0]["max_price"] is None
    assert sdk.signer_io_count == 0


def test_unpriced_override_is_gateway_only_and_cli_parses_launch_flag() -> None:
    with pytest.raises(FiniteWorkflowError) as exc_info:
        runtime_module.validate_livepeer_runtime_options(
            provider="endpoint",
            max_price_wei=None,
            allow_unpriced_gateway_spend=True,
        )

    assert exc_info.value.code == "unpriced_gateway_spend_override_invalid"
    args = cli.build_parser().parse_args(
        [
            "run",
            "--workflow",
            "workflow.json",
            "--provider",
            "gateway_sdk",
            "--max-price-wei",
            "10",
            "--allow-unpriced-gateway-spend",
        ]
    )
    assert args.allow_unpriced_gateway_spend is True
