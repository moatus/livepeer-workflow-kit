"""Gateway SDK text.completion discovery observation contracts."""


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
    TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
    TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES,
    TEXT_COMPLETION_MAX_TOKENS,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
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


def test_discovery_requires_fresh_exact_route_observation() -> None:
    compatible = _entry().to_dict(observation_now_utc=OBSERVATION_NOW)
    observed = _entry(route_observation=_route_observation()).to_dict(
        observation_now_utc=OBSERVATION_NOW
    )
    unavailable = _entry(available=False).to_dict(
        observation_now_utc=OBSERVATION_NOW
    )
    unknown = replace(
        _entry(),
        metadata={"gateway_sdk": {"execution_mode": "single_shot"}},
    ).to_dict(observation_now_utc=OBSERVATION_NOW)
    mismatch = _entry(contract_application="different/app").to_dict(
        observation_now_utc=OBSERVATION_NOW
    )

    assert compatible["task_identity"] == TEXT_COMPLETION_TASK
    assert compatible["request_profile"] == TEXT_COMPLETION_REQUEST_PROFILE
    assert compatible["block_type"] == TEXT_COMPLETION_BLOCK_DISCRIMINATOR
    assert compatible["reviewed_application"] == APPLICATION
    assert compatible["expected_execution_mode"] == "single_shot"
    assert compatible["expected_price_unit"] == "seconds"
    assert compatible["profile_bounds"]["max_tokens_default"] == 1
    assert compatible["compatibility_status"] == "compatible_unverified"
    assert compatible["configuration_status"] == "configured_unverified"
    assert compatible["live_refresh_required"] is True
    assert compatible["executable"] is False
    assert compatible["executable_reason"] == "live_discovery_required"
    assert compatible["observation_freshness_reason"] == "observation_missing"
    assert compatible["observation_max_age_seconds"] == 300.0
    assert compatible["observation_future_skew_seconds"] == 30.0
    for absent in ("application", "execution_mode", "price_unit", "price_value", "captured_at"):
        assert absent not in compatible
    assert compatible["availability"] == {}
    assert observed["executable"] is True
    assert observed["executable_reason"] == "compatible_observed"
    assert observed["compatibility_status"] == "compatible_observed"
    assert observed["live_refresh_required"] is False
    assert observed["observation_freshness_reason"] == "observation_fresh"
    assert observed["application"] == APPLICATION
    assert observed["execution_mode"] == "single_shot"
    assert observed["price_unit"] == "seconds"
    assert observed["price_value"] == "0"
    assert observed["availability"] is True
    assert observed["captured_at"] == "2026-08-16T12:00:00Z"
    assert unavailable["executable"] is False
    assert unavailable["executable_reason"] == "gateway_sdk_not_configured"
    assert unknown["executable"] is False
    assert unknown["executable_reason"] == "sdk_application_contract_unknown"
    assert mismatch["executable"] is False
    assert mismatch["executable_reason"] == "sdk_application_contract_mismatch"


def test_packaged_profile_is_non_executable_without_sdk_configuration() -> None:
    registry = build_capability_registry(environ={}, gateway_configured=False)
    [entry] = registry.search(
        task=TEXT_COMPLETION_TASK,
        capability=TEXT_COMPLETION_TASK,
        offering="vllm-qwen3-coder-30b-sdk-canary",
    )
    item = entry.to_dict()
    assert item["reviewed_application"] == APPLICATION
    assert item["executable"] is False
    assert item["executable_reason"] == "gateway_sdk_not_configured"
    assert item["live_refresh_required"] is True
    assert "price_value" not in item
    assert "captured_at" not in item
    assert item["availability"] == {}


