from __future__ import annotations

import importlib.util
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "gates/gateway-sdk-primary/run_m5.py"
EVIDENCE = ROOT / "gates/gateway-sdk-primary/evidence/m5/preflight-blocked.json"


def _gate_module():
    spec = importlib.util.spec_from_file_location("gateway_sdk_m5_gate", GATE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_m5_blocked_evidence_is_zero_job_and_truthful() -> None:
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    assert evidence["status"] == "blocked"
    assert evidence["result"]["paid_application_jobs"] == 0
    assert evidence["result"]["payment_observed"] is False
    assert evidence["result"]["decision_013_verified"] is False
    assert evidence["external_activity"]["read_only_discovery_calls"] == 1
    assert evidence["external_activity"]["application_jobs"] == 0
    assert evidence["blocker"]["retry_authorized"] is False


def test_m5_evidence_omits_unproven_price_and_raw_candidate_identity() -> None:
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    discovery = evidence["discovery"]
    assert discovery["price_value"] is None
    assert discovery["price_currency"] is None
    assert discovery["price_unit"] is None
    assert discovery["candidate_identity_hashes"] == []
    assert len(discovery["application_identity_sha256"]) == 64


def test_m5_gate_is_offline_only_and_validates_capture() -> None:
    source = GATE.read_text(encoding="utf-8")
    for forbidden in (
        "import asyncio",
        "import socket",
        "import subprocess",
        "import urllib",
        "import livepeer_gateway",
        "requests.",
        "httpx.",
    ):
        assert forbidden not in source
    payload = _gate_module().validate()
    assert payload["ok"] is True
    assert payload["milestone_status"] == "blocked"
    assert payload["paid_application_jobs"] == 0
    assert payload["network_performed"] is False
