"""Representative Decision 020 adapter-to-official-SDK probes."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

livepeer_gateway = pytest.importorskip("livepeer_gateway")
import livepeer_gateway.http as sdk_http
import livepeer_gateway.live_runner as sdk_runner

from livepeer_roboflow.capabilities import (
    CapabilityInvocation,
    CapabilityManifestEntry,
    GatewaySDKConfig,
    GatewaySDKProvider,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
)
from livepeer_roboflow.capabilities.adapters import GatewaySDKSessionTransport
from livepeer_roboflow.finite_workflow import cost_from_capability_result

APPLICATION = "vllm/qwen3-coder-30b"


@pytest.fixture(autouse=True)
def _deny_non_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect
    real_lookup = socket.getaddrinfo

    def allowed(host: Any) -> bool:
        try:
            return ipaddress.ip_address(str(host)).is_loopback
        except ValueError:
            return str(host).lower() == "localhost"

    def connect(sock: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else ""
        if not allowed(host):
            raise AssertionError(f"blocked non-loopback connect: {host}")
        return real_connect(sock, address)

    def lookup(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not allowed(host):
            raise AssertionError(f"blocked DNS: {host}")
        return real_lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)


def _candidate(name: str, price: Any, unit: str = "seconds") -> Any:
    return livepeer_gateway.LiveRunnerInstance(
        url=f"https://runner.invalid/{name}",
        app=APPLICATION,
        runner_id=name,
        mode="sdk-accepted-mode",
        orchestrator_url="",
        raw={},
        price_info=livepeer_gateway.LiveRunnerPriceInfo(
            price=price, currency="wei", unit=unit
        ),
    )


def _entry(unit: str = "seconds") -> CapabilityManifestEntry:
    return CapabilityManifestEntry(
        capability=TEXT_COMPLETION_TASK,
        offering="vllm-qwen3-coder-30b-sdk-canary",
        tasks=(TEXT_COMPLETION_TASK,),
        providers=("gateway_sdk",),
        runner_app=APPLICATION,
        work_unit=unit,
        configured=True,
        provider_availability={"gateway_sdk": True},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={
            "gateway_sdk": {
                "application_contract": {
                    "task": TEXT_COMPLETION_TASK,
                    "application": APPLICATION,
                    "method": "POST",
                    "path_binding": "discovery_runner_url",
                    "request_media_type": "application/json",
                    "response_media_type": "application/json",
                    "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
                    "response_profile": "openai.chat-completion@v1",
                    "model_binding": "application",
                    "streaming": False,
                }
            }
        },
    )


class _SDKProxy:
    LiveRunnerCallResult = livepeer_gateway.LiveRunnerCallResult
    LiveRunnerInstance = livepeer_gateway.LiveRunnerInstance
    LiveRunnerSession = livepeer_gateway.LiveRunnerSession
    LivePaymentSession = livepeer_gateway.LivePaymentSession
    LivepeerHTTPError = livepeer_gateway.LivepeerHTTPError
    NoRunnerAvailableError = livepeer_gateway.NoRunnerAvailableError

    def __init__(self, candidates: list[Any]) -> None:
        self.candidates = candidates
        self.call_kwargs: list[dict[str, Any]] = []
        self.runner_request_count = 0

    async def runner_selector(self, **_kwargs: Any) -> Any:
        return SimpleNamespace(candidates=tuple(self.candidates))

    async def call_runner(self, **kwargs: Any) -> Any:
        self.call_kwargs.append(dict(kwargs))
        return await sdk_runner.call_runner(**kwargs)


def _invocation(budget: int) -> CapabilityInvocation:
    return CapabilityInvocation(
        task=TEXT_COMPLETION_TASK,
        operation="complete_text",
        capability=TEXT_COMPLETION_TASK,
        offering="vllm-qwen3-coder-30b-sdk-canary",
        input={
            "prompt": "Reply OK",
            "max_tokens": 1,
            "temperature": 0,
            "stream": False,
            "operation_count": 1,
        },
        options={"timeout_seconds": 5, "budget": {"max_price_wei": str(budget)}},
    )


def _run(
    monkeypatch: pytest.MonkeyPatch,
    candidates: list[Any],
    *,
    budget: int,
    extra_ticks: int = 0,
    reject_after_payment: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], _SDKProxy]:
    payments: list[dict[str, Any]] = []
    request_counts: dict[str, int] = {}
    reject_after_payment = reject_after_payment or set()

    async def signer_info(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(address="0xfixture")

    async def post_json(_url: str, payload: dict[str, Any], **_kwargs: Any) -> Any:
        payments.append(dict(payload))
        return {"payment": "fixture", "segCreds": "segment", "state": {}}

    async def post_empty(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def request_body(
        url: str, *, headers: dict[str, str], **_kwargs: Any
    ) -> tuple[bytes, str]:
        sdk.runner_request_count += 1
        count = request_counts.get(url, 0)
        request_counts[url] = count + 1
        if "Livepeer-Payment" not in headers:
            body = json.dumps(
                {
                    "payment_params": "params",
                    "manifest_id": "same-public-session",
                    "payment_url": "https://payment.invalid",
                }
            )
            raise livepeer_gateway.LivepeerHTTPError(402, url, body=body)
        if url.rsplit("/", 1)[-1] in reject_after_payment:
            raise livepeer_gateway.LivepeerHTTPError(503, url)
        await asyncio.sleep(0.02)
        body = {
            "object": "chat.completion",
            "model": APPLICATION,
            "session_id": "same-public-session",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "OK"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        return json.dumps(body).encode(), "application/json"

    original_start = sdk_runner._start_funding

    def start_funding(session: Any, on_released: Any = None) -> Any:
        if not extra_ticks:
            return original_start(session, on_released)

        async def fund() -> None:
            for _ in range(extra_ticks):
                await session.send_payment()

        return asyncio.create_task(fund())

    monkeypatch.setattr(sdk_runner, "get_signer_info", signer_info)
    monkeypatch.setattr(sdk_runner, "_request_body", request_body)
    monkeypatch.setattr(sdk_runner, "_start_funding", start_funding)
    monkeypatch.setattr(sdk_http, "post_json", post_json)
    monkeypatch.setattr(sdk_http, "_post_empty", post_empty)

    sdk = _SDKProxy(candidates)
    provider = GatewaySDKProvider(
        GatewaySDKConfig(
            signer_url="https://signer.invalid",
            signer_headers={"Authorization": "fixture"},
        ),
        transport=GatewaySDKSessionTransport(sdk=sdk),
    )
    result = asyncio.run(provider.aexecute(_invocation(budget), _entry()))
    return result, payments, sdk


def test_multiple_metered_ticks_exact_bound_and_next_tick_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    per_tick = 11  # ceil(10 * 1012 / 1000)
    completed, payments, sdk = _run(
        monkeypatch, [_candidate("a", 10)], budget=per_tick * 3, extra_ticks=2
    )
    assert completed["status"] == "completed"
    assert len(payments) == 3
    assert {p["maxPrice"]["price"] for p in payments} == {str(per_tick)}
    budget = completed["provider_metadata"]["budget_preflight"]
    assert budget["cumulative_authorized_wei"] == str(per_tick * 3)
    assert len(budget["authorization_ticks"]) == 3
    lifecycle = completed["provider_metadata"]["provider_lifecycle"]
    assert sdk.runner_request_count == 2
    assert lifecycle["runner_request_count"] == {
        "status": "unknown",
        "value": None,
        "source": "sdk_not_exposed",
    }
    assert lifecycle["payment_challenge_retry_count"]["status"] == "unknown"
    assert lifecycle["max_payment_challenge_retries"]["status"] == "unknown"
    assert lifecycle["signer_authorization_attempt_count"] == {
        "status": "known",
        "value": 3,
        "source": "command_authorization_ledger",
    }
    assert "paid_retry_count" not in json.dumps(completed)
    assert "max_payment_challenge_retries" not in sdk.call_kwargs[0]

    failed, blocked, _ = _run(
        monkeypatch, [_candidate("a", 10)], budget=per_tick * 2, extra_ticks=2
    )
    assert failed["status"] == "failed"
    assert failed["data"]["code"] == "native_budget_exceeded"
    assert len(blocked) == 2
    assert failed["provider_metadata"]["cumulative_authorized_wei"] == "22"

    output = os.environ.get("LIVEPEER_D020_PROBE_OUTPUT")
    if output:
        Path(output).write_text(
            json.dumps(
                {
                    "observed_runner_request_count": sdk.runner_request_count,
                    "observed_signer_authorization_attempt_count": len(payments),
                    "public_runner_request_count": lifecycle[
                        "runner_request_count"
                    ],
                    "public_payment_challenge_retry_count": lifecycle[
                        "payment_challenge_retry_count"
                    ],
                    "public_max_payment_challenge_retries": lifecycle[
                        "max_payment_challenge_retries"
                    ],
                    "public_signer_authorization_attempt_count": lifecycle[
                        "signer_authorization_attempt_count"
                    ],
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )


def test_candidate_activity_shares_ledger_and_sdk_shape_is_not_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, sdk = _run(
        monkeypatch,
        [_candidate("first", 10.0, "fixed"), _candidate("second", "10", "fixed")],
        budget=22,
        reject_after_payment={"first"},
    )
    assert result["status"] == "completed"
    assert len(payments) == 2
    assert [call["runner"].runner_id for call in sdk.call_kwargs] == ["first", "second"]
    attempts = result["provider_metadata"]["attempt"]["candidate_attempts"]
    assert [attempt["outcome"] for attempt in attempts] == ["runner_rejected", "completed"]
    assert attempts[-1]["cumulative_authorized_wei"] == "22"


def test_one_wei_below_rate_fails_before_signer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    price = 9_007_199_254_740_993_000_001
    padded = (price * 1012 + 999) // 1000
    failed, payments, _ = _run(
        monkeypatch, [_candidate("huge", price, "fixed")], budget=padded - 1
    )
    assert failed["status"] == "failed"
    assert failed["data"]["code"] == "native_budget_exceeded"
    assert payments == []


def test_malformed_unparseable_price_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    result, payments, sdk = _run(
        monkeypatch,
        [_candidate("bad", "NaN", "fixed"), _candidate("good", 10, "fixed")],
        budget=11,
    )
    assert result["status"] == "completed"
    assert len(payments) == 1
    assert [call["runner"].runner_id for call in sdk.call_kwargs] == ["good"]


def test_signer_boundary_is_truthful_when_public_session_ids_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, _ = _run(
        monkeypatch, [_candidate("fixed", 10, "fixed")], budget=11
    )
    assert result["status"] == "completed"
    assert len(payments) == 1
    metadata = result["provider_metadata"]
    assert metadata["payment_observed"] is True
    assert metadata["budget_preflight"]["cumulative_authorized_wei"] == "11"
    assert result["session"] == {}
    cost = cost_from_capability_result(result)
    assert cost["native"]["authorized_wei"] == {"status": "known", "value": 11}
    assert cost["native"]["paid_wei"]["status"] == "unknown"
    assert cost["usd"] == {"status": "unknown", "actual": None, "source": None}
