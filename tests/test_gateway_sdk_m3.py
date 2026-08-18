"""M3 bounded ``text.completion`` T0 and real-SDK loopback T1 contracts."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import socket
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Awaitable, Callable, Mapping

import pytest
from aiohttp import web

livepeer_gateway = pytest.importorskip("livepeer_gateway", reason="M3 T1 requires SDK 1.x")

from livepeer_roboflow.capabilities import (  # noqa: E402
    CapabilityManifestEntry,
    CapabilityRegistry,
    EndpointProvider,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    HandlerEndpointTransport,
    TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
    TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES,
    TEXT_COMPLETION_MAX_TOKENS,
    TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS,
    TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionCapabilityAdapter,
    build_capability_registry,
    gateway_candidate_identity_hashes,
    gateway_eligible_candidate_set_binding,
)
from scripts.evidence_trust import assert_secret_free  # noqa: E402
from livepeer_roboflow import cli  # noqa: E402
from livepeer_roboflow.cli_contract import envelope, redact  # noqa: E402

APPLICATION = "vllm/qwen3-coder-30b"
OBSERVATION_NOW = datetime(2026, 8, 16, 12, 0, 0, tzinfo=timezone.utc)
ADVISORY_CREDENTIAL_KEYS = (
    "runner_token",
    "RunnerToken",
    "runner-token",
    "runner.token",
    "runner token",
    "runner_tokens",
    "RunnerTokens",
    "X-Token",
    "X.Token",
    "X Token",
    "XToken",
    "jwt_token",
    "JWTToken",
    "id_token",
    "IdToken",
    "csrf_token",
    "CSRFToken",
    "client_token",
    "ClientToken",
    "user_token",
    "UserToken",
    "service_token",
    "ServiceToken",
    "delegation_token",
    "DelegationToken",
    "identity_token",
    "IdentityToken",
    "secret_token",
    "SecretToken",
    "signing_key",
    "SigningKey",
    "signing-key",
    "signing.key",
    "signing key",
    "secret_key",
    "SecretKey",
    "encryption_key",
    "EncryptionKey",
    "private_key",
    "PrivateKey",
    "api_key",
    "APIKey",
    "passphrase",
    "SigningPassphrase",
)
REVIEWER_COMPACT_CREDENTIAL_NAMES = (
    "idtoken",
    "csrftoken",
    "xsrftoken",
    "jwttoken",
    "clienttoken",
    "usertoken",
    "servicetoken",
    "delegationtoken",
    "identitytoken",
    "secrettoken",
    "runnertoken",
    "nodetoken",
    "webhooksecret",
    "xtoken",
    "xtokens",
    "jwt",
    "jwts",
)
REVIEWER_BARE_CREDENTIAL_NAMES = (
    "token",
    "tokens",
    "jwt",
    "jwts",
    "idtoken",
    "csrftoken",
    "xsrftoken",
    "jwttoken",
    "clienttoken",
    "usertoken",
    "servicetoken",
    "delegationtoken",
    "identitytoken",
    "secrettoken",
    "runnertoken",
    "nodetoken",
    "webhooksecret",
    "xtoken",
    "xtokens",
    "apikey",
    "privatekey",
    "signingkey",
    "secretkey",
    "encryptionkey",
    "clientsecret",
    "accesskey",
    "authkey",
    "sessionkey",
    "bearertoken",
    "gatewaytoken",
    "sdktoken",
    "compositetoken",
    "discoverytoken",
    "paymenttoken",
    "orchestratortoken",
    "signertoken",
    "refreshtoken",
)


def _reviewer_key_variants(words: tuple[str, ...]) -> list[str]:
    variants: list[str] = []
    case_styles = (
        lambda items: [item.lower() for item in items],
        lambda items: [item.upper() for item in items],
        lambda items: [item.title() for item in items],
        lambda items: [items[0].lower(), *(item.title() for item in items[1:])],
        lambda items: [item.title() for item in items],
        lambda items: [items[0].upper(), *(item.lower() for item in items[1:])],
    )
    for separator in ("", "_", "-", ".", " "):
        for style in case_styles:
            rendered = separator.join(style(list(words)))
            variants.extend((rendered, f"[{rendered}]"))
    assert len(variants) == 60
    return variants


REVIEWER_1020_KEY_VARIANTS = tuple(
    variant
    for compact in REVIEWER_COMPACT_CREDENTIAL_NAMES
    for variant in _reviewer_key_variants(
        {
            "idtoken": ("id", "token"),
            "csrftoken": ("csrf", "token"),
            "xsrftoken": ("xsrf", "token"),
            "jwttoken": ("jwt", "token"),
            "clienttoken": ("client", "token"),
            "usertoken": ("user", "token"),
            "servicetoken": ("service", "token"),
            "delegationtoken": ("delegation", "token"),
            "identitytoken": ("identity", "token"),
            "secrettoken": ("secret", "token"),
            "runnertoken": ("runner", "token"),
            "nodetoken": ("node", "token"),
            "webhooksecret": ("webhook", "secret"),
            "xtoken": ("x", "token"),
            "xtokens": ("x", "tokens"),
            "jwt": ("jwt",),
            "jwts": ("jwts",),
        }[compact]
    )
)
assert len(REVIEWER_1020_KEY_VARIANTS) == 1020


@pytest.fixture(autouse=True)
def _loopback_egress_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    real_connect = socket.socket.connect

    def guarded_connect(sock: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) and address else ""
        try:
            loopback = ipaddress.ip_address(str(host)).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise AssertionError(f"M3 protocol fixture blocked non-loopback egress: {host}")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


def _contract(application: str = APPLICATION) -> dict[str, Any]:
    return {
        "task": TEXT_COMPLETION_TASK,
        "application": application,
        "method": "POST",
        "path_binding": "discovery_runner_url",
        "request_media_type": "application/json",
        "response_media_type": "application/json",
        "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
        "response_profile": "openai.chat-completion@v1",
        "model_binding": "application",
        "streaming": False,
    }


def _entry(
    *,
    providers: tuple[str, ...] = ("gateway_sdk",),
    available: bool = True,
    application: str = APPLICATION,
    contract_application: str | None = None,
    route_observation: Mapping[str, Any] | None = None,
) -> CapabilityManifestEntry:
    return CapabilityManifestEntry(
        capability=TEXT_COMPLETION_TASK,
        offering="m3-local-canary",
        tasks=(TEXT_COMPLETION_TASK,),
        transports=("http-json",),
        providers=providers,
        sources=("recorded", "local_sdk"),
        runner_app=application,
        work_unit="seconds",
        configured=available,
        provider_availability={provider: available for provider in providers},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={
            "gateway_sdk": {
                "application": application,
                "static_compatibility": "compatible_unverified",
                "expected_execution_mode": "single_shot",
                "expected_price_unit": "seconds",
                **(
                    {"route_observation": dict(route_observation)}
                    if route_observation is not None
                    else {}
                ),
                "application_contract": _contract(
                    application if contract_application is None else contract_application
                ),
            }
        },
    )


def _route_observation(**overrides: Any) -> dict[str, Any]:
    observation = {
        "kind": "read_only_route_discovery",
        "source": "recorded_sdk_read_only_discovery",
        "network_read_only": True,
        "fresh": True,
        "captured_at": OBSERVATION_NOW.isoformat().replace("+00:00", "Z"),
        "application": APPLICATION,
        "execution_mode": "single_shot",
        "available": True,
        "price": {"value": "0", "currency": "wei", "unit": "seconds"},
        "candidate_identity_hash": hashlib.sha256(
            b"recorded-candidate"
        ).hexdigest(),
        "candidate_identity_schema": "livepeer.gateway_sdk.candidate_identity.v1",
        "candidate_identity_field_set": [
            "application",
            "execution_mode",
            "price.value",
            "price.currency",
            "price.unit",
        ],
        "compatible_candidate_count": 1,
        "cheapest_index": 0,
        "cheapest_unique": True,
        "selection_performed": False,
        **overrides,
    }
    observation.update(
        gateway_eligible_candidate_set_binding(
            [
                {
                    "candidate_identity_hash": observation[
                        "candidate_identity_hash"
                    ],
                    "candidate_identity_schema": observation[
                        "candidate_identity_schema"
                    ],
                    "candidate_identity_field_set": observation[
                        "candidate_identity_field_set"
                    ],
                    "price": observation["price"],
                }
            ]
        )
    )
    return observation


def _response(
    text: str = "OK",
    *,
    completion_tokens: int = 1,
) -> dict[str, Any]:
    return {
        "id": "local-completion",
        "object": "chat.completion",
        "model": APPLICATION,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 4,
            "completion_tokens": completion_tokens,
            "total_tokens": 4 + completion_tokens,
        },
    }


def _recorded_adapter(
    handler: Callable[..., Mapping[str, Any]],
) -> TextCompletionCapabilityAdapter:
    entry = _entry(providers=("endpoint",))
    return TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([entry]),
        providers={
            "endpoint": EndpointProvider(
                HandlerEndpointTransport({"complete_text": handler})
            )
        },
    )


def test_t0_recorded_direct_adapter_is_bounded_normalized_and_single_call() -> None:
    calls: list[Any] = []

    def handler(*, invocation: Any, entry: Any) -> Mapping[str, Any]:
        calls.append((invocation, entry))
        return _response()

    result = _recorded_adapter(handler).call(
        {"prompt": "Reply with OK."},
        provider="endpoint",
        options={"timeout_seconds": 5},
    )

    assert len(calls) == 1
    invocation, _ = calls[0]
    assert invocation.task == TEXT_COMPLETION_TASK
    assert invocation.input == {
        "prompt": "Reply with OK.",
        "max_tokens": 1,
        "temperature": 0.0,
        "stream": False,
        "operation_count": 1,
    }
    assert result["status"] == "completed"
    assert result["data"]["text"] == "OK"
    assert result["data"]["finish_reason"] == "stop"
    assert result["data"]["operation_count"] == 1
    assert result["data"]["content_type"] == "application/json"
    assert len(result["data"]["raw_sha256"]) == 64
    independent_bytes = json.dumps(
        result["data"]["raw"],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    independent_hash = hashlib.sha256(independent_bytes).hexdigest()
    assert result["data"]["raw_sha256"] == independent_hash
    assert result["provider_metadata"]["response_sha256"] == independent_hash
    assert result["usage"] == {
        "prompt_tokens": 4,
        "completion_tokens": 1,
        "total_tokens": 5,
        "operation_count": 1,
    }
    metadata = result["provider_metadata"]
    assert metadata["task_identity"] == TEXT_COMPLETION_TASK
    assert metadata["reserved_block_discriminator"] == (
        TEXT_COMPLETION_BLOCK_DISCRIMINATOR
    )
    assert metadata["request_bounds"]["max_tokens"] == 1
    assert "product_retry_count" not in metadata["request_bounds"]
    assert "sdk_max_payment_challenge_retries" not in metadata["request_bounds"]
    assert metadata["request_bounds"]["provider_fallback"] is False


@pytest.mark.parametrize(
    ("input_value", "options", "code"),
    [
        ({"prompt": "x" * (TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES + 1)}, {}, "text_completion_prompt_oversized"),
        ({"prompt": "ok", "max_tokens": 0}, {}, "text_completion_max_tokens_invalid"),
        ({"prompt": "ok", "max_tokens": TEXT_COMPLETION_MAX_TOKENS + 1}, {}, "text_completion_max_tokens_invalid"),
        ({"prompt": "ok", "temperature": math.inf}, {}, "text_completion_temperature_invalid"),
        ({"prompt": "ok", "temperature": -0.1}, {}, "text_completion_temperature_invalid"),
        ({"prompt": "ok", "stream": True}, {}, "text_completion_streaming_forbidden"),
        ({"prompt": "ok", "operation_count": 2}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": True}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": 1.0}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": Decimal("1")}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": "1"}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": ""}, {}, "text_completion_prompt_empty"),
        ({"prompt": " \t\r\n"}, {}, "text_completion_prompt_empty"),
        ({"prompt": "unsafe\x00prompt"}, {}, "text_completion_prompt_control_character"),
        ({"prompt": "unsafe\x1fprompt"}, {}, "text_completion_prompt_control_character"),
        ({"prompt": "ok", "model": APPLICATION}, {}, "text_completion_input_field_unknown"),
        ({"prompt": "ok"}, {"timeout_seconds": 31}, "text_completion_timeout_invalid"),
        ({"prompt": "ok"}, {"provider_fallback": "endpoint"}, "text_completion_option_field_unknown"),
        ({"prompt": "ok"}, {"product_retry_count": 1}, "text_completion_option_field_unknown"),
        ({"prompt": "ok"}, {"max_payment_challenge_retries": 1}, "text_completion_option_field_unknown"),
    ],
)
def test_t0_invalid_bounds_fail_before_recorded_operation(
    input_value: Mapping[str, Any], options: Mapping[str, Any], code: str
) -> None:
    calls = 0

    def handler(**_: Any) -> Mapping[str, Any]:
        nonlocal calls
        calls += 1
        return _response()

    result = _recorded_adapter(handler).call(
        input_value, provider="endpoint", options=options
    )
    assert calls == 0
    assert result["status"] == "failed"
    assert result["data"]["code"] == code
    assert result["provider_metadata"]["provider_fallback"] is False
    assert "paid_retry_count" not in result["provider_metadata"]


def test_t0_prompt_utf8_boundary_fuzz_matrix() -> None:
    calls = 0

    def handler(**_: Any) -> Mapping[str, Any]:
        nonlocal calls
        calls += 1
        return _response()

    adapter = _recorded_adapter(handler)
    valid_prompts = [
        "x" * 256,
        "é" * 128,
        "🙂" * 64,
        "line one\nline two\t✓",
    ]
    for prompt in valid_prompts:
        result = adapter.call({"prompt": prompt}, provider="endpoint")
        assert result["status"] == "completed"
        assert result["provider_metadata"]["request_bounds"]["prompt_utf8_bytes"] <= 256
    invalid_prompts = [
        ("é" * 128 + "x", "text_completion_prompt_oversized"),
        ("🙂" * 64 + "x", "text_completion_prompt_oversized"),
        ("safe\u0085unsafe", "text_completion_prompt_control_character"),
    ]
    for prompt, code in invalid_prompts:
        result = adapter.call({"prompt": prompt}, provider="endpoint")
        assert result["status"] == "failed"
        assert result["data"]["code"] == code
    assert calls == len(valid_prompts)


@pytest.mark.parametrize(
    ("hostile", "code"),
    [
        ({"choices": []}, "text_completion_response_malformed"),
        ({**_response(), "choices": [*_response()["choices"], *_response()["choices"]]}, "text_completion_normalization_failed"),
        ({**_response(), "object": "chat.completion.chunk"}, "text_completion_streaming_response_forbidden"),
        ({**_response(), "object": "text_completion"}, "text_completion_response_malformed"),
        ({**_response(), "operation_count": 1.0}, "text_completion_normalization_failed"),
        ({**_response(), "provider_metadata": {"payment_observed": True}}, "text_completion_response_control_claim"),
        ({**_response(), "usage": {"completion_tokens": 2}}, "text_completion_response_oversized"),
        ({**_response("x" * 4097)}, "text_completion_response_oversized"),
    ],
)
def test_t0_hostile_or_malformed_responses_are_contained(
    hostile: Mapping[str, Any], code: str
) -> None:
    result = _recorded_adapter(lambda **_: hostile).call(
        {"prompt": "ok"}, provider="endpoint"
    )
    serialized = json.dumps(result)
    assert result["status"] == "failed"
    assert result["data"]["code"] == code
    assert "payment_observed" not in serialized
    assert "x" * 512 not in serialized


def test_runner_application_claim_is_non_authoritative_and_not_hashed_unpersisted() -> None:
    response = {
        **_response("café"),
        "application": "forged/different-app",
        "content_type": "application/json; charset=utf-8",
        "content": {"format": "json", "value": "café"},
        "raw_sha256": "provider-only-hash-claim",
    }
    result = _recorded_adapter(lambda **_: response).call(
        {"prompt": "valid\nUTF-8 ✓"}, provider="endpoint"
    )
    assert result["status"] == "completed"
    persisted = result["data"]["raw"]
    assert "application" not in persisted
    assert "content_type" not in persisted
    assert persisted["content"] == {"format": "json", "value": "café"}
    assert persisted["raw_sha256"] == "[REDACTED]"
    canonical = json.dumps(
        persisted,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    expected = hashlib.sha256(canonical).hexdigest()
    assert result["data"]["raw_sha256"] == expected
    assert result["provider_metadata"]["response_sha256"] == expected
    assert "forged/different-app" not in json.dumps(result)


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


def test_cli_capabilities_and_search_keep_m3_bounds_visible_offline(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry = CapabilityRegistry([_entry()])
    monkeypatch.setattr(cli, "_capability_registry", lambda _args: registry)

    assert cli.main(["capabilities", "--offline", "--json"]) == 0
    capabilities = json.loads(capsys.readouterr().out)
    [capability] = capabilities["result"]["manifest"]["items"]
    assert capability["profile_bounds"]["max_tokens_min"] == 1
    assert capability["profile_bounds"]["max_tokens_max"] == 16
    assert capability["profile_bounds"]["max_tokens_default"] == 1
    assert capability["executable"] is False
    assert capability["executable_reason"] == "live_discovery_required"

    assert cli.main(
        ["search", "--task", TEXT_COMPLETION_TASK, "--offline", "--json"]
    ) == 0
    search = json.loads(capsys.readouterr().out)
    [match] = search["result"]["items"]
    assert match["profile_bounds"]["max_tokens_default"] == 1
    assert match["expected_price_unit"] == "seconds"
    assert match["live_refresh_required"] is True
    assert "price_value" not in match


def test_cli_normalized_result_keeps_usage_visible_and_credentials_redacted() -> None:
    result = _recorded_adapter(lambda **_: _response()).call(
        {"prompt": "ok", "max_tokens": 1}, provider="endpoint"
    )
    result["provider_metadata"].update(
        {
            "LIVEPEER_GATEWAY_TOKEN": "composite-secret",
            "signer_headers": {"Authorization": "Bearer signer-secret"},
            "payment_headers": {"X-Payment": "payment-secret"},
            "session_token": "session-secret",
            "private_key": "private-secret",
        }
    )
    payload = envelope(
        command="text-completion-result",
        ok=True,
        result=result,
        secret_values=("composite-secret", "signer-secret", "payment-secret"),
    )
    assert payload["result"]["usage"]["prompt_tokens"] == 4
    assert payload["result"]["usage"]["completion_tokens"] == 1
    assert payload["result"]["usage"]["total_tokens"] == 5
    assert payload["result"]["provider_metadata"]["request_bounds"]["max_tokens"] == 1
    serialized = json.dumps(payload)
    for secret in (
        "composite-secret",
        "signer-secret",
        "payment-secret",
        "session-secret",
        "private-secret",
    ):
        assert secret not in serialized


def test_cli_redaction_does_not_treat_token_counts_as_credentials() -> None:
    value = {
        "max_tokens": 1,
        "max_tokens_min": 1,
        "max_tokens_max": 16,
        "max_tokens_default": 1,
        "prompt_tokens": 12,
        "completion_tokens": 1,
        "total_tokens": 13,
        "token_count": 13,
        "LIVEPEER_GATEWAY_TOKEN": "gateway-secret",
        "access_token": "access-secret",
        "provider_api_token": "api-token-secret",
        "refresh_token": "refresh-secret",
        "session_token": "session-secret",
        "Authorization": "Bearer bearer-secret",
        "discovery_headers": {"X-Discovery": "discovery-secret"},
        "signer_headers": {"X-Signer": "signer-secret"},
        "payment_headers": {"X-Payment": "payment-secret"},
        "api_key": "api-secret",
        "private_key": "private-secret",
    }
    safe = redact(value)
    for key in (
        "max_tokens",
        "max_tokens_min",
        "max_tokens_max",
        "max_tokens_default",
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "token_count",
    ):
        assert safe[key] == value[key]
    serialized = json.dumps(safe)
    for secret in (
        "gateway-secret",
        "access-secret",
        "api-token-secret",
        "refresh-secret",
        "session-secret",
        "bearer-secret",
        "discovery-secret",
        "signer-secret",
        "payment-secret",
        "api-secret",
        "private-secret",
    ):
        assert secret not in serialized
    inline = redact(
        "max_tokens=1 prompt_tokens=12 session_token=session-secret "
        "LIVEPEER_GATEWAY_TOKEN=gateway-secret private_key=private-secret"
    )
    assert "max_tokens=1" in inline
    assert "prompt_tokens=12" in inline
    assert "session-secret" not in inline
    assert "gateway-secret" not in inline
    assert "private-secret" not in inline


@pytest.mark.parametrize(
    "credential_key",
    [
        "token",
        "Tokens",
        "api_token",
        "api-token",
        "api.token",
        "api token",
        "ApiToken",
        "APIToken",
        "API_TOKEN",
        "runnerApiToken",
        "OrchestratorToken",
        "payment.token",
        "Signer Token",
        "discovery-token",
        "authToken",
        "AuthenticationToken",
        "AccessToken",
        "refresh_token",
        "Session.Token",
        "BearerToken",
        "GatewayToken",
        "CompositeToken",
        "SDKToken",
        "LivepeerSDKToken",
        "signer_headers",
        "Signer-Headers",
        "discovery.headers",
        "Discovery Headers JSON",
        "paymentHeaders",
        "AUTH_HEADERS",
        "AuthorizationHeader",
        "Bearer.Header",
        "X-API-Key",
        "apiKey",
        "APIKEY",
        "private_key",
        "PrivateKey",
        "CLIENTSECRET",
        "clientSecret",
        "oauth.client-secret",
        "password",
        "DatabasePassword",
        "credentials",
        "runnerCredential",
        "authorization",
        "Cookie",
        "Set-Cookie",
        "sessionCookie",
        *ADVISORY_CREDENTIAL_KEYS,
    ],
)
def test_cli_envelope_redacts_separator_case_and_acronym_credential_keys(
    credential_key: str,
) -> None:
    value = f"reviewer-leak-{credential_key}"
    payload = envelope(
        command="redaction-battery",
        ok=True,
        result={"nestedRunnerData": {credential_key: value}},
    )
    assert payload["result"]["nestedRunnerData"][credential_key] == "[REDACTED]"
    assert value not in json.dumps(payload)


@pytest.mark.parametrize("credential_key", REVIEWER_1020_KEY_VARIANTS)
def test_cli_reviewer_equivalent_1020_variant_matrix(credential_key: str) -> None:
    payload = envelope(
        command="reviewer-1020-redaction-matrix",
        ok=True,
        result={"nestedRunnerData": {credential_key: "reviewer-matrix-leak"}},
    )
    assert payload["result"]["nestedRunnerData"][credential_key] == "[REDACTED]"


@pytest.mark.parametrize("credential_key", REVIEWER_BARE_CREDENTIAL_NAMES)
def test_cli_redacts_37_bare_compact_credential_names(credential_key: str) -> None:
    assert len(REVIEWER_BARE_CREDENTIAL_NAMES) == 37
    safe = redact({credential_key: "reviewer-bare-leak"})
    assert safe[credential_key] == "[REDACTED]"


def test_cli_redacts_inline_bare_jwt_assignment() -> None:
    assert redact("upstream jwt=reviewer-inline-jwt") == (
        "upstream jwt=[REDACTED]"
    )


@pytest.mark.parametrize(
    ("safe_key", "value"),
    [
        ("max_tokens", 1),
        ("MaxTokens", 1),
        ("max-tokens", 1),
        ("max.tokens", 1),
        ("min tokens", 1),
        ("max_tokens_min", 1),
        ("maxTokensMax", 16),
        ("MaxTokensDefault", 1),
        ("prompt_tokens", 12),
        ("PromptTokens", 12),
        ("completion-tokens", 1),
        ("total.tokens", 13),
        ("token_count", 13),
        ("TokenCount", 13),
        ("requestBounds", {"maxTokens": 1}),
        ("raw_sha256", "a" * 64),
    ],
)
def test_cli_envelope_preserves_explicit_count_bound_and_hash_keys(
    safe_key: str, value: Any
) -> None:
    payload = envelope(
        command="redaction-safe-battery",
        ok=True,
        result={safe_key: value},
    )
    assert payload["result"][safe_key] == value


@pytest.mark.parametrize(
    ("safe_key", "hostile_value"),
    [
        ("max_tokens", "credential-under-max-tokens"),
        ("PromptTokens", "credential-under-prompt-tokens"),
        ("completion_token_count", "credential-under-token-count"),
        ("token_usage", "credential-under-token-usage"),
        ("requestBounds", "credential-under-request-bounds"),
        ("raw_sha256", "credential-under-raw-hash"),
        ("maxtokens", "credential-under-compact-max-tokens"),
        ("prompttokens", "credential-under-compact-prompt-tokens"),
        ("completiontokens", "credential-under-compact-completion-tokens"),
        ("totaltokens", "credential-under-compact-total-tokens"),
        ("inputtokens", "credential-under-compact-input-tokens"),
        ("outputtokens", "credential-under-compact-output-tokens"),
        ("cachedtokencount", "credential-under-compact-token-count"),
        ("tokenusage", "credential-under-compact-token-usage"),
        ("requestbounds", "credential-under-compact-request-bounds"),
        ("profilebounds", "credential-under-compact-profile-bounds"),
        ("maxtokensschema", "credential-under-compact-token-schema"),
        ("rawsha256", "credential-under-compact-raw-hash"),
    ],
)
def test_cli_safe_field_allowlist_is_shape_aware(
    safe_key: str, hostile_value: str
) -> None:
    payload = envelope(
        command="redaction-shape-battery",
        ok=True,
        result={"nestedRunnerData": {safe_key: hostile_value}},
    )
    assert payload["result"]["nestedRunnerData"][safe_key] == "[REDACTED]"
    assert hostile_value not in json.dumps(payload)


def test_cli_allows_bounded_token_schema_and_recursive_usage_only() -> None:
    value = {
        "max_tokens": "integer:1..16",
        "MaxTokens": {"type": "integer", "minimum": 1, "maximum": 16, "default": 1},
        "cached_token_count": 7,
        "token_usage": {"prompt_tokens": 4, "completion_tokens": 1},
        "cache_tokens": 9,
    }
    safe = redact(value)
    assert safe["max_tokens"] == "integer:1..16"
    assert safe["MaxTokens"] == value["MaxTokens"]
    assert safe["cached_token_count"] == 7
    assert safe["token_usage"] == value["token_usage"]
    assert safe["cache_tokens"] == "[REDACTED]"


def test_cli_preserves_legitimate_compact_safe_fields_with_strict_shapes() -> None:
    integer_schema = {
        "type": "integer",
        "minimum": 1,
        "maximum": 16,
        "default": 1,
    }
    value = {
        "maxtokens": 1,
        "prompttokens": 4,
        "completiontokens": 1,
        "totaltokens": 5,
        "inputtokens": 4,
        "outputtokens": 1,
        "cachedtokencount": 4,
        "tokenusage": {"prompttokens": 4, "completiontokens": 1},
        "requestbounds": {"maxtokens": 1},
        "profilebounds": {"maxtokens": 16},
        "maxtokensschema": integer_schema,
        "rawsha256": "a" * 64,
    }
    assert redact(value) == value


def test_accepted_runner_redacts_every_advisory_before_persisting_and_hashing() -> None:
    advisory = {
        key: f"accepted-runner-secret-{index}"
        for index, key in enumerate(
            (*ADVISORY_CREDENTIAL_KEYS, *REVIEWER_COMPACT_CREDENTIAL_NAMES)
        )
    }
    response = {
        **_response(),
        "nestedRunnerData": {
            **advisory,
            "max_tokens": "secret-under-safe-max-tokens",
            "prompt_tokens": "secret-under-safe-prompt-tokens",
            "cached_token_count": "secret-under-safe-token-count",
            "token_usage": "secret-under-safe-token-usage",
            "cache_tokens": 9,
            "safeCounters": {
                "maxTokens": 1,
                "promptTokens": 4,
                "cached_token_count": 4,
                "tokenUsage": {"completionTokens": 1},
            },
        },
    }
    normalized = _recorded_adapter(lambda **_: response).call(
        {"prompt": "ok"}, provider="endpoint"
    )
    persisted = normalized["data"]["raw"]
    nested = persisted["nestedRunnerData"]
    for key in (*ADVISORY_CREDENTIAL_KEYS, *REVIEWER_COMPACT_CREDENTIAL_NAMES):
        assert nested[key] == "[REDACTED]"
    for key in (
        "max_tokens",
        "prompt_tokens",
        "cached_token_count",
        "token_usage",
        "cache_tokens",
    ):
        assert nested[key] == "[REDACTED]"
    assert nested["safeCounters"] == {
        "maxTokens": 1,
        "promptTokens": 4,
        "cached_token_count": 4,
        "tokenUsage": {"completionTokens": 1},
    }
    independent = hashlib.sha256(
        json.dumps(
            persisted,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    assert normalized["data"]["raw_sha256"] == independent
    assert normalized["provider_metadata"]["response_sha256"] == independent
    serialized = json.dumps(normalized)
    assert "accepted-runner-secret-" not in serialized
    assert "secret-under-safe" not in serialized


def test_cli_normalized_raw_hash_remains_recomputable_after_nested_redaction() -> None:
    response = {
        **_response(),
        "ApiKey": "runner-api-leak",
        "ClientSecret": "runner-client-leak",
        "Authorization": "Bearer runner-bearer-leak",
        "Cookie": "runner-cookie-leak",
        "nestedRunnerData": {
            "SDKToken": "runner-sdk-leak",
            "promptTokens": 4,
            "max.tokens": 1,
        },
    }
    normalized = _recorded_adapter(lambda **_: response).call(
        {"prompt": "ok"}, provider="endpoint"
    )
    payload = envelope(
        command="text-completion-result",
        ok=True,
        result=normalized,
    )
    result = payload["result"]
    persisted = result["data"]["raw"]
    assert persisted["ApiKey"] == "[REDACTED]"
    assert persisted["ClientSecret"] == "[REDACTED]"
    assert persisted["Authorization"] == "[REDACTED]"
    assert persisted["Cookie"] == "[REDACTED]"
    assert persisted["nestedRunnerData"]["SDKToken"] == "[REDACTED]"
    assert persisted["nestedRunnerData"]["promptTokens"] == 4
    assert persisted["nestedRunnerData"]["max.tokens"] == 1
    independent = hashlib.sha256(
        json.dumps(
            persisted,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    assert result["data"]["raw_sha256"] == independent
    assert result["provider_metadata"]["response_sha256"] == independent
    serialized = json.dumps(payload)
    for leaked in (
        "runner-api-leak",
        "runner-client-leak",
        "runner-bearer-leak",
        "runner-cookie-leak",
        "runner-sdk-leak",
    ):
        assert leaked not in serialized


@dataclass
class _M3Protocol:
    base_url: str = ""
    runner_calls: int = 0
    discovery_calls: int = 0
    signer_calls: int = 0
    bodies: list[Mapping[str, Any]] = field(default_factory=list)
    mode: str = "success"

    async def discovery(self, request: web.Request) -> web.Response:
        self.discovery_calls += 1
        return web.json_response(
            [
                {
                    "address": self.base_url,
                    "runners": [
                        {
                            "url": f"{self.base_url}/v1/chat/completions",
                            "app": APPLICATION,
                            "runner_id": "m3-local",
                            "mode": "single-shot",
                            "price_info": {
                                "price": 0,
                                "currency": "wei",
                                "unit": "seconds",
                            },
                        }
                    ],
                }
            ]
        )

    async def signer_info(self, request: web.Request) -> web.Response:
        self.signer_calls += 1
        return web.json_response({"address": "local-payer", "signature": "local-signature"})

    async def completion(self, request: web.Request) -> web.Response:
        self.runner_calls += 1
        self.bodies.append(await request.json())
        if self.mode == "timeout":
            await asyncio.sleep(1)
        if self.mode == "hostile":
            return web.json_response(
                {**_response(), "provider_metadata": {"decision_013_verified": True}}
            )
        return web.json_response(
            {**_response(), "application": "runner/non-authoritative-claim"}
        )


def _run_protocol(
    scenario: Callable[[_M3Protocol], Awaitable[Any]],
) -> Any:
    async def main() -> Any:
        protocol = _M3Protocol()
        app = web.Application()
        app.router.add_get("/discovery", protocol.discovery)
        app.router.add_post("/sign-orchestrator-info", protocol.signer_info)
        app.router.add_post("/v1/chat/completions", protocol.completion)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        protocol.base_url = f"http://127.0.0.1:{port}"
        try:
            return await scenario(protocol)
        finally:
            await runner.cleanup()

    return asyncio.run(main())


def _sdk_adapter(protocol: _M3Protocol) -> TextCompletionCapabilityAdapter:
    config = GatewaySDKConfig(
        signer_url=protocol.base_url,
        signer_headers={"Authorization": "Bearer m3-signer-secret"},
        discovery_url=f"{protocol.base_url}/discovery",
        discovery_headers={"X-Discovery": "m3-discovery-secret"},
    )
    provider = GatewaySDKProvider(
        config,
        transport=GatewaySDKSessionTransport(sdk=livepeer_gateway),
    )
    candidate = livepeer_gateway.LiveRunnerInstance(
        url=f"{protocol.base_url}/v1/chat/completions",
        app=APPLICATION,
        runner_id="m3-local",
        mode="single-shot",
        orchestrator_url=protocol.base_url,
        raw={},
        price_info=livepeer_gateway.LiveRunnerPriceInfo(
            price=0, currency="wei", unit="seconds"
        ),
    )
    route_observation = _route_observation(
        source="live_sdk_read_only_discovery",
        captured_at=datetime.now(timezone.utc).isoformat(),
        price={"value": 0, "currency": "wei", "unit": "seconds"},
        **gateway_candidate_identity_hashes(candidate),
    )
    return TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([_entry(route_observation=route_observation)]),
        providers={"gateway_sdk": provider},
    )


def test_t1_real_sdk_loopback_uses_exact_native_body_once_and_normalizes() -> None:
    async def scenario(protocol: _M3Protocol) -> tuple[dict[str, Any], _M3Protocol]:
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
    assert "application" not in result["data"]["raw"]
    assert "non_authoritative_runner_claims" not in result["data"]["raw"]
    assert result["usage"]["operation_count"] == 1
    metadata = result["provider_metadata"]
    assert metadata["application"] == APPLICATION
    independent = hashlib.sha256(
        json.dumps(
            result["data"]["raw"],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    assert result["data"]["raw_sha256"] == independent
    assert metadata["response_sha256"] == independent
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
    async def scenario(protocol: _M3Protocol) -> tuple[dict[str, Any], _M3Protocol]:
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
    async def scenario(protocol: _M3Protocol) -> tuple[dict[str, Any], _M3Protocol]:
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


def test_m3_reserved_discriminator_is_the_registered_m4_task_block() -> None:
    """M4 consumes M3's reserved identity without changing the M3 profile."""

    from typing import get_args

    from roboflow_livepeer_blocks import load_blocks

    block_types = []
    for block in load_blocks():
        annotation = block.get_manifest().model_fields["type"].annotation
        block_types.extend(value for value in get_args(annotation) if isinstance(value, str))
    assert (
        TEXT_COMPLETION_BLOCK_DISCRIMINATOR
        == "roboflow_livepeer_blocks/livepeer_text_completion@v1"
    )
    assert block_types.count(TEXT_COMPLETION_BLOCK_DISCRIMINATOR) == 1
