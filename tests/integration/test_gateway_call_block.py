"""The generic Gateway call block: passthrough contract, validation, and budgets."""


from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.gateway_call import GenericGatewayCallDriver
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor

LIVEPEER_GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"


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


def _chat_completion(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-gateway-call-regression",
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
    content_type: str | None = None,
    request_path: str | None = None,
    name: str = "call",
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "type": LIVEPEER_GATEWAY_CALL,
        "name": name,
        "app": app,
        "payload": dict(payload),
    }
    if content_type is not None:
        step["content_type"] = content_type
    if request_path is not None:
        step["request_path"] = request_path
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [step],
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


def _text_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "complete",
                "prompt": "preserve text decoder",
                "max_tokens": 1,
                "temperature": 0.0,
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "text",
                "selector": "$steps.complete.text",
            }
        ],
    }


class InjectedGatewayCallClient:
    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []

    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        request_path: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        self.calls.append(
            {
                "app": app,
                "payload": dict(payload),
                "content_type": content_type,
                "request_path": request_path,
                "timeout_seconds": timeout_seconds,
            }
        )
        return {"data": {"ok": True, "app": app}, "content_type": "application/json"}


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
    assert "runner_url" not in sdk.call_runner_calls[0]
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
    assert metadata["request_bounds"]["content_type"] == "application/json"
    assert metadata["request_bounds"]["request_path"] == "/"
    assert metadata["cost"]["native"]["authorized_wei"] == "0"


def test_generic_gateway_call_uses_factory_application_client_seam(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden_default_client(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("default generic Gateway client should not be built")

    monkeypatch.setattr(
        runtime_module,
        "detect_gateway_sdk_spend_controls",
        lambda sdk=None: runtime_module.GatewaySDKSpendControls(
            sdk=None,
            available=False,
            missing_capabilities=("call_runner",),
        ),
    )
    monkeypatch.setattr(
        runtime_module,
        "_GatewaySDKGatewayCallClient",
        forbidden_default_client,
    )
    client = InjectedGatewayCallClient()
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=None,
        timeout_seconds=30,
        application_clients={GenericGatewayCallDriver.driver_id: client},
        environ={},
    )

    result = asyncio.run(
        runtime.execute(
            GenericGatewayCallDriver(),
            {"app": "rembg-bg-remove", "payload": {"input": "fixture"}},
        )
    )

    assert result["data"]["data"] == {"ok": True, "app": "rembg-bg-remove"}
    assert result["provider_metadata"]["provider"] == "gateway_sdk"
    assert client.calls[0]["content_type"] == "application/json"
    assert client.calls[0]["request_path"] == ""


def test_generic_gateway_call_request_path_targets_sdk_runner_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_payload = {
        "model": "qwen3-coder-30b",
        "messages": [{"role": "user", "content": "Return ok"}],
        "max_tokens": 2,
    }
    sdk = BranchGatewaySDK(
        lambda payload, _runner: _json_response({"ok": True, "echo": payload}),
        attempt_price_wei=4,
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _gateway_call_workflow(
            request_payload,
            app="vllm/qwen3-coder-30b",
            request_path="/v1/chat/completions",
        ),
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
    )

    output = dict(result.outputs[0])
    assert sdk.selector_calls[0]["app"] == "vllm/qwen3-coder-30b"
    assert sdk.call_runner_calls[0]["runner_url"] == (
        "https://runner.invalid/v1/chat/completions"
    )
    assert sdk.call_runner_calls[0]["payload"] == request_payload
    assert output["metadata"]["request_bounds"]["request_path"] == (
        "/v1/chat/completions"
    )
    assert output["metadata"]["cost"]["native"]["authorized_wei"] == "4"


@pytest.mark.parametrize("request_path", ["", "/"])
def test_generic_gateway_call_empty_request_path_keeps_root_behavior(
    monkeypatch: pytest.MonkeyPatch,
    request_path: str,
) -> None:
    sdk = BranchGatewaySDK(
        lambda payload, _runner: _json_response({"echo": payload}),
        attempt_price_wei=4,
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _gateway_call_workflow(
            {"message": "root"},
            request_path=request_path,
        ),
        provider="gateway_sdk",
        max_price_wei=10,
        timeout_seconds=30,
    )

    assert "runner_url" not in sdk.call_runner_calls[0]
    assert result.outputs[0]["metadata"]["request_bounds"]["request_path"] == "/"


@pytest.mark.parametrize(
    "request_path",
    [
        "v1/chat/completions",
        "https://runner.invalid/v1/chat/completions",
        "//runner.invalid/v1/chat/completions",
        "/v1/chat/completions?stream=false",
        "/v1/chat/completions#frag",
        "/v1//chat",
        "/v1/../chat",
        "/v1/%2e%2e/chat",
        "/v1\\chat",
    ],
)
def test_generic_gateway_call_invalid_request_path_fails_before_provider_calls(
    monkeypatch: pytest.MonkeyPatch,
    request_path: str,
) -> None:
    sdk = StockGatewaySDK(lambda payload, _runner: _json_response({"echo": payload}))
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _gateway_call_workflow(
                {"prompt": "raw"},
                request_path=request_path,
            ),
            provider="gateway_sdk",
            timeout_seconds=30,
        )

    assert exc_info.value.code == "gateway_request_path_invalid"
    assert sdk.selector_calls == []
    assert sdk.call_runner_calls == []


def test_generic_gateway_call_accepts_only_json_request_content_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockGatewaySDK(lambda payload, _runner: _json_response({"echo": payload}))
    _install_gateway_fixture(monkeypatch, sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _gateway_call_workflow(
                {"prompt": "raw"},
                content_type="text/plain",
            ),
            provider="gateway_sdk",
            timeout_seconds=30,
        )

    assert exc_info.value.code == "gateway_content_type_unsupported"
    assert sdk.selector_calls == []
    assert sdk.call_runner_calls == []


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
    assert output["metadata"]["content_encoding"] == "utf-8"
    assert len(output["metadata"]["response_sha256"]) == 64


def test_generic_gateway_call_marks_base64_binary_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockGatewaySDK(
        lambda _payload, _runner: _raw_response(b"\xff\xfe", "application/octet-stream")
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _gateway_call_workflow({"prompt": "binary"}),
        provider="gateway_sdk",
        timeout_seconds=30,
    )

    output = dict(result.outputs[0])
    assert output["content"] == "//4="
    assert output["metadata"]["content_encoding"] == "base64"


def test_gateway_text_completion_decoder_keeps_preexisting_data_precedence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockGatewaySDK(
        lambda payload, _runner: SimpleNamespace(
            data=_chat_completion(payload, "completion:preserved"),
            content=b"non-json side channel",
            content_type="application/json",
        )
    )
    _install_gateway_fixture(monkeypatch, sdk)

    result = workflow_executor.run_workflow(
        _text_workflow(),
        provider="gateway_sdk",
        timeout_seconds=30,
    )

    assert result.outputs[0]["text"] == "completion:preserved"
    assert sdk.call_runner_calls[0]["runner_url"] == (
        "https://runner.invalid/v1/chat/completions"
    )


def test_generic_gateway_call_maps_malformed_gateway_config_to_credentials_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = StockGatewaySDK(lambda payload, _runner: _json_response({"echo": payload}))
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_URL", "https://signer.invalid")
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON", "{not-json")
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _gateway_call_workflow({"prompt": "bad-config"}),
            provider="gateway_sdk",
            timeout_seconds=30,
        )

    assert exc_info.value.code == "provider_credentials_missing"
    assert sdk.selector_calls == []
    assert sdk.call_runner_calls == []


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
        "request_path",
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
