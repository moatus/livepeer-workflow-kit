from __future__ import annotations

import importlib.util
import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from livepeer_roboflow.auto_clipper.recipe import _build_execution_proof

from scripts import run_phase4_auto_clipper_evidence as MODULE


ROOT = Path(__file__).resolve().parents[1]
CHECKSUM = "sha256:" + "a" * 64


def _artifact(kind: str, name: str, media_type: str) -> dict[str, Any]:
    artifact_id = f"art_{kind}"
    return {
        "artifact_id": artifact_id,
        "manifest_artifact_id": artifact_id,
        "manifest_session_id": "sess_test",
        "session_manifest_kind": kind,
        "manifest_sha256": CHECKSUM,
        "manifest_checksum_matched": True,
        "kind": kind,
        "name": name,
        "path": f"artifacts/{name}",
        "media_type": media_type,
        "bytes": 100,
        "sha256": CHECKSUM,
        "verified": True,
    }


def _inspection() -> dict[str, Any]:
    execution_proof = _artifact(
        "execution_proof",
        "execution-proof.json",
        "application/json",
    )
    execution_proof.update(
        {
            "schema_version": "livepeer.execution_proof.v1",
            "packaged_schema_validated": True,
        }
    )
    required = [
        execution_proof,
        _artifact("transcript_words", "transcript-words.json", "application/json"),
        _artifact("ranked_moments", "ranked-moments.json", "application/json"),
        _artifact("clips_manifest", "clip-manifest.json", "application/json"),
        _artifact("publish_manifest", "publish-manifest.json", "application/json"),
    ]
    return {
        "event_count": 3,
        "event_types": ["clip.rendered", "clip.selected", "publish.ready"],
        "search_document_count": 1,
        "artifacts": {
            "count": 7,
            "materialized_count": 7,
            "checksums_verified": 7,
            "all_checksums_valid": True,
        },
        "source_materialization": {
            "kind": "http",
            "materialization_count": 1,
            "bytes": 1000,
        },
        "word_timestamps": {"model_returned": True, "count": 3},
        "ranked_moment": {"count": 1},
        "captioned_clip": {"count": 1, "aspect_ratio": "9:16"},
        "publishing": {"approval_required": True},
        "paid_calls": {
            "vision": {
                "count": 1,
                "provider": "endpoint",
                "capability": "openai:vision",
                "offering": "generic-vision-v1",
                "actual_units": 1,
                "max_total_units": 1,
                "job_ids_present": 1,
                "work_ids_present": 1,
            },
            "transcription": {"count": 1, "actual_units": 18},
            "ranking": {"count": 1, "actual_units": 90},
        },
        "vision": {
            "provider": "endpoint",
            "capability": "openai:vision",
            "offering": "generic-vision-v1",
            "real_network": True,
            "paid": True,
            "analysis_mode": "detailed_caption",
            "input_kind": "extracted_frame",
            "sampled_frame_count": 1,
            "operation_count": 1,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "catalog_selection": {
                "catalog_compatibility_verified": True,
                "catalog_selection_method": "livepeer_modules.choose_image_understanding",
                "interaction_mode": "http-reqresp@v0",
                "accepts_image_input": True,
                "image_generation": False,
                "text_only": False,
                "selected_capability": "openai:vision",
                "selected_offering": "generic-vision-v1",
            },
            "input": {
                "sha256": "a" * 64,
                "bytes": 4096,
                "width": 320,
                "height": 180,
            },
            "usage": {"actual_units": 1, "max_total_units": 1},
            "payment": {
                "observed": True,
                "quote_id_present": True,
                "cost_usd": 0.01,
            },
        },
        "transcription": {
            "provider": "endpoint",
            "capability": "openai:audio-transcriptions",
            "offering": "whisper-large-v3",
            "real_network": True,
            "paid": True,
            "timestamp_source": "model",
            "word_count": 3,
            "word_samples": [
                {"text": "one", "start": 0.1, "end": 0.3},
                {"text": "two", "start": 0.4, "end": 0.7},
            ],
            "usage": {"actual_units": 18, "max_total_units": 22},
            "payment": {
                "observed": True,
                "quote_id_present": True,
                "cost_usd": 0.01,
            },
        },
        "ranking": {
            "provider": "endpoint",
            "capability": "openai:chat-completions",
            "offering": "dynamic-qwen",
            "real_network": True,
            "paid": True,
            "used_word_timestamps": True,
            "candidate_count": 2,
            "usage": {"actual_units": 90, "max_total_units": 512},
            "payment": {
                "observed": True,
                "quote_id_present": True,
                "cost_usd": 0.2,
            },
        },
        "total_payment": {
            "cost_usd": 0.22,
            "max_cost_usd": 2,
            "within_cap": True,
            "includes": ["vision", "transcription", "ranking"],
        },
        "stage_caps": {
            "transcribe": {
                "artifacts": 1,
                "max_artifacts": 2,
                "artifact_bytes": 100,
                "max_artifact_bytes": 1000,
                "cost_usd": 0.01,
                "max_cost_usd": 1,
                "enforced": True,
            },
            "rank": {
                "artifacts": 1,
                "max_artifacts": 1,
                "artifact_bytes": 100,
                "max_artifact_bytes": 1000,
                "cost_usd": 0.2,
                "max_cost_usd": 1,
                "enforced": True,
            },
            "render": {
                "artifacts": 2,
                "max_artifacts": 2,
                "artifact_bytes": 200,
                "max_artifact_bytes": 1000,
                "cost_usd": 0,
                "max_cost_usd": 0,
                "enforced": True,
            },
            "publish": {
                "artifacts": 2,
                "max_artifacts": 2,
                "artifact_bytes": 200,
                "max_artifact_bytes": 1000,
                "cost_usd": 0,
                "max_cost_usd": 0,
                "enforced": True,
            },
        },
        "session": {
            "session_id": "sess_test",
            "state": "completed",
            "events_jsonl_validated": True,
        },
        "runtime_events": [
            {
                "sequence": 1,
                "schema_version": "livepeer.event.v1",
                "session_id": "sess_test",
                "event_type": "clip.selected",
            },
            {
                "sequence": 2,
                "schema_version": "livepeer.event.v1",
                "session_id": "sess_test",
                "event_type": "clip.rendered",
            },
            {
                "sequence": 3,
                "schema_version": "livepeer.event.v1",
                "session_id": "sess_test",
                "event_type": "publish.ready",
            },
        ],
        "required_artifacts": required,
        "execution_proof": {
            "artifact_id": execution_proof["artifact_id"],
            "manifest_artifact_id": execution_proof["manifest_artifact_id"],
            "manifest_session_id": "sess_test",
            "sha256": CHECKSUM,
            "manifest_sha256": CHECKSUM,
            "manifest_checksum_matched": True,
            "schema_version": "livepeer.execution_proof.v1",
            "packaged_schema_validated": True,
        },
        "selection_limits": {
            "min_clip_seconds": 15,
            "max_clip_seconds": 18,
            "max_clips": 1,
        },
        "clips": [
            {
                "clip_id": "candidate-001",
                "start_seconds": 0,
                "end_seconds": 18,
                "score": 0.9,
                "video": _artifact(
                    "captioned_clip", "candidate-001.mp4", "video/mp4"
                ),
                "captions": _artifact(
                    "clip_captions",
                    "candidate-001.srt",
                    "application/x-subrip",
                ),
                "ffprobe": {
                    "verified": True,
                    "width": 360,
                    "height": 640,
                    "duration_seconds": 18,
                    "video_codec": "h264",
                },
                "caption_burned_verified": True,
            }
        ],
        "publish_handoff": {
            "state": "prepared",
            "approval_required": True,
            "external_upload_performed": False,
        },
    }


