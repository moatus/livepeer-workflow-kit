from __future__ import annotations

import importlib.util
import copy
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = REPO_ROOT / "gates" / "phase-3" / "run.py"
EVIDENCE = GATE_PATH.parent / "evidence"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("phase3_gate_under_test", GATE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _evidence(name: str) -> dict:
    return json.loads((EVIDENCE / name).read_text(encoding="utf-8"))


def test_regenerated_t3_has_producer_provenance_and_bundle_binding(
    gate: ModuleType,
) -> None:
    value = _evidence("blind-evaluator.json")
    observed = value["environment"]["plugin_bundle_sha256"]
    assert gate._validate_t3(
        value,
        expected_bundle_sha256=observed,
    ) == []
    assert value["environment"]["credentials_provided"] is False
    assert value["task"]["runner_asr"]["transport"] == "bounded_http_at_eof"
    assert value["task"]["runner_asr"]["recorded"] is False
    assert len(value["artifacts"]) == 3

    failures = gate._validate_t3(
        value,
        expected_bundle_sha256="0" * 64,
    )
    assert any("does not match the current" in failure for failure in failures)

    tampered = copy.deepcopy(value)
    tampered["task"]["runner_asr"]["model_identity"] = "placeholder-asr"
    failures = gate._validate_t3(
        tampered,
        expected_bundle_sha256=observed,
    )
    assert any("Decision 012 ASR proof" in failure for failure in failures)


def test_t2_validator_reports_missing_live_follow_proof(
    gate: ModuleType,
) -> None:
    # Keep this unit test independent of the mutable real-network evidence file,
    # which may truthfully contain an external catalog blocker.
    value = {"status": "passed"}
    failures = gate._validate_t2(value)
    assert any("live --follow versioned NDJSON proof" in failure for failure in failures)
    assert any("events_follow_present" in failure for failure in failures)


@pytest.mark.skip(
    reason=(
        "retired by Decision 021: historical Phase 3 orientation docs are "
        "frozen history and no longer define the current runtime-convergence "
        "product boundary"
    )
)
def test_phase3_orientation_marker_retired_by_runtime_convergence(
    gate: ModuleType,
) -> None:
    del gate


def test_truthful_no_offering_is_a_specific_red_external_blocker(
    gate: ModuleType,
) -> None:
    value = {
        "schema_version": "livepeer.phase3_evidence.v1",
        "evidence_kind": "cli_live_e2e",
        "status": "external_blocked",
        "secret_free": True,
        "blocker": {
            "code": "loc_no_compatible_vision_offering",
            "catalog_checked": True,
            "catalog_sha256": "a" * 64,
            "requested_task": "image_understanding",
            "compatible_offering_count": 0,
            "paid_call_attempted": False,
            "observed_at": "2026-07-27T12:00:00Z",
        },
    }
    assert gate._validate_t2(value) == [
        "external blocker: LOC catalog exposes no compatible vision offering"
    ]

    value["blocker"]["compatible_offering_count"] = 1
    assert gate._validate_t2(value) == [
        "invalid LOC no-compatible-vision external blocker"
    ]
