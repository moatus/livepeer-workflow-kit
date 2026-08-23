"""Offline contracts for the Phase-2 capability/provider layer."""

from __future__ import annotations

import json
from dataclasses import dataclass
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
from tests.support.paths import repo_root


REPO_ROOT = repo_root(__file__)
RECORDED_LOC_FIXTURE = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "loc-capabilities-2026-07-19.sanitized.json"
)
ENVELOPE_FIELDS = {
    "capability",
    "offering",
    "provider",
    "status",
    "data",
    "events",
    "artifacts",
    "usage",
    "provider_metadata",
    "session",
}
GATEWAY_BUDGET_OPTIONS = {
    "budget": {"max_price_wei": 10, "expected_units": 1, "max_total_units": 1}
}


def _offering(
    offering: str,
    *,
    mode: str,
    task: str,
    app: str,
    price: str = "1",
) -> Dict[str, Any]:
    return {
        "id": offering,
        "work_unit": "requests",
        "price_per_work_unit_wei": price,
        "extra": {
            "interaction_mode": mode,
            "task": task,
            "runner_app": app,
            "features": [task, "livepeer"],
        },
    }


def _loc_catalog() -> Dict[str, Any]:
    return {
        "items": [
            {
                "name": "openai:audio-transcriptions",
                "offerings": [
                    _offering(
                        "meeting-batch",
                        mode="http-multipart@v0",
                        task="transcription",
                        app="apps/audio",
                    ),
                    _offering(
                        "meeting-stream",
                        mode="ws-realtime@v0",
                        task="transcription",
                        app="apps/audio-stream",
                    ),
                ],
            },
            {
                "name": "openai:vision",
                "offerings": [
                    _offering(
                        "vision-general",
                        mode="http-reqresp@v0",
                        task="analyze",
                        app="apps/vision",
                    )
                ],
            },
            {
                "name": "object-detection",
                "offerings": [
                    _offering(
                        "rf-detr",
                        mode="http-reqresp@v0",
                        task="detect",
                        app="apps/detect",
                    )
                ],
            },
            {
                "name": "livepeer:session",
                "offerings": [
                    _offering(
                        "native-session",
                        mode="http-reqresp@v0",
                        task="session",
                        app="apps/session",
                    )
                ],
            },
            {
                "name": "openai:text-to-speech",
                "offerings": [
                    _offering(
                        "kokoro",
                        mode="http-reqresp@v0",
                        task="speech",
                        app="apps/tts",
                    )
                ],
            },
        ]
    }


def _configured_registry() -> CapabilityRegistry:
    return CapabilityRegistry.from_loc(
        _loc_catalog(),
        endpoint_configured=True,
        gateway_configured=True,
    )


def _result(invocation: Any) -> Dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "operation": invocation.operation,
            "received": dict(invocation.input),
        },
        "events": [{"event_type": f"{invocation.operation}.completed"}],
        "artifacts": [{"kind": "result", "uri": "artifact://result"}],
        "usage": {
            "work_units": 1,
            "billed_value_wei": "25",
            "budget": {"max_total_units": 1},
        },
        "provider_metadata": {"transport_test": True},
        "session": {"session_id": "session-test"},
    }


def _endpoint_client(registry: CapabilityRegistry) -> LivepeerCapabilityClient:
    handler = lambda *, invocation, entry: _result(invocation)
    transport = HandlerEndpointTransport(
        {
            "transcribe": handler,
            "stream_transcription": handler,
            "analyze_image": handler,
            "detect_objects": handler,
            "run_session": handler,
        }
    )
    return LivepeerCapabilityClient(
        registry=registry,
        providers={"endpoint": EndpointProvider(transport)},
    )


@dataclass
class _FakeGatewaySession:
    session_id: str = "gateway-session"
    app_url: str = "https://runner.test/app"
    runner_url: str = "https://runner.test"
    control_url: str = "https://runner.test/session/gateway-session"
    runner: Any = None
    status: str = "active"

    async def aclose(self):
        self.status = "closed"


@dataclass(frozen=True)
class _FakeGatewayPrice:
    price: int = 1
    currency: str = "wei"
    unit: str = "fixed"


@dataclass(frozen=True)
class _FakeGatewayRunner:
    url: str
    app: str
    runner_id: str = "runner-test"
    mode: str = "persistent"
    orchestrator_url: str = "https://orch.test"
    raw: Dict[str, Any] | None = None
    price_info: _FakeGatewayPrice = _FakeGatewayPrice()


