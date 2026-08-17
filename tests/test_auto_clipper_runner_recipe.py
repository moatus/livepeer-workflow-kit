"""End-to-end tests for the explicit T1 ``runner`` Auto-Clipper recipe path.

The recipe must complete without the paid Livepeer data plane and without paid
calls: transcription and ranking come from recorded providers, vision runs over
one locally extracted bounded frame (here the portable graph is stubbed, as a
unit test never starts a model container), and the real local core renders a
9:16 captioned clip. ``endpoint`` behavior is preserved; ``gateway_sdk`` and
unknown providers are rejected with no fallback.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from livepeer_roboflow.auto_clipper.models import InputValidationError
from livepeer_roboflow.auto_clipper.recipe import AutoClipperRuntimeRecipe
from livepeer_roboflow.session_runtime.recipes import RuntimeRecipeContext


def _sha_hex(value: Any) -> str:
    return str(value or "").split(":", 1)[-1]


def _frame_vision_result(
    video_reference: str | None,
    *,
    width: int | None = None,
    height: int | None = None,
) -> Any:
    """Portable-graph vision usage over the one extracted frame it was handed.

    Mirrors the real self-hosted florence usage shape. The reported
    ``model_input_sha256`` is the hash of the *re-encoded* bytes actually sent to
    the model, which legitimately DIFFERS from the extracted JPEG's SHA-256
    (decode + re-encode through stock InferencePipeline). Dimensions are read from
    the real extracted frame so they equal it, as the proof requires.
    """

    assert video_reference is not None
    frame_bytes = Path(video_reference).read_bytes()
    real_w, real_h = _ffprobe_dimensions(Path(video_reference))
    # Re-encoded model input: a different, valid 64-hex SHA (not the file's SHA).
    model_sha = hashlib.sha256(b"reencoded:" + frame_bytes).hexdigest()
    assert model_sha != hashlib.sha256(frame_bytes).hexdigest()
    return [
        {
            "usage": [
                {
                    "provider": "self_hosted_runner",
                    "capability": "florence-2",
                    "offering": "florence-2-large",
                    "actual_units": 1,
                    "max_total_units": 1,
                    "jobs_opened": 0,
                    "job_ids": [],
                    "work_ids": [],
                    "model_input_kind": "image",
                    "video_uploaded_to_model": False,
                    "model_input_sha256": model_sha,
                    "model_input_width": width if width is not None else real_w,
                    "model_input_height": height if height is not None else real_h,
                    "model_input_bytes": max(1, len(frame_bytes)),
                    "cost_usd": 0.0,
                }
            ]
        }
    ]


def _context(tmp_path: Path, *, provider: str, source: Path, run_workflow: Any) -> tuple[
    RuntimeRecipeContext, list[dict[str, Any]]
]:
    usage: list[dict[str, Any]] = []
    context = RuntimeRecipeContext(
        pack={"pack_id": "auto-clipper"},
        session=object(),
        session_dir=tmp_path / "session",
        workflow_definition={"version": "1.0"},
        runtime_parameters={
            "provider": provider,
            "source": str(source),
            "duration_seconds": 4,
        },
        capability_bindings={},
        resolved_source=None,
        run_workflow=run_workflow,
        enforce_budget=lambda: None,
        record_usage=lambda value: usage.append(dict(value)),
        remaining_artifact_bytes=lambda: 256 * 1024 * 1024,
    )
    return context, usage


@pytest.mark.parametrize("provider", ["gateway_sdk", "local", ""])
def test_recipe_rejects_non_endpoint_non_runner_providers(
    tmp_path: Path, provider: str
) -> None:
    source = tmp_path / "recording.mp4"
    source.write_bytes(b"finite")
    context, _ = _context(
        tmp_path,
        provider=provider,
        source=source,
        run_workflow=lambda video_reference=None: [],
    )
    recipe = AutoClipperRuntimeRecipe()
    with pytest.raises(InputValidationError, match="no fallback is allowed"):
        recipe(context, {})


@pytest.fixture(scope="module")
def finite_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required")
    path = tmp_path_factory.mktemp("runner-recipe-source") / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=15:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000:duration=4",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return path


def _ffprobe_dimensions(path: Path) -> tuple[int, int]:
    completed = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    stream = json.loads(completed.stdout)["streams"][0]
    return int(stream["width"]), int(stream["height"])


def test_runner_recipe_produces_real_clip_without_paid_calls(
    finite_source: Path, tmp_path: Path
) -> None:
    if shutil.which("ffprobe") is None:
        pytest.skip("ffprobe is required")

    workflow_calls: list[str | None] = []

    def _run_workflow(video_reference: str | None = None) -> Any:
        workflow_calls.append(video_reference)
        return _frame_vision_result(video_reference)

    context, usage = _context(
        tmp_path,
        provider="runner",
        source=finite_source,
        run_workflow=_run_workflow,
    )
    recipe = AutoClipperRuntimeRecipe()

    result = recipe(
        context,
        {
            "max_clips": 1,
            "min_clip_seconds": 2,
            "max_clip_seconds": 4,
            "ranking_max_total_units": 512,
            "render_width": 1080,
            "render_height": 1920,
            "render_fps": 15,
        },
    )
    recipe_result = result[-1]

    # Vision received exactly one locally extracted frame, not the full source.
    assert len(workflow_calls) == 1
    frame_reference = workflow_calls[0]
    assert frame_reference is not None
    assert frame_reference.endswith(".jpg")
    assert frame_reference != str(finite_source.resolve())

    auto = recipe_result["auto_clipper"]
    # Execution provenance is precise about the recorded/real capability split.
    assert auto["execution"] == {
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded_capabilities": ["transcription", "ranking"],
        "real_capabilities": ["vision"],
    }

    vision = auto["providers"]["vision"]
    assert vision["provider"] == "runner"
    # Real self-hosted vision must NOT be stamped recorded.
    assert vision["recorded"] is False
    assert vision["execution_mode"] == "self_hosted"
    assert vision["t2_eligible"] is False
    assert vision["input_kind"] == "extracted_frame"
    assert vision["sampled_frame_count"] == 1
    assert vision["operation_count"] == 1
    assert vision["actual_units"] == 1
    assert vision["cost_usd"] == 0.0
    assert vision["jobs_opened"] == 0
    assert vision["job_ids"] == []
    assert vision["work_ids"] == []
    # Real capability/offering preserved.
    assert vision["capability"] == "florence-2"
    assert vision["offering"] == "florence-2-large"
    # Two distinct SHA-256s are kept; byte identity is NOT claimed.
    assert str(vision["extracted_frame_sha256"]).startswith("sha256:")
    assert len(str(vision["model_input_sha256"])) == 64
    assert _sha_hex(vision["extracted_frame_sha256"]) != _sha_hex(vision["model_input_sha256"])
    # Model-input dimensions equal the extracted frame and stay within bounds.
    assert 0 < vision["model_input_width"] <= 512
    assert 0 < vision["model_input_height"] <= 512

    assert auto["providers"]["transcription"]["provider"] == "runner"
    assert auto["providers"]["transcription"]["job_ids"] == []
    assert auto["providers"]["transcription"]["work_ids"] == []
    assert auto["providers"]["ranking"]["provider"] == "runner"
    assert auto["providers"]["ranking"]["job_id"] is None
    assert auto["providers"]["ranking"]["work_id"] is None

    # No stage recorded any cost.
    for stage in auto["stage_usage"].values():
        assert stage["cost_usd"] == 0.0
    assert all(entry.get("cost_usd", 0.0) == 0.0 for entry in usage)

    # A real captioned 9:16 clip was produced and is ffprobe-verifiable.
    clip_videos = [
        artifact
        for artifact in recipe_result["artifacts"]
        if artifact["kind"] == "captioned_clip"
    ]
    assert clip_videos, "runner recipe must render at least one captioned clip"
    width, height = _ffprobe_dimensions(Path(clip_videos[0]["path"]))
    assert width * 16 == height * 9  # exact 9:16

    # Publishing is prepared, approval-gated, and strictly local.
    publish_events = [
        event
        for event in recipe_result["events"]
        if event["event_type"] == "publish.ready"
    ]
    assert publish_events
    payload = publish_events[0]["payload"]
    assert payload["external_publishing_performed"] is False
    assert payload["approval_required"] is True

    # Durable execution_proof artifact is emitted on the product surface.
    proof_artifacts = [
        artifact
        for artifact in recipe_result["artifacts"]
        if artifact["kind"] == "execution_proof"
    ]
    assert len(proof_artifacts) == 1
    assert proof_artifacts[0]["result_field"] == "execution_proof_json_path"
    assert proof_artifacts[0]["step_id"] == "runtime_execution_proof"
    proof_path = Path(proof_artifacts[0]["path"])
    assert proof_path.is_file()
    on_disk = json.loads(proof_path.read_text(encoding="utf-8"))
    proof = recipe_result["execution_proof"]
    assert on_disk == proof

    assert proof["schema_version"] == "livepeer.execution_proof.v1"
    assert proof["execution"] == {
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded_capabilities": ["transcription", "ranking"],
        "real_capabilities": ["vision"],
    }
    assert proof["source_materialization"]["materialization_count"] == 1
    # Vision real (not recorded); transcription/ranking recorded; all zero paid.
    v = proof["stages"]["vision"]
    assert v["recorded"] is False and v["t2_eligible"] is False
    assert v["cost_usd"] == 0.0 and v["job_ids"] == [] and v["work_ids"] == []
    assert v["input_kind"] == "extracted_frame" and v["video_uploaded_to_model"] is False
    assert str(v["extracted_frame_sha256"]).startswith("sha256:")
    assert len(str(v["model_input_sha256"])) == 64
    for stage_name in ("transcription", "ranking"):
        stage = proof["stages"][stage_name]
        assert stage["recorded"] is True
        assert stage["provider"] == "runner"
        assert stage["cost_usd"] == 0.0
    assert proof["stages"]["transcription"]["job_ids"] == []
    assert proof["stages"]["transcription"]["work_ids"] == []
    assert proof["stages"]["ranking"]["job_id"] is None
    assert proof["stages"]["ranking"]["work_id"] is None
    assert proof["stages"]["transcription"]["timestamp_source"] == "recorded_synthetic"
    assert proof["stages"]["ranking"]["input_timestamp_source"] == "recorded_synthetic"


def _run_settings() -> dict[str, Any]:
    return {
        "max_clips": 1,
        "min_clip_seconds": 2,
        "max_clip_seconds": 4,
        "ranking_max_total_units": 512,
        "render_width": 1080,
        "render_height": 1920,
        "render_fps": 15,
    }


def test_runner_recipe_fails_closed_on_vision_dimension_mismatch(
    finite_source: Path, tmp_path: Path
) -> None:
    def _run_workflow(video_reference: str | None = None) -> Any:
        # Real frame handed in, but the graph reports mismatched dimensions.
        return _frame_vision_result(video_reference, width=64, height=64)

    context, _ = _context(
        tmp_path, provider="runner", source=finite_source, run_workflow=_run_workflow
    )
    with pytest.raises(
        InputValidationError, match="do not equal the extracted frame dimensions"
    ):
        AutoClipperRuntimeRecipe()(context, _run_settings())


def test_runner_recipe_fails_closed_on_missing_vision_usage(
    finite_source: Path, tmp_path: Path
) -> None:
    def _run_workflow(video_reference: str | None = None) -> Any:
        # No usable usage at all: must not be synthesized into a passing proof.
        return [{"usage": []}]

    context, _ = _context(
        tmp_path, provider="runner", source=finite_source, run_workflow=_run_workflow
    )
    with pytest.raises(InputValidationError, match="runner self-hosted vision proof failed"):
        AutoClipperRuntimeRecipe()(context, _run_settings())


@pytest.mark.parametrize("provider", ["runner", "endpoint"])
def test_recipe_fails_closed_when_vision_workflow_halts(
    finite_source: Path, tmp_path: Path, provider: str
) -> None:
    from livepeer_roboflow.capabilities import CapabilityProviderError

    def _run_workflow(video_reference: str | None = None) -> Any:
        # The block halts on a failed/unreachable capability call before proof.
        raise CapabilityProviderError(
            f"{provider} image-understanding did not succeed (status='failed')"
        )

    context, _ = _context(
        tmp_path, provider=provider, source=finite_source, run_workflow=_run_workflow
    )
    with pytest.raises(CapabilityProviderError):
        AutoClipperRuntimeRecipe()(context, _run_settings())

    # A halted vision stage produces no execution_proof and no final artifacts.
    outputs = tmp_path / "session" / "work" / "auto-clipper" / "outputs"
    assert not (outputs / "execution-proof.json").exists()
    assert not (outputs / "clip-manifest.json").exists()
    assert not (outputs / "publish-manifest.json").exists()
