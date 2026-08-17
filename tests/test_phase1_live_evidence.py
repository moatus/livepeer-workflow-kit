from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import pytest

from scripts import run_meeting_memory_live_runner_e2e as producer
from scripts.confirm_phase1_spend_cap import (
    ACKNOWLEDGEMENT,
    ConfirmationError,
    apply_confirmation,
)


ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "gates/phase-1/run.py"


def _gate() -> Any:
    spec = importlib.util.spec_from_file_location("phase1_gate_contract", GATE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _vision_proof(source_sha256: str, *, offering: str = "generic-vision-v1") -> dict[str, Any]:
    return {
        "schema_version": "livepeer.paid_vision_t2.v1",
        "paid": True,
        "real_network": True,
        "provider": "endpoint",
        "capability": "openai:vision",
        "offering": offering,
        "catalog_selection": {
            "catalog_compatibility_verified": True,
            "catalog_selection_method": "livepeer_modules.choose_image_understanding",
            "interaction_mode": "http-reqresp@v0",
            "accepts_image_input": True,
            "image_generation": False,
            "text_only": False,
            "selected_capability": "openai:vision",
            "selected_offering": offering,
        },
        "operation": "screen_understanding",
        "input_kind": "extracted_frame",
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "input_count": 1,
        "operation_count": 1,
        "job_count": 1,
        "job_ids": ["job-single"],
        "actual_units": 1,
        "max_total_units": 1,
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
        "payment_metadata_present": True,
    }


def _add_vision_proof(evidence: dict[str, Any]) -> dict[str, Any]:
    evidence["budget"]["modalities"]["vision"].update(
        _vision_proof(evidence["execution"]["source"]["sha256"])
    )
    evidence["budget"]["max_units"] = sum(
        int(row["max_total_units"])
        for row in evidence["budget"]["modalities"].values()
    )
    return evidence


def _cli(command: str, result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "livepeer.cli.v1",
        "command": command,
        "ok": True,
        "result": dict(result),
        "error": None,
    }


def _capture(tmp_path: Path) -> producer.EvidenceInputs:
    session = tmp_path / "session"
    artifacts_dir = session / "artifacts"
    artifacts_dir.mkdir(parents=True)
    source = tmp_path / "meeting.mp4"
    source.write_bytes(b"finite-av-source")
    session_id = "sess_phase1_test"
    from PIL import Image

    model_input = session / "model-input-frame-0.jpg"
    Image.new("RGB", (320, 180), "white").save(model_input, quality=80)
    model_input_sha256 = _sha256(model_input)
    model_input_bytes = model_input.stat().st_size

    transcript = artifacts_dir / "transcript-events.jsonl"
    transcript_text = artifacts_dir / "transcript.txt"
    slides = artifacts_dir / "slides-manifest.json"
    visual = artifacts_dir / "visual-events.jsonl"
    transcript.write_text('{"text":"hello"}\n', encoding="utf-8")
    transcript_text.write_text("hello\n", encoding="utf-8")
    slides.write_text('[{"caption":"a slide"}]\n', encoding="utf-8")
    visual.write_text('{"caption":"a slide"}\n', encoding="utf-8")

    event_rows = [
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_audio",
            "session_id": session_id,
            "event_type": "meeting.transcript.segment",
            "producer_step_id": "runtime_audio_transcription",
            "created_at": "2026-07-20T12:00:00Z",
            "media_start_seconds": 0.0,
            "media_end_seconds": 1.0,
            "source_refs": [],
            "artifact_refs": [],
            "causal_event_ids": [],
            "payload": {"text": "hello"},
        },
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_visual",
            "session_id": session_id,
            "event_type": "meeting.visual.context",
            "producer_step_id": "screen_understanding",
            "created_at": "2026-07-20T12:00:01Z",
            "media_start_seconds": 0.5,
            "media_end_seconds": 0.5,
            "source_refs": [],
            "artifact_refs": [],
            "causal_event_ids": [],
            "payload": {"caption": "a slide"},
        },
    ]
    (session / "events.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in event_rows), encoding="utf-8"
    )
    entries = []
    for index, (kind, path) in enumerate(
        (
            ("transcript", transcript),
            ("transcript_text", transcript_text),
            ("slides_manifest", slides),
            ("visual", visual),
        ),
        1,
    ):
        entries.append(
            {
                "artifact_id": f"art_{index}",
                "kind": kind,
                "uri": f"artifact://{session_id}/artifacts/{path.name}",
                "checksum": f"sha256:{_sha256(path)}",
                "local_path": str(path),
                "bytes": path.stat().st_size,
                "missing": False,
            }
        )
    _write_json(
        session / "artifact-manifest.json",
        {
            "schema_version": "livepeer.artifact_manifest.v1",
            "session_id": session_id,
            "root_uri": f"artifact://{session_id}",
            "degraded": False,
            "degradation_reasons": [],
            "artifacts": entries,
        },
    )
    search = session / "search-index"
    search.mkdir()
    _write_json(
        search / "index.json",
        {
            "schema_version": "livepeer.search_index.v1",
            "session_id": session_id,
            "index_id": "idx_phase1",
            "metadata": {"document_count": 2},
        },
    )
    (search / "documents.jsonl").write_text(
        "".join(
            json.dumps(
                {
                    "schema_version": "livepeer.search_document.v1",
                    "doc_id": f"doc_{index}",
                    "session_id": session_id,
                    "kind": "transcript" if index == 1 else "visual",
                    "text": "hello" if index == 1 else "a slide",
                    "source_event_id": event_rows[index - 1]["event_id"],
                }
            )
            + "\n"
            for index in (1, 2)
        ),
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
                        "job_ids": ["vision-job-1"],
                        "work_ids": ["vision-work-1"],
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
                        "budget": {"max_total_units": 24},
                        "payment_metadata_present": True,
                    },
                },
            ]
        },
    )
    _write_json(
        session / "status.json",
        {
            "session_id": session_id,
            "pack_id": "meeting-memory",
            "state": "completed",
            "created_at": "2026-07-20T12:00:00Z",
            "updated_at": "2026-07-20T12:00:05Z",
            "budget": {"bounded": True, "exceeded": False, "max_cost_usd": 2.0},
            "counts": {"events": 2, "artifacts": 4, "search_documents": 2},
            "degraded": False,
            "degradation_reasons": [],
        },
    )
    workflow_sha = _sha256(producer.CANONICAL_WORKFLOW)
    _write_json(
        session / producer.PROVENANCE_NAME,
        {
            "schema_version": producer.PROVENANCE_VERSION,
            "producer": "scripts/run_meeting_memory_live_runner_e2e.py",
            "state": "completed",
            "session_id": session_id,
            "workflow": {
                "path": "workflow-packs/meeting-memory/workflow.json",
                "sha256_before": workflow_sha,
                "sha256_after": workflow_sha,
            },
            "source": {
                "path": str(source),
                "name": source.name,
                "sha256": _sha256(source),
                "bytes": source.stat().st_size,
                "duration_seconds": 5.0,
                "stream_types": ["audio", "video"],
            },
            "installed": {
                "product": {
                    "distribution": "roboflow-livepeer-blocks",
                    "version": "0.3.0",
                    "module_path": "/installed/livepeer_roboflow/__init__.py",
                },
                "inference": {
                    "distribution": "inference",
                    "version": "1.3.5",
                    "module_path": "/installed/inference/__init__.py",
                    "checkout_import": False,
                },
                "python": "/venv/bin/python",
                "working_directory_outside_repo": True,
                "pythonpath_cleared": True,
            },
            "execution": {
                "interface": "livepeer-roboflow CLI",
                "command": "run-session",
                "provider": "endpoint",
                "real_network_requested": True,
                "duration_seconds": 8.0,
                "max_fps": 0.1,
                "vision_frame_budget": 1,
                "max_cost_usd": 2.0,
            },
        },
    )
    _write_json(
        session / producer.VALIDATE_CAPTURE_NAME,
        _cli("validate", {"pack": "meeting-memory", "checks": []}),
    )
    _write_json(
        session / producer.DOCTOR_CAPTURE_NAME,
        _cli(
            "doctor",
            {
                "pack": "meeting-memory",
                "provider": "endpoint",
                "checks": [
                    {
                        "capability": "audio.transcribe.stream",
                        "ok": True,
                        "runner_url": "https://worker.invalid/audio",
                    },
                    {
                        "capability": "vision.screen_understanding",
                        "ok": True,
                        "runner_url": "https://worker.invalid/vision",
                    },
                ],
            },
        ),
    )
    _write_json(
        session / producer.RUN_CAPTURE_NAME,
        {
            **_cli(
            "run-session",
            {
                "pack": "meeting-memory",
                "provider": "endpoint",
                "state": "completed",
                "session_id": session_id,
            },
            ),
            "request": {
                "provider": "endpoint",
                "duration_seconds": 8.0,
                "max_fps": 0.1,
                "vision_frame_budget": 1,
            },
        },
    )
    return producer.EvidenceInputs(session_dir=session)


