import importlib.util
import json
from pathlib import Path

import pytest

from roboflow_livepeer_blocks.authoring import (
    DEFAULT_ARTIFACT_ROOT,
    DEFAULT_SESSION_ROOT,
    WorkflowBuilder,
    artifact_path,
    load_workflow,
    validate_with_roboflow,
    validate_workflow_dict,
)

IMAGE_BLOCK = "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"


def _valid_workflow() -> dict:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {"type": "WorkflowParameter", "name": "session_id"},
        ],
        "steps": [
            {
                "type": IMAGE_BLOCK,
                "name": "screen",
                "image": "$inputs.image",
                "session_id": "$inputs.session_id",
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "events",
                "selector": "$steps.screen.events",
            }
        ],
    }


def test_artifact_path_defaults_to_container_mount_root():
    assert DEFAULT_SESSION_ROOT == "/workspace/authoring-test"
    assert DEFAULT_ARTIFACT_ROOT == "/workspace/authoring-test/artifacts"
    assert artifact_path("audio-true-streaming") == (
        "/workspace/authoring-test/artifacts/audio-true-streaming"
    )


def test_workflow_builder_exposes_portable_inputs_and_artifact_path(tmp_path: Path):
    workflow_path = tmp_path / "workflow.json"
    builder = WorkflowBuilder()
    image = builder.image_input()
    metadata = builder.video_metadata_input()
    session_id = builder.input("session_id")
    screen = builder.step(
        "screen",
        IMAGE_BLOCK,
        image=image,
        session_id=session_id,
    )
    builder.output("events", screen.output("events"))

    assert metadata == "$inputs.video_metadata"
    assert builder.artifact_path("visual-analysis") == (
        "/workspace/authoring-test/artifacts/visual-analysis"
    )
    workflow = builder.to_dict()
    assert {item["name"]: item["type"] for item in workflow["inputs"]} == {
        "image": "WorkflowImage",
        "video_metadata": "WorkflowVideoMetadata",
        "session_id": "WorkflowParameter",
    }
    builder.write_json(workflow_path)
    assert load_workflow(workflow_path) == workflow


def test_repeated_input_with_same_type_is_idempotent():
    builder = WorkflowBuilder()
    assert builder.image_input("frame") == "$inputs.frame"
    assert builder.image_input("frame") == "$inputs.frame"
    builder.step("screen", IMAGE_BLOCK, image="$inputs.frame")
    builder.output("status", "$steps.screen.status")
    assert [item["name"] for item in builder.to_dict()["inputs"]] == ["frame"]


def test_repeated_input_with_inconsistent_type_is_rejected():
    builder = WorkflowBuilder()
    builder.image_input("media")
    with pytest.raises(ValueError, match="already uses type WorkflowImage"):
        builder.video_metadata_input("media")


def test_builder_rejects_unsupported_input_type():
    with pytest.raises(ValueError, match="unsupported workflow input type"):
        WorkflowBuilder().input("audio", input_type="WorkflowAudio")


def test_builder_rejects_duplicate_step_and_output_names():
    builder = WorkflowBuilder()
    builder.image_input()
    builder.step("screen", IMAGE_BLOCK, image="$inputs.image")
    with pytest.raises(ValueError, match="duplicate step name"):
        builder.step("screen", IMAGE_BLOCK, image="$inputs.image")
    builder.output("status", "$steps.screen.status")
    with pytest.raises(ValueError, match="duplicate output name"):
        builder.output("status", "$steps.screen.status")


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (lambda workflow: workflow.update(inputs={}), "inputs must be a list"),
        (
            lambda workflow: workflow["inputs"].append("image"),
            "input 3 must be an object",
        ),
        (
            lambda workflow: workflow["inputs"].append(
                {"type": "WorkflowAudio", "name": "audio"}
            ),
            "supported workflow input type",
        ),
        (
            lambda workflow: workflow["inputs"].append(
                {"type": "WorkflowParameter", "name": ""}
            ),
            "non-empty name",
        ),
        (
            lambda workflow: workflow["inputs"].append(
                {"type": "WorkflowImage", "name": "image"}
            ),
            "duplicate input name",
        ),
        (
            lambda workflow: workflow["steps"].append(dict(workflow["steps"][0])),
            "duplicate step name",
        ),
        (
            lambda workflow: workflow["outputs"].append(dict(workflow["outputs"][0])),
            "duplicate output name",
        ),
    ],
)
def test_validator_rejects_invalid_or_duplicate_definitions(mutate, error):
    workflow = _valid_workflow()
    mutate(workflow)
    with pytest.raises(ValueError, match=error):
        validate_workflow_dict(workflow)


