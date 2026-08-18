"""Phase 2 runtime-convergence coverage for mixed Livepeer workflows."""

from __future__ import annotations

import asyncio
from dataclasses import fields
import json
from pathlib import Path
import threading
import time
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    LivepeerRuntime,
    OpenAITextCompletionDriver,
    RunLimits,
)
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor
from roboflow_livepeer_blocks.text_completion import LivepeerTextCompletionV1


LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"


def _chat_completion(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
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


class EchoTextClient:
    application = "test/openai-compatible"

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self.close_count = 0

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del timeout_seconds
        self.calls.append(dict(payload))
        prompt = payload["messages"][0]["content"]
        return _chat_completion(payload, f"completion:{prompt}")

    async def aclose(self) -> None:
        self.close_count += 1


def _mixed_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "seed", "default_value": "native"}
        ],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "stock_seed",
                "data": {},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {"type": "StaticCaseResult", "value": "from-stock"},
                },
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "first_livepeer",
                "prompt": "$steps.stock_seed.output",
                "max_tokens": 1,
                "temperature": 0.0,
            },
            {
                "type": "roboflow_core/expression@v1",
                "name": "stock_bridge",
                "data": {"value": "$steps.first_livepeer.text"},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {
                        "type": "DynamicCaseResult",
                        "parameter_name": "value",
                    },
                },
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "second_livepeer",
                "prompt": "$steps.stock_bridge.output",
                "max_tokens": 1,
                "temperature": 0.0,
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "first",
                "selector": "$steps.first_livepeer.text",
            },
            {
                "type": "JsonField",
                "name": "second",
                "selector": "$steps.second_livepeer.text",
            },
        ],
    }