def test_producer_emits_explicit_single_frame_job_proof(
    tmp_path: Path,
) -> None:
    evidence = producer.build_evidence(_capture(tmp_path), budget_observer=lambda: True)
    assert _gate()._validate_meeting_evidence(evidence) == []
    vision = evidence["budget"]["modalities"]["vision"]
    assert vision["schema_version"] == "livepeer.paid_vision_t2.v1"
    assert vision["input_count"] == 1
    assert vision["operation_count"] == 1
    assert vision["job_count"] == 1
    assert vision["max_total_units"] == 1
    assert vision["model_input_kind"] == "image"
    assert vision["video_uploaded_to_model"] is False
    assert evidence["execution"]["command"] == "run-session"
    assert evidence["assertions"]["payment_metadata_present"] is True
    assert evidence["budget"]["actual_units"] == 7
    assert evidence["budget"]["max_units"] == 25


def test_producer_rejects_tampered_runtime_artifact(tmp_path: Path) -> None:
    inputs = _capture(tmp_path)
    artifact = inputs.session_dir / "artifacts/transcript.txt"
    artifact.write_text("tampered\n", encoding="utf-8")
    with pytest.raises(producer.EvidenceError, match="checksum mismatch"):
        producer.build_evidence(inputs, budget_observer=lambda: True)


