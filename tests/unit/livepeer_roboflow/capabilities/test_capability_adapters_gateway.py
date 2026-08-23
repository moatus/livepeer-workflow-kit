"""Capability adapter endpoint, Gateway SDK, and envelope tests."""


from __future__ import annotations

import json
from typing import Any, Dict

import pytest

from livepeer_roboflow.capabilities import (
    CapabilityProviderError,
    CapabilityInvocation,
    CapabilityManifestEntry,
    CapabilityRegistry,
    EndpointProvider,
    ExistingClientEndpointTransport,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    HandlerEndpointTransport,
    LivepeerCapabilityClient,
    build_capability_registry,
    normalize_capability_result,
)
from livepeer_roboflow.schemas.capability import CapabilityResult
from roboflow_livepeer_blocks.providers import (
    CapabilityCatalog,
    LivepeerModulesProvider,
    run_capability_adapter,
)
from roboflow_livepeer_blocks.task_blocks import (
    LivepeerScreenUnderstandingV1,
    LivepeerStreamTranscriptionV1,
)
from roboflow_livepeer_blocks.block import LivepeerAudioTranscribeV1
from tests.support.capability_adapters import (
    ENVELOPE_FIELDS,
    GATEWAY_BUDGET_OPTIONS,
    RECORDED_LOC_FIXTURE,
    REPO_ROOT,
    _FakeGateway,
    _configured_registry,
    _endpoint_client,
    _gateway_client,
    _loc_catalog,
)


@pytest.mark.parametrize(
    ("method", "offering"),
    [
        ("transcribe", "meeting-batch"),
        ("stream_transcription", "meeting-stream"),
        ("analyze_image", "vision-general"),
        ("detect_objects", "rf-detr"),
        ("run_session", "native-session"),
    ],
)
def test_all_endpoint_adapters_return_exact_product_envelope(method, offering):
    registry = _configured_registry()
    client = _endpoint_client(registry)

    payload = (
        {"image_path": "fixture.jpg"}
        if method == "analyze_image"
        else {"fixture": method}
    )
    result = getattr(client, method)(payload, offering=offering)

    assert set(result) == ENVELOPE_FIELDS
    assert result["provider"] == "endpoint"
    assert result["status"] == "completed"
    assert result["data"]["operation"]
    assert result["events"]
    assert result["artifacts"]
    assert result["usage"] == {
        "work_units": 1,
        "billed_value_wei": "25",
        "budget": {"max_total_units": 1},
    }
    assert result["session"]["session_id"] == "session-test"


class _ExistingTranscriptionClient:
    api_key = "endpoint-secret"

    def __init__(self) -> None:
        self.calls = []

    def transcribe_audio_file(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "text": "hello",
            "actual_units": 1,
            "raw_responses": {
                "open_job": {
                    "headers": {
                        "X-API-Key": self.api_key,
                        "Livepeer-Payment": "payment-secret",
                    }
                }
            },
        }


def test_existing_client_endpoint_transport_is_a_production_usable_seam():
    registry = _configured_registry()
    existing_client = _ExistingTranscriptionClient()
    provider = EndpointProvider(
        ExistingClientEndpointTransport({"transcribe": existing_client})
    )
    client = LivepeerCapabilityClient(
        registry=registry,
        providers={"endpoint": provider},
    )

    result = client.transcribe(
        {"audio_path": "fixture.wav", "chunk_size_seconds": 10},
        offering="meeting-batch",
    )

    assert result["status"] == "completed"
    assert result["data"]["text"] == "hello"
    assert existing_client.calls == [
        {
            "audio_path": "fixture.wav",
            "chunk_size_seconds": 10,
            "capability": "openai:audio-transcriptions",
            "offering": "meeting-batch",
        }
    ]
    serialized = json.dumps(result)
    assert "endpoint-secret" not in serialized
    assert "payment-secret" not in serialized


def test_normalization_recursively_redacts_every_envelope_payload_section():
    secret = "recursive-secret-value"
    invocation = CapabilityInvocation(
        task="vision",
        operation="analyze_image",
        capability="openai:vision",
        offering="vision-general",
    )
    entry = _configured_registry().require(
        task="vision",
        offering="vision-general",
    )
    raw = {
        "status": "success",
        "data": {"nested": {"access_token": secret}},
        "events": [{"authorization": f"Bearer {secret}"}],
        "artifacts": [{"metadata": {"api_key": secret}}],
        "usage": {"payment_envelope": secret, "token_count": 5},
        "provider_metadata": {"signer_headers": {"Authorization": f"Bearer {secret}"}},
        "session": {"refresh_token": secret},
    }

    result = normalize_capability_result(
        raw,
        invocation=invocation,
        provider="gateway_sdk",
        entry=entry,
        secret_values=(secret,),
    )

    assert secret not in json.dumps(result)
    assert result["data"]["nested"]["access_token"] == "[REDACTED]"
    assert result["events"][0]["authorization"] == "[REDACTED]"
    assert result["artifacts"][0]["metadata"]["api_key"] == "[REDACTED]"
    assert result["usage"]["payment_envelope"] == "[REDACTED]"
    assert result["usage"]["token_count"] == 5
    assert result["provider_metadata"]["signer_headers"] == "[REDACTED]"
    assert result["session"]["refresh_token"] == "[REDACTED]"


