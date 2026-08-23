"""Interface profile loading, validation, and capability catalog projection."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Mapping

import jsonschema
import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import registry as registry_module
from livepeer_roboflow.capabilities import (
    FOUNDATION_SEARCH_SCHEMA_VERSION,
    INTERFACE_PROFILE_SCHEMA_VERSION,
    CapabilityManifestEntry,
    FoundationDiscoveryFeeds,
    FoundationSearchResponse,
    build_capability_registry,
)
from livepeer_roboflow.capabilities.text_completion import (
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_RESPONSE_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionApplicationContract,
    TextCompletionProfileError,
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


def test_interface_profile_records_validate_and_cover_offline_fixture_baseline_advertisements() -> None:
    schema = _json(PROFILE_SCHEMA)
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    records = _profile_records()

    assert {record["recordType"] for record in records} == {
        "profile",
        "research_failed",
    }
    for record in records:
        validator.validate(record)
        if record["recordType"] == "profile":
            jsonschema.Draft202012Validator.check_schema(
                record["request"]["schema"]
            )
            jsonschema.Draft202012Validator.check_schema(
                record["response"]["schema"]
            )
            jsonschema.Draft202012Validator(record["request"]["schema"]).validate(
                record["workedExample"]["request"]["payload"]
            )
            jsonschema.Draft202012Validator(record["response"]["schema"]).validate(
                record["workedExample"]["response"]["payload"]
            )

    by_app = _record_by_app()
    extension_by_app = _extension_record_by_app()
    advertised = _advertised_apps_from_fixtures()
    assert len(advertised) == 33
    assert {
        "streamdiffusion-sdxl",
        "streamdiffusion-sdxl-v2v",
        "wan22-ti2v",
        "image-generation/black-forest-labs/FLUX.1-dev",
        "flux-schnell-t2i",
        "moatus/audio-diarized-transcription",
        "moatus/audio-diarized-transcription-stream",
        "moatus/florence-2-large",
        "real-esrgan-upscale",
        "sam3",
        "livepeer-example/hello-world",
    } <= advertised
    assert "rembg-bg-remove" not in advertised
    assert EXTENSION_OWNED_BASELINE_APPS <= set(extension_by_app)
    for app in EXTENSION_OWNED_BASELINE_APPS:
        assert extension_by_app[app]["recordType"] == "profile"
        validator.validate(extension_by_app[app])
    assert advertised - EXTENSION_OWNED_BASELINE_APPS <= set(by_app)
    assert sum(record["recordType"] == "profile" for record in records) >= 1
    assert sum(record["recordType"] == "research_failed" for record in records) >= 37
    verified = [
        record
        for record in records
        if record["verification"]["status"] == "verified"
    ]
    assert all(record["mode"] == "single-shot" for record in verified)
    assert all(record["sweep"]["networkUsed"] is True for record in records)
    assert all(
        "2026-08-19T18:15Z" in str(record["sweep"]["source"])
        for record in records
    )


def test_orchestrator_fixture_matches_configured_raw_feed_selection() -> None:
    raw = _json(FOUNDATION_RAW_FIXTURE)
    expected_attempts = [
        str(row["address"]).rstrip("/") + "/discovery"
        for row in sorted(raw, key=lambda row: (-float(row["score"]), str(row["address"])))[:5]
    ]
    documents = _json(ORCHESTRATOR_DISCOVERY_FIXTURE)
    document_addresses = {str(document["address"]).rstrip("/") for document in documents}

    assert "http://154.61.61.108:8787/discovery" in expected_attempts
    assert "https://apps.pon-eth.com:8935/discovery" not in expected_attempts
    assert document_addresses == {
        "http://154.61.61.108:8787",
        "https://ai-orch.transcode.ninja:48936",
    }
    assert {
        runner["app"]
        for document in documents
        for runner in document["runners"]
    } <= _advertised_apps_from_fixtures()


def test_interface_profile_verification_policy_requires_probe_provenance() -> None:
    schema = _json(PROFILE_SCHEMA)
    validator = jsonschema.Draft202012Validator(schema)
    records = _profile_records()

    for record in records:
        if record["verification"]["status"] != "verified":
            continue
        assert record["recordType"] == "profile"
        assert any(
            item.get("method") == "probe"
            for item in record.get("provenance", [])
            if isinstance(item, Mapping)
        )

    invalid_verified = json.loads(
        json.dumps(_record_by_app()["vllm/qwen3-coder-30b"])
    )
    invalid_verified["provenance"] = [
        item
        for item in invalid_verified["provenance"]
        if item.get("method") != "probe"
    ]
    invalid_verified["verification"] = {
        "status": "verified",
        "verified": "2026-08-19",
    }
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(invalid_verified)

    invalid_research = json.loads(json.dumps(_record_by_app()["streamdiffusion-sdxl"]))
    invalid_research["verification"] = {
        "status": "verified",
        "verified": "2026-08-19",
    }
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(invalid_research)


def test_vllm_verified_response_schema_accepts_live_nullable_content_reasoning() -> None:
    profile = _record_by_app()["vllm/qwen3-coder-30b"]
    response_payload = profile["workedExample"]["response"]["payload"]

    assert profile["verification"] == {
        "status": "verified",
        "verified": "2026-08-20",
    }
    assert response_payload["model"] == "qwen3.8-27b"
    assert response_payload["choices"][0]["finish_reason"] == "length"
    assert response_payload["choices"][0]["message"] == {
        "role": "assistant",
        "content": None,
        "reasoning": "The user",
    }
    assert response_payload["usage"] == {
        "prompt_tokens": 44,
        "completion_tokens": 2,
        "total_tokens": 46,
    }
    jsonschema.Draft202012Validator(profile["response"]["schema"]).validate(
        response_payload
    )
    assert profile["networkBinding"]["extra"]["cost"] == {
        "authorizedWei": "42455773258",
        "paidWei": "unknown",
        "usd": "unknown",
    }
    assert profile["networkBinding"]["extra"]["latestProbe"]["maxPriceWei"] == (
        "100000000000000"
    )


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

    vllm_entries = registry.search(offering="vllm-qwen3-coder-30b-sdk-canary")
    assert len(vllm_entries) == 1
    vllm = vllm_entries[0]
    rembg = registry.search(offering="rembg-bg-remove")[0]
    hello = registry.search(capability="livepeer-example/hello-world")[0]

    assert vllm.api_profile_id == "openai.chat-completions@v1"
    assert vllm.metadata["interface_profile"]["app"] == "vllm/qwen3-coder-30b"
    assert vllm.metadata["interface_profile"]["verification"] == {
        "status": "verified",
        "verified": "2026-08-20",
    }
    assert vllm.metadata["interface_profile"]["request"]["contentType"] == (
        "application/json"
    )
    assert vllm.metadata["interface_profile"]["request"]["path"] == (
        "/v1/chat/completions"
    )
    assert vllm.metadata["operation"]["requestPath"] == "/v1/chat/completions"
    assert vllm.metadata["gateway_sdk"]["application_contract"]["request_path"] == (
        "/v1/chat/completions"
    )
    contract = TextCompletionApplicationContract.from_entry(vllm)
    assert contract.application == "vllm/qwen3-coder-30b"
    assert contract.request_model == "qwen3-coder-30b"
    assert vllm.runner_app == "vllm/qwen3-coder-30b"
    assert vllm.metadata["gateway_sdk"]["application_contract"][
        "model_binding"
    ] == "served_model"
    assert rembg.metadata["interface_profile"]["verification"] == {
        "status": "unverified"
    }
    assert rembg.metadata["interface_profile"]["app"] == "rembg-bg-remove"
    assert rembg.providers == ("gateway_sdk",)
    assert rembg.transports == ("gateway-sdk-json",)
    assert "driver-owned-media" in rembg.features
    assert hello.metadata["interface_profile"]["verification"] == {
        "status": "unverified",
    }
    assert hello.metadata["interface_profile"]["networkBinding"]["extra"]["cost"] == {
        "authorizedWei": "0",
        "paidWei": "unknown",
        "usd": "unknown",
    }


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
    vllm_matches = [
        item
        for item in output["items"]
        if item["offering"] == "vllm-qwen3-coder-30b-sdk-canary"
        and (
            item["capability"] == "vllm/qwen3-coder-30b"
            or item.get("interface_profile", {}).get("app")
            == "vllm/qwen3-coder-30b"
        )
    ]
    assert len(vllm_matches) == 1
    vllm = vllm_matches[0]
    rembg = items[("image.background_removal", "rembg-bg-remove")]
    hello = items[("livepeer-example/hello-world", "livepeer-example/hello-world")]
    transcode = items[("transcode/ffmpeg", "transcode/ffmpeg")]

    assert vllm["coverage_status"] == "typed_block"
    assert vllm["interface_profile"]["verification_status"] == "verified"
    assert rembg["coverage_status"] == "typed_block"
    assert rembg["catalog_access"]["executable"] is False
    assert rembg["catalog_access"]["reason"] == "provider_transport_failed"
    assert hello["coverage_status"] == "profile_only"
    assert hello["interface_profile"]["verification_status"] == "unverified"
    assert hello["catalog_access"]["executable"] is False
    assert hello["catalog_access"]["reason"] == (
        "profile_not_supported_by_generic_gateway_call"
    )
    assert transcode["coverage_status"] == "profile_only"
    assert transcode["interface_profile"]["verification_status"] == "unverified"
    assert transcode["catalog_access"]["executable"] is False
    assert transcode["catalog_access"]["reason"] == (
        "profile_not_supported_by_generic_gateway_call"
    )
    assert output["coverage_summary"]["typed_block"] >= 1
    assert output["coverage_summary"]["research_failed"] >= 20
    assert sum(output["coverage_summary"].values()) == output["count"]
    advertised_gap_apps = {
        item["offering"]
        for item in output["advertised_gaps"]
        if item["coverage_status"] == "advertised_gap"
    }
    assert advertised_gap_apps == EXTENSION_OWNED_BASELINE_APPS
    assert advertised_gap_apps <= set(_extension_record_by_app())
    assert {
        item["coverage_status"] for item in output["advertised_gaps"]
    } == {"advertised_gap", "profile_only", "research_failed"}


def test_capabilities_catalog_surfaces_profile_verification_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["capabilities", "--offline", "--json"])
    output = _output(capsys)

    assert rc == 0
    items = output["result"]["manifest"]["items"]
    vllm_items = [
        item
        for item in items
        if item.get("interface_profile", {}).get("app") == "vllm/qwen3-coder-30b"
        and item["offering"] == "vllm-qwen3-coder-30b-sdk-canary"
    ]
    assert len(vllm_items) == 1
    vllm = vllm_items[0]
    by_key = {(item["capability"], item["offering"]): item for item in items}
    rembg = by_key[("image.background_removal", "rembg-bg-remove")]

    assert vllm["interface_profile"]["verification_status"] == "verified"
    assert vllm["interface_profile"]["request_path"] == "/v1/chat/completions"
    assert vllm["coverage_status"] == "typed_block"
    assert vllm["capability"] == "text.completion"
    assert vllm["compatibility_status"] != "incompatible"
    assert vllm["catalog_access"]["reason"] != "sdk_application_contract_mismatch"
    assert rembg["interface_profile"]["record_type"] == "profile"
    assert rembg["coverage_status"] == "typed_block"


def test_capabilities_and_search_surface_vllm_schema_example_and_caveats(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for command in (
        ["capabilities", "--offline", "--json"],
        [
            "search",
            "--offline",
            "--offering",
            "vllm-qwen3-coder-30b-sdk-canary",
            "--json",
        ],
    ):
        rc = cli.main(command)
        output = _output(capsys)
        items = (
            output["result"]["manifest"]["items"]
            if command[0] == "capabilities"
            else output["items"]
        )
        vllm_items = [
            item
            for item in items
            if item.get("interface_profile", {}).get("app") == "vllm/qwen3-coder-30b"
        ]

        assert rc == 0
        assert len(vllm_items) == 1
        profile = vllm_items[0]["interface_profile"]
        worked_response = profile["worked_example"]["response"]["payload"]
        response_schema = profile["response_schema"]
        worked_request = profile["worked_example"]["request"]["payload"]
        request_schema = profile["request_schema"]

        assert worked_response["choices"][0]["message"]["content"] is None
        assert worked_response["choices"][0]["finish_reason"] == "length"
        assert worked_request["max_tokens"] == 2
        jsonschema.Draft202012Validator.check_schema(request_schema)
        jsonschema.Draft202012Validator.check_schema(response_schema)
        jsonschema.Draft202012Validator(request_schema).validate(worked_request)
        jsonschema.Draft202012Validator(response_schema).validate(worked_response)
        assert any("max_tokens=2" in caveat for caveat in profile["caveats"])
        assert any("raw OpenAI-compatible" in caveat for caveat in profile["caveats"])
        assert any(
            "not a successful non-null typed livepeer_text_completion@v1 output"
            in caveat
            for caveat in profile["caveats"]
        )
        assert profile["verification_scope"].startswith("Verified evidence covers the raw")
        assert profile["latest_probe"]["sdkBranch"] == "feat/caller-spend-ceilings"
        assert profile["latest_probe"]["sdkCommit"] == "859eeed"
        assert "sdkPath" not in json.dumps(vllm_items[0])
        assert "/home/mav/" not in json.dumps(vllm_items[0])


def test_public_projection_preserves_runner_word_summaries_and_null_values() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="example/runner-caveat",
            offering="example-runner-caveat",
            tasks=("example.task",),
            transports=("gateway-sdk-json",),
            providers=("gateway_sdk",),
            sources=("local_manifest",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="example.profile@1",
            metadata={
                "interface_profile": {
                    "record_type": "profile",
                    "app": "example/runner-caveat",
                    "mode": "single-shot",
                    "apiProfileId": "example.profile@1",
                    "offeringId": "example-runner-caveat",
                    "request": {
                        "contentType": "application/json",
                        "schema": {"type": "object"},
                    },
                    "response": {
                        "contentType": "application/json",
                        "schema": {
                            "type": "object",
                            "properties": {
                                "content": {"type": ["string", "null"]},
                            },
                        },
                    },
                    "workedExample": {
                        "request": {
                            "contentType": "application/json",
                            "payload": {},
                        },
                        "response": {
                            "contentType": "application/json",
                            "payload": {"content": None},
                        },
                    },
                    "networkBinding": {
                        "extra": {
                            "latestProbe": {
                                "sdkPath": "/home/mav/private-sdk/src",
                                "sdkBranch": "portable-branch",
                            },
                            "caveats": [
                                "runner caveat must survive public projection",
                            ],
                        },
                    },
                    "provenance": [
                        {
                            "method": "probe",
                            "summary": "runner rejected one model before the corrected probe",
                        }
                    ],
                    "verification": {"status": "unverified"},
                },
                "runner_url": "https://legacy-runner.invalid/app",
            },
        )
    )

    profile = item["interface_profile"]
    assert profile["worked_example"]["response"]["payload"]["content"] is None
    assert profile["provenance"][0]["summary"] == (
        "runner rejected one model before the corrected probe"
    )
    assert profile["caveats"] == ["runner caveat must survive public projection"]
    serialized = json.dumps(item)
    assert "legacy-runner.invalid" not in serialized
    assert "sdkPath" not in serialized
    assert "/home/mav/private-sdk" not in serialized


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


def test_api_profile_only_summary_does_not_imply_profile_presence() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="audio.transcription",
            offering="livepeer-realtime-transcription",
            tasks=("transcribe",),
            transports=("websocket",),
            providers=("gateway_sdk",),
            sources=("local_manifest",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="livepeer.realtime-transcription.websocket.v1",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "persistent",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )

    assert item["interface_profile"]["record_type"] == "api_profile_only"
    assert item["catalog_access"]["status"] == "typed_block"
    assert item["catalog_access"]["profile_available"] is False
    assert item["catalog_access"]["verification_status"] == ""


def test_research_failed_does_not_override_later_typed_block_coverage() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="gateway.call",
            offering="gateway.call",
            tasks=("gateway.call",),
            providers=("gateway_sdk",),
            sources=("foundation", "local_manifest"),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="livepeer.gateway-call.single-shot-json@v1",
            metadata={
                "block_type": GENERIC_GATEWAY_CALL,
                "research_failed": {
                    "record_type": "research_failed",
                    "app": "gateway.call",
                    "mode": "single-shot",
                    "offeringId": "gateway.call",
                    "attempts": [{"method": "source", "summary": "old failure"}],
                    "verification": {"status": "unverified"},
                },
            },
        )
    )

    assert item["catalog_access"]["status"] == "typed_block"
    assert item["catalog_access"]["block_type"] == GENERIC_GATEWAY_CALL
    assert item["coverage_status"] == "typed_block"


def test_advertised_gap_status_surfaces_advertised_app_without_record() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="example/uncovered",
            offering="example-uncovered",
            sources=("foundation",),
            configured=False,
            provider_availability={"gateway_sdk": False},
            availability={"status": "advertised"},
        )
    )

    assert item["coverage_status"] == "advertised_gap"
    assert item["catalog_access"]["reason"] == (
        "no_installed_typed_block_or_interface_profile"
    )


def test_describe_block_surfaces_profile_verification_summary(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", GENERIC_GATEWAY_CALL, "--json"])
    output = _output(capsys)
    catalog = output["result"]["block"]["interface_profile_catalog"]

    assert rc == 0
    assert catalog["count"] >= 30
    assert catalog["verified_count"] == sum(
        1
        for item in catalog["items"]
        if item["record_type"] == "profile"
        and item["verification_status"] == "verified"
    )
    assert catalog["unverified_count"] >= 1
    assert catalog["research_failed_count"] >= 20
    qwen = [
        item
        for item in catalog["items"]
        if item["app"] == "vllm/qwen3-coder-30b"
    ][0]
    assert qwen["request_path"] == "/v1/chat/completions"
    assert qwen["verification_status"] == "verified"
    assert {
        (item["record_type"], item["verification_status"])
        for item in catalog["items"]
    } <= {
        ("profile", "verified"),
        ("profile", "unverified"),
        ("research_failed", "unverified"),
    }
    persistent = {
        item["app"]: item
        for item in catalog["items"]
        if item["app"]
        in {
            "livepeer-example/hello-world",
            "livepeer-example/flux-klein",
            "transcode/ffmpeg",
        }
    }
    assert persistent
    assert all(item["verification_status"] == "unverified" for item in persistent.values())


def test_interface_profile_freshness_structural_check_has_no_age_rejection(
    tmp_path: Path,
) -> None:
    profile = _record_by_app()["vllm/qwen3-coder-30b"]
    verified = json.loads(json.dumps(profile))
    verified["verification"] = {"status": "verified", "verified": "2000-01-01"}
    verified["provenance"].append(
        {
            "method": "probe",
            "summary": "Synthetic loader fixture for verifying old profile dates are not rejected by age.",
        }
    )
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

    scanned_sections = {
        "registry_profile_loader": (
            ROOT / "livepeer_roboflow/capabilities/registry.py"
        )
        .read_text(encoding="utf-8")
        .split("def _interface_profile_entry", 1)[1]
        .split("def build_capability_registry", 1)[0],
        "cli_capability_projection": (
            ROOT / "livepeer_roboflow/cli.py"
        )
        .read_text(encoding="utf-8")
        .split("# capability discovery / search", 1)[1]
        .split("# workflow authoring / build", 1)[0],
        "block_catalog_projection": (
            ROOT / "livepeer_roboflow/block_catalog.py"
        ).read_text(encoding="utf-8"),
    }
    for name, source in scanned_sections.items():
        lowered = source.lower()
        for forbidden in ("max_age", "freshness", "stale", "timedelta", "utcnow"):
            assert forbidden not in lowered, name


def test_interface_profile_loader_rejects_malformed_profile_schema(
    tmp_path: Path,
) -> None:
    malformed = json.loads(json.dumps(_record_by_app()["vllm/qwen3-coder-30b"]))
    malformed["request"]["schema"] = {"type": "definitely-not-a-json-type"}
    (tmp_path / "bad-profile.json").write_text(
        json.dumps(malformed),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="request\\.schema failed JSON Schema"):
        build_capability_registry(
            runners_path=None,
            include_block_metadata=False,
            capability_manifests_path=tmp_path,
            environ={},
            gateway_configured=False,
        )


@pytest.mark.parametrize("request_path", ["/", "/v1/chat/completions", "/x.y_z~a"])
def test_interface_profile_schema_accepts_driver_compatible_request_paths(
    request_path: str,
) -> None:
    schema = _json(PROFILE_SCHEMA)
    profile = json.loads(json.dumps(_record_by_app()["vllm/qwen3-coder-30b"]))
    profile["request"]["path"] = request_path
    profile["workedExample"]["request"]["path"] = request_path

    jsonschema.Draft202012Validator(schema).validate(profile)


@pytest.mark.parametrize(
    "request_path",
    [
        "https://evil.invalid/x",
        "/x?y=1",
        "/../../admin",
        "/x\\y",
        "not-a-path",
        "//evil",
        "/v1/",
    ],
)
def test_interface_profile_schema_rejects_invalid_request_paths(
    request_path: str,
) -> None:
    schema = _json(PROFILE_SCHEMA)
    profile = json.loads(json.dumps(_record_by_app()["vllm/qwen3-coder-30b"]))
    profile["request"]["path"] = request_path
    profile["workedExample"]["request"]["path"] = request_path

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(profile)


@pytest.mark.parametrize(
    "request_path",
    [
        "https://evil.invalid/x",
        "/x?y=1",
        "/../../admin",
        "/x\\y",
        "not-a-path",
        "//evil",
        "/v1/",
    ],
)
def test_interface_profile_loader_rejects_hostile_request_paths(
    tmp_path: Path,
    request_path: str,
) -> None:
    profile = json.loads(json.dumps(_record_by_app()["vllm/qwen3-coder-30b"]))
    profile["request"]["path"] = request_path
    profile["workedExample"]["request"]["path"] = request_path
    (tmp_path / "hostile-profile.json").write_text(
        json.dumps(profile),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="failed schema validation|request\\.path invalid"):
        build_capability_registry(
            runners_path=None,
            include_block_metadata=False,
            capability_manifests_path=tmp_path,
            environ={},
            gateway_configured=False,
        )


@pytest.mark.parametrize(
    "request_path",
    [
        "https://evil.invalid/x",
        "/x?y=1",
        "/../../admin",
        "/x\\y",
        "not-a-path",
        "//evil",
        "/v1/",
    ],
)
def test_text_completion_contract_rejects_hostile_catalog_request_paths(
    request_path: str,
) -> None:
    entry = CapabilityManifestEntry(
        capability=TEXT_COMPLETION_TASK,
        offering="vllm-qwen3-coder-30b-sdk-canary",
        tasks=(TEXT_COMPLETION_TASK,),
        transports=("gateway-sdk-json",),
        providers=("gateway_sdk",),
        sources=("local_manifest",),
        runner_app="vllm/qwen3-coder-30b",
        configured=True,
        provider_availability={"gateway_sdk": True},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={
            "gateway_sdk": {
                "application_contract": {
                    "task": TEXT_COMPLETION_TASK,
                    "application": "vllm/qwen3-coder-30b",
                    "method": "POST",
                    "path_binding": "discovery_runner_url",
                    "request_path": request_path,
                    "request_media_type": "application/json",
                    "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
                    "response_media_type": "application/json",
                    "response_profile": TEXT_COMPLETION_RESPONSE_PROFILE,
                    "model_binding": "application",
                    "streaming": False,
                }
            }
        },
    )

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(entry)

    assert exc_info.value.code == "gateway_request_path_invalid"


def _text_completion_entry_for_contract(
    contract: Mapping[str, Any],
    *,
    conflicts: tuple[Mapping[str, Any], ...] = (),
) -> CapabilityManifestEntry:
    return CapabilityManifestEntry(
        capability=TEXT_COMPLETION_TASK,
        offering="vllm-qwen3-coder-30b-sdk-canary",
        tasks=(TEXT_COMPLETION_TASK,),
        transports=("gateway-sdk-json",),
        providers=("gateway_sdk",),
        sources=("local_manifest",),
        runner_app="vllm/qwen3-coder-30b",
        configured=True,
        provider_availability={"gateway_sdk": True},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={"gateway_sdk": {"application_contract": dict(contract)}},
        conflicts=conflicts,
    )


def _valid_text_completion_contract() -> dict[str, Any]:
    return {
        "task": TEXT_COMPLETION_TASK,
        "application": "vllm/qwen3-coder-30b",
        "method": "POST",
        "path_binding": "discovery_runner_url",
        "request_path": "/v1/chat/completions",
        "request_media_type": "application/json",
        "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
        "response_media_type": "application/json",
        "response_profile": TEXT_COMPLETION_RESPONSE_PROFILE,
        "streaming": False,
    }


def test_text_completion_contract_application_binding_sends_application_model() -> None:
    contract = _valid_text_completion_contract()
    contract["model_binding"] = "application"

    parsed = TextCompletionApplicationContract.from_entry(
        _text_completion_entry_for_contract(contract)
    )

    assert parsed.request_model == "vllm/qwen3-coder-30b"


@pytest.mark.parametrize("served_model", ["", "   "])
def test_text_completion_contract_served_model_binding_requires_model(
    served_model: str,
) -> None:
    contract = _valid_text_completion_contract()
    contract["model_binding"] = "served_model"
    contract["served_model"] = served_model

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(
            _text_completion_entry_for_contract(contract)
        )

    assert exc_info.value.code == "sdk_application_contract_incompatible"


def test_text_completion_contract_rejects_unknown_model_binding() -> None:
    contract = _valid_text_completion_contract()
    contract["model_binding"] = "backend_model"

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(
            _text_completion_entry_for_contract(contract)
        )

    assert exc_info.value.code == "sdk_application_contract_incompatible"


def test_text_completion_contract_requires_explicit_model_binding() -> None:
    contract = _valid_text_completion_contract()

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(
            _text_completion_entry_for_contract(contract)
        )

    assert exc_info.value.code == "sdk_application_contract_incompatible"


def test_text_completion_contract_rejects_served_model_with_application_binding() -> None:
    contract = _valid_text_completion_contract()
    contract["model_binding"] = "application"
    contract["served_model"] = "qwen3-coder-30b"

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(
            _text_completion_entry_for_contract(contract)
        )

    assert exc_info.value.code == "sdk_application_contract_incompatible"


def test_text_completion_contract_rejects_divergent_duplicate_served_model() -> None:
    contract = _valid_text_completion_contract()
    contract["model_binding"] = "served_model"
    contract["served_model"] = "qwen3-coder-30b"

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(
            _text_completion_entry_for_contract(
                contract,
                conflicts=(
                    {
                        "field": (
                            "metadata.gateway_sdk.application_contract.served_model"
                        )
                    },
                ),
            )
        )

    assert exc_info.value.code == "sdk_application_contract_mismatch"


def test_local_manifest_loader_flags_divergent_duplicate_served_model(
    tmp_path: Path,
) -> None:
    manifest = _json(MANIFEST_ROOT / "gateway-sdk-text-completion.json")
    profile = _json(MANIFEST_ROOT / "vllm-qwen3-coder-30b.interface-profile.json")
    manifest["gateway_sdk"]["application_contract"]["served_model"] = (
        "divergent-model"
    )
    (tmp_path / "gateway-sdk-text-completion.json").write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )
    (tmp_path / "vllm-qwen3-coder-30b.interface-profile.json").write_text(
        json.dumps(profile),
        encoding="utf-8",
    )

    registry = build_capability_registry(
        runners_path=None,
        include_block_metadata=False,
        capability_manifests_path=tmp_path,
        environ={},
        gateway_configured=True,
    )
    entry = registry.search(offering="vllm-qwen3-coder-30b-sdk-canary")[0]

    with pytest.raises(TextCompletionProfileError) as exc_info:
        TextCompletionApplicationContract.from_entry(entry)

    assert exc_info.value.code == "sdk_application_contract_mismatch"


def test_profile_served_model_prefers_network_binding_constraints() -> None:
    request = {
        "schema": {
            "properties": {
                "model": {
                    "default": "schema-default",
                    "const": "schema-const",
                }
            }
        }
    }
    network_binding = {
        "constraints": {
            "servedModel": "constraint-served",
            "openaiModel": "constraint-openai",
        }
    }

    assert (
        registry_module._profile_served_model(
            request=request,
            network_binding=network_binding,
        )
        == "constraint-served"
    )


def test_profile_served_model_falls_back_to_schema_and_empty() -> None:
    request = {
        "schema": {
            "properties": {
                "model": {
                    "default": "schema-default",
                    "const": "schema-const",
                }
            }
        }
    }

    assert (
        registry_module._profile_served_model(
            request=request,
            network_binding={},
        )
        == "schema-default"
    )
    assert (
        registry_module._profile_served_model(
            request={"schema": {"properties": {}}},
            network_binding={},
        )
        == ""
    )


def test_interface_profile_loader_rejects_verified_without_probe(
    tmp_path: Path,
) -> None:
    dishonest = json.loads(json.dumps(_record_by_app()["vllm/qwen3-coder-30b"]))
    dishonest["provenance"] = [
        item for item in dishonest["provenance"] if item.get("method") != "probe"
    ]
    dishonest["verification"] = {
        "status": "verified",
        "verified": "2026-08-19",
    }
    (tmp_path / "dishonest-profile.json").write_text(
        json.dumps(dishonest),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="failed schema validation"):
        build_capability_registry(
            runners_path=None,
            include_block_metadata=False,
            capability_manifests_path=tmp_path,
            environ={},
            gateway_configured=False,
        )


def test_interface_profile_loader_rejects_verified_research_failed(
    tmp_path: Path,
) -> None:
    dishonest = json.loads(json.dumps(_record_by_app()["streamdiffusion-sdxl"]))
    dishonest["verification"] = {
        "status": "verified",
        "verified": "2026-08-19",
    }
    (tmp_path / "dishonest-research-failed.json").write_text(
        json.dumps(dishonest),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="failed schema validation"):
        build_capability_registry(
            runners_path=None,
            include_block_metadata=False,
            capability_manifests_path=tmp_path,
            environ={},
            gateway_configured=False,
        )
