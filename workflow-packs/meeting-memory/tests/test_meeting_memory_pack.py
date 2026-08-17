"""Acceptance tests for the ``meeting-memory`` workflow pack.

These are the pack-level contract checks from BUILD_PLAN §11 (no live runners / no capture):

* ``pack.yaml`` validates as :class:`~livepeer_roboflow.schemas.PackManifest` with the
  expected pack id, required capabilities, runtime/budget, and search policy.
* ``workflow.json`` is valid JSON with the task-named step types and the output field names
  the runtime normalizes (transcript text/events + visual events + artifact paths).
* The golden fixtures under ``fixtures/meeting-60s/`` are schema-valid:
  ``events.jsonl`` -> ``livepeer.event.v1``, ``artifact-manifest.json`` ->
  ``livepeer.artifact_manifest.v1``, ``search-index/index.json`` ->
  ``livepeer.search_index.v1``, ``search-index/documents.jsonl`` ->
  ``livepeer.search_document.v1``.

The pack is loaded via :func:`livepeer_roboflow.packs.load_pack` so resolution matches the
CLI exactly.
"""

from __future__ import annotations

import json
import hashlib
from pathlib import Path
from typing import Any, Dict, List

import pytest

from livepeer_roboflow.packs import load_pack
from livepeer_roboflow.schemas import (
    ArtifactManifest,
    Event,
    PackManifest,
    SearchDocument,
    SearchIndex,
)

# This test file lives at workflow-packs/meeting-memory/tests/, so the pack root is its
# parent and the fixtures live alongside it.
PACK_DIR = Path(__file__).resolve().parent.parent
PACKS_ROOT = PACK_DIR.parent
FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "meeting-60s"


# --------------------------------------------------------------------------------------
# fixtures / helpers
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def pack() -> Any:
    return load_pack("meeting-memory", packs_root=str(PACKS_ROOT))


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


# --------------------------------------------------------------------------------------
# pack.yaml -> PackManifest
# --------------------------------------------------------------------------------------


def test_pack_yaml_validates_as_pack_manifest(pack: Any) -> None:
    manifest = pack.manifest
    assert isinstance(manifest, PackManifest)
    assert manifest.pack_id == "meeting-memory"
    assert manifest.workflow == "workflow.json"

    # Required capabilities = audio.transcribe.stream (websocket) + vision.screen_understanding (http)
    required_tasks = {ref.task for ref in manifest.capabilities.required}
    assert required_tasks == {"audio.transcribe.stream", "vision.screen_understanding"}
    by_task = {ref.task: ref for ref in manifest.capabilities.required}
    assert by_task["audio.transcribe.stream"].transport == "websocket"
    assert by_task["vision.screen_understanding"].transport == "http"

    # Optional capabilities = text.summarize + text.embed
    optional_tasks = {ref.task for ref in manifest.capabilities.optional}
    assert optional_tasks == {"text.summarize", "text.embed"}

    # Bounded runtime with a configured budget.
    assert manifest.runtime.bounded is True
    assert manifest.runtime.default_duration_seconds == 60
    assert manifest.runtime.budget.max_cost_usd is not None
    assert manifest.runtime.budget.max_gpu_seconds is not None

    required_artifacts = {
        requirement.result_field: requirement
        for requirement in manifest.artifacts.required
    }
    assert set(required_artifacts) == {
        "transcript_events_jsonl_path",
        "transcript_text_path",
        "slides_manifest_path",
        "visual_events_jsonl_path",
    }
    assert required_artifacts["transcript_events_jsonl_path"].on_missing == "fail"
    assert required_artifacts["transcript_text_path"].on_missing == "fail"
    assert required_artifacts["slides_manifest_path"].on_missing == "degrade"
    assert required_artifacts["visual_events_jsonl_path"].on_missing == "degrade"

    # Search is enabled and indexes transcript + visual context + events.
    assert manifest.search.enabled is True
    assert manifest.search.index_transcript is True
    assert manifest.search.index_visual_context is True
    assert manifest.search.index_events is True

    # The manifest re-validates as a PackManifest from its own dump (round-trips).
    PackManifest.model_validate(manifest.model_dump(by_alias=True))


def test_pack_yaml_revalidates_from_raw_yaml() -> None:
    import yaml

    raw = yaml.safe_load((PACK_DIR / "pack.yaml").read_text(encoding="utf-8"))
    manifest = PackManifest.model_validate(raw)
    assert manifest.pack_id == "meeting-memory"


# --------------------------------------------------------------------------------------
# workflow.json -> step types + output names
# --------------------------------------------------------------------------------------


def test_workflow_json_is_valid_with_expected_steps_and_outputs(pack: Any) -> None:
    workflow = pack.workflow
    assert isinstance(workflow, dict)

    # The active graph is a portable image-input workflow. Source resolution and
    # audio are session-runtime concerns, not in-graph blocks.
    inputs = {inp.get("name"): inp for inp in workflow.get("inputs", [])}
    assert inputs["image"]["type"] == "WorkflowImage"
    assert inputs["video_metadata"]["type"] == "WorkflowVideoMetadata"
    assert "source" not in inputs

    step_types = [step["type"] for step in workflow["steps"]]
    assert step_types == [
        "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
    ]
    assert not any(
        token in json.dumps(workflow)
        for token in (
            "livepeer_vdo_ninja_media_source",
            "livepeer_rtmp_media_source",
            "livepeer_pcm16_audio_transform",
            "livepeer_screen_slide_capture",
        )
    )

    output_names = {out.get("name") for out in workflow.get("outputs", [])}
    assert output_names == {
        "visual_result",
        "visual_events",
        "visual_artifacts",
        "usage",
        "visual_status",
        "video_metadata",
    }