def test_gate_rejects_cli_capture_session_mismatch(tmp_path: Path) -> None:
    evidence = _add_vision_proof(
        producer.build_evidence(_capture(tmp_path), budget_observer=lambda: True)
    )
    evidence["execution"]["capture"]["result"]["session_id"] = "foreign-session"
    assert "execution.capture" in _gate()._validate_meeting_evidence(evidence)


def test_gate_rejects_multiframe_and_multijob_paid_vision_evidence(
    tmp_path: Path,
) -> None:
    evidence = _add_vision_proof(
        producer.build_evidence(_capture(tmp_path), budget_observer=lambda: True)
    )
    vision = evidence["budget"]["modalities"]["vision"]
    vision["input_count"] = 2
    vision["extraction"]["frame_count"] = 2
    vision["job_count"] = 2
    vision["job_ids"].append("job-tampered")
    vision["max_total_units"] = 2
    vision["input"]["width"] = 513
    vision["video_uploaded_to_model"] = True
    vision["sampling"]["requested_max_fps"] = 0.3

    failures = _gate()._validate_meeting_evidence(evidence)
    assert any("input_count must equal one" in failure for failure in failures)
    assert any("job_count must equal one" in failure for failure in failures)
    assert any("exactly one extracted frame" in failure for failure in failures)
    assert any("exactly one job id" in failure for failure in failures)
    assert any("exact one-unit cap" in failure for failure in failures)
    assert any("512px/1MiB" in failure for failure in failures)
    assert any("no video upload" in failure for failure in failures)
    assert any("one-frame ceiling" in failure for failure in failures)