def test_endpoint_metadata_extensions_survive_but_registry_fields_win() -> None:
    invocation = CapabilityInvocation(
        task="vision",
        operation="analyze_image",
        capability="openai:vision",
        offering="vision-general",
    )
    entry = _configured_registry().require(
        task="vision",
        offering="vision-general",
    )
    result = normalize_capability_result(
        {
            "status": "success",
            "data": {"caption": "endpoint payload"},
            "provider_metadata": {
                "transport_test": True,
                "sources": ["forged-source"],
                "transports": ["forged-transport"],
                "runner_app": "forged/app",
            },
            "session": {"session_id": "endpoint-session"},
        },
        invocation=invocation,
        provider="endpoint",
        entry=entry,
    )

    assert result["data"] == {"caption": "endpoint payload"}
    assert result["provider_metadata"]["transport_test"] is True
    assert result["provider_metadata"]["sources"] == list(entry.sources)
    assert result["provider_metadata"]["transports"] == list(entry.transports)
    assert result["provider_metadata"]["runner_app"] == entry.runner_app
    assert result["session"] == {"session_id": "endpoint-session"}


def test_capability_result_schema_requires_exact_ten_field_envelope():
    schema = CapabilityResult.model_json_schema()
    assert set(schema["required"]) == ENVELOPE_FIELDS
    assert set(schema["properties"]) == ENVELOPE_FIELDS


def test_gateway_config_from_env_uses_explicit_non_secret_contract():
    config = GatewaySDKConfig.from_env(
        {
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.test",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                '{"Authorization":"Bearer secret-test-token"}'
            ),
            "LIVEPEER_GATEWAY_DISCOVERY_URL": "https://discovery.test",
            "LIVEPEER_GATEWAY_ORCHESTRATORS": (
                "https://orch-a.test, https://orch-b.test"
            ),
        }
    )

    assert config.signer_url == "https://signer.test"
    assert config.signer_headers["Authorization"].startswith("Bearer ")
    assert config.orchestrators == (
        "https://orch-a.test",
        "https://orch-b.test",
    )


def test_public_workflow_dependencies_are_in_default_install():
    project = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert '"inference==1.2.11",' in project
    assert '"livepeer-gateway>=1.0,<2",' in project
    assert '"python-dotenv~=1.2.2",' in project
    assert "livepeer-gateway-client" not in project


@pytest.mark.parametrize(
    "environ,credential_name",
    [
        ({}, "LIVEPEER_GATEWAY_SIGNER_URL"),
        (
            {"LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.test"},
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        ),
    ],
)
def test_gateway_config_fails_fast_with_exact_missing_credential(
    environ,
    credential_name,
):
    with pytest.raises(CapabilityProviderError, match=credential_name):
        GatewaySDKConfig.from_env(environ)


def test_gateway_transport_redacts_secrets_embedded_in_exception_text():
    registry = _configured_registry()
    gateway = _FakeGateway()
    secret = "secret-test-token"

    gateway.selector_error = RuntimeError(
        f"Authorization: Bearer {secret}; api_key={secret}; raw={secret}"
    )

    provider = GatewaySDKProvider(
        GatewaySDKConfig(
            signer_url="https://signer.test",
            signer_headers={"Authorization": f"Bearer {secret}"},
        ),
        transport=GatewaySDKSessionTransport(sdk=gateway),
    )
    client = LivepeerCapabilityClient(
        registry=registry,
        providers={"gateway_sdk": provider},
    )

    result = client.detect_objects(
        {"image_path": "fixture.png"},
        provider="gateway_sdk",
        offering="rf-detr",
        options=GATEWAY_BUDGET_OPTIONS,
    )

    assert result["status"] == "failed"
    assert secret not in json.dumps(result)
    assert result["data"]["code"] == "discovery_unavailable"


def test_gateway_reserve_options_cannot_override_provider_owned_credentials():
    registry = _configured_registry()
    gateway = _FakeGateway()
    client = _gateway_client(registry, gateway)

    result = client.transcribe(
        {"audio_path": "fixture.wav"},
        provider="gateway_sdk",
        offering="meeting-batch",
        options={
            "reserve": {
                "signer_headers": {"Authorization": "Bearer attacker-value"}
            }
        },
    )

    assert result["status"] == "failed"
    assert gateway.selector_calls == []
    assert "provider-owned configuration" in result["data"]["error"]
    assert "attacker-value" not in json.dumps(result)


@pytest.mark.parametrize(
    ("options", "protected_path"),
    [
        (
            {"nested": {"items": [{"discovery-headers": {"X": "attacker"}}]}},
            "options.nested.items[0].discovery-headers",
        ),
        (
            {"auth-list": [{"signer-url": "https://attacker"}]},
            "options.auth-list[0].signer-url",
        ),
    ],
)
def test_gateway_invocation_rejects_nested_list_and_hyphenated_provider_options(
    options,
    protected_path,
):
    registry = _configured_registry()
    gateway = _FakeGateway()
    client = _gateway_client(registry, gateway)

    result = client.transcribe(
        {"audio_path": "fixture.wav"},
        provider="gateway_sdk",
        offering="meeting-batch",
        options=options,
    )

    assert result["status"] == "failed"
    assert gateway.selector_calls == []
    assert protected_path in result["data"]["error"]
    assert "attacker" not in json.dumps(result)
