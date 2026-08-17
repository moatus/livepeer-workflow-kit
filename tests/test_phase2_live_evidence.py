from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scripts.run_phase2_live_evidence import (
    CANONICAL_WORKFLOW,
    PROVENANCE_NAME,
    EvidenceError,
    EvidenceInputs,
    TierRunSpec,
    _paid_modalities,
    build_evidence,
    run_live_tiers,
)


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _vision_proof(source_sha256: str, job_id: str) -> dict[str, Any]:
    return {
        "schema_version": "livepeer.paid_vision_t2.v1",
        "paid": True,
        "real_network": True,
        "provider": "endpoint",
        "capability": "openai:vision",
        "offering": "generic-vision-v1",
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
        "operation": "screen_understanding",
        "input_kind": "extracted_frame",
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "input_count": 1,
        "operation_count": 1,
        "job_count": 1,
        "job_ids": [job_id],
        "actual_units": 1,
        "max_total_units": 1,
        "payment_metadata_present": True,
        "input": {
            "sha256": "a" * 64,
            "bytes": 4096,
            "width": 320,
            "height": 180,
        },
        "extraction": {
            "frame_count": 1,
            "source_sha256": source_sha256,
            "frame_index": 0,
        },
        "sampling": {
            "requested_duration_seconds": 5,
            "requested_max_fps": 0.2,
            "requested_frame_ceiling": 1,
        },
    }


def _add_vision_proofs(evidence: dict[str, Any]) -> dict[str, Any]:
    for row in evidence["ingest_tier_coverage"]:
        row["execution"]["paid_units"]["vision"].update(
            _vision_proof(
                row["source"]["fixture_sha256"],
                f"job-tier-{row['tier']}",
            )
        )
    return evidence


