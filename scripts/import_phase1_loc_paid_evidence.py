#!/usr/bin/env python3
"""Compose Phase 1 LOC evidence from one exact Phase 2 paid endpoint result.

This process is network-free and cannot create paid work. Current LOC responses
do not contain a normative signed or independently queryable lifecycle receipt,
so the composed Phase 1 evidence is deliberately ``external_blocked`` and can
never make the paid subcheck green. The structural lifecycle remains useful for
diagnosis without being misrepresented as provider-authentic proof.
"""

from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from roboflow_livepeer_blocks.providers import (  # noqa: E402
    CapabilityCatalog,
    image_understanding_selection_metadata,
)
from scripts.evidence_trust import (  # noqa: E402
    EvidenceTrustError,
    assert_secret_free,
    canonical_json_sha256,
    confirmation_before_network,
    file_sha256,
    is_sha256,
    parse_timestamp,
    provider_receipt_failures,
    read_json_snapshot,
    secure_atomic_write_json,
)

DEFAULT_PROVIDER_EVIDENCE = (
    REPO_ROOT / "gates" / "phase-2" / "evidence" / "capability-provider-parity.json"
)
DEFAULT_CATALOG_EVIDENCE = (
    REPO_ROOT / "gates" / "phase-2" / "evidence" / "loc-capability-catalog.json"
)
DEFAULT_OUTPUT = (
    REPO_ROOT / "gates" / "phase-1" / "evidence" / "loc-paid-inference.json"
)
PRODUCER = "scripts/import_phase1_loc_paid_evidence.py"
PHASE2_PRODUCER = "scripts/run_phase2_provider_evidence.py"
PHASE1_SCHEMA = "livepeer.gate_evidence.v1"
PHASE2_SCHEMA = "livepeer.phase2_evidence.v1"
CATALOG_SELECTION_METHOD = "livepeer_modules.choose_image_understanding"
CATALOG_SELECTION_MAX_AGE_SECONDS = 300
FUTURE_SKEW_SECONDS = 300
STAGE_NAMES = ("open_job", "inference", "settlement")
ALLOWED_PROOF_FIELDS = {
    "accepts_image_input",
    "actual_units",
    "capability",
    "catalog_compatibility_verified",
    "catalog_provenance",
    "catalog_selection",
    "catalog_selection_method",
    "image_generation",
    "input",
    "input_count",
    "input_kind",
    "interaction_mode",
    "job_count",
    "job_ids",
    "max_total_units",
    "model_input_kind",
    "offering",
    "operation",
    "operation_count",
    "paid",
    "payment_metadata_present",
    "provider",
    "real_network",
    "schema_version",
    "selected_capability",
    "selected_offering",
    "text_only",
    "video_uploaded_to_model",
    "work_ids",
}
ALLOWED_PROVIDER_WRAPPER_FIELDS = {
    "blocker",
    "captured_at",
    "endpoint",
    "evidence_id",
    "evidence_kind",
    "gateway_sdk",
    "normalized_parity",
    "producer",
    "run_producer_started_at",
    "run_spend_cap_confirmation",
    "schema_version",
    "secret_free",
    "status",
}
ALLOWED_CATALOG_WRAPPER_FIELDS = {
    "evidence_id",
    "evidence_kind",
    "loc",
    "merged",
    "producer",
    "real_network",
    "runners_toml",
    "schema_version",
    "secret_free",
    "status",
}


class ImportEvidenceError(ValueError):
    """Phase 2 evidence cannot safely be composed into Phase 1 evidence."""


@dataclass(frozen=True)
class SourceEvidence:
    path: Path
    value: Mapping[str, Any]
    sha256: str


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _reject_future_timestamp(
    value: Any,
    label: str,
    *,
    validation_now: datetime | None = None,
) -> datetime:
    try:
        parsed = parse_timestamp(value, label)
    except EvidenceTrustError as exc:
        raise ImportEvidenceError(str(exc)) from exc
    clock = validation_now or _now_utc()
    if clock.tzinfo is None:
        raise ImportEvidenceError("validation clock must be timezone-aware")
    if parsed > clock + timedelta(seconds=FUTURE_SKEW_SECONDS):
        raise ImportEvidenceError(
            f"{label} is more than {FUTURE_SKEW_SECONDS} seconds in the future"
        )
    return parsed