@pytest.mark.parametrize(
    ("selector", "error"),
    [
        ("$inputs.missing", "references missing input"),
        ("$steps.missing.events", "references missing step"),
        ("$steps.screen.missing", "references unknown output"),
        ("$inputs", "must be a .* selector"),
        ("$inputs.image.extra", "must be a .* selector"),
        ("$steps.screen", "must be a .* selector"),
        ("$outputs.events", "must be a .* selector"),
    ],
)
def test_validator_rejects_bad_step_selectors(selector, error):
    workflow = _valid_workflow()
    workflow["steps"][0]["image"] = selector
    with pytest.raises(ValueError, match=error):
        validate_workflow_dict(workflow)


def test_validator_checks_selectors_nested_in_lists_and_objects():
    workflow = _valid_workflow()
    workflow["steps"][0]["configuration"] = {
        "references": ["literal", {"source": "$steps.missing.events"}]
    }
    with pytest.raises(ValueError, match=r"configuration\.references\[1\]\.source"):
        validate_workflow_dict(workflow)


@pytest.mark.parametrize(
    "selector",
    ["$inputs.missing", "$steps.missing.events", "$steps.screen.missing", "events"],
)
def test_validator_rejects_bad_output_selectors(selector):
    workflow = _valid_workflow()
    workflow["outputs"][0]["selector"] = selector
    with pytest.raises(ValueError, match="output 0 selector"):
        validate_workflow_dict(workflow)


def test_validator_rejects_unregistered_block_type():
    workflow = _valid_workflow()
    workflow["steps"][0]["type"] = "example/not_registered@v1"
    with pytest.raises(ValueError, match="uses unregistered block type"):
        validate_workflow_dict(workflow)


def test_validator_accepts_registered_compatibility_alias():
    workflow = _valid_workflow()
    workflow["steps"][0]["type"] = "LivepeerImageScreenUnderstanding"
    validate_workflow_dict(workflow)


def test_builder_outputs_are_detached_from_internal_state():
    builder = WorkflowBuilder()
    builder.image_input()
    builder.step("screen", IMAGE_BLOCK, image="$inputs.image")
    builder.output("events", "$steps.screen.events")
    first = builder.to_dict()
    first["steps"][0]["name"] = "mutated"
    assert builder.to_dict()["steps"][0]["name"] == "screen"


def test_round_trip_load_and_write_is_deterministic(tmp_path: Path):
    workflow = _valid_workflow()
    source_path = tmp_path / "source.json"
    first_path = tmp_path / "first.json"
    second_path = tmp_path / "second.json"
    source_path.write_text(json.dumps(workflow), encoding="utf-8")

    first_builder = WorkflowBuilder.from_json(source_path)
    assert first_builder.to_dict() == workflow
    first_builder.write_json(first_path)
    WorkflowBuilder.from_json(first_path).write_json(second_path)
    assert first_path.read_bytes() == second_path.read_bytes()


def test_load_workflow_rejects_non_object_json(tmp_path: Path):
    path = tmp_path / "workflow.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="must contain an object"):
        load_workflow(path)


def test_roboflow_parser_compatibility_strategy_is_explicit():
    workflow = _valid_workflow()
    parser_available = validate_with_roboflow(workflow)
    if not parser_available:
        with pytest.raises(RuntimeError, match="optional 'inference' package"):
            validate_with_roboflow(workflow, require_available=True)
    else:
        assert validate_with_roboflow(workflow, require_available=True) is True


def test_produced_workflow_validates_with_roboflow_parser():
    if importlib.util.find_spec("inference") is None:
        pytest.skip("optional Roboflow inference parser is not installed")
    if not validate_with_roboflow(_valid_workflow()):
        pytest.skip("optional Roboflow inference parser dependencies are incomplete")
    builder = WorkflowBuilder.from_dict(_valid_workflow())
    assert validate_with_roboflow(
        builder.to_dict(),
        require_available=True,
    )