def _gate() -> ModuleType:
    path = Path(__file__).resolve().parents[1] / "gates" / "phase-2" / "run.py"
    spec = importlib.util.spec_from_file_location("phase2_live_cross_contract_gate", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_session(
    session: Path,
    *,
    tier: int,
    source_type: str,
    session_id: str,
    source: Path,
) -> None:
    artifacts_dir = session / "artifacts"
    artifacts_dir.mkdir(parents=True)
    transcript_events = artifacts_dir / "transcript-events.jsonl"
    transcript_text = artifacts_dir / "transcript.txt"
    transcript_events.write_text('{"text":"hello"}\n', encoding="utf-8")
    transcript_text.write_text("hello\n", encoding="utf-8")
    from PIL import Image

    model_input = session / "model-input-frame-0.jpg"
    Image.new("RGB", (320, 180), "white").save(model_input, quality=80)
    model_input_sha256 = _sha256(model_input)
    model_input_bytes = model_input.stat().st_size

    event = {
        "schema_version": "livepeer.event.v1",
        "event_id": "evt_1",
        "session_id": session_id,
        "event_type": "meeting.transcript.segment",
        "producer_step_id": "runtime_audio_transcription",
        "created_at": "2026-07-19T00:00:00Z",
        "media_start_seconds": 0.0,
        "media_end_seconds": 1.0,
        "source_refs": [],
        "artifact_refs": [],
        "causal_event_ids": [],
        "payload": {"text": "hello"},
    }
    (session / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
    _write_json(
        session / "status.json",
        {
            "session_id": session_id,
            "pack_id": "meeting-memory",
            "state": "completed",
            "updated_at": "2026-07-19T00:00:07Z",
            "counts": {"events": 1, "artifacts": 4, "search_documents": 1},
            "timebase": {
                "kind": "media",
                "session_started_at": "2026-07-19T00:00:00.000Z",
                "media_time_zero_wallclock": "2026-07-19T00:00:00.000Z",
            },
            "budget": {
                "bounded": True,
                "exceeded": False,
                "max_duration_seconds": 7.0,
            },
            "degraded": True,
            "degradation_reasons": [
                "workflow omitted required artifact field 'slides_manifest_path' "
                "(slides_manifest)",
                "workflow omitted required artifact field 'visual_events_jsonl_path' "
                "(visual)",
            ],
        },
    )
    _write_json(
        session / "artifact-manifest.json",
        {
            "schema_version": "livepeer.artifact_manifest.v1",
            "session_id": session_id,
            "root_uri": f"artifact://{session_id}",
            "degraded": True,
            "degradation_reasons": [
                "workflow omitted required artifact field 'slides_manifest_path' "
                "(slides_manifest)",
                "workflow omitted required artifact field 'visual_events_jsonl_path' "
                "(visual)",
            ],
            "artifacts": [
                {
                    "artifact_id": "art_1",
                    "kind": "transcript",
                    "uri": f"artifact://{session_id}/artifacts/{transcript_events.name}",
                    "checksum": f"sha256:{_sha256(transcript_events)}",
                    "local_path": str(transcript_events),
                },
                {
                    "artifact_id": "art_2",
                    "kind": "transcript_text",
                    "uri": f"artifact://{session_id}/artifacts/{transcript_text.name}",
                    "checksum": f"sha256:{_sha256(transcript_text)}",
                    "local_path": str(transcript_text),
                },
                {
                    "artifact_id": "art_3",
                    "kind": "slides_manifest",
                    "uri": f"artifact://{session_id}/artifacts/slides.json",
                    "missing": True,
                },
                {
                    "artifact_id": "art_4",
                    "kind": "visual",
                    "uri": f"artifact://{session_id}/artifacts/visual.jsonl",
                    "missing": True,
                },
            ],
        },
    )
    search_dir = session / "search-index"
    search_dir.mkdir()
    _write_json(
        search_dir / "index.json",
        {
            "schema_version": "livepeer.search_index.v1",
            "session_id": session_id,
            "index_id": "idx_1",
            "metadata": {"document_count": 1},
        },
    )
    (search_dir / "documents.jsonl").write_text(
        json.dumps(
            {
                "schema_version": "livepeer.search_document.v1",
                "doc_id": "doc_1",
                "session_id": session_id,
                "kind": "transcript",
                "text": "hello",
                "source_event_id": "evt_1",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _write_json(
        session / "workflow-result.json",
        {
            "raw_result": [
                {
                    "provider": "endpoint",
                    "visual_result": {
                        "capability": "vision:image-understanding",
                        "offering": "vlm-test",
                    },
                    "usage": {
                        "provider": "endpoint",
                        "capability": "vision:image-understanding",
                        "offering": "vlm-test",
                        "actual_units": 1,
                        "max_total_units": 1,
                        "payment_metadata_present": True,
                        "usage_metadata_present": True,
                        "jobs_opened": 1,
                        "job_ids": [f"vision-job-{tier}"],
                        "work_ids": [f"vision-work-{tier}"],
                        "model_input_kind": "image",
                        "video_uploaded_to_model": False,
                        "model_input_width": 320,
                        "model_input_height": 180,
                        "model_input_bytes": model_input_bytes,
                        "model_input_sha256": model_input_sha256,
                        "model_input_frame_index": 0,
                        "catalog_compatibility_verified": True,
                        "catalog_selection_method": (
                            "livepeer_modules.choose_image_understanding"
                        ),
                        "interaction_mode": "http-reqresp@v0",
                        "accepts_image_input": True,
                        "image_generation": False,
                        "text_only": False,
                        "catalog_selection": {
                            "catalog_compatibility_verified": True,
                            "catalog_selection_method": (
                                "livepeer_modules.choose_image_understanding"
                            ),
                            "interaction_mode": "http-reqresp@v0",
                            "accepts_image_input": True,
                            "image_generation": False,
                            "text_only": False,
                            "selected_capability": "vision:image-understanding",
                            "selected_offering": "vlm-test",
                        },
                    },
                },
                {
                    "provider": "endpoint",
                    "text": "hello",
                    "transcript_events": [{"event_type": "transcript.segment"}],
                    "usage": {
                        "actual_units": 6,
                        "usage_metadata_present": True,
                        "payment_metadata_present": True,
                        "budget": {"max_total_units": 11},
                    },
                    "sent_frame_count": 76,
                    "sent_audio_seconds": 6.0,
                    "provider_metadata": {
                        "transport": "loc_http_chunking_fallback",
                        "fallback_used": True,
                    },
                    "events": [
                        {"event_type": "payment.session.closed"},
                        {"event_type": "transcript.transport.fallback"},
                    ],
                    "timebase": {
                        "kind": "media",
                        "session_started_at": "2026-07-19T00:00:00.000Z",
                        "media_time_zero_wallclock": "2026-07-19T00:00:00.000Z",
                        "clock_source": "shared_upstream_pts",
                    },
                },
            ]
        },
    )
    canonical_sha = _sha256(CANONICAL_WORKFLOW)
    _write_json(
        session / PROVENANCE_NAME,
        {
            "schema_version": "livepeer.phase2_session_provenance.v1",
            "producer": "scripts/run_phase2_live_evidence.py",
            "state": "completed",
            "session_id": session_id,
            "workflow": {
                "path": "workflow-packs/meeting-memory/workflow.json",
                "sha256_before": canonical_sha,
                "sha256_after": canonical_sha,
            },
            "source": {
                "path": str(source),
                "name": source.name,
                "sha256": _sha256(source),
                "bytes": source.stat().st_size,
                "duration_seconds": 6.0,
                "stream_types": ["audio", "video"],
            },
            "inference": {
                "name": "inference",
                "version": "1.3.5",
                "checkout_import": False,
            },
            "execution": {
                "provider": "endpoint",
                "runtime_supervised": True,
                "real_network_requested": True,
                "duration_seconds": 4.0,
                "max_fps": 0.1,
                "vision_frame_budget": 1,
                "tier": tier,
                "source_type": source_type,
                "source_scheme": "file" if tier == 1 else source_type,
            },
            "ingest": {
                "state": "captured",
                "observations": [
                    {
                        "resolve_order": 1,
                        "adapter_id": {1: "file", 2: "command", 3: "mediamtx"}[tier],
                        "tier": tier,
                        "plan": {
                            "adapter_id": {1: "file", 2: "command", 3: "mediamtx"}[tier],
                            "tier": tier,
                            "source_uri": str(source),
                            "video_uri": str(source),
                            "audio_tap": None,
                            "timebase": {
                                "kind": "media",
                                "session_started_at": "2026-07-19T00:00:00.000Z",
                                "media_time_zero_wallclock": "2026-07-19T00:00:00.000Z",
                            },
                            "metadata": ({"argv": ["ffmpeg", "-i", str(source)]} if tier == 2 else {}),
                        },
                        "stop_called": True,
                        "cleanup_observed": True,
                    },
                    {
                        "resolve_order": 2,
                        "adapter_id": "ffmpeg-fanout",
                        "tier": 2,
                        "plan": {
                            "adapter_id": "ffmpeg-fanout",
                            "tier": 2,
                            "source_uri": str(source),
                            "video_uri": "tcp://127.0.0.1:1234",
                            "audio_tap": {"uri": "process://1/stdout"},
                            "timebase": {
                                "kind": "media",
                                "session_started_at": "2026-07-19T00:00:00.000Z",
                                "media_time_zero_wallclock": "2026-07-19T00:00:00.000Z",
                            },
                            "metadata": {"upstream_open_count": 1},
                        },
                        "stop_called": True,
                        "cleanup_observed": True,
                    },
                ],
                "publisher": {
                    "required": tier == 3,
                    "started": tier == 3,
                    "readiness_observed": tier == 3,
                    "stop_observed": True,
                    "orphan_processes": 0,
                    "input_open_count": 1 if tier == 3 else 0,
                },
            },
        },
    )


def _capture(tmp_path: Path) -> EvidenceInputs:
    sessions_root = tmp_path / "sessions"
    evidence = tmp_path / "evidence"
    source = tmp_path / "meeting.mp4"
    source.write_bytes(b"real-av-fixture")
    canonical_sha = _sha256(CANONICAL_WORKFLOW)
    for tier, directory, source_type in (
        (1, "tier-1-file", "file"),
        (2, "tier-2-command", "command"),
        (3, "tier-3-obs", "obs"),
    ):
        _write_session(
            sessions_root / directory,
            tier=tier,
            source_type=source_type,
            session_id=f"sess_phase2_tier{tier}",
            source=source,
        )
    _write_json(
        sessions_root / "phase2-live-run-manifest.json",
        {
            "schema_version": "livepeer.phase2_live_run.v1",
            "run_id": "phase2-live-run-test",
            "state": "completed",
            "bounds": {
                "tier_count": 3,
                "per_tier_duration_seconds": 4.0,
                "max_total_duration_seconds": 12.0,
                "max_fps": 0.1,
                "vision_frame_budget_per_tier": 1,
            },
            "tiers": [
                {
                    "tier": tier,
                    "source_type": source_type,
                    "state": "completed",
                }
                for tier, source_type in ((1, "file"), (2, "command"), (3, "obs"))
            ],
        },
    )
    parity = _write_json(
        evidence / "workflow-runtime-parity.json",
        {
            "status": "passed",
            "evidence_id": "parity",
            "canonical_workflow": {"sha256": canonical_sha},
            "stock_inference_pipeline": {"ok": True, "installed_artifact": True},
            "session_runtime": {"ok": True, "workflow_sha256": canonical_sha},
        },
    )
    local = _write_json(
        evidence / "ingest-local-contract.json",
        {
            "status": "passed",
            "evidence_id": "local",
            "adapter_matrix": [
                {
                    "tier": 1,
                    "source_type": "file",
                    "resolved": True,
                    "cleanup_observed": True,
                },
                {
                    "tier": 2,
                    "source_type": "command",
                    "resolved": True,
                    "cleanup_observed": True,
                },
            ],
        },
    )
    mediamtx = _write_json(
        evidence / "mediamtx-rtmp-e2e.json",
        {
            "status": "passed",
            "evidence_id": "mediamtx",
            "actual_execution": True,
            "execution": {"control_api_path_published": True},
            "publisher": {"returncode": 0},
            "adapter": {"adapter_id": "mediamtx"},
            "cleanup": {"orphan_processes": 0},
        },
    )
    provider = _write_json(
        evidence / "capability-provider-parity.json",
        {
            "status": "external_blocked",
            "evidence_id": "provider",
            "endpoint": {
                "real_network": True,
                "paid_usage_observed": True,
                "actual_units": 1,
            },
        },
    )
    audio = _write_json(
        evidence / "audio-runtime-live.json",
        {
            "status": "passed",
            "evidence_id": "audio",
            "real_network": True,
            "usage": {"actual_units": 6},
        },
    )
    return EvidenceInputs(
        sessions_root=sessions_root,
        parity_path=parity,
        local_path=local,
        mediamtx_path=mediamtx,
        provider_path=provider,
        audio_path=audio,
    )


def test_build_evidence_from_completed_session(tmp_path: Path) -> None:
    inputs = _capture(tmp_path)
    result = build_evidence(inputs, budget_observer=lambda: True)

    assert result["status"] == "passed"
    assert result["workflow"]["sha256"] == _sha256(CANONICAL_WORKFLOW)
    assert result["execution"]["real_audio_inference"] is True
    assert result["execution"]["real_vision_inference"] is True
    assert result["counts"] == {
        "events": 1,
        "artifacts": 2,
        "search_documents": 1,
        "work_units": 7,
    }
    assert all(len(row["sha256"]) == 64 for row in result["artifacts"])
    assert result["session"]["degraded"] is True
    assert result["session"]["manifest_artifact_count"] == 4
    assert result["session"]["materialized_artifact_count"] == 2
    assert result["session"]["missing_artifact_count"] == 2
    assert result["execution"]["installed_inference"]["version"] == "1.3.5"
    coverage = {row["tier"]: row for row in result["ingest_tier_coverage"]}
    assert coverage[1]["real_network"] is True
    assert coverage[1]["session_id"] == "sess_phase2_tier1"
    assert coverage[2]["real_network"] is True
    assert coverage[2]["session_id"] == "sess_phase2_tier2"
    assert coverage[3]["source_type"] == "obs"
    assert coverage[3]["session_id"] == "sess_phase2_tier3"
    assert len({row["evidence_id"] for row in coverage.values()}) == 3
    assert result["supporting_evidence"]["runtime_audio_sha256"] == _sha256(inputs.audio_path)


def test_build_evidence_rejects_failed_session(tmp_path: Path) -> None:
    inputs = _capture(tmp_path)
    status_path = inputs.sessions_root / "tier-1-file" / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status["state"] = "failed"
    _write_json(status_path, status)

    with pytest.raises(EvidenceError, match="not completed"):
        build_evidence(inputs, budget_observer=lambda: True)


def test_build_evidence_rejects_artifact_tampering(tmp_path: Path) -> None:
    inputs = _capture(tmp_path)
    (inputs.sessions_root / "tier-1-file" / "artifacts" / "transcript.txt").write_text(
        "tampered\n", encoding="utf-8"
    )

    with pytest.raises(EvidenceError, match="checksum mismatch"):
        build_evidence(inputs, budget_observer=lambda: True)


def test_phase2_producer_emits_explicit_single_frame_job_proofs(
    tmp_path: Path,
) -> None:
    inputs = _capture(tmp_path)
    result = build_evidence(inputs, budget_observer=lambda: True)
    gate = _gate()

    assert gate._validate_t2(result) == []
    for row in result["ingest_tier_coverage"]:
        proof = row["execution"]["paid_units"]["vision"]
        assert proof["schema_version"] == "livepeer.paid_vision_t2.v1"
        assert proof["input_count"] == 1
        assert proof["operation_count"] == 1
        assert proof["job_count"] == 1
        assert proof["max_total_units"] == 1
        assert proof["model_input_kind"] == "image"
        assert proof["video_uploaded_to_model"] is False
    gate.EVIDENCE_DIR = inputs.audio_path.parent
    gate.REPO_ROOT = tmp_path
    audio_check, audio = gate._load_runtime_audio_evidence()
    assert audio_check["ok"] is True
    assert audio is not None
    loaded = {
        "workflow_runtime_parity": json.loads(inputs.parity_path.read_text()),
        "ingest_local_contract": json.loads(inputs.local_path.read_text()),
        "mediamtx_rtmp_e2e": json.loads(inputs.mediamtx_path.read_text()),
        "capability_provider_parity": json.loads(inputs.provider_path.read_text()),
    }
    assert gate._supporting_evidence_cross_check(result, loaded, audio)["ok"] is True


def test_phase2_gate_rejects_multiframe_and_multijob_tier_evidence(
    tmp_path: Path,
) -> None:
    result = _add_vision_proofs(
        build_evidence(_capture(tmp_path), budget_observer=lambda: True)
    )
    proof = result["ingest_tier_coverage"][0]["execution"]["paid_units"]["vision"]
    proof["input_count"] = 2
    proof["extraction"]["frame_count"] = 2
    proof["job_count"] = 2
    proof["job_ids"].append("second-job")
    proof["max_total_units"] = 2
    proof["input"]["bytes"] = 1024 * 1024 + 1
    proof["video_uploaded_to_model"] = True
    proof["sampling"]["requested_duration_seconds"] = 6

    failures = _gate()._validate_t2(result)
    assert any("input_count must equal one" in failure for failure in failures)
    assert any("job_count must equal one" in failure for failure in failures)
    assert any("exactly one extracted frame" in failure for failure in failures)
    assert any("exactly one job id" in failure for failure in failures)
    assert any("exact one-unit cap" in failure for failure in failures)
    assert any("512px/1MiB" in failure for failure in failures)
    assert any("no video upload" in failure for failure in failures)
    assert any("one-frame ceiling" in failure for failure in failures)


def test_three_tier_orchestrator_is_bounded_and_serial_without_network(tmp_path: Path) -> None:
    source = tmp_path / "fixture.mp4"
    source.write_bytes(b"fixture")
    calls: list[tuple[int, str, float, int]] = []

    def fake_runner(**kwargs: Any) -> None:
        spec: TierRunSpec = kwargs["spec"]
        calls.append(
            (
                spec.tier,
                spec.source_type,
                kwargs["duration_seconds"],
                kwargs["audio_max_total_units"],
            )
        )
        _write_json(
            spec.provenance_path,
            {
                "state": "completed",
                "session_id": f"sess_{spec.tier}",
            },
        )

    specs = run_live_tiers(
        sessions_root=tmp_path / "sessions",
        source=source,
        duration_seconds=7.0,
        max_fps=0.1,
        audio_max_total_units=11,
        provider="endpoint",
        runners_toml=tmp_path / "runners.toml",
        mediamtx_binary=tmp_path / "mediamtx",
        session_runner=fake_runner,
    )

    assert [spec.tier for spec in specs] == [1, 2, 3]
    assert calls == [
        (1, "file", 7.0, 11),
        (2, "command", 7.0, 11),
        (3, "obs", 7.0, 11),
    ]
    manifest = json.loads(
        (tmp_path / "sessions" / "phase2-live-run-manifest.json").read_text()
    )
    assert manifest["state"] == "completed"
    assert manifest["bounds"]["max_total_duration_seconds"] == 21.0
    assert manifest["bounds"]["max_total_audio_units"] == 33


def test_modality_payment_cannot_be_inferred_from_unrelated_payment_event() -> None:
    raw = [
        {
            "visual_result": {"caption": "frame"},
            "usage": {"actual_units": 1, "payment_metadata_present": False},
        },
        {
            "text": "hello",
            "transcript_events": [{"event_type": "transcript.segment"}],
            "usage": {"actual_units": 1, "payment_metadata_present": True},
        },
        {
            "event_type": "payment.settled",
            "billing_session_id": "generic-payment",
        },
    ]

    with pytest.raises(EvidenceError, match="vision payment metadata"):
        _paid_modalities(raw)
