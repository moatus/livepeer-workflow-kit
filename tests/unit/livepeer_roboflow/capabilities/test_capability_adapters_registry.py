"""Capability registry, merge, and module-provider adapter tests."""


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


def test_loc_registry_preserves_every_offering_and_is_searchable():
    raw = _loc_catalog()
    expected = sum(len(item["offerings"]) for item in raw["items"])
    registry = CapabilityRegistry.from_loc(
        raw,
        endpoint_configured=True,
        gateway_configured=True,
    )

    assert len(registry.entries) == expected
    manifest = registry.to_manifest()
    assert manifest["schema_version"] == "livepeer.capability_manifest.v1"
    assert "gateway_sdk.application/offering" in (
        manifest["merge_policy"]["identity"][0]
    )
    assert "capability/offering/api_profile_id" in (
        manifest["merge_policy"]["identity"][1]
    )
    assert manifest["merge_policy"]["source_order"] == [
        "foundation",
        "orchestrator_discovery",
        "loc",
        "runners.toml",
        "local_manifest",
        "roboflow_blocks",
    ]
    assert manifest["source_counts"] == {"loc": expected}
    assert registry.require(task="transcribe", offering="meeting-batch")
    assert registry.require(task="stream-transcribe", transport="websocket")
    assert registry.require(task="vision", provider="endpoint")
    assert registry.require(task="detect", offering="rf-detr")
    assert registry.require(task="session", provider="gateway_sdk")
    assert registry.search(task="text-to-speech", offering="kokoro")


def test_recorded_real_loc_catalog_round_trips_all_16_offering_ids_and_types():
    raw_text = RECORDED_LOC_FIXTURE.read_text(encoding="utf-8")
    raw = json.loads(raw_text)
    expected_ids = {
        ("openai:audio-speech", "kokoro"),
        ("openai:audio-transcriptions", "whisper-large-v3"),
        ("openai:audio-transcriptions", "nemo-meeting"),
        ("openai:audio-transcriptions", "nemo-meeting-stream"),
        ("openai:vision", "florence-2-large"),
        ("openai:chat-completions", "vllm-qwen3.6-27b-default"),
        ("openai:chat-completions", "vllm-qwen3.6-27b-stream"),
        ("openai:chat-completions", "vllm-qwen3-coder-30b-default"),
        ("openai:chat-completions", "vllm-qwen3-coder-30b-stream"),
        ("video:transcode.abr", "default"),
        ("video:transcode.live", "gateway-ingest"),
        ("video:transcode.vod", "default"),
        ("openai:images-generations", "black-forest-labs/FLUX.1-dev"),
        ("openai:embeddings", "nomic-embed-text-v2-moe:latest"),
        ("openai:embeddings", "nomic-embed-text:latest"),
        ("openai:embeddings", "qwen3-embedding:latest"),
    }

    registry = CapabilityRegistry.from_loc(raw)
    observed_ids = {
        (entry.capability, entry.offering)
        for entry in registry.entries
    }
    manifest = registry.to_manifest()

    assert raw["fixture"]["offering_count"] == 16
    assert len(registry.entries) == 16
    assert observed_ids == expected_ids
    assert manifest["source_counts"] == {"loc": 16}
    assert registry.search(task="chat")
    assert registry.search(task="transcode")
    assert registry.search(task="generate-image")
    assert registry.search(task="embed")
    assert registry.search(task="text-to-speech")
    assert not any(entry.configured for entry in registry.entries)
    assert "authorization" not in raw_text.lower()
    assert "bearer " not in raw_text.lower()


def test_recorded_loc_provider_metadata_maps_all_16_gateway_runner_apps():
    raw = json.loads(RECORDED_LOC_FIXTURE.read_text(encoding="utf-8"))
    expected_providers = {
        (
            str(offering["id"]),
            str(offering["extra"]["provider"]),
        )
        for item in raw["items"]
        for offering in item["offerings"]
    }

    registry = CapabilityRegistry.from_loc(
        raw,
        endpoint_configured=True,
        gateway_configured=True,
    )

    gateway_entries = registry.search(provider="gateway_sdk")
    assert len(gateway_entries) == 16
    assert {
        (entry.offering, entry.runner_app)
        for entry in gateway_entries
    } == expected_providers
    assert all(
        entry.provider_availability == {
            "endpoint": True,
            "gateway_sdk": True,
        }
        for entry in gateway_entries
    )
    assert all(
        entry.metadata["runner_app_source"] == "extra.provider"
        for entry in gateway_entries
    )


