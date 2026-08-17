#!/usr/bin/env python3
"""Validate supplementary self-hosted vision development evidence."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

GATE_DIR = Path(__file__).resolve().parent
EVIDENCE_PATH = (
    GATE_DIR.parent / "evidence" / "self-hosted-vision-image-e2e.json"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_IMAGE_SIDE = 512
MAX_IMAGE_BYTES = 1024 * 1024


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def _is_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


def validate_evidence(value: Any) -> list[str]:
    evidence = value if isinstance(value, Mapping) else {}
    failures: list[str] = []
    if evidence.get("schema_version") != "livepeer.self_hosted_vision_t1.v1":
        failures.append("schema_version")
    if evidence.get("evidence_kind") != "self_hosted_vision_image_e2e":
        failures.append("evidence_kind")
    if evidence.get("status") != "passed":
        failures.append("status")
    if evidence.get("producer") != "scripts/run_self_hosted_vision_evidence.py":
        failures.append("producer")
    if not _is_timestamp(evidence.get("captured_at")):
        failures.append("captured_at")

    scope = evidence.get("scope") if isinstance(evidence.get("scope"), Mapping) else {}
    if (
        scope.get("provider") != "runner"
        or scope.get("testing_tier") != "T1"
        or scope.get("execution_mode") != "self_hosted_runner"
        or scope.get("paid") is not False
        or scope.get("paid_t2_satisfied") is not False
        or scope.get("supplementary_only") is not True
        or scope.get("authoritative_phase_gate") is not False
        or scope.get("t2_eligible") is not False
        or scope.get("external_livepeer_network") is not False
    ):
        failures.append("scope must remain supplementary self-hosted T1")

    runner = evidence.get("runner") if isinstance(evidence.get("runner"), Mapping) else {}
    if (
        runner.get("health_status") != "ok"
        or runner.get("model_loaded") is not True
        or runner.get("task") != "vision.screen_understanding"
    ):
        failures.append("runner readiness/binding")
    for field in ("url", "capability", "offering", "analyze_endpoint"):
        if not isinstance(runner.get(field), str) or not runner.get(field):
            failures.append(f"runner.{field}")

    media = evidence.get("input") if isinstance(evidence.get("input"), Mapping) else {}
    if (
        media.get("kind") != "small_image"
        or media.get("model_input_kind") != "image"
        or media.get("video_uploaded_to_model") is not False
        or not _is_sha256(media.get("sha256"))
        or type(media.get("bytes")) is not int
        or not 1 <= media.get("bytes", 0) <= MAX_IMAGE_BYTES
        or type(media.get("width")) is not int
        or type(media.get("height")) is not int
        or not 1 <= media.get("width", 0) <= MAX_IMAGE_SIDE
        or not 1 <= media.get("height", 0) <= MAX_IMAGE_SIDE
    ):
        failures.append("one bounded image")

    execution = (
        evidence.get("execution")
        if isinstance(evidence.get("execution"), Mapping)
        else {}
    )
    if (
        execution.get("interface") != "livepeer.cli.v1"
        or execution.get("operation") != "image_understanding"
        or execution.get("operation_count") != 1
        or execution.get("input_count") != 1
        or execution.get("max_total_units") != 1
        or execution.get("actual_units") != 1
    ):
        failures.append("one bounded operation")
    command = execution.get("command")
    if (
        not isinstance(command, list)
        or "--provider" not in command
        or "runner" not in command
        or "--max-total-units" not in command
        or "1" not in command
        or "--offline" not in command
    ):
        failures.append("explicit runner CLI command")

    result = evidence.get("result") if isinstance(evidence.get("result"), Mapping) else {}
    if (
        result.get("nonempty") is not True
        or not _is_sha256(result.get("text_sha256"))
        or result.get("model_input_kind") != "image"
        or result.get("video_uploaded_to_model") is not False
    ):
        failures.append("nonempty image-understanding result")
    usage = evidence.get("usage") if isinstance(evidence.get("usage"), Mapping) else {}
    if usage.get("images") != 1 or usage.get("work_units") != 1:
        failures.append("one image/work unit")

    assertions = (
        evidence.get("assertions")
        if isinstance(evidence.get("assertions"), Mapping)
        else {}
    )
    true_fields = {
        "broker_binding_resolved",
        "runner_ready",
        "one_small_image",
        "one_operation",
        "one_work_unit",
        "no_video_upload",
    }
    false_fields = {
        "portable_workflow_modified",
        "roboflow_checkout_modified",
        "paid_provider_claimed",
    }
    if any(assertions.get(field) is not True for field in true_fields) or any(
        assertions.get(field) is not False for field in false_fields
    ):
        failures.append("assertions")
    return failures


def main() -> int:
    failures = (
        validate_evidence(json.loads(EVIDENCE_PATH.read_text(encoding="utf-8")))
        if EVIDENCE_PATH.is_file()
        else [f"missing {EVIDENCE_PATH}"]
    )
    result = {
        "schema_version": "livepeer.development_gate.v1",
        "gate": "self-hosted-vision",
        "ok": not failures,
        "authoritative_phase_gate": False,
        "evidence_path": str(EVIDENCE_PATH),
        "evidence_sha256": (
            hashlib.sha256(EVIDENCE_PATH.read_bytes()).hexdigest()
            if EVIDENCE_PATH.is_file()
            else None
        ),
        "failures": failures,
    }
    print(json.dumps(result, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