def test_workflow_consumes_runtime_owned_session_and_output_dir(pack: Any) -> None:
    workflow = pack.workflow
    input_names = {inp.get("name") for inp in workflow.get("inputs", [])}
    assert {"session_id", "output_dir"} <= input_names
    assert "source" not in input_names
    assert "artifacts/meeting-memory/audio-transcription" not in json.dumps(workflow)


def test_workflow_step_names_are_unique_and_wired(pack: Any) -> None:
    workflow = pack.workflow
    names = [step["name"] for step in workflow["steps"]]
    assert len(names) == len(set(names)), "duplicate step names in workflow.json"

    by_name = {step["name"]: step for step in workflow["steps"]}
    assert by_name["screen_understanding"]["image"] == "$inputs.image"
    assert workflow["outputs"][0]["selector"] == "$steps.screen_understanding.result"


def test_production_candidate_is_hash_identical_to_pack_workflow() -> None:
    production = (
        PACK_DIR.parents[1]
        / "production-workflows"
        / "meeting-copilot-visual-audio-e2e-window.json"
    )
    pack_workflow = PACK_DIR / "workflow.json"
    assert production.is_file()
    assert hashlib.sha256(production.read_bytes()).hexdigest() == hashlib.sha256(
        pack_workflow.read_bytes()
    ).hexdigest()


# --------------------------------------------------------------------------------------
# golden fixtures -> schema-valid
# --------------------------------------------------------------------------------------


def test_fixture_directory_exists() -> None:
    assert FIXTURES_DIR.is_dir(), f"missing golden fixtures dir: {FIXTURES_DIR}"
    assert (FIXTURES_DIR / "events.jsonl").is_file()
    assert (FIXTURES_DIR / "artifact-manifest.json").is_file()
    assert (FIXTURES_DIR / "search-index" / "index.json").is_file()
    assert (FIXTURES_DIR / "search-index" / "documents.jsonl").is_file()


def test_golden_events_jsonl_is_schema_valid() -> None:
    rows = _read_jsonl(FIXTURES_DIR / "events.jsonl")
    assert len(rows) == 3, "expected 3 golden events (2 transcript + 1 visual)"

    events = [Event.model_validate(row) for row in rows]
    for event in events:
        assert event.schema_version == "livepeer.event.v1"
        assert event.event_id
        assert event.session_id
        assert event.created_at

    # 2 transcript segments + 1 visual context event.
    types = [e.event_type for e in events]
    assert types.count("meeting.transcript.segment") == 2
    assert types.count("meeting.visual.context") == 1

    # All events share the fixture session id.
    session_ids = {e.session_id for e in events}
    assert len(session_ids) == 1

    # dedupe keys are unique across the fixture.
    dedupe_keys = [e.dedupe_key for e in events]
    assert len(dedupe_keys) == len(set(dedupe_keys))


def test_golden_artifact_manifest_is_schema_valid() -> None:
    data = json.loads((FIXTURES_DIR / "artifact-manifest.json").read_text(encoding="utf-8"))
    manifest = ArtifactManifest.model_validate(data)

    assert manifest.schema_version == "livepeer.artifact_manifest.v1"
    assert manifest.session_id
    assert manifest.root_uri.startswith("artifact://")
    assert 2 <= len(manifest.artifacts) <= 3

    for entry in manifest.artifacts:
        assert entry.artifact_id
        assert entry.kind
        assert entry.uri.startswith("artifact://")
        assert entry.created_by_step_id


def test_golden_search_index_is_schema_valid() -> None:
    data = json.loads(
        (FIXTURES_DIR / "search-index" / "index.json").read_text(encoding="utf-8")
    )
    index = SearchIndex.model_validate(data)

    assert index.schema_version == "livepeer.search_index.v1"
    assert index.session_id
    assert index.index_id
    assert index.indexed_event_count >= 0
    assert index.indexed_artifact_count >= 0


def test_golden_search_documents_are_schema_valid() -> None:
    rows = _read_jsonl(FIXTURES_DIR / "search-index" / "documents.jsonl")
    assert rows, "expected at least one search document"

    docs = [SearchDocument.model_validate(row) for row in rows]
    for doc in docs:
        assert doc.schema_version == "livepeer.search_document.v1"
        assert doc.doc_id
        assert doc.session_id
        assert doc.kind in {"transcript", "visual", "event", "summary"}

    kinds = {doc.kind for doc in docs}
    assert "transcript" in kinds
    assert "visual" in kinds


def test_golden_fixtures_share_one_session_id() -> None:
    # Cross-fixture consistency: events, manifest, index, and docs all reference the same
    # session so the golden bundle represents one coherent meeting-60s run.
    events = _read_jsonl(FIXTURES_DIR / "events.jsonl")
    manifest = json.loads(
        (FIXTURES_DIR / "artifact-manifest.json").read_text(encoding="utf-8")
    )
    index = json.loads(
        (FIXTURES_DIR / "search-index" / "index.json").read_text(encoding="utf-8")
    )
    docs = _read_jsonl(FIXTURES_DIR / "search-index" / "documents.jsonl")

    session_ids = (
        {e["session_id"] for e in events}
        | {manifest["session_id"]}
        | {index["session_id"]}
        | {d["session_id"] for d in docs}
    )
    assert len(session_ids) == 1, f"fixtures reference multiple session ids: {session_ids}"
