"""Foundation discovery client and feed registry tests."""


from __future__ import annotations

import json
from typing import Any, Dict
from urllib.parse import urlsplit

import pytest

from livepeer_roboflow.capabilities import (
    FOUNDATION_SEARCH_SCHEMA_VERSION,
    FoundationDiscoveryClient,
    FoundationDiscoveryFeeds,
    registry_from_foundation_discovery_feeds,
)
from tests.support.foundation_discovery import (
    FOUNDATION_CAPABILITIES_FIXTURE,
    FOUNDATION_RAW_FIXTURE,
    ORCHESTRATOR_DISCOVERY_FIXTURE,
    _HTTPClient,
    _Response,
    _fixture,
    _foundation_feeds,
    _payload,
)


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