def test_loc_provider_metadata_rejects_non_app_identifiers():
    raw = {
        "items": [
            {
                "name": "openai:vision",
                "offerings": [
                    {
                        "id": "unsafe",
                        "extra": {
                            "interaction_mode": "http-reqresp@v0",
                            "provider": "https://runner.invalid/app?token=secret",
                        },
                    }
                ],
            }
        ]
    }

    entry = CapabilityRegistry.from_loc(
        raw,
        endpoint_configured=True,
        gateway_configured=True,
    ).entries[0]

    assert entry.runner_app == ""
    assert entry.providers == ("endpoint",)
    assert entry.provider_availability == {"endpoint": True}


def test_qwen_embedding_offerings_are_not_misclassified_as_chat():
    raw = json.loads(RECORDED_LOC_FIXTURE.read_text(encoding="utf-8"))
    registry = CapabilityRegistry.from_loc(raw)

    entry = registry.search(offering="qwen3-embedding:latest")[0]

    assert "embed" in entry.tasks
    assert "chat" not in entry.tasks


def test_recorded_real_loc_catalog_merges_with_all_local_bindings_and_provenance():
    raw = json.loads(RECORDED_LOC_FIXTURE.read_text(encoding="utf-8"))
    registry = build_capability_registry(
        loc_catalog=raw,
        runners_path=REPO_ROOT / "runners.toml",
        environ={},
    )
    manifest = registry.to_manifest()

    assert len(registry.entries) >= 25
    assert manifest["source_counts"]["loc"] == 16
    assert manifest["source_counts"]["runners.toml"] == 4
    assert manifest["source_counts"]["local_manifest"] >= 4
    assert manifest["source_counts"]["roboflow_blocks"] == 8
    assert manifest["merge_policy"]["metadata_conflicts"] == "later_source_wins"
    assert all(entry.sources for entry in registry.entries)
    assert registry.search(task="content.generate.storyboard") == []
    audio = registry.search(
        task="transcribe",
        provider="gateway_sdk",
        offering="livepeer-realtime-transcription",
    )
    assert len(audio) == 1
    assert audio[0].runner_app == "livepeer-example/realtime-transcription"
    vllm = registry.search(offering="vllm-qwen3-coder-30b-sdk-canary")
    assert len(vllm) == 1
    assert vllm[0].metadata["interface_profile"]["verification"] == {
        "status": "verified",
        "verified": "2026-08-20",
    }
    rembg = registry.search(offering="rembg-bg-remove")[0]
    assert rembg.metadata["interface_profile"]["verification"] == {
        "status": "unverified"
    }
    assert rembg.capability == "image.background_removal"


def test_registry_merges_loc_with_all_runners_toml_bindings():
    raw = _loc_catalog()
    registry = build_capability_registry(
        loc_catalog=raw,
        runners_path=REPO_ROOT / "runners.toml",
        environ={},
    )

    loc_count = sum(len(item["offerings"]) for item in raw["items"])
    assert len(registry.entries) >= loc_count + 4
    assert {entry.sources for entry in registry.entries}
    assert registry.search(task="audio.transcribe.stream")
    assert registry.search(task="vision.screen_understanding")
    assert any("loc" in entry.sources for entry in registry.entries)
    assert any("runners.toml" in entry.sources for entry in registry.entries)
    assert all(
        "endpoint" not in entry.providers and "gateway_sdk" not in entry.providers
        for entry in registry.entries
        if entry.sources == ("runners.toml",)
    )


def test_runner_registry_uses_resolved_urls_only_as_legacy_local_metadata():
    registry = build_capability_registry(
        runners_path=REPO_ROOT / "runners.toml",
        environ={"FLORENCE2_RUNNER_URL": "http://127.0.0.1:18081"},
    )

    entry = registry.require(
        task="vision.screen_understanding",
    )
    assert entry.providers == ()
    assert entry.provider_availability == {}
    assert entry.endpoint == "http://127.0.0.1:18081"
    assert entry.metadata["binding_kind"] == "legacy_local_runner"
    assert entry.metadata["public_provider"] is False
    assert entry.metadata["health_url"] == "http://127.0.0.1:18081/healthz"
    assert all("florence2-runner:8080" not in feature for feature in entry.features)


def test_loc_offerings_remain_discoverable_but_unconfigured_without_credentials():
    registry = build_capability_registry(
        loc_catalog=_loc_catalog(),
        runners_path=REPO_ROOT / "runners.toml",
        environ={},
    )
    entry = registry.search(offering="meeting-batch")[0]

    assert entry.provider_availability == {
        "endpoint": False,
        "gateway_sdk": False,
    }
    assert entry.configured is False
    with pytest.raises(LookupError):
        registry.require(provider="endpoint", offering="meeting-batch")
    with pytest.raises(LookupError):
        registry.require(provider="gateway_sdk", offering="meeting-batch")
    assert "secret-test-token" not in json.dumps(registry.to_manifest())