def test_loc_chat_metadata_is_not_guessed_into_an_executable_sdk_profile() -> None:
    raw = {
        "items": [
            {
                "name": "openai:chat-completions",
                "work_unit": "tokens",
                "offerings": [
                    {
                        "id": "looks-like-qwen",
                        "extra": {
                            "provider": "vllm",
                            "backend_model": "Qwen/Looks-Compatible",
                            "interaction_mode": "http-reqresp@v0",
                        },
                    }
                ],
            }
        ]
    }
    [entry] = CapabilityRegistry.from_loc(
        raw, gateway_configured=True
    ).search(task=TEXT_COMPLETION_TASK)
    item = entry.to_dict()
    assert item["executable"] is False
    assert item["executable_reason"] == "sdk_application_contract_unknown"


@pytest.mark.parametrize(
    ("observation", "freshness_reason"),
    [
        (_route_observation(fresh=False), "observation_supplier_not_fresh"),
        (_route_observation(application="different/app"), "observation_route_mismatch"),
        (_route_observation(execution_mode="reserved_session"), "observation_route_mismatch"),
        (_route_observation(available=False), "observation_route_unavailable"),
        (_route_observation(captured_at=""), "observation_timestamp_invalid"),
        (_route_observation(captured_at="not-a-time"), "observation_timestamp_invalid"),
        (_route_observation(captured_at="2026-08-16T12:00:00"), "observation_timestamp_naive"),
        (_route_observation(source="static_manifest"), "observation_source_untrusted"),
        (_route_observation(network_read_only=False), "observation_source_untrusted"),
        (
            _route_observation(
                price={"value": "1", "currency": "wei", "unit": "tokens"}
            ),
            "observation_route_mismatch",
        ),
        (
            {key: value for key, value in _route_observation().items() if key != "price"},
            "observation_incomplete",
        ),
    ],
)
def test_discovery_rejects_stale_or_inexact_route_observations(
    observation: Mapping[str, Any], freshness_reason: str,
) -> None:
    item = _entry(route_observation=observation).to_dict(
        observation_now_utc=OBSERVATION_NOW
    )
    assert item["executable"] is False
    assert item["executable_reason"] == "live_discovery_required"
    assert item["live_refresh_required"] is True
    assert item["observation_freshness_reason"] == freshness_reason
    for absent in ("price_value", "captured_at"):
        assert absent not in item
    assert item["availability"] == {}


@pytest.mark.parametrize(
    ("age_seconds", "executable", "freshness_reason"),
    [
        (299.999999, True, "observation_fresh"),
        (300.0, True, "observation_fresh"),
        (300.000001, False, "observation_stale"),
        (-29.999999, True, "observation_fresh"),
        (-30.0, True, "observation_fresh"),
        (-30.000001, False, "observation_timestamp_future"),
    ],
)
def test_route_observation_age_boundaries_are_clock_injected(
    age_seconds: float, executable: bool, freshness_reason: str
) -> None:
    captured = OBSERVATION_NOW - timedelta(seconds=age_seconds)
    item = _entry(
        route_observation=_route_observation(captured_at=captured.isoformat())
    ).to_dict(observation_now_utc=OBSERVATION_NOW)
    assert item["executable"] is executable
    assert item["observation_freshness_reason"] == freshness_reason
    assert ("price_value" in item) is executable


def test_recorded_old_and_uncredentialed_observations_emit_no_current_claims() -> None:
    old = _entry(
        route_observation=_route_observation(
            captured_at=(OBSERVATION_NOW - timedelta(seconds=301)).isoformat()
        )
    ).to_dict(observation_now_utc=OBSERVATION_NOW)
    uncredentialed = _entry(
        available=False,
        route_observation=_route_observation(),
    ).to_dict(observation_now_utc=OBSERVATION_NOW)
    assert old["observation_freshness_reason"] == "observation_stale"
    assert uncredentialed["observation_freshness_reason"] == (
        "observation_fresh_uncredentialed"
    )
    for item in (old, uncredentialed):
        assert item["executable"] is False
        assert item["compatibility_status"] == "compatible_unverified"
        for absent in (
            "application",
            "execution_mode",
            "price_unit",
            "price_value",
            "captured_at",
        ):
            assert absent not in item
