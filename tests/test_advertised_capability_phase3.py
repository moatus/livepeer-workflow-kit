"""Phase 3 advertised-capability interface profile sweep coverage."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    FOUNDATION_SEARCH_SCHEMA_VERSION,
    INTERFACE_PROFILE_SCHEMA_VERSION,
    CapabilityManifestEntry,
    FoundationDiscoveryFeeds,
    FoundationSearchResponse,
    build_capability_registry,
)

jsonschema = pytest.importorskip("jsonschema")

ROOT = Path(__file__).resolve().parents[1]
PROFILE_SCHEMA = ROOT / "schemas/capabilities/interface_profile.v1.json"
MANIFEST_ROOT = ROOT / "capability-manifests"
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


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _profile_records() -> list[dict[str, Any]]:
    records = []
    for path in sorted(MANIFEST_ROOT.glob("*.json")):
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
                "attempted": 1,
                "documents": 1,
                "errors": 0,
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
    for document in _json(ORCHESTRATOR_DISCOVERY_FIXTURE):
        for runner in document.get("runners", []):
            advertised.add(str(runner["app"]))
    return advertised


def _record_by_app() -> dict[str, dict[str, Any]]:
    return {str(record["app"]): record for record in _profile_records()}


def test_interface_profile_records_validate_and_cover_fixture_advertisements() -> None:
    schema = _json(PROFILE_SCHEMA)
    validator = jsonschema.Draft202012Validator(schema)
    records = _profile_records()

    assert {record["recordType"] for record in records} == {
        "profile",
        "research_failed",
    }
    for record in records:
        validator.validate(record)

    by_app = _record_by_app()
    assert _advertised_apps_from_fixtures() <= set(by_app)
    assert sum(record["recordType"] == "profile" for record in records) == 1
    assert sum(record["recordType"] == "research_failed" for record in records) == 2
    assert all(record["verification"]["status"] == "unverified" for record in records)
    assert all(record["sweep"]["networkUsed"] is False for record in records)


def test_interface_profile_records_do_not_carry_secrets_routes_or_tier_fields() -> None:
    forbidden_keys = {
        "authorization",
        "credential",
        "credentials",
        "password",
        "private_key",
        "secret",
        "signer",
        "testing_tier",
        "t2_eligible",
    }
    forbidden_value_fragments = (
        "LIVEPEER_",
        "Bearer ",
        "https://orch",
        "https://runner",
        ":8935",
        "testing_tier",
        "t2_eligible",
    )

    def visit(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, nested in value.items():
                assert str(key).lower() not in forbidden_keys
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)
        elif isinstance(value, str):
            for fragment in forbidden_value_fragments:
                assert fragment not in value

    for record in _profile_records():
        visit(record)


def test_registry_loads_profiles_and_research_failed_records() -> None:
    registry = build_capability_registry(
        runners_path=None,
        include_block_metadata=False,
        environ={},
        gateway_configured=False,
    )

    vllm = registry.search(capability="vllm/qwen3-coder-30b")[0]
    rembg = registry.search(capability="rembg-bg-remove")[0]

    assert vllm.api_profile_id == "openai.chat-completions@v1"
    assert vllm.metadata["interface_profile"]["verification"] == {
        "status": "unverified"
    }
    assert vllm.metadata["interface_profile"]["request"]["contentType"] == (
        "application/json"
    )
    assert rembg.metadata["research_failed"]["verification"] == {
        "status": "unverified"
    }
    assert len(rembg.metadata["research_failed"]["attempts"]) >= 3


def test_search_surfaces_typed_profile_and_research_failed_statuses(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(["search", "--json"])
    output = _output(capsys)

    assert rc == 0
    items = {
        (item["capability"], item["offering"]): item
        for item in output["items"]
    }
    vllm = items[
        ("vllm/qwen3-coder-30b", "vllm-qwen3-coder-30b-sdk-canary")
    ]
    rembg = items[("rembg-bg-remove", "rembg-bg-remove")]
    transcode = items[("transcode/ffmpeg", "default")]

    assert vllm["coverage_status"] == "typed_block"
    assert vllm["interface_profile"]["verification_status"] == "unverified"
    assert rembg["coverage_status"] == "research_failed"
    assert rembg["catalog_access"]["attempts"] >= 3
    assert transcode["coverage_status"] == "research_failed"
    assert output["coverage_summary"]["typed_block"] >= 1
    assert output["coverage_summary"]["research_failed"] == 2
    assert {
        item["coverage_status"] for item in output["advertised_gaps"]
    } == {"research_failed"}


def test_capabilities_catalog_surfaces_profile_verification_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["capabilities", "--offline", "--json"])
    output = _output(capsys)

    assert rc == 0
    items = {
        (item["capability"], item["offering"]): item
        for item in output["result"]["manifest"]["items"]
    }
    vllm = items[
        ("vllm/qwen3-coder-30b", "vllm-qwen3-coder-30b-sdk-canary")
    ]
    rembg = items[("rembg-bg-remove", "rembg-bg-remove")]

    assert vllm["interface_profile"]["verification_status"] == "unverified"
    assert vllm["coverage_status"] == "typed_block"
    assert rembg["interface_profile"]["record_type"] == "research_failed"
    assert rembg["coverage_status"] == "research_failed"


def test_profile_only_catalog_access_is_distinct_from_typed_block() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="example/profile-only",
            offering="example-profile-only",
            tasks=("example.task",),
            transports=("gateway-sdk-json",),
            providers=("gateway_sdk",),
            sources=("foundation", "local_manifest"),
            configured=False,
            provider_availability={"gateway_sdk": False},
            api_profile_id="example.profile-json@1",
            metadata={
                "interface_profile": {
                    "record_type": "profile",
                    "app": "example/profile-only",
                    "mode": "single-shot",
                    "apiProfileId": "example.profile-json@1",
                    "offeringId": "example-profile-only",
                    "request": {"contentType": "application/json", "schema": {"type": "object"}},
                    "response": {"contentType": "application/json", "schema": {"type": "object"}},
                    "verification": {"status": "unverified"},
                },
                "gateway_sdk": {
                    "expected_execution_mode": "single_shot",
                    "application_contract": {
                        "request_media_type": "application/json"
                    },
                },
            },
        )
    )

    assert item["coverage_status"] == "profile_only"
    assert item["catalog_access"] == {
        "status": "profile_only",
        "executable": False,
        "block_type": "roboflow_livepeer_blocks/livepeer_gateway_call@v1",
        "profile_available": True,
        "verification_status": "unverified",
        "reason": "gateway_sdk_not_configured",
    }


def test_describe_block_surfaces_profile_verification_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", GENERIC_GATEWAY_CALL, "--json"])
    output = _output(capsys)
    catalog = output["result"]["block"]["interface_profile_catalog"]

    assert rc == 0
    assert catalog["count"] == 3
    assert catalog["verified_count"] == 0
    assert catalog["unverified_count"] == 1
    assert catalog["research_failed_count"] == 2
    assert {
        (item["record_type"], item["verification_status"])
        for item in catalog["items"]
    } == {("profile", "unverified"), ("research_failed", "unverified")}


def test_interface_profile_freshness_structural_check_has_no_age_rejection(
    tmp_path: Path,
) -> None:
    profile = _record_by_app()["vllm/qwen3-coder-30b"]
    verified = json.loads(json.dumps(profile))
    verified["verification"] = {"status": "verified", "verified": "2000-01-01"}
    (tmp_path / "old-but-valid-profile.json").write_text(
        json.dumps(verified),
        encoding="utf-8",
    )

    registry = build_capability_registry(
        runners_path=None,
        include_block_metadata=False,
        capability_manifests_path=tmp_path,
        environ={},
        gateway_configured=True,
    )
    item = cli._capability_cli_item(registry.search(capability="vllm/qwen3-coder-30b")[0])

    assert item["interface_profile"]["verification_status"] == "verified"
    assert item["interface_profile"]["verified"] == "2000-01-01"
    assert "stale" not in json.dumps(item["catalog_access"]).lower()

    registry_source = (ROOT / "livepeer_roboflow/capabilities/registry.py").read_text(
        encoding="utf-8"
    )
    profile_section = registry_source.split("def _interface_profile_entry", 1)[1].split(
        "def build_capability_registry", 1
    )[0]
    for forbidden in ("max_age", "freshness", "stale", "timedelta", "utcnow"):
        assert forbidden not in profile_section
