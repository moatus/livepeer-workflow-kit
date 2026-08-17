from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from livepeer_roboflow.goldens import validate_portable_workflow
from livepeer_roboflow.packs import load_pack
from livepeer_roboflow.schemas import PackManifest


PACK_DIR = Path(__file__).resolve().parent.parent
PACKS_ROOT = PACK_DIR.parent


@pytest.fixture(scope="module")
def pack() -> Any:
    return load_pack("auto-clipper", packs_root=PACKS_ROOT)


def test_manifest_declares_flagship_inputs_outputs_and_budgets(pack: Any) -> None:
    manifest = pack.manifest

    assert isinstance(manifest, PackManifest)
    assert manifest.pack_id == "auto-clipper"
    assert manifest.inputs["source"].required is True
    assert manifest.inputs["max_clips"].default == 3
    assert manifest.inputs["aspect_ratio"].default == "9:16"
    assert manifest.inputs["ranking_max_total_units"].default == 512
    assert set(manifest.outputs) == {
        "events",
        "artifacts",
        "search",
        "clips",
        "publishing",
    }
    assert manifest.runtime.bounded is True
    assert manifest.runtime.budget.max_cost_usd == 3.0
    assert manifest.runtime.budget.max_artifact_mb == 1024
    assert manifest.runtime.recipe.name == "auto-clipper"
    assert manifest.runtime.recipe.version == "v1"
    assert manifest.runtime.recipe.settings == {
        "max_clips": 3,
        "min_clip_seconds": 15,
        "max_clip_seconds": 60,
            "aspect_ratio": "9:16",
            "ranking_max_total_units": 512,
            "render_width": 1080,
            "render_height": 1920,
            "render_fps": 30,
            "caption_font_size": 52,
        }


def test_manifest_requires_durable_auto_clipper_artifacts(pack: Any) -> None:
    requirements = {
        item.result_field: item for item in pack.manifest.artifacts.required
    }

    assert set(requirements) == {
        "execution_proof_json_path",
        "transcript_words_json_path",
        "ranked_moments_json_path",
        "clips_manifest_path",
        "publish_manifest_path",
    }
    assert all(item.on_missing == "fail" for item in requirements.values())
    assert requirements["execution_proof_json_path"].kind == "execution_proof"
    assert pack.manifest.tests.acceptance[-1] == "publishing-requires-approval"


def test_workflow_is_portable_stock_roboflow_image_input(pack: Any) -> None:
    validate_portable_workflow(pack.workflow)

    inputs = {item["name"]: item for item in pack.workflow["inputs"]}
    assert inputs["image"]["type"] == "WorkflowImage"
    assert inputs["video_metadata"]["type"] == "WorkflowVideoMetadata"
    assert "source" not in inputs

    assert [step["type"] for step in pack.workflow["steps"]] == [
        "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
    ]
    serialized = json.dumps(pack.workflow).lower()
    for forbidden in (
        "media_source",
        "audio_capture",
        "stream_transcription",
        "ffmpeg",
        "cut_video",
        "caption_video",
    ):
        assert forbidden not in serialized


def test_workflow_exposes_only_frame_context_to_the_runtime(pack: Any) -> None:
    step = pack.workflow["steps"][0]
    assert step["name"] == "clip_context"
    assert step["image"] == "$inputs.image"
    assert step["session_id"] == "$inputs.session_id"
    assert step["output_dir"] == "$inputs.output_dir"
    assert step["provider"] == "$inputs.provider"

    output_names = {item["name"] for item in pack.workflow["outputs"]}
    assert output_names == {
        "visual_result",
        "visual_events",
        "visual_artifacts",
        "usage",
        "visual_status",
        "video_metadata",
    }
