#!/usr/bin/env python3
"""Offline-only validator for the M5 one-shot proof or blocked preflight.

This gate has no execution mode, imports no SDK/provider modules, and performs
no subprocess or network work. It validates only the immutable first blocked
capture. Current source/artifact bindings belong to the separate readiness
evidence and readiness gate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = ROOT / "gates/gateway-sdk-primary/evidence/m5"
PREFLIGHT = EVIDENCE_DIR / "preflight-manifest.json"
EVIDENCE = EVIDENCE_DIR / "preflight-blocked.json"

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_VALUE = re.compile(
    r"(?i)(?:https?://|wss?://|bearer\s+|-----BEGIN|"
    r"(?:sk|pk|pymth)[_-](?:live|test)?[_-]?[A-Za-z0-9]{8,})"
)


class GateFailure(RuntimeError):
    pass


def _load(path: Path) -> Mapping[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateFailure(f"invalid evidence file: {path.relative_to(ROOT)}") from exc
    if not isinstance(value, Mapping):
        raise GateFailure(f"evidence must be an object: {path.relative_to(ROOT)}")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _walk(value: Any) -> list[str]:
    if isinstance(value, Mapping):
        result: list[str] = []
        for key, item in value.items():
            result.append(str(key))
            result.extend(_walk(item))
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_walk(item))
        return result
    return [str(value)] if isinstance(value, str) else []


def validate() -> Mapping[str, Any]:
    preflight = _load(PREFLIGHT)
    evidence = _load(EVIDENCE)
    failures: list[str] = []

    if evidence.get("schema_version") != "livepeer.gateway_sdk_primary.m5_evidence.v1":
        failures.append("schema_version")
    if evidence.get("status") != "blocked":
        failures.append("status_must_remain_blocked")
    if evidence.get("preflight_manifest_sha256") != _sha256(PREFLIGHT):
        failures.append("preflight_manifest_hash")
    if preflight.get("authorization", {}).get("max_paid_application_jobs") != 1:
        failures.append("authorized_job_cap")

    discovery = evidence.get("discovery", {})
    result = evidence.get("result", {})
    activity = evidence.get("external_activity", {})
    blocker = evidence.get("blocker", {})
    if discovery.get("network_discovery_performed") is not True:
        failures.append("read_only_discovery_missing")
    if discovery.get("application_request_performed") is not False:
        failures.append("application_request_must_be_false")
    if discovery.get("paid_side_effect") is not False:
        failures.append("paid_side_effect_must_be_false")
    if result.get("paid_application_jobs") != 0:
        failures.append("paid_application_jobs_must_be_zero")
    if result.get("observed_operation_count") != 0:
        failures.append("observed_operation_count_must_be_zero")
    if result.get("payment_observed") is not False:
        failures.append("payment_observed_must_be_false")
    if result.get("decision_013_verified") is not False:
        failures.append("decision_013_must_be_false")
    if activity.get("read_only_discovery_calls") != 1:
        failures.append("read_only_discovery_count")
    for field in ("application_jobs", "paid_requests", "model_requests", "media_or_vision_calls"):
        if activity.get(field) != 0:
            failures.append(f"external_activity_{field}")
    if blocker.get("code") != "fresh_route_price_identity_not_exposed":
        failures.append("blocker_code")
    for field in (
        "cheapest_exact_candidate_proven",
        "padded_authorization_within_usd_ceiling_proven",
        "currency_comparable_to_cli_ceiling",
        "candidate_binding_proven",
        "retry_authorized",
    ):
        if blocker.get(field) is not False:
            failures.append(f"blocker_{field}")

    app_hash = discovery.get("application_identity_sha256")
    if not isinstance(app_hash, str) or not _HEX64.fullmatch(app_hash):
        failures.append("application_identity_hash")
    if discovery.get("candidate_identity_hashes") != []:
        failures.append("candidate_hashes_must_record_unavailability")
    for field in ("price_value", "price_currency", "price_unit"):
        if discovery.get(field) is not None:
            failures.append(f"unproven_{field}_must_be_null")

    for relative, expected in evidence.get("source_sha256", {}).items():
        if not isinstance(expected, str) or not _HEX64.fullmatch(expected):
            failures.append(f"invalid_source_hash:{relative}")

    for path in sorted(EVIDENCE_DIR.rglob("*")):
        if not path.is_file():
            continue
        raw = path.read_text(encoding="utf-8")
        if _FORBIDDEN_VALUE.search(raw):
            failures.append(f"secret_or_url_value:{path.relative_to(ROOT)}")
        document = _load(path)
        for item in _walk(document):
            if _FORBIDDEN_VALUE.search(item):
                failures.append(f"secret_scan:{path.relative_to(ROOT)}")
                break

    if failures:
        raise GateFailure(", ".join(sorted(set(failures))))

    return {
        "schema_version": "livepeer.gateway_sdk_primary.m5_gate.v1",
        "milestone": "M5",
        "ok": True,
        "milestone_status": "blocked",
        "evidence_validation_passed": True,
        "network_performed": False,
        "paid_operation_performed": False,
        "paid_application_jobs": 0,
        "historical_evidence_sha256": _sha256(EVIDENCE),
        "historical_preflight_sha256": _sha256(PREFLIGHT),
        "historical_source_bindings": "capture-time immutable snapshot",
        "discovery_counter_semantics": "one logical SDK discovery invocation; HTTP fanout was not retained or attested",
        "blocker_code": blocker["code"],
        "decision_013_verified": False,
        "validation_fact_ids": [
            "SDK-M5-PREFLIGHT-001",
            "SDK-M5-READ-ONLY-DISCOVERY-001",
            "SDK-M5-ZERO-JOB-001",
            "SDK-M5-BUDGET-CURRENCY-BLOCK-001",
            "SDK-M5-OFFLINE-GATE-001",
            "SDK-M5-SECRET-SCAN-001"
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        payload = validate()
    except GateFailure as exc:
        payload = {
            "schema_version": "livepeer.gateway_sdk_primary.m5_gate.v1",
            "milestone": "M5",
            "ok": False,
            "milestone_status": "blocked",
            "network_performed": False,
            "paid_operation_performed": False,
            "error": str(exc),
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1
    print(json.dumps(payload, indent=2, sort_keys=True) if args.json else "M5 evidence validated: BLOCKED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
