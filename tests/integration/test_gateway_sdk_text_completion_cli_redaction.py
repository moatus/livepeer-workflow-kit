"""Gateway SDK text.completion CLI and redaction contracts."""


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


def test_cli_capabilities_and_search_keep_completion_bounds_visible_offline(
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


def test_cli_reviewer_equivalent_credential_key_variant_matrix() -> None:
    for credential_key in REVIEWER_1020_KEY_VARIANTS:
        payload = envelope(
            command="reviewer-redaction-matrix",
            ok=True,
            result={"nestedRunnerData": {credential_key: "reviewer-matrix-leak"}},
        )
        assert (
            payload["result"]["nestedRunnerData"][credential_key] == "[REDACTED]"
        ), credential_key


def test_cli_redacts_bare_compact_credential_names() -> None:
    assert len(REVIEWER_BARE_CREDENTIAL_NAMES) == 37
    for credential_key in REVIEWER_BARE_CREDENTIAL_NAMES:
        safe = redact({credential_key: "reviewer-bare-leak"})
        assert safe[credential_key] == "[REDACTED]", credential_key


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
    assert "raw" not in normalized["data"]
    assert "model" not in normalized["data"]
    assert "raw_sha256" not in normalized["data"]
    assert len(normalized["provider_metadata"]["response_sha256"]) == 64
    serialized = json.dumps(normalized)
    assert "accepted-runner-secret-" not in serialized
    assert "secret-under-safe" not in serialized


def test_cli_normalized_result_keeps_safe_digest_after_nested_redaction() -> None:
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
    assert "raw" not in result["data"]
    assert "model" not in result["data"]
    assert "raw_sha256" not in result["data"]
    assert len(result["provider_metadata"]["response_sha256"]) == 64
    serialized = json.dumps(payload)
    for leaked in (
        "runner-api-leak",
        "runner-client-leak",
        "runner-bearer-leak",
        "runner-cookie-leak",
        "runner-sdk-leak",
    ):
        assert leaked not in serialized