@dataclass(frozen=True)
class _FakeGatewayCallResult:
    data: Dict[str, Any]
    runner_url: str
    runner: Any = None
    session_id: str = ""
    payment_session: Any = None
    content: bytes | None = None
    content_type: str = ""


class _FakeGatewayCursor:
    def __init__(self, candidates):
        self.candidates = tuple(candidates)
        self.rejections = []


class _FakeGateway:
    LiveRunnerCallResult = _FakeGatewayCallResult
    LiveRunnerInstance = _FakeGatewayRunner
    LiveRunnerSession = _FakeGatewaySession

    def __init__(self) -> None:
        self.selector_calls = []
        self.runner_calls = []
        self.closed = []
        self.call_error = None
        self.fail_on_call_number = None
        self.selector_error = None
        self.invalid_reservation = False
        self.cleanup_error = None

    async def runner_selector(self, **kwargs):
        self.selector_calls.append(kwargs)
        if self.selector_error is not None:
            raise self.selector_error
        app = kwargs["app"]
        return _FakeGatewayCursor(
            [_FakeGatewayRunner(url="https://runner.test/session", app=app)]
        )

    async def call_runner(self, **kwargs):
        self.runner_calls.append(kwargs)
        if self.call_error is not None and (
            self.fail_on_call_number is None
            or len(self.runner_calls) == self.fail_on_call_number
        ):
            raise self.call_error
        runner = kwargs.get("runner")
        if runner is not None:
            data = (
                {"ok": True}
                if self.invalid_reservation
                else {
                    "session_id": "gateway-session",
                    "app_url": "https://runner.test/app",
                    "control_url": "https://runner.test/session/gateway-session",
                }
            )
            return _FakeGatewayCallResult(
                data=data,
                runner_url=runner.url,
                runner=runner,
                session_id="gateway-session",
            )
        invocation = kwargs["payload"]
        return _FakeGatewayCallResult(data={
            "status": "success",
            "data": {
                "operation": invocation["operation"],
                "received": invocation["input"],
            },
            "events": [{"event_type": f"{invocation['operation']}.completed"}],
            "artifacts": [{"kind": "result", "uri": "artifact://result"}],
            "usage": {
                "work_units": 1,
                "billed_value_wei": "25",
                "budget": {"max_total_units": 1},
            },
            "provider_metadata": {"transport_test": True},
            "session": {"session_id": "session-test"},
        }, runner_url=kwargs["runner_url"])


