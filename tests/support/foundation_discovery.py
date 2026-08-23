"""Shared fixture builders for foundation discovery tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from livepeer_roboflow.capabilities import (
    FOUNDATION_RESOLVE_SCHEMA_VERSION,
    FOUNDATION_SEARCH_SCHEMA_VERSION,
    FoundationDiscoveryFeeds,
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
