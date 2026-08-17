#!/usr/bin/env python3
"""Authoritative cumulative, JSON-assertable Phase 3 gate.

The gate is deliberately evidence-consuming: it never performs paid inference and
never launches an evaluator.  T2 CLI evidence and environmentally isolated T3
evaluator evidence are produced by their dedicated harnesses, then validated here.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

GATE_DIR = Path(__file__).resolve().parent
REPO_ROOT = GATE_DIR.parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
EVIDENCE_DIR = GATE_DIR / "evidence"
PLUGIN_ROOT = REPO_ROOT / "plugins" / "livepeer-agent-media"
GOLDEN_INDEX = REPO_ROOT / "example-workflows" / "index.json"
CLI_ENVELOPE_SCHEMA = REPO_ROOT / "schemas" / "cli" / "cli-envelope.v1.json"
CLI_STREAM_SCHEMA = REPO_ROOT / "schemas" / "cli" / "cli-stream-record.v1.json"

sys.path.insert(0, str(REPO_ROOT))

REQUIRED_COMMANDS = {
    "capabilities",
    "search",
    "resolve-source",
    "build",
    "validate",
    "run",
    "run-session",
    "status",
    "events",
    "artifacts",
    "transcribe",
    "analyze",
    "doctor",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SMALL_IMAGE_MAX_SIDE = 512
SMALL_IMAGE_MAX_BYTES = 1024 * 1024
IMAGE_UNDERSTANDING_SELECTION_METHOD = (
    "livepeer_modules.choose_image_understanding"
)
SECRET_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bAuthorization\b\s*[:=]\s*[\"']?Bearer\s+\S+"),
    re.compile(r"(?i)\b(?:api[_-]?key|signer_headers)\b\s*[:=]\s*[\"'](?!REDACTED)"),
)
SOURCE_TYPE_FRAGMENTS = (
    "source",
    "capture",
    "vdo",
    "rtmp_ingest",
    "audio_input",
    "microphone",
)


def _check(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _sequence(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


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


def _no_compatible_vision_blocker_failures(
    value: Mapping[str, Any],
) -> list[str] | None:
    if value.get("status") != "external_blocked":
        return None
    blocker = _mapping(value.get("blocker"))
    if (
        blocker.get("code") != "loc_no_compatible_vision_offering"
        or blocker.get("catalog_checked") is not True
        or not _is_sha256(blocker.get("catalog_sha256"))
        or not _is_image_understanding_task(blocker.get("requested_task"))
        or type(blocker.get("compatible_offering_count")) is not int
        or blocker.get("compatible_offering_count") != 0
        or blocker.get("paid_call_attempted") is not False
        or not _is_timestamp(blocker.get("observed_at"))
    ):
        return ["invalid LOC no-compatible-vision external blocker"]
    return ["external blocker: LOC catalog exposes no compatible vision offering"]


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
    return failures


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(name: str, argv: list[str], *, cwd: Path = REPO_ROOT, timeout: int = 600) -> dict[str, Any]:
    completed = subprocess.run(
        argv,
        cwd=cwd,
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
        "stdout_tail": completed.stdout[-3000:],
        "stderr_tail": completed.stderr[-3000:],
    }


def _phase2_regression() -> list[dict[str, Any]]:
    completed = subprocess.run(
        [sys.executable, "gates/phase-2/run.py", "--json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=900,
        check=False,
    )
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return [
            _check(
                "phase_2_regression",
                False,
                {
                    "returncode": completed.returncode,
                    "error": f"invalid Phase 2 gate JSON: {exc}",
                    "stdout_tail": completed.stdout[-2000:],
                    "stderr_tail": completed.stderr[-2000:],
                },
            )
        ]
    child_checks = _sequence(document.get("checks"))
    inherited = [
        {
            "name": str(_mapping(item).get("name") or ""),
            "ok": _mapping(item).get("ok") is True,
        }
        for item in child_checks
    ]
    return [
        _check(
            "phase_2_regression",
            completed.returncode == 0 and document.get("ok") is True,
            {
                "returncode": completed.returncode,
                "phase": document.get("phase"),
                "failed": [item["name"] for item in inherited if not item["ok"]],
            },
        )
    ]


def _cli_inventory() -> dict[str, Any]:
    failures: list[str] = []
    available: set[str] = set()
    try:
        import argparse as _argparse
        from livepeer_roboflow.cli import build_parser

        parser = build_parser()
        for action in parser._actions:
            if isinstance(action, _argparse._SubParsersAction):
                available.update(action.choices)
    except Exception as exc:
        failures.append(f"{type(exc).__name__}: {exc}")
    missing = sorted(REQUIRED_COMMANDS - available)
    if missing:
        failures.append(f"missing commands: {missing}")
    return _check(
        "cli_verb_inventory",
        not failures,
        {"available": sorted(available), "required": sorted(REQUIRED_COMMANDS), "failures": failures},
    )


def _cli_schema_contract() -> dict[str, Any]:
    failures: list[str] = []
    schemas: dict[str, Any] = {}
    for path in (CLI_ENVELOPE_SCHEMA, CLI_STREAM_SCHEMA):
        relative = str(path.relative_to(REPO_ROOT))
        if not path.is_file():
            failures.append(f"missing {relative}")
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            failures.append(f"{relative}: {exc}")
            continue
        schemas[relative] = value.get("$id") or value.get("title")
    if CLI_ENVELOPE_SCHEMA.is_file():
        envelope = json.loads(CLI_ENVELOPE_SCHEMA.read_text(encoding="utf-8"))
        required = set(_sequence(envelope.get("required")))
        missing = {"schema_version", "command", "ok", "result", "error"} - required
        if missing:
            failures.append(f"CLI envelope schema missing required fields: {sorted(missing)}")
    return _check("cli_exported_schemas", not failures, {"schemas": schemas, "failures": failures})


def _walk_types(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        if isinstance(value.get("type"), str):
            yield value["type"]
        for child in value.values():
            yield from _walk_types(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_types(child)


def _golden_workflows() -> dict[str, Any]:
    failures: list[str] = []
    rows: list[dict[str, Any]] = []
    if not GOLDEN_INDEX.is_file():
        return _check(
            "golden_workflows",
            False,
            {"failures": ["missing example-workflows/index.json"], "workflows": []},
        )
    try:
        index = json.loads(GOLDEN_INDEX.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return _check("golden_workflows", False, {"failures": [str(exc)], "workflows": []})
    entries = _sequence(index.get("patterns"))
    if not entries:
        failures.append("golden index has no workflows")
    for entry in entries:
        item = _mapping(entry)
        name = str(item.get("id") or "")
        relative = str(item.get("workflow_path") or "")
        path = (REPO_ROOT / relative).resolve()
        if not name or not relative or not path.is_file():
            failures.append(f"invalid golden entry {dict(item)}")
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            failures.append(f"{relative}: {exc}")
            continue
        types = sorted(set(_walk_types(value)))
        active_sources = [
            block_type
            for block_type in types
            if any(fragment in block_type.lower() for fragment in SOURCE_TYPE_FRAGMENTS)
        ]
        if active_sources:
            failures.append(f"{relative}: source/capture blocks present: {active_sources}")
        expected = item.get("sha256")
        actual = _sha256(path)
        if expected != actual:
            failures.append(f"{relative}: stale sha256")
        rows.append({"name": name, "path": relative, "sha256": actual, "types": types})
    return _check("golden_workflows", not failures, {"workflows": rows, "failures": failures})


def _plugin_contract() -> dict[str, Any]:
    failures: list[str] = []
    manifest_path = PLUGIN_ROOT / ".codex-plugin" / "plugin.json"
    if not manifest_path.is_file():
        return _check("plugin_artifact", False, {"failures": ["missing plugin manifest"]})
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return _check("plugin_artifact", False, {"failures": [str(exc)]})
    required_paths = (
        ("name",),
        ("version",),
        ("description",),
        ("author", "name"),
        ("interface", "displayName"),
        ("interface", "shortDescription"),
        ("interface", "longDescription"),
        ("interface", "developerName"),
        ("interface", "category"),
    )
    for path in required_paths:
        value: Any = manifest
        for key in path:
            value = _mapping(value).get(key)
        if value in (None, "", [], {}):
            failures.append(f"manifest missing {'.'.join(path)}")
    if manifest.get("name") != PLUGIN_ROOT.name:
        failures.append("plugin folder and manifest name differ")
    for forbidden in ("mcpServers", "apps", "hooks"):
        if forbidden in manifest:
            failures.append(f"deferred/unsupported manifest field present: {forbidden}")
    skills_path = PLUGIN_ROOT / str(manifest.get("skills") or "").removeprefix("./")
    skill_files = sorted(skills_path.rglob("SKILL.md")) if skills_path.is_dir() else []
    if not skill_files:
        failures.append("plugin contains no discoverable SKILL.md")
    banned: list[str] = []
    for path in skill_files:
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for token in ("livepeer-poc", "docker compose up", "start the model container"):
            if token in text:
                banned.append(f"{path.relative_to(PLUGIN_ROOT)}:{token}")
    if banned:
        failures.append(f"skill contains obsolete instructions: {banned}")
    launcher = PLUGIN_ROOT / "scripts" / "livepeer-cli"
    if not launcher.is_file() or not launcher.stat().st_mode & 0o111:
        failures.append("plugin CLI launcher is missing or not executable")
    archive_detail: dict[str, Any] = {}
    if not failures:
        with tempfile.TemporaryDirectory(prefix="phase3-plugin-") as raw:
            output_dir = Path(raw) / "dist"
            built = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "scripts" / "build_phase3_plugin.py"),
                    "--output-dir",
                    str(output_dir),
                ],
                cwd=REPO_ROOT,
                text=True,
                capture_output=True,
                timeout=300,
                check=False,
            )
            if built.returncode != 0:
                failures.append(f"combined plugin build failed: {built.stderr[-1200:]}")
                payload: Mapping[str, Any] = {}
            else:
                try:
                    parsed = json.loads(built.stdout)
                    payload = _mapping(parsed)
                except json.JSONDecodeError as exc:
                    failures.append(f"combined plugin build emitted invalid JSON: {exc}")
                    payload = {}
            archive_path = Path(str(payload.get("archive") or ""))
            if not archive_path.is_file():
                failures.append("combined plugin archive is missing")
                names: set[str] = set()
                metadata: Mapping[str, Any] = {}
                embedded_wheels: list[str] = []
            else:
                try:
                    from scripts.build_phase3_plugin import extract_plugin_bundle

                    extraction = Path(raw) / "extracted"
                    bundle = extract_plugin_bundle(archive_path, extraction)
                    metadata = bundle.metadata
                    with zipfile.ZipFile(archive_path) as archive:
                        names = set(archive.namelist())
                    embedded_wheels = [
                        path.relative_to(bundle.plugin).as_posix()
                        for path in bundle.plugin.rglob("*.whl")
                        if path.is_file()
                    ]
                except Exception as exc:  # noqa: BLE001 - gate must report artifact defects
                    failures.append(f"combined plugin archive is invalid: {exc}")
                    names = set()
                    metadata = {}
                    embedded_wheels = []
            required = {
                f"{PLUGIN_ROOT.name}/.codex-plugin/plugin.json",
                f"{PLUGIN_ROOT.name}/scripts/livepeer-cli",
                f"{PLUGIN_ROOT.name}/skills/livepeer-workflow-construction/SKILL.md",
                f"{PLUGIN_ROOT.name}/bundle-manifest.json",
            }
            missing = sorted(required - names)
            if missing:
                failures.append(f"plugin archive missing files: {missing}")
            if len(embedded_wheels) != 1 or not embedded_wheels[0].startswith("wheels/"):
                failures.append(
                    f"plugin archive must contain exactly one wheel under wheels/: {embedded_wheels}"
                )
            if metadata.get("schema_version") != "livepeer.plugin_bundle.v1":
                failures.append("plugin archive has an invalid bundle manifest")
            archive_detail = {
                "archive": archive_path.name,
                "archive_sha256": _sha256(archive_path) if archive_path.is_file() else None,
                "wheel": embedded_wheels[0] if len(embedded_wheels) == 1 else None,
                "wheel_sha256": _mapping(metadata.get("wheel")).get("sha256"),
                "bundle_manifest": metadata,
                "missing": missing,
            }
    return _check(
        "plugin_artifact",
        not failures,
        {
            "manifest": str(manifest_path.relative_to(REPO_ROOT)),
            "skills": [str(path.relative_to(REPO_ROOT)) for path in skill_files],
            **archive_detail,
            "failures": failures,
        },
    )


def _wheel_install_smoke() -> dict[str, Any]:
    failures: list[str] = []
    detail: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="phase3-wheel-") as raw:
        root = Path(raw)
        dist = root / "dist"
        build_environment = os.environ.copy()
        build_environment["SOURCE_DATE_EPOCH"] = "315532800"
        build_environment["PYTHONHASHSEED"] = "0"
        build = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--no-build-isolation",
                "--wheel-dir",
                str(dist),
                ".",
            ],
            cwd=REPO_ROOT,
            env=build_environment,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if build.returncode != 0:
            return _check(
                "installed_artifact_smoke",
                False,
                {
                    "failures": ["wheel build failed"],
                    "build_command": "pip wheel --no-deps --no-build-isolation",
                    "stdout_tail": build.stdout[-1000:],
                    "stderr_tail": build.stderr[-2000:],
                },
            )
        wheels = sorted(dist.glob("*.whl"))
        if len(wheels) != 1:
            return _check(
                "installed_artifact_smoke",
                False,
                {"failures": [f"expected one wheel, found {len(wheels)}"]},
            )
        wheel = wheels[0]
        target = root / "installed"
        install = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--target",
                str(target),
                str(wheel),
            ],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if install.returncode != 0:
            failures.append("wheel install failed")
        env = {
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": str(target),
            "PYTHONNOUSERSITE": "1",
        }
        smoke = subprocess.run(
            [
                sys.executable,
                "-m",
                "livepeer_roboflow",
                "version",
                "--json",
            ],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        if smoke.returncode != 0:
            failures.append("installed CLI version smoke failed")
        else:
            try:
                payload = json.loads(smoke.stdout)
            except json.JSONDecodeError as exc:
                failures.append(f"installed CLI emitted invalid JSON: {exc}")
            else:
                if payload.get("schema_version") != "livepeer.cli.v1" or payload.get("ok") is not True:
                    failures.append("installed CLI did not emit livepeer.cli.v1 success envelope")
        with zipfile.ZipFile(wheel) as archive:
            names = set(archive.namelist())
        required_fragments = (
            "workflow-packs/meeting-memory/workflow.json",
            "example-workflows/index.json",
            "schemas/cli/cli-envelope.v1.json",
            "skills/livepeer-workflow-construction/SKILL.md",
        )
        missing_fragments = [
            fragment for fragment in required_fragments if not any(name.endswith(fragment) for name in names)
        ]
        if missing_fragments:
            failures.append(f"wheel missing resources: {missing_fragments}")
        detail = {
            "wheel": wheel.name,
            "sha256": _sha256(wheel),
            "build_command": "pip wheel --no-deps --no-build-isolation",
            "checkout_on_sys_path": False,
            "cwd": str(root),
            "missing_resources": missing_fragments,
            "install_stderr_tail": install.stderr[-1000:],
            "stderr_tail": smoke.stderr[-1000:],
        }
    return _check("installed_artifact_smoke", not failures, {**detail, "failures": failures})


def _load_evidence(filename: str, kind: str) -> tuple[dict[str, Any], Mapping[str, Any]]:
    path = EVIDENCE_DIR / filename
    failures: list[str] = []
    value: Mapping[str, Any] = {}
    if not path.is_file():
        failures.append("missing evidence")
    else:
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            value = parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError as exc:
            failures.append(str(exc))
    if value:
        if value.get("schema_version") != "livepeer.phase3_evidence.v1":
            failures.append("invalid schema_version")
        if value.get("evidence_kind") != kind:
            failures.append(f"evidence_kind must be {kind}")
        if value.get("status") not in {"passed", "external_blocked"}:
            failures.append("status must be passed")
        if value.get("secret_free") is not True:
            failures.append("secret_free must be true")
    return (
        _check(
            f"evidence_{kind}",
            not failures,
            {"path": str(path.relative_to(REPO_ROOT)), "failures": failures},
        ),
        value,
    )


def _validate_t2(value: Mapping[str, Any]) -> list[str]:
    blocker_failures = _no_compatible_vision_blocker_failures(value)
    if blocker_failures is not None:
        return blocker_failures
    failures: list[str] = []
    if value.get("tier") != "T2" or value.get("real_network") is not True:
        failures.append("CLI evidence must be real-network T2")
    if value.get("human_interaction_required") is not False:
        failures.append("T2 CLI run required human interaction")
    commands = {
        str(_mapping(row).get("command")): _mapping(row)
        for row in _sequence(value.get("commands"))
    }
    for command in sorted(REQUIRED_COMMANDS):
        row = commands.get(command, {})
        if row.get("ok") is not True:
            failures.append(f"{command}: live command did not pass")
        if row.get("schema_version") != "livepeer.cli.v1":
            failures.append(f"{command}: stable JSON envelope not observed")
    follow = _mapping(_mapping(commands.get("events")).get("observations")).get("follow")
    follow = _mapping(follow)
    if (
        follow.get("mode") != "follow"
        or follow.get("schema_version") != "livepeer.cli.event.v1"
        or int(follow.get("record_count") or 0) < 1
        or follow.get("sequences_contiguous") is not True
        or follow.get("single_session") is not True
        or follow.get("real_network_session") is not True
    ):
        failures.append(
            "events: live --follow versioned NDJSON proof is missing or invalid"
        )
    contract = _mapping(value.get("product_contract"))
    for field in (
        "session_completed",
        "events_present",
        "artifacts_present",
        "checksums_valid",
        "search_present",
        "usage_present",
        "payment_present",
        "budget_enforcement_observed",
        "events_follow_present",
    ):
        if contract.get(field) is not True:
            failures.append(f"product contract missing {field}")
    direct = _mapping(value.get("direct_helpers"))
    for name in ("transcribe", "analyze"):
        row = _mapping(direct.get(name))
        if row.get("real_network") is not True or int(row.get("actual_units") or 0) < 1:
            failures.append(f"{name}: real paid bounded inference absent")
    analyze = _mapping(direct.get("analyze"))
    analyze_proof = _mapping(analyze.get("paid_vision_proof"))
    failures.extend(
        _paid_vision_proof_failures(
            analyze_proof,
            "analyze helper",
        )
    )
    if (
        analyze.get("actual_units") != analyze_proof.get("actual_units")
        or analyze.get("max_total_units") != analyze_proof.get("max_total_units")
    ):
        failures.append("analyze helper units do not reconcile")
    if analyze.get("provider") != analyze_proof.get("provider"):
        failures.append("analyze helper provider does not reconcile")
    session_vision = _mapping(value.get("session_paid_vision_proofs"))
    for command in ("run", "run-session"):
        proof = _mapping(session_vision.get(command))
        failures.extend(
            _paid_vision_proof_failures(
                proof,
                f"{command} session",
            )
        )
        if proof.get("operation") != command:
            failures.append(f"{command} session vision operation does not reconcile")
    return failures


def _validate_t3(
    value: Mapping[str, Any],
    *,
    expected_bundle_sha256: Any,
) -> list[str]:
    failures: list[str] = []
    if value.get("tier") != "T3" or value.get("human_interaction_required") is not False:
        failures.append("blind evaluator evidence is not automated T3")
    environment = _mapping(value.get("environment"))
    for field in (
        "isolated_environment",
        "packaged_artifact_only",
        "plugin_installed",
    ):
        if environment.get(field) is not True:
            failures.append(f"evaluator environment missing {field}")
    if environment.get("repo_checkout_present") is not False:
        failures.append("evaluator environment exposed a repo checkout")
    if environment.get("repo_path_on_sys_path") is not False:
        failures.append("evaluator Python path exposed the repo")
    observed_bundle_sha256 = environment.get("plugin_bundle_sha256")
    if not _is_sha256(expected_bundle_sha256):
        failures.append("current reproducible plugin bundle checksum is unavailable")
    elif observed_bundle_sha256 != expected_bundle_sha256:
        failures.append(
            "blind evaluator plugin bundle checksum does not match the current "
            "reproducibly built artifact"
        )
    task = _mapping(value.get("task"))
    if task.get("canonical_prompt") is not True or task.get("success") is not True:
        failures.append("canonical blind prompt did not succeed")
    if task.get("product_surface_only") is not True:
        failures.append("blind evaluator used a non-product command surface")
    execution_provider = task.get("execution_provider")
    if execution_provider == "runner":
        if environment.get("credentials_provided") is not False:
            failures.append("runner evaluator received provider credentials")
        if environment.get("credential_environment_clear") is not True:
            failures.append("runner evaluator credential environment was not clear")
        if not _is_sha256(environment.get("audio_runner_url_sha256")):
            failures.append("runner evaluator lacks the configured audio runner URL hash")
        if not _is_sha256(environment.get("vision_runner_url_sha256")):
            failures.append("runner evaluator lacks the configured vision runner URL hash")
        if task.get("paid_execution") is not False:
            failures.append("runner evaluator is incorrectly marked paid")
        runner_asr = _mapping(task.get("runner_asr"))
        if (
            runner_asr.get("validated") is not True
            or runner_asr.get("transport") != "bounded_http_at_eof"
            or runner_asr.get("api_endpoint") != "/v1/audio/transcriptions"
            or runner_asr.get("recorded") is not False
            or runner_asr.get("timing_validated") is not True
            or not str(runner_asr.get("model_identity") or "").strip()
            or any(
                marker in str(runner_asr.get("model_identity") or "").lower()
                for marker in ("fake", "mock", "placeholder", "synthetic")
            )
            or int(runner_asr.get("segment_count") or 0) < 1
            or int(runner_asr.get("word_count") or 0) < 1
            or float(runner_asr.get("sent_audio_seconds") or 0) <= 0
            or int(runner_asr.get("actual_units") or 0) < 1
            or runner_asr.get("cost_usd") != 0.0
            or runner_asr.get("source_materialization_count") != 1
            or runner_asr.get("paid_job_ids_present") is not False
            or runner_asr.get("paid_work_ids_present") is not False
            or runner_asr.get("artifact_names") != [
                "transcript-events.jsonl",
                "transcript-result.json",
                "transcript.txt",
            ]
        ):
            failures.append("runner evaluator lacks genuine Decision 012 ASR proof")
    elif environment.get("credentials_provided") is not True:
        failures.append("production evaluator environment missing credentials_provided")
    report = _mapping(value.get("report"))
    for field in ("steps", "ambiguities", "errors", "recovery", "turns", "elapsed_seconds"):
        if field not in report:
            failures.append(f"evaluator report missing {field}")
    producer = _mapping(report.get("producer_validation"))
    if producer.get("product_surface_only") is not True:
        failures.append("producer-observed product command validation is missing")
    if producer.get("artifact_manifest_correlated") is not True:
        failures.append("producer-observed artifact-manifest correlation is missing")
    if not _sequence(producer.get("commands")):
        failures.append("producer-observed command transcript is missing")
    artifacts = _sequence(value.get("artifacts"))
    if not artifacts:
        failures.append("blind evaluator produced no artifacts")
    for index, item in enumerate(artifacts):
        row = _mapping(item)
        if (
            not row.get("artifact_id")
            or not row.get("kind")
            or not row.get("name")
            or not row.get("path")
            or not isinstance(row.get("bytes"), int)
            or row.get("bytes") <= 0
            or not _is_sha256(row.get("sha256"))
            or row.get("verified") is not True
        ):
            failures.append(
                f"evaluator artifact {index} lacks manifest identity/path/verified checksum"
            )
    if execution_provider == "runner":
        observed_artifacts = sorted(
            (str(_mapping(item).get("name") or ""), str(_mapping(item).get("kind") or ""))
            for item in artifacts
        )
        expected_artifacts = sorted(
            (
                ("transcript-events.jsonl", "transcript"),
                ("transcript.txt", "transcript_text"),
                ("transcript-result.json", "transcript_result"),
            )
        )
        if observed_artifacts != expected_artifacts:
            failures.append("runner evaluator did not produce exactly three transcript artifacts")
    return failures


def _orientation_docs() -> dict[str, Any]:
    failures: list[str] = []
    paths = (
        WORKSPACE_ROOT / "AGENTS.md",
        WORKSPACE_ROOT / "CLAUDE.md",
        REPO_ROOT / "AGENTS.md",
        REPO_ROOT / "CLAUDE.md",
        REPO_ROOT / "README.md",
    )
    for path in paths:
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for marker in ("phase 3", "skill", "cli", "auto-clipper", "meeting-memory"):
            if marker not in text:
                failures.append(f"{path}: missing {marker}")
        if "mcp" not in text or "defer" not in text:
            failures.append(f"{path}: deferred MCP boundary is not explicit")
    decision = REPO_ROOT / "decisions" / "009-vision-model-agnostic-image-first-proofs.md"
    if not decision.is_file():
        failures.append("Decision 009 is missing")
    else:
        text = decision.read_text(encoding="utf-8", errors="replace").lower()
        for marker in ("model-agnostic", "image-first", "text-only", "image-generation"):
            if marker not in text:
                failures.append(f"{decision}: missing {marker}")
    return _check("phase_3_orientation_docs", not failures, {"failures": failures})


def _no_mcp_server() -> dict[str, Any]:
    findings: list[str] = []
    for path in REPO_ROOT.iterdir():
        if "mcp" in path.name.lower() and path.name not in {".mypy_cache"}:
            findings.append(path.name)
    manifest = PLUGIN_ROOT / ".codex-plugin" / "plugin.json"
    if manifest.is_file() and "mcpServers" in json.loads(manifest.read_text(encoding="utf-8")):
        findings.append("plugin.json:mcpServers")
    return _check("mcp_server_deferred", not findings, {"findings": findings or "none"})


def _evidence_secret_scan() -> dict[str, Any]:
    findings: list[str] = []
    for path in sorted(EVIDENCE_DIR.glob("*.json")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(f"{path.name}:{pattern.pattern}")
    return _check("evidence_secret_scan", not findings, {"findings": findings or "none"})


def _run_gate() -> dict[str, Any]:
    checks = _phase2_regression()
    plugin_check = _plugin_contract()
    checks.extend(
        (
            _run("phase_3_full_tests", [sys.executable, "-m", "pytest", "-q", "tests", "workflow-packs"]),
            _run(
                "phase_3_compile",
                [
                    sys.executable,
                    "-m",
                    "compileall",
                    "-q",
                    "livepeer_roboflow",
                    "roboflow_livepeer_blocks",
                    "scripts",
                    "tests",
                    "gates/phase-3",
                ],
            ),
            _cli_inventory(),
            _cli_schema_contract(),
            _golden_workflows(),
            plugin_check,
            _wheel_install_smoke(),
        )
    )
    t2_check, t2 = _load_evidence("cli-live-e2e.json", "cli_live_e2e")
    if not t2_check["detail"]["failures"]:
        failures = _validate_t2(t2)
        t2_check = _check(t2_check["name"], not failures, {**t2_check["detail"], "failures": failures})
    checks.append(t2_check)
    t3_check, t3 = _load_evidence("blind-evaluator.json", "blind_evaluator")
    if not t3_check["detail"]["failures"]:
        failures = _validate_t3(
            t3,
            expected_bundle_sha256=_mapping(plugin_check.get("detail")).get(
                "archive_sha256"
            ),
        )
        t3_check = _check(t3_check["name"], not failures, {**t3_check["detail"], "failures": failures})
    checks.append(t3_check)
    checks.extend((_orientation_docs(), _no_mcp_server(), _evidence_secret_scan()))
    return {
        "schema_version": "livepeer.phase_gate.v1",
        "phase": 3,
        "ok": all(check.get("ok") is True for check in checks),
        "checks": checks,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the gate JSON document")
    parser.parse_args()
    try:
        result = _run_gate()
    except Exception as exc:
        result = {
            "schema_version": "livepeer.phase_gate.v1",
            "phase": 3,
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