def _phase4_gate() -> Any:
    spec = importlib.util.spec_from_file_location(
        "phase4_gate",
        ROOT / "gates" / "phase-4" / "run.py",
    )
    assert spec and spec.loader
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    return gate


def _endpoint_execution_proof() -> tuple[dict[str, Any], dict[str, Any]]:
    materialization = {
        "kind": "http",
        "materialization_count": 1,
        "bytes": 1000,
    }
    providers = {
        "vision": {
            "provider": "endpoint",
            "capability": "openai:vision",
            "offering": "generic-vision-v1",
            "actual_units": 1,
            "max_total_units": 1,
            "jobs_opened": 1,
            "job_ids": ["job-vision"],
            "work_ids": ["work-vision"],
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "model_input_sha256": "b" * 64,
            "model_input_width": 320,
            "model_input_height": 180,
            "model_input_bytes": 4096,
            "sampled_frame_count": 1,
            "operation_count": 1,
            "cost_usd": 0.01,
        },
        "transcription": {
            "provider": "endpoint",
            "capability": "openai:audio-transcriptions",
            "offering": "whisper-large-v3",
            "actual_units": 18,
            "job_ids": ["job-transcription"],
            "work_ids": ["work-transcription"],
            "timestamp_source": "model",
            "usage": {"cost_usd": 0.01},
        },
        "ranking": {
            "provider": "endpoint",
            "capability": "openai:chat-completions",
            "offering": "dynamic-qwen",
            "actual_units": 90,
            "job_id": "job-ranking",
            "work_id": "work-ranking",
            "usage": {"cost_usd": 0.2},
        },
    }
    proof = _build_execution_proof(
        provider_name="endpoint",
        vision=providers["vision"],
        transcription=providers["transcription"],
        transcription_offering=type(
            "Offering",
            (),
            {
                "capability": providers["transcription"]["capability"],
                "offering": providers["transcription"]["offering"],
            },
        )(),
        ranking=providers["ranking"],
        materialization=materialization,
        frame_meta={"sha256": "sha256:" + "a" * 64},
    )
    return proof, {"materialization": materialization, "providers": providers}


