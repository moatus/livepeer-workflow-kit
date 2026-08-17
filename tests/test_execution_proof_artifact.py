"""Contract tests for the durable ``execution_proof`` Auto-Clipper artifact.

Covers schema validity, that the real builder output validates against the
packaged schema for both providers, the runner/endpoint provenance split,
durable checksumming through the artifact store, and fail-closed required
behavior. Hermetic: uses the real ``_build_execution_proof`` builder rather than
running the full session pipeline.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import jsonschema
import pytest

from livepeer_roboflow.auto_clipper.recipe import _build_execution_proof
from livepeer_roboflow.auto_clipper.recorded import (
    RecordedRanker,
    recorded_transcription_offering,
    runner_vision_provenance,
)
from livepeer_roboflow.session_runtime.artifacts import ArtifactStore

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "schemas" / "artifacts" / "execution_proof.v1.json"

_FRAME_META = {"sha256": "sha256:" + "a" * 64, "width": 320, "height": 180, "bytes": 9000}


def _schema() -> Dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _runner_vision() -> Dict[str, Any]:
    raw = {
        "provider": "endpoint",
        "capability": "florence-2",
        "offering": "florence-2-large",
        "actual_units": 1,
        "max_total_units": 1,
        "jobs_opened": 0,
        "job_ids": [],
        "work_ids": [],
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "model_input_width": 320,
        "model_input_height": 180,
        "model_input_bytes": 30_000,
        "model_input_sha256": "b" * 64,
        "cost_usd": 0.0,
    }
    return runner_vision_provenance(raw, _FRAME_META)


def _runner_proof() -> Dict[str, Any]:
    ranking = RecordedRanker().rank_moments(
        [{"candidate_id": "candidate-001", "start": 0.0, "end": 4.0, "text": "alpha beta"}],
        provider="runner",
        max_output_moments=1,
    )
    transcription = {
        "actual_units": 0,
        "job_ids": [],
        "work_ids": [],
        "usage": {"cost_usd": 0.0},
        "timestamp_source": "recorded_synthetic",
    }
    return _build_execution_proof(
        provider_name="runner",
        vision=_runner_vision(),
        transcription=transcription,
        transcription_offering=recorded_transcription_offering(),
        ranking=ranking,
        materialization={"kind": "local", "materialization_count": 1, "bytes": 123},
        frame_meta=_FRAME_META,
    )


def _endpoint_proof() -> Dict[str, Any]:
    vision = {
        "provider": "endpoint",
        "capability": "qwen2-vl",
        "offering": "qwen2-vl-7b",
        "actual_units": 1,
        "max_total_units": 1,
        "jobs_opened": 1,
        "job_ids": ["vision-job"],
        "work_ids": ["vision-work"],
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "model_input_width": 320,
        "model_input_height": 180,
        "model_input_bytes": 30_000,
        "model_input_sha256": "c" * 64,
        "cost_usd": 0.4,
    }
    transcription = {
        "actual_units": 2,
        "job_ids": ["job-a"],
        "work_ids": ["work-a"],
        "usage": {"cost_usd": 0.5},
    }
    ranking = {
        "capability": "openai:chat-completions",
        "offering": "qwen",
        "actual_units": 32,
        "job_id": "job-b",
        "work_id": "work-b",
        "usage": {"cost_usd": 0.3},
    }
    return _build_execution_proof(
        provider_name="endpoint",
        vision=vision,
        transcription=transcription,
        transcription_offering=SimpleNamespace(
            capability="openai:audio-transcriptions", offering="whisper-large-v3"
        ),
        ranking=ranking,
        materialization={"kind": "http", "materialization_count": 1, "bytes": 733264},
        frame_meta=_FRAME_META,
    )


def test_schema_file_is_valid_and_versioned() -> None:
    schema = _schema()
    jsonschema.Draft202012Validator.check_schema(schema)
    version = schema["properties"]["schema_version"]
    assert version["const"] == "livepeer.execution_proof.v1"
    assert version["default"] == "livepeer.execution_proof.v1"


def test_runner_proof_validates_and_splits_recorded_from_real() -> None:
    proof = _runner_proof()
    jsonschema.validate(proof, _schema())

    assert proof["execution"]["provider"] == "runner"
    assert proof["execution"]["t2_eligible"] is False
    assert proof["execution"]["recorded_capabilities"] == ["transcription", "ranking"]
    assert proof["execution"]["real_capabilities"] == ["vision"]

    vision = proof["stages"]["vision"]
    assert vision["recorded"] is False  # real self-hosted vision
    assert vision["cost_usd"] == 0.0
    assert vision["job_ids"] == [] and vision["work_ids"] == []
    assert vision["video_uploaded_to_model"] is False
    assert vision["extracted_frame_sha256"] == "sha256:" + "a" * 64
    assert vision["model_input_sha256"] == "b" * 64  # distinct from the frame hash
    assert vision["model_input_width"] == 320 and vision["model_input_height"] == 180

    for name in ("transcription", "ranking"):
        stage = proof["stages"][name]
        assert stage["recorded"] is True
        assert stage["payment_handling"] == "none"
        assert stage["testing_tier"] == "T1"
        assert stage["cost_usd"] == 0.0
    assert proof["stages"]["transcription"]["job_ids"] == []
    assert proof["stages"]["ranking"]["job_id"] is None
    assert proof["stages"]["transcription"]["timestamp_source"] == "recorded_synthetic"
    assert proof["stages"]["ranking"]["input_timestamp_source"] == "recorded_synthetic"


def test_endpoint_proof_validates_and_preserves_paid_stage_data() -> None:
    proof = _endpoint_proof()
    jsonschema.validate(proof, _schema())

    assert proof["execution"]["provider"] == "endpoint"
    assert proof["execution"]["payment_handling"] == "paid"
    assert proof["execution"]["t2_eligible"] is True

    assert proof["stages"]["vision"]["recorded"] is False
    assert proof["stages"]["vision"]["job_ids"] == ["vision-job"]
    assert proof["stages"]["vision"]["cost_usd"] == 0.4
    t = proof["stages"]["transcription"]
    assert t["recorded"] is False
    assert t["job_ids"] == ["job-a"] and t["work_ids"] == ["work-a"]
    assert t["cost_usd"] == 0.5
    assert t["timestamp_source"] == "model"
    r = proof["stages"]["ranking"]
    assert r["job_id"] == "job-b" and r["work_id"] == "work-b"
    assert r["cost_usd"] == 0.3
    assert r["input_timestamp_source"] == "model"


def test_execution_proof_is_durably_checksummed_by_artifact_store(tmp_path: Path) -> None:
    proof = _runner_proof()
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    source = session_dir / "execution-proof.json"
    payload = json.dumps(proof, indent=2, sort_keys=True) + "\n"
    source.write_text(payload, encoding="utf-8")

    store = ArtifactStore("sess_test", session_dir)
    entry = store.add(
        "execution_proof",
        source,
        "runtime_execution_proof",
        mime_type="application/json",
        required=True,
    )
    expected = "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()
    assert entry.kind == "execution_proof"
    assert entry.checksum == expected
    assert entry.bytes == len(payload.encode("utf-8"))


def test_missing_required_execution_proof_fails_closed(tmp_path: Path) -> None:
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    store = ArtifactStore("sess_test", session_dir)
    with pytest.raises(FileNotFoundError):
        store.add("execution_proof", None, "runtime_execution_proof", required=True)
