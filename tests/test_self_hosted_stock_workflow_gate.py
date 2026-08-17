from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "gates/development/self-hosted-stock-workflow/run.py"


def _gate() -> Any:
    spec = importlib.util.spec_from_file_location(
        "self_hosted_stock_workflow_gate",
        GATE_PATH,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _evidence() -> dict[str, Any]:
    return {
        "schema_version": "livepeer.self_hosted_stock_workflow_t1.v1",
        "evidence_kind": "self_hosted_vision_stock_workflow_e2e",
        "status": "passed",
        "producer": "scripts/run_self_hosted_stock_workflow_evidence.py",
        "captured_at": "2026-07-28T00:00:00+00:00",
        "scope": {
            "provider": "runner",
            "testing_tier": "T1",
            "paid": False,
            "t2_eligible": False,
            "authoritative_phase_gate": False,
            "external_livepeer_network": False,
        },
        "environment": {
            "python": "3.12.13",
            "inference_distribution": "1.3.5",
            "inference_module": "/venv/site-packages/inference/__init__.py",
            "plugin_distribution": "0.1.0",
            "plugin_module": "/venv/site-packages/roboflow_livepeer_blocks/__init__.py",
            "pythonpath_unset": True,
            "roboflow_checkout_on_sys_path": False,
        },
        "workflow": {
            "path": "example-workflows/screen-understanding.json",
            "sha256": "a" * 64,
            "portable_image_input": True,
            "source_blocks": 0,
            "audio_capture_blocks": 0,
        },
        "input": {
            "kind": "one_frame_video_fixture",
            "sha256": "b" * 64,
            "decoded_frames": 1,
            "width": 160,
            "height": 120,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
        },
        "execution": {
            "interface": "inference.InferencePipeline",
            "outputs": 1,
            "provider": "runner",
            "status": "completed",
            "work_units": 1,
        },
        "result": {"nonempty": True, "text_sha256": "c" * 64},
    }


def test_accepts_installed_stock_one_frame_runner_proof() -> None:
    assert _gate().validate_evidence(_evidence()) == []


def test_rejects_runner_proof_claiming_paid_or_t2() -> None:
    evidence = _evidence()
    evidence["scope"]["paid"] = True
    evidence["scope"]["t2_eligible"] = True
    assert "scope must remain non-authoritative runner T1" in (
        _gate().validate_evidence(evidence)
    )


def test_rejects_reference_checkout_or_multiple_frames() -> None:
    evidence = _evidence()
    evidence["environment"]["inference_module"] = "/repo/roboflow-inference/inference"
    evidence["input"]["decoded_frames"] = 2
    failures = _gate().validate_evidence(evidence)
    assert "installed stock environment" in failures
    assert "one-frame input" in failures