def test_run_arguments_use_declared_pack_inputs_and_tight_caps(tmp_path: Path) -> None:
    arguments = MODULE.run_arguments(
        source_url="http://127.0.0.1:1234/source.mp4",
        session_dir=tmp_path / "session",
    )

    assert arguments[:2] == ["run-session", "auto-clipper"]
    assert arguments[arguments.index("--provider") + 1] == "endpoint"
    assert arguments[arguments.index("--max-fps") + 1] == "0.05"
    assert arguments[arguments.index("--audio-max-total-units") + 1] == "22"
    assert arguments[arguments.index("--max-cost-usd") + 1] == "2.0"
    inputs = [
        arguments[index + 1]
        for index, value in enumerate(arguments)
        if value == "--input"
    ]
    assert inputs == [
        "max_clips=1",
        "min_clip_seconds=15",
        "max_clip_seconds=18",
        "render_width=360",
        "render_height=640",
        "render_fps=12",
        "caption_font_size=24",
    ]
    assert "--recipe-setting" not in arguments


def test_generated_fixture_is_finite_speech_video(tmp_path: Path) -> None:
    fixture = MODULE.create_fixture(tmp_path)

    assert fixture.path.is_file()
    assert 16 <= fixture.duration_seconds <= 20
    assert fixture.has_audio is True
    assert fixture.has_video is True
    assert fixture.width == 320
    assert fixture.height == 180
    assert len(fixture.sha256) == 64


def test_evidence_matches_phase4_gate_contract(tmp_path: Path) -> None:
    fixture_path = tmp_path / "source.mp4"
    fixture_path.write_bytes(b"fixture")
    fixture = MODULE.Fixture(
        path=fixture_path,
        sha256="b" * 64,
        bytes=7,
        duration_seconds=18,
        width=320,
        height=180,
        has_audio=True,
        has_video=True,
    )
    evidence = MODULE.build_evidence(
        fixture=fixture,
        server=MODULE.ServerResult(
            url="http://127.0.0.1:1234/source.mp4",
            requests=1,
            requested_paths=("/source.mp4",),
            stopped=True,
            port_released=True,
        ),
        cli_payload={
            "schema_version": "livepeer.cli.v1",
            "pack": "auto-clipper",
            "provider": "endpoint",
            "state": "completed",
            "session_id": "sess_test",
            "budgets": {},
        },
        inspection=_inspection(),
        run_arguments=["run-session", "auto-clipper"],
        cleanup={
            "source_removed": True,
            "workdir_removed": True,
            "processes_stopped": True,
            "orphan_processes_absent": True,
        },
        captured_at="2026-07-19T00:00:00Z",
        evidence_id="phase4-test",
    )

    assert evidence["vision"]["input_kind"] == "extracted_frame"
    assert evidence["vision"]["input"]["sha256"] == "a" * 64
    assert "model_input" not in evidence["vision"]
    gate = _phase4_gate()
    assert gate._validate_t2(evidence) == []