def _gateway_client(
    registry: CapabilityRegistry,
    gateway: _FakeGateway,
) -> LivepeerCapabilityClient:
    transport = GatewaySDKSessionTransport(sdk=gateway)
    provider = GatewaySDKProvider(
        GatewaySDKConfig(
            signer_url="https://signer.test",
            signer_headers={"Authorization": "Bearer secret-test-token"},
            discovery_url="https://discovery.test",
            discovery_headers={"X-Discovery": "discovery-secret-token"},
            orchestrators=("https://orch-a.test",),
        ),
        transport=transport,
    )
    return LivepeerCapabilityClient(
        registry=registry,
        providers={"gateway_sdk": provider},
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


class _SpyCapabilityAdapter:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def call(self, payload, **kwargs):
        self.calls.append({"payload": payload, **kwargs})
        return {
            "capability": kwargs["capability"],
            "offering": kwargs["offering"],
            "provider": kwargs["provider"],
            "status": "completed",
            "data": dict(self.data),
            "events": [],
            "artifacts": [],
            "usage": {},
            "provider_metadata": {},
            "session": {},
        }


def test_stream_transcription_task_block_is_thin_shared_adapter_wrapper():
    spy = _SpyCapabilityAdapter({"status": "delegated", "marker": "stream"})
    block = LivepeerStreamTranscriptionV1(capability_adapter=spy)

    result = block.run(
        {"kind": "pcm16_audio_stream"},
        livepeer_capability="cap:audio",
        livepeer_offering="stream-offering",
    )

    assert result == {"status": "delegated", "marker": "stream"}
    assert len(spy.calls) == 1
    assert spy.calls[0]["payload"]["pcm_descriptor"]["kind"] == "pcm16_audio_stream"
    assert spy.calls[0]["capability"] == "cap:audio"
    assert spy.calls[0]["offering"] == "stream-offering"
    assert spy.calls[0]["provider"] == "endpoint"


def test_screen_understanding_task_block_is_thin_shared_adapter_wrapper():
    spy = _SpyCapabilityAdapter({"status": "delegated", "marker": "vision"})
    block = LivepeerScreenUnderstandingV1(capability_adapter=spy)

    result = block.run(
        {"kind": "screen_slide_capture"},
        livepeer_capability="cap:vision",
        livepeer_offering="vision-offering",
    )

    assert result == {"status": "delegated", "marker": "vision"}
    assert len(spy.calls) == 1
    assert spy.calls[0]["payload"]["capture_descriptor"]["kind"] == (
        "screen_slide_capture"
    )
    assert spy.calls[0]["capability"] == "cap:vision"
    assert spy.calls[0]["offering"] == "vision-offering"


def test_task_wrapper_forwards_gateway_provider_without_endpoint_fallback():
    spy = _SpyCapabilityAdapter({"status": "delegated", "marker": "gateway"})
    block = LivepeerStreamTranscriptionV1(capability_adapter=spy)

    result = block.run(
        {"kind": "pcm16_audio_stream"},
        livepeer_capability="cap:audio",
        livepeer_offering="stream-offering",
        provider="gateway_sdk",
    )

    assert result == {"status": "delegated", "marker": "gateway"}
    assert spy.calls[0]["provider"] == "gateway_sdk"


def test_bounded_transcription_block_delegates_and_preserves_flat_outputs():
    adapter_data = {
        "text": "hello",
        "chunks": [{"text": "hello"}],
        "actual_units": 1,
        "job_ids": ["job-1"],
        "work_ids": ["work-1"],
        "raw_responses": [{"status_code": 200}],
    }
    class _Runtime:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def execute_capability(
            self, capability_id: str, inputs: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            self.calls.append({"capability_id": capability_id, "inputs": dict(inputs)})
            return {
                "status": "completed",
                "data": dict(adapter_data),
            }

    runtime = _Runtime()
    block = LivepeerAudioTranscribeV1(
        api_key="unused",
        livepeer_runtime=runtime,
    )

    result = block.run(
        "fixture.wav",
        capability="cap:audio",
        offering="batch-offering",
    )

    assert result == {
        "text": "hello",
        "chunks": [{"text": "hello"}],
        "result": {
            "status": "completed",
            "data": adapter_data,
        },
    }
    assert runtime.calls[0]["capability_id"] == "audio.transcription"
    assert runtime.calls[0]["inputs"]["capability"] == "cap:audio"
    assert runtime.calls[0]["inputs"]["offering"] == "batch-offering"


def test_compatibility_bridge_uses_injected_adapter_without_output_shape_change():
    class Adapter:
        calls: list[dict[str, Any]] = []

        def call(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            self.calls.append({"payload": dict(payload), **dict(kwargs)})
            return {
                "status": "completed",
                "data": {"transcription_session": {"text": "hello"}},
                "usage": {"work_units": 1},
            }

    adapter = Adapter()

    result = run_capability_adapter(
        task="stream-transcribe",
        operation="stream_transcription",
        capability="cap:audio",
        offering="meeting-stream",
        payload={"pcm_descriptor": {"kind": "pcm16_audio_stream"}},
        legacy_handler=lambda **_kwargs: None,
        capability_adapter=adapter,
        provider="endpoint",
    )

    assert result == {
        "transcription_session": {"text": "hello"},
    }
    assert adapter.calls == [
        {
            "payload": {"pcm_descriptor": {"kind": "pcm16_audio_stream"}},
            "provider": "endpoint",
            "capability": "cap:audio",
            "offering": "meeting-stream",
        }
    ]


def test_bridge_without_injected_adapter_never_falls_back_to_legacy_handler(monkeypatch):
    for name in (
        "LIVEPEER_GATEWAY_TOKEN",
        "LIVEPEER_GATEWAY_SIGNER_URL",
        "LIVEPEER_SIGNER",
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
    ):
        monkeypatch.delenv(name, raising=False)
    calls = []

    with pytest.raises(RuntimeError, match="explicit test capability_adapter"):
        run_capability_adapter(
            task="transcribe",
            operation="transcribe",
            capability="cap:audio",
            offering="batch",
            payload={"audio_path": "fixture.wav"},
            legacy_handler=lambda **kwargs: calls.append(kwargs),
            provider="gateway_sdk",
        )

    assert calls == []
