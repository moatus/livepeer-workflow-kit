#!/usr/bin/env python3
"""Authoritative cumulative, JSON-assertable Phase 4 gate.

The gate consumes previously generated T2/T3 evidence and never performs paid
inference, downloads a recording, publishes media, or launches an evaluator.
It preserves Phase 3's cumulative result as an inherited check while reporting
Phase 4-specific readiness separately.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlparse

import yaml
import jsonschema

GATE_DIR = Path(__file__).resolve().parent
REPO_ROOT = GATE_DIR.parents[1]
EVIDENCE_DIR = GATE_DIR / "evidence"
PACK_ROOT = REPO_ROOT / "workflow-packs" / "auto-clipper"
GOLDEN_INDEX = REPO_ROOT / "example-workflows" / "index.json"
CANONICAL_SKILL = REPO_ROOT / "skills" / "livepeer-auto-clipper"
PLUGIN_ROOT = REPO_ROOT / "plugins" / "livepeer-agent-media"
PLUGIN_SKILL = PLUGIN_ROOT / "skills" / "livepeer-auto-clipper"

sys.path.insert(0, str(REPO_ROOT))

CHECKSUM_RE = re.compile(r"^(?:sha256:)?[0-9a-f]{64}$")
SECRET_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bAuthorization\b\s*[:=]\s*[\"']?Bearer\s+\S+"),
    re.compile(r"(?i)\b(?:api[_-]?key|signer_headers)\b\s*[:=]\s*[\"'](?!REDACTED)"),
)
REQUIRED_ARTIFACT_KINDS = {
    "execution_proof",
    "transcript_words",
    "ranked_moments",
    "clips_manifest",
    "publish_manifest",
}
REQUIRED_EVENT_ORDER = (
    "clip.selected",
    "clip.rendered",
    "publish.ready",
)
REQUIRED_STAGES = {"transcribe", "rank", "render", "publish"}
REQUIRED_BLIND_ARTIFACT_KINDS = {
    "vertical_clip",
    "caption_sidecar",
    "transcript_words",
    "ranked_moments",
    "clips_manifest",
    "publish_manifest",
    "execution_proof",
}
BLIND_SESSION_ARTIFACT_KINDS = {
    "vertical_clip": "captioned_clip",
    "caption_sidecar": "clip_captions",
    "transcript_words": "transcript_words",
    "ranked_moments": "ranked_moments",
    "clips_manifest": "clips_manifest",
    "publish_manifest": "publish_manifest",
    "execution_proof": "execution_proof",
}
BLIND_ARTIFACT_MEDIA_TYPES = {
    "vertical_clip": {"video/mp4"},
    "caption_sidecar": {"application/x-subrip", "text/vtt"},
    "transcript_words": {"application/json"},
    "ranked_moments": {"application/json"},
    "clips_manifest": {"application/json"},
    "publish_manifest": {"application/json"},
    "execution_proof": {"application/json"},
}
REQUIRED_PACKAGED_SCHEMAS = [
    "clips_manifest",
    "execution_proof",
    "publish_manifest",
]
REQUIRED_STAGE_ARTIFACT_SCHEMAS = [
    "ranked_moments",
    "transcript_words",
]
RUNNER_EXECUTION_METADATA = {
    "provider": "runner",
    "execution_mode": "self_hosted",
    "payment_handling": "none",
    "testing_tier": "T1",
    "t2_eligible": False,
    "real_capabilities": ["vision"],
    "recorded_capabilities": ["transcription", "ranking"],
}
VISION_INPUT_MAX_SIDE = 512
VISION_INPUT_MAX_BYTES = 1024 * 1024
IMAGE_UNDERSTANDING_SELECTION_METHOD = (
    "livepeer_modules.choose_image_understanding"
)


def _check(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _sequence(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _positive(value: Any) -> bool:
    return _is_number(value) and value > 0


def _checksum(value: Any) -> bool:
    return isinstance(value, str) and bool(CHECKSUM_RE.fullmatch(value))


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
    vision: Mapping[str, Any],
) -> list[str]:
    selection = _mapping(vision.get("catalog_selection"))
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
            "vision verified image-understanding catalog selection is missing"
        )
    selected_capability = selection.get(
        "selected_capability", selection.get("capability")
    )
    selected_offering = selection.get(
        "selected_offering", selection.get("offering")
    )
    if (
        selected_capability != vision.get("capability")
        or selected_offering != vision.get("offering")
    ):
        failures.append("vision catalog-selected identity does not reconcile")
    identity = " ".join(
        str(vision.get(field) or "").strip().lower().replace("_", "-")
        for field in ("capability", "offering")
    )
    if any(
        marker in identity
        for marker in ("flux", "image-generation", "images-generation", "text-to-image")
    ):
        failures.append("vision image-generation identity cannot prove understanding")
    capability = str(vision.get("capability") or "").strip().lower()
    offering = str(vision.get("offering") or "").strip().lower()
    if (
        capability in {"openai:chat-completions", "openai:responses"}
        and "qwen" in offering
        and not any(marker in offering for marker in ("multimodal", "vision", "-vl", "_vl"))
    ):
        failures.append("vision text-only Qwen/chat identity cannot prove vision")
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
        or not isinstance(blocker.get("catalog_sha256"), str)
        or not re.fullmatch(r"[0-9a-f]{64}", blocker.get("catalog_sha256"))
        or not _is_image_understanding_task(blocker.get("requested_task"))
        or type(blocker.get("compatible_offering_count")) is not int
        or blocker.get("compatible_offering_count") != 0
        or blocker.get("paid_call_attempted") is not False
        or not _is_timestamp(blocker.get("observed_at"))
    ):
        return ["invalid LOC no-compatible-vision external blocker"]
    return ["external blocker: LOC catalog exposes no compatible vision offering"]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _run(
    name: str,
    argv: list[str],
    *,
    cwd: Path = REPO_ROOT,
    timeout: int = 900,
) -> dict[str, Any]:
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


def _phase3_regression() -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "gates/phase-3/run.py", "--json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=1200,
        check=False,
    )
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return _check(
            "phase_3_regression",
            False,
            {
                "returncode": completed.returncode,
                "error": f"invalid Phase 3 gate JSON: {exc}",
                "stdout_tail": completed.stdout[-2000:],
                "stderr_tail": completed.stderr[-2000:],
            },
        )
    child_checks = [
        {
            "name": str(_mapping(item).get("name") or ""),
            "ok": _mapping(item).get("ok") is True,
        }
        for item in _sequence(document.get("checks"))
    ]
    return _check(
        "phase_3_regression",
        completed.returncode == 0 and document.get("ok") is True,
        {
            "returncode": completed.returncode,
            "phase": document.get("phase"),
            "failed": [row["name"] for row in child_checks if not row["ok"]],
            "note": (
                "An inherited signer-credential failure remains a cumulative "
                "failure; it does not change phase_specific_ok."
            ),
        },
    )


def _walk_types(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        if isinstance(value.get("type"), str):
            yield value["type"]
        for child in value.values():
            yield from _walk_types(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_types(child)


def _phase4_product_surface() -> dict[str, Any]:
    failures: list[str] = []
    detail: dict[str, Any] = {}
    pack_path = PACK_ROOT / "pack.yaml"
    workflow_path = PACK_ROOT / "workflow.json"
    if not pack_path.is_file() or not workflow_path.is_file():
        return _check(
            "phase_4_product_surface",
            False,
            {"failures": ["auto-clipper pack.yaml/workflow.json missing"]},
        )

    try:
        pack = _mapping(yaml.safe_load(pack_path.read_text(encoding="utf-8")))
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, json.JSONDecodeError) as exc:
        return _check("phase_4_product_surface", False, {"failures": [str(exc)]})

    if pack.get("pack_id") != "auto-clipper":
        failures.append("pack_id must be auto-clipper")
    runtime = _mapping(pack.get("runtime"))
    recipe = _mapping(runtime.get("recipe"))
    budget = _mapping(runtime.get("budget"))
    if runtime.get("bounded") is not True:
        failures.append("pack runtime must be bounded")
    if recipe.get("name") != "auto-clipper" or recipe.get("version") != "v1":
        failures.append("pack must declare auto-clipper v1 runtime recipe")
    for field in ("max_cost_usd", "max_artifact_mb"):
        if not _positive(budget.get(field)):
            failures.append(f"pack runtime budget missing positive {field}")

    outputs = _mapping(pack.get("outputs"))
    expected_outputs = {
        "events": "livepeer.event.v1",
        "artifacts": "livepeer.artifact_manifest.v1",
        "search": "livepeer.search_index.v1",
        "clips": "livepeer.auto_clipper_manifest.v1",
        "publishing": "livepeer.publish_manifest.v1",
    }
    for name, schema in expected_outputs.items():
        if _mapping(outputs.get(name)).get("schema") != schema:
            failures.append(f"pack output {name} must use {schema}")

    capabilities = _mapping(pack.get("capabilities"))
    required_capabilities = {
        str(_mapping(row).get("provider_capability"))
        for row in _sequence(capabilities.get("required"))
    }
    for capability in ("openai:audio-transcriptions", "openai:chat-completions"):
        if capability not in required_capabilities:
            failures.append(f"pack missing required capability {capability}")

    artifacts = _mapping(pack.get("artifacts"))
    required_artifacts = {
        str(_mapping(row).get("kind"))
        for row in _sequence(artifacts.get("required"))
        if _mapping(row).get("on_missing") == "fail"
    }
    missing_artifacts = REQUIRED_ARTIFACT_KINDS - required_artifacts
    if missing_artifacts:
        failures.append(
            f"pack required artifacts missing fail policy: {sorted(missing_artifacts)}"
        )

    workflow_types = sorted(set(_walk_types(workflow)))
    forbidden_fragments = ("source", "capture", "audio_input", "microphone", "caption")
    forbidden_types = [
        name
        for name in workflow_types
        if any(fragment in name.lower() for fragment in forbidden_fragments)
    ]
    if forbidden_types:
        failures.append(f"portable workflow has runtime-owned blocks: {forbidden_types}")

    golden_entry: Mapping[str, Any] = {}
    if not GOLDEN_INDEX.is_file():
        failures.append("example-workflows/index.json missing")
    else:
        try:
            index = json.loads(GOLDEN_INDEX.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            failures.append(f"golden index invalid: {exc}")
        else:
            golden_entry = next(
                (
                    _mapping(row)
                    for row in _sequence(index.get("patterns"))
                    if _mapping(row).get("id") == "auto-clipper-context"
                ),
                {},
            )
            if not golden_entry:
                failures.append("golden index missing auto-clipper-context")
            else:
                relative = str(golden_entry.get("workflow_path") or "")
                golden_path = (REPO_ROOT / relative).resolve()
                if not golden_path.is_file():
                    failures.append("auto-clipper golden workflow missing")
                elif golden_entry.get("sha256") != _sha256(golden_path):
                    failures.append("auto-clipper golden sha256 is stale")
                if golden_entry.get("canonical_source") != (
                    "workflow-packs/auto-clipper/workflow.json"
                ):
                    failures.append("auto-clipper golden canonical source is wrong")
                if golden_path.is_file() and golden_path.read_bytes() != workflow_path.read_bytes():
                    failures.append("auto-clipper golden differs from canonical workflow")

    schema_paths = {
        "livepeer.auto_clipper_manifest.v1": (
            REPO_ROOT / "schemas/artifacts/auto_clipper_manifest.v1.json"
        ),
        "livepeer.publish_manifest.v1": (
            REPO_ROOT / "schemas/artifacts/publish_manifest.v1.json"
        ),
    }
    schema_rows: list[dict[str, Any]] = []
    for schema_version, path in schema_paths.items():
        if not path.is_file():
            failures.append(f"missing exported schema {path.relative_to(REPO_ROOT)}")
            continue
        try:
            schema = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            failures.append(f"{path.relative_to(REPO_ROOT)}: {exc}")
            continue
        version_property = _mapping(_mapping(schema.get("properties")).get("schema_version"))
        if version_property.get("default") != schema_version:
            failures.append(
                f"{path.relative_to(REPO_ROOT)} has wrong schema_version default"
            )
        schema_rows.append(
            {"path": str(path.relative_to(REPO_ROOT)), "sha256": _sha256(path)}
        )

    skill_files = sorted(
        path.relative_to(CANONICAL_SKILL).as_posix()
        for path in CANONICAL_SKILL.rglob("*")
        if path.is_file()
    ) if CANONICAL_SKILL.is_dir() else []
    plugin_skill_files = sorted(
        path.relative_to(PLUGIN_SKILL).as_posix()
        for path in PLUGIN_SKILL.rglob("*")
        if path.is_file()
    ) if PLUGIN_SKILL.is_dir() else []
    if not skill_files or skill_files != plugin_skill_files:
        failures.append("canonical and plugin Auto-Clipper skill file sets differ")
    else:
        for relative in skill_files:
            if (CANONICAL_SKILL / relative).read_bytes() != (
                PLUGIN_SKILL / relative
            ).read_bytes():
                failures.append(f"plugin skill copy is stale: {relative}")
    skill_text = (
        (CANONICAL_SKILL / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        if (CANONICAL_SKILL / "SKILL.md").is_file()
        else ""
    ).lower()
    for marker in (
        "run-session auto-clipper",
        "captioned vertical clips",
        "never publish externally",
    ):
        if marker not in skill_text:
            failures.append(f"Auto-Clipper skill missing marker: {marker}")

    detail = {
        "pack": str(pack_path.relative_to(REPO_ROOT)),
        "workflow_types": workflow_types,
        "required_artifacts": sorted(required_artifacts),
        "golden": dict(golden_entry),
        "schemas": schema_rows,
        "skill_files": skill_files,
        "failures": failures,
    }
    return _check("phase_4_product_surface", not failures, detail)


def _phase4_plugin_packaging() -> dict[str, Any]:
    failures: list[str] = []
    detail: dict[str, Any] = {}
    builder = REPO_ROOT / "scripts" / "build_phase3_plugin.py"
    if not builder.is_file():
        return _check(
            "phase_4_plugin_packaging",
            False,
            {"failures": ["combined plugin builder missing"]},
        )
    with tempfile.TemporaryDirectory(prefix="phase4-plugin-") as raw:
        output = Path(raw) / "dist"
        completed = subprocess.run(
            [sys.executable, str(builder), "--output-dir", str(output)],
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        if completed.returncode != 0:
            return _check(
                "phase_4_plugin_packaging",
                False,
                {
                    "failures": ["combined plugin build failed"],
                    "stderr_tail": completed.stderr[-2000:],
                },
            )
        try:
            payload = _mapping(json.loads(completed.stdout))
        except json.JSONDecodeError as exc:
            return _check(
                "phase_4_plugin_packaging",
                False,
                {"failures": [f"builder emitted invalid JSON: {exc}"]},
            )
        archive = Path(str(payload.get("archive") or ""))
        if not archive.is_file():
            failures.append("combined plugin archive missing")
            return _check(
                "phase_4_plugin_packaging",
                False,
                {"failures": failures},
            )
        with zipfile.ZipFile(archive) as outer:
            outer_names = set(outer.namelist())
            bundle_manifest_name = (
                f"{PLUGIN_ROOT.name}/bundle-manifest.json"
            )
            wheels = [
                name
                for name in outer_names
                if name.startswith(f"{PLUGIN_ROOT.name}/wheels/")
                and name.endswith(".whl")
            ]
            required_outer = {
                f"{PLUGIN_ROOT.name}/skills/livepeer-auto-clipper/SKILL.md",
                f"{PLUGIN_ROOT.name}/skills/livepeer-auto-clipper/references/outputs.md",
                f"{PLUGIN_ROOT.name}/skills/livepeer-auto-clipper/references/publishing.md",
                f"{PLUGIN_ROOT.name}/skills/livepeer-auto-clipper/references/recovery.md",
            }
            missing_outer = sorted(required_outer - outer_names)
            if missing_outer:
                failures.append(f"plugin archive missing Auto-Clipper skill: {missing_outer}")
            if len(wheels) != 1:
                failures.append(f"plugin archive must contain one wheel: {wheels}")
                wheel_names: set[str] = set()
            else:
                wheel_path = Path(raw) / "product.whl"
                wheel_path.write_bytes(outer.read(wheels[0]))
                with zipfile.ZipFile(wheel_path) as wheel:
                    wheel_names = set(wheel.namelist())
            if bundle_manifest_name in outer_names:
                bundle_manifest_sha256 = hashlib.sha256(
                    outer.read(bundle_manifest_name)
                ).hexdigest()
            else:
                bundle_manifest_sha256 = None
                failures.append("plugin archive bundle manifest missing")
        required_wheel_fragments = {
            "livepeer_roboflow/auto_clipper/runner.py",
            "workflow-packs/auto-clipper/pack.yaml",
            "workflow-packs/auto-clipper/workflow.json",
            "example-workflows/auto-clipper-context.json",
            "schemas/artifacts/auto_clipper_manifest.v1.json",
            "schemas/artifacts/publish_manifest.v1.json",
            "skills/livepeer-auto-clipper/SKILL.md",
        }
        missing_wheel = sorted(
            fragment
            for fragment in required_wheel_fragments
            if not any(name.endswith(fragment) for name in wheel_names)
        )
        if missing_wheel:
            failures.append(f"wheel missing Auto-Clipper resources: {missing_wheel}")
        detail = {
            "archive": archive.name,
            "sha256": _sha256(archive),
            "wheel_sha256": payload.get("wheel_sha256"),
            "plugin_manifest_sha256": payload.get("plugin_manifest_sha256"),
            "bundle_manifest_sha256": bundle_manifest_sha256,
            "wheel": wheels[0] if len(wheels) == 1 else None,
            "missing_outer": missing_outer,
            "missing_wheel": missing_wheel,
            "failures": failures,
        }
    return _check("phase_4_plugin_packaging", not failures, detail)


def _artifact_failures(value: Any, label: str) -> list[str]:
    row = _mapping(value)
    failures: list[str] = []
    if not row.get("name") or not row.get("path"):
        failures.append(f"{label}: name/path missing")
    if not _positive(row.get("bytes")):
        failures.append(f"{label}: bytes must be positive")
    if not _checksum(row.get("sha256")):
        failures.append(f"{label}: sha256 invalid")
    if row.get("verified") is not True:
        failures.append(f"{label}: checksum was not verified")
    return failures


def _bounded_usage_failures(value: Any, label: str) -> list[str]:
    row = _mapping(value)
    failures: list[str] = []
    actual = row.get("actual_units")
    maximum = row.get("max_total_units")
    if not _positive(actual) or not _positive(maximum) or actual > maximum:
        failures.append(f"{label}: bounded actual_units/max_total_units invalid")
    return failures


def _payment_failures(value: Any, label: str) -> list[str]:
    row = _mapping(value)
    failures: list[str] = []
    if row.get("observed") is not True or row.get("quote_id_present") is not True:
        failures.append(f"{label}: paid route/payment evidence missing")
    if not _positive(row.get("cost_usd")):
        failures.append(f"{label}: positive paid cost_usd missing")
    return failures


def _validate_t2(value: Mapping[str, Any]) -> list[str]:
    blocker_failures = _no_compatible_vision_blocker_failures(value)
    if blocker_failures is not None:
        return blocker_failures
    failures: list[str] = []
    if value.get("tier") != "T2" or value.get("real_network") is not True:
        failures.append("Auto-Clipper evidence must be real-network T2")
    if value.get("human_interaction_required") is not False:
        failures.append("T2 required human interaction")

    source = _mapping(value.get("source"))
    parsed_url = urlparse(str(source.get("recording_url") or ""))
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        failures.append("source recording_url must be HTTP(S)")
    materialization = _mapping(source.get("materialization"))
    if materialization.get("materialized_once") is not True:
        failures.append("HTTP recording was not proven materialized once")
    if materialization.get("materialization_count") != 1:
        failures.append("HTTP recording materialization_count must equal one")
    if not _positive(materialization.get("http_request_count")):
        failures.append("HTTP recording has no observed transport request")
    if materialization.get("finite") is not True:
        failures.append("materialized source must be finite")
    if not _positive(materialization.get("duration_seconds")):
        failures.append("materialized source duration missing")
    failures.extend(_artifact_failures(materialization.get("artifact"), "source"))

    vision = _mapping(value.get("vision"))
    vision_call = _mapping(_mapping(value.get("paid_calls")).get("vision"))
    if (
        vision.get("provider") != "endpoint"
        or not str(vision.get("capability") or "")
        or not str(vision.get("offering") or "")
        or vision.get("real_network") is not True
        or vision.get("paid") is not True
    ):
        failures.append("real paid endpoint vision evidence missing")
    failures.extend(_catalog_selection_failures(vision))
    if vision.get("sampled_frame_count") != 1:
        failures.append("vision sampled_frame_count must equal one")
    if vision.get("operation_count") != 1:
        failures.append("vision operation_count must equal one")
    if vision.get("input_kind") != "extracted_frame":
        failures.append("vision input_kind must be extracted_frame")
    if (
        vision.get("model_input_kind") != "image"
        or vision.get("video_uploaded_to_model") is not False
    ):
        failures.append("vision model input must be image-only with no video upload")
    vision_input = _mapping(vision.get("input"))
    if (
        not _checksum(vision_input.get("sha256"))
        or type(vision_input.get("bytes")) is not int
        or not 1 <= vision_input.get("bytes") <= VISION_INPUT_MAX_BYTES
        or type(vision_input.get("width")) is not int
        or not 1 <= vision_input.get("width") <= VISION_INPUT_MAX_SIDE
        or type(vision_input.get("height")) is not int
        or not 1 <= vision_input.get("height") <= VISION_INPUT_MAX_SIDE
    ):
        failures.append("vision extracted frame exceeds the 512px/1MiB contract")
    if (
        vision_call.get("count") != 1
        or vision_call.get("job_ids_present") != 1
        or vision_call.get("work_ids_present") != 1
    ):
        failures.append("vision must use exactly one job and one operation")
    if (
        vision_call.get("provider") != vision.get("provider")
        or vision_call.get("capability") != vision.get("capability")
        or vision_call.get("offering") != vision.get("offering")
    ):
        failures.append("vision paid-call identity does not match vision evidence")
    failures.extend(_bounded_usage_failures(vision.get("usage"), "vision"))
    if (
        _mapping(vision.get("usage")).get("actual_units") != 1
        or _mapping(vision.get("usage")).get("max_total_units") != 1
    ):
        failures.append("vision actual_units/max_total_units must both equal one")
    if (
        vision_call.get("actual_units") != _mapping(vision.get("usage")).get("actual_units")
        or vision_call.get("max_total_units")
        != _mapping(vision.get("usage")).get("max_total_units")
    ):
        failures.append("vision paid-call units do not reconcile")
    failures.extend(_payment_failures(vision.get("payment"), "vision"))

    transcription = _mapping(value.get("transcription"))
    if (
        transcription.get("provider") != "endpoint"
        or transcription.get("capability") != "openai:audio-transcriptions"
        or transcription.get("real_network") is not True
        or transcription.get("paid") is not True
    ):
        failures.append("real paid endpoint transcription evidence missing")
    if transcription.get("timestamp_source") != "model":
        failures.append("transcription timestamp_source must be model")
    if not _positive(transcription.get("word_count")):
        failures.append("transcription word_count must be positive")
    word_samples = [_mapping(row) for row in _sequence(transcription.get("word_samples"))]
    if not word_samples:
        failures.append("transcription word timestamp samples missing")
    previous_start = -1.0
    for index, word in enumerate(word_samples):
        start = word.get("start")
        end = word.get("end")
        if (
            not word.get("text")
            or not _is_number(start)
            or not _is_number(end)
            or start < previous_start
            or end <= start
        ):
            failures.append(f"transcription word sample {index} invalid")
        if _is_number(start):
            previous_start = start
    failures.extend(_bounded_usage_failures(transcription.get("usage"), "transcription"))
    failures.extend(_payment_failures(transcription.get("payment"), "transcription"))

    ranking = _mapping(value.get("ranking"))
    if (
        ranking.get("provider") != "endpoint"
        or ranking.get("capability") != "openai:chat-completions"
        or ranking.get("real_network") is not True
        or ranking.get("paid") is not True
        or "qwen" not in str(ranking.get("offering") or "").lower()
    ):
        failures.append("real paid endpoint Qwen ranking evidence missing")
    if ranking.get("used_word_timestamps") is not True:
        failures.append("Qwen ranking did not consume word timestamps")
    if not _positive(ranking.get("candidate_count")):
        failures.append("Qwen ranking candidate_count must be positive")
    failures.extend(_bounded_usage_failures(ranking.get("usage"), "ranking"))
    failures.extend(_payment_failures(ranking.get("payment"), "ranking"))

    stage_caps = _mapping(value.get("stage_caps"))
    if set(stage_caps) != REQUIRED_STAGES:
        failures.append(f"stage_caps must contain exactly {sorted(REQUIRED_STAGES)}")
    for stage in sorted(REQUIRED_STAGES):
        row = _mapping(stage_caps.get(stage))
        for actual_field, cap_field in (
            ("artifacts", "max_artifacts"),
            ("artifact_bytes", "max_artifact_bytes"),
            ("cost_usd", "max_cost_usd"),
        ):
            actual = row.get(actual_field)
            cap = row.get(cap_field)
            if (
                not _is_number(actual)
                or not _is_number(cap)
                or actual < 0
                or cap < 0
                or actual > cap
            ):
                failures.append(f"{stage}: invalid {actual_field}/{cap_field} cap")
        if row.get("enforced") is not True:
            failures.append(f"{stage}: cap enforcement not observed")

    session = _mapping(value.get("session"))
    if not session.get("session_id") or session.get("state") != "completed":
        failures.append("supervised Auto-Clipper session did not complete")
    if session.get("events_jsonl_validated") is not True:
        failures.append("session events.jsonl was not validated")

    events = _sequence(value.get("runtime_events"))
    event_rows = [_mapping(row) for row in events]
    sequences = [row.get("sequence") for row in event_rows]
    if (
        not event_rows
        or not all(isinstance(item, int) for item in sequences)
        or sequences != sorted(set(sequences))
    ):
        failures.append("runtime events are absent, duplicated, or unordered")
    for index, row in enumerate(event_rows):
        if (
            row.get("schema_version") != "livepeer.event.v1"
            or row.get("session_id") != session.get("session_id")
        ):
            failures.append(f"runtime event {index} envelope/session invalid")
    observed_types = [str(row.get("event_type") or "") for row in event_rows]
    position = 0
    for expected in REQUIRED_EVENT_ORDER:
        try:
            position = observed_types.index(expected, position) + 1
        except ValueError:
            failures.append(f"runtime events missing ordered {expected}")

    artifacts = [_mapping(row) for row in _sequence(value.get("required_artifacts"))]
    artifact_kind_list = [str(row.get("kind") or "") for row in artifacts]
    artifact_kinds = set(artifact_kind_list)
    if (
        artifact_kinds != REQUIRED_ARTIFACT_KINDS
        or len(artifact_kind_list) != len(REQUIRED_ARTIFACT_KINDS)
    ):
        failures.append(
            f"required artifact kinds differ: {sorted(artifact_kinds)}"
        )
    artifact_ids = [str(row.get("artifact_id") or "") for row in artifacts]
    if not all(artifact_ids) or len(set(artifact_ids)) != len(artifact_ids):
        failures.append("required artifact manifest ids are missing or duplicated")
    for row in artifacts:
        failures.extend(
            _artifact_failures(row, f"required artifact {row.get('kind')}")
        )
        if (
            row.get("manifest_artifact_id") != row.get("artifact_id")
            or row.get("manifest_session_id") != session.get("session_id")
            or row.get("session_manifest_kind") != row.get("kind")
            or row.get("manifest_sha256") != row.get("sha256")
            or row.get("manifest_checksum_matched") is not True
        ):
            failures.append(
                f"required artifact {row.get('kind')}: manifest correlation invalid"
            )

    execution_artifact = next(
        (row for row in artifacts if row.get("kind") == "execution_proof"),
        {},
    )
    execution_reference = _mapping(value.get("execution_proof"))
    if (
        execution_artifact.get("media_type") != "application/json"
        or execution_artifact.get("schema_version")
        != "livepeer.execution_proof.v1"
        or execution_artifact.get("packaged_schema_validated") is not True
        or execution_reference.get("artifact_id")
        != execution_artifact.get("artifact_id")
        or execution_reference.get("manifest_artifact_id")
        != execution_artifact.get("manifest_artifact_id")
        or execution_reference.get("manifest_session_id")
        != session.get("session_id")
        or execution_reference.get("sha256") != execution_artifact.get("sha256")
        or execution_reference.get("manifest_sha256")
        != execution_artifact.get("sha256")
        or execution_reference.get("manifest_checksum_matched") is not True
        or execution_reference.get("schema_version")
        != "livepeer.execution_proof.v1"
        or execution_reference.get("packaged_schema_validated") is not True
    ):
        failures.append(
            "execution proof schema/manifest id/checksum correlation is invalid"
        )

    limits = _mapping(value.get("selection_limits"))
    min_seconds = limits.get("min_clip_seconds")
    max_seconds = limits.get("max_clip_seconds")
    max_clips = limits.get("max_clips")
    source_seconds = materialization.get("duration_seconds")
    clips = [_mapping(row) for row in _sequence(value.get("clips"))]
    if not clips:
        failures.append("no rendered clips")
    if isinstance(max_clips, int) and len(clips) > max_clips:
        failures.append("rendered clips exceed max_clips")
    for index, clip in enumerate(clips):
        start = clip.get("start_seconds")
        end = clip.get("end_seconds")
        if (
            not _is_number(start)
            or not _is_number(end)
            or end <= start
            or not _is_number(source_seconds)
            or start < 0
            or end > source_seconds
        ):
            failures.append(f"clip {index}: source bounds invalid")
        else:
            duration = end - start
            if (
                not _is_number(min_seconds)
                or not _is_number(max_seconds)
                or duration < min_seconds
                or duration > max_seconds
            ):
                failures.append(f"clip {index}: duration outside selection bounds")
        video = _mapping(clip.get("video"))
        captions = _mapping(clip.get("captions"))
        failures.extend(_artifact_failures(video, f"clip {index} video"))
        failures.extend(_artifact_failures(captions, f"clip {index} captions"))
        if video.get("media_type") != "video/mp4":
            failures.append(f"clip {index}: video is not MP4")
        if captions.get("media_type") not in {
            "application/x-subrip",
            "text/vtt",
        }:
            failures.append(f"clip {index}: caption sidecar type invalid")
        probe = _mapping(clip.get("ffprobe"))
        width = probe.get("width")
        height = probe.get("height")
        if (
            probe.get("verified") is not True
            or not isinstance(width, int)
            or not isinstance(height, int)
            or width <= 0
            or height <= 0
            or width * 16 != height * 9
        ):
            failures.append(f"clip {index}: ffprobe did not verify exact 9:16")
        if clip.get("caption_burned_verified") is not True:
            failures.append(f"clip {index}: burned captions not verified")

    publish = _mapping(value.get("publish_handoff"))
    if (
        publish.get("state") != "prepared"
        or publish.get("approval_required") is not True
        or publish.get("external_upload_performed") is not False
    ):
        failures.append("publish handoff must be prepared, approval-required, and local")

    cleanup = _mapping(value.get("cleanup"))
    for field in (
        "source_removed",
        "workdir_removed",
        "processes_stopped",
        "orphan_processes_absent",
    ):
        if cleanup.get(field) is not True:
            failures.append(f"cleanup missing {field}")
    return failures


def _runner_execution_proof_failures(value: Any) -> list[str]:
    proof = _mapping(value)
    failures: list[str] = []
    schema_path = REPO_ROOT / "schemas" / "artifacts" / "execution_proof.v1.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator(schema).validate(dict(proof))
    except (
        OSError,
        json.JSONDecodeError,
        jsonschema.SchemaError,
        jsonschema.ValidationError,
    ) as exc:
        return [f"execution proof packaged schema validation failed: {exc}"]
    if proof.get("schema_version") != "livepeer.execution_proof.v1":
        failures.append("execution proof schema_version is invalid")
    recipe = _mapping(proof.get("recipe"))
    if recipe.get("name") != "auto-clipper" or recipe.get("version") != "v1":
        failures.append("execution proof recipe identity is invalid")
    execution = _mapping(proof.get("execution"))
    for field, expected in RUNNER_EXECUTION_METADATA.items():
        if execution.get(field) != expected:
            failures.append(f"execution proof runner field {field} is invalid")
    materialization = _mapping(proof.get("source_materialization"))
    if (
        materialization.get("materialization_count") != 1
        or not isinstance(materialization.get("bytes"), int)
        or isinstance(materialization.get("bytes"), bool)
        or materialization.get("bytes") <= 0
    ):
        failures.append("execution proof must prove one finite materialization")

    stages = _mapping(proof.get("stages"))
    vision = _mapping(stages.get("vision"))
    expected_vision = {
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded": False,
        "actual_units": 1,
        "max_total_units": 1,
        "sampled_frame_count": 1,
        "operation_count": 1,
        "input_kind": "extracted_frame",
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "cost_usd": 0,
        "jobs_opened": 0,
        "job_ids": [],
        "work_ids": [],
    }
    for field, expected in expected_vision.items():
        if vision.get(field) != expected:
            failures.append(f"execution proof vision field {field} is invalid")
    if not vision.get("capability") or not vision.get("offering"):
        failures.append("execution proof vision capability/offering is missing")
    width = vision.get("model_input_width")
    height = vision.get("model_input_height")
    size = vision.get("model_input_bytes")
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or not 0 < width <= VISION_INPUT_MAX_SIDE
        or not isinstance(height, int)
        or isinstance(height, bool)
        or not 0 < height <= VISION_INPUT_MAX_SIDE
        or not isinstance(size, int)
        or isinstance(size, bool)
        or not 0 < size <= VISION_INPUT_MAX_BYTES
    ):
        failures.append("execution proof vision input exceeds 512px/1MiB")
    extracted_hash = str(vision.get("extracted_frame_sha256") or "")
    model_hash = str(vision.get("model_input_sha256") or "")
    if (
        not re.fullmatch(r"sha256:[0-9a-f]{64}", extracted_hash)
        or not re.fullmatch(r"[0-9a-f]{64}", model_hash)
        or extracted_hash.removeprefix("sha256:") == model_hash
    ):
        failures.append("execution proof vision hashes are invalid or not distinct")

    for name in ("transcription", "ranking"):
        stage = _mapping(stages.get(name))
        expected_stage = {
            "provider": "runner",
            "execution_mode": "self_hosted",
            "payment_handling": "none",
            "testing_tier": "T1",
            "t2_eligible": False,
            "recorded": True,
            "actual_units": 0,
            "cost_usd": 0,
        }
        for field, expected in expected_stage.items():
            if stage.get(field) != expected:
                failures.append(f"execution proof {name} field {field} is invalid")
        if not stage.get("capability") or not stage.get("offering"):
            failures.append(f"execution proof {name} capability/offering is missing")
    transcription = _mapping(stages.get("transcription"))
    if (
        transcription.get("job_ids") != []
        or transcription.get("work_ids") != []
        or transcription.get("timestamp_source") != "recorded_synthetic"
    ):
        failures.append("execution proof transcription paid ids/timestamps are invalid")
    ranking = _mapping(stages.get("ranking"))
    if (
        ranking.get("job_id") is not None
        or ranking.get("work_id") is not None
        or ranking.get("input_timestamp_source") != "recorded_synthetic"
    ):
        failures.append("execution proof ranking paid ids/timestamps are invalid")
    return failures


def _observed_packaged_auto_clipper_skill_read(command: Any) -> bool:
    text = str(command or "")
    return (
        bool(re.search(r"(?:^|[;&\n\s\"'])sed\s+", text))
        and "/workspace/home/.codex/plugins/" in text
        and "/livepeer-agent-media/" in text
        and "/skills/livepeer-auto-clipper/SKILL.md" in text
    )


def _stage_artifact_proof_failures(
    *,
    kind: str,
    value: Any,
    artifact: Any,
    execution_proof: Mapping[str, Any],
) -> list[str]:
    failures: list[str] = []
    proof = _mapping(value)
    artifact_row = _mapping(artifact)
    stage_name = {
        "transcript_words": "transcription",
        "ranked_moments": "ranking",
    }[kind]
    expected_schema = {
        "transcript_words": "livepeer.transcript_words.v1",
        "ranked_moments": "livepeer.ranked_moments.v1",
    }[kind]
    if (
        proof.get("artifact_id") != artifact_row.get("artifact_id")
        or proof.get("sha256") != artifact_row.get("sha256")
        or proof.get("schema_version") != expected_schema
        or proof.get("execution_stage") != stage_name
    ):
        failures.append(f"{kind} schema/checksum/stage correlation is invalid")
    execution_stage = _mapping(
        _mapping(execution_proof.get("stages")).get(stage_name)
    )
    identity = _mapping(proof.get("identity"))
    for field in (
        "provider",
        "capability",
        "offering",
        "actual_units",
        "execution_mode",
        "payment_handling",
        "testing_tier",
        "t2_eligible",
        "recorded",
    ):
        if identity.get(field) != execution_stage.get(field):
            failures.append(
                f"{kind} identity {field} does not correlate with execution proof"
            )
    timestamp_field = (
        "timestamp_source"
        if kind == "transcript_words"
        else "input_timestamp_source"
    )
    if proof.get(timestamp_field) != execution_stage.get(timestamp_field):
        failures.append(
            f"{kind} {timestamp_field} does not correlate with execution proof"
        )
    return failures


def _validate_t3(value: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if value.get("status") != "passed":
        failures.append("blind evaluator evidence did not pass")
    if (
        value.get("satisfies_t3") is not True
        or value.get("satisfies_t2") is not False
        or value.get("phase_gate_role") != "t3_only"
    ):
        failures.append("blind evidence must be explicitly T3-only and T2-ineligible")
    if value.get("tier") != "T3" or value.get("human_interaction_required") is not False:
        failures.append("blind evidence must be automated T3")
    environment = _mapping(value.get("environment"))
    for field in (
        "isolated_environment",
        "packaged_artifact_only",
        "plugin_installed",
        "recording_url_reachable",
        "vision_runner_reachable",
    ):
        if environment.get(field) is not True:
            failures.append(f"evaluator environment missing {field}")
    for field in (
        "repo_checkout_present",
        "repo_path_on_sys_path",
        "source_file_mounted",
        "credentials_provided",
        "production_credentials_present",
    ):
        if environment.get(field) is not False:
            failures.append(f"evaluator environment exposed {field}")
    for field in (
        "plugin_bundle_sha256",
        "bundle_manifest_sha256",
        "wheel_sha256",
        "bundle_manifest_wheel_sha256",
        "plugin_manifest_sha256",
        "bundle_manifest_plugin_manifest_sha256",
        "vision_runner_url_sha256",
    ):
        if not _checksum(environment.get(field)):
            failures.append(f"evaluator {field} missing or invalid")
    vision_runner_http_status = environment.get("vision_runner_http_status")
    if (
        not isinstance(vision_runner_http_status, int)
        or isinstance(vision_runner_http_status, bool)
        or not 100 <= vision_runner_http_status < 600
    ):
        failures.append("evaluator vision runner HTTP reachability status is invalid")
    if "vision_runner_url" in environment:
        failures.append("evaluator evidence must not store the raw vision runner URL")
    if environment.get("wheel_sha256") != environment.get(
        "bundle_manifest_wheel_sha256"
    ):
        failures.append("evaluator wheel hash does not reconcile with bundle manifest")
    if environment.get("plugin_manifest_sha256") != environment.get(
        "bundle_manifest_plugin_manifest_sha256"
    ):
        failures.append(
            "evaluator plugin manifest hash does not reconcile with bundle manifest"
        )

    task = _mapping(value.get("task"))
    prompt = str(task.get("prompt") or "").lower()
    if (
        task.get("canonical_prompt") is not True
        or task.get("success") is not True
        or "captioned" not in prompt
        or "short" not in prompt
    ):
        failures.append("canonical captioned-shorts blind prompt did not succeed")
    if task.get("product_surface_only") is not True:
        failures.append("evaluator used a non-product surface")
    if (
        task.get("execution_provider") != "runner"
        or task.get("execution_testing_tier") != "T1"
        or task.get("paid_execution") is not False
    ):
        failures.append("blind execution must be explicit non-paid runner T1")

    report = _mapping(value.get("report"))
    if not _sequence(report.get("steps")):
        failures.append("evaluator report has no steps")
    for field in ("ambiguities", "errors"):
        if not isinstance(report.get(field), list):
            failures.append(f"evaluator report missing list {field}")
    if "recovery" not in report:
        failures.append("evaluator report missing recovery")
    if not _positive(report.get("turns")) or not _positive(report.get("elapsed_seconds")):
        failures.append("evaluator report missing positive turns/elapsed_seconds")
    if report.get("success") is not True or report.get("state") != "completed":
        failures.append("evaluator report does not prove a successful completed session")
    producer = _mapping(report.get("producer_validation"))
    if producer.get("product_surface_only") is not True:
        failures.append("producer-observed product-surface validation is missing")
    if (
        producer.get("status_correlated") is not True
        or producer.get("status_session_id") != report.get("session_id")
    ):
        failures.append("producer status/session correlation is missing")
    if (
        producer.get("artifact_manifest_correlated") is not True
        or producer.get("artifact_get_correlated") is not True
    ):
        failures.append("producer artifact list/get correlation is missing")
    if producer.get("packaged_schemas_validated") != REQUIRED_PACKAGED_SCHEMAS:
        failures.append("producer packaged schema validation is incomplete")
    if (
        producer.get("stage_artifact_schemas_validated")
        != REQUIRED_STAGE_ARTIFACT_SCHEMAS
    ):
        failures.append("producer stage artifact schema validation is incomplete")
    if producer.get("packaged_skill_read") is not True:
        failures.append("producer packaged Auto-Clipper skill read is missing")
    if producer.get("caption_proof") != "renderer_attestation":
        failures.append("producer renderer caption proof is missing")
    producer_proof = _mapping(producer.get("execution_proof"))
    failures.extend(_runner_execution_proof_failures(producer_proof))
    if producer.get("execution_proof_validated") is not True:
        failures.append("producer execution proof schema validation is missing")
    execution = _mapping(value.get("execution"))
    source_materialization = _mapping(value.get("source_materialization"))
    execution_stages = _mapping(value.get("execution_stages"))
    if execution != _mapping(producer_proof.get("execution")):
        failures.append("top-level execution is not derived from the execution proof")
    if source_materialization != _mapping(
        producer_proof.get("source_materialization")
    ):
        failures.append(
            "top-level materialization is not derived from the execution proof"
        )
    if execution_stages != _mapping(producer_proof.get("stages")):
        failures.append("top-level stages are not derived from the execution proof")

    transcript = [_mapping(row) for row in _sequence(producer.get("commands"))]
    if not transcript:
        failures.append("producer-observed product-surface transcript is missing")
    envelope_rows: list[Mapping[str, Any]] = []
    for index, row in enumerate(transcript):
        command = row.get("command")
        exit_code = row.get("exit_code")
        if (
            not isinstance(command, str)
            or not command
            or not isinstance(exit_code, int)
            or isinstance(exit_code, bool)
            or not isinstance(row.get("classification"), str)
            or not isinstance(row.get("cli_envelopes"), list)
        ):
            failures.append(f"producer transcript row {index} is incomplete")
            continue
        lowered = command.lower()
        if any(
            marker in lowered
            for marker in (
                "/workspace/.env",
                "/workspace/credentials.env",
                "livepeer_open_clearinghouse_api_key",
                "livepeer_gateway_signer_headers_json",
                "--provider endpoint",
                "--provider gateway_sdk",
                "/work/repos/livepeer",
                "scripts/run_",
            )
        ):
            failures.append(f"producer transcript row {index} escaped runner/product isolation")
        envelope_rows.extend(
            _mapping(envelope) for envelope in _sequence(row.get("cli_envelopes"))
        )
    transcript_text = "\n".join(str(row.get("command") or "") for row in transcript)
    if not any(
        row.get("exit_code") == 0
        and _observed_packaged_auto_clipper_skill_read(row.get("command"))
        for row in transcript
    ):
        failures.append(
            "producer transcript has no packaged livepeer-auto-clipper SKILL.md read"
        )
    if (
        "run-session auto-clipper" not in transcript_text
        or "--provider runner" not in transcript_text
    ):
        failures.append("producer transcript has no explicit runner Auto-Clipper run")
    if not any(
        row.get("command") == "status" and row.get("ok") is True
        and row.get("session_id") == report.get("session_id")
        for row in envelope_rows
    ):
        failures.append("producer transcript has no successful status envelope")
    listed_artifact_ids = {
        str(artifact_id)
        for row in envelope_rows
        if row.get("command") == "artifacts"
        and row.get("operation") == "list"
        and row.get("ok") is True
        for artifact_id in _sequence(row.get("artifact_ids"))
    }
    retrieved_artifact_ids = {
        str(row.get("artifact_id"))
        for row in envelope_rows
        if row.get("command") == "artifacts"
        and row.get("operation") == "get"
        and row.get("ok") is True
        and row.get("verified") is True
        and row.get("artifact_id")
    }

    artifacts = [_mapping(row) for row in _sequence(value.get("artifacts"))]
    artifact_kinds = [str(row.get("kind") or "") for row in artifacts]
    artifact_ids = [str(row.get("artifact_id") or "") for row in artifacts]
    if set(artifact_kinds) != REQUIRED_BLIND_ARTIFACT_KINDS or len(artifact_kinds) != len(
        REQUIRED_BLIND_ARTIFACT_KINDS
    ):
        failures.append("top-level blind artifact classes are incomplete or duplicated")
    if not all(artifact_ids) or len(set(artifact_ids)) != len(artifact_ids):
        failures.append("top-level blind artifact ids are missing or duplicated")
    if listed_artifact_ids != set(artifact_ids):
        failures.append("producer transcript artifact list ids do not reconcile")
    if retrieved_artifact_ids != set(artifact_ids):
        failures.append("producer transcript verified artifact get ids do not reconcile")
    if sorted(artifact_ids) != sorted(
        str(item) for item in _sequence(producer.get("artifact_ids"))
    ):
        failures.append("producer artifact ids do not correlate with top-level artifacts")
    by_kind = {str(row.get("kind") or ""): row for row in artifacts}
    for kind, row in by_kind.items():
        failures.extend(_artifact_failures(row, f"top-level {kind}"))
        if row.get("session_manifest_kind") != BLIND_SESSION_ARTIFACT_KINDS.get(kind):
            failures.append(f"top-level {kind}: session manifest kind does not reconcile")
        if row.get("media_type") not in BLIND_ARTIFACT_MEDIA_TYPES.get(kind, set()):
            failures.append(f"top-level {kind}: media type does not reconcile")
    proof_artifact = _mapping(by_kind.get("execution_proof"))
    proof_reference = _mapping(value.get("execution_proof"))
    if (
        producer.get("execution_proof_artifact_id")
        != proof_artifact.get("artifact_id")
        or producer.get("execution_proof_sha256") != proof_artifact.get("sha256")
        or proof_reference.get("artifact_id") != proof_artifact.get("artifact_id")
        or proof_reference.get("sha256") != proof_artifact.get("sha256")
        or proof_reference.get("schema_version") != "livepeer.execution_proof.v1"
        or proof_reference.get("packaged_schema_validated") is not True
        or proof_reference.get("retrieved_via_product_surface") is not True
    ):
        failures.append(
            "execution proof reference does not correlate with its retrieved artifact"
        )
    stage_artifact_proofs = _mapping(producer.get("stage_artifact_proofs"))
    for kind in REQUIRED_STAGE_ARTIFACT_SCHEMAS:
        failures.extend(
            _stage_artifact_proof_failures(
                kind=kind,
                value=stage_artifact_proofs.get(kind),
                artifact=by_kind.get(kind),
                execution_proof=producer_proof,
            )
        )

    clip = _mapping(value.get("retrieved_clip"))
    failures.extend(_artifact_failures(clip.get("video"), "retrieved clip video"))
    failures.extend(_artifact_failures(clip.get("captions"), "retrieved clip captions"))
    if clip.get("retrieved_via_product_surface") is not True:
        failures.append("clip was not retrieved through the product surface")
    if clip.get("manifest_checksum_matched") is not True:
        failures.append("retrieved clip did not match its manifest checksum")
    probe = _mapping(clip.get("ffprobe"))
    width = probe.get("width")
    height = probe.get("height")
    if (
        probe.get("verified") is not True
        or not isinstance(width, int)
        or not isinstance(height, int)
        or width <= 0
        or height <= 0
        or width * 16 != height * 9
    ):
        failures.append("retrieved clip is not ffprobe-verified 9:16")
    if clip.get("caption_burned_verified") is not True:
        failures.append("retrieved clip renderer caption attestation is missing")
    if clip.get("caption_proof") != "renderer_attestation":
        failures.append("retrieved clip caption proof must be renderer_attestation")
    for kind, field in (("vertical_clip", "video"), ("caption_sidecar", "captions")):
        top = _mapping(by_kind.get(kind))
        retrieved = _mapping(clip.get(field))
        for identity_field in (
            "artifact_id",
            "kind",
            "name",
            "path",
            "media_type",
            "bytes",
            "sha256",
            "verified",
            "session_manifest_kind",
        ):
            if retrieved.get(identity_field) != top.get(identity_field):
                failures.append(
                    f"retrieved {field} does not correlate with top-level {kind} "
                    f"{identity_field}"
                )
    publish = _mapping(value.get("publish_handoff"))
    if publish.get("external_upload_performed") is not False:
        failures.append("blind evaluator performed an external upload")
    if publish.get("approval_required") is not True:
        failures.append("blind evaluator did not preserve publishing approval")
    cleanup = _mapping(value.get("cleanup"))
    for field in (
        "production_credentials_absent",
        "evaluator_process_exited",
        "recording_server_stopped",
        "work_root_retained_for_audit",
    ):
        if cleanup.get(field) is not True:
            failures.append(f"blind evaluator cleanup missing {field}")
    return failures


def _load_evidence(
    filename: str,
    kind: str,
) -> tuple[dict[str, Any], Mapping[str, Any]]:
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
        if value.get("schema_version") != "livepeer.phase4_evidence.v1":
            failures.append("invalid schema_version")
        if value.get("evidence_kind") != kind:
            failures.append(f"evidence_kind must be {kind}")
        if value.get("status") not in {"passed", "external_blocked"}:
            failures.append("status must be passed")
        if value.get("secret_free") is not True:
            failures.append("secret_free must be true")
        if value.get("example") is True:
            failures.append("example evidence cannot satisfy the live gate")
    return (
        _check(
            f"evidence_{kind}",
            not failures,
            {"path": _display_path(path), "failures": failures},
        ),
        value,
    )


def _evidence_check(
    filename: str,
    kind: str,
    validator: Any,
) -> dict[str, Any]:
    check, value = _load_evidence(filename, kind)
    failures = list(_mapping(check.get("detail")).get("failures") or [])
    if not failures:
        failures.extend(validator(value))
    return _check(
        str(check["name"]),
        not failures,
        {**_mapping(check.get("detail")), "failures": failures},
    )


def _t3_evidence_check(expected_packaging: Mapping[str, Any] | str) -> dict[str, Any]:
    check, value = _load_evidence("blind-evaluator.json", "blind_evaluator")
    failures = list(_mapping(check.get("detail")).get("failures") or [])
    if isinstance(expected_packaging, str):
        expected = {"sha256": expected_packaging}
    else:
        expected = _mapping(expected_packaging)
    if not failures:
        failures.extend(_validate_t3(value))
        environment = _mapping(value.get("environment"))
        for evidence_field, packaging_field, label in (
            ("plugin_bundle_sha256", "sha256", "plugin bundle"),
            ("wheel_sha256", "wheel_sha256", "wheel"),
            (
                "plugin_manifest_sha256",
                "plugin_manifest_sha256",
                "plugin manifest",
            ),
            (
                "bundle_manifest_sha256",
                "bundle_manifest_sha256",
                "bundle manifest",
            ),
        ):
            expected_hash = expected.get(packaging_field)
            if not _checksum(expected_hash):
                failures.append(f"current reproducible {label} sha256 is unavailable")
            elif environment.get(evidence_field) != expected_hash:
                failures.append(
                    f"blind evaluator evidence does not match the current {label} sha256"
                )
    return _check(
        str(check["name"]),
        not failures,
        {
            **_mapping(check.get("detail")),
            "expected_hashes": {
                "plugin_bundle_sha256": expected.get("sha256"),
                "wheel_sha256": expected.get("wheel_sha256"),
                "plugin_manifest_sha256": expected.get("plugin_manifest_sha256"),
                "bundle_manifest_sha256": expected.get("bundle_manifest_sha256"),
            },
            "failures": failures,
        },
    )


def _evidence_secret_scan() -> dict[str, Any]:
    findings: list[str] = []
    for path in sorted(EVIDENCE_DIR.glob("*.json")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(f"{path.name}:{pattern.pattern}")
    return _check("phase_4_evidence_secret_scan", not findings, {"findings": findings})


def _run_gate() -> dict[str, Any]:
    inherited = [_phase3_regression()]
    plugin_packaging = _phase4_plugin_packaging()
    plugin_packaging_detail = _mapping(plugin_packaging.get("detail"))
    phase_specific = [
        _run(
            "phase_4_full_tests",
            [sys.executable, "-m", "pytest", "-q", "tests", "workflow-packs"],
        ),
        _run(
            "phase_4_compile",
            [
                sys.executable,
                "-m",
                "compileall",
                "-q",
                "livepeer_roboflow",
                "roboflow_livepeer_blocks",
                "scripts",
                "tests",
                "gates/phase-4",
            ],
        ),
        _phase4_product_surface(),
        plugin_packaging,
        _evidence_check(
            "auto-clipper-live-e2e.json",
            "auto_clipper_live_e2e",
            _validate_t2,
        ),
        _t3_evidence_check(plugin_packaging_detail),
        _evidence_secret_scan(),
    ]
    inherited_ok = all(check.get("ok") is True for check in inherited)
    phase_specific_ok = all(check.get("ok") is True for check in phase_specific)
    return {
        "schema_version": "livepeer.phase_gate.v1",
        "phase": 4,
        "ok": inherited_ok and phase_specific_ok,
        "cumulative_ok": inherited_ok and phase_specific_ok,
        "inherited_ok": inherited_ok,
        "phase_specific_ok": phase_specific_ok,
        "checks": inherited + phase_specific,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the gate JSON document")
    parser.parse_args()
    try:
        result = _run_gate()
    except Exception as exc:  # noqa: BLE001 - gate must emit JSON for internal defects
        result = {
            "schema_version": "livepeer.phase_gate.v1",
            "phase": 4,
            "ok": False,
            "cumulative_ok": False,
            "inherited_ok": False,
            "phase_specific_ok": False,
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