def test_gate_does_not_require_a_florence_offering(tmp_path: Path) -> None:
    evidence = _add_vision_proof(
        producer.build_evidence(_capture(tmp_path), budget_observer=lambda: True)
    )
    evidence["budget"]["modalities"]["vision"]["offering"] = "generic-vision-v9"
    evidence["budget"]["modalities"]["vision"]["catalog_selection"][
        "selected_offering"
    ] = "generic-vision-v9"
    assert _gate()._validate_meeting_evidence(evidence) == []


@pytest.mark.parametrize(
    ("capability", "offering"),
    [
        ("openai:chat-completions", "qwen3-text-only"),
        ("openai:image-generation", "flux-1"),
    ],
)
def test_gate_rejects_incompatible_paid_vision_identity(
    tmp_path: Path,
    capability: str,
    offering: str,
) -> None:
    evidence = _add_vision_proof(
        producer.build_evidence(_capture(tmp_path), budget_observer=lambda: True)
    )
    vision = evidence["budget"]["modalities"]["vision"]
    vision["capability"] = capability
    vision["offering"] = offering
    failures = _gate()._validate_meeting_evidence(evidence)
    assert any(
        "catalog-selected identity" in failure
        or "image-generation identity" in failure
        for failure in failures
    )


def test_loc_no_compatible_vision_offering_is_truthful_red_blocker() -> None:
    blocker = json.loads(
        (
            ROOT
            / "gates/phase-1/evidence/loc-paid-inference.blocked.example.json"
        ).read_text(encoding="utf-8")
    )
    failures = _gate()._validate_loc_paid_evidence(blocker)
    assert failures == [
        "external blocker: LOC catalog exposes no compatible vision offering"
    ]
    assert blocker["blocker"]["requested_task"] == "image_understanding"
    assert "requested_capability" not in blocker["blocker"]


def test_declared_degradable_artifact_misses_remain_truthful_and_gate_valid(
    tmp_path: Path,
) -> None:
    inputs = _capture(tmp_path)
    manifest_path = inputs.session_dir / "artifact-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    reasons = [
        "workflow omitted required artifact field 'slides_manifest_path' (slides_manifest)",
        "workflow omitted required artifact field 'visual_events_jsonl_path' (visual)",
    ]
    for entry in manifest["artifacts"]:
        if entry["kind"] in {"slides_manifest", "visual"}:
            Path(entry["local_path"]).unlink()
            entry.pop("local_path")
            entry.pop("checksum")
            entry["missing"] = True
    manifest["degraded"] = True
    manifest["degradation_reasons"] = reasons
    _write_json(manifest_path, manifest)
    status_path = inputs.session_dir / "status.json"
    status = json.loads(status_path.read_text())
    status["degraded"] = True
    status["degradation_reasons"] = reasons
    _write_json(status_path, status)

    evidence = _add_vision_proof(
        producer.build_evidence(inputs, budget_observer=lambda: True)
    )
    assert evidence["session"]["degraded"] is True
    assert evidence["session"]["declared_artifact_count"] == 4
    assert evidence["session"]["materialized_artifact_count"] == 2
    assert evidence["session"]["missing_artifact_count"] == 2
    assert _gate()._validate_meeting_evidence(evidence) == []