def test_loc_provider_does_not_advertise_gateway_without_installable_sdk(
    monkeypatch: pytest.MonkeyPatch,
):
    import livepeer_roboflow.capabilities.gateway_sdk as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "gateway_sdk_configured",
        lambda *args, **kwargs: False,
    )
    registry = build_capability_registry(
        loc_catalog=_loc_catalog(),
        runners_path=REPO_ROOT / "runners.toml",
        environ={
            "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY": "endpoint-secret",
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.test",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                '{"Authorization":"Bearer gateway-secret"}'
            ),
        },
    )
    entry = registry.search(offering="meeting-batch")[0]
    serialized = json.dumps(registry.to_manifest())

    assert entry.provider_availability == {
        "endpoint": True,
        "gateway_sdk": False,
    }
    assert registry.require(provider="endpoint", offering="meeting-batch")
    with pytest.raises(LookupError):
        registry.require(provider="gateway_sdk", offering="meeting-batch")
    assert "endpoint-secret" not in serialized
    assert "gateway-secret" not in serialized


def test_merge_conflicts_are_audited_redacted_and_deterministic():
    left = CapabilityManifestEntry(
        capability="openai:vision",
        offering="shared",
        sources=("loc",),
        endpoint="https://loc.test",
        providers=("endpoint",),
        configured=True,
        provider_availability={"endpoint": True},
        metadata={
            "region": "us-east",
            "auth": {"header": "Bearer left-secret"},
        },
    )
    right = CapabilityManifestEntry(
        capability="openai:vision",
        offering="shared",
        sources=("runners.toml",),
        endpoint="http://runner.test",
        providers=("endpoint",),
        configured=True,
        provider_availability={"endpoint": True},
        metadata={
            "region": "local",
            "auth": {"header": "Bearer right-secret"},
        },
    )

    first = CapabilityRegistry((left, right)).to_manifest()
    second = CapabilityRegistry((left, right)).to_manifest()
    item = first["items"][0]

    assert first == second
    assert item["endpoint"] == "https://loc.test"
    assert item["metadata"]["region"] == "local"
    by_field = {conflict["field"]: conflict for conflict in item["conflicts"]}
    assert by_field["endpoint"]["policy"] == "first_non_empty"
    assert by_field["metadata.region"]["policy"] == "later_source_wins"
    auth_conflict = by_field["metadata.auth.header"]
    assert auth_conflict["redacted"] is True
    assert "existing_value" not in auth_conflict
    assert "incoming_value" not in auth_conflict
    serialized = json.dumps(first)
    assert "left-secret" not in serialized
    assert "right-secret" not in serialized


def test_merge_source_priority_is_canonical_when_input_order_is_reversed():
    loc = CapabilityManifestEntry(
        capability="openai:vision",
        offering="shared",
        sources=("loc",),
        endpoint="https://loc.test",
        metadata={"region": "loc"},
    )
    local = CapabilityManifestEntry(
        capability="openai:vision",
        offering="shared",
        sources=("runners.toml",),
        endpoint="http://runner.test",
        metadata={"region": "local"},
    )

    forward = CapabilityRegistry((loc, local)).to_manifest()
    reversed_order = CapabilityRegistry((local, loc)).to_manifest()

    assert forward == reversed_order
    assert forward["items"][0]["endpoint"] == "https://loc.test"
    assert forward["items"][0]["metadata"]["region"] == "local"


def test_livepeer_modules_choosers_are_catalog_driven_not_offering_name_driven():
    raw = _loc_catalog()
    provider = LivepeerModulesProvider(
        base_url="https://loc.invalid",
        api_key="not-used",
    )
    provider.discover = lambda: CapabilityCatalog(
        provider_name="test",
        raw=raw,
    )

    assert provider.choose_audio_transcription().offering == "meeting-batch"
    assert provider.choose_audio_transcription(streaming=True).offering == "meeting-stream"
    assert provider.choose_screen_vision().offering == "vision-general"


def test_livepeer_modules_registry_merges_catalog_and_local_manifest():
    raw = _loc_catalog()
    provider = LivepeerModulesProvider(
        base_url="https://loc.invalid",
        api_key="not-used",
    )
    provider.discover = lambda: CapabilityCatalog(
        provider_name="test",
        raw=raw,
    )

    registry = provider.capability_registry(
        runners_path=REPO_ROOT / "runners.toml",
        environ={},
    )

    assert registry.search(offering="kokoro", provider="endpoint")
    assert registry.search(task="audio.transcribe.stream")
