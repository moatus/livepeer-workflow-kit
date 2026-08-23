"""Interface profile record validation tests."""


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
