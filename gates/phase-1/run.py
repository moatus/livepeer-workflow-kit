#!/usr/bin/env python3
"""Executable, JSON-assertable Phase 1 gate.

The gate is intentionally strict: local convergence checks are necessary but not
sufficient. It returns non-zero until a secret-free full meeting-memory T2 evidence file
exists at ``evidence/meeting-memory-live-e2e.json`` and the governing orientation docs are
post-convergence. The smaller LOC proof is recorded separately and cannot satisfy that
requirement.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

GATE_DIR = Path(__file__).resolve().parent
REPO_ROOT = GATE_DIR.parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
sys.path.insert(0, str(REPO_ROOT))

from scripts.evidence_trust import (  # noqa: E402
    EvidenceTrustError,
    assert_secret_free,
    canonical_json_sha256,
    confirmation_before_network,
    file_sha256,
    is_sha256 as trust_is_sha256,
    provider_receipt_failures,
    read_json_snapshot,
)

CANONICAL_WORKFLOW = REPO_ROOT / "workflow-packs" / "meeting-memory" / "workflow.json"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SMALL_IMAGE_MAX_SIDE = 512
SMALL_IMAGE_MAX_BYTES = 1024 * 1024
CATALOG_SELECTION_MAX_AGE_SECONDS = 300
IMAGE_UNDERSTANDING_SELECTION_METHOD = (
    "livepeer_modules.choose_image_understanding"
)
ALLOWED_LOC_PAID_WRAPPER_FIELDS = {
    "blocker",
    "captured_at",
    "evidence_id",
    "lifecycle",
    "ordering",
    "paid_vision_proof",
    "payment",
    "producer",
    "provider_receipt",
    "response",
    "schema_version",
    "scope",
    "secret_free",
    "source_evidence",
    "status",
    "tier",
}
ALLOWED_PHASE2_PROVIDER_WRAPPER_FIELDS = {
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
ALLOWED_PHASE2_CATALOG_WRAPPER_FIELDS = {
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
SOURCE_EVIDENCE_FIELDS = {
    "duplicate_paid_request",
    "input",
    "lifecycle_sha256",
    "network_called_by_importer",
    "paid_call_made_by_importer",
    "paid_vision_proof_sha256",
    "phase2_catalog",
    "phase2_provider",
    "wrapper_substitution",
}
PROVIDER_SOURCE_FIELDS = {"evidence_id", "evidence_kind", "sha256"}
CATALOG_SOURCE_FIELDS = {
    "evidence_id",
    "evidence_kind",
    "observed_at",
    "response_sha256",
    "sha256",
}


def _run(name: str, argv: list[str], *, cwd: Path = REPO_ROOT) -> dict[str, Any]:
    completed = subprocess.run(
        argv,
        cwd=cwd,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    return {
        "name": name,
        "ok": completed.returncode == 0,
        "returncode": completed.returncode,
        "command": argv,
        "stdout_tail": completed.stdout[-2000:],
        "stderr_tail": completed.stderr[-2000:],
    }


def _text_check(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def _is_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def _is_confirmation_reference(value: Any) -> bool:
    if not isinstance(value, str) or len(value.strip()) < 8:
        return False
    lowered = value.lower()
    return not any(token in lowered for token in ("replace", "placeholder", "example"))


def _is_image_understanding_task(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    normalized = value.strip().lower().replace("_", "-").replace(" ", "-")
    return normalized in {
        "analyze-image",
        "caption",
        "detailed-caption",
        "image-analysis",
        "image-to-text",
        "image-understanding",
        "ocr",
        "screen-understanding",
    }


def _catalog_selection_failures(
    proof: Mapping[str, Any],
    label: str,
) -> list[str]:
    selection = (
        proof.get("catalog_selection")
        if isinstance(proof.get("catalog_selection"), Mapping)
        else {}
    )
    failures: list[str] = []
    if (
        selection.get("catalog_compatibility_verified") is not True
        or selection.get("catalog_selection_method")
        != IMAGE_UNDERSTANDING_SELECTION_METHOD
        or selection.get("interaction_mode") != "http-reqresp@v0"
        or selection.get("accepts_image_input") is not True
        or selection.get("image_generation") is not False
        or selection.get("text_only") is not False
    ):
        failures.append(
            f"{label}: verified image-understanding catalog selection is missing"
        )
    selected_capability = selection.get(
        "selected_capability", selection.get("capability")
    )
    selected_offering = selection.get(
        "selected_offering", selection.get("offering")
    )
    if (
        selected_capability != proof.get("capability")
        or selected_offering != proof.get("offering")
    ):
        failures.append(f"{label}: catalog-selected identity does not reconcile")
    identity = " ".join(
        str(proof.get(field) or "").strip().lower().replace("_", "-")
        for field in ("capability", "offering")
    )
    if any(
        marker in identity
        for marker in ("flux", "image-generation", "images-generation", "text-to-image")
    ):
        failures.append(f"{label}: image-generation identity cannot prove understanding")
    capability = str(proof.get("capability") or "").strip().lower()
    offering = str(proof.get("offering") or "").strip().lower()
    if (
        capability in {"openai:chat-completions", "openai:responses"}
        and "qwen" in offering
        and not any(marker in offering for marker in ("multimodal", "vision", "-vl", "_vl"))
    ):
        failures.append(f"{label}: text-only Qwen/chat identity cannot prove vision")
    return failures


def _paid_vision_proof_failures(value: Any, label: str) -> list[str]:
    """Require one bounded paid vision operation without naming an offering."""

    proof = value if isinstance(value, Mapping) else {}
    failures: list[str] = []
    if proof.get("schema_version") != "livepeer.paid_vision_t2.v1":
        failures.append(f"{label}: paid vision proof schema is missing")
    if proof.get("paid") is not True or proof.get("real_network") is not True:
        failures.append(f"{label}: real paid vision execution is missing")
    for field in ("provider", "capability", "offering", "operation"):
        if not isinstance(proof.get(field), str) or not str(proof.get(field)).strip():
            failures.append(f"{label}: {field} is missing")
    if proof.get("provider") not in {"endpoint", "gateway_sdk"}:
        failures.append(f"{label}: self-hosted runner cannot satisfy paid T2")
    failures.extend(_catalog_selection_failures(proof, label))
    if proof.get("input_kind") not in {"small_image", "extracted_frame"}:
        failures.append(f"{label}: input_kind must be small_image or extracted_frame")
    if (
        proof.get("model_input_kind") != "image"
        or proof.get("video_uploaded_to_model") is not False
    ):
        failures.append(f"{label}: model input must be image-only with no video upload")
    for field in ("input_count", "operation_count", "job_count"):
        if type(proof.get(field)) is not int or proof.get(field) != 1:
            failures.append(f"{label}: {field} must equal one")
    job_ids = proof.get("job_ids")
    if (
        not isinstance(job_ids, list)
        or len(job_ids) != 1
        or not isinstance(job_ids[0], str)
        or not job_ids[0].strip()
    ):
        failures.append(f"{label}: exactly one job id is required")
    actual = proof.get("actual_units")
    maximum = proof.get("max_total_units")
    if (
        type(actual) is not int
        or type(maximum) is not int
        or actual < 1
        or actual > maximum
        or maximum != 1
    ):
        failures.append(f"{label}: actual_units must fit an exact one-unit cap")
    media = proof.get("input") if isinstance(proof.get("input"), Mapping) else {}
    if not _is_sha256(media.get("sha256")):
        failures.append(f"{label}: input sha256 is missing")
    if type(media.get("bytes")) is not int or media.get("bytes") < 1:
        failures.append(f"{label}: input byte count is missing")
    width = media.get("width")
    height = media.get("height")
    if (
        type(width) is not int
        or type(height) is not int
        or not 1 <= width <= SMALL_IMAGE_MAX_SIDE
        or not 1 <= height <= SMALL_IMAGE_MAX_SIDE
        or type(media.get("bytes")) is not int
        or media.get("bytes") > SMALL_IMAGE_MAX_BYTES
    ):
        failures.append(f"{label}: model image exceeds the 512px/1MiB contract")
    if proof.get("input_kind") == "extracted_frame":
        extraction = (
            proof.get("extraction")
            if isinstance(proof.get("extraction"), Mapping)
            else {}
        )
        if (
            extraction.get("frame_count") != 1
            or not _is_sha256(extraction.get("source_sha256"))
            or (
                (
                    type(extraction.get("frame_index")) is not int
                    or extraction.get("frame_index") < 0
                )
                and (
                    not isinstance(extraction.get("timestamp_seconds"), (int, float))
                    or isinstance(extraction.get("timestamp_seconds"), bool)
                    or extraction.get("timestamp_seconds") < 0
                )
            )
        ):
            failures.append(f"{label}: exactly one extracted frame is not proven")
        sampling = (
            proof.get("sampling")
            if isinstance(proof.get("sampling"), Mapping)
            else {}
        )
        duration = sampling.get("requested_duration_seconds")
        max_fps = sampling.get("requested_max_fps")
        if (
            not isinstance(duration, (int, float))
            or isinstance(duration, bool)
            or duration <= 0
            or not isinstance(max_fps, (int, float))
            or isinstance(max_fps, bool)
            or max_fps <= 0
            or math.ceil(duration * max_fps) > 1
            or sampling.get("requested_frame_ceiling") != 1
        ):
            failures.append(
                f"{label}: requested duration/max_fps does not prove a one-frame ceiling"
            )
    return failures


def _validate_loc_paid_evidence(
    loc: Mapping[str, Any],
    *,
    phase2_provider: Mapping[str, Any] | None = None,
    phase2_catalog: Mapping[str, Any] | None = None,
    phase2_provider_sha256: str | None = None,
    phase2_catalog_sha256: str | None = None,
) -> list[str]:
    failures: list[str] = []
    if set(loc) - ALLOWED_LOC_PAID_WRAPPER_FIELDS:
        failures.append("Phase 1 LOC evidence contains unexpected wrapper fields")
    try:
        assert_secret_free(loc, "Phase 1 LOC evidence")
    except EvidenceTrustError as exc:
        failures.append(str(exc))
    if loc.get("status") == "external_blocked":
        blocker = loc.get("blocker") if isinstance(loc.get("blocker"), Mapping) else {}
        if blocker.get("code") == "loc_no_compatible_vision_offering":
            if (
                blocker.get("catalog_checked") is not True
                or type(blocker.get("compatible_offering_count")) is not int
                or blocker.get("compatible_offering_count") != 0
                or blocker.get("paid_call_attempted") is not False
                or not _is_image_understanding_task(blocker.get("requested_task"))
                or not _is_sha256(blocker.get("catalog_sha256"))
                or not _is_timestamp(blocker.get("observed_at"))
            ):
                failures.append("invalid LOC no-compatible-vision external blocker")
            else:
                failures.append(
                    "external blocker: LOC catalog exposes no compatible vision offering"
                )
            return failures
        if blocker.get("code") != "loc_provider_receipt_unverifiable":
            return ["invalid LOC external blocker"]
    if loc.get("status") not in {"passed", "external_blocked"}:
        failures.append("status")
    if loc.get("schema_version") != "livepeer.gate_evidence.v1":
        failures.append("schema_version")
    if loc.get("tier") != "T2" or loc.get("scope") != "endpoint-capability-proof":
        failures.append("tier/scope")
    if loc.get("producer") != "scripts/import_phase1_loc_paid_evidence.py":
        failures.append("producer")
    if loc.get("secret_free") is not True:
        failures.append("secret_free")

    source = loc.get("source_evidence")
    source = source if isinstance(source, Mapping) else {}
    provider_source = source.get("phase2_provider")
    provider_source = provider_source if isinstance(provider_source, Mapping) else {}
    catalog_source = source.get("phase2_catalog")
    catalog_source = catalog_source if isinstance(catalog_source, Mapping) else {}
    if (
        set(source) != SOURCE_EVIDENCE_FIELDS
        or set(provider_source) != PROVIDER_SOURCE_FIELDS
        or set(catalog_source) != CATALOG_SOURCE_FIELDS
    ):
        failures.append("source_evidence wrapper fields are not exact")
    if (
        phase2_provider is None
        or phase2_catalog is None
        or not trust_is_sha256(phase2_provider_sha256)
        or not trust_is_sha256(phase2_catalog_sha256)
    ):
        failures.append("source_evidence documents/hashes are unavailable")
        phase2_provider = {}
        phase2_catalog = {}
    try:
        assert_secret_free(phase2_provider, "Phase 2 provider source")
        assert_secret_free(phase2_catalog, "Phase 2 catalog source")
    except EvidenceTrustError as exc:
        failures.append(str(exc))
    if (
        set(phase2_provider) - ALLOWED_PHASE2_PROVIDER_WRAPPER_FIELDS
        or set(phase2_catalog) - ALLOWED_PHASE2_CATALOG_WRAPPER_FIELDS
    ):
        failures.append("Phase 2 source wrapper fields are not exact")
    if (
        provider_source.get("evidence_id") != phase2_provider.get("evidence_id")
        or provider_source.get("evidence_kind") != "capability_provider_parity"
        or provider_source.get("sha256") != phase2_provider_sha256
        or catalog_source.get("evidence_id") != phase2_catalog.get("evidence_id")
        or catalog_source.get("evidence_kind") != "loc_capability_catalog"
        or catalog_source.get("sha256") != phase2_catalog_sha256
        or catalog_source.get("response_sha256")
        != (phase2_catalog.get("loc") or {}).get("response_sha256")
        or catalog_source.get("observed_at")
        != (phase2_catalog.get("loc") or {}).get("observed_at")
        or source.get("duplicate_paid_request") is not False
        or source.get("network_called_by_importer") is not False
        or source.get("paid_call_made_by_importer") is not False
        or source.get("wrapper_substitution") is not False
    ):
        failures.append("source_evidence does not match exact Phase 2 files")
    phase2_producer = phase2_provider.get("producer")
    phase2_producer = (
        phase2_producer if isinstance(phase2_producer, Mapping) else {}
    )
    phase2_catalog_producer = phase2_catalog.get("producer")
    phase2_catalog_producer = (
        phase2_catalog_producer
        if isinstance(phase2_catalog_producer, Mapping)
        else {}
    )
    expected_phase2_producer_sha256 = file_sha256(
        REPO_ROOT / "scripts" / "run_phase2_provider_evidence.py"
    )
    if (
        phase2_provider.get("schema_version") != "livepeer.phase2_evidence.v1"
        or phase2_provider.get("evidence_kind") != "capability_provider_parity"
        or phase2_producer.get("path")
        != "scripts/run_phase2_provider_evidence.py"
        or phase2_producer.get("sha256")
        != expected_phase2_producer_sha256
        or phase2_producer.get("wrapper_substitution") is not False
        or phase2_catalog.get("schema_version") != "livepeer.phase2_evidence.v1"
        or phase2_catalog.get("evidence_kind") != "loc_capability_catalog"
        or phase2_catalog.get("status") != "passed"
        or phase2_catalog_producer.get("path")
        != "scripts/run_phase2_provider_evidence.py"
        or phase2_catalog_producer.get("sha256")
        != expected_phase2_producer_sha256
        or phase2_catalog_producer.get("wrapper_substitution") is not False
    ):
        failures.append("Phase 2 producer/catalog wrapper is stale or substituted")

    proof = loc.get("paid_vision_proof")
    proof = proof if isinstance(proof, Mapping) else {}
    provider_endpoint = phase2_provider.get("endpoint")
    provider_endpoint = provider_endpoint if isinstance(provider_endpoint, Mapping) else {}
    if (
        proof != provider_endpoint.get("paid_vision_proof")
        or source.get("paid_vision_proof_sha256") != canonical_json_sha256(proof)
    ):
        failures.append("paid proof hash/content does not match Phase 2 endpoint")
    failures.extend(_paid_vision_proof_failures(proof, "supplementary endpoint proof"))

    lifecycle = loc.get("lifecycle")
    lifecycle = lifecycle if isinstance(lifecycle, Mapping) else {}
    request_sequence = lifecycle.get("stages")
    request_sequence = request_sequence if isinstance(request_sequence, list) else []
    expected_stages = ("open_job", "inference", "settlement")
    if (
        lifecycle != provider_endpoint.get("lifecycle")
        or source.get("lifecycle_sha256") != canonical_json_sha256(lifecycle)
        or source.get("lifecycle_sha256") != provider_endpoint.get("lifecycle_sha256")
        or lifecycle.get("schema_version") != "livepeer.loc.paid_lifecycle.v1"
        or lifecycle.get("status") != "completed"
        or lifecycle.get("transport")
        != "roboflow_livepeer_blocks.loc_jobs.execute_paid_job"
        or lifecycle.get("wrapper_substitution") is not False
        or len(request_sequence) != 3
    ):
        failures.append("completed canonical provider lifecycle is missing or mismatched")
    provenance = provider_endpoint.get("catalog_provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    proof_provenance = proof.get("catalog_provenance")
    proof_provenance = (
        proof_provenance if isinstance(proof_provenance, Mapping) else {}
    )
    lifecycle_provenance = lifecycle.get("catalog_provenance")
    lifecycle_provenance = (
        lifecycle_provenance
        if isinstance(lifecycle_provenance, Mapping)
        else {}
    )
    if (
        provenance != proof_provenance
        or provenance != lifecycle_provenance
        or provenance.get("evidence_id") != phase2_catalog.get("evidence_id")
        or provenance.get("evidence_kind") != "loc_capability_catalog"
        or provenance.get("evidence_sha256") != phase2_catalog_sha256
        or provenance.get("response_sha256") != catalog_source.get("response_sha256")
        or provenance.get("observed_at") != catalog_source.get("observed_at")
    ):
        failures.append("catalog/proof/lifecycle hashes and wrappers do not reconcile")
    try:
        catalog_at = datetime.fromisoformat(
            str(provenance.get("observed_at") or "").replace("Z", "+00:00")
        )
        endpoint_at = datetime.fromisoformat(
            str(lifecycle.get("endpoint_started_at") or "").replace("Z", "+00:00")
        )
        if (
            catalog_at.tzinfo is None
            or endpoint_at.tzinfo is None
            or not catalog_at <= endpoint_at
            or (endpoint_at - catalog_at).total_seconds()
            > CATALOG_SELECTION_MAX_AGE_SECONDS
        ):
            failures.append("catalog selection is stale or out of order")
    except ValueError:
        failures.append("catalog selection timestamps are invalid")
    for ordinal, stage_name in enumerate(expected_stages, 1):
        stage = (
            request_sequence[ordinal - 1]
            if len(request_sequence) >= ordinal
            and isinstance(request_sequence[ordinal - 1], Mapping)
            else {}
        )
        if (
            stage.get("ordinal") != ordinal
            or stage.get("stage") != stage_name
            or type(stage.get("http_status")) is not int
            or not 200 <= stage.get("http_status", 0) < 300
            or not _is_sha256(stage.get("response_sha256"))
        ):
            failures.append(f"request sequence stage {stage_name} is invalid")

    input_source = source.get("input")
    input_source = input_source if isinstance(input_source, Mapping) else {}
    media = proof.get("input") if isinstance(proof.get("input"), Mapping) else {}
    if (
        set(input_source) != {"bytes", "height", "kind", "producer", "sha256", "width"}
        or input_source.get("kind") != "producer_generated_bounded_image"
        or input_source.get("producer")
        != "scripts/run_phase2_provider_evidence.py:_paid_endpoint_vision"
        or any(
            input_source.get(field) != media.get(field)
            for field in ("sha256", "bytes", "width", "height")
        )
        or lifecycle.get("input_sha256") != media.get("sha256")
        or lifecycle.get("paid_vision_proof_sha256")
        != canonical_json_sha256(proof)
        or input_source != provider_endpoint.get("input_source")
    ):
        failures.append("bounded input hash has no lifecycle-bound source")

    response = loc.get("response")
    response = response if isinstance(response, Mapping) else {}
    payment = loc.get("payment")
    payment = payment if isinstance(payment, Mapping) else {}
    if (
        response.get("status") != "completed"
        or response.get("work_units") != proof.get("actual_units")
        or response.get("job_id") != lifecycle.get("job_id")
        or response.get("work_id") != lifecycle.get("work_id")
        or response.get("request_id") != lifecycle.get("request_id")
        or response.get("input_sha256") != media.get("sha256")
        or payment.get("job_ids") != [lifecycle.get("job_id")]
        or payment.get("work_ids") != [lifecycle.get("work_id")]
        or payment.get("request_sequence") != request_sequence
        or payment.get("settlement_observed") is not True
        or payment.get("settlement_http_status")
        != request_sequence[-1].get("http_status")
        if request_sequence
        else True
    ):
        failures.append("response/payment/job/work/settlement fields do not reconcile")
    if (
        provider_endpoint.get("job_open_status")
        != (
            request_sequence[0]
            if request_sequence and isinstance(request_sequence[0], Mapping)
            else {}
        ).get("http_status")
        if request_sequence
        else True
    ) or (
        provider_endpoint.get("inference_status")
        != (
            request_sequence[1]
            if len(request_sequence) > 1
            and isinstance(request_sequence[1], Mapping)
            else {}
        ).get("http_status")
        if len(request_sequence) > 1
        else True
    ) or (
        provider_endpoint.get("settlement_status")
        != (
            request_sequence[2]
            if len(request_sequence) > 2
            and isinstance(request_sequence[2], Mapping)
            else {}
        ).get("http_status")
        if len(request_sequence) > 2
        else True
    ):
        failures.append("endpoint lifecycle HTTP statuses do not reconcile")
    if payment.get("anomaly_observed") is not False:
        failures.append("payment.anomaly_observed")
    if payment.get("payment_metadata_present") is not True:
        failures.append("payment.payment_metadata_present")
    if payment.get("hard_spend_cap_configured") is not True:
        failures.append("payment.hard_spend_cap_configured")
    confirmation = payment.get("hard_spend_cap_confirmation")
    confirmation = confirmation if isinstance(confirmation, Mapping) else {}
    try:
        confirmation_before_network(
            confirmation,
            producer_started_at=str(lifecycle.get("producer_started_at") or ""),
            now=datetime.fromisoformat(
                str(lifecycle.get("endpoint_started_at") or "").replace("Z", "+00:00")
            ),
        )
    except (ValueError, TypeError):
        failures.append("payment.hard_spend_cap_confirmation")
    if not _is_confirmation_reference(confirmation.get("reference")):
        failures.append("payment.hard_spend_cap_confirmation.reference")
    if (
        confirmation != provider_endpoint.get("spend_cap_confirmation")
        or confirmation != phase2_provider.get("run_spend_cap_confirmation")
        or confirmation != lifecycle.get("spend_cap_confirmation")
        or phase2_provider.get("run_producer_started_at")
        != lifecycle.get("producer_started_at")
    ):
        failures.append("spend-cap confirmation was retroactively substituted")

    ordering = loc.get("ordering")
    ordering = ordering if isinstance(ordering, Mapping) else {}
    if (
        ordering.get("catalog_observed_at") != catalog_source.get("observed_at")
        or ordering.get("spend_cap_confirmed_at") != confirmation.get("confirmed_at")
        or ordering.get("producer_started_at") != lifecycle.get("producer_started_at")
        or ordering.get("endpoint_started_at") != lifecycle.get("endpoint_started_at")
        or ordering.get("endpoint_completed_at") != lifecycle.get("endpoint_completed_at")
        or ordering.get("request_stages") != list(expected_stages)
        or ordering.get("verified") is not True
    ):
        failures.append("ordering provenance is incomplete or mismatched")

    receipt = loc.get("provider_receipt")
    if receipt != provider_endpoint.get("provider_receipt"):
        failures.append("provider receipt differs from Phase 2 endpoint")
    receipt_failures = provider_receipt_failures(
        receipt,
        "supplementary endpoint proof",
    )
    failures.extend(receipt_failures)
    if loc.get("status") == "external_blocked":
        blocker = loc.get("blocker") if isinstance(loc.get("blocker"), Mapping) else {}
        if (
            blocker.get("code") != "loc_no_compatible_vision_offering"
            and (
                blocker.get("code") != "loc_provider_receipt_unverifiable"
                or blocker.get("reason_code")
                != "loc_transport_no_verifiable_lifecycle_receipt"
                or blocker.get("paid_call_repeated") is not False
                or not str(blocker.get("decision") or "").startswith("decisions/013-")
            )
        ):
            failures.append("invalid LOC provider-receipt external blocker")
        unsupported = (
            "supplementary endpoint proof: no supported cryptographic or "
            "independent LOC receipt verifier exists"
        )
        if unsupported in failures:
            failures.remove(unsupported)
        if not failures:
            failures.append(
                "external blocker: LOC transport has no verifiable provider lifecycle receipt"
            )
    return failures


def _validate_meeting_evidence(meeting: dict[str, Any]) -> list[str]:
    """Validate the authoritative producer contract without touching the network."""

    doctor = meeting.get("doctor", {})
    validate = meeting.get("validate", {})
    execution = meeting.get("execution", {})
    assertions = meeting.get("assertions", {})
    workflow = meeting.get("workflow", {})
    source = execution.get("source", {})
    installed = execution.get("installed_product", {})
    installed_inference = installed.get("inference", {})
    budget = meeting.get("budget", {})
    session = meeting.get("session", {})
    artifacts = meeting.get("artifacts", [])
    counts = meeting.get("counts", {})
    required_assertions = (
        "events_schema_valid",
        "event_ordering_valid",
        "artifact_manifest_complete",
        "artifact_checksums_present",
        "usage_metadata_present",
        "payment_metadata_present",
        "budget_enforcement_observed",
    )
    failures: list[str] = []
    expected_workflow_sha = _sha256(CANONICAL_WORKFLOW)
    required_true = {
        "status": meeting.get("status") == "passed",
        "secret_free": meeting.get("secret_free") is True,
        "real_network": meeting.get("real_network") is True,
        "tier": meeting.get("tier") == "T2",
        "pack": meeting.get("pack") == "meeting-memory",
        "doctor": doctor.get("passed") is True,
        "validate": validate.get("passed") is True,
        "merged_canonical_repo": execution.get("merged_canonical_repo") is True,
        "real_audio_inference": execution.get("real_audio_inference") is True,
        "real_vision_inference": execution.get("real_vision_inference") is True,
        "runtime_supervised": execution.get("runtime_supervised") is True,
    }
    failures.extend(name for name, passed in required_true.items() if not passed)
    if meeting.get("schema_version") != "livepeer.gate_evidence.v1":
        failures.append("schema_version")
    if meeting.get("evidence_kind") != "phase1_meeting_memory_live_e2e":
        failures.append("evidence_kind")
    if meeting.get("producer") != "scripts/run_meeting_memory_live_runner_e2e.py":
        failures.append("producer")
    if meeting.get("human_interaction_required") is not False:
        failures.append("human_interaction_required")
    if not _is_timestamp(meeting.get("captured_at")):
        failures.append("captured_at")
    if workflow.get("path") != "workflow-packs/meeting-memory/workflow.json":
        failures.append("workflow.path")
    if workflow.get("sha256") != expected_workflow_sha:
        failures.append("workflow.sha256")
    if workflow.get("unmodified_during_run") is not True:
        failures.append("workflow.unmodified_during_run")
    if not isinstance(execution.get("session_id"), str) or not execution.get("session_id"):
        failures.append("execution.session_id")
    if execution.get("interface") != "livepeer-roboflow CLI" or execution.get(
        "command"
    ) != "run-session":
        failures.append("execution.interface")
    if source.get("agent_drivable") is not True or not _is_sha256(source.get("sha256")):
        failures.append("execution.source")
    if not {"audio", "video"}.issubset(set(source.get("stream_types") or [])):
        failures.append("execution.source.stream_types")
    if int(source.get("bytes") or 0) < 1:
        failures.append("execution.source.bytes")
    if (
        installed.get("working_directory_outside_repo") is not True
        or installed.get("pythonpath_cleared") is not True
        or not (installed.get("product") or {}).get("version")
        or installed_inference.get("checkout_import") is not False
        or not installed_inference.get("version")
    ):
        failures.append("execution.installed_product")
    if doctor.get("command") != "doctor" or doctor.get("live_remote_probes") is not True:
        failures.append("doctor.live_remote_probes")
    if set(doctor.get("required_capabilities_ready") or []) != {
        "audio.transcribe.stream",
        "vision.screen_understanding",
    }:
        failures.append("doctor.required_capabilities_ready")
    doctor_capture = doctor.get("capture") or {}
    doctor_result = doctor_capture.get("result") or {}
    if not (
        doctor_capture.get("schema_version") == "livepeer.cli.v1"
        and doctor_capture.get("command") == "doctor"
        and doctor_capture.get("ok") is True
        and doctor_result.get("pack") == "meeting-memory"
        and doctor_result.get("provider") == "endpoint"
    ):
        failures.append("doctor.capture")
    if validate.get("command") != "validate":
        failures.append("validate.command")
    validate_capture = validate.get("capture") or {}
    validate_result = validate_capture.get("result") or {}
    if not (
        validate_capture.get("schema_version") == "livepeer.cli.v1"
        and validate_capture.get("command") == "validate"
        and validate_capture.get("ok") is True
        and validate_result.get("pack") == "meeting-memory"
    ):
        failures.append("validate.capture")
    run_capture = execution.get("capture") or {}
    run_result = run_capture.get("result") or {}
    if not (
        run_capture.get("schema_version") == "livepeer.cli.v1"
        and run_capture.get("command") == "run-session"
        and run_capture.get("ok") is True
        and run_result.get("pack") == "meeting-memory"
        and run_result.get("provider") == "endpoint"
        and run_result.get("state") == "completed"
        and run_result.get("session_id") == execution.get("session_id")
    ):
        failures.append("execution.capture")
    failures.extend(
        f"assertions.{key}" for key in required_assertions if assertions.get(key) is not True
    )
    if budget.get("bounded") is not True:
        failures.append("budget.bounded")
    actual_units = int(budget.get("actual_units") or 0)
    max_units = int(budget.get("max_units") or 0)
    if actual_units < 1 or max_units < actual_units:
        failures.append("budget.units")
    modalities = budget.get("modalities")
    modalities = modalities if isinstance(modalities, Mapping) else {}
    failures.extend(
        _paid_vision_proof_failures(
            modalities.get("vision"),
            "meeting-memory vision",
        )
    )
    vision_modality = (
        modalities.get("vision")
        if isinstance(modalities.get("vision"), Mapping)
        else {}
    )
    if vision_modality.get("provider") != execution.get("provider"):
        failures.append("meeting-memory vision provider does not match execution")
    modality_rows = [row for row in modalities.values() if isinstance(row, Mapping)]
    if modality_rows and (
        sum(int(row.get("actual_units") or 0) for row in modality_rows) != actual_units
        or sum(int(row.get("max_total_units") or 0) for row in modality_rows)
        != max_units
    ):
        failures.append("budget modality units do not reconcile")
    if session.get("state") != "completed":
        failures.append("session.state")
    if session.get("degradation_policy_satisfied") is not True:
        failures.append("session.degradation_policy_satisfied")
    if int(session.get("declared_artifact_count") or 0) != (
        int(session.get("materialized_artifact_count") or 0)
        + int(session.get("missing_artifact_count") or 0)
    ):
        failures.append("session.artifact_accounting")
    for name in (
        "status_sha256",
        "events_sha256",
        "artifact_manifest_sha256",
        "workflow_result_sha256",
        "search_index_sha256",
    ):
        if not _is_sha256(session.get(name)):
            failures.append(f"session.{name}")
    if len(artifacts) != int(counts.get("artifacts") or 0):
        failures.append("artifacts.count")
    if int(counts.get("events") or 0) < 1 or int(counts.get("search_documents") or 0) < 1:
        failures.append("counts")
    for index, artifact in enumerate(artifacts):
        if (
            not isinstance(artifact, dict)
            or not artifact.get("name")
            or not _is_sha256(artifact.get("sha256"))
            or int(artifact.get("bytes") or 0) < 1
        ):
            failures.append(f"artifacts.{index}")
    return failures


def _no_conflict_markers() -> dict[str, Any]:
    markers: list[str] = []
    for root in (REPO_ROOT, WORKSPACE_ROOT / "livepeer-roboflow-wt-spec"):
        candidates = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            text=True,
            capture_output=True,
            check=False,
        ).stdout.splitlines()
        for relative in candidates:
            path = root / relative
            if not path.is_file():
                continue
            if any(part in {"references", "__pycache__"} for part in Path(relative).parts):
                continue
            try:
                for number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), start=1
                ):
                    if line.startswith(("<<<<<<<", "=======", ">>>>>>>")):
                        markers.append(f"{path}:{number}")
            except (UnicodeDecodeError, OSError):
                continue
    return _text_check(
        "no_conflict_markers",
        not markers,
        "none" if not markers else ", ".join(markers),
    )


def _wheel_smoke() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="livepeer-phase1-wheel-") as raw:
        root = Path(raw)
        wheels = root / "wheels"
        target = root / "installed"
        wheels.mkdir()
        target.mkdir()
        build = _run(
            "wheel_build",
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--no-build-isolation",
                "--wheel-dir",
                str(wheels),
                ".",
            ],
        )
        if not build["ok"]:
            return build
        wheel_files = list(wheels.glob("*.whl"))
        if len(wheel_files) != 1:
            return _text_check("wheel_smoke", False, f"expected one wheel, found {wheel_files}")
        install = _run(
            "wheel_install",
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--target",
                str(target),
                str(wheel_files[0]),
            ],
        )
        if not install["ok"]:
            return install
        env = dict(os.environ)
        env["PYTHONPATH"] = str(target)
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "livepeer_roboflow",
                "validate",
                "meeting-memory",
                "--json",
            ],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        payload: dict[str, Any] = {}
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError:
            pass
        return {
            "name": "wheel_smoke",
            "ok": completed.returncode == 0 and payload.get("ok") is True,
            "returncode": completed.returncode,
            "detail": payload,
            "stderr_tail": completed.stderr[-2000:],
        }


def _evidence_check() -> list[dict[str, Any]]:
    evidence_dir = GATE_DIR / "evidence"
    loc_path = evidence_dir / "loc-paid-inference.json"
    phase2_evidence = REPO_ROOT / "gates" / "phase-2" / "evidence"
    provider_path = phase2_evidence / "capability-provider-parity.json"
    catalog_path = phase2_evidence / "loc-capability-catalog.json"
    try:
        loc_snapshot = read_json_snapshot(loc_path, "Phase 1 LOC paid evidence")
    except EvidenceTrustError as exc:
        return [
            _text_check(
                "t2_endpoint_paid_proof",
                False,
                {
                    "scope": "supplementary one-capability paid proof",
                    "failures": [str(exc)],
                },
            )
        ]
    loc = loc_snapshot.value if isinstance(loc_snapshot.value, Mapping) else {}
    try:
        provider_snapshot = read_json_snapshot(
            provider_path,
            "Phase 2 provider source evidence",
        )
    except EvidenceTrustError:
        provider_snapshot = None
    try:
        catalog_snapshot = read_json_snapshot(
            catalog_path,
            "Phase 2 catalog source evidence",
        )
    except EvidenceTrustError:
        catalog_snapshot = None
    provider = (
        provider_snapshot.value
        if provider_snapshot is not None
        and isinstance(provider_snapshot.value, Mapping)
        else None
    )
    catalog = (
        catalog_snapshot.value
        if catalog_snapshot is not None
        and isinstance(catalog_snapshot.value, Mapping)
        else None
    )
    loc_failures = _validate_loc_paid_evidence(
        loc,
        phase2_provider=provider,
        phase2_catalog=catalog,
        phase2_provider_sha256=(
            provider_snapshot.sha256 if provider_snapshot is not None else None
        ),
        phase2_catalog_sha256=(
            catalog_snapshot.sha256 if catalog_snapshot is not None else None
        ),
    )
    checks = [
        _text_check(
            "t2_endpoint_paid_proof",
            not loc_failures,
            {
                "scope": "supplementary one-capability paid proof",
                "failures": loc_failures,
            },
        )
    ]

    meeting_path = evidence_dir / "meeting-memory-live-e2e.json"
    if not meeting_path.is_file():
        checks.append(
            _text_check(
                "t2_meeting_memory_merged_pack",
                False,
                "missing evidence/meeting-memory-live-e2e.json; the endpoint proof is insufficient",
            )
        )
        return checks
    meeting = json.loads(meeting_path.read_text(encoding="utf-8"))
    failures = _validate_meeting_evidence(meeting)
    checks.append(
        _text_check(
            "t2_meeting_memory_merged_pack",
            not failures,
            {"path": str(meeting_path), "failures": failures},
        )
    )
    return checks


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="retained for explicit gate usage")
    args = parser.parse_args()
    del args

    checks: list[dict[str, Any]] = [
        _no_conflict_markers(),
        _run("git_diff_check", ["git", "diff", "--check"]),
        _run(
            "compile",
            [
                sys.executable,
                "-m",
                "compileall",
                "-q",
                "livepeer_roboflow",
                "roboflow_livepeer_blocks",
                "scripts",
                "tests",
            ],
        ),
        _run(
            "workflow_json",
            [
                sys.executable,
                "-m",
                "json.tool",
                "workflow-packs/meeting-memory/workflow.json",
            ],
        ),
        _run(
            "tests",
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests",
                "workflow-packs",
            ],
        ),
        _run("entrypoint_syntax", ["bash", "-n", "docker/entrypoint.sh"]),
        _run("compose_config", ["docker", "compose", "config", "--quiet"]),
        _wheel_smoke(),
    ]

    tracked_artifacts = subprocess.run(
        ["git", "ls-files", "artifacts"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    ).stdout.splitlines()
    checks.append(
        _text_check(
            "artifact_hygiene",
            not tracked_artifacts,
            "no tracked artifacts/" if not tracked_artifacts else ", ".join(tracked_artifacts),
        )
    )
    checks.append(
        _text_check(
            "decision_records",
            all((REPO_ROOT / "decisions" / name).is_file() for name in (
                "001-unique-task-block-discriminators.md",
                "002-defer-product-name-to-publishing-approval.md",
                "009-vision-model-agnostic-image-first-proofs.md",
                "010-explicit-self-hosted-runner-development-provider.md",
                "013-require-verifiable-paid-provider-receipts.md",
            )),
            "decisions 001, 002, 009, 010, and 013",
        )
    )
    orientation_paths = (
        REPO_ROOT / "CLAUDE.md",
        REPO_ROOT / "AGENTS.md",
        WORKSPACE_ROOT / "CLAUDE.md",
        WORKSPACE_ROOT / "AGENTS.md",
    )
    orientation = {
        str(path.relative_to(WORKSPACE_ROOT)): path.read_text(encoding="utf-8")
        for path in orientation_paths
    }
    stale_orientation = [
        name for name, content in orientation.items() if "post-convergence" not in content.lower()
    ]
    checks.append(
        _text_check(
            "orientation_docs",
            not stale_orientation,
            (
                "kit and workspace CLAUDE.md/AGENTS.md identify post-convergence state"
                if not stale_orientation
                else f"missing post-convergence marker: {', '.join(stale_orientation)}"
            ),
        )
    )
    checks.extend(_evidence_check())

    ok = all(check["ok"] for check in checks)
    result = {
        "schema_version": "livepeer.phase_gate.v1",
        "phase": 1,
        "ok": ok,
        "checks": checks,
    }
    print(json.dumps(result, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
