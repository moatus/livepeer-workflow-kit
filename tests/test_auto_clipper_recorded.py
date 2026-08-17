"""Unit tests for the deterministic, non-paid recorded ``runner`` providers.

These providers back the explicit T1 Auto-Clipper development path
(Decision 011). They must be deterministic, model-shaped, clearly synthetic,
and free of any paid identifiers or cost.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from livepeer_roboflow.auto_clipper.models import InputValidationError
from livepeer_roboflow.auto_clipper.recorded import (
    RECORDED_RANKING_OFFERING,
    RECORDED_TRANSCRIPTION_OFFERING,
    RecordedRanker,
    RecordedTranscriber,
    recorded_transcription_offering,
    runner_vision_provenance,
)


def _valid_vision_usage(model_sha_hex: str) -> dict[str, object]:
    """A real self-hosted vision usage row that proves one bounded image op.

    ``model_sha_hex`` is the authoritative hash of the bytes the workflow sent the
    model; it legitimately differs from the extracted-file SHA.
    """

    return {
        "provider": "endpoint",  # as emitted by _workflow_vision_usage; re-stamped
        "capability": "florence-2",
        "offering": "florence-2-large",
        "actual_units": 1,
        "max_total_units": 1,
        "jobs_opened": 0,
        "job_ids": [],
        "work_ids": [],
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "model_input_width": 512,
        "model_input_height": 288,
        "model_input_bytes": 40_000,
        "model_input_sha256": model_sha_hex,
        "cost_usd": 0.0,
    }


# Extracted local frame: distinct SHA from the model input, same dimensions.
_FRAME_META = {
    "sha256": "sha256:" + "a" * 64,
    "width": 512,
    "height": 288,
    "bytes": 12_345,
}


@pytest.fixture(scope="module")
def finite_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required")
    path = tmp_path_factory.mktemp("recorded-source") / "source.mp4"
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


def test_recorded_transcriber_emits_monotonic_bounded_words(finite_source: Path) -> None:
    transcriber = RecordedTranscriber()
    result = transcriber.transcribe_audio_file(
        str(finite_source),
        chunk_size_seconds=30.0,
        capability="openai:audio-transcriptions",
        offering="ignored",
        response_format="verbose_json",
        max_total_units=64,
    )

    assert result["word_timestamps_available"] is True
    assert result["timestamp_source"] == "recorded_synthetic"
    words = result["words"]
    assert words, "recorded transcriber must return at least one word"

    previous_start = -1.0
    for word in words:
        assert word["end"] > word["start"]
        assert word["start"] >= previous_start
        assert word["end"] <= 4.0 + 0.001  # bounded inside the finite source
        previous_start = word["start"]

    # Non-paid contract: no cost, no paid identifiers.
    assert result["actual_units"] == 0
    assert result["job_ids"] == []
    assert result["work_ids"] == []
    assert result["usage"]["cost_usd"] == 0.0
    assert result["usage"]["recorded"] is True
    assert result["usage"]["t2_eligible"] is False


def test_recorded_transcriber_is_deterministic(finite_source: Path) -> None:
    first = RecordedTranscriber().transcribe_audio_file(str(finite_source))
    second = RecordedTranscriber().transcribe_audio_file(str(finite_source))
    assert first["words"] == second["words"]


def test_recorded_offering_identity_is_synthetic() -> None:
    offering = recorded_transcription_offering()
    assert offering.capability == "openai:audio-transcriptions"
    assert offering.offering == RECORDED_TRANSCRIPTION_OFFERING == "recorded-synthetic-stt"


def test_recorded_ranker_scores_and_bounds_candidates() -> None:
    candidates = [
        {"candidate_id": "candidate-001", "start": 0.0, "end": 4.0, "text": "alpha beta gamma"},
        {"candidate_id": "candidate-002", "start": 2.0, "end": 4.0, "text": "delta epsilon"},
        {"candidate_id": "candidate-003", "start": 3.0, "end": 4.0, "text": "zeta"},
    ]
    ranker = RecordedRanker()
    payload = ranker.rank_moments(
        candidates,
        provider="runner",
        max_total_units=512,
        max_output_moments=2,
        max_tokens=128,
    )

    assert payload["provider"] == "runner"
    assert payload["offering"] == RECORDED_RANKING_OFFERING
    assert payload["actual_units"] == 0
    assert payload["job_id"] is None
    assert payload["work_id"] is None
    assert payload["usage"]["cost_usd"] == 0.0

    moments = payload["ranked_moments"]
    assert len(moments) == 2  # bounded by max_output_moments
    scores = [moment["score"] for moment in moments]
    assert scores == sorted(scores, reverse=True)  # deterministic descending
    for moment in moments:
        assert moment["title"]
        assert moment["candidate_id"]

    # Determinism across instances.
    again = RecordedRanker().rank_moments(candidates, max_output_moments=2)
    assert again["ranked_moments"] == moments


def test_runner_vision_provenance_accepts_distinct_valid_hashes() -> None:
    # The model input hash legitimately differs from the extracted-file hash
    # (JPEG decode + re-encode through stock InferencePipeline). This is accepted.
    raw = _valid_vision_usage("b" * 64)
    stamped = runner_vision_provenance(raw, _FRAME_META)

    assert stamped["provider"] == "runner"
    # Real self-hosted vision is NOT recorded.
    assert stamped["recorded"] is False
    assert stamped["t2_eligible"] is False
    assert stamped["payment_handling"] == "none"
    assert stamped["execution_mode"] == "self_hosted"
    assert stamped["input_kind"] == "extracted_frame"
    assert stamped["sampled_frame_count"] == 1
    assert stamped["operation_count"] == 1
    assert stamped["actual_units"] == 1
    assert stamped["max_total_units"] == 1
    assert stamped["jobs_opened"] == 0
    assert stamped["job_ids"] == []
    assert stamped["work_ids"] == []
    assert stamped["cost_usd"] == 0.0
    assert stamped["video_uploaded_to_model"] is False
    assert stamped["model_input_kind"] == "image"
    # Real capability/offering are preserved, not overwritten.
    assert stamped["capability"] == "florence-2"
    assert stamped["offering"] == "florence-2-large"
    # Both hashes are kept distinct; they are NOT equated.
    assert stamped["extracted_frame_sha256"] == "sha256:" + "a" * 64
    assert stamped["model_input_sha256"] == "b" * 64
    assert stamped["extracted_frame_sha256"] != "sha256:" + str(stamped["model_input_sha256"])


def test_runner_vision_provenance_fails_closed_on_missing_model_hash() -> None:
    raw = _valid_vision_usage("b" * 64)
    raw["model_input_sha256"] = ""
    with pytest.raises(InputValidationError, match="did not report a valid model_input_sha256"):
        runner_vision_provenance(raw, _FRAME_META)


def test_runner_vision_provenance_fails_closed_on_malformed_model_hash() -> None:
    raw = _valid_vision_usage("not-a-valid-sha")
    with pytest.raises(InputValidationError, match="did not report a valid model_input_sha256"):
        runner_vision_provenance(raw, _FRAME_META)


def test_runner_vision_provenance_fails_closed_on_missing_frame_hash() -> None:
    raw = _valid_vision_usage("b" * 64)
    frame_meta = {**_FRAME_META, "sha256": ""}
    with pytest.raises(InputValidationError, match="extracted frame SHA-256 is missing"):
        runner_vision_provenance(raw, frame_meta)


def test_runner_vision_provenance_fails_closed_on_dimension_mismatch() -> None:
    raw = _valid_vision_usage("b" * 64)
    raw["model_input_width"] = 500  # frame is 512 wide
    with pytest.raises(InputValidationError, match="do not equal the extracted frame dimensions"):
        runner_vision_provenance(raw, _FRAME_META)


@pytest.mark.parametrize(
    "mutation, match",
    [
        ({"actual_units": 0}, "exactly one image unit"),
        ({"actual_units": 2}, "exactly one image unit"),
        ({"max_total_units": 2}, "max_total_units must equal one"),
        ({"video_uploaded_to_model": True}, "no video payload"),
        ({"model_input_kind": "video"}, "model input must be an image"),
        ({"cost_usd": 0.01}, "zero cost"),
        ({"job_ids": ["job-1"]}, "no paid job/work identifiers"),
        ({"work_ids": ["work-1"]}, "no paid job/work identifiers"),
        ({"jobs_opened": 1}, "no paid job/work identifiers"),
        ({"model_input_width": 999, "model_input_height": 999}, "exceed 512px"),
        ({"model_input_bytes": 2 * 1024 * 1024}, "model_input_bytes must be positive"),
        ({"model_input_bytes": 0}, "model_input_bytes must be positive"),
    ],
)
def test_runner_vision_provenance_fails_closed_on_tampered_usage(
    mutation: dict[str, object], match: str
) -> None:
    raw = _valid_vision_usage("b" * 64)
    raw.update(mutation)
    with pytest.raises(InputValidationError, match=match):
        runner_vision_provenance(raw, _FRAME_META)
