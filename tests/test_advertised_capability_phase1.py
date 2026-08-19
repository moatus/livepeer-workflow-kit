"""Phase 1 advertised-capability access coverage for the generic Gateway block."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor


ROOT = Path(__file__).resolve().parents[1]
LIVEPEER_GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"


class StockGatewaySDK:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.selector_calls: list[Mapping[str, Any]] = []
        self.call_runner_calls: list[Mapping[str, Any]] = []
        self.signer_io_count = 0

    async def runner_selector(
        self,
        *,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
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
                    runner_id="generic-fixture",
                )
            ]
        )

    async def call_runner(
        self,
        *,
        runner: Any,
        payload: Mapping[str, Any],
        method: str = "POST",
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Any:
        self.call_runner_calls.append(
            {
                "runner": runner,
                "payload": dict(payload),
                "method": method,
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "timeout": timeout,
            }
        )
        self.signer_io_count += 1
        return self.response(dict(payload), runner)

    async def reserve_session(self, **_kwargs: Any) -> Any:
        return SimpleNamespace()

    async def start_scope(self, _orch_url: Any, _req: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace()


class BranchGatewaySDK(StockGatewaySDK):
    class PaymentNotAuthorized(Exception):
        pass

    class PriceCeilingExceeded(Exception):
        pass

    def __init__(self, response: Any, *, attempt_price_wei: int = 4) -> None:
        super().__init__(response)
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
            candidates=[
                SimpleNamespace(
                    url="https://runner.invalid",
                    app=app,
                    mode="single-shot",
                    runner_id="generic-fixture",
                )
            ]
        )

    async def call_runner(
        self,
        *,
        runner: Any,
        payload: Mapping[str, Any],
        method: str = "POST",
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
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
                "timeout": timeout,
            }
        )
        self.authorizer_ids.append(id(payment_authorizer))
        if payment_authorizer is not None:
            authorized = await payment_authorizer(
                SimpleNamespace(max_price_wei=self.attempt_price_wei)
            )
            if authorized is not True:
                raise self.PaymentNotAuthorized("refused before signer I/O")
        self.signer_io_count += 1
        return self.response(dict(payload), runner)

    async def reserve_session(
        self,
        *,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        **_kwargs: Any,
    ) -> Any:
        del max_price, payment_authorizer
        return SimpleNamespace()

    async def start_scope(
        self,
        _orch_url: Any,
        _req: Any,
        *,
        max_price: int | None = None,
        payment_authorizer: Any = None,
        **_kwargs: Any,
    ) -> Any:
        del max_price, payment_authorizer
        return SimpleNamespace()


def _json_response(data: Mapping[str, Any]) -> Any:
    return SimpleNamespace(data=dict(data), content=None, content_type="application/json")


def _raw_response(content: bytes, content_type: str) -> Any:
    return SimpleNamespace(data={}, content=content, content_type=content_type)


def _install_gateway_fixture(monkeypatch: pytest.MonkeyPatch, sdk: Any) -> None:
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_URL", "https://signer.invalid")
    monkeypatch.setenv(
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        json.dumps({"Authorization": "Bearer fixture"}),
    )
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)


def _gateway_call_workflow(
    payload: Mapping[str, Any],
    *,
    app: str = "livepeer-example/hello-world",
    name: str = "call",
) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_GATEWAY_CALL,
                "name": name,
                "app": app,
                "payload": dict(payload),
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "data", "selector": f"$steps.{name}.data"},
            {
                "type": "JsonField",
                "name": "content",
                "selector": f"$steps.{name}.content",
            },
            {
                "type": "JsonField",
                "name": "content_type",
                "selector": f"$steps.{name}.content_type",
            },
            {
                "type": "JsonField",
                "name": "metadata",
                "selector": f"$steps.{name}.provider_metadata",
            },
        ],
    }


def test_generic_gateway_call_passthrough_json_no_ceiling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_payload = {"message": "hello", "nested": {"count": 2}}
    sdk = StockGatewaySDK(
        lambda payload, runner: _json_response(
            {"ok": True, "echo": payload, "runner_app": runner.app}
        )
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _gateway_call_workflow(request_payload),
        provider="gateway_sdk",
        timeout_seconds=30,
    )

    output = dict(result.outputs[0])
    metadata = output["metadata"]
    assert sdk.selector_calls[0]["app"] == "livepeer-example/hello-world"
    assert sdk.call_runner_calls[0]["payload"] == request_payload
    assert "max_price" not in sdk.selector_calls[0]
    assert "payment_authorizer" not in sdk.call_runner_calls[0]
    assert output["data"] == {
        "ok": True,
        "echo": request_payload,
        "runner_app": "livepeer-example/hello-world",
    }
    assert output["content"] == ""
    assert output["content_type"] == "application/json"
    assert metadata["provider"] == "gateway_sdk"
    assert metadata["driver_id"] == "gateway.call.single-shot-json@v1"
    assert metadata["application"] == "livepeer-example/hello-world"
    assert metadata["protocol"] == "livepeer.gateway-call.single-shot-json@v1"
    assert metadata["cost"]["native"]["authorized_wei"] == "0"


def test_generic_gateway_call_projects_non_json_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockGatewaySDK(
        lambda _payload, _runner: _raw_response(b"plain response", "text/plain")
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _gateway_call_workflow({"prompt": "raw"}),
        provider="gateway_sdk",
        timeout_seconds=30,
    )

    output = dict(result.outputs[0])
    assert output["data"] == {}
    assert output["content"] == "plain response"
    assert output["content_type"] == "text/plain"
    assert len(output["metadata"]["response_sha256"]) == 64


def test_generic_gateway_call_requested_ceiling_uses_shared_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchGatewaySDK(
        lambda payload, _runner: _json_response({"echo": payload}),
        attempt_price_wei=4,
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _gateway_call_workflow({"message": "metered"}),
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
    )

    metadata = result.outputs[0]["metadata"]
    assert sdk.selector_calls[0]["max_price"] == 10
    assert sdk.call_runner_calls[0]["max_price"] == 10
    assert sdk.call_runner_calls[0]["payment_authorizer"] is not None
    assert metadata["cost"]["native"]["authorized_wei"] == "4"
    assert sdk.signer_io_count == 1


def test_generic_gateway_call_over_ceiling_refuses_before_second_signer_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = BranchGatewaySDK(
        lambda payload, _runner: _json_response({"echo": payload}),
        attempt_price_wei=7,
    )
    _install_gateway_fixture(monkeypatch, sdk)
    workflow = _gateway_call_workflow({"first": True}, name="first")
    workflow["steps"].append(
        {
            "type": LIVEPEER_GATEWAY_CALL,
            "name": "second",
            "app": "livepeer-example/hello-world",
            "payload": {"second": True},
        }
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            workflow,
            provider="gateway_sdk",
            max_price_wei=10,
            timeout_seconds=30,
        )

    assert exc_info.value.code == "native_budget_exceeded"
    assert len(sdk.call_runner_calls) == 2
    assert sdk.signer_io_count == 1


def test_describe_block_shows_generic_gateway_escape_hatch_schema(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", LIVEPEER_GATEWAY_CALL, "--json"])
    block = json.loads(capsys.readouterr().out)["result"]["block"]

    assert rc == 0
    assert block["discriminator"] == LIVEPEER_GATEWAY_CALL
    assert "escape hatch" in block["purpose"]
    assert block["input_schema"]["required"] == ["app", "payload"]
    assert set(block["input_schema"]["properties"]) >= {
        "app",
        "payload",
        "content_type",
        "timeout_seconds",
    }
    assert set(block["output_schema"]["properties"]) == {
        "data",
        "content",
        "content_type",
        "provider_metadata",
    }
    assert block["livepeer"]["capability_id"] == "gateway.call"
    assert block["livepeer"]["driver_id"] == "gateway.call.single-shot-json@v1"
    assert block["livepeer"]["providers"] == ["gateway_sdk"]


def test_runtime_and_gateway_transports_have_no_app_id_branching() -> None:
    paths = (
        ROOT / "livepeer_roboflow" / "runtime.py",
        ROOT / "livepeer_roboflow" / "capabilities" / "gateway_sdk.py",
        ROOT / "livepeer_roboflow" / "capabilities" / "gateway_sdk_offline.py",
        ROOT / "livepeer_roboflow" / "capabilities" / "adapters.py",
    )
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.If) and _branches_on_app_literal(node.test):
                source = ast.get_source_segment(path.read_text(encoding="utf-8"), node.test)
                raise AssertionError(f"{path} branches on app id: {source}")
            if isinstance(node, ast.Match):
                subject = ast.unparse(node.subject)
                if "app" in subject or "application" in subject:
                    for case in node.cases:
                        if _pattern_contains_app_literal(case.pattern):
                            raise AssertionError(f"{path} matches on app id: {subject}")


def _branches_on_app_literal(node: ast.AST) -> bool:
    source = ast.unparse(node)
    if "app" not in source and "application" not in source:
        return False
    return any(
        isinstance(item, ast.Constant)
        and isinstance(item.value, str)
        and "/" in item.value
        for item in ast.walk(node)
    )


def _pattern_contains_app_literal(node: ast.AST) -> bool:
    return any(
        isinstance(item, ast.MatchValue)
        and isinstance(item.value, ast.Constant)
        and isinstance(item.value.value, str)
        and "/" in item.value.value
        for item in ast.walk(node)
    )
