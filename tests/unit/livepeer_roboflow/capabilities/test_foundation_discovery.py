"""Foundation discovery client and stable CLI integration contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict
from urllib.parse import urlsplit

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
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
from tests.support.paths import repo_root

ROOT = repo_root(__file__)
FOUNDATION_CAPABILITIES_FIXTURE = (
    ROOT / "tests/fixtures/foundation-discovery-capabilities-2026-08-19.json"
)
FOUNDATION_RAW_FIXTURE = (
    ROOT / "tests/fixtures/foundation-discovery-raw-2026-08-19.json"
)
ORCHESTRATOR_DISCOVERY_FIXTURE = (
    ROOT / "tests/fixtures/orchestrator-discovery-2026-08-19.json"
)


def _fixture(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _foundation_feeds() -> FoundationDiscoveryFeeds:
    return FoundationDiscoveryFeeds(
        capabilities=_fixture(FOUNDATION_CAPABILITIES_FIXTURE),
        raw=tuple(_fixture(FOUNDATION_RAW_FIXTURE)),
        orchestrator_documents=tuple(_fixture(ORCHESTRATOR_DISCOVERY_FIXTURE)),
        metadata={
            "feed_paths": [
                "/v1/discovery/capabilities",
                "/v1/discovery/raw",
            ],
            "orchestrator_discovery": {
                "attempted": 5,
                "documents": 2,
                "errors": 3,
                "truncated": False,
            },
        },
    )


def _payload() -> Dict[str, Any]:
    binding = {
        "apiProfileId": "openai.audio-transcriptions.multipart@1",
        "capabilityId": "openai:audio-transcriptions",
        "offeringId": "whisper-large-v3",
        "interactionMode": "http-multipart@v0",
        "workUnit": {
            "name": "audio_seconds",
            "description": "decoded input audio duration",
            "usageField": "usage.audio_seconds",
        },
        "pricePerUnitWei": "1000000",
        "pricingStatus": "observed",
        "constraints": {"maxDurationSeconds": 3600},
        "extra": {"runner_app": "livepeer/whisper"},
    }
    provenance = {
        "source": "foundation_catalog",
        "reviewedAt": "2026-07-19T12:00:00Z",
        "reviewStatus": "reviewed",
    }
    access_paths = [
        {
            "type": "endpoint",
            "authentication": "bearer",
            "paymentHandling": "managed_by_provider",
            "configuration": {
                "credentialEnv": "LIVEPEER_API_KEY"
            },
            "availability": {
                "status": "recently_observed",
                "observedAt": "2026-07-19T12:30:00Z",
                "source": "open_clearinghouse",
                "stale": False,
                "routeCount": 1,
            },
            "pricing": [
                {
                    "status": "observed",
                    "workUnit": "audio_seconds",
                    "pricePerUnitWei": "1000000",
                    "observedAt": "2026-07-19T12:30:00Z",
                    "source": "open_clearinghouse",
                }
            ],
        },
        {
            "type": "gateway_sdk",
            "authentication": "remote_signer",
            "paymentHandling": "managed_by_sdk",
            "configuration": {
                "signerUrlEnv": "LIVEPEER_GATEWAY_SIGNER_URL"
            },
            "availability": {
                "status": "unknown",
                "source": "store.registry_manifest",
                "stale": False,
                "routeCount": 0,
            },
            "pricing": [
                {
                    "status": "unknown",
                    "source": "store.registry_manifest",
                }
            ],
        },
    ]
    interface = {
        "apiProfileId": "openai.audio-transcriptions.multipart@1",
        "name": "File transcription",
        "description": "OpenAI-compatible multipart transcription.",
        "tasks": ["transcription"],
        "features": ["word_timestamps"],
        "transport": "http-multipart",
        "sessionType": "request_response",
        "operation": {
            "method": "POST",
            "path": "/v1/audio/transcriptions",
            "contentType": "multipart/form-data",
        },
        "authentication": "access_path",
        "errorBehavior": "OpenAI-compatible error object",
        "usage": binding["workUnit"],
        "guide": {
            "url": "/v1/guides/file-transcription",
            "sha256": "a" * 64,
            "contentType": "text/markdown; charset=utf-8",
        },
        "resources": [
            {
                "name": "guide.md",
                "kind": "markdown",
                "url": (
                    "/v1/interfaces/"
                    "openai.audio-transcriptions.multipart@1/resources/guide.md"
                ),
                "sha256": "a" * 64,
                "contentType": "text/markdown; charset=utf-8",
            },
            {
                "name": "openapi.json",
                "kind": "openapi",
                "url": (
                    "/v1/interfaces/"
                    "openai.audio-transcriptions.multipart@1/resources/openapi.json"
                ),
                "sha256": "c" * 64,
                "contentType": "application/json",
            },
            {
                "name": "SKILL.md",
                "kind": "agent_skill",
                "url": (
                    "/v1/interfaces/"
                    "openai.audio-transcriptions.multipart@1/resources/SKILL.md"
                ),
                "sha256": "d" * 64,
                "contentType": "text/markdown; charset=utf-8",
            },
            {
                "name": "mcp-resource.json",
                "kind": "mcp_resource",
                "url": (
                    "/v1/interfaces/"
                    "openai.audio-transcriptions.multipart@1/resources/"
                    "mcp-resource.json"
                ),
                "sha256": "e" * 64,
                "contentType": "application/json",
            },
        ],
        "provenance": provenance,
    }
    offering = {
        "offeringId": "whisper-large-v3",
        "name": "Whisper Large v3",
        "model": "whisper-large-v3",
        "tasks": ["transcription"],
        "features": ["word_timestamps"],
        "apiProfileIds": ["openai.audio-transcriptions.multipart@1"],
        "networkBindings": [binding],
        "accessPaths": access_paths,
        "availability": {
            "status": "recently_observed",
            "observedAt": "2026-07-19T12:30:00Z",
            "source": "open_clearinghouse",
        },
        "provenance": provenance,
    }
    return {
        "schemaVersion": FOUNDATION_SEARCH_SCHEMA_VERSION,
        "catalog": {
            "version": "2026-07-19.1",
            "updatedAt": "2026-07-19T12:00:00Z",
            "sha256": "b" * 64,
        },
        "results": [
            {
                "name": "File transcription — Whisper Large v3",
                "tasks": ["transcription"],
                "features": ["word_timestamps"],
                "interface": interface,
                "offering": offering,
                "networkBinding": binding,
            }
        ],
    }


class _Response:
    def __init__(self, payload: Dict[str, Any], status_code: int = 200) -> None:
        self.payload = payload
        self.status_code = status_code

    def json(self) -> Dict[str, Any]:
        return self.payload


class _HTTPClient:
    def __init__(self, response: _Response) -> None:
        self.response = response
        self.calls: list[Dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        return self.response

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"method": "POST", "url": url, **kwargs})
        return self.response


class _RoutedHTTPClient:
    def __init__(self) -> None:
        self.calls: list[Dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        if url.endswith("/v1/discovery/capabilities"):
            return _Response(_fixture(FOUNDATION_CAPABILITIES_FIXTURE))
        if url.endswith("/v1/discovery/raw"):
            return _Response(_fixture(FOUNDATION_RAW_FIXTURE))
        if url.endswith("/discovery"):
            return _Response(_fixture(ORCHESTRATOR_DISCOVERY_FIXTURE))
        raise AssertionError(url)


def test_foundation_client_uses_bounded_timeout_and_exact_search_filters() -> None:
    http = _HTTPClient(_Response(_payload()))
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example/",
        timeout_seconds=2.5,
        client=http,
    )

    result = client.search(
        task="transcription",
        features=("word_timestamps", "speaker_diarization"),
        transport="http-multipart",
        access_path="gateway_sdk",
        capability="openai:audio-transcriptions",
        offering="whisper-large-v3",
    )

    assert result.schema_version == FOUNDATION_SEARCH_SCHEMA_VERSION
    assert http.calls == [
        {
            "method": "GET",
            "url": "https://discover.livepeer.example/v1/search",
            "params": [
                ("task", "transcription"),
                ("transport", "http-multipart"),
                ("access_path", "gateway_sdk"),
                ("capability", "openai:audio-transcriptions"),
                ("offering", "whisper-large-v3"),
                ("feature", "word_timestamps"),
                ("feature", "speaker_diarization"),
            ],
            "headers": {"Accept": "application/json"},
            "timeout": 2.5,
        }
    ]


def test_foundation_client_fetches_deployed_discovery_feed_shapes() -> None:
    http = _RoutedHTTPClient()
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example/",
        timeout_seconds=2.5,
        client=http,
    )

    feeds = client.discovery_feeds(capability="livepeer-example/hello-world")

    assert len(feeds.capabilities["capabilities"]) == 33
    assert {
        "streamdiffusion-sdxl-v2v",
        "transcode/ffmpeg",
        "vllm/qwen3-coder-30b",
    } <= set(feeds.capabilities["capabilities"])
    assert any(
        entry.get("capability") == "livepeer-example/hello-world"
        for entry in feeds.capabilities["entries"]
    )
    raw_capabilities = {
        capability
        for row in feeds.raw
        for capability in row["capabilities"]
    }
    assert {"streamdiffusion-sdxl", "streamdiffusion-sdxl-v2v"} <= raw_capabilities
    assert any(
        runner["app"] == "livepeer-example/hello-world"
        for document in feeds.orchestrator_documents
        for runner in document["runners"]
    )
    urls = [call["url"] for call in http.calls]
    assert urls[:2] == [
        "https://discover.livepeer.example/v1/discovery/capabilities",
        "https://discover.livepeer.example/v1/discovery/raw",
    ]
    assert len(urls[2:]) == 5
    assert "http://154.61.61.108:8787/discovery" in urls
    assert "https://ai-orch.transcode.ninja:48936/discovery" in urls
    assert http.calls[1]["params"] == [("caps", "livepeer-example/hello-world")]


def test_foundation_feed_offering_filter_does_not_corrupt_raw_caps() -> None:
    http = _RoutedHTTPClient()
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example/",
        timeout_seconds=2.5,
        client=http,
    )

    feeds = client.discovery_feeds(offering="vllm-qwen3-coder-30b-sdk-canary")

    assert feeds.raw
    assert http.calls[1]["url"] == "https://discover.livepeer.example/v1/discovery/raw"
    assert http.calls[1]["params"] == []


def test_orchestrator_discovery_probe_tls_policy_is_explicit_and_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import livepeer_roboflow.capabilities.foundation as foundation_module

    created: list[Any] = []

    class CapturingClient:
        def __init__(self, *, verify: bool = True) -> None:
            self.verify = verify
            self.calls: list[Dict[str, Any]] = []
            created.append(self)

        def get(self, url: str, **kwargs: Any) -> _Response:
            self.calls.append({"url": url, **kwargs})
            return _Response(
                {
                    "runners": [
                        {
                            "url": "https://runner.example/app",
                            "app": "example/app",
                            "mode": "single-shot",
                        }
                    ]
                }
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(foundation_module.httpx, "Client", CapturingClient)
    raw = (
        {
            "address": "https://orch.example:8935",
            "score": 1,
            "capabilities": ["example/app"],
        },
    )

    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example/",
        timeout_seconds=2.5,
    )
    documents, metadata = client.orchestrator_discovery_documents(raw)

    assert documents[0]["runners"][0]["app"] == "example/app"
    assert created[0].verify is False
    assert created[0].calls[0]["timeout"] == 1.5
    assert metadata["tls_verify"] is False
    assert metadata["timeout_seconds"] == 1.5

    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example/",
        timeout_seconds=2.5,
        orchestrator_tls_verify=True,
    )
    client.orchestrator_discovery_documents(raw)

    assert created[1].verify is True


def test_orchestrator_discovery_selection_is_score_sorted_and_truncated() -> None:
    class DiscoveryHTTPClient:
        def __init__(self) -> None:
            self.calls: list[Dict[str, Any]] = []

        def get(self, url: str, **kwargs: Any) -> _Response:
            self.calls.append({"url": url, **kwargs})
            app = urlsplit(url).hostname or "unknown"
            return _Response(
                {
                    "runners": [
                        {
                            "url": f"https://runner.example/{app}",
                            "app": "example/app",
                            "mode": "single-shot",
                        }
                    ]
                }
            )

    http = DiscoveryHTTPClient()
    client = FoundationDiscoveryClient(
        base_url="https://discover.livepeer.example/",
        timeout_seconds=2.5,
        client=http,
    )
    raw = tuple(
        {
            "address": f"https://orch-{name}.example:8935",
            "score": score,
            "capabilities": ["example/app"],
        }
        for name, score in (
            ("low", 0.1),
            ("top-b", 0.9),
            ("middle", 0.5),
            ("top-a", 0.9),
            ("extra", 0.4),
            ("sixth", 0.3),
        )
    )

    _documents, metadata = client.orchestrator_discovery_documents(raw)

    assert [call["url"] for call in http.calls] == [
        "https://orch-top-a.example:8935/discovery",
        "https://orch-top-b.example:8935/discovery",
        "https://orch-middle.example:8935/discovery",
        "https://orch-extra.example:8935/discovery",
        "https://orch-sixth.example:8935/discovery",
    ]
    assert metadata["attempted"] == 5
    assert metadata["truncated"] is True


def test_registry_merges_foundation_feeds_and_orchestrator_mode_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import livepeer_roboflow.capabilities.gateway_sdk as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "gateway_sdk_configured",
        lambda *args, **kwargs: True,
    )

    registry = registry_from_foundation_discovery_feeds(
        _foundation_feeds(),
        environ={
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.example",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": "{}",
        },
    )
    vllm = registry.search(capability="vllm/qwen3-coder-30b")[0]
    manifest_json = json.dumps(registry.to_manifest())

    assert set(vllm.sources) == {"foundation", "orchestrator_discovery"}
    assert vllm.providers == ("gateway_sdk",)
    assert vllm.provider_availability == {"gateway_sdk": True}
    assert vllm.transports == ()
    assert vllm.work_unit == "seconds"
    assert vllm.price_per_work_unit_wei == "45174031628"
    assert vllm.metadata["interaction_mode"] == "single-shot"
    assert vllm.metadata["execution_mode"] == "single-shot"
    assert vllm.metadata["capacity"] == 4
    assert vllm.metadata["price_info"] == {
        "price": 45174031628,
        "currency": "wei",
        "unit": "seconds",
    }
    assert vllm.metadata["raw_route_count"] == 1
    assert registry.discovery["source"] == "foundation"
    assert registry.discovery["fallback_used"] is False
    assert "recorded" not in manifest_json.lower()


def test_feed_offering_ids_merge_with_orchestrator_docs_and_preserve_zero_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import livepeer_roboflow.capabilities.gateway_sdk as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "gateway_sdk_configured",
        lambda *args, **kwargs: True,
    )
    app = "vllm/qwen3-coder-30b"
    offering = "vllm-qwen3-coder-30b-sdk-canary"
    feeds = FoundationDiscoveryFeeds(
        capabilities={
            "capabilities": [app],
            "entries": [
                {
                    "serviceType": "registry",
                    "capability": app,
                    "offeringIds": [offering],
                }
            ],
        },
        raw=(
            {
                "address": "https://orch.example:8935",
                "score": 1,
                "capabilities": [app],
            },
        ),
        orchestrator_documents=(
            {
                "address": "https://orch.example:8935",
                "runners": [
                    {
                        "url": "https://runner.example/qwen",
                        "app": app,
                        "mode": "single-shot",
                        "capacity": {"available": 1},
                        "price_info": {
                            "price_per_unit_wei": 0,
                            "unit": "seconds",
                        },
                    }
                ],
            },
        ),
    )

    registry = registry_from_foundation_discovery_feeds(feeds, environ={})
    entries = registry.search(capability=app)

    assert len(entries) == 1
    entry = entries[0]
    assert entry.offering == offering
    assert set(entry.sources) == {"foundation", "orchestrator_discovery"}
    assert entry.price_per_work_unit_wei == "0"
    assert entry.work_unit == "seconds"
    assert entry.transports == ()
    assert entry.metadata["offering_ids"] == [offering]
    assert entry.metadata["selected_offering_id"] == offering
    assert entry.metadata["price"] == {
        "value": "0",
        "currency": "wei",
        "unit": "seconds",
    }


def test_multi_orchestrator_price_metadata_matches_primary_flat_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import livepeer_roboflow.capabilities.gateway_sdk as gateway_module

    monkeypatch.setattr(
        gateway_module,
        "gateway_sdk_configured",
        lambda *args, **kwargs: True,
    )
    app = "rembg-bg-remove"
    feeds = FoundationDiscoveryFeeds(
        capabilities={
            "capabilities": [app],
            "entries": [
                {"serviceType": "registry", "capability": app, "offeringIds": []}
            ],
        },
        raw=(
            {
                "address": "https://orch-a.example:8935",
                "score": 1,
                "capabilities": [app],
            },
        ),
        orchestrator_documents=(
            {
                "address": "https://orch-a.example:8935",
                "runners": [
                    {
                        "url": "https://runner-a.example/rembg",
                        "app": app,
                        "mode": "single-shot",
                        "price_info": {
                            "price": 100,
                            "currency": "wei",
                            "unit": "seconds",
                        },
                    }
                ],
            },
            {
                "address": "https://orch-b.example:8935",
                "runners": [
                    {
                        "url": "https://runner-b.example/rembg",
                        "app": app,
                        "mode": "single-shot",
                        "price_info": {
                            "price": 200,
                            "currency": "wei",
                            "unit": "seconds",
                        },
                    }
                ],
            },
        ),
    )

    entry = registry_from_foundation_discovery_feeds(feeds, environ={}).search(
        capability=app
    )[0]

    assert entry.price_per_work_unit_wei == "100"
    assert entry.metadata["price"] == {
        "value": "100",
        "currency": "wei",
        "unit": "seconds",
    }
    assert any(
        conflict["field"] in {"price_per_work_unit_wei", "metadata.price"}
        for conflict in entry.conflicts
    )


def _resolve_payload(*, access_path: str = "endpoint") -> Dict[str, Any]:
    search = _payload()
    result = search["results"][0]
    access = next(
        item
        for item in result["offering"]["accessPaths"]
        if item["type"] == access_path
    )
    if access_path == "endpoint":
        access["configuration"]["baseUrl"] = "https://loc.cloudspe.com"
    return {
        "schemaVersion": FOUNDATION_RESOLVE_SCHEMA_VERSION,
        "catalog": search["catalog"],
        "interface": result["interface"],
        "offering": result["offering"],
        "networkBinding": result["networkBinding"],
        "access": access,
        "constraints": {"maxDurationSeconds": 30},
        "routing": "delegated_to_provider",
        "availabilityNote": "availability is evidence, not capacity",
    }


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


class _Foundation:
    base_url = "https://discover.livepeer.example"

    def __init__(self, *, failure: bool = False) -> None:
        self.failure = failure

    def discovery_feeds(self, **_kwargs: Any) -> FoundationDiscoveryFeeds:
        if self.failure:
            raise FoundationDiscoveryUnavailable("test outage")
        return _foundation_feeds()

    def search(self, **kwargs: Any) -> FoundationSearchResponse:
        if self.failure:
            raise FoundationDiscoveryUnavailable("test outage")
        return FoundationSearchResponse.model_validate(_payload())

    def resolve(self, **_kwargs: Any) -> FoundationResolveResponse:
        if self.failure:
            raise FoundationDiscoveryUnavailable("test outage")
        return FoundationResolveResponse.model_validate(_resolve_payload())


def _output(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def test_cli_capabilities_prefers_foundation_and_keeps_stable_envelope(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )
    rc = cli.main(["capabilities", "--json"])
    output = _output(capsys)

    assert rc == 0
    assert output["schema_version"] == "livepeer.cli.v1"
    assert output["command"] == "capabilities"
    assert output["manifest"]["discovery"]["source"] == "foundation"
    assert output["manifest"]["discovery"]["fallback_used"] is False
    assert output["manifest"]["source_counts"]["foundation"] >= 30
    assert output["manifest"]["source_counts"]["orchestrator_discovery"] == 10
    assert output["manifest"]["discovery"]["reviewed_search"] == {
        "attempted": True,
        "available": True,
        "result_count": 1,
    }
    assert any(
        item.get("interface_profile", {}).get("app") == "rembg-bg-remove"
        and item["capability"] == "image.background_removal"
        for item in output["manifest"]["items"]
    )
    assert not any(
        item["capability"] == "content.generate.storyboard"
        for item in output["manifest"]["items"]
    )


def test_cli_search_does_not_expose_quarantined_storyboard_metadata(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--task",
            "content.generate.storyboard",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] == 0
    assert output["items"] == []


def test_cli_search_lists_research_failed_advertised_apps_as_gaps(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--capability",
            "sam3",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] == 1
    assert output["gap_count"] == 1
    gap = output["advertised_gaps"][0]
    assert gap["catalog_access"] == {
        "status": "research_failed",
        "executable": False,
        "block_type": "",
        "profile_available": False,
        "verification_status": "unverified",
        "reason": "interface_profile_research_failed",
        "attempts": 3,
    }
    assert gap["coverage_status"] == "research_failed"
    assert gap["capability"] == "sam3"
    assert set(gap["sources"]) == {"foundation", "local_manifest"}
    assert gap["price_per_work_unit_wei"] == ""


def test_cli_search_retains_supplemental_promoted_profile_records(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--capability",
            "image.background_removal",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] == 1
    item = output["items"][0]
    assert item["coverage_status"] == "typed_block"
    assert item["interface_profile"]["app"] == "rembg-bg-remove"
    assert item["catalog_access"]["executable"] is False
    assert item["catalog_access"]["reason"] == "provider_transport_failed"
    assert set(item["sources"]) == {"local_manifest", "roboflow_blocks"}
    assert output["advertised_gaps"] == []


def test_catalog_access_uses_typed_bindings_and_respects_configuration() -> None:
    audio = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="audio.transcription",
            offering="livepeer-realtime-transcription",
            tasks=("transcribe",),
            transports=("websocket",),
            providers=("gateway_sdk",),
            sources=("local_manifest",),
            configured=False,
            provider_availability={"gateway_sdk": False},
            api_profile_id="livepeer.realtime-transcription.websocket.v1",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "persistent",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )
    image = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="image.analysis",
            offering="vision-general",
            tasks=("analyze-image",),
            providers=("gateway_sdk",),
            sources=("foundation",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="livepeer.image-analysis.http-json.v1",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "single_shot",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )

    assert audio["catalog_access"]["status"] == "typed_block"
    assert audio["catalog_access"]["block_type"] == (
        "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
    )
    assert audio["catalog_access"]["executable"] is False
    assert audio["catalog_access"]["reason"] == "provider_not_configured"
    assert image["catalog_access"]["status"] == "typed_block"
    assert image["catalog_access"]["block_type"] == (
        "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
    )
    assert image["catalog_access"]["executable"] is False
    assert image["catalog_access"]["reason"] == "gateway_image_payload_unsupported"


def test_catalog_access_preserves_real_image_payload_blocker(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["capabilities", "--offline", "--json"])
    output = json.loads(capsys.readouterr().out)
    by_offering = {
        item.get("offering"): item
        for item in output["result"]["manifest"]["items"]
        if item.get("offering") in {"florence-2", "moatus/florence-2-large"}
    }

    assert rc == 0
    assert set(by_offering) == {"florence-2", "moatus/florence-2-large"}
    for item in by_offering.values():
        assert item["catalog_access"]["status"] == "typed_block"
        assert item["catalog_access"]["executable"] is False
        assert (
            item["catalog_access"]["reason"]
            == "gateway_image_payload_unsupported"
        )

def test_catalog_access_does_not_override_item_executable_false() -> None:
    access = cli._catalog_access(
        {
            "capability": "text.completion",
            "tasks": ["text.completion"],
            "providers": ["gateway_sdk"],
            "configured": True,
            "provider_availability": {"gateway_sdk": True},
            "api_profile_id": "openai.chat-completions@v1",
            "block_type": "roboflow_livepeer_blocks/livepeer_text_completion@v1",
            "executable": False,
            "executable_reason": "live_discovery_required",
            "sources": ["local_manifest"],
        }
    )

    assert access["status"] == "typed_block"
    assert access["executable"] is False
    assert access["reason"] == "live_discovery_required"


def test_persistent_profiles_are_not_generic_gateway_executable() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="untyped.realtime",
            offering="untyped-realtime",
            tasks=("stream-transcribe",),
            transports=("websocket",),
            providers=("gateway_sdk",),
            sources=("foundation",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="livepeer.realtime.websocket.v1",
            session_type="streaming",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "persistent",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )

    assert item["catalog_access"] == {
        "status": "api_profile_only",
        "executable": False,
        "block_type": "",
        "profile_available": False,
        "verification_status": "",
        "reason": "api_profile_record_not_packaged",
        "api_profile_id": "livepeer.realtime.websocket.v1",
    }
    assert item["coverage_status"] == "api_profile_only"


def test_validate_remains_static_when_foundation_source_is_configured(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "version": "1.0",
                "inputs": [],
                "steps": [],
                "outputs": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "LIVEPEER_FOUNDATION_DISCOVERY_URL",
        "https://discover.livepeer.example",
    )
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: pytest.fail("validate must not construct discovery"),
    )

    rc = cli.main(["validate", str(workflow), "--json"])
    output = _output(capsys)

    assert rc == 0
    assert output["command"] == "validate"
    assert output["ok"] is True


def test_cli_search_can_resolve_exact_foundation_access_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--provider",
            "endpoint",
            "--offering",
            "whisper-large-v3",
            "--resolve-access",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["resolution"] == {
        "schema_version": FOUNDATION_RESOLVE_SCHEMA_VERSION,
        "api_profile_id": "openai.audio-transcriptions.multipart@1",
        "offering_id": "whisper-large-v3",
        "access_path": "endpoint",
        "routing": "delegated_to_provider",
        "availability_note": "availability is evidence, not capacity",
            "execution_configuration": {
                "base_url": "https://loc.cloudspe.com",
                "base_url_env": OPEN_CLEARINGHOUSE_URL_ENV,
                "required_envs": [OPEN_CLEARINGHOUSE_API_KEY_ENV],
            },
    }
    assert "secret" not in json.dumps(output).lower()


def test_cli_search_falls_back_safely_when_foundation_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", raising=False)
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(failure=True),
    )

    rc = cli.main(["search", "--task", "transcribe", "--json"])
    output = _output(capsys)

    assert rc == 0
    assert output["schema_version"] == "livepeer.cli.v1"
    assert output["discovery"] == {
        "source": "local",
        "requested_source": "foundation",
        "fallback_used": True,
        "fallback_reason": "foundation_unavailable",
        "network_used": False,
    }
    assert output["count"] > 0


@pytest.mark.parametrize("foundation_configured", [False, True])
def test_cli_uses_loc_catalog_fallback_without_changing_provider(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    foundation_configured: bool,
) -> None:
    client = _Foundation(failure=True) if foundation_configured else None
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: client,
    )
    monkeypatch.setattr(
        cli,
        "_load_catalog",
        lambda *_args, **_kwargs: {
            "items": [
                {
                    "name": "openai:vision",
                    "offerings": [
                        {
                            "id": "florence-2-large",
                            "extra": {
                                "interaction_mode": "http-reqresp@v0"
                            },
                        }
                    ],
                }
            ]
        },
    )

    rc = cli.main(
        [
            "search",
            "--provider",
            "endpoint",
            "--offering",
            "florence-2-large",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] >= 1
    loc_item = next(
        item
        for item in output["items"]
        if item["capability"] == "openai:vision"
    )
    assert loc_item["providers"] == ["endpoint"]
    assert output["discovery"]["source"] == "loc"
    assert output["discovery"]["requested_source"] == "foundation"
    assert output["discovery"]["fallback_used"] is True
    assert output["discovery"]["fallback_reason"] == (
        "foundation_unavailable"
        if foundation_configured
        else "foundation_not_configured"
    )
