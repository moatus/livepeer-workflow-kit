"""Graph-template + eject tests (``livepeer_roboflow.templates``).

Covers ``BUILD_PLAN.md`` §8 and the spec "Graph Templates":

* the ``TEMPLATES`` registry ships only portable image-input paths,
* ``materialize`` / ``expand_template`` is **deterministic** (byte-identical across
  two calls, no time/randomness),
* ``eject_workflow(load_pack('meeting-memory'))`` returns valid Roboflow JSON
  whose step ``type`` strings are all registered plugin block names, and
* the emitted source map covers every generated step.

Template expansion is pure (no inference/runner imports). The "registered block
names" assertion imports the ``roboflow_livepeer_blocks`` plugin, which requires
``inference`` — that is present in the workbench image where these tests run.
"""

from __future__ import annotations

import json
import typing
from pathlib import Path
from typing import List, Set

import pytest

from livepeer_roboflow.packs import load_pack
from livepeer_roboflow.templates import (
    SCREEN_UNDERSTANDING_PATH,
    STREAM_TRANSCRIPTION_PATH,
    TEMPLATES,
    eject_workflow,
    expand_template,
    get_template,
)
from livepeer_roboflow.templates.registry import PLUGIN_NAMESPACE


REPO_ROOT = Path(__file__).resolve().parents[1]
PACKS_ROOT = REPO_ROOT / "workflow-packs"
MEETING_MEMORY_DIR = PACKS_ROOT / "meeting-memory"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _registered_block_type_strings() -> Set[str]:
    """Collect every ``type`` Literal value declared by the plugin's block manifests.

    Imports ``roboflow_livepeer_blocks`` (needs ``inference``); skips the test if the
    plugin cannot be loaded in the current environment.
    """

    try:
        import roboflow_livepeer_blocks  # noqa: F401
        from roboflow_livepeer_blocks import load_blocks
    except Exception as exc:  # pragma: no cover - only when inference is missing
        pytest.skip(f"roboflow_livepeer_blocks plugin unavailable: {exc}")

    type_strings: Set[str] = set()
    for block in load_blocks():
        manifest = block.get_manifest()
        field = manifest.model_fields.get("type")
        if field is None:
            continue
        annotation = field.annotation
        for arg in typing.get_args(annotation):
            if isinstance(arg, str):
                type_strings.add(arg)
        # A bare Literal[str] (single value) has the value as the annotation arg already;
        # handle the case where the annotation itself is a plain string literal.
        if isinstance(annotation, str):
            type_strings.add(annotation)
    return type_strings


def _step_types(workflow: dict) -> List[str]:
    return [str(step.get("type", "")) for step in workflow.get("steps", [])]


def _step_names(workflow: dict) -> List[str]:
    return [str(step.get("name", "")) for step in workflow.get("steps", [])]


# ---------------------------------------------------------------------------
# TEMPLATES registry
# ---------------------------------------------------------------------------


def test_templates_registry_present():
    assert "screen_understanding_path" in TEMPLATES
    assert TEMPLATES["screen_understanding_path"] is SCREEN_UNDERSTANDING_PATH
    assert "stream_transcription_path" not in TEMPLATES
    # The former audio graph remains importable only as a compatibility constant.
    assert STREAM_TRANSCRIPTION_PATH.name == "stream_transcription_path"
    # Each template is semver-pinned.
    assert STREAM_TRANSCRIPTION_PATH.version == "1.0.0"
    assert SCREEN_UNDERSTANDING_PATH.version == "2.0.0"


def test_get_template_unknown_raises():
    with pytest.raises(KeyError):
        get_template("no_such_template")


def test_template_step_types_match_spec_paths():
    assert SCREEN_UNDERSTANDING_PATH.step_types() == [
        f"{PLUGIN_NAMESPACE}/livepeer_image_screen_understanding@v1",
    ]


# ---------------------------------------------------------------------------
# Deterministic materialization
# ---------------------------------------------------------------------------


def test_materialize_is_deterministic_across_two_calls():
    inputs = {"image": "$inputs.image", "provider": "$inputs.provider"}
    params = {"analysis_mode": "image_understanding", "max_total_units": 1}

    steps_a, map_a = SCREEN_UNDERSTANDING_PATH.materialize("screen", inputs, params)
    steps_b, map_b = SCREEN_UNDERSTANDING_PATH.materialize("screen", inputs, params)

    # Byte-identical serialization == deterministic expansion.
    assert json.dumps(steps_a, sort_keys=True) == json.dumps(steps_b, sort_keys=True)
    assert json.dumps(map_a, sort_keys=True) == json.dumps(map_b, sort_keys=True)
    assert steps_a == steps_b
    assert map_a == map_b


def test_expand_template_is_deterministic_and_wires_steps():
    inputs = {"image": "$inputs.image", "provider": "$inputs.provider"}
    steps, source_map = expand_template("screen_understanding_path", "screen", inputs)
    steps_again, map_again = expand_template(
        "screen_understanding_path", "screen", inputs
    )
    assert steps == steps_again
    assert source_map == map_again

    # Deterministic ids: <prefix>_<NN>_<role>.
    names = [s["name"] for s in steps]
    assert names == ["screen_00_screen_understanding"]

    # First step wired from the caller-supplied source selector.
    assert steps[0]["image"] == "$inputs.image"
    assert steps[0]["provider"] == "$inputs.provider"
    # Source map covers every generated step with template/version/role.
    assert set(source_map.keys()) == set(names)
    for name, meta in source_map.items():
        assert meta["template"] == "screen_understanding_path"
        assert meta["template_version"] == "2.0.0"
        assert meta["role"]


