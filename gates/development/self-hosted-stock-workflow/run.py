#!/usr/bin/env python3
"""Validate non-authoritative installed-stock self-hosted vision evidence."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping


REPO_ROOT = Path(__file__).resolve().parents[3]
EVIDENCE_PATH = (
    REPO_ROOT
    / "gates"
    / "development"
    / "evidence"
    / "self-hosted-vision-stock-workflow-e2e.json"
)


def _sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _timestamp(value: Any) -> bool:
    try:
        datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def validate_evidence(evidence: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if evidence.get("schema_version") != "livepeer.self_hosted_stock_workflow_t1.v1":
        failures.append("schema_version")
    if evidence.get("evidence_kind") != "self_hosted_vision_stock_workflow_e2e":
        failures.append("evidence_kind")
    if evidence.get("status") != "passed":
        failures.append("status")
    if not _timestamp(evidence.get("captured_at")):
        failures.append("captured_at")

    scope = evidence.get("scope") if isinstance(evidence.get("scope"), Mapping) else {}
    if scope != {
        "provider": "runner",
        "testing_tier": "T1",
        "paid": False,
        "t2_eligible": False,
        "authoritative_phase_gate": False,
        "external_livepeer_network": False,
    }:
        failures.append("scope must remain non-authoritative runner T1")

    environment = (
        evidence.get("environment")
        if isinstance(evidence.get("environment"), Mapping)
        else {}
    )
    if (
        environment.get("pythonpath_unset") is not True
        or environment.get("roboflow_checkout_on_sys_path") is not False
        or "site-packages" not in str(environment.get("inference_module") or "")
        or "site-packages" not in str(environment.get("plugin_module") or "")
        or not environment.get("inference_distribution")
        or not environment.get("plugin_distribution")
    ):
        failures.append("installed stock environment")

    workflow = (
        evidence.get("workflow")
        if isinstance(evidence.get("workflow"), Mapping)
        else {}
    )
    if (
        workflow.get("path") != "example-workflows/screen-understanding.json"
        or not _sha(workflow.get("sha256"))
        or workflow.get("portable_image_input") is not True
        or workflow.get("source_blocks") != 0
        or workflow.get("audio_capture_blocks") != 0
    ):
        failures.append("portable workflow")

    media = evidence.get("input") if isinstance(evidence.get("input"), Mapping) else {}
    if (
        media.get("kind") != "one_frame_video_fixture"
        or media.get("decoded_frames") != 1
        or media.get("width") != 160
        or media.get("height") != 120
        or media.get("model_input_kind") != "image"
        or media.get("video_uploaded_to_model") is not False
        or not _sha(media.get("sha256"))
    ):
        failures.append("one-frame input")

    execution = (
        evidence.get("execution")
        if isinstance(evidence.get("execution"), Mapping)
        else {}
    )
    if execution != {
        "interface": "inference.InferencePipeline",
        "outputs": 1,
        "provider": "runner",
        "status": "completed",
        "work_units": 1,
    }:
        failures.append("bounded stock workflow execution")
    result = evidence.get("result") if isinstance(evidence.get("result"), Mapping) else {}
    if result.get("nonempty") is not True or not _sha(result.get("text_sha256")):
        failures.append("nonempty result")
    return failures


def main() -> int:
    failures = (
        validate_evidence(json.loads(EVIDENCE_PATH.read_text(encoding="utf-8")))
        if EVIDENCE_PATH.is_file()
        else [f"missing {EVIDENCE_PATH}"]
    )
    payload = {
        "schema_version": "livepeer.development_gate.v1",
        "gate": "self-hosted-stock-workflow",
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
    print(json.dumps(payload, indent=2))
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