def _load_source(path: Path) -> SourceEvidence:
    try:
        snapshot = read_json_snapshot(path, f"source evidence {path}")
    except EvidenceTrustError as exc:
        raise ImportEvidenceError(str(exc)) from exc
    value = snapshot.value
    if not isinstance(value, dict):
        raise ImportEvidenceError(f"evidence root is not an object: {path}")
    return SourceEvidence(path=path, value=value, sha256=snapshot.sha256)


def _load_gate_module(name: str, relative: str) -> ModuleType:
    path = REPO_ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportEvidenceError(f"cannot load gate contract: {relative}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _exact_selection(
    catalog_document: Mapping[str, Any],
    proof: Mapping[str, Any],
) -> None:
    raw = _mapping(_mapping(catalog_document.get("loc")).get("raw_catalog"))
    matches = CapabilityCatalog(
        provider_name="livepeer-modules",
        raw=raw,
    ).image_understanding_offerings(
        capability=str(proof.get("capability") or ""),
        offering=str(proof.get("offering") or ""),
    )
    if len(matches) != 1:
        raise ImportEvidenceError(
            "paid capability/offering is not exactly one imported catalog row"
        )
    expected = image_understanding_selection_metadata(matches[0])
    if dict(_mapping(proof.get("catalog_selection"))) != expected:
        raise ImportEvidenceError("catalog-selection metadata differs from its catalog row")
    if expected.get("catalog_selection_method") != CATALOG_SELECTION_METHOD:
        raise ImportEvidenceError("catalog selection method is not canonical")


def _catalog_provenance(
    endpoint: Mapping[str, Any],
    proof: Mapping[str, Any],
    catalog_source: SourceEvidence,
) -> Mapping[str, Any]:
    endpoint_value = _mapping(endpoint.get("catalog_provenance"))
    proof_value = _mapping(proof.get("catalog_provenance"))
    loc = _mapping(catalog_source.value.get("loc"))
    expected = {
        "evidence_id": catalog_source.value.get("evidence_id"),
        "evidence_kind": "loc_capability_catalog",
        "evidence_sha256": catalog_source.sha256,
        "response_sha256": loc.get("response_sha256"),
        "observed_at": loc.get("observed_at"),
    }
    if not endpoint_value or endpoint_value != proof_value or dict(endpoint_value) != expected:
        raise ImportEvidenceError(
            "catalog provenance does not match the exact catalog evidence wrapper/file/response"
        )
    if not all(
        is_sha256(endpoint_value.get(field))
        for field in ("evidence_sha256", "response_sha256")
    ):
        raise ImportEvidenceError("catalog provenance hashes are invalid")
    return endpoint_value


