from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "gates" / "phase-2" / "evidence"


def _gate() -> ModuleType:
    path = ROOT / "gates" / "phase-2" / "run.py"
    spec = importlib.util.spec_from_file_location("phase2_gate_run", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _document(name: str) -> dict:
    return json.loads((EVIDENCE / name).read_text(encoding="utf-8"))


def test_local_av_gate_recomputes_reported_drift() -> None:
    gate = _gate()
    document = _document("ingest-local-contract.json")
    assert gate._validate_ingest_contract(document) == []

    tampered = copy.deepcopy(document)
    tampered["av_sync"]["max_abs_drift_ms"] += 1.0
    failures = gate._validate_ingest_contract(tampered)
    assert "declared maximum AV drift does not match marker pairs" in failures


def test_local_av_gate_binds_current_pts_implementation() -> None:
    gate = _gate()
    document = _document("mediamtx-rtmp-e2e.json")
    assert gate._validate_mediamtx(document) == []

    tampered = copy.deepcopy(document)
    tampered["producer"]["dependencies"]["livepeer_roboflow/ingest/pts.py"] = "0" * 64
    failures = gate._validate_mediamtx(tampered)
    assert "local evidence was not produced by the current PTS implementation" in failures


def test_stock_gate_rejects_wrong_installed_distribution_version() -> None:
    gate = _gate()
    document = _document("workflow-runtime-parity.json")
    assert gate._validate_workflow_parity(document) == []

    stale = copy.deepcopy(document)
    stale["canonical_workflow"]["sha256"] = "0" * 64
    stale_failures = gate._validate_workflow_parity(stale)
    assert any(
        "recorded canonical sha256" in failure for failure in stale_failures
    )

    tampered = copy.deepcopy(document)
    tampered["installed_distributions"]["inference"]["version"] = "0.0.0"
    failures = gate._validate_workflow_parity(tampered)
    assert "installed inference distribution version is not 1.3.5" in failures


def test_cumulative_decision_check_requires_decision_009() -> None:
    gate = _gate()
    result = gate._decisions_and_amendments()

    assert result["ok"], result["detail"]
    assert result["detail"]["decisions"]["009"] == [
        "009-vision-model-agnostic-image-first-proofs.md"
    ]


def test_paid_transcription_smoke_is_bounded_and_supplementary() -> None:
    gate = _gate()
    document = _document("loc-paid-transcription-smoke.json")
    assert gate._validate_paid_transcription_smoke(document) == []

    tampered = copy.deepcopy(document)
    tampered["execution"]["max_total_units"] = 2
    failures = gate._validate_paid_transcription_smoke(tampered)
    assert "paid transcription smoke execution is not one completed endpoint unit" in failures

    tampered = copy.deepcopy(document)
    tampered["account_cap_observation"]["hard_spend_cap_confirmed"] = True
    failures = gate._validate_paid_transcription_smoke(tampered)
    assert "paid transcription smoke must not claim an account hard spend cap" in failures
