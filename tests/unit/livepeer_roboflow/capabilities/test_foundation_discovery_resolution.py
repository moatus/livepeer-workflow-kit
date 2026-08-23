"""Foundation discovery resolve and static-configuration tests."""


from __future__ import annotations

import json
from typing import Any, Dict
from urllib.parse import urlsplit

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    FOUNDATION_RESOLVE_SCHEMA_VERSION,
    FOUNDATION_SEARCH_SCHEMA_VERSION,
    OPEN_CLEARINGHOUSE_API_KEY_ENV,
    OPEN_CLEARINGHOUSE_URL_ENV,
    FoundationDiscoveryClient,
    FoundationDiscoveryFeeds,
    FoundationDiscoveryInvalidResponse,
    FoundationDiscoveryUnavailable,
    FoundationResolveResponse,
    FoundationSearchResponse,
    registry_from_foundation,
    registry_from_foundation_discovery_feeds,
)
from tests.support.foundation_discovery import (
    _HTTPClient,
    _Response,
    _foundation_feeds,
    _payload,
    _resolve_payload,
)


def test_foundation_resolve_normalizes_endpoint_configuration_without_secrets() -> None:
    http = _HTTPClient(_Response(_resolve_payload()))
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example",
        timeout_seconds=3,
        client=http,
    )

    result = client.resolve(
        api_profile_id="openai.audio-transcriptions.multipart@1",
        offering_id="whisper-large-v3",
        access_path="endpoint",
        constraints={"maxDurationSeconds": 30},
    )

    assert result.execution_configuration() == {
        "base_url": "https://loc.cloudspe.com",
        "base_url_env": OPEN_CLEARINGHOUSE_URL_ENV,
        "credential_env": OPEN_CLEARINGHOUSE_API_KEY_ENV,
    }
    assert http.calls == [
        {
            "method": "POST",
            "url": "https://discover.livepeer.example/v1/resolve",
            "json": {
                "apiProfileId": "openai.audio-transcriptions.multipart@1",
                "offeringId": "whisper-large-v3",
                "accessPath": "endpoint",
                "constraints": {"maxDurationSeconds": 30},
            },
            "headers": {
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            "timeout": 3.0,
        }
    ]
    assert "secret" not in json.dumps(result.execution_configuration()).lower()


def test_foundation_resolve_rejects_selection_mismatch_and_credential_values() -> None:
    mismatched = _resolve_payload()
    mismatched["offering"]["offeringId"] = "other"
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example",
        client=_HTTPClient(_Response(mismatched)),
    )
    with pytest.raises(FoundationDiscoveryInvalidResponse, match="does not match"):
        client.resolve(
            api_profile_id="openai.audio-transcriptions.multipart@1",
            offering_id="whisper-large-v3",
            access_path="endpoint",
        )

    unsafe = _resolve_payload()
    unsafe["access"]["configuration"]["credentialEnv"] = "Bearer real-secret"
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example",
        client=_HTTPClient(_Response(unsafe)),
    )
    with pytest.raises(FoundationDiscoveryInvalidResponse, match="environment variable"):
        client.resolve(
            api_profile_id="openai.audio-transcriptions.multipart@1",
            offering_id="whisper-large-v3",
            access_path="endpoint",
        )


def test_foundation_client_rejects_unknown_fields_and_schema_versions() -> None:
    extra = _payload()
    extra["surprise"] = True
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example",
        client=_HTTPClient(_Response(extra)),
    )
    with pytest.raises(FoundationDiscoveryInvalidResponse):
        client.search()

    wrong_version = _payload()
    wrong_version["schemaVersion"] = "livepeer.discovery.search.v999"
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example",
        client=_HTTPClient(_Response(wrong_version)),
    )
    with pytest.raises(FoundationDiscoveryInvalidResponse):
        client.search()


def test_foundation_configuration_rejects_credential_urls_and_unbounded_timeout() -> None:
    with pytest.raises(ValueError, match="must not contain credentials"):
        FoundationDiscoveryClient(base_url="https://user:secret@discover.example")
    with pytest.raises(ValueError, match="at most 30"):
        FoundationDiscoveryClient(
            base_url="https://discover.example",
            timeout_seconds=31,
        )


def test_registry_preserves_profiles_access_paths_freshness_and_provenance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import livepeer_roboflow.capabilities.gateway_sdk as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "gateway_sdk_configured",
        lambda *args, **kwargs: False,
    )
    response = FoundationSearchResponse.model_validate(_payload())
    registry = registry_from_foundation(
        response,
        base_url="https://discover.livepeer.example",
        environ={
            "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY": "endpoint-secret",
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.example",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                '{"Authorization":"Bearer signer-secret"}'
            ),
        },
    )
    entry = registry.entries[0]
    serialized = json.dumps(registry.to_manifest())

    assert entry.api_profile_id == "openai.audio-transcriptions.multipart@1"
    assert entry.providers == ("endpoint", "gateway_sdk")
    assert entry.provider_availability == {
        "endpoint": True,
        "gateway_sdk": False,
    }
    assert entry.availability == {
        "status": "recently_observed",
        "observed_at": "2026-07-19T12:30:00Z",
        "source": "open_clearinghouse",
    }
    assert entry.guide["url"] == (
        "https://discover.livepeer.example/v1/guides/file-transcription"
    )
    assert registry.discovery["catalog"]["updatedAt"] == "2026-07-19T12:00:00Z"
    assert "endpoint-secret" not in serialized
    assert "signer-secret" not in serialized
    endpoint = next(
        item for item in entry.access_paths if item["type"] == "endpoint"
    )
    assert endpoint["configuration"] == {
        "base_url": "",
        "base_url_env": OPEN_CLEARINGHOUSE_URL_ENV,
        "required_envs": [OPEN_CLEARINGHOUSE_API_KEY_ENV],
    }


def test_legacy_foundation_endpoint_env_does_not_claim_execution_ready() -> None:
    response = FoundationSearchResponse.model_validate(_payload())
    registry = registry_from_foundation(
        response,
        base_url="https://discover.livepeer.example",
        environ={"LIVEPEER_API_KEY": "catalog-only-alias"},
    )

    assert registry.entries[0].provider_availability["endpoint"] is False


def test_registry_keeps_multiple_api_profiles_for_one_network_offering() -> None:
    payload = _payload()
    second = json.loads(json.dumps(payload["results"][0]))
    second["name"] = "Streaming transcription — Whisper Large v3"
    second["interface"]["apiProfileId"] = (
        "livepeer.audio-transcriptions.websocket@1"
    )
    second["interface"]["transport"] = "websocket"
    second["interface"]["sessionType"] = "streaming"
    second["networkBinding"]["apiProfileId"] = (
        "livepeer.audio-transcriptions.websocket@1"
    )
    second["offering"]["apiProfileIds"].append(
        "livepeer.audio-transcriptions.websocket@1"
    )
    second["offering"]["networkBindings"].append(second["networkBinding"])
    payload["results"].append(second)

    response = FoundationSearchResponse.model_validate(payload)
    registry = registry_from_foundation(
        response,
        base_url="https://discover.livepeer.example",
        environ={},
    )

    assert len(registry.entries) == 2
    assert {
        entry.api_profile_id for entry in registry.entries
    } == {
        "openai.audio-transcriptions.multipart@1",
        "livepeer.audio-transcriptions.websocket@1",
    }