def test_live_path_invokes_only_public_installed_cli_commands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "meeting.mp4"
    source.write_bytes(b"av")
    inference_module = tmp_path / "site-packages/inference/__init__.py"
    inference_module.parent.mkdir(parents=True)
    inference_module.write_text("", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_runner(
        argv: Sequence[str],
        _cwd: Path,
        environment: Mapping[str, str],
        _timeout: float,
    ) -> producer.CommandCapture:
        calls.append(list(argv))
        assert "PYTHONPATH" not in environment
        if "-c" in argv:
            payload = {
                "product": {
                    "distribution": "roboflow-livepeer-blocks",
                    "version": "0.3.0",
                    "module_path": str(tmp_path / "site-packages/livepeer_roboflow/__init__.py"),
                },
                "inference": {
                    "distribution": "inference",
                    "version": "1.3.5",
                    "module_path": str(inference_module),
                },
            }
        else:
            verb = argv[3]
            if verb == "validate":
                payload = _cli("validate", {"pack": "meeting-memory"})
            elif verb == "doctor":
                payload = _cli(
                    "doctor",
                    {
                        "pack": "meeting-memory",
                        "provider": "endpoint",
                        "checks": [
                            {
                                "capability": name,
                                "ok": True,
                                "runner_url": f"https://worker.invalid/{index}",
                            }
                            for index, name in enumerate(
                                ("audio.transcribe.stream", "vision.screen_understanding")
                            )
                        ],
                    },
                )
            else:
                payload = _cli(
                    "run-session",
                    {
                        "pack": "meeting-memory",
                        "provider": "endpoint",
                        "state": "completed",
                        "session_id": "sess_live",
                    },
                )
        return producer.CommandCapture(tuple(argv), 0, payload)

    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "local-test-key")
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL", "https://loc.invalid")
    monkeypatch.setenv("PYTHONPATH", "/forbidden/checkout")
    monkeypatch.setattr(
        producer,
        "_inspect_source",
        lambda path: {
            "path": str(path.resolve()),
            "name": path.name,
            "sha256": _sha256(path),
            "bytes": path.stat().st_size,
            "duration_seconds": 2.0,
            "stream_types": ["audio", "video"],
        },
    )
    session = tmp_path / "session"
    producer._run_live_session(
        session_dir=session,
        source=source,
        python=Path(sys.executable),
        duration_seconds=2.0,
        max_fps=0.2,
        audio_max_total_units=6,
        max_cost_usd=1.0,
        runner=fake_runner,
    )
    assert [call[3] for call in calls if "-m" in call] == [
        "validate",
        "doctor",
        "run-session",
    ]
    provenance = json.loads((session / producer.PROVENANCE_NAME).read_text())
    assert provenance["state"] == "completed"
    assert provenance["installed"]["inference"]["checkout_import"] is False


def test_spend_cap_confirmation_is_explicit_and_gate_shaped() -> None:
    base = {
        "scope": "endpoint-capability-proof",
        "status": "passed",
        "secret_free": True,
        "payment": {"anomaly_observed": False},
    }
    updated = apply_confirmation(
        base,
        acknowledgement=ACKNOWLEDGEMENT,
        reference="OPS-1234 LOC cap policy review",
        confirmed_at="2026-07-20T12:00:00Z",
    )
    confirmation = updated["payment"]["hard_spend_cap_confirmation"]
    assert updated["payment"]["hard_spend_cap_configured"] is True
    assert confirmation["scope"] == "Cloudspe/LOC test account"
    assert confirmation["contains_secret"] is False
    assert _gate()._is_confirmation_reference(confirmation["reference"])


def test_spend_cap_confirmation_rejects_placeholder_or_missing_ack() -> None:
    base = {
        "scope": "endpoint-capability-proof",
        "status": "passed",
        "secret_free": True,
        "payment": {},
    }
    with pytest.raises(ConfirmationError, match="acknowledgement"):
        apply_confirmation(
            base,
            acknowledgement="yes",
            reference="OPS-1234 real review",
            confirmed_at="2026-07-20T12:00:00Z",
        )
    with pytest.raises(ConfirmationError, match="non-placeholder"):
        apply_confirmation(
            base,
            acknowledgement=ACKNOWLEDGEMENT,
            reference="replace-with-example",
            confirmed_at="2026-07-20T12:00:00Z",
        )