def test_t2_gate_rejects_missing_or_mismatched_execution_proof(
    tmp_path: Path,
) -> None:
    fixture_path = tmp_path / "source.mp4"
    fixture_path.write_bytes(b"fixture")
    fixture = MODULE.Fixture(
        path=fixture_path,
        sha256="b" * 64,
        bytes=7,
        duration_seconds=18,
        width=320,
        height=180,
        has_audio=True,
        has_video=True,
    )
    evidence = MODULE.build_evidence(
        fixture=fixture,
        server=MODULE.ServerResult(
            url="http://127.0.0.1:1234/source.mp4",
            requests=1,
            requested_paths=("/source.mp4",),
            stopped=True,
            port_released=True,
        ),
        cli_payload={
            "schema_version": "livepeer.cli.v1",
            "pack": "auto-clipper",
            "provider": "endpoint",
            "state": "completed",
            "session_id": "sess_test",
            "budgets": {},
        },
        inspection=_inspection(),
        run_arguments=["run-session", "auto-clipper"],
        cleanup={
            "source_removed": True,
            "workdir_removed": True,
            "processes_stopped": True,
            "orphan_processes_absent": True,
        },
    )
    gate = _phase4_gate()

    missing = deepcopy(evidence)
    missing["required_artifacts"] = [
        row
        for row in missing["required_artifacts"]
        if row["kind"] != "execution_proof"
    ]
    assert any(
        "required artifact kinds differ" in failure
        for failure in gate._validate_t2(missing)
    )

    mismatched = deepcopy(evidence)
    mismatched["execution_proof"]["manifest_sha256"] = "sha256:" + "f" * 64
    assert any(
        "execution proof schema/manifest id/checksum correlation is invalid"
        in failure
        for failure in gate._validate_t2(mismatched)
    )


def test_endpoint_execution_proof_is_schema_validated_and_correlated() -> None:
    proof, expected = _endpoint_execution_proof()

    assert (
        MODULE._validate_endpoint_execution_proof(
            proof,
            materialization=expected["materialization"],
            providers=expected["providers"],
        )
        == proof
    )

    mutated = deepcopy(proof)
    mutated["stages"]["ranking"]["job_id"] = "job-other"
    with pytest.raises(MODULE.EvidenceError, match="ranking provenance"):
        MODULE._validate_endpoint_execution_proof(
            mutated,
            materialization=expected["materialization"],
            providers=expected["providers"],
        )

    missing_schema_field = deepcopy(proof)
    del missing_schema_field["recipe"]
    with pytest.raises(MODULE.EvidenceError, match="packaged schema"):
        MODULE._validate_endpoint_execution_proof(
            missing_schema_field,
            materialization=expected["materialization"],
            providers=expected["providers"],
        )


@pytest.mark.parametrize(
    ("include_execution_proof", "mismatch_execution_checksum", "message"),
    [
        (False, False, "required Auto-Clipper artifact kinds are incomplete"),
        (True, True, "artifact execution_proof checksum mismatch"),
    ],
)
def test_artifact_manifest_fails_closed_for_execution_proof_mutations(
    tmp_path: Path,
    include_execution_proof: bool,
    mismatch_execution_checksum: bool,
    message: str,
) -> None:
    session_dir = tmp_path / "session"
    artifact_dir = session_dir / "artifacts"
    artifact_dir.mkdir(parents=True)
    kinds = [
        "transcript_words",
        "ranked_moments",
        "clips_manifest",
        "publish_manifest",
        "captioned_clip",
        "clip_captions",
    ]
    if include_execution_proof:
        kinds.insert(0, "execution_proof")
    entries = []
    for kind in kinds:
        path = artifact_dir / f"{kind}.json"
        path.write_text(f'{{"kind":"{kind}"}}', encoding="utf-8")
        checksum = f"sha256:{MODULE._sha256(path)}"
        if kind == "execution_proof" and mismatch_execution_checksum:
            checksum = "sha256:" + "0" * 64
        entries.append(
            {
                "artifact_id": f"art_{kind}",
                "kind": kind,
                "uri": f"artifact://sess_test/{kind}.json",
                "mime_type": "application/json",
                "checksum": checksum,
                "bytes": path.stat().st_size,
                "local_path": str(path),
            }
        )
    manifest = MODULE.ArtifactManifest.model_validate(
        {
            "session_id": "sess_test",
            "root_uri": "artifact://sess_test/",
            "artifacts": entries,
        }
    )

    with pytest.raises(MODULE.EvidenceError, match=message):
        MODULE._validate_artifacts(manifest, session_dir=session_dir)