def test_materialize_applies_param_override():
    steps, _ = SCREEN_UNDERSTANDING_PATH.materialize(
        "p",
        {"image": "$inputs.image"},
        {"analysis_mode": "image_understanding", "max_total_units": 1},
    )
    assert steps[0]["analysis_mode"] == "image_understanding"
    assert steps[0]["max_total_units"] == 1


def test_screen_understanding_template_materializes():
    inputs = {
        "image": "$inputs.image",
        "provider": "$inputs.provider",
        "session_id": "$inputs.session_id",
    }
    steps, source_map = SCREEN_UNDERSTANDING_PATH.materialize(
        "screen",
        inputs,
        {"analysis_mode": "image_understanding", "max_total_units": 1},
    )
    names = [s["name"] for s in steps]
    assert names == ["screen_00_screen_understanding"]
    assert steps[0]["image"] == "$inputs.image"
    assert steps[0]["provider"] == "$inputs.provider"
    assert steps[0]["session_id"] == "$inputs.session_id"
    assert steps[0]["max_total_units"] == 1
    assert set(source_map.keys()) == set(names)


def test_default_template_eject_is_portable_image_only():
    workflow, source_map = eject_workflow({"pack_id": "empty"})

    assert {item["name"]: item["type"] for item in workflow["inputs"]}["image"] == (
        "WorkflowImage"
    )
    assert _step_types(workflow) == [
        f"{PLUGIN_NAMESPACE}/livepeer_image_screen_understanding@v1"
    ]
    serialized = json.dumps(workflow, sort_keys=True)
    assert "media_source" not in serialized
    assert "screen_slide_capture" not in serialized
    assert "pcm16_audio_transform" not in serialized
    assert "stream_transcription" not in serialized
    assert source_map["pack_id"] == "empty"


# ---------------------------------------------------------------------------
# eject_workflow(load_pack('meeting-memory'))
# ---------------------------------------------------------------------------


def _load_meeting_memory_pack():
    if not MEETING_MEMORY_DIR.is_dir():
        pytest.skip(f"meeting-memory pack not present at {MEETING_MEMORY_DIR}")
    return load_pack("meeting-memory", packs_root=PACKS_ROOT)


def test_eject_meeting_memory_yields_valid_roboflow_json():
    pack = _load_meeting_memory_pack()
    workflow, source_map = eject_workflow(pack)

    # Valid Roboflow JSON shape: version + inputs[] + steps[] + outputs[].
    assert isinstance(workflow, dict)
    assert "version" in workflow
    assert isinstance(workflow.get("inputs"), list)
    assert isinstance(workflow.get("steps"), list) and workflow["steps"]
    assert isinstance(workflow.get("outputs"), list)

    # It is JSON-serializable (round-trips through json).
    text = json.dumps(workflow)
    assert json.loads(text) == workflow

    # Every step has a type + unique name.
    names = _step_names(workflow)
    assert all(names)
    assert len(names) == len(set(names)), "step names must be unique"


def test_eject_meeting_memory_step_types_are_registered_block_names():
    pack = _load_meeting_memory_pack()
    workflow, _ = eject_workflow(pack)

    registered = _registered_block_type_strings()
    assert registered, "no registered block type strings discovered"

    step_types = _step_types(workflow)
    assert step_types, "ejected workflow has no steps"
    unknown = [t for t in step_types if t not in registered]
    assert not unknown, (
        f"ejected workflow uses unregistered step types: {unknown}; "
        f"registered sample: {sorted(registered)[:8]}"
    )

    # Phase 2 keeps capture/audio in SessionRuntime; the portable graph receives
    # WorkflowImage and contains only the per-frame vision capability block.
    assert step_types == [
        f"{PLUGIN_NAMESPACE}/livepeer_image_screen_understanding@v1"
    ]


def test_eject_meeting_memory_source_map_covers_generated_steps():
    pack = _load_meeting_memory_pack()
    workflow, source_map = eject_workflow(pack)

    assert source_map["schema_version"] == "livepeer.workflow_sourcemap.v1"
    assert source_map.get("pack_id") == "meeting-memory"
    step_map = source_map["steps"]

    # The source map must cover EVERY step in the workflow (by step name).
    names = set(_step_names(workflow))
    assert names == set(step_map.keys())
    # Each entry records the inferred template/version/role (or null when unknown).
    for name in names:
        entry = step_map[name]
        assert "template" in entry
        assert "template_version" in entry
        assert "role" in entry

    # The Phase 2 portable per-frame vision block matches the image-only graph
    # template; capture and transcription remain runtime-owned.
    inferred_templates = {
        entry["template"] for entry in step_map.values() if entry["template"]
    }
    assert inferred_templates == {"screen_understanding_path"}


def test_eject_is_deterministic():
    pack = _load_meeting_memory_pack()
    workflow_a, map_a = eject_workflow(pack)
    workflow_b, map_b = eject_workflow(pack)
    assert json.dumps(workflow_a, sort_keys=True) == json.dumps(workflow_b, sort_keys=True)
    assert json.dumps(map_a, sort_keys=True) == json.dumps(map_b, sort_keys=True)
