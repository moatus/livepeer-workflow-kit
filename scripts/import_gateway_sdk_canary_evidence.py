#!/usr/bin/env python3
"""Import the historical SDK canary as minimized, secret-free M0 evidence.

The importer is deliberately network-free.  It accepts only the sanitized
operator-record fields documented by the SDK integration specification,
validates the exact known one-token bounds/lifecycle, replaces prompt/result
text with hashes, and refuses unknown fields or credential-shaped material.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scripts.evidence_trust import (  # noqa: E402
    EvidenceTrustError,
    assert_secret_free,
    canonical_json_sha256,
    read_json_snapshot,
    secure_atomic_write_json,
)

DEFAULT_SOURCE = (
    REPO_ROOT
    / "gates"
    / "gateway-sdk-primary"
    / "fixtures"
    / "prior-canary.sanitized.json"
)
DEFAULT_OUTPUT = (
    REPO_ROOT
    / "gates"
    / "gateway-sdk-primary"
    / "evidence"
    / "m0-sdk-canary.json"
)
SCHEMA_VERSION = "livepeer.gateway_sdk.canary_evidence.v1"
SOURCE_SCHEMA_VERSION = "livepeer.gateway_sdk.prior_canary_import.v1"
PRODUCER = "scripts/import_gateway_sdk_canary_evidence.py"
PRODUCER_VERSION = "1"

EXPECTED_CLAIMS = {
    "workflow_kit_provider_proven": False,
    "media_capability_proven": False,
    "image_first_vision_proven": False,
    "decision_013_receipt_proven": False,
    "persistent_session_cleanup_proven": False,
}

ALLOWED_KEYS = {
    "root": {
        "schema_version",
        "source_authority",
        "source_last_reconciled",
        "captured_at",
        "sdk",
        "discovery",
        "request",
        "response",
        "provider_lifecycle",
        "account_boundary",
        "claims",
    },
    "sdk": {"distribution", "version", "python_version"},
    "discovery": {"runner_count", "application", "mode", "price"},
    "price": {"value", "currency", "unit"},
    "request": {"prompt", "max_tokens", "temperature", "expected_operation_count"},
    "response": {
        "text",
        "prompt_tokens",
        "completion_tokens",
        "client_elapsed_seconds",
        "provider_billed_seconds",
    },
    "provider_lifecycle": {
        "sdk_challenge_additional_retries",
        "request_state",
        "network_fee_usd",
    },
    "account_boundary": {
        "plan",
        "included_allowance_usd",
        "payment_method_present",
    },
    "claims": set(EXPECTED_CLAIMS),
}


class CanaryEvidenceError(ValueError):
    """The prior-canary source or minimized evidence is not admissible."""


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CanaryEvidenceError(f"{label}_not_object")
    return value


def _exact_keys(value: Mapping[str, Any], label: str) -> None:
    expected = ALLOWED_KEYS[label]
    actual = set(value)
    if actual != expected:
        raise CanaryEvidenceError(
            f"{label}_fields_mismatch:missing={sorted(expected - actual)}:"
            f"unexpected={sorted(actual - expected)}"
        )


def _decimal_string(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise CanaryEvidenceError(f"{label}_not_string")
    try:
        parsed = Decimal(value)
    except InvalidOperation as exc:
        raise CanaryEvidenceError(f"{label}_invalid_decimal") from exc
    if not parsed.is_finite() or parsed < 0:
        raise CanaryEvidenceError(f"{label}_invalid_decimal")
    return value


def validate_source(value: Any) -> Mapping[str, Any]:
    source = _mapping(value, "root")
    _exact_keys(source, "root")
    try:
        assert_secret_free(source, "gateway SDK prior-canary source")
    except EvidenceTrustError as exc:
        raise CanaryEvidenceError(str(exc)) from exc

    sections: dict[str, Mapping[str, Any]] = {}
    for name in (
        "sdk",
        "discovery",
        "request",
        "response",
        "provider_lifecycle",
        "account_boundary",
        "claims",
    ):
        section = _mapping(source.get(name), name)
        _exact_keys(section, name)
        sections[name] = section
    price = _mapping(sections["discovery"].get("price"), "price")
    _exact_keys(price, "price")

    if source.get("schema_version") != SOURCE_SCHEMA_VERSION:
        raise CanaryEvidenceError("source_schema_version_invalid")
    if source.get("source_authority") != (
        "proposal/livepeer-agent-media-gateway-sdk-integration-spec.md#validated-baseline"
    ):
        raise CanaryEvidenceError("source_authority_invalid")
    if source.get("source_last_reconciled") != "2026-08-15":
        raise CanaryEvidenceError("source_reconciliation_date_invalid")
    if source.get("captured_at") is not None:
        raise CanaryEvidenceError("captured_at_was_not_recorded_in_source_spec")

    sdk = sections["sdk"]
    if dict(sdk) != {
        "distribution": "livepeer-gateway",
        "version": "1.0.0",
        "python_version": "3.12",
    }:
        raise CanaryEvidenceError("sdk_inventory_differs_from_validated_baseline")

    discovery = sections["discovery"]
    if (
        discovery.get("runner_count") != 9
        or discovery.get("application") != "vllm/qwen3-coder-30b"
        or discovery.get("mode") != "single-shot"
        or dict(price)
        != {"value": "50170360905", "currency": "wei", "unit": "seconds"}
    ):
        raise CanaryEvidenceError("discovery_facts_differ_from_validated_baseline")

    request = sections["request"]
    if dict(request) != {
        "prompt": "Reply with OK.",
        "max_tokens": 1,
        "temperature": 0,
        "expected_operation_count": 1,
    }:
        raise CanaryEvidenceError("request_bounds_differ_from_validated_baseline")

    response = sections["response"]
    if (
        response.get("text") != "OK"
        or response.get("prompt_tokens") != 12
        or response.get("completion_tokens") != 1
        or response.get("provider_billed_seconds") != 10
        or _decimal_string(response.get("client_elapsed_seconds"), "client_elapsed_seconds")
        != "2.337"
    ):
        raise CanaryEvidenceError("response_facts_differ_from_validated_baseline")

    lifecycle = sections["provider_lifecycle"]
    if (
        lifecycle.get("sdk_challenge_additional_retries") != 0
        or lifecycle.get("request_state") != "complete"
        or _decimal_string(lifecycle.get("network_fee_usd"), "network_fee_usd")
        != "0.000944123411"
    ):
        raise CanaryEvidenceError("provider_lifecycle_differs_from_validated_baseline")

    account = sections["account_boundary"]
    if (
        account.get("plan") != "owner_sandbox"
        or _decimal_string(
            account.get("included_allowance_usd"), "included_allowance_usd"
        )
        != "5.00"
        or account.get("payment_method_present") is not False
    ):
        raise CanaryEvidenceError("account_boundary_differs_from_validated_baseline")
    if dict(sections["claims"]) != EXPECTED_CLAIMS:
        raise CanaryEvidenceError("scope_claims_must_remain_false")
    return source


def build_evidence(source_value: Any) -> dict[str, Any]:
    source = validate_source(source_value)
    sdk = _mapping(source["sdk"], "sdk")
    discovery = _mapping(source["discovery"], "discovery")
    price = _mapping(discovery["price"], "price")
    request = _mapping(source["request"], "request")
    response = _mapping(source["response"], "response")
    lifecycle = _mapping(source["provider_lifecycle"], "provider_lifecycle")
    account = _mapping(source["account_boundary"], "account_boundary")
    prompt = str(request["prompt"])
    result_text = str(response["text"])

    evidence = {
        "schema_version": SCHEMA_VERSION,
        "captured_at": None,
        "capture_time_status": "not_recorded_in_source_spec",
        "producer": PRODUCER,
        "producer_version": PRODUCER_VERSION,
        "source": {
            "authority": source["source_authority"],
            "last_reconciled": source["source_last_reconciled"],
            "sanitized_source_sha256": canonical_json_sha256(source),
        },
        "sdk_distribution": sdk["distribution"],
        "sdk_version": sdk["version"],
        "python_version": sdk["python_version"],
        "workflow_hash": None,
        "execution_layer": "sdk",
        "execution_mode": "single_shot",
        "real_network": True,
        "dynamic_discovery": True,
        "capability": "text.completion",
        "application": discovery["application"],
        "discovery": {
            "runner_count": discovery["runner_count"],
            "advertised_mode": discovery["mode"],
            "advertised_price": {
                "value": price["value"],
                "currency": price["currency"],
                "unit": price["unit"],
            },
            "raw_document_persisted": False,
        },
        "runner_identity_hash": None,
        "orchestrator_identity_hash": None,
        "identity_hash_status": "not_preserved_by_prior_sanitized_record",
        "request_bounds": {
            "prompt_utf8_bytes": len(prompt.encode("utf-8")),
            "prompt_sha256": _sha256_text(prompt),
            "max_tokens": request["max_tokens"],
            "temperature": request["temperature"],
        },
        "budget": {
            "account_plan": account["plan"],
            "included_allowance_usd": account["included_allowance_usd"],
            "payment_method_present": account["payment_method_present"],
            "per_operation_max_cost_usd": None,
            "spend_confirmation_recorded_before_network": False,
            "status": "historical_account_boundary_only",
        },
        "expected_operation_count": request["expected_operation_count"],
        "observed_operation_count": 1,
        "usage": {
            "prompt_tokens": response["prompt_tokens"],
            "completion_tokens": response["completion_tokens"],
            "client_elapsed_seconds": response["client_elapsed_seconds"],
            "provider_billed_seconds": response["provider_billed_seconds"],
            "network_fee_usd": lifecycle["network_fee_usd"],
        },
        "provider_lifecycle": {
            "request_state": lifecycle["request_state"],
            "sdk_challenge_additional_retries": lifecycle[
                "sdk_challenge_additional_retries"
            ],
        },
        "payment_observed": True,
        "payment_evidence_class": "functional_sdk_payment",
        "decision_013_verified": False,
        "result_hash": _sha256_text(result_text),
        "result_hash_basis": "utf8_normalized_completion_text",
        "artifact_hashes": [],
        "cleanup": {
            "not_applicable": True,
            "basis": "advertised_single_shot_no_retained_live_session",
        },
        "secret_scan": {
            "passed": True,
            "recursive": True,
            "scanner": "scripts.evidence_trust.assert_secret_free",
            "raw_token_persisted": False,
            "decoded_signer_data_persisted": False,
            "runner_urls_persisted": False,
            "payment_headers_persisted": False,
            "raw_provider_objects_persisted": False,
        },
        "scope": {
            "classification": "functional_sdk_transport_evidence",
            **EXPECTED_CLAIMS,
        },
        "validation_facts": [
            {
                "id": "SDK-M0-ENV-001",
                "fact": "livepeer-gateway 1.0.0 ran on Python 3.12",
                "validated": True,
            },
            {
                "id": "SDK-M0-DISCOVERY-001",
                "fact": (
                    "SDK discovery returned 9 runners and the expected "
                    "single-shot application/price class"
                ),
                "validated": True,
            },
            {
                "id": "SDK-M0-BOUNDS-001",
                "fact": (
                    "one short prompt requested and observed exactly one "
                    "completion token in one operation"
                ),
                "validated": True,
            },
            {
                "id": "SDK-M0-LIFECYCLE-001",
                "fact": (
                    "provider request state was complete with no additional SDK "
                    "challenge retry"
                ),
                "validated": True,
            },
            {
                "id": "SDK-M0-SANITIZATION-001",
                "fact": "only allowlisted safe fields and hashes are durable",
                "validated": True,
            },
            {
                "id": "SDK-M0-SCOPE-001",
                "fact": (
                    "evidence is transport-only and proves neither Workflow Kit/media "
                    "nor Decision 013"
                ),
                "validated": True,
            },
        ],
    }
    try:
        assert_secret_free(evidence, "gateway SDK M0 canary evidence")
    except EvidenceTrustError as exc:
        raise CanaryEvidenceError(str(exc)) from exc
    return evidence


def load_source(path: Path) -> Mapping[str, Any]:
    try:
        snapshot = read_json_snapshot(path, f"gateway SDK canary source {path}")
    except EvidenceTrustError as exc:
        raise CanaryEvidenceError(str(exc)) from exc
    return validate_source(snapshot.value)


def check_evidence(source_path: Path, evidence_path: Path) -> dict[str, Any]:
    source = load_source(source_path)
    expected = build_evidence(source)
    try:
        snapshot = read_json_snapshot(
            evidence_path, f"gateway SDK canary evidence {evidence_path}"
        )
    except EvidenceTrustError as exc:
        raise CanaryEvidenceError(str(exc)) from exc
    if snapshot.value != expected:
        raise CanaryEvidenceError("evidence_does_not_match_sanitized_source")
    assert_secret_free(snapshot.value, "checked gateway SDK M0 evidence")
    return {
        "schema_version": "livepeer.gateway_sdk.canary_check.v1",
        "ok": True,
        "evidence_sha256": snapshot.sha256,
        "validation_fact_ids": [row["id"] for row in expected["validation_facts"]],
        "network_performed": False,
        "paid_operation_performed": False,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--replace-existing", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.check:
            result = check_evidence(args.source, args.output)
        else:
            evidence = build_evidence(load_source(args.source))
            secure_atomic_write_json(
                args.output,
                evidence,
                replace_existing=args.replace_existing,
            )
            result = {
                "schema_version": "livepeer.gateway_sdk.canary_import.v1",
                "ok": True,
                "output": str(args.output),
                "validation_fact_ids": [
                    row["id"] for row in evidence["validation_facts"]
                ],
                "network_performed": False,
                "paid_operation_performed": False,
            }
    except Exception as exc:
        result = {
            "schema_version": "livepeer.gateway_sdk.canary_import.v1",
            "ok": False,
            "failure": {
                "code": str(exc) if isinstance(exc, CanaryEvidenceError) else "import_failed",
                "error_type": type(exc).__name__,
            },
            "network_performed": False,
            "paid_operation_performed": False,
        }
    assert_secret_free(result, "gateway SDK canary importer output")
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(
            "gateway SDK canary evidence: "
            + ("OK" if result.get("ok") else "FAILED")
        )
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