def test_evidence_distinguishes_materialization_from_http_probes(
    tmp_path: Path,
) -> None:
    fixture_path = tmp_path / "source.mp4"
    fixture_path.write_bytes(b"fixture")
    fixture = MODULE.Fixture(
        path=fixture_path,
        sha256="b" * 64,
        bytes=7,
        duration_seconds=18,
        width=320,
        height=180,
        has_audio=True,
        has_video=True,
    )

    evidence = MODULE.build_evidence(
        fixture=fixture,
        server=MODULE.ServerResult(
            url="http://127.0.0.1:1234/source.mp4",
            requests=3,
            requested_paths=("/source.mp4", "/source.mp4", "/source.mp4"),
            stopped=True,
            port_released=True,
        ),
        cli_payload={"state": "completed"},
        inspection=_inspection(),
        run_arguments=[],
        cleanup={
            "source_removed": True,
            "workdir_removed": True,
            "processes_stopped": True,
            "orphan_processes_absent": True,
        },
    )

    materialization = evidence["source"]["materialization"]
    assert materialization["materialized_once"] is True
    assert materialization["materialization_count"] == 1
    assert materialization["http_request_count"] == 3
    assert materialization["http_requests_include_transport_probes"] is True


def test_subprocess_cli_classifies_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise MODULE.subprocess.TimeoutExpired(cmd=["python"], timeout=17)

    monkeypatch.setattr(MODULE.subprocess, "run", timeout)
    with pytest.raises(MODULE.RunSessionError) as caught:
        MODULE.SubprocessCLI(python="python", timeout_seconds=17).invoke(
            ["run-session", "auto-clipper"]
        )

    assert caught.value.error_class == "TimeoutExpired"
    assert caught.value.stage == "workflow_execution"
    assert "17s timeout" in str(caught.value)


def test_failed_evidence_is_sanitized_and_preserves_open_job_diagnostics(
    tmp_path: Path,
) -> None:
    secret = "pymth_live_secret_value"
    fixture_path = tmp_path / "source.mp4"
    fixture_path.write_bytes(b"fixture")
    failure = MODULE.RunSessionError(
        f"broker timeout using {secret}",
        error_class="TimeoutExpired",
        stage="workflow_execution",
    )

    evidence = MODULE.build_failed_evidence(
        error=failure,
        session_snapshot={
            "session_id": "sess_failure",
            "state": "running",
            "opened_vision_job_count": 1,
            "opened_vision_jobs": [
                {
                    "job_id": "job-1",
                    "capability": "openai:vision",
                    "payment_envelope": secret,
                }
            ],
            "settlement_visibility": "unknown_after_interrupted_broker_wait",
        },
        cleanup={
            "source_removed": True,
            "workdir_removed": True,
            "processes_stopped": True,
            "orphan_processes_absent": True,
        },
        fixture=MODULE.Fixture(
            path=fixture_path,
            sha256="b" * 64,
            bytes=7,
            duration_seconds=18,
            width=320,
            height=180,
            has_audio=True,
            has_video=True,
        ),
        server=MODULE.ServerResult(
            url="http://127.0.0.1:1234/source.mp4",
            requests=2,
            requested_paths=("/source.mp4", "/source.mp4"),
            stopped=True,
            port_released=True,
        ),
        secret_values=(secret,),
    )

    encoded = json.dumps(evidence)
    assert evidence["status"] == "failed"
    assert evidence["failure"]["error_class"] == "TimeoutExpired"
    assert evidence["session"]["opened_vision_job_count"] == 1
    assert evidence["session"]["opened_vision_jobs"][0][
        "payment_envelope"
    ] == "[REDACTED]"
    assert secret not in encoded


def test_sanitize_removes_configured_credentials() -> None:
    secret = "pymth_live_DO_NOT_PERSIST"
    clean = MODULE.sanitize(
        {"api_key": secret, "message": f"failed with {secret}"},
        secret_values=(secret,),
    )

    assert secret not in json.dumps(clean)
    assert clean["api_key"] == "[REDACTED]"
    MODULE._assert_secret_free(clean, secret_values=(secret,))


def test_no_compatible_offering_record_is_hashed_semantic_and_unpaid() -> None:
    evidence = MODULE.no_compatible_vision_evidence(
        catalog={"items": [{"name": "openai:chat-completions"}]},
        observed_at="2026-07-27T12:00:00Z",
    )
    blocker = evidence["blocker"]

    assert len(blocker["catalog_sha256"]) == 64
    assert blocker["requested_task"] == "image_understanding"
    assert blocker["compatible_offering_count"] == 0
    assert blocker["paid_call_attempted"] is False
