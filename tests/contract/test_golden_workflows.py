"""Golden workflow JSON contracts governed by SPEC 006 section 2.2 and AGENTS.md workflow boundaries."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

import livepeer_roboflow.goldens as goldens_module
from livepeer_roboflow.goldens import (
    GOLDEN_INDEX_SCHEMA_VERSION,
    GOLDEN_SOURCE_MAP_SCHEMA_VERSION,
    GoldenWorkflowError,
    build_golden_workflow,
    get_golden_workflow,
    list_golden_workflows,
    load_golden_index,
    materialize_golden_workflow,
    validate_portable_workflow,
)
from livepeer_roboflow.resources import asset_candidates, asset_path
from tests.support.paths import repo_root


REPO_ROOT = repo_root(__file__)
CANONICAL_MEETING_WORKFLOW = REPO_ROOT / "workflow-packs/meeting-memory/workflow.json"
PRODUCTION_MEETING_WORKFLOW = (
    REPO_ROOT
    / "production-workflows"
    / "meeting-copilot-visual-audio-e2e-window.json"
)


def test_golden_index_is_machine_readable_and_complete() -> None:
    raw = json.loads((REPO_ROOT / "example-workflows/index.json").read_text())
    assert raw["schema_version"] == GOLDEN_INDEX_SCHEMA_VERSION

    specs = load_golden_index()
    assert [spec.pattern_id for spec in specs] == [
        "auto-clipper-context",
        "meeting-memory-av",
        "rate-limited-screen-understanding-stream",
        "screen-understanding",
        "stock-pipeline-frame-history",
        "text-completion-single-block",
    ]
    assert {item["id"] for item in raw["patterns"]} == {
        spec.pattern_id for spec in specs
    }


def test_golden_metadata_listing_does_not_compile_every_stock_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def fail_stock_validation(*_args: object, **_kwargs: object) -> None:
        calls.append("compiled")
        raise AssertionError("metadata listing must not initialize stock workflows")

    monkeypatch.setattr(goldens_module, "validate_public_workflow", fail_stock_validation)

    specs = load_golden_index()
    listed = list_golden_workflows()

    assert specs
    assert listed
    assert calls == []
    with pytest.raises(AssertionError, match="metadata listing"):
        get_golden_workflow(specs[0].pattern_id)


def test_every_golden_is_checksum_pinned_valid_and_source_agnostic() -> None:
    for spec in list_golden_workflows():
        source = asset_path(spec.workflow_path, required=True)
        assert hashlib.sha256(source.read_bytes()).hexdigest() == spec.sha256

        build = build_golden_workflow(spec.pattern_id)
        validate_portable_workflow(build.workflow)
        assert build.sha256 == spec.sha256
        assert build.source_map["schema_version"] == GOLDEN_SOURCE_MAP_SCHEMA_VERSION
        assert build.source_map["workflow_sha256"] == spec.sha256
        assert set(build.source_map["steps"]) == {
            step["name"] for step in build.workflow["steps"]
        }

        serialized = json.dumps(build.workflow).lower()
        assert "$inputs.source" not in serialized
        assert "media_source@v1" not in serialized
        assert "audio_capture" not in serialized
        assert "stream_transcription@v1" not in serialized


def test_meeting_memory_golden_links_exact_canonical_and_production_graphs() -> None:
    spec = get_golden_workflow("meeting-memory-av")
    example = asset_path(spec.workflow_path, required=True)

    assert spec.canonical_source == "workflow-packs/meeting-memory/workflow.json"
    assert (
        spec.production_path
        == "production-workflows/meeting-copilot-visual-audio-e2e-window.json"
    )
    assert example.read_bytes() == CANONICAL_MEETING_WORKFLOW.read_bytes()
    assert example.read_bytes() == PRODUCTION_MEETING_WORKFLOW.read_bytes()
    assert list((REPO_ROOT / "production-workflows").glob("*.json")) == [
        PRODUCTION_MEETING_WORKFLOW
    ]


def test_meeting_audio_is_not_a_workflow_step_or_runtime_recipe() -> None:
    build = build_golden_workflow("meeting-memory-av")
    assert "runtime_recipe" not in build.spec.to_dict()
    assert "runtime_recipe" not in build.source_map
    assert [step["type"] for step in build.workflow["steps"]] == [
        "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
    ]


def test_catalog_filters_and_json_records_are_deterministic() -> None:
    assert [item.pattern_id for item in list_golden_workflows(audience="production")] == [
        "auto-clipper-context",
        "meeting-memory-av"
    ]
    assert [
        item.pattern_id for item in list_golden_workflows(tags=("portable", "screen"))
    ] == ["screen-understanding"]
    assert list_golden_workflows(tags=("not-a-tag",)) == ()

    first = [item.to_dict() for item in list_golden_workflows()]
    second = [item.to_dict() for item in list_golden_workflows()]
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def test_build_results_are_detached_and_json_serializable() -> None:
    first = build_golden_workflow("screen-understanding")
    first.workflow["steps"][0]["name"] = "mutated"

    second = build_golden_workflow("screen-understanding")
    assert second.workflow["steps"][0]["name"] == "screen_understanding"
    assert json.loads(json.dumps(second.to_dict()))["sha256"] == second.sha256


def test_materialization_is_byte_stable_with_deterministic_source_map(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outside_repo = tmp_path / "unrelated-working-directory"
    outside_repo.mkdir()
    monkeypatch.chdir(outside_repo)

    first = materialize_golden_workflow(
        "meeting-memory-av", tmp_path / "first/workflow.json"
    )
    second = materialize_golden_workflow(
        "meeting-memory-av", tmp_path / "second/workflow.json"
    )

    assert first.output_path.read_bytes() == CANONICAL_MEETING_WORKFLOW.read_bytes()
    assert second.output_path.read_bytes() == first.output_path.read_bytes()
    assert first.source_map_path.read_bytes() == second.source_map_path.read_bytes()
    source_map = json.loads(first.source_map_path.read_text())
    assert source_map["workflow_sha256"] == hashlib.sha256(
        first.output_path.read_bytes()
    ).hexdigest()
    assert first.output_path.name == "workflow.json"
    assert first.source_map_path.name == "workflow.sourcemap.json"


def test_custom_source_map_path_is_supported(tmp_path: Path) -> None:
    result = materialize_golden_workflow(
        "screen-understanding",
        tmp_path / "workflow.json",
        source_map_path=tmp_path / "provenance/source-map.json",
    )
    assert result.output_path == (tmp_path / "workflow.json").resolve()
    assert result.source_map_path == (tmp_path / "provenance/source-map.json").resolve()
    assert result.source_map_path.is_file()


def test_unknown_pattern_is_agent_actionable() -> None:
    with pytest.raises(
        GoldenWorkflowError,
        match=(
            "available patterns: auto-clipper-context, meeting-memory-av, "
            "rate-limited-screen-understanding-stream, screen-understanding, "
            "stock-pipeline-frame-history, text-completion-single-block"
        ),
    ):
        get_golden_workflow("missing")


def test_portability_validator_rejects_runtime_source_and_audio_surfaces() -> None:
    source_workflow = deepcopy(build_golden_workflow("screen-understanding").workflow)
    source_workflow["inputs"].append(
        {"type": "WorkflowParameter", "name": "source"}
    )
    with pytest.raises(GoldenWorkflowError, match="runtime-owned inputs"):
        validate_portable_workflow(source_workflow)

    audio_workflow = deepcopy(build_golden_workflow("screen-understanding").workflow)
    audio_workflow["steps"][0]["type"] = (
        "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
    )
    for output in audio_workflow["outputs"]:
        output["selector"] = "$steps.screen_understanding.text"
    with pytest.raises(GoldenWorkflowError, match="runtime-owned block types"):
        validate_portable_workflow(audio_workflow)


def test_resource_resolution_is_cwd_independent_and_safe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    expected = {
        "runners.toml",
        "example-workflows/index.json",
        "production-workflows/meeting-copilot-visual-audio-e2e-window.json",
        "workflow-packs/meeting-memory/pack.yaml",
        "workflow-packs/highlight-extraction/pack.yaml",
        "schemas/events/event.v1.json",
        "skills/livepeer-workflow-construction/SKILL.md",
    }
    for relative in expected:
        assert asset_path(relative, required=True).is_file()
        assert asset_candidates(relative)

    with pytest.raises(ValueError, match="must be relative"):
        asset_path("../outside")
    with pytest.raises(ValueError, match="must be relative"):
        asset_path("/absolute/path")
    with pytest.raises(FileNotFoundError, match="bundled asset"):
        asset_path("missing-resource.json", required=True)


def test_wheel_data_manifest_covers_runtime_resources() -> None:
    pyproject = (REPO_ROOT / "pyproject.toml").read_text()
    for declaration in (
        '"share/livepeer-agent-media" = ["runners.toml", ".env.example"]',
        '"share/livepeer-agent-media/example-workflows" = [',
        '"example-workflows/*.json"',
        '"example-workflows/*.py"',
        '"share/livepeer-agent-media/production-workflows" = ["production-workflows/*.json"]',
        '"workflow-packs/meeting-memory/workflow.json"',
        '"workflow-packs/highlight-extraction/workflow.json"',
        '"share/livepeer-agent-media/schemas/events" = ["schemas/events/*.json"]',
        '"share/livepeer-agent-media/schemas/cli" = ["schemas/cli/*.json"]',
        '"skills/livepeer-workflow-construction/SKILL.md"',
        '"skills/livepeer-workflow-construction/references/*.md"',
    ):
        assert declaration in pyproject
