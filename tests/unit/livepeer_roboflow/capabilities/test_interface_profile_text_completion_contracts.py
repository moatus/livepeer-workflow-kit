"""Interface profile request-path and text-completion contract tests."""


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