def _completed_lifecycle(endpoint: Mapping[str, Any]) -> Mapping[str, Any]:
    lifecycle = _mapping(endpoint.get("lifecycle"))
    stages = [dict(_mapping(row)) for row in _sequence(lifecycle.get("stages"))]
    if (
        lifecycle.get("schema_version") != "livepeer.loc.paid_lifecycle.v1"
        or lifecycle.get("status") != "completed"
        or lifecycle.get("transport")
        != "roboflow_livepeer_blocks.loc_jobs.execute_paid_job"
        or lifecycle.get("wrapper_substitution") is not False
        or len(stages) != 3
    ):
        raise ImportEvidenceError("completed canonical LOC lifecycle is missing")
    for ordinal, (stage, name) in enumerate(zip(stages, STAGE_NAMES, strict=True), 1):
        if (
            stage.get("ordinal") != ordinal
            or stage.get("stage") != name
            or type(stage.get("http_status")) is not int
            or not 200 <= stage["http_status"] < 300
            or not is_sha256(stage.get("response_sha256"))
        ):
            raise ImportEvidenceError(
                "lifecycle stages are not successful open_job -> inference -> settlement"
            )
    if stages != _sequence(endpoint.get("request_sequence")):
        raise ImportEvidenceError("endpoint request sequence differs from lifecycle stages")
    if canonical_json_sha256(lifecycle) != endpoint.get("lifecycle_sha256"):
        raise ImportEvidenceError("lifecycle hash mismatch")
    job_ids = _sequence(endpoint.get("job_ids"))
    work_ids = _sequence(endpoint.get("work_ids"))
    if (
        len(job_ids) != 1
        or len(work_ids) != 1
        or lifecycle.get("job_id") != job_ids[0]
        or lifecycle.get("work_id") != work_ids[0]
        or lifecycle.get("request_id") != endpoint.get("request_id")
        or lifecycle.get("actual_units") != endpoint.get("actual_units")
        or lifecycle.get("max_total_units") != endpoint.get("max_total_units")
        or lifecycle.get("capability") != endpoint.get("capability")
        or lifecycle.get("offering") != endpoint.get("offering")
    ):
        raise ImportEvidenceError("lifecycle job/work/request/payment fields do not reconcile")
    proof = _mapping(endpoint.get("paid_vision_proof"))
    media = _mapping(proof.get("input"))
    source = _mapping(endpoint.get("input_source"))
    if (
        source.get("kind") != "producer_generated_bounded_image"
        or source.get("producer")
        != "scripts/run_phase2_provider_evidence.py:_paid_endpoint_vision"
        or source.get("sha256") != media.get("sha256")
        or source.get("bytes") != media.get("bytes")
        or source.get("width") != media.get("width")
        or source.get("height") != media.get("height")
        or lifecycle.get("input_sha256") != media.get("sha256")
        or lifecycle.get("input_bytes") != media.get("bytes")
        or lifecycle.get("input_width") != media.get("width")
        or lifecycle.get("input_height") != media.get("height")
        or lifecycle.get("catalog_provenance")
        != endpoint.get("catalog_provenance")
        or lifecycle.get("paid_vision_proof_sha256")
        != canonical_json_sha256(proof)
        or lifecycle.get("spend_cap_confirmation")
        != endpoint.get("spend_cap_confirmation")
    ):
        raise ImportEvidenceError("input source/proof/catalog is not bound into lifecycle")
    return lifecycle


