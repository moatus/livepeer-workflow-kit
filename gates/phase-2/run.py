#!/usr/bin/env python3
"""Authoritative cumulative, JSON-assertable Phase 2 gate.

This gate never performs a paid call.  It runs the Phase 1 gate and consumes
secret-free evidence captured by the designated local/T2 harnesses.  Missing,
malformed, or externally blocked evidence is a normal gate failure and is
reported in the single ``livepeer.phase_gate.v1`` document written to stdout.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

import yaml

GATE_DIR = Path(__file__).resolve().parent
REPO_ROOT = GATE_DIR.parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
PROPOSAL_ROOT = WORKSPACE_ROOT / "proposal"
EVIDENCE_DIR = GATE_DIR / "evidence"
CANONICAL_WORKFLOW = REPO_ROOT / "workflow-packs" / "meeting-memory" / "workflow.json"
LOCAL_EVIDENCE_PRODUCER = REPO_ROOT / "scripts" / "run_phase2_local_evidence.py"
PROVIDER_EVIDENCE_PRODUCER = (
    REPO_ROOT / "scripts" / "run_phase2_provider_evidence.py"
)

# Executing ``python gates/phase-2/run.py`` makes the gate directory, rather
# than the repository root, Python's import root.  Schema regeneration is an
# intentional source-tree check, so make that source root explicit instead of
# depending on an ambient PYTHONPATH (especially the Roboflow reference
# snapshot, which must never be required by this gate).
sys.path.insert(0, str(REPO_ROOT))

from roboflow_livepeer_blocks.providers import CapabilityCatalog
from scripts.evidence_trust import (
    EvidenceTrustError,
    assert_secret_free,
    canonical_json_sha256,
    confirmation_before_network,
    provider_receipt_failures,
)

EVIDENCE_SCHEMA = "livepeer.phase2_evidence.v1"
SMALL_IMAGE_MAX_SIDE = 512
SMALL_IMAGE_MAX_BYTES = 1024 * 1024
CATALOG_SELECTION_MAX_AGE_SECONDS = 300
IMAGE_UNDERSTANDING_SELECTION_METHOD = (
    "livepeer_modules.choose_image_understanding"
)
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SECRET_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bAuthorization\b\s*[:=]\s*[\"']?Bearer\s+\S+"),
    re.compile(r"(?i)\b(?:api[_-]?key|signer_headers)\b\s*[:=]\s*[\"'](?!REDACTED)"),
)


def _check(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _run(name: str, argv: list[str], *, timeout: int = 420) -> dict[str, Any]:
    completed = subprocess.run(
        argv,
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=timeout,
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_json(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def _capture_metadata_failures(document: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    captured_at = document.get("captured_at")
    if not isinstance(captured_at, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", captured_at
    ):
        failures.append("capture timestamp is missing or not UTC seconds")
    producer = _mapping(document.get("producer"))
    if producer.get("path") != "scripts/run_phase2_local_evidence.py":
        failures.append("local evidence producer path is not canonical")
    expected_sha = _sha256(LOCAL_EVIDENCE_PRODUCER)
    if producer.get("sha256") != expected_sha:
        failures.append("local evidence was not produced by the current producer revision")
    dependencies = _mapping(producer.get("dependencies"))
    pts_path = REPO_ROOT / "livepeer_roboflow" / "ingest" / "pts.py"
    if dependencies.get("livepeer_roboflow/ingest/pts.py") != _sha256(pts_path):
        failures.append("local evidence was not produced by the current PTS implementation")
    return failures


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _sequence(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _base_failures(
    document: Mapping[str, Any],
    evidence_kind: str,
    *,
    statuses: tuple[str, ...] = ("passed",),
) -> list[str]:
    failures: list[str] = []
    if document.get("schema_version") != EVIDENCE_SCHEMA:
        failures.append(f"schema_version must be {EVIDENCE_SCHEMA}")
    if document.get("evidence_kind") != evidence_kind:
        failures.append(f"evidence_kind must be {evidence_kind}")
    if document.get("status") not in statuses:
        failures.append(f"status must be one of {statuses}")
    if document.get("secret_free") is not True:
        failures.append("secret_free must be true")
    if not isinstance(document.get("evidence_id"), str) or not document.get("evidence_id"):
        failures.append("evidence_id is required")
    return failures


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
    selection = _mapping(proof.get("catalog_selection"))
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
    proof = _mapping(value)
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
    job_ids = _sequence(proof.get("job_ids"))
    if (
        len(job_ids) != 1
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
    media = _mapping(proof.get("input"))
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
        extraction = _mapping(proof.get("extraction"))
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
        sampling = _mapping(proof.get("sampling"))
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


def _load_evidence(
    filename: str,
    evidence_kind: str,
    validator: Callable[[Mapping[str, Any]], list[str]],
    *,
    statuses: tuple[str, ...] = ("passed",),
) -> tuple[dict[str, Any], Mapping[str, Any] | None]:
    path = EVIDENCE_DIR / filename
    if not path.is_file():
        return _check(
            f"evidence_{evidence_kind}",
            False,
            {"path": str(path.relative_to(REPO_ROOT)), "failures": ["missing evidence"]},
        ), None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _check(
            f"evidence_{evidence_kind}",
            False,
            {"path": str(path.relative_to(REPO_ROOT)), "failures": [str(exc)]},
        ), None
    if not isinstance(value, dict):
        failures = ["evidence root must be a JSON object"]
        return _check(
            f"evidence_{evidence_kind}",
            False,
            {"path": str(path.relative_to(REPO_ROOT)), "failures": failures},
        ), None
    failures = _base_failures(value, evidence_kind, statuses=statuses)
    failures.extend(validator(value))
    return _check(
        f"evidence_{evidence_kind}",
        not failures,
        {"path": str(path.relative_to(REPO_ROOT)), "failures": failures},
    ), value


def _phase1_regression() -> list[dict[str, Any]]:
    completed = subprocess.run(
        [sys.executable, "gates/phase-1/run.py", "--json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=600,
        check=False,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        failure = {
            "returncode": completed.returncode,
            "failure": f"Phase 1 did not emit one parseable JSON document: {exc}",
            "stdout_tail": completed.stdout[-1000:],
            "stderr_tail": completed.stderr[-1000:],
        }
        return [
            _check("phase_1_regression", False, failure),
            _check("inherited_full_test_suite", False, failure),
            _check("inherited_wheel_smoke", False, failure),
        ]
    ok = (
        completed.returncode == 0
        and payload.get("schema_version") == "livepeer.phase_gate.v1"
        and payload.get("phase") == 1
        and payload.get("ok") is True
        and isinstance(payload.get("checks"), list)
        and all(_mapping(item).get("ok") is True for item in payload["checks"])
    )
    child_checks = {
        _mapping(item).get("name"): _mapping(item)
        for item in _sequence(payload.get("checks"))
    }
    detail = {
            "returncode": completed.returncode,
            "phase": payload.get("phase"),
            "phase_1_ok": payload.get("ok"),
            "failed_checks": [
                _mapping(item).get("name")
                for item in _sequence(payload.get("checks"))
                if _mapping(item).get("ok") is not True
            ],
            "stderr_tail": completed.stderr[-1000:],
        }
    tests = child_checks.get("tests", {})
    # A failed wheel helper is named after the failing stage.  Treat any
    # missing successful wheel_smoke as an explicit inherited failure.
    wheel = child_checks.get("wheel_smoke", {})
    return [
        _check("phase_1_regression", ok, detail),
        _check(
            "inherited_full_test_suite",
            tests.get("ok") is True,
            {
                "phase_1_check": "tests",
                "returncode": tests.get("returncode"),
                "stderr_tail": tests.get("stderr_tail", ""),
            },
        ),
        _check(
            "inherited_wheel_smoke",
            wheel.get("ok") is True,
            {
                "phase_1_check": "wheel_smoke",
                "returncode": wheel.get("returncode"),
                "detail": wheel.get("detail"),
            },
        ),
    ]


def _active_definition_paths() -> tuple[Path, ...]:
    paths: set[Path] = set()
    for pattern in (
        "production-workflows/**/*.json",
        "workflow-packs/**/workflow.json",
        "graph-templates/**/*.json",
        "graph-templates/**/*.yaml",
        "graph-templates/**/*.yml",
    ):
        paths.update(REPO_ROOT.glob(pattern))
    return tuple(sorted(path for path in paths if path.is_file()))


def _source_findings(value: Any) -> tuple[list[str], list[str], bool]:
    discovered_types: list[str] = []
    input_names: list[str] = []
    source_selector = False

    def visit(value: Any) -> None:
        nonlocal source_selector
        if isinstance(value, dict):
            block_type = value.get("type")
            if isinstance(block_type, str):
                discovered_types.append(block_type)
            for item in _sequence(value.get("inputs")):
                name = _mapping(item).get("name")
                if isinstance(name, str):
                    input_names.append(name)
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)
        elif isinstance(value, str) and "$inputs.source" in value:
            source_selector = True

    visit(value)
    active_source_types = sorted(
        {
            value
            for value in discovered_types
            if value.startswith("roboflow_livepeer_blocks/")
            and any(
                marker in value.lower()
                for marker in (
                    "media_source",
                    "audio_source",
                    "ingest_source",
                    "vdo_ninja_media",
                    "rtmp_media",
                )
            )
        }
    )
    return active_source_types, input_names, source_selector


def _workflow_source_check() -> dict[str, Any]:
    workflow = json.loads(CANONICAL_WORKFLOW.read_text(encoding="utf-8"))
    active_source_types, input_names, source_selector = _source_findings(workflow)
    image_inputs = [
        item
        for item in _sequence(workflow.get("inputs"))
        if _mapping(item).get("type") in {"WorkflowImage", "InferenceImage"}
        and _mapping(item).get("name") == "image"
    ]
    failures: list[str] = []
    if len(image_inputs) != 1:
        failures.append("canonical workflow must declare exactly one image input named image")
    if active_source_types:
        failures.append(f"active in-graph source blocks: {active_source_types}")
    if "source" in input_names:
        failures.append("canonical graph still declares a source input")
    if source_selector:
        failures.append("canonical graph still references $inputs.source")
    active_findings: dict[str, Any] = {}
    for path in _active_definition_paths():
        if path.suffix == ".json":
            value = json.loads(path.read_text(encoding="utf-8"))
        else:
            value = yaml.safe_load(path.read_text(encoding="utf-8"))
        types, names, selector = _source_findings(value)
        path_failures: list[str] = []
        if types:
            path_failures.append(f"in-graph source types: {types}")
        # A graph-template parameter named source is allowed only when it is a
        # non-executable authoring parameter.  Executable $inputs.source is not.
        if selector:
            path_failures.append("references $inputs.source")
        if path_failures:
            relative = str(path.relative_to(REPO_ROOT))
            active_findings[relative] = path_failures
            failures.extend(f"{relative}: {item}" for item in path_failures)

    production = sorted((REPO_ROOT / "production-workflows").glob("*.json"))
    canonical_digest = _sha256(CANONICAL_WORKFLOW)
    production_hashes = {
        str(path.relative_to(REPO_ROOT)): _sha256(path)
        for path in production
    }
    matching_candidates = [
        name for name, digest in production_hashes.items() if digest == canonical_digest
    ]
    if len(production) != 1:
        failures.append(
            f"production-workflows must contain exactly one canonical candidate, found {len(production)}"
        )
    if len(matching_candidates) != 1:
        failures.append(
            "exactly one production workflow must be byte-identical/hash-linked to the pack workflow"
        )
    return _check(
        "portable_image_graph_no_sources",
        not failures,
        {
            "workflow": str(CANONICAL_WORKFLOW.relative_to(REPO_ROOT)),
            "sha256": canonical_digest,
            "active_source_types": active_source_types,
            "active_definition_findings": active_findings,
            "production_hashes": production_hashes,
            "canonical_production_candidates": matching_candidates,
            "failures": failures,
        },
    )


def _definition_syntax_checks() -> dict[str, Any]:
    failures: list[str] = []
    checked: list[str] = []
    paths: set[Path] = set(_active_definition_paths())
    paths.update(path for path in (REPO_ROOT / "schemas").rglob("*.json") if path.is_file())
    paths.update(
        path
        for path in (REPO_ROOT / "workflow-packs").rglob("*.yaml")
        if path.is_file()
    )
    paths.update(
        path
        for path in (REPO_ROOT / "workflow-packs").rglob("*.yml")
        if path.is_file()
    )
    for path in sorted(paths):
        relative = str(path.relative_to(REPO_ROOT))
        try:
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".json":
                value = json.loads(text)
            else:
                value = yaml.safe_load(text)
            if value is None:
                raise ValueError("document is empty")
            checked.append(relative)
        except Exception as exc:
            failures.append(f"{relative}: {type(exc).__name__}: {exc}")
    return _check(
        "active_json_yaml_syntax",
        not failures and bool(checked),
        {"checked": checked, "failures": failures},
    )


def _schema_export_smoke() -> dict[str, Any]:
    failures: list[str] = []
    generated: list[str] = []
    try:
        from livepeer_roboflow.schemas.export_jsonschema import write_all

        with tempfile.TemporaryDirectory(
            prefix=".phase2-schema-export-",
            dir=GATE_DIR,
        ) as raw:
            root = Path(raw)
            written = [Path(path) for path in write_all(root)]
            for path in written:
                relative = path.relative_to(root)
                generated.append(str(relative))
                committed = REPO_ROOT / "schemas" / relative
                if not committed.is_file():
                    failures.append(f"missing committed schema schemas/{relative}")
                    continue
                generated_value = json.loads(path.read_text(encoding="utf-8"))
                committed_value = json.loads(committed.read_text(encoding="utf-8"))
                if generated_value != committed_value:
                    failures.append(f"stale committed schema schemas/{relative}")
    except Exception as exc:
        failures.append(f"{type(exc).__name__}: {exc}")
    return _check(
        "schema_export_matches_committed",
        not failures and bool(generated),
        {"generated": sorted(generated), "failures": failures},
    )


def _validate_workflow_parity(document: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    canonical = _mapping(document.get("canonical_workflow"))
    environment = _mapping(document.get("environment"))
    distributions = _mapping(document.get("installed_distributions"))
    inference_distribution = _mapping(distributions.get("inference"))
    stock = _mapping(document.get("stock_inference_pipeline"))
    runtime = _mapping(document.get("session_runtime"))
    recorded = canonical.get("sha256")
    hashes = (
        recorded,
        stock.get("workflow_sha256"),
        runtime.get("workflow_sha256"),
    )
    if canonical.get("path") != "workflow-packs/meeting-memory/workflow.json":
        failures.append("canonical workflow path is not exact")
    if not _is_sha256(recorded):
        failures.append("recorded canonical workflow sha256 is missing or malformed")
    elif any(value != recorded for value in hashes):
        failures.append("workflow hashes must all equal the recorded canonical sha256")
    if canonical.get("mutated_between_runs") is not False:
        failures.append("canonical workflow mutation was not disproved")
    for field in ("installed_wheel_sha256_before", "installed_wheel_sha256_after"):
        if canonical.get(field) != recorded:
            failures.append(f"{field} does not match the recorded canonical workflow")
    if environment.get("working_directory") != "/tmp":
        failures.append("stock proof working directory is not the isolated /tmp environment")
    for field in ("pythonpath_present", "checkout_on_sys_path", "imported_from_checkout"):
        if environment.get(field) is not False:
            failures.append(f"stock proof environment field {field} must be false")
    if inference_distribution.get("name") != "inference":
        failures.append("installed inference distribution identity is missing")
    if inference_distribution.get("version") != "1.3.5":
        failures.append("installed inference distribution version is not 1.3.5")
    distribution_path = str(inference_distribution.get("distribution_path") or "")
    module_path = str(inference_distribution.get("module_path") or "")
    if "site-packages" not in distribution_path:
        failures.append("inference distribution path is not an installed site-packages path")
    if not module_path.startswith(distribution_path.rstrip("/") + "/inference/"):
        failures.append("inference module path is outside the installed distribution")
    excluded = tuple(str(path) for path in _sequence(environment.get("excluded_checkout_paths")))
    if any(module_path.startswith(path.rstrip("/") + "/") for path in excluded):
        failures.append("inference module path points into an excluded checkout")
    if stock.get("ok") is not True:
        failures.append("stock InferencePipeline run did not pass")
    if stock.get("installed_artifact") is not True:
        failures.append("stock run was not from an installed artifact")
    if stock.get("repo_checkout_present") is not False:
        failures.append("stock run was not isolated from a repo checkout")
    if stock.get("implementation") != "InferencePipeline.init_with_workflow":
        failures.append("stock implementation identity is not InferencePipeline.init_with_workflow")
    if stock.get("workflow_unmodified") is not True:
        failures.append("stock workflow was modified")
    if int(stock.get("frames_observed") or 0) < 1:
        failures.append("stock pipeline observed no frames")
    if runtime.get("ok") is not True or runtime.get("workflow_unmodified") is not True:
        failures.append("session runtime did not pass with the unmodified workflow")
    if runtime.get("runtime_supervised") is not True:
        failures.append("session runtime supervision was not observed")
    if runtime.get("video_ingester") != "InferencePipeline":
        failures.append("session runtime did not use InferencePipeline for video")
    if _mapping(document.get("output_contract")).get("equivalent") is not True:
        failures.append("stock/session output contracts are not equivalent")
    return failures


def _validate_ingest_contract(document: Mapping[str, Any]) -> list[str]:
    failures: list[str] = _capture_metadata_failures(document)
    required_sources = {
        "file": 1,
        "device": 1,
        "rtsp": 1,
        "rtmp": 1,
        "http": 1,
        "hls": 1,
        "screen": 2,
        "mic": 2,
        "command": 2,
        "obs": 3,
        "browser": 3,
    }
    rows = {
        _mapping(row).get("source_type"): _mapping(row)
        for row in _sequence(document.get("adapter_matrix"))
    }
    missing = sorted(set(required_sources) - set(rows))
    if missing:
        failures.append(f"missing built-in source types: {missing}")
    for source_type, tier in required_sources.items():
        row = rows.get(source_type, {})
        if row.get("tier") != tier:
            failures.append(f"{source_type}: tier must be {tier}")
        for field in (
            "matched",
            "requirements_checked",
            "resolved",
            "preflight_passed",
            "start_observed",
            "stop_observed",
            "cleanup_observed",
            "plan_has_timebase",
        ):
            if row.get(field) is not True:
                failures.append(f"{source_type}: {field} must be true")

    lifecycle = _mapping(document.get("lifecycle"))
    if lifecycle.get("owner") != "session_runtime":
        failures.append("adapter lifecycle owner must be session_runtime")
    if lifecycle.get("stop_on_success") is not True:
        failures.append("stop-on-success was not observed")
    if lifecycle.get("stop_on_failure") is not True:
        failures.append("stop-on-failure was not observed")
    if lifecycle.get("orphan_processes") != 0:
        failures.append("adapter lifecycle left orphan processes")

    fanout = _mapping(document.get("single_upstream_fanout"))
    if fanout.get("upstream_start_count") != 1:
        failures.append("single upstream was not proven")
    if fanout.get("video_branch_observed") is not True:
        failures.append("fanout video branch was not observed")
    if fanout.get("audio_branch_observed") is not True:
        failures.append("fanout audio branch was not observed")
    if fanout.get("shared_clock_id") in (None, ""):
        failures.append("fanout has no shared clock id")
    if fanout.get("media_pts_derived") is not True:
        failures.append("fanout timing was not derived from media PTS")

    sync = _mapping(document.get("av_sync"))
    threshold = sync.get("drift_threshold_ms")
    measured = sync.get("max_abs_drift_ms")
    pairs = [_mapping(pair) for pair in _sequence(sync.get("paired_marker_pts_seconds"))]
    if int(sync.get("marker_count") or 0) < 2:
        failures.append("AV fixture must contain at least two known markers")
    if len(pairs) != int(sync.get("marker_count") or 0):
        failures.append("AV marker pair count does not match marker_count")
    if not _is_sha256(sync.get("fixture_sha256")):
        failures.append("AV fixture checksum is missing")
    if sync.get("shared_timebase") is not True or sync.get("media_pts_source") is not True:
        failures.append("AV sync was not measured on a shared media-PTS timebase")
    if not isinstance(threshold, (int, float)) or threshold <= 0 or threshold > 100:
        failures.append("AV drift threshold must be in (0, 100] ms")
    if (
        not isinstance(measured, (int, float))
        or not isinstance(threshold, (int, float))
        or measured < 0
        or measured > threshold
    ):
        failures.append("measured AV drift exceeds the declared threshold")
    recomputed_drifts: list[float] = []
    for index, pair in enumerate(pairs):
        audio = pair.get("audio")
        video = pair.get("video")
        drift = pair.get("drift_ms")
        if not all(isinstance(value, (int, float)) for value in (audio, video, drift)):
            failures.append(f"AV marker pair {index} lacks numeric PTS/drift values")
            continue
        recomputed = abs(float(audio) - float(video)) * 1000.0
        recomputed_drifts.append(recomputed)
        if abs(recomputed - abs(float(drift))) > 0.001:
            failures.append(f"AV marker pair {index} drift does not match its PTS values")
        if not isinstance(pair.get("audio_sample_offset"), int):
            failures.append(f"AV marker pair {index} lacks an audio sample offset")
        if not isinstance(pair.get("video_frame_index"), int):
            failures.append(f"AV marker pair {index} lacks a video frame index")
    if recomputed_drifts and isinstance(measured, (int, float)):
        if abs(max(recomputed_drifts) - float(measured)) > 0.001:
            failures.append("declared maximum AV drift does not match marker pairs")

    yaml_section = _mapping(document.get("yaml_adversarial"))
    valid = _mapping(yaml_section.get("valid_template"))
    if valid.get("accepted") is not True or valid.get("shell") is not False:
        failures.append("valid YAML argv template was not safely accepted")
    required_cases = {
        "path_traversal",
        "shell_string",
        "metacharacters",
        "unknown_placeholder",
        "placeholder_in_executable",
        "unknown_field",
    }
    cases = {
        _mapping(case).get("case"): _mapping(case)
        for case in _sequence(yaml_section.get("cases"))
    }
    missing_cases = sorted(required_cases - set(cases))
    if missing_cases:
        failures.append(f"missing YAML adversarial cases: {missing_cases}")
    for name in required_cases:
        case = cases.get(name, {})
        if case.get("safe") is not True or case.get("side_effect_observed") is not False:
            failures.append(f"YAML adversarial case {name} was not proven safe")
        if case.get("outcome") not in {"rejected", "literal_argument"}:
            failures.append(f"YAML adversarial case {name} has no safe outcome")
    return failures


def _validate_mediamtx(document: Mapping[str, Any]) -> list[str]:
    failures: list[str] = _capture_metadata_failures(document)
    binary = _mapping(document.get("binary"))
    execution = _mapping(document.get("execution"))
    fixture = _mapping(document.get("fixture"))
    publisher = _mapping(document.get("publisher"))
    adapter = _mapping(document.get("adapter"))
    observations = _mapping(document.get("observations"))
    cleanup = _mapping(document.get("cleanup"))
    if document.get("actual_execution") is not True:
        failures.append("MediaMTX evidence is declarative, not an actual execution")
    if not str(binary.get("version") or "").startswith("v"):
        failures.append("MediaMTX binary version is missing")
    if binary.get("checksum_verified") is not True:
        failures.append("MediaMTX release checksum was not verified")
    if binary.get("downloaded_by_gate") is not False:
        failures.append("the gate must not silently download MediaMTX")
    if execution.get("local_only") is not True:
        failures.append("MediaMTX E2E must bind only local test interfaces")
    if execution.get("config_generated") is not True:
        failures.append("MediaMTX test config was not generated")
    if execution.get("control_api_ready") is not True:
        failures.append("MediaMTX control API was not ready")
    if execution.get("control_api_path_published") is not True:
        failures.append("MediaMTX control API did not observe the published path")
    if not _is_sha256(fixture.get("sha256")):
        failures.append("synthetic AV fixture checksum is missing")
    if fixture.get("has_video") is not True or fixture.get("has_audio") is not True:
        failures.append("synthetic fixture must contain video and audio")
    if publisher.get("binary") != "ffmpeg" or publisher.get("returncode") != 0:
        failures.append("ffmpeg RTMP publisher did not complete successfully")
    if not str(publisher.get("publish_uri") or "").startswith("rtmp://127.0.0.1:"):
        failures.append("publisher did not use the local MediaMTX RTMP listener")
    if adapter.get("adapter_id") != "mediamtx":
        failures.append("product MediaMTX adapter was not exercised")
    for field in ("start_observed", "plan_valid", "video_branch_observed", "audio_branch_observed"):
        if adapter.get(field) is not True:
            failures.append(f"MediaMTX adapter {field} must be true")
    if adapter.get("upstream_start_count") != 1:
        failures.append("MediaMTX E2E did not prove one upstream start")
    if int(observations.get("video_frames") or 0) < 1:
        failures.append("MediaMTX E2E observed no video frames")
    if int(observations.get("audio_samples") or 0) < 1:
        failures.append("MediaMTX E2E observed no audio samples")
    video_frames = int(observations.get("video_frames") or 0)
    decoded_video_frames = int(observations.get("decoded_video_frames") or 0)
    audio_samples = int(observations.get("audio_samples") or 0)
    timestamped_audio_samples = int(observations.get("timestamped_audio_samples") or 0)
    untimestamped_tail_samples = observations.get("untimestamped_tail_samples")
    tracker = _mapping(observations.get("pts_tracker"))
    if decoded_video_frames < video_frames:
        failures.append("decoded video frame count is below the timestamped frame count")
    if timestamped_audio_samples <= 0 or timestamped_audio_samples > audio_samples:
        failures.append("timestamped audio sample count is outside the decoded sample range")
    if (
        not isinstance(untimestamped_tail_samples, int)
        or untimestamped_tail_samples != audio_samples - timestamped_audio_samples
    ):
        failures.append("untimestamped audio tail does not reconcile decoded/timestamped counts")
    if int(tracker.get("video_frame_count") or 0) != video_frames:
        failures.append("PTS tracker video count does not match observations")
    if int(tracker.get("audio_sample_count") or 0) != timestamped_audio_samples:
        failures.append("PTS tracker audio count does not match observations")
    video_markers = _sequence(observations.get("video_marker_frame_indices"))
    audio_markers = _sequence(observations.get("audio_marker_sample_offsets"))
    if len(video_markers) < 2 or len(audio_markers) < 2:
        failures.append("MediaMTX observations lack decoded AV marker positions")
    if float(observations.get("duration_seconds") or 0) <= 0:
        failures.append("MediaMTX E2E has no observed duration")
    if cleanup.get("adapter_stopped") is not True:
        failures.append("MediaMTX adapter was not stopped")
    if cleanup.get("publisher_stopped") is not True:
        failures.append("RTMP publisher was not stopped")
    if cleanup.get("orphan_processes") != 0:
        failures.append("MediaMTX E2E left orphan processes")
    return failures


def _cross_validate_local_evidence(
    ingest: Mapping[str, Any] | None,
    mediamtx: Mapping[str, Any] | None,
) -> dict[str, Any]:
    failures: list[str] = []
    if ingest is None or mediamtx is None:
        return _check(
            "local_av_evidence_cross_check",
            False,
            {"failures": ["local ingest or MediaMTX evidence is missing"]},
        )
    sync = _mapping(ingest.get("av_sync"))
    fixture = _mapping(mediamtx.get("fixture"))
    observations = _mapping(mediamtx.get("observations"))
    fanout = _mapping(ingest.get("single_upstream_fanout"))
    adapter = _mapping(mediamtx.get("adapter"))
    if sync.get("fixture_sha256") != fixture.get("sha256"):
        failures.append("ingest and MediaMTX evidence use different AV fixtures")
    if ingest.get("captured_at") != mediamtx.get("captured_at"):
        failures.append("ingest and MediaMTX evidence were not captured by the same run")
    if _mapping(ingest.get("producer")) != _mapping(mediamtx.get("producer")):
        failures.append("ingest and MediaMTX evidence have different producers")
    if fanout.get("upstream_start_count") != adapter.get("upstream_start_count"):
        failures.append("single-upstream counts differ between local evidence documents")
    video_markers = set(_sequence(observations.get("video_marker_frame_indices")))
    audio_markers = set(_sequence(observations.get("audio_marker_sample_offsets")))
    for index, pair_value in enumerate(_sequence(sync.get("paired_marker_pts_seconds"))):
        pair = _mapping(pair_value)
        if pair.get("video_frame_index") not in video_markers:
            failures.append(f"paired marker {index} video index was not decoded")
        if pair.get("audio_sample_offset") not in audio_markers:
            failures.append(f"paired marker {index} audio offset was not decoded")
    return _check(
        "local_av_evidence_cross_check",
        not failures,
        {"failures": failures},
    )


def _validate_provider_parity(
    document: Mapping[str, Any],
    *,
    allow_unverifiable_receipt: bool = False,
) -> list[str]:
    failures: list[str] = []
    endpoint = _mapping(document.get("endpoint"))
    gateway = _mapping(document.get("gateway_sdk"))
    gateway_live = _mapping(gateway.get("live_call"))
    parity = _mapping(document.get("normalized_parity"))
    required_envelope = {
        "capability",
        "offering",
        "provider",
        "status",
        "data",
        "events",
        "artifacts",
        "usage",
        "provider_metadata",
        "session",
    }
    blocker = _mapping(document.get("blocker"))
    producer = _mapping(document.get("producer"))
    if (
        producer.get("path") != "scripts/run_phase2_provider_evidence.py"
        or producer.get("sha256") != _sha256(PROVIDER_EVIDENCE_PRODUCER)
        or producer.get("wrapper_substitution") is not False
    ):
        failures.append("provider evidence producer is missing, stale, or substituted")
    no_vision_offering = (
        document.get("status") == "external_blocked"
        and blocker.get("code") == "loc_no_compatible_vision_offering"
    )
    if no_vision_offering:
        receipt_authenticity = _mapping(
            endpoint.get("provider_receipt_authenticity")
        )
        blocker_receipt_authenticity = _mapping(
            blocker.get("provider_receipt_authenticity")
        )
        if (
            blocker.get("catalog_checked") is not True
            or type(blocker.get("compatible_offering_count")) is not int
            or blocker.get("compatible_offering_count") != 0
            or blocker.get("paid_call_attempted") is not False
            or not _is_image_understanding_task(blocker.get("requested_task"))
            or not _is_sha256(blocker.get("catalog_sha256"))
            or not isinstance(blocker.get("observed_at"), str)
            or not blocker.get("observed_at")
            or endpoint.get("real_network") is not False
            or endpoint.get("paid_usage_observed") is not False
            or receipt_authenticity != blocker_receipt_authenticity
            or receipt_authenticity.get("verification_status") != "unavailable"
            or receipt_authenticity.get("verified") is not False
            or receipt_authenticity.get("reason_code")
            != "no_provider_call_attempted"
        ):
            failures.append("LOC no-compatible-vision blocker evidence is incomplete")
    else:
        if (
            endpoint.get("real_network") is not True
            or endpoint.get("paid_usage_observed") is not True
            or endpoint.get("budget_capped") is not True
            or endpoint.get("status") != "completed"
            or endpoint.get("payment_metadata_present") is not True
            or endpoint.get("operation_count") != 1
            or endpoint.get("image_count") != 1
        ):
            failures.append("endpoint provider lacks one completed paid lifecycle")
        failures.extend(
            _paid_vision_proof_failures(
                endpoint.get("paid_vision_proof"),
                "endpoint provider",
            )
        )
        endpoint_proof = _mapping(endpoint.get("paid_vision_proof"))
        if (
            endpoint.get("actual_units") != endpoint_proof.get("actual_units")
            or endpoint.get("max_total_units")
            != endpoint_proof.get("max_total_units")
        ):
            failures.append("endpoint provider units do not reconcile")
        lifecycle = _mapping(endpoint.get("lifecycle"))
        stages = _sequence(lifecycle.get("stages"))
        if (
            lifecycle.get("schema_version") != "livepeer.loc.paid_lifecycle.v1"
            or lifecycle.get("status") != "completed"
            or lifecycle.get("transport")
            != "roboflow_livepeer_blocks.loc_jobs.execute_paid_job"
            or lifecycle.get("wrapper_substitution") is not False
            or canonical_json_sha256(lifecycle) != endpoint.get("lifecycle_sha256")
            or lifecycle.get("paid_vision_proof_sha256")
            != canonical_json_sha256(endpoint_proof)
            or lifecycle.get("job_id") not in _sequence(endpoint.get("job_ids"))
            or lifecycle.get("work_id") not in _sequence(endpoint.get("work_ids"))
            or lifecycle.get("request_id") != endpoint.get("request_id")
            or lifecycle.get("actual_units") != endpoint.get("actual_units")
            or lifecycle.get("max_total_units") != endpoint.get("max_total_units")
            or stages != _sequence(endpoint.get("request_sequence"))
            or len(stages) != 3
        ):
            failures.append("endpoint completed lifecycle is missing or inconsistent")
        for ordinal, stage_name in enumerate(
            ("open_job", "inference", "settlement"),
            1,
        ):
            stage = (
                _mapping(stages[ordinal - 1])
                if len(stages) >= ordinal
                else {}
            )
            if (
                stage.get("ordinal") != ordinal
                or stage.get("stage") != stage_name
                or type(stage.get("http_status")) is not int
                or not 200 <= stage.get("http_status", 0) < 300
                or not _is_sha256(stage.get("response_sha256"))
            ):
                failures.append(f"endpoint lifecycle stage {stage_name} is invalid")
        media = _mapping(endpoint_proof.get("input"))
        input_source = _mapping(endpoint.get("input_source"))
        if (
            input_source.get("kind") != "producer_generated_bounded_image"
            or input_source.get("producer")
            != "scripts/run_phase2_provider_evidence.py:_paid_endpoint_vision"
            or any(
                input_source.get(field) != media.get(field)
                for field in ("sha256", "bytes", "width", "height")
            )
            or lifecycle.get("input_sha256") != media.get("sha256")
        ):
            failures.append("endpoint input has no producer/lifecycle source binding")
        confirmation = _mapping(endpoint.get("spend_cap_confirmation"))
        try:
            confirmation_before_network(
                confirmation,
                producer_started_at=str(lifecycle.get("producer_started_at") or ""),
                now=datetime.fromisoformat(
                    str(lifecycle.get("endpoint_started_at") or "").replace(
                        "Z",
                        "+00:00",
                    )
                ),
            )
        except (ValueError, TypeError):
            failures.append("endpoint spend-cap confirmation was not recorded before network")
        if confirmation != _mapping(lifecycle.get("spend_cap_confirmation")):
            failures.append("lifecycle did not bind the spend-cap confirmation")
        run_confirmation = _mapping(document.get("run_spend_cap_confirmation"))
        gateway_attempted = gateway_live.get("attempted") is True
        if not gateway_attempted and (
            confirmation != run_confirmation
            or document.get("run_producer_started_at")
            != lifecycle.get("producer_started_at")
        ):
            failures.append("provider wrapper substituted spend-cap confirmation")
        if gateway_attempted:
            try:
                confirmation_before_network(
                    run_confirmation,
                    producer_started_at=str(
                        document.get("run_producer_started_at") or ""
                    ),
                    now=datetime.fromisoformat(
                        str(gateway_live.get("captured_at") or "").replace(
                            "Z",
                            "+00:00",
                        )
                    ),
                )
            except (ValueError, TypeError):
                failures.append(
                    "gateway run spend-cap confirmation was not recorded before network"
                )
        receipt_failures = provider_receipt_failures(
            endpoint.get("provider_receipt"),
            "endpoint provider",
        )
        if allow_unverifiable_receipt:
            unsupported = (
                "endpoint provider: no supported cryptographic or independent "
                "LOC receipt verifier exists"
            )
            receipt_failures = [
                value for value in receipt_failures if value != unsupported
            ]
        failures.extend(receipt_failures)
    if gateway.get("implementation_present") is not True:
        failures.append("gateway_sdk implementation is absent")
    if gateway.get("injected_transport_contract_passed") is not True:
        failures.append("gateway_sdk injected transport contract did not pass")
    if gateway.get("signer_envelope_contract_passed") is not True:
        failures.append("gateway_sdk signer envelope contract did not pass")
    if gateway.get("secret_redaction_passed") is not True:
        failures.append("gateway_sdk secret redaction was not proven")
    if set(_sequence(parity.get("required_fields"))) != required_envelope:
        failures.append("normalized envelope field set is not exact")
    if parity.get("schema_equal") is not True or parity.get("semantic_contract_equal") is not True:
        failures.append("endpoint/gateway normalized contract parity failed")
    if parity.get("provider_specific_fields_confined") is not True:
        failures.append("provider-specific fields escaped provider_metadata")
    if document.get("status") == "external_blocked":
        if blocker.get("code") not in {
            "signer_credentials_unprovisioned",
            "loc_no_compatible_vision_offering",
            "loc_provider_receipt_unverifiable",
        }:
            failures.append("external block is not a recognized provider blocker")
        if blocker.get("code") == "signer_credentials_unprovisioned":
            if blocker.get("signer_url_present") is not False:
                failures.append("external-block evidence says signer_url is present")
            if blocker.get("signer_headers_present") is not False:
                failures.append("external-block evidence says signer_headers are present")
            if not str(blocker.get("decision") or "").startswith("decisions/003-"):
                failures.append("external block is not governed by Decision 003")
        if blocker.get("code") == "loc_provider_receipt_unverifiable":
            receipt = _mapping(endpoint.get("provider_receipt"))
            if (
                blocker.get("reason_code")
                != "loc_transport_no_verifiable_lifecycle_receipt"
                or receipt.get("verification_status") != "unavailable"
                or receipt.get("verified") is not False
                or receipt.get("lifecycle_sha256")
                != endpoint.get("lifecycle_sha256")
                or not str(blocker.get("decision") or "").startswith("decisions/013-")
            ):
                failures.append("provider receipt blocker is incomplete")
        if not isinstance(blocker.get("resume_command"), str) or not blocker.get("resume_command"):
            failures.append("external block has no concrete resume command")
    return failures


def _validate_paid_transcription_smoke(
    document: Mapping[str, Any],
) -> list[str]:
    failures: list[str] = []
    input_value = _mapping(document.get("input"))
    execution = _mapping(document.get("execution"))
    settlement = _mapping(document.get("settlement"))
    cap = _mapping(document.get("account_cap_observation"))
    redaction = _mapping(document.get("redaction"))
    if document.get("supplementary_only") is not True:
        failures.append("paid transcription smoke must remain supplementary")
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z",
        str(document.get("captured_at") or ""),
    ):
        failures.append("paid transcription smoke capture timestamp is invalid")
    if (
        input_value.get("kind") != "generated_audio"
        or not _is_sha256(input_value.get("sha256"))
        or int(input_value.get("bytes") or 0) < 1
        or float(input_value.get("duration_seconds") or 0) > 1
        or input_value.get("video_uploaded") is not False
    ):
        failures.append("paid transcription smoke input is not a bounded audio-only fixture")
    if (
        execution.get("provider") != "endpoint"
        or execution.get("capability") != "openai:audio-transcriptions"
        or not isinstance(execution.get("offering"), str)
        or not execution.get("offering")
        or execution.get("status") != "completed"
        or execution.get("operation_count") != 1
        or execution.get("job_count") != 1
        or execution.get("actual_units") != 1
        or execution.get("max_total_units") != 1
        or not all(
            isinstance(execution.get(field), str) and execution.get(field)
            for field in ("job_id", "work_id", "request_id", "opened_at", "closed_at")
        )
    ):
        failures.append("paid transcription smoke execution is not one completed endpoint unit")
    if (
        settlement.get("observed") is not True
        or settlement.get("outcome") != "EXACT"
        or int(settlement.get("billed_value_wei") or 0) < 1
        or int(settlement.get("refund_wei") or 0) < 0
    ):
        failures.append("paid transcription smoke settlement is missing or invalid")
    if cap.get("hard_spend_cap_confirmed") is not False:
        failures.append("paid transcription smoke must not claim an account hard spend cap")
    if (
        redaction.get("response_headers_preserved") is not False
        or redaction.get("credential_material_preserved") is not False
        or redaction.get("transcript_preserved") is not False
        or redaction.get("raw_responses_preserved") is not False
    ):
        failures.append("paid transcription smoke redaction boundary is incomplete")
    return failures


def _gateway_live_check(document: Mapping[str, Any] | None) -> dict[str, Any]:
    if document is None:
        return _check("gateway_sdk_live_parity", False, "provider parity evidence is missing")
    gateway = _mapping(document.get("gateway_sdk"))
    live = _mapping(gateway.get("live_call"))
    blocker = _mapping(document.get("blocker"))
    if blocker.get("code") == "loc_no_compatible_vision_offering":
        return _check(
            "gateway_sdk_live_parity",
            False,
            {
                "failures": [
                    "external blocker: LOC catalog exposes no compatible vision offering"
                ],
                "external_block": blocker,
            },
        )
    required = (
        "real_network",
        "signer_credentials_used",
        "session_reserved",
        "payment_observed",
        "capability_executed",
        "session_cleaned_up",
        "budget_capped",
    )
    failures = [field for field in required if live.get(field) is not True]
    if document.get("status") != "passed":
        failures.append(f"evidence status is {document.get('status')!r}, not 'passed'")
    if gateway.get("provider") != "gateway_sdk":
        failures.append("provider identity is not gateway_sdk")
    if live.get("attempted") is not True or not isinstance(live.get("captured_at"), str):
        failures.append("gateway_sdk live attempt provenance is missing")
    if live.get("transport") != "GatewaySDKProvider+GatewaySDKSessionTransport":
        failures.append("gateway_sdk live proof did not use the production provider transport")
    discovery = _mapping(live.get("dynamic_discovery"))
    if (
        discovery.get("selected_from_live_catalog") is not True
        or not _is_sha256(discovery.get("catalog_sha256"))
        or not discovery.get("capability")
        or not discovery.get("offering")
        or discovery.get("runner_app_present") is not True
    ):
        failures.append("gateway_sdk capability/offering was not selected from live discovery")
    reservation = _mapping(live.get("reservation"))
    if (
        reservation.get("attempted") is not True
        or reservation.get("observed") is not True
        or reservation.get("session_id_present") is not True
    ):
        failures.append("gateway_sdk reservation evidence is incomplete")
    result = _mapping(live.get("result"))
    if (
        result.get("status") != "completed"
        or result.get("normalized_envelope") is not True
        or set(_sequence(result.get("normalized_fields"))) != {
            "capability",
            "offering",
            "provider",
            "status",
            "data",
            "events",
            "artifacts",
            "usage",
            "provider_metadata",
            "session",
        }
    ):
        failures.append("gateway_sdk normalized execution result is incomplete")
    payment = _mapping(live.get("payment"))
    try:
        actual_units = int(payment.get("actual_units") or 0)
        max_units = int(payment.get("max_total_units") or 0)
    except (TypeError, ValueError):
        actual_units = 0
        max_units = 0
    if (
        payment.get("observed") is not True
        or not _sequence(payment.get("evidence_sources"))
        or actual_units < 1
        or max_units != 1
        or actual_units > max_units
    ):
        failures.append("gateway_sdk payment/budget evidence is incomplete")
    failures.extend(
        _paid_vision_proof_failures(
            live.get("paid_vision_proof"),
            "gateway_sdk provider",
        )
    )
    gateway_proof = _mapping(live.get("paid_vision_proof"))
    if (
        actual_units != gateway_proof.get("actual_units")
        or max_units != gateway_proof.get("max_total_units")
    ):
        failures.append("gateway_sdk provider units do not reconcile")
    if gateway_proof.get("provider") != "gateway_sdk":
        failures.append("gateway_sdk paid vision proof has the wrong provider")
    cleanup = _mapping(live.get("cleanup"))
    if cleanup.get("attempted") is not True or cleanup.get("completed") is not True:
        failures.append("gateway_sdk cleanup evidence is incomplete")
    if _mapping(live.get("secret_scan")).get("passed") is not True:
        failures.append("gateway_sdk signer secret scan did not pass")
    return _check(
        "gateway_sdk_live_parity",
        not failures,
        {
            "failures": failures,
            "external_block": _mapping(document.get("blocker")) or None,
        },
    )


def _validate_catalog(document: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    producer = _mapping(document.get("producer"))
    loc = _mapping(document.get("loc"))
    local = _mapping(document.get("runners_toml"))
    merged = _mapping(document.get("merged"))
    raw_catalog_value = loc.get("raw_catalog")
    raw_catalog = _mapping(raw_catalog_value)
    raw_items_value = raw_catalog.get("items")
    raw_items = _sequence(raw_items_value)
    raw_ids: list[str] = []
    capability_names: set[str] = set()
    seen_ids: set[str] = set()
    if not isinstance(raw_catalog_value, dict):
        failures.append("LOC raw catalog document is missing or is not an object")
    if not isinstance(raw_items_value, list) or not raw_items:
        failures.append("LOC raw catalog items must be a non-empty array")
    else:
        for item_index, item_value in enumerate(raw_items):
            if not isinstance(item_value, dict):
                failures.append(f"LOC raw catalog item {item_index} is not an object")
                continue
            item = item_value
            capability = item.get("name")
            if not isinstance(capability, str) or not capability.strip():
                failures.append(f"LOC raw catalog item {item_index} has no capability name")
                continue
            if capability in capability_names:
                failures.append(f"LOC raw catalog repeats capability {capability!r}")
            capability_names.add(capability)
            offerings_value = item.get("offerings")
            if not isinstance(offerings_value, list):
                failures.append(
                    f"LOC raw capability {capability!r} has no offerings array"
                )
                continue
            for offering_index, offering_value in enumerate(offerings_value):
                if not isinstance(offering_value, dict):
                    failures.append(
                        f"LOC raw offering {capability}[{offering_index}] is not an object"
                    )
                    continue
                offering = offering_value
                offering_name = offering.get("id")
                if not isinstance(offering_name, str) or not offering_name.strip():
                    failures.append(
                        f"LOC raw offering {capability}[{offering_index}] has no id"
                    )
                    continue
                offering_id = f"{capability}/{offering_name}"
                if offering_id in seen_ids:
                    failures.append(f"LOC raw catalog repeats offering {offering_id!r}")
                seen_ids.add(offering_id)
                raw_ids.append(offering_id)
    pagination_containers = [raw_catalog]
    for key in ("pagination", "page", "links"):
        value = raw_catalog.get(key)
        if isinstance(value, dict):
            pagination_containers.append(value)
    pagination_advertised = any(
        container.get("has_more") is True
        or container.get("hasNextPage") is True
        or any(
            container.get(key)
            for key in ("next", "next_page", "nextPage", "next_cursor", "nextCursor")
        )
        for container in pagination_containers
    )
    remote_ids = _sequence(loc.get("offering_ids"))
    local_ids = _sequence(local.get("offering_ids"))
    merged_ids = _sequence(merged.get("offering_ids"))
    provenance = _mapping(loc.get("provenance"))
    if (
        producer.get("path") != "scripts/run_phase2_provider_evidence.py"
        or producer.get("sha256") != _sha256(PROVIDER_EVIDENCE_PRODUCER)
        or producer.get("wrapper_substitution") is not False
    ):
        failures.append("catalog evidence producer is missing, stale, or substituted")
    if document.get("real_network") is not True:
        failures.append("LOC catalog was not fetched from the real network")
    if loc.get("http_status") != 200:
        failures.append("LOC /v1/capabilities did not return HTTP 200")
    if loc.get("endpoint_path") != "/v1/capabilities":
        failures.append("catalog evidence did not use /v1/capabilities")
    if loc.get("request_method") != "GET" or loc.get("request_query") != {}:
        failures.append("LOC catalog request was not an unfiltered GET")
    if (
        not _is_sha256(loc.get("response_sha256"))
        or loc.get("response_sha256") != _sha256_json(raw_catalog)
    ):
        failures.append("LOC catalog response checksum does not match the raw document")
    if (
        type(loc.get("offering_count")) is not int
        or loc.get("offering_count") != len(raw_ids)
        or sorted(remote_ids) != sorted(raw_ids)
        or not raw_ids
    ):
        failures.append("declared LOC offerings do not match the raw catalog")
    if (
        provenance.get("source") != "loc"
        or provenance.get("discovery") != "dynamic"
        or provenance.get("unfiltered") is not True
        or provenance.get("pagination_advertised") is not pagination_advertised
        or pagination_advertised
        or provenance.get("raw_item_count") != len(raw_items)
    ):
        failures.append("LOC evidence lacks unfiltered dynamic catalog provenance")
    if not isinstance(loc.get("observed_at"), str) or not loc.get("observed_at"):
        failures.append("LOC catalog observation timestamp is missing")
    if len(set(remote_ids)) != len(remote_ids):
        failures.append("LOC offering ids are not unique")
    if type(local.get("offering_count")) is not int or local.get(
        "offering_count"
    ) != len(local_ids):
        failures.append("runners.toml offering count is inconsistent")
    if type(merged.get("offering_count")) is not int or merged.get(
        "offering_count"
    ) != len(merged_ids):
        failures.append("merged offering count is inconsistent")
    missing_remote = sorted(set(remote_ids) - set(merged_ids))
    missing_local = sorted(set(local_ids) - set(merged_ids))
    if missing_remote:
        failures.append(f"merged catalog dropped remote offerings: {missing_remote}")
    if missing_local:
        failures.append(f"merged catalog dropped runners.toml offerings: {missing_local}")
    if merged.get("dynamic_discovery") is not True:
        failures.append("catalog merge was not dynamic")
    if merged.get("hardcoded_subset") is not False:
        failures.append("catalog still uses a hardcoded subset")
    if merged.get("source_provenance_preserved") is not True:
        failures.append("catalog source provenance was not preserved")
    if merged.get("conflict_policy_tested") is not True:
        failures.append("catalog conflict policy was not tested")
    required_families = {
        "transcription",
        "vision",
        "chat",
        "image-generation",
        "embeddings",
        "tts",
        "transcode",
    }
    families = set(_sequence(merged.get("capability_families")))
    if not required_families.issubset(families):
        failures.append(
            f"catalog capability families missing: {sorted(required_families - families)}"
        )
    return failures


def _validate_provider_catalog_reconciliation(
    provider: Mapping[str, Any],
    catalog: Mapping[str, Any],
    *,
    catalog_file_sha256: str,
) -> list[str]:
    failures: list[str] = []
    loc = _mapping(catalog.get("loc"))
    blocker = _mapping(provider.get("blocker"))
    if blocker.get("code") != "loc_no_compatible_vision_offering":
        endpoint = _mapping(provider.get("endpoint"))
        proof = _mapping(endpoint.get("paid_vision_proof"))
        if not proof:
            return failures
        endpoint_provenance = _mapping(endpoint.get("catalog_provenance"))
        proof_provenance = _mapping(proof.get("catalog_provenance"))
        lifecycle_provenance = _mapping(
            _mapping(endpoint.get("lifecycle")).get("catalog_provenance")
        )
        raw_catalog = _mapping(loc.get("raw_catalog"))
        compatible = CapabilityCatalog(
            provider_name="livepeer-modules",
            raw=raw_catalog,
        ).image_understanding_offerings(
            capability=str(proof.get("capability") or ""),
            offering=str(proof.get("offering") or ""),
        )
        if (
            not endpoint_provenance
            or endpoint_provenance != proof_provenance
            or endpoint_provenance != lifecycle_provenance
            or endpoint_provenance.get("evidence_id") != catalog.get("evidence_id")
            or endpoint_provenance.get("evidence_kind") != "loc_capability_catalog"
            or endpoint_provenance.get("evidence_sha256") != catalog_file_sha256
            or endpoint_provenance.get("response_sha256")
            != loc.get("response_sha256")
            or endpoint_provenance.get("observed_at") != loc.get("observed_at")
            or len(compatible) != 1
        ):
            failures.append(
                "paid endpoint proof does not reconcile to the LOC catalog evidence"
            )
        try:
            observed = datetime.fromisoformat(
                str(endpoint_provenance.get("observed_at") or "").replace(
                    "Z",
                    "+00:00",
                )
            )
            started = datetime.fromisoformat(
                str(endpoint.get("started_at") or "").replace("Z", "+00:00")
            )
            if (
                observed.tzinfo is None
                or started.tzinfo is None
                or not observed <= started
                or (started - observed).total_seconds()
                > CATALOG_SELECTION_MAX_AGE_SECONDS
            ):
                failures.append("paid endpoint catalog selection was stale")
        except ValueError:
            failures.append("paid endpoint catalog freshness timestamps are invalid")
        return failures
    raw_catalog = _mapping(loc.get("raw_catalog"))
    compatible_count = len(
        CapabilityCatalog(
            provider_name="livepeer-modules",
            raw=raw_catalog,
        ).image_understanding_offerings()
    )
    if (
        blocker.get("catalog_evidence_id") != catalog.get("evidence_id")
        or blocker.get("catalog_evidence_sha256") != catalog_file_sha256
        or blocker.get("catalog_sha256") != loc.get("response_sha256")
        or blocker.get("observed_at") != loc.get("observed_at")
        or blocker.get("compatible_offering_count") != compatible_count
    ):
        failures.append(
            "no-compatible-vision blocker does not reconcile to catalog evidence"
        )
    return failures


def _validate_t2(document: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    expected = _sha256(CANONICAL_WORKFLOW)
    workflow = _mapping(document.get("workflow"))
    execution = _mapping(document.get("execution"))
    installed_inference = _mapping(execution.get("installed_inference"))
    session = _mapping(document.get("session"))
    contract = _mapping(document.get("contract_assertions"))
    coverage = {
        _mapping(item).get("tier"): _mapping(item)
        for item in _sequence(document.get("ingest_tier_coverage"))
    }
    if document.get("tier") != "T2" or document.get("real_network") is not True:
        failures.append("Phase 2 E2E is not real-network T2 evidence")
    if not isinstance(document.get("captured_at"), str):
        failures.append("Phase 2 E2E has no source-session capture timestamp")
    if not isinstance(document.get("composed_at"), str):
        failures.append("Phase 2 E2E has no evidence composition timestamp")
    if document.get("human_interaction_required") is not False:
        failures.append("Phase 2 T2 required human interaction")
    if workflow.get("path") != "workflow-packs/meeting-memory/workflow.json":
        failures.append("T2 did not use the canonical meeting-memory workflow")
    if workflow.get("sha256") != expected:
        failures.append("T2 workflow hash does not match the current canonical workflow")
    if workflow.get("stock_sha256") != expected or workflow.get("session_sha256") != expected:
        failures.append("T2 stock/session workflow hashes are not exactly equal")
    if workflow.get("unmodified") is not True:
        failures.append("T2 modified the workflow between stock and session runs")
    for field in (
        "stock_inference_pipeline_ok",
        "session_runtime_ok",
        "real_audio_inference",
        "real_vision_inference",
        "runtime_supervised",
    ):
        if execution.get(field) is not True:
            failures.append(f"T2 execution field {field} must be true")
    if installed_inference.get("name") != "inference":
        failures.append("T2 session did not record the installed inference distribution")
    if installed_inference.get("version") != "1.3.5":
        failures.append("T2 session inference version is not 1.3.5")
    if installed_inference.get("checkout_import") is not False:
        failures.append("T2 session imported inference from a checkout")
    if session.get("session_id") != execution.get("session_id"):
        failures.append("T2 execution/session identifiers differ")
    if session.get("state") != "completed":
        failures.append("T2 durable session did not complete")
    degradation_reasons = _sequence(session.get("degradation_reasons"))
    if session.get("degraded") is True and not degradation_reasons:
        failures.append("T2 degraded session has no degradation reasons")
    for tier in (1, 2, 3):
        row = coverage.get(tier, {})
        if row.get("agent_drivable") is not True or row.get("passed") is not True:
            failures.append(f"T2 ingest tier {tier} was not agent-drivable and passing")
        if not isinstance(row.get("source_type"), str) or not row.get("source_type"):
            failures.append(f"T2 ingest tier {tier} source type is missing")
        if row.get("real_network") is not True:
            failures.append(f"T2 ingest tier {tier} lacks real-network execution")
        if not isinstance(row.get("session_id"), str) or not row.get("session_id"):
            failures.append(f"T2 ingest tier {tier} lacks a live session id")
        if not isinstance(row.get("evidence_id"), str) or not row.get("evidence_id"):
            failures.append(f"T2 ingest tier {tier} lacks a live evidence id")
        if not isinstance(row.get("captured_at"), str) or not row.get("captured_at"):
            failures.append(f"T2 ingest tier {tier} lacks a capture timestamp")
        source = _mapping(row.get("source"))
        expected_source = {1: ("file", "file"), 2: ("command", "command"), 3: ("obs", "obs")}[tier]
        if row.get("source_type") != expected_source[0]:
            failures.append(f"T2 ingest tier {tier} has the wrong source type")
        if source.get("requested_scheme") != expected_source[1]:
            failures.append(f"T2 ingest tier {tier} has the wrong requested source scheme")
        if not _is_sha256(source.get("fixture_sha256")):
            failures.append(f"T2 ingest tier {tier} lacks source fixture provenance")
        if not isinstance(source.get("fixture_bytes"), int) or int(source.get("fixture_bytes") or 0) < 1:
            failures.append(f"T2 ingest tier {tier} source fixture byte count is absent")
        if not {"audio", "video"}.issubset(set(_sequence(source.get("stream_types")))):
            failures.append(f"T2 ingest tier {tier} source fixture is not A/V")
        provenance = _mapping(row.get("provenance"))
        if provenance.get("producer") != "scripts/run_phase2_live_evidence.py":
            failures.append(f"T2 ingest tier {tier} has foreign producer provenance")
        if not _is_sha256(provenance.get("sha256")):
            failures.append(f"T2 ingest tier {tier} provenance checksum is absent")
        if provenance.get("workflow_sha256") != expected:
            failures.append(f"T2 ingest tier {tier} provenance used another workflow")
        if provenance.get("runtime_supervised") is not True:
            failures.append(f"T2 ingest tier {tier} was not runtime-supervised")
        tier_execution = _mapping(row.get("execution"))
        if tier_execution.get("state") != "completed" or tier_execution.get("provider") != "endpoint":
            failures.append(f"T2 ingest tier {tier} execution did not complete through endpoint")
        if tier_execution.get("real_audio_inference") is not True:
            failures.append(f"T2 ingest tier {tier} lacks real audio inference")
        if tier_execution.get("real_vision_inference") is not True:
            failures.append(f"T2 ingest tier {tier} lacks real vision inference")
        tier_budget = _mapping(tier_execution.get("budget"))
        if tier_budget.get("bounded") is not True or tier_budget.get("exceeded") is not False:
            failures.append(f"T2 ingest tier {tier} budget was not bounded and unexceeded")
        paid = _mapping(tier_execution.get("paid_units"))
        for modality in ("audio", "vision"):
            modality_usage = _mapping(paid.get(modality))
            if int(modality_usage.get("actual_units") or 0) < 1:
                failures.append(f"T2 ingest tier {tier} lacks paid {modality} units")
            if modality_usage.get("payment_metadata_present") is not True:
                failures.append(f"T2 ingest tier {tier} lacks {modality} payment metadata")
        failures.extend(
            _paid_vision_proof_failures(
                paid.get("vision"),
                f"T2 ingest tier {tier} vision",
            )
        )
        if _mapping(paid.get("vision")).get("provider") != tier_execution.get(
            "provider"
        ):
            failures.append(f"T2 ingest tier {tier} vision provider does not match")
        ingest = _mapping(row.get("ingest"))
        if ingest.get("adapter_id") != {1: "file", 2: "command", 3: "mediamtx"}[tier]:
            failures.append(f"T2 ingest tier {tier} used the wrong source adapter")
        if ingest.get("original_plan_tier") != tier:
            failures.append(f"T2 ingest tier {tier} original plan tier differs")
        if ingest.get("fanout_adapter_id") != "ffmpeg-fanout":
            failures.append(f"T2 ingest tier {tier} lacks runtime AV fanout")
        if ingest.get("external_upstream_open_count") != 1:
            failures.append(f"T2 ingest tier {tier} lacks one external upstream open")
        if ingest.get("fanout_upstream_open_count") != 1:
            failures.append(f"T2 ingest tier {tier} fanout lacks one upstream open")
        if not isinstance(ingest.get("shared_clock_id"), str) or not str(ingest.get("shared_clock_id")).startswith("sha256:"):
            failures.append(f"T2 ingest tier {tier} lacks a shared clock identity")
        if ingest.get("shared_timebase") is not True or ingest.get("runtime_owned_cleanup") is not True:
            failures.append(f"T2 ingest tier {tier} lacks shared timebase/runtime cleanup proof")
        publisher = _mapping(ingest.get("publisher"))
        if tier == 3:
            if publisher.get("required") is not True or publisher.get("started") is not True:
                failures.append("T2 ingest tier 3 lacks the managed-listener publisher")
            if publisher.get("readiness_observed") is not True:
                failures.append("T2 ingest tier 3 listener never became readable")
        audio_capture = _mapping(row.get("audio"))
        if audio_capture.get("session_id") != row.get("session_id"):
            failures.append(f"T2 ingest tier {tier} audio/session identities differ")
        if int(audio_capture.get("sent_frame_count") or 0) < 1:
            failures.append(f"T2 ingest tier {tier} has no real PCM frames")
        actual_audio = int(audio_capture.get("actual_units") or 0)
        max_audio = int(audio_capture.get("max_total_units") or 0)
        if actual_audio < 1 or max_audio < actual_audio:
            failures.append(f"T2 ingest tier {tier} audio usage is absent or unbounded")
        if audio_capture.get("usage_metadata_present") is not True or audio_capture.get("payment_metadata_present") is not True:
            failures.append(f"T2 ingest tier {tier} audio usage/payment metadata is absent")
        if audio_capture.get("text_present") is not True:
            failures.append(f"T2 ingest tier {tier} audio transcript text is absent")
        if audio_capture.get("shared_clock_id") != ingest.get("shared_clock_id"):
            failures.append(f"T2 ingest tier {tier} audio and ingest clocks differ")
        tier_artifacts = _mapping(row.get("artifacts"))
        records = [_mapping(item) for item in _sequence(tier_artifacts.get("records"))]
        if int(tier_artifacts.get("materialized_count") or 0) != len(records) or not records:
            failures.append(f"T2 ingest tier {tier} artifact records do not reconcile")
        if tier_artifacts.get("checksums_valid") is not True:
            failures.append(f"T2 ingest tier {tier} artifact checksums were not validated")
        for index, record in enumerate(records):
            if not record.get("artifact_id") or not record.get("kind") or not _is_sha256(record.get("sha256")):
                failures.append(f"T2 ingest tier {tier} artifact {index} lacks identity/checksum")
        tier_events = _mapping(row.get("events"))
        if int(tier_events.get("count") or 0) < 1 or tier_events.get("schema_valid") is not True or tier_events.get("ordering_valid") is not True:
            failures.append(f"T2 ingest tier {tier} event contract is incomplete")
        tier_search = _mapping(row.get("search"))
        if int(tier_search.get("document_count") or 0) < 1 or tier_search.get("documents_present") is not True:
            failures.append(f"T2 ingest tier {tier} search contract is incomplete")
        cleanup = _mapping(row.get("cleanup"))
        for cleanup_field in ("runtime_owned", "source_stop_observed", "fanout_stop_observed", "publisher_stop_observed"):
            if cleanup.get(cleanup_field) is not True:
                failures.append(f"T2 ingest tier {tier} cleanup field {cleanup_field} must be true")
        if cleanup.get("orphan_processes") != 0:
            failures.append(f"T2 ingest tier {tier} left orphan processes")
    session_ids = [str(_mapping(coverage.get(tier)).get("session_id") or "") for tier in (1, 2, 3)]
    evidence_ids = [str(_mapping(coverage.get(tier)).get("evidence_id") or "") for tier in (1, 2, 3)]
    if len(set(session_ids)) != 3:
        failures.append("T2 ingest tiers do not have distinct live session ids")
    if len(set(evidence_ids)) != 3:
        failures.append("T2 ingest tiers do not have distinct live evidence ids")
    for field in (
        "events_schema_valid",
        "event_ordering_valid",
        "artifact_manifest_complete",
        "artifact_checksums_valid",
        "usage_metadata_present",
        "payment_metadata_present",
        "budget_enforcement_observed",
        "search_documents_present",
    ):
        if contract.get(field) is not True:
            failures.append(f"T2 product contract field {field} must be true")
    counts = _mapping(document.get("counts"))
    for field in ("events", "artifacts", "search_documents", "work_units"):
        if int(counts.get(field) or 0) < 1:
            failures.append(f"T2 count {field} must be positive")
    artifacts = _sequence(document.get("artifacts"))
    if len(artifacts) != int(counts.get("artifacts") or 0):
        failures.append("T2 artifact records do not match the artifact count")
    for index, artifact in enumerate(artifacts):
        item = _mapping(artifact)
        if not item.get("name") or not _is_sha256(item.get("sha256")):
            failures.append(f"T2 artifact {index} lacks a name/checksum")
        if not item.get("artifact_id") or not item.get("kind"):
            failures.append(f"T2 artifact {index} lacks manifest identity")
        if not isinstance(item.get("bytes"), int) or int(item.get("bytes") or 0) < 1:
            failures.append(f"T2 artifact {index} lacks a positive byte count")
    status_counts = _mapping(session.get("status_counts"))
    if int(status_counts.get("events") or 0) != int(counts.get("events") or 0):
        failures.append("T2 status/event evidence counts differ")
    if int(status_counts.get("search_documents") or 0) != int(
        counts.get("search_documents") or 0
    ):
        failures.append("T2 status/search evidence counts differ")
    materialized = int(session.get("materialized_artifact_count") or 0)
    missing = int(session.get("missing_artifact_count") or 0)
    manifest_count = int(session.get("manifest_artifact_count") or 0)
    if materialized != len(artifacts):
        failures.append("T2 materialized artifact count differs from artifact records")
    if manifest_count != materialized + missing:
        failures.append("T2 manifest count does not reconcile materialized/missing artifacts")
    if int(status_counts.get("artifacts") or 0) != manifest_count:
        failures.append("T2 status/manifest artifact counts differ")
    budget = _mapping(session.get("budget"))
    if budget.get("bounded") is not True or budget.get("exceeded") is not False:
        failures.append("T2 live session budget was not bounded and unexceeded")
    if not any(
        isinstance(budget.get(field), (int, float)) and float(budget.get(field) or 0) > 0
        for field in ("max_duration_seconds", "max_cost_usd", "max_gpu_seconds")
    ):
        failures.append("T2 live session has no positive recorded budget limit")
    return failures


def _load_runtime_audio_evidence() -> tuple[dict[str, Any], Mapping[str, Any] | None]:
    path = EVIDENCE_DIR / "audio-runtime-live.json"
    failures: list[str] = []
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _check(
            "evidence_runtime_audio_live",
            False,
            {"path": str(path.relative_to(REPO_ROOT)), "failures": [str(exc)]},
        ), None
    if not isinstance(document, dict):
        failures.append("runtime audio evidence root must be an object")
        document = {}
    if document.get("schema_version") != "livepeer.phase2_supporting_evidence.v1":
        failures.append("runtime audio evidence schema is not the supporting-evidence schema")
    if document.get("status") != "passed":
        failures.append("runtime audio evidence did not pass")
    if document.get("secret_free") is not True or document.get("real_network") is not True:
        failures.append("runtime audio evidence is not secret-free real-network evidence")
    producer = _mapping(document.get("producer"))
    if producer.get("script") != "scripts/run_phase2_live_evidence.py":
        failures.append("runtime audio evidence was not emitted by the Phase 2 producer")
    if producer.get("mode") != "three_tier_session_runtime_aggregation":
        failures.append("runtime audio evidence was not aggregated from all live tiers")
    if producer.get("workflow_sha256") != _sha256(CANONICAL_WORKFLOW):
        failures.append("runtime audio evidence references another workflow")
    if producer.get("command") != "python3 scripts/run_phase2_live_evidence.py --run-session":
        failures.append("runtime audio evidence lacks the bounded producer command provenance")
    audio = _mapping(document.get("audio"))
    usage = _mapping(document.get("usage"))
    if audio.get("real_pcm_consumer") is not True or int(audio.get("sent_frame_count") or 0) < 1:
        failures.append("runtime audio evidence did not exercise a real PCM consumer")
    actual_units = int(usage.get("actual_units") or 0)
    max_units = int(usage.get("max_total_units") or 0)
    if actual_units < 1 or max_units < actual_units:
        failures.append("runtime audio paid units are absent or exceed the recorded cap")
    if usage.get("usage_metadata_present") is not True:
        failures.append("runtime audio usage metadata is missing")
    if usage.get("payment_metadata_present") is not True:
        failures.append("runtime audio payment metadata is missing")
    sessions = {
        _mapping(row).get("tier"): _mapping(row)
        for row in _sequence(document.get("sessions"))
    }
    if set(sessions) != {1, 2, 3}:
        failures.append("runtime audio evidence does not contain all three ingest tiers")
    summed_frames = 0
    summed_actual = 0
    summed_max = 0
    session_ids: set[str] = set()
    evidence_ids: set[str] = set()
    for tier in (1, 2, 3):
        row = sessions.get(tier, {})
        session_id = row.get("session_id")
        evidence_id = row.get("evidence_id")
        if not isinstance(session_id, str) or not session_id:
            failures.append(f"runtime audio tier {tier} lacks a session id")
        else:
            session_ids.add(session_id)
        if not isinstance(evidence_id, str) or not evidence_id:
            failures.append(f"runtime audio tier {tier} lacks an evidence id")
        else:
            evidence_ids.add(evidence_id)
        frames = int(row.get("sent_frame_count") or 0)
        actual = int(row.get("actual_units") or 0)
        maximum = int(row.get("max_total_units") or 0)
        summed_frames += frames
        summed_actual += actual
        summed_max += maximum
        if frames < 1:
            failures.append(f"runtime audio tier {tier} has no PCM frames")
        if actual < 1 or maximum < actual:
            failures.append(f"runtime audio tier {tier} usage is absent or unbounded")
        if row.get("usage_metadata_present") is not True:
            failures.append(f"runtime audio tier {tier} usage metadata is absent")
        if row.get("payment_metadata_present") is not True:
            failures.append(f"runtime audio tier {tier} payment metadata is absent")
        if row.get("clock_source") != "shared_upstream_pts":
            failures.append(f"runtime audio tier {tier} lacks shared upstream PTS")
        if not isinstance(row.get("shared_clock_id"), str) or not str(row.get("shared_clock_id")).startswith("sha256:"):
            failures.append(f"runtime audio tier {tier} lacks a shared clock id")
        if row.get("source_type") != {1: "file", 2: "command", 3: "obs"}[tier]:
            failures.append(f"runtime audio tier {tier} has the wrong source provenance")
        if not _is_sha256(row.get("source_fixture_sha256")):
            failures.append(f"runtime audio tier {tier} lacks source fixture provenance")
        if not _is_sha256(row.get("provenance_sha256")):
            failures.append(f"runtime audio tier {tier} lacks session provenance checksum")
    if len(session_ids) != 3 or len(evidence_ids) != 3:
        failures.append("runtime audio tiers do not have distinct session/evidence ids")
    if int(audio.get("sent_frame_count") or 0) != summed_frames:
        failures.append("runtime audio aggregate frame count does not reconcile")
    if actual_units != summed_actual or max_units != summed_max:
        failures.append("runtime audio aggregate usage does not reconcile")
    if audio.get("shared_timebase") is not True:
        failures.append("runtime audio aggregate does not assert the shared timebase")
    if audio.get("text_present") is not True:
        failures.append("runtime audio aggregate has no transcript text")
    if document.get("observed_transport") == "loc_http_chunking_fallback":
        if not document.get("fallback_reason"):
            failures.append("runtime audio fallback has no reason")
        if document.get("fallback_primary_session_closed") is not True:
            failures.append("failed realtime payment session was not closed before fallback")
    return _check(
        "evidence_runtime_audio_live",
        not failures,
        {"path": str(path.relative_to(REPO_ROOT)), "failures": failures},
    ), document


def _supporting_evidence_cross_check(
    live: Mapping[str, Any] | None,
    loaded: Mapping[str, Mapping[str, Any] | None],
    audio: Mapping[str, Any] | None,
) -> dict[str, Any]:
    failures: list[str] = []
    if live is None:
        return _check(
            "phase2_live_supporting_evidence",
            False,
            {"failures": ["Phase 2 live evidence is missing"]},
        )
    support = _mapping(live.get("supporting_evidence"))
    specs = (
        ("stock_parity", "workflow_runtime_parity", "workflow-runtime-parity.json"),
        ("local_ingest", "ingest_local_contract", "ingest-local-contract.json"),
        ("mediamtx", "mediamtx_rtmp_e2e", "mediamtx-rtmp-e2e.json"),
        ("provider", "capability_provider_parity", "capability-provider-parity.json"),
    )
    for prefix, kind, filename in specs:
        document = loaded.get(kind)
        path = EVIDENCE_DIR / filename
        if document is None:
            failures.append(f"{prefix}: supporting evidence is unavailable")
            continue
        if support.get(f"{prefix}_id") != document.get("evidence_id"):
            failures.append(f"{prefix}: evidence id does not match the live summary")
        if support.get(f"{prefix}_sha256") != _sha256(path):
            failures.append(f"{prefix}: evidence checksum does not match the live summary")
    audio_path = EVIDENCE_DIR / "audio-runtime-live.json"
    if audio is None:
        failures.append("runtime_audio: supporting evidence is unavailable")
    else:
        if support.get("runtime_audio_id") != audio.get("evidence_id"):
            failures.append("runtime_audio: evidence id does not match the live summary")
        if support.get("runtime_audio_sha256") != _sha256(audio_path):
            failures.append("runtime_audio: evidence checksum does not match the live summary")
    provider = loaded.get("capability_provider_parity")
    catalog = loaded.get("loc_capability_catalog")
    if provider is not None and catalog is not None:
        live_catalog_sha = _mapping(
            _mapping(_mapping(provider.get("gateway_sdk")).get("live_call")).get(
                "dynamic_discovery"
            )
        ).get("catalog_sha256")
        catalog_sha = _mapping(catalog.get("loc")).get("response_sha256")
        if provider.get("status") == "passed" and live_catalog_sha != catalog_sha:
            failures.append(
                "provider: gateway_sdk discovery catalog differs from catalog evidence"
            )
        live_tiers = {
            _mapping(row).get("tier"): _mapping(row)
            for row in _sequence(live.get("ingest_tier_coverage"))
        }
        audio_tiers = {
            _mapping(row).get("tier"): _mapping(row)
            for row in _sequence(audio.get("sessions"))
        }
        for tier in (1, 2, 3):
            live_row = live_tiers.get(tier, {})
            audio_row = audio_tiers.get(tier, {})
            if audio_row.get("session_id") != live_row.get("session_id"):
                failures.append(f"runtime_audio: Tier {tier} session id differs from live evidence")
            if audio_row.get("evidence_id") != live_row.get("evidence_id"):
                failures.append(f"runtime_audio: Tier {tier} evidence id differs from live evidence")
            if audio_row.get("shared_clock_id") != _mapping(live_row.get("ingest")).get("shared_clock_id"):
                failures.append(f"runtime_audio: Tier {tier} shared clock differs from live evidence")
            if audio_row.get("source_fixture_sha256") != _mapping(live_row.get("source")).get("fixture_sha256"):
                failures.append(f"runtime_audio: Tier {tier} source provenance differs from live evidence")
            if audio_row.get("provenance_sha256") != _mapping(live_row.get("provenance")).get("sha256"):
                failures.append(f"runtime_audio: Tier {tier} session provenance differs from live evidence")
    return _check(
        "phase2_live_supporting_evidence",
        not failures,
        {"failures": failures},
    )


def _decisions_and_amendments() -> dict[str, Any]:
    decision_files: dict[int, list[Path]] = {}
    for number in (*range(1, 5), 9, 10, 13):
        decision_files[number] = sorted((REPO_ROOT / "decisions").glob(f"{number:03d}-*.md"))
    failures: list[str] = []
    for number, files in decision_files.items():
        if len(files) != 1:
            failures.append(f"expected exactly one decision {number:03d}, found {len(files)}")
            continue
        text = files[0].read_text(encoding="utf-8").lower()
        for marker in ("context", "choice"):
            if marker not in text:
                failures.append(f"{files[0].name} lacks {marker}")
        if "roadmap" not in text and "spec" not in text:
            failures.append(f"{files[0].name} does not identify governing text touched")
    roadmap = (PROPOSAL_ROOT / "livepeer-agent-media-roadmap.md").read_text(encoding="utf-8")
    spec = (PROPOSAL_ROOT / "livepeer-agent-media-product-spec.md").read_text(encoding="utf-8")
    for number in (3, 4, 9, 10, 13):
        marker = f"Decision {number:03d}"
        if marker not in roadmap:
            failures.append(f"roadmap does not reference {marker}")
        if marker not in spec:
            failures.append(f"product spec does not reference {marker}")
    return _check(
        "decision_records_and_governing_amendments",
        not failures,
        {
            "decisions": {
                f"{number:03d}": [path.name for path in files]
                for number, files in decision_files.items()
            },
            "failures": failures,
        },
    )


def _orientation_docs() -> dict[str, Any]:
    paths = (
        REPO_ROOT / "CLAUDE.md",
        REPO_ROOT / "AGENTS.md",
        WORKSPACE_ROOT / "CLAUDE.md",
        WORKSPACE_ROOT / "AGENTS.md",
    )
    failures: list[str] = []
    details: dict[str, Any] = {}
    for path in paths:
        relative = str(path.relative_to(WORKSPACE_ROOT))
        if not path.is_file():
            failures.append(f"missing {relative}")
            details[relative] = {"exists": False}
            continue
        text = path.read_text(encoding="utf-8")
        phase2 = bool(re.search(r"(?i)\bphase\s*2\b", text))
        canonical = "livepeer-workflow-kit" in text
        ingest = "InferencePipeline" in text and "resolve_source" in text
        details[relative] = {
            "exists": True,
            "phase_2_marker": phase2,
            "canonical_repo": canonical,
            "phase_2_ingest_state": ingest,
        }
        if not (phase2 and canonical and ingest):
            failures.append(f"{relative} is stale for Phase 2")
    return _check("orientation_docs_phase_2", not failures, {"docs": details, "failures": failures})


def _artifact_hygiene() -> dict[str, Any]:
    completed = subprocess.run(
        ["git", "ls-files", "artifacts"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        check=False,
    )
    tracked = completed.stdout.splitlines()
    return _check(
        "artifact_hygiene",
        completed.returncode == 0 and not tracked,
        {"tracked_artifacts": tracked, "git_returncode": completed.returncode},
    )


def _evidence_secret_scan() -> dict[str, Any]:
    findings: list[str] = []
    for path in sorted(EVIDENCE_DIR.glob("*.json")):
        if path.name.endswith(".example.json"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        try:
            value = json.loads(text)
            assert_secret_free(value, path.name)
        except (json.JSONDecodeError, EvidenceTrustError) as exc:
            findings.append(f"{path.name}:{exc}")
    return _check(
        "evidence_secret_scan",
        not findings,
        {"findings": findings if findings else "none"},
    )


def _run_gate() -> dict[str, Any]:
    checks: list[dict[str, Any]] = _phase1_regression()
    checks.extend(
        (
            _run(
                "phase_2_contract_tests",
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    "tests/test_ingest_v2.py",
                    "tests/test_capability_adapters.py",
                    "tests/test_capability_discovery.py",
                    "tests/test_authoring_surface.py",
                    "tests/test_session_runtime.py",
                ],
            ),
            _definition_syntax_checks(),
            _schema_export_smoke(),
            _workflow_source_check(),
        )
    )

    evidence_specs: tuple[
        tuple[
            str,
            str,
            Callable[[Mapping[str, Any]], list[str]],
            tuple[str, ...],
        ],
        ...,
    ] = (
        (
            "workflow-runtime-parity.json",
            "workflow_runtime_parity",
            _validate_workflow_parity,
            ("passed",),
        ),
        (
            "ingest-local-contract.json",
            "ingest_local_contract",
            _validate_ingest_contract,
            ("passed",),
        ),
        (
            "mediamtx-rtmp-e2e.json",
            "mediamtx_rtmp_e2e",
            _validate_mediamtx,
            ("passed",),
        ),
        (
            "capability-provider-parity.json",
            "capability_provider_parity",
            _validate_provider_parity,
            ("passed", "external_blocked"),
        ),
        (
            "loc-capability-catalog.json",
            "loc_capability_catalog",
            _validate_catalog,
            ("passed",),
        ),
        (
            "loc-paid-transcription-smoke.json",
            "paid_transcription_smoke",
            _validate_paid_transcription_smoke,
            ("passed",),
        ),
        (
            "phase2-live-e2e.json",
            "phase2_live_e2e",
            _validate_t2,
            ("passed",),
        ),
    )
    loaded: dict[str, Mapping[str, Any] | None] = {}
    for filename, kind, validator, statuses in evidence_specs:
        evidence_check, document = _load_evidence(
            filename,
            kind,
            validator,
            statuses=statuses,
        )
        checks.append(evidence_check)
        loaded[kind] = document
    provider_document = loaded.get("capability_provider_parity")
    catalog_document = loaded.get("loc_capability_catalog")
    reconciliation_failures = (
        _validate_provider_catalog_reconciliation(
            provider_document,
            catalog_document,
            catalog_file_sha256=_sha256(
                EVIDENCE_DIR / "loc-capability-catalog.json"
            ),
        )
        if provider_document is not None and catalog_document is not None
        else ["provider or catalog evidence is unavailable"]
    )
    checks.append(
        _check(
            "provider_catalog_reconciliation",
            not reconciliation_failures,
            {"failures": reconciliation_failures},
        )
    )
    checks.append(
        _cross_validate_local_evidence(
            loaded.get("ingest_local_contract"),
            loaded.get("mediamtx_rtmp_e2e"),
        )
    )
    audio_check, audio_document = _load_runtime_audio_evidence()
    checks.append(audio_check)
    checks.append(
        _supporting_evidence_cross_check(
            loaded.get("phase2_live_e2e"),
            loaded,
            audio_document,
        )
    )
    checks.append(_gateway_live_check(loaded.get("capability_provider_parity")))
    checks.extend(
        (
            _decisions_and_amendments(),
            _artifact_hygiene(),
            _orientation_docs(),
            _evidence_secret_scan(),
        )
    )
    ok = all(check.get("ok") is True for check in checks)
    return {
        "schema_version": "livepeer.phase_gate.v1",
        "phase": 2,
        "ok": ok,
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the gate JSON document")
    parser.parse_args()
    try:
        result = _run_gate()
    except Exception as exc:  # The gate contract still emits exactly one JSON document.
        result = {
            "schema_version": "livepeer.phase_gate.v1",
            "phase": 2,
            "ok": False,
            "checks": [
                _check(
                    "gate_internal_error",
                    False,
                    {"type": type(exc).__name__, "message": str(exc)},
                )
            ],
        }
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
