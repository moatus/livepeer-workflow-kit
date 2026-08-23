"""Shared fixture helpers for interface profile tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping

import pytest

from livepeer_roboflow.capabilities import (
    FOUNDATION_SEARCH_SCHEMA_VERSION,
    INTERFACE_PROFILE_SCHEMA_VERSION,
    FoundationDiscoveryFeeds,
    FoundationSearchResponse,
)
from tests.support.paths import repo_root


ROOT = repo_root(__file__)


PROFILE_SCHEMA = ROOT / "schemas/capabilities/interface_profile.v1.json"


MANIFEST_ROOT = ROOT / "capability-manifests"


MOATUS_PLUGIN_MANIFEST_ROOT = (
    ROOT / "extensions/moatus-workflows-plugin/src/moatus_workflows_plugin/manifests"
)


FOUNDATION_CAPABILITIES_FIXTURE = (
    ROOT / "tests/fixtures/foundation-discovery-capabilities-2026-08-19.json"
)


FOUNDATION_RAW_FIXTURE = (
    ROOT / "tests/fixtures/foundation-discovery-raw-2026-08-19.json"
)


ORCHESTRATOR_DISCOVERY_FIXTURE = (
    ROOT / "tests/fixtures/orchestrator-discovery-2026-08-19.json"
)


GENERIC_GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"


EXTENSION_OWNED_BASELINE_APPS = {
    "moatus/audio-diarized-transcription",
    "moatus/audio-diarized-transcription-stream",
}


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _profile_records() -> list[dict[str, Any]]:
    records = []
    for path in sorted(MANIFEST_ROOT.glob("*.json")):
        data = _json(path)
        if data.get("schemaVersion") == INTERFACE_PROFILE_SCHEMA_VERSION:
            records.append(data)
    return records


def _extension_profile_records() -> list[dict[str, Any]]:
    records = []
    for path in sorted(MOATUS_PLUGIN_MANIFEST_ROOT.glob("*.json")):
        data = _json(path)
        if data.get("schemaVersion") == INTERFACE_PROFILE_SCHEMA_VERSION:
            records.append(data)
    return records


def _foundation_feeds() -> FoundationDiscoveryFeeds:
    return FoundationDiscoveryFeeds(
        capabilities=_json(FOUNDATION_CAPABILITIES_FIXTURE),
        raw=tuple(_json(FOUNDATION_RAW_FIXTURE)),
        orchestrator_documents=tuple(_json(ORCHESTRATOR_DISCOVERY_FIXTURE)),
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


class _Foundation:
    base_url = "https://discover.livepeer.example"

    def discovery_feeds(self, **_kwargs: Any) -> FoundationDiscoveryFeeds:
        return _foundation_feeds()

    def search(self, **_kwargs: Any) -> FoundationSearchResponse:
        return FoundationSearchResponse.model_validate(
            {
                "schemaVersion": FOUNDATION_SEARCH_SCHEMA_VERSION,
                "catalog": {
                    "version": "2026-08-19.fixture",
                    "updatedAt": "2026-08-19T00:00:00Z",
                    "sha256": "f" * 64,
                },
                "results": [],
            }
        )


def _output(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def _advertised_apps_from_fixtures() -> set[str]:
    capabilities_payload = _json(FOUNDATION_CAPABILITIES_FIXTURE)
    advertised = {str(item) for item in capabilities_payload["capabilities"]}
    advertised.update(
        str(entry["capability"])
        for entry in capabilities_payload["entries"]
        if isinstance(entry, Mapping)
    )
    for row in _json(FOUNDATION_RAW_FIXTURE):
        advertised.update(str(item) for item in row.get("capabilities", []))
    for document in _json(ORCHESTRATOR_DISCOVERY_FIXTURE):
        for runner in document.get("runners", []):
            advertised.add(str(runner["app"]))
    return advertised


def _record_by_app() -> dict[str, dict[str, Any]]:
    return {str(record["app"]): record for record in _profile_records()}


def _extension_record_by_app() -> dict[str, dict[str, Any]]:
    return {str(record["app"]): record for record in _extension_profile_records()}
