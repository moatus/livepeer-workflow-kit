"""Installed block catalog, describe-block schemas, and workflow validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal, Type, Union

from pydantic import ConfigDict, Field

from livepeer_roboflow import cli
from livepeer_roboflow.block_catalog import (
    DISCRIMINATOR_CONVENTION,
    describe_installed_block,
    is_livepeer_discriminator,
    list_installed_blocks,
    livepeer_discriminators,
)
from livepeer_roboflow.runtime import runtime_driver_binding
from livepeer_roboflow.finite_workflow import (
    FiniteWorkflowError,
    validate_public_workflow,
)
from livepeer_roboflow.goldens import list_golden_workflows
from livepeer_roboflow.inference_environment import configure_workflow_only_inference

configure_workflow_only_inference(plugin="roboflow_livepeer_blocks")

from inference.core.workflows.execution_engine.entities.base import OutputDefinition
from inference.core.workflows.execution_engine.entities.types import (  # noqa: E402
    IMAGE_KIND,
    STRING_KIND,
    Selector,
)
from inference.core.workflows.execution_engine.introspection.blocks_loader import (  # noqa: E402
    describe_available_blocks,
)
from inference.core.workflows.execution_engine.v1.compiler.entities import (  # noqa: E402
    BlockSpecification,
)
from inference.core.workflows.prototypes.block import (  # noqa: E402
    BlockResult,
    WorkflowBlock,
    WorkflowBlockManifest,
)


LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
LIVEPEER_AUDIO_ASR = "roboflow_livepeer_blocks/livepeer_audio_asr@v1"
LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_AUDIO_STEM = "roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1"
LIVEPEER_AUDIO_TTS = "roboflow_livepeer_blocks/livepeer_text_to_speech@v1"
LIVEPEER_GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
LIVEPEER_IMAGE_BACKGROUND = (
    "roboflow_livepeer_blocks/livepeer_image_background_removal@v1"
)
LIVEPEER_IMAGE = "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
LIVEPEER_IMAGE_UPSCALE = "roboflow_livepeer_blocks/livepeer_image_upscale@v1"
LIVEPEER_TEXT_TO_IMAGE = "roboflow_livepeer_blocks/livepeer_text_to_image@v1"
STOCK_CREDENTIAL_INPUT_BLOCK = "roboflow_core/anthropic_claude@v3"
CONVERGED_LIVEPEER_BLOCKS = {
    LIVEPEER_AUDIO_ASR: "audio.asr",
    LIVEPEER_AUDIO_STEM: "audio.stem_separation",
    LIVEPEER_TEXT: "text.completion",
    LIVEPEER_AUDIO_TTS: "audio.text_to_speech",
    LIVEPEER_AUDIO: "audio.transcription",
    LIVEPEER_GATEWAY_CALL: "gateway.call",
    LIVEPEER_IMAGE_BACKGROUND: "image.background_removal",
    LIVEPEER_IMAGE: "image.analysis",
    LIVEPEER_IMAGE_UPSCALE: "image.upscale",
    LIVEPEER_TEXT_TO_IMAGE: "image.text_to_image",
}


def _native_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {
                "type": "WorkflowParameter",
                "name": "session_id",
                "default_value": "native-session",
            }
        ],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "native",
                "data": {"session_id": "$inputs.session_id"},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {
                        "type": "DynamicCaseResult",
                        "parameter_name": "session_id",
                    },
                },
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "session_id",
                "selector": "$steps.native.output",
            }
        ],
    }


def test_blocks_json_lists_every_installed_registry_block(
    capsys: Any,
) -> None:
    rc = cli.main(["blocks", "--json"])
    payload = json.loads(capsys.readouterr().out)
    expected = describe_available_blocks([]).blocks
    expected_discriminators = {
        block.manifest_type_identifier for block in expected
    }
    actual_discriminators = {
        block["discriminator"] for block in payload["result"]["blocks"]
    }

    assert rc == 0
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["command"] == "blocks"
    assert payload["result"]["count"] == len(expected)
    assert actual_discriminators == expected_discriminators


def test_blocks_json_filters_livepeer_blocks_without_full_registry_paging(
    capsys: Any,
) -> None:
    rc = cli.main(
        [
            "blocks",
            "--origin",
            "livepeer",
            "--task",
            "text.completion",
            "--search",
            "completion",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["result"]["filters"] == {
        "origin": "livepeer",
        "task": "text.completion",
        "search": "completion",
    }
    assert payload["result"]["count"] == 1
    assert payload["result"]["blocks"][0]["discriminator"] == LIVEPEER_TEXT
    assert payload["result"]["blocks"][0]["origin"] == "livepeer"


def test_describe_block_returns_typed_schema_defaults_and_outputs(
    capsys: Any,
) -> None:
    rc = cli.main(["describe-block", LIVEPEER_TEXT, "--json"])
    block = json.loads(capsys.readouterr().out)["result"]["block"]

    assert rc == 0
    assert block["discriminator"] == LIVEPEER_TEXT
    assert block["purpose"]
    assert block["input_schema"]["required"] == ["prompt"]
    assert block["input_schema"]["properties"]["max_tokens"]["default"] == 1
    assert block["input_defaults"]["temperature"] == 0.0
    assert set(block["output_schema"]["properties"]) == {
        "text",
        "result",
        "usage",
        "events",
    }


def test_describe_block_json_preserves_public_credential_named_schema_payload(
    capsys: Any,
) -> None:
    rc = cli.main(["describe-block", STOCK_CREDENTIAL_INPUT_BLOCK, "--json"])
    block = json.loads(capsys.readouterr().out)["result"]["block"]

    assert rc == 0
    assert isinstance(block["input_schema"]["properties"]["api_key"], dict)
    assert block["input_schema"]["properties"]["api_key"]["default"] == "rf_key:account"
    assert block["input_defaults"]["api_key"] == "rf_key:account"
    assert block["input_defaults"]["api_key"] != "[REDACTED]"


def test_livepeer_catalog_metadata_is_explicit_and_stock_is_not_marked_livepeer() -> None:
    text = describe_installed_block(LIVEPEER_TEXT)
    assert text["origin"] == "livepeer"
    assert text["livepeer"]["origin_marker"] == "livepeer"
    assert text["livepeer"]["capability_id"] == "text.completion"
    assert text["livepeer"]["driver_id"] == "text.completion.openai-chat@v1"
    assert text["livepeer"]["providers"] == ["endpoint", "gateway_sdk"]
    assert text["livepeer"]["executability"]["endpoint"] == {
        "executable": True,
        "reason": "provider_binding_available",
    }
    gateway_status = text["livepeer"]["executability"]["gateway_sdk"]
    if gateway_status["executable"]:
        assert gateway_status == {
            "executable": True,
            "reason": "provider_binding_available",
        }
    else:
        assert gateway_status["reason"] == "sdk_spend_controls_unavailable"
        assert "max_price/payment_authorizer" in gateway_status["message"]

    stock = describe_installed_block("roboflow_core/expression@v1")
    assert stock["origin"] == "workflows_core"
    assert "livepeer" not in stock

    audio = describe_installed_block(LIVEPEER_AUDIO)
    assert audio["origin"] == "livepeer"
    assert audio["livepeer"]["capability_id"] == "audio.transcription"
    assert audio["livepeer"]["driver_id"] == "audio.transcription.realtime-websocket@v1"
    assert audio["livepeer"]["providers"] == ["endpoint", "gateway_sdk"]
    assert audio["livepeer"]["executability"]["endpoint"] == {
        "executable": True,
        "reason": "provider_binding_available",
    }

    asr = describe_installed_block(LIVEPEER_AUDIO_ASR)
    assert asr["origin"] == "livepeer"
    assert asr["livepeer"]["capability_id"] == "audio.asr"
    assert asr["livepeer"]["driver_id"] == "audio.asr.single-shot-json@v1"
    assert asr["livepeer"]["providers"] == ["gateway_sdk"]


def test_livepeer_catalog_driver_metadata_matches_runtime_bindings() -> None:
    seen_converged: set[str] = set()
    seen_unbound: set[str] = set()
    for block in list_installed_blocks():
        if block.get("origin") != "livepeer":
            continue
        if block.get("local_execution"):
            assert block["local_execution"]["provider_required"] is False
            continue
        livepeer = block.get("livepeer")
        assert isinstance(livepeer, dict)
        if block["discriminator"] not in CONVERGED_LIVEPEER_BLOCKS:
            seen_unbound.add(block["discriminator"])
            assert livepeer["driver_id"] is None
            assert livepeer["providers"] == []
            assert all(
                status == {
                    "executable": False,
                    "reason": "no_converged_driver_binding",
                }
                for status in livepeer["executability"].values()
            )
            continue
        seen_converged.add(block["discriminator"])
        assert (
            livepeer["capability_id"]
            == CONVERGED_LIVEPEER_BLOCKS[block["discriminator"]]
        )
        binding = runtime_driver_binding(str(livepeer["capability_id"]))
        assert binding is not None
        assert {
            "capability_id": livepeer["capability_id"],
            "driver_id": livepeer["driver_id"],
            "providers": livepeer["providers"],
            "executability": livepeer["executability"],
        } == binding.catalog_metadata()
    assert seen_converged == set(CONVERGED_LIVEPEER_BLOCKS)
    assert seen_unbound == set()


class SyntheticManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Synthetic Catalog Block",
            "version": "v1",
            "short_description": "Synthetic block for generated catalog tests.",
            "license": "Apache-2.0",
            "block_type": "transformation",
        }
    )

    type: Literal["synthetic_catalog/echo@v1", "SyntheticCatalogEcho"]
    value: Union[Selector(kind=[STRING_KIND]), str] = Field(default="echo")

    @classmethod
    def describe_outputs(cls) -> list[OutputDefinition]:
        return [OutputDefinition(name="value", kind=[STRING_KIND])]


class SyntheticBlock(WorkflowBlock):
    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return SyntheticManifest

    def run(self, value: str = "echo") -> BlockResult:
        return {"value": value}


class ThirdPartyLivepeerSourceManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Third Party Livepeer Source",
            "version": "v1",
            "short_description": "Third-party block whose source is literally livepeer.",
            "license": "Apache-2.0",
            "block_type": "transformation",
        }
    )

    type: Literal["livepeer/echo@v1"]
    value: Union[Selector(kind=[STRING_KIND]), str] = Field(default="echo")

    @classmethod
    def describe_outputs(cls) -> list[OutputDefinition]:
        return [OutputDefinition(name="value", kind=[STRING_KIND])]


class ThirdPartyLivepeerSourceBlock(WorkflowBlock):
    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return ThirdPartyLivepeerSourceManifest

    def run(self, value: str = "echo") -> BlockResult:
        return {"value": value}


class SyntheticLivepeerFrameManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Synthetic Livepeer Frame Probe",
            "version": "v1",
            "short_description": "Synthetic runtime block with a non-image frame field.",
            "license": "Apache-2.0",
            "block_type": "model",
        }
    )

    type: Literal["synthetic_livepeer/frame_probe@v1"]
    frame: Selector(kind=[IMAGE_KIND]) = Field(description="Workflow frame input.")

    @classmethod
    def get_parameters_accepting_batches(cls) -> list[str]:
        return ["frame"]

    @classmethod
    def describe_outputs(cls) -> list[OutputDefinition]:
        return [OutputDefinition(name="value", kind=[STRING_KIND])]


class SyntheticLivepeerFrameBlock(WorkflowBlock):
    @classmethod
    def get_init_parameters(cls) -> list[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return SyntheticLivepeerFrameManifest

    def run(self, frame: Any) -> BlockResult:
        del frame
        return {"value": "ok"}


def test_synthetic_block_appears_without_catalog_specific_edit() -> None:
    synthetic = BlockSpecification(
        block_source="synthetic_catalog",
        identifier="tests.test_runtime_convergence_phase5.SyntheticBlock",
        block_class=SyntheticBlock,
        manifest_class=SyntheticManifest,
    )
    catalog = list_installed_blocks(dynamic_blocks=[synthetic])
    entry = next(
        block for block in catalog if block["discriminator"] == "synthetic_catalog/echo@v1"
    )

    assert entry["origin"] == "synthetic_catalog"
    assert entry["input_defaults"] == {"value": "echo"}
    assert entry["output_schema"]["required"] == ["value"]
    assert "livepeer" not in entry


def test_third_party_livepeer_block_source_is_not_livepeer_origin() -> None:
    third_party = BlockSpecification(
        block_source="livepeer",
        identifier="tests.test_runtime_convergence_phase5.ThirdPartyLivepeerSourceBlock",
        block_class=ThirdPartyLivepeerSourceBlock,
        manifest_class=ThirdPartyLivepeerSourceManifest,
    )
    catalog = list_installed_blocks(dynamic_blocks=[third_party])
    entry = next(
        block for block in catalog if block["discriminator"] == "livepeer/echo@v1"
    )

    assert entry["source"] == "livepeer"
    assert entry["origin"] == "third_party"
    assert "livepeer" not in entry
    assert not is_livepeer_discriminator("livepeer/echo@v1")
    assert "livepeer/echo@v1" not in livepeer_discriminators()


def test_pipeline_compatibility_uses_manifest_image_kind_not_literal_image_name() -> None:
    synthetic = BlockSpecification(
        block_source="synthetic_livepeer",
        identifier="tests.test_block_catalog.SyntheticLivepeerFrameBlock",
        block_class=SyntheticLivepeerFrameBlock,
        manifest_class=SyntheticLivepeerFrameManifest,
    )
    catalog = list_installed_blocks(dynamic_blocks=[synthetic])
    entry = next(
        block
        for block in catalog
        if block["discriminator"] == "synthetic_livepeer/frame_probe@v1"
    )

    assert entry["origin"] == "livepeer"
    assert entry["pipeline_compatibility"]["required_input"] == "per_frame_image"
    assert entry["pipeline_compatibility"]["per_frame_image_fields"] == ["frame"]
    assert entry["pipeline_compatibility"]["stock_supplied_inputs"] == [
        "WorkflowImage"
    ]


def test_every_advertised_golden_builds_then_validates_without_runtime_flags(
    tmp_path: Path,
    capsys: Any,
) -> None:
    for spec in list_golden_workflows():
        output = tmp_path / spec.pattern_id / "workflow.json"
        rc = cli.main(
            ["build", spec.pattern_id, "--output", str(output), "--force", "--json"]
        )
        build_payload = json.loads(capsys.readouterr().out)
        assert rc == 0, build_payload

        rc = cli.main(["validate", str(output), "--json"])
        validate_payload = json.loads(capsys.readouterr().out)
        assert rc == 0, validate_payload
        assert validate_payload["ok"] is True


def test_native_session_id_input_validates_and_livepeer_portability_is_scoped() -> None:
    validate_public_workflow(_native_workflow(), require_stock_parser=True)

    livepeer_workflow = _native_workflow()
    livepeer_workflow["steps"][0] = {
        "type": LIVEPEER_TEXT,
        "name": "completion",
        "prompt": "hello",
        "signer_url": "not-a-url",
    }
    livepeer_workflow["outputs"] = [
        {"type": "JsonField", "name": "text", "selector": "$steps.completion.text"}
    ]
    try:
        validate_public_workflow(livepeer_workflow, require_stock_parser=False)
    except FiniteWorkflowError as exc:
        assert exc.code == "workflow_provider_internal_forbidden"
    else:  # pragma: no cover - assertion clarity
        raise AssertionError("Livepeer portability rules must reject provider internals")


def test_livepeer_step_session_id_is_provider_internal_but_native_input_is_not() -> None:
    livepeer_workflow = {
        "version": "1.0",
        "inputs": [
            {
                "type": "WorkflowParameter",
                "name": "session_id",
                "default_value": "native-session",
            }
        ],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "completion",
                "prompt": "hello",
                "session_id": "$inputs.session_id",
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.completion.text"}
        ],
    }

    try:
        validate_public_workflow(livepeer_workflow, require_stock_parser=False)
    except FiniteWorkflowError as exc:
        assert exc.code == "workflow_provider_internal_forbidden"
        assert "workflow.steps[0].session_id" in exc.summary
    else:  # pragma: no cover - assertion clarity
        raise AssertionError("Livepeer step session_id must be rejected")


def test_livepeer_graph_rejects_credential_shaped_input_names() -> None:
    for input_name in ("signer_private_key", "gateway_token", "api_key", "password"):
        workflow = {
            "version": "1.0",
            "inputs": [
                {
                    "type": "WorkflowParameter",
                    "name": input_name,
                    "default_value": "",
                }
            ],
            "steps": [
                {
                    "type": LIVEPEER_TEXT,
                    "name": "completion",
                    "prompt": "hello",
                }
            ],
            "outputs": [
                {
                    "type": "JsonField",
                    "name": "text",
                    "selector": "$steps.completion.text",
                }
            ],
        }
        try:
            validate_public_workflow(workflow, require_stock_parser=False)
        except FiniteWorkflowError as exc:
            assert exc.code == "workflow_input_name_forbidden"
        else:  # pragma: no cover - assertion clarity
            raise AssertionError(f"Livepeer input name {input_name!r} must be rejected")


def test_credential_shaped_workflow_defaults_are_livepeer_scoped() -> None:
    credential_shaped_default = "Bearer placeholder-token"
    native_workflow = _native_workflow()
    native_workflow["inputs"][0]["default_value"] = credential_shaped_default
    validate_public_workflow(native_workflow, require_stock_parser=True)

    livepeer_workflow = {
        "version": "1.0",
        "inputs": [
            {
                "type": "WorkflowParameter",
                "name": "ordinary_name",
                "default_value": credential_shaped_default,
            }
        ],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "completion",
                "prompt": "hello",
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.completion.text"}
        ],
    }
    try:
        validate_public_workflow(livepeer_workflow, require_stock_parser=False)
    except FiniteWorkflowError as exc:
        assert exc.code == "workflow_input_default_forbidden"
    else:  # pragma: no cover - assertion clarity
        raise AssertionError("Livepeer credential-shaped defaults must be rejected")


def test_validate_reports_stock_block_init_parameter_missing() -> None:
    workflow = {
        "version": "1.0",
        "inputs": [{"type": "WorkflowImage", "name": "image"}],
        "steps": [
            {
                "type": STOCK_CREDENTIAL_INPUT_BLOCK,
                "name": "claude",
                "images": "$inputs.image",
                "prompt": "describe the image",
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "result", "selector": "$steps.claude.*"}
        ],
    }
    try:
        validate_public_workflow(workflow, require_stock_parser=True)
    except FiniteWorkflowError as exc:
        assert exc.code == "workflow_block_init_parameter_missing"
    else:  # pragma: no cover - assertion clarity
        raise AssertionError("stock init parameter failures must be actionable")


def test_canonical_discriminator_convention_is_documented_and_aliases_are_explicit() -> None:
    assert "package-qualified" in DISCRIMINATOR_CONVENTION
    assert "<block_source>/<task_name>@v<major>" in DISCRIMINATOR_CONVENTION

    catalog = list_installed_blocks()
    for block in catalog:
        assert "/" in block["discriminator"]
        assert "@v" in block["discriminator"]
        for alias in block["deprecated_aliases"]:
            assert alias == {
                "discriminator": alias["discriminator"],
                "canonical": block["discriminator"],
                "deprecated": True,
                "reason": "canonical_discriminator_convention",
            }