def _validate_sources(
    provider_source: SourceEvidence,
    catalog_source: SourceEvidence,
    *,
    validation_now: datetime | None = None,
) -> dict[str, Any]:
    provider = provider_source.value
    catalog = catalog_source.value
    producer = _mapping(provider.get("producer"))
    catalog_producer = _mapping(catalog.get("producer"))
    expected_producer_sha256 = file_sha256(REPO_ROOT / PHASE2_PRODUCER)
    if (
        provider.get("schema_version") != PHASE2_SCHEMA
        or provider.get("evidence_kind") != "capability_provider_parity"
        or provider.get("status") != "external_blocked"
        or provider.get("secret_free") is not True
        or producer.get("path") != PHASE2_PRODUCER
        or producer.get("sha256") != expected_producer_sha256
        or producer.get("wrapper_substitution") is not False
    ):
        raise ImportEvidenceError("provider evidence lacks the canonical Phase 2 producer")
    if (
        catalog.get("schema_version") != PHASE2_SCHEMA
        or catalog.get("evidence_kind") != "loc_capability_catalog"
        or catalog.get("status") != "passed"
        or catalog.get("secret_free") is not True
        or catalog.get("real_network") is not True
        or catalog_producer.get("path") != PHASE2_PRODUCER
        or catalog_producer.get("sha256") != expected_producer_sha256
        or catalog_producer.get("wrapper_substitution") is not False
    ):
        raise ImportEvidenceError(
            "catalog evidence lacks the passing canonical Phase 2 producer contract"
        )
    try:
        assert_secret_free(provider, "provider evidence")
        assert_secret_free(catalog, "catalog evidence")
    except EvidenceTrustError as exc:
        raise ImportEvidenceError(str(exc)) from exc
    if set(provider) - ALLOWED_PROVIDER_WRAPPER_FIELDS:
        raise ImportEvidenceError("provider evidence contains unexpected wrapper fields")
    if set(catalog) - ALLOWED_CATALOG_WRAPPER_FIELDS:
        raise ImportEvidenceError("catalog evidence contains unexpected wrapper fields")

    phase1_gate = _load_gate_module("phase1_import_contract", "gates/phase-1/run.py")
    phase2_gate = _load_gate_module("phase2_import_contract", "gates/phase-2/run.py")
    catalog_failures = phase2_gate._validate_catalog(catalog)
    if catalog_failures:
        raise ImportEvidenceError(
            "Phase 2 catalog validation failed: " + "; ".join(catalog_failures)
        )
    provider_failures = phase2_gate._validate_provider_parity(
        provider,
        allow_unverifiable_receipt=True,
    )
    if provider_failures:
        raise ImportEvidenceError(
            "Phase 2 provider validation failed: " + "; ".join(provider_failures)
        )

    endpoint = _mapping(provider.get("endpoint"))
    proof = _mapping(endpoint.get("paid_vision_proof"))
    if set(proof) - ALLOWED_PROOF_FIELDS:
        raise ImportEvidenceError("paid proof contains unexpected wrapper/raw fields")
    if (
        endpoint.get("real_network") is not True
        or endpoint.get("paid_usage_observed") is not True
        or endpoint.get("budget_capped") is not True
        or endpoint.get("status") != "completed"
        or endpoint.get("payment_metadata_present") is not True
    ):
        raise ImportEvidenceError("endpoint result is not one completed paid call")
    proof_failures = phase1_gate._paid_vision_proof_failures(
        proof,
        "imported Phase 2 endpoint proof",
    )
    if proof_failures:
        raise ImportEvidenceError(
            "paid vision proof failed Phase 1: " + "; ".join(proof_failures)
        )
    if (
        endpoint.get("capability") != proof.get("capability")
        or endpoint.get("offering") != proof.get("offering")
        or endpoint.get("actual_units") != proof.get("actual_units")
        or endpoint.get("max_total_units") != proof.get("max_total_units")
        or endpoint.get("operation_count") != proof.get("operation_count")
        or endpoint.get("image_count") != proof.get("input_count")
        or endpoint.get("image_bytes") != _mapping(proof.get("input")).get("bytes")
        or endpoint.get("image_dimensions")
        != [
            _mapping(proof.get("input")).get("width"),
            _mapping(proof.get("input")).get("height"),
        ]
        or _sequence(endpoint.get("job_ids")) != _sequence(proof.get("job_ids"))
        or _sequence(endpoint.get("work_ids")) != _sequence(proof.get("work_ids"))
    ):
        raise ImportEvidenceError("endpoint summary and paid proof do not reconcile")
    _exact_selection(catalog, proof)
    provenance = _catalog_provenance(endpoint, proof, catalog_source)
    lifecycle = _completed_lifecycle(endpoint)
    clock = validation_now or _now_utc()
    catalog_at = _reject_future_timestamp(
        provenance.get("observed_at"),
        "catalog observed_at",
        validation_now=clock,
    )
    started_at = _reject_future_timestamp(
        endpoint.get("started_at"),
        "endpoint started_at",
        validation_now=clock,
    )
    completed_at = _reject_future_timestamp(
        endpoint.get("completed_at"),
        "endpoint completed_at",
        validation_now=clock,
    )
    if (
        not catalog_at <= started_at <= completed_at
        or (started_at - catalog_at).total_seconds() > CATALOG_SELECTION_MAX_AGE_SECONDS
    ):
        raise ImportEvidenceError("catalog was stale or timestamps are out of order")
    confirmation = _mapping(endpoint.get("spend_cap_confirmation"))
    _reject_future_timestamp(
        confirmation.get("confirmed_at"),
        "spend-cap confirmed_at",
        validation_now=clock,
    )
    _reject_future_timestamp(
        lifecycle.get("producer_started_at"),
        "producer started_at",
        validation_now=clock,
    )
    try:
        confirmation_before_network(
            confirmation,
            producer_started_at=str(lifecycle.get("producer_started_at") or ""),
            now=started_at,
        )
    except EvidenceTrustError as exc:
        raise ImportEvidenceError(str(exc)) from exc
    if (
        confirmation != _mapping(provider.get("run_spend_cap_confirmation"))
        or provider.get("run_producer_started_at")
        != lifecycle.get("producer_started_at")
    ):
        raise ImportEvidenceError("provider wrapper substituted the spend-cap confirmation")
    receipt = _mapping(endpoint.get("provider_receipt"))
    receipt_failures = provider_receipt_failures(receipt, "LOC endpoint")
    if not receipt_failures:
        raise ImportEvidenceError("unexpected receipt-verifier state")
    if (
        receipt.get("verification_status") != "unavailable"
        or receipt.get("verified") is not False
        or receipt.get("lifecycle_sha256") != endpoint.get("lifecycle_sha256")
        or receipt.get("reason_code")
        != "loc_transport_no_verifiable_lifecycle_receipt"
    ):
        raise ImportEvidenceError("LOC receipt limitation is not encoded truthfully")
    return {
        "endpoint": endpoint,
        "proof": proof,
        "lifecycle": lifecycle,
        "provenance": provenance,
        "confirmation": confirmation,
        "receipt": receipt,
        "phase1_gate": phase1_gate,
    }


