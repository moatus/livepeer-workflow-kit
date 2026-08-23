"""Interface profile catalog and CLI projection tests."""


from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import jsonschema
import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import registry as registry_module
from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
    FoundationDiscoveryFeeds,
    build_capability_registry,
)
from livepeer_roboflow.capabilities.text_completion import (
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_RESPONSE_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionApplicationContract,
    TextCompletionProfileError,
)
from tests.support.interface_profiles import (
    EXTENSION_OWNED_BASELINE_APPS,
    FOUNDATION_CAPABILITIES_FIXTURE,
    FOUNDATION_RAW_FIXTURE,
    GENERIC_GATEWAY_CALL,
    INTERFACE_PROFILE_SCHEMA_VERSION,
    MANIFEST_ROOT,
    MOATUS_PLUGIN_MANIFEST_ROOT,
    ORCHESTRATOR_DISCOVERY_FIXTURE,
    PROFILE_SCHEMA,
    ROOT,
    _Foundation,
    _advertised_apps_from_fixtures,
    _extension_profile_records,
    _extension_record_by_app,
    _foundation_feeds,
    _json,
    _output,
    _profile_records,
    _record_by_app,
)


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
