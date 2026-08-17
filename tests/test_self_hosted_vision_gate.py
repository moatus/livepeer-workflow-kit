from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = ROOT / "gates/development/self-hosted-vision/run.py"


def _gate() -> Any:
    spec = importlib.util.spec_from_file_location("self_hosted_vision_gate", GATE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _evidence() -> dict[str, Any]:
    return {
        "schema_version": "livepeer.self_hosted_vision_t1.v1",
        "evidence_kind": "self_hosted_vision_image_e2e",
        "status": "passed",
        "producer": "scripts/run_self_hosted_vision_evidence.py",
        "captured_at": "2026-07-28T00:00:00+00:00",
        "scope": {
            "provider": "runner",
            "testing_tier": "T1",
            "execution_mode": "self_hosted_runner",
            "paid": False,
            "paid_t2_satisfied": False,
            "supplementary_only": True,
            "authoritative_phase_gate": False,
            "t2_eligible": False,
            "external_livepeer_network": False,
        },
        "runner": {
            "url": "http://vision.local:8080",
            "health_status": "ok",
            "model_loaded": True,
            "task": "vision.screen_understanding",
            "capability": "florence-2",
            "offering": "florence-2-large",
            "analyze_endpoint": "http://vision.local:8080/v1/vision/analyze",
        },
        "input": {
            "sha256": "a" * 64,
            "bytes": 204,
            "width": 64,
            "height": 64,
            "kind": "small_image",
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
        },
        "execution": {
            "interface": "livepeer.cli.v1",
            "command": [
                "analyze",
                "frame.png",
                "--provider",
                "runner",
                "--max-total-units",
                "1",
                "--offline",
                "--json",
            ],
            "operation": "image_understanding",
            "operation_count": 1,
            "input_count": 1,
            "max_total_units": 1,
            "actual_units": 1,
        },
        "result": {
            "nonempty": True,
            "text_sha256": "b" * 64,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
        },
        "usage": {"images": 1, "work_units": 1},
        "assertions": {
            "broker_binding_resolved": True,
            "runner_ready": True,
            "one_small_image": True,
            "one_operation": True,
            "one_work_unit": True,
            "no_video_upload": True,
            "portable_workflow_modified": False,
            "roboflow_checkout_modified": False,
            "paid_provider_claimed": False,
        },
    }


def test_development_gate_accepts_bounded_self_hosted_proof() -> None:
    assert _gate().validate_evidence(_evidence()) == []


def test_development_gate_rejects_paid_or_t2_claims() -> None:
    evidence = _evidence()
    evidence["scope"]["paid_t2_satisfied"] = True
    evidence["scope"]["t2_eligible"] = True
    assert "scope must remain supplementary self-hosted T1" in (
        _gate().validate_evidence(evidence)
    )


def test_development_gate_rejects_video_or_unbounded_image() -> None:
    evidence = _evidence()
    evidence["input"]["width"] = 513
    evidence["input"]["video_uploaded_to_model"] = True
    assert "one bounded image" in _gate().validate_evidence(evidence)