def build_phase1_evidence(
    *,
    provider_source: SourceEvidence,
    catalog_source: SourceEvidence,
    validation_now: datetime | None = None,
) -> dict[str, Any]:
    """Build deterministic, non-passing Phase 1 evidence from exact sources."""

    validated = _validate_sources(
        provider_source,
        catalog_source,
        validation_now=validation_now,
    )
    endpoint = validated["endpoint"]
    proof = copy.deepcopy(dict(validated["proof"]))
    lifecycle = copy.deepcopy(dict(validated["lifecycle"]))
    confirmation = copy.deepcopy(dict(validated["confirmation"]))
    provider_id = str(provider_source.value.get("evidence_id") or "")
    proof_sha256 = canonical_json_sha256(proof)
    evidence = {
        "schema_version": PHASE1_SCHEMA,
        "evidence_id": f"phase1-loc-import-{provider_id}",
        "tier": "T2",
        "scope": "endpoint-capability-proof",
        "status": "external_blocked",
        "captured_at": endpoint["completed_at"],
        "secret_free": True,
        "producer": PRODUCER,
        "source_evidence": {
            "phase2_provider": {
                "evidence_id": provider_id,
                "evidence_kind": "capability_provider_parity",
                "sha256": provider_source.sha256,
            },
            "phase2_catalog": {
                "evidence_id": catalog_source.value.get("evidence_id"),
                "evidence_kind": "loc_capability_catalog",
                "sha256": catalog_source.sha256,
                "response_sha256": validated["provenance"]["response_sha256"],
                "observed_at": validated["provenance"]["observed_at"],
            },
            "paid_vision_proof_sha256": proof_sha256,
            "lifecycle_sha256": endpoint["lifecycle_sha256"],
            "input": copy.deepcopy(dict(endpoint["input_source"])),
            "duplicate_paid_request": False,
            "network_called_by_importer": False,
            "paid_call_made_by_importer": False,
            "wrapper_substitution": False,
        },
        "paid_vision_proof": proof,
        "response": {
            "status": "completed",
            "work_units": proof["actual_units"],
            "job_id": lifecycle["job_id"],
            "work_id": lifecycle["work_id"],
            "request_id": lifecycle["request_id"],
            "input_sha256": _mapping(proof.get("input")).get("sha256"),
        },
        "payment": {
            "anomaly_observed": False,
            "payment_metadata_present": True,
            "job_ids": [lifecycle["job_id"]],
            "work_ids": [lifecycle["work_id"]],
            "request_sequence": copy.deepcopy(lifecycle["stages"]),
            "settlement_observed": True,
            "settlement_http_status": endpoint["settlement_status"],
            "hard_spend_cap_configured": True,
            "hard_spend_cap_confirmation": confirmation,
        },
        "ordering": {
            "catalog_observed_at": validated["provenance"]["observed_at"],
            "spend_cap_confirmed_at": confirmation["confirmed_at"],
            "producer_started_at": lifecycle["producer_started_at"],
            "endpoint_started_at": endpoint["started_at"],
            "endpoint_completed_at": endpoint["completed_at"],
            "request_stages": list(STAGE_NAMES),
            "verified": True,
        },
        "lifecycle": lifecycle,
        "provider_receipt": copy.deepcopy(dict(validated["receipt"])),
        "blocker": {
            "code": "loc_provider_receipt_unverifiable",
            "decision": "decisions/013-require-verifiable-paid-provider-receipts.md",
            "reason_code": "loc_transport_no_verifiable_lifecycle_receipt",
            "paid_call_repeated": False,
            "required_external_material": copy.deepcopy(
                validated["receipt"]["required_external_material"]
            ),
            "resume_command": (
                "obtain a normative signed LOC lifecycle receipt and authenticated "
                "signer binding; then implement its verifier before recapture"
            ),
        },
    }
    try:
        assert_secret_free(evidence, "generated Phase 1 evidence")
    except EvidenceTrustError as exc:
        raise ImportEvidenceError(str(exc)) from exc
    failures = validated["phase1_gate"]._validate_loc_paid_evidence(
        evidence,
        phase2_provider=provider_source.value,
        phase2_catalog=catalog_source.value,
        phase2_provider_sha256=provider_source.sha256,
        phase2_catalog_sha256=catalog_source.sha256,
    )
    expected = [
        "external blocker: LOC transport has no verifiable provider lifecycle receipt"
    ]
    if failures != expected:
        raise ImportEvidenceError(
            "generated evidence did not fail closed exactly at provider authenticity: "
            + "; ".join(failures)
        )
    return evidence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider-evidence", type=Path, default=DEFAULT_PROVIDER_EVIDENCE)
    parser.add_argument("--catalog-evidence", type=Path, default=DEFAULT_CATALOG_EVIDENCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--replace-existing",
        action="store_true",
        help="replace an existing output only after all fail-closed validation passes",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        provider_source = _load_source(args.provider_evidence)
        catalog_source = _load_source(args.catalog_evidence)
        evidence = build_phase1_evidence(
            provider_source=provider_source,
            catalog_source=catalog_source,
        )
        secure_atomic_write_json(
            args.output,
            evidence,
            replace_existing=args.replace_existing,
        )
    except (ImportEvidenceError, EvidenceTrustError, OSError) as exc:
        print(
            json.dumps(
                {
                    "schema_version": "livepeer.phase1_loc_import.v2",
                    "ok": False,
                    "error": str(exc),
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            {
                "schema_version": "livepeer.phase1_loc_import.v2",
                "ok": True,
                "gate_eligible": False,
                "status": "external_blocked",
                "output": str(args.output),
                "evidence_id": evidence["evidence_id"],
                "source_provider_sha256": provider_source.sha256,
                "source_catalog_sha256": catalog_source.sha256,
                "duplicate_paid_request": False,
                "network_called": False,
                "blocker": evidence["blocker"]["code"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
