"""Gateway SDK text.completion real-SDK loopback contracts."""


from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping

import pytest

from scripts.evidence_trust import assert_secret_free
from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    CapabilityRegistry,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
    TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES,
    TEXT_COMPLETION_MAX_TOKENS,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionCapabilityAdapter,
    build_capability_registry,
)
from livepeer_roboflow.cli_contract import envelope, redact
from tests.support.gateway_sdk_text_completion import (
    APPLICATION,
    OBSERVATION_NOW,
    _TextCompletionProtocol,
    _entry,
    _recorded_adapter,
    _response,
    _route_observation,
    _run_protocol,
    _sdk_adapter,
    livepeer_gateway,
)


def test_t1_real_sdk_loopback_uses_exact_native_body_once_and_normalizes() -> None:
    async def scenario(
        protocol: _TextCompletionProtocol,
    ) -> tuple[dict[str, Any], _TextCompletionProtocol]:
        result = await _sdk_adapter(protocol).acall(
            {"prompt": "Reply with OK."},
            provider="gateway_sdk",
            options={
                "timeout_seconds": 2,
                "budget": {"max_price_wei": 1},
            },
        )
        return result, protocol

    result, protocol = _run_protocol(scenario)

    assert protocol.discovery_calls == 1
    # SDK signer-info lookup is normal; no payment authorization is generated.
    assert protocol.signer_calls == 1
    assert protocol.runner_calls == 1
    assert protocol.bodies == [
        {
            "model": APPLICATION,
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 1,
            "temperature": 0.0,
            "stream": False,
        }
    ]
    assert result["status"] == "completed"
    assert result["data"]["text"] == "OK"
    assert "raw" not in result["data"]
    assert "model" not in result["data"]
    assert "raw_sha256" not in result["data"]
    assert result["usage"]["operation_count"] == 1
    metadata = result["provider_metadata"]
    assert metadata["application"] == APPLICATION
    assert len(metadata["response_sha256"]) == 64
    assert metadata["execution_mode"] == "single_shot"
    assert metadata["provider_lifecycle"]["sdk_payment_challenge_behavior"] == "sdk_default"
    assert metadata["cleanup"]["not_applicable"] is True
    assert result["session"] == {}
    assert "m3-signer-secret" not in json.dumps(result)
    assert "m3-discovery-secret" not in json.dumps(result)
    assert_secret_free(result, "M3 SDK loopback normalized result")


@pytest.mark.parametrize(
    ("mode", "timeout", "code", "may_have_been_charged"),
    [
        ("timeout", 0.05, "command_timeout", False),
        ("hostile", 2.0, "text_completion_response_control_claim", True),
    ],
)
def test_t1_timeout_and_hostile_response_fail_once_without_fallback(
    mode: str, timeout: float, code: str, may_have_been_charged: bool
) -> None:
    async def scenario(
        protocol: _TextCompletionProtocol,
    ) -> tuple[dict[str, Any], _TextCompletionProtocol]:
        protocol.mode = mode
        result = await _sdk_adapter(protocol).acall(
            {"prompt": "ok"},
            provider="gateway_sdk",
            options={
                "timeout_seconds": timeout,
                    "budget": {"max_price_wei": 1},
            },
        )
        return result, protocol

    result, protocol = _run_protocol(scenario)
    assert protocol.runner_calls == 1
    assert result["status"] == "failed"
    assert result["data"]["code"] == code
    assert result["data"]["may_have_been_charged"] is may_have_been_charged
    assert result["provider_metadata"]["payment_observed"] is False
    assert "decision_013_verified\": true" not in json.dumps(result)


def test_t1_unknown_or_mismatched_application_stops_before_discovery() -> None:
    async def scenario(
        protocol: _TextCompletionProtocol,
    ) -> tuple[dict[str, Any], _TextCompletionProtocol]:
        entry = _entry(contract_application="different/app")
        config = GatewaySDKConfig(
            signer_url=protocol.base_url,
            signer_headers={"Authorization": "Bearer secret"},
            discovery_url=f"{protocol.base_url}/discovery",
        )
        adapter = TextCompletionCapabilityAdapter(
            registry=CapabilityRegistry([entry]),
            providers={
                "gateway_sdk": GatewaySDKProvider(
                    config,
                    transport=GatewaySDKSessionTransport(sdk=livepeer_gateway),
                )
            },
        )
        result = await adapter.acall(
            {"prompt": "ok"},
            provider="gateway_sdk",
            options={"budget": {"max_price_wei": 0, "expected_units": 1}},
        )
        return result, protocol

    result, protocol = _run_protocol(scenario)
    assert protocol.discovery_calls == 0
    assert protocol.runner_calls == 0
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_application_contract_mismatch"