def test_mixed_stock_graph_runs_with_two_livepeer_blocks_and_selector_propagation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[EchoTextClient] = []

    def client_factory(*args: Any, **kwargs: Any) -> EchoTextClient:
        client = EchoTextClient(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(
        runtime_module, "_UnconfiguredEndpointTextClient", client_factory
    )
    result = workflow_executor.run_workflow(
        _mixed_workflow(), provider="endpoint", timeout_seconds=60
    )

    assert result.contains_livepeer_blocks is True
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert [call["messages"][0]["content"] for call in clients[0].calls] == [
        "from-stock",
        "completion:from-stock",
    ]
    assert list(result.outputs) == [
        {"first": "completion:from-stock", "second": "completion:completion:from-stock"}
    ]


def test_default_timeout_starts_after_stock_engine_initialization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[EchoTextClient] = []

    def client_factory(*args: Any, **kwargs: Any) -> EchoTextClient:
        client = EchoTextClient(*args, **kwargs)
        clients.append(client)
        return client

    real_stock_engine = workflow_executor._stock_engine

    def slow_stock_engine(
        workflow: Mapping[str, Any],
        init_parameters: Mapping[str, Any],
        load_livepeer_plugin: bool,
    ) -> Any:
        time.sleep(5.2)
        return real_stock_engine(workflow, init_parameters, load_livepeer_plugin)

    monkeypatch.setattr(
        runtime_module, "_UnconfiguredEndpointTextClient", client_factory
    )
    monkeypatch.setattr(workflow_executor, "_stock_engine", slow_stock_engine)

    result = workflow_executor.run_workflow(_mixed_workflow(), provider="endpoint")

    assert result.contains_livepeer_blocks is True
    assert clients[0].calls
    assert list(result.outputs) == [
        {"first": "completion:from-stock", "second": "completion:completion:from-stock"}
    ]


def test_gateway_sdk_without_max_price_fails_before_graph_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow = tmp_path / "mixed.json"
    workflow.write_text(json.dumps(_mixed_workflow()), encoding="utf-8")

    def forbidden_stock_engine(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("graph execution must not start without max_price_wei")

    monkeypatch.setattr(workflow_executor, "_stock_engine", forbidden_stock_engine)
    rc = cli.main(
        ["run", "--workflow", str(workflow), "--provider", "gateway_sdk", "--json"]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["error_code"] == "gateway_max_price_required"
    assert payload["ok"] is False


def test_two_blocks_share_one_run_limits_and_reject_second_over_budget() -> None:
    limits = RunLimits(
        deadline=time.monotonic() + 10,
        cancellation=CancellationState(),
        max_price_wei=10,
    )

    assert limits.authorize(7) == 7
    with pytest.raises(FiniteWorkflowError) as exc_info:
        limits.authorize(7)
    assert exc_info.value.code == "native_budget_exceeded"
    assert limits.authorized_wei == 7


def test_run_limits_authorization_is_concurrency_safe() -> None:
    limits = RunLimits(
        deadline=time.monotonic() + 10,
        cancellation=CancellationState(),
        max_price_wei=10,
    )
    barrier = threading.Barrier(2)
    successes: list[int] = []
    failures: list[str] = []

    def authorize() -> None:
        barrier.wait()
        try:
            successes.append(limits.authorize(7))
        except FiniteWorkflowError as exc:
            failures.append(exc.code)

    threads = [threading.Thread(target=authorize) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert successes == [7] or successes == [7,]
    assert failures == ["native_budget_exceeded"]
    assert limits.authorized_wei == 7


class AuthorizingClient:
    application = "test/openai-compatible"

    def __init__(self, limits: RunLimits, amount: int) -> None:
        self.limits = limits
        self.amount = amount

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del timeout_seconds
        self.limits.authorize(self.amount)
        return {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": payload["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


class PlainClient:
    application = "test/openai-compatible"

    def __init__(self, *, malformed: bool = False, delay_seconds: float = 0.0) -> None:
        self.malformed = malformed
        self.delay_seconds = delay_seconds

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del timeout_seconds
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.malformed:
            return {"object": "not.chat.completion"}
        return {
            "id": "chatcmpl-test",
            "object": "chat.completion",
            "created": 1,
            "model": payload["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


def test_concurrent_runtime_executions_share_one_run_limits() -> None:
    limits = RunLimits(
        deadline=time.monotonic() + 10,
        cancellation=CancellationState(),
        max_price_wei=10,
    )
    runtime = LivepeerRuntime(
        provider="gateway_sdk",
        limits=limits,
        text_client=AuthorizingClient(limits, 7),
    )

    async def run_two() -> list[Any]:
        driver = OpenAITextCompletionDriver()
        return await asyncio.gather(
            runtime.execute(driver, {"prompt": "one"}),
            runtime.execute(driver, {"prompt": "two"}),
            return_exceptions=True,
        )

    results = asyncio.run(run_two())
    errors = [item for item in results if isinstance(item, FiniteWorkflowError)]

    assert len(errors) == 1
    assert errors[0].code == "native_budget_exceeded"
    assert limits.authorized_wei == 7


@pytest.mark.parametrize("mode", ["success", "block_failure", "timeout", "cancellation"])
def test_livepeer_runtime_aclose_once_on_success_failure_timeout_and_cancellation(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
) -> None:
    cancellation = CancellationState()
    deadline = time.monotonic() + (0.001 if mode == "timeout" else 10)
    if mode == "cancellation":
        cancellation.cancel()
    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(deadline=deadline, cancellation=cancellation),
        text_client=PlainClient(
            malformed=mode == "block_failure",
            delay_seconds=0.05 if mode == "timeout" else 0.0,
        ),
    )
    monkeypatch.setattr(
        workflow_executor, "create_livepeer_runtime", lambda **_kwargs: runtime
    )

    if mode == "success":
        workflow_executor.run_workflow(_mixed_workflow(), provider="endpoint")
    else:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            workflow_executor.run_workflow(_mixed_workflow(), provider="endpoint")
        assert exc_info.value.code == {
            "block_failure": "text_completion_response_malformed",
            "timeout": "livepeer_runtime_timeout",
            "cancellation": "livepeer_runtime_cancelled",
        }[mode]

    assert runtime.close_count == 1


def test_livepeer_text_block_without_runtime_fails_before_provider_work() -> None:
    block = LivepeerTextCompletionV1(livepeer_runtime=None)

    with pytest.raises(FiniteWorkflowError) as exc_info:
        block.run(prompt="hello")

    assert exc_info.value.code == "livepeer_runtime_missing"


def test_run_limits_declares_only_section_5_4_fields() -> None:
    limits = RunLimits(
        deadline=time.monotonic() + 10,
        cancellation=CancellationState(),
        max_price_wei=10,
    )

    assert [field.name for field in fields(RunLimits)] == [
        "deadline",
        "cancellation",
        "max_price_wei",
        "authorized_wei",
    ]
    with pytest.raises(AttributeError):
        limits.provider_client = object()  # type: ignore[attr-defined]
    assert not hasattr(limits, "__dict__")


def test_mixed_workflow_json_is_provider_neutral_and_rerunnable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _mixed_workflow()
    encoded = json.dumps(workflow).lower()
    for forbidden in (
        "provider",
        "budget",
        "credential",
        "session",
        "max_price",
        "timeout",
    ):
        assert forbidden not in encoded

    clients: list[EchoTextClient] = []

    def client_factory(*args: Any, **kwargs: Any) -> EchoTextClient:
        client = EchoTextClient(*args, **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(runtime_module, "_GatewaySDKTextClient", client_factory)
    first = workflow_executor.run_workflow(
        workflow, provider="gateway_sdk", max_price_wei=10, timeout_seconds=60
    )
    second = workflow_executor.run_workflow(
        workflow, provider="gateway_sdk", max_price_wei=100, timeout_seconds=61
    )

    assert list(first.outputs) == list(second.outputs)
    assert len(clients) == 2
    assert [client.close_count for client in clients] == [1, 1]
