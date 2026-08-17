#!/usr/bin/env python3
"""Produce the authoritative Phase 1 meeting-memory real-network evidence.

The live mode invokes the *installed product CLI* for all product operations:

1. ``validate meeting-memory --json``;
2. ``doctor meeting-memory --provider endpoint --json`` (live LOC discovery);
3. ``run-session meeting-memory --provider endpoint --json``.

The commands run outside the repository with ``PYTHONPATH`` removed.  The run uses the
canonical pack/workflow and a real, agent-drivable A/V file.  A caller that still has the
old separate frame + WAV fixtures can pass ``--frame`` and ``--audio``; ffmpeg first
materializes them into a finite A/V file and the ordinary CLI consumes that file.  No
model container is started.

The default (resume) mode performs no network calls.  It validates the captured CLI JSON
and runtime-owned status/events/artifacts/search/workflow result before writing evidence.
It refuses missing, stale, hand-authored, checkout-imported, or secret-shaped captures.

Intentional live use (after loading the approved capped test account credentials):

    python3 scripts/run_meeting_memory_live_runner_e2e.py \
      --run-session --source /absolute/path/meeting.mp4 \
      --session-dir /tmp/phase1-meeting-memory \
      --evidence-out gates/phase-1/evidence/meeting-memory-live-e2e.json
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

_SCRIPT_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_SCRIPT_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_REPO_ROOT))

from pydantic import ValidationError

from livepeer_roboflow.packs import load_pack
from livepeer_roboflow.schemas import ArtifactManifest, Event, SearchDocument, SearchIndex
from livepeer_roboflow.session_runtime import BudgetExceededError, SessionRuntime


REPO_ROOT = _SCRIPT_REPO_ROOT
PACKS_ROOT = REPO_ROOT / "workflow-packs"
RUNNERS_TOML = REPO_ROOT / "runners.toml"
CANONICAL_WORKFLOW = PACKS_ROOT / "meeting-memory" / "workflow.json"
DEFAULT_OUTPUT = REPO_ROOT / "gates/phase-1/evidence/meeting-memory-live-e2e.json"
PROVENANCE_NAME = "phase1-session-provenance.json"
VALIDATE_CAPTURE_NAME = "phase1-validate.json"
DOCTOR_CAPTURE_NAME = "phase1-doctor.json"
RUN_CAPTURE_NAME = "phase1-run.json"
SCHEMA_VERSION = "livepeer.gate_evidence.v1"
PROVENANCE_VERSION = "livepeer.phase1_session_provenance.v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REFERENCE_CHECKOUTS = (
    REPO_ROOT / "references" / "roboflow-inference",
    REPO_ROOT.parent / "roboflow-inference",
)


class EvidenceError(RuntimeError):
    """Captured state cannot honestly support passing Phase 1 evidence."""


@dataclass(frozen=True)
class CommandCapture:
    argv: tuple[str, ...]
    returncode: int
    payload: dict[str, Any]


@dataclass(frozen=True)
class EvidenceInputs:
    session_dir: Path
    provenance_path: Path | None = None
    validate_path: Path | None = None
    doctor_path: Path | None = None
    run_path: Path | None = None


CommandRunner = Callable[[Sequence[str], Path, Mapping[str, str], float], CommandCapture]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _utc_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise EvidenceError(message)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} is unavailable or invalid JSON: {path}") from exc
    _require(isinstance(value, dict), f"{label} must be a JSON object")
    return value


def _load_jsonl(path: Path, label: str) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise EvidenceError(f"{label} is unavailable: {path}") from exc
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvidenceError(f"{label} line {number} is invalid JSON") from exc
        _require(isinstance(row, dict), f"{label} line {number} must be an object")
        rows.append(row)
    return rows


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _command_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    return environment


def _subprocess_runner(
    argv: Sequence[str], cwd: Path, environment: Mapping[str, str], timeout: float
) -> CommandCapture:
    try:
        completed = subprocess.run(
            list(argv),
            cwd=cwd,
            env=dict(environment),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError(f"installed CLI invocation failed to execute: {argv[0]}") from exc
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise EvidenceError(
            f"installed CLI returned invalid JSON for {argv[3] if len(argv) > 3 else argv}"
        ) from exc
    _require(isinstance(payload, dict), "installed CLI JSON must be an object")
    if completed.returncode != 0:
        error_type = str(payload.get("error") or "command failed").split(":", 1)[0]
        raise EvidenceError(
            f"installed command {payload.get('command')!r} failed ({error_type})"
        )
    return CommandCapture(tuple(str(item) for item in argv), completed.returncode, payload)


def _cli_argv(python: Path, verb: str, *args: str) -> list[str]:
    return [str(python), "-m", "livepeer_roboflow", verb, *args]


def _capture_product_provenance(
    python: Path,
    *,
    runner: CommandRunner,
    cwd: Path,
    environment: Mapping[str, str],
) -> dict[str, Any]:
    expression = """
import importlib.metadata, json
import livepeer_roboflow
from livepeer_roboflow.inference_environment import configure_workflow_only_inference
configure_workflow_only_inference()
import inference
print(json.dumps({
  "product": {
    "distribution": "roboflow-livepeer-blocks",
    "version": importlib.metadata.version("roboflow-livepeer-blocks"),
    "module_path": livepeer_roboflow.__file__,
  },
  "inference": {
    "distribution": "inference",
    "version": importlib.metadata.version("inference"),
    "module_path": inference.__file__,
  },
}))
""".strip()
    capture = runner(
        [str(python), "-c", expression], cwd, environment, 30.0
    )
    value = capture.payload
    product = value.get("product")
    inference = value.get("inference")
    _require(isinstance(product, Mapping), "installed product provenance is missing")
    _require(isinstance(inference, Mapping), "installed inference provenance is missing")
    _require(bool(product.get("version")), "installed product version is missing")
    inference_path = Path(str(inference.get("module_path") or "")).resolve()
    _require(inference_path.is_file(), "installed inference module path is invalid")
    for checkout in REFERENCE_CHECKOUTS:
        _require(
            not _inside(inference_path, checkout),
            f"authoritative Phase 1 run cannot import inference from {checkout}",
        )
    return {
        "product": dict(product),
        "inference": {**dict(inference), "checkout_import": False},
        "python": str(python.resolve()),
        "working_directory_outside_repo": not _inside(cwd, REPO_ROOT),
        "pythonpath_cleared": "PYTHONPATH" not in environment,
    }


def _inspect_source(source: Path) -> dict[str, Any]:
    source = source.expanduser().resolve()
    _require(source.is_file(), f"source is not a file: {source}")
    try:
        completed = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=index,codec_type,codec_name",
                "-of",
                "json",
                str(source),
            ],
            text=True,
            capture_output=True,
            timeout=30,
            check=True,
        )
        probe = json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise EvidenceError("ffprobe could not validate the Phase 1 A/V source") from exc
    streams = probe.get("streams") if isinstance(probe, dict) else []
    streams = streams if isinstance(streams, list) else []
    stream_types = sorted(
        {
            str(item.get("codec_type"))
            for item in streams
            if isinstance(item, Mapping) and item.get("codec_type")
        }
    )
    _require({"audio", "video"}.issubset(stream_types), "source must contain audio and video")
    return {
        "path": str(source),
        "name": source.name,
        "sha256": _sha256(source),
        "bytes": source.stat().st_size,
        "duration_seconds": float((probe.get("format") or {}).get("duration") or 0.0),
        "stream_types": stream_types,
    }


def _materialize_frame_audio_source(frame: Path, audio: Path, output: Path) -> Path:
    frame = frame.expanduser().resolve()
    audio = audio.expanduser().resolve()
    _require(frame.is_file(), f"frame is not a file: {frame}")
    _require(audio.is_file(), f"audio is not a file: {audio}")
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-loop",
                "1",
                "-i",
                str(frame),
                "-i",
                str(audio),
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(output),
            ],
            timeout=120,
            check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError("ffmpeg could not materialize the frame/WAV source") from exc
    _inspect_source(output)
    return output


def _cli_result(payload: Mapping[str, Any], command: str) -> Mapping[str, Any]:
    _require(payload.get("schema_version") == "livepeer.cli.v1", f"{command} CLI schema is invalid")
    _require(payload.get("command") == command, f"expected {command!r} CLI capture")
    _require(payload.get("ok") is True, f"{command} CLI capture did not pass")
    result = payload.get("result")
    _require(isinstance(result, Mapping), f"{command} CLI result is missing")
    return result


def _paid_sampling_request(
    provenance: Mapping[str, Any],
    run_capture: Mapping[str, Any],
) -> tuple[float, float]:
    """Resolve the paid frame bound from captured, producer-owned request state."""

    candidates = (
        provenance.get("execution"),
        run_capture.get("request"),
        (run_capture.get("result") or {}).get("request")
        if isinstance(run_capture.get("result"), Mapping)
        else None,
    )
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        duration = candidate.get("duration_seconds")
        max_fps = candidate.get("max_fps")
        if (
            isinstance(duration, (int, float))
            and not isinstance(duration, bool)
            and isinstance(max_fps, (int, float))
            and not isinstance(max_fps, bool)
        ):
            duration_value = float(duration)
            max_fps_value = float(max_fps)
            _require(
                duration_value > 0
                and max_fps_value > 0
                and duration_value * max_fps_value <= 1,
                "captured paid vision request is not architecturally one-frame",
            )
            return duration_value, max_fps_value
    raise EvidenceError(
        "captured run lacks requested duration_seconds/max_fps; "
        "paid vision sampling cannot be proven"
    )


def _required_doctor_capabilities(payload: Mapping[str, Any]) -> list[str]:
    result = _cli_result(payload, "doctor")
    _require(result.get("pack") == "meeting-memory", "doctor used a different pack")
    _require(result.get("provider") == "endpoint", "doctor did not use endpoint provider")
    checks = result.get("checks")
    checks = checks if isinstance(checks, list) else []
    required = {"audio.transcribe.stream", "vision.screen_understanding"}
    ready = {
        str(item.get("capability"))
        for item in checks
        if isinstance(item, Mapping)
        and item.get("capability") in required
        and item.get("ok") is True
        and bool(item.get("runner_url"))
    }
    _require(ready == required, "doctor did not resolve every required live endpoint route")
    return sorted(ready)


def _run_live_session(
    *,
    session_dir: Path,
    source: Path,
    python: Path,
    duration_seconds: float,
    max_fps: float,
    audio_max_total_units: int,
    max_cost_usd: float,
    runner: CommandRunner = _subprocess_runner,
) -> None:
    """Invoke the installed CLI. This is the only path that initiates paid calls."""

    _require(duration_seconds > 0, "--duration must be positive")
    _require(max_fps > 0, "--max-fps must be positive")
    _require(
        duration_seconds * max_fps <= 1,
        "paid meeting-memory vision requires duration * max_fps <= 1 "
        "so the session is architecturally one-frame",
    )
    _require(bool(os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")), "endpoint API key is not loaded")
    _require(bool(os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL")), "endpoint base URL is not loaded")
    session_dir = session_dir.expanduser().resolve()
    session_dir.mkdir(parents=True, exist_ok=True)
    source_evidence = _inspect_source(source)
    workflow_sha = _sha256(CANONICAL_WORKFLOW)
    environment = _command_environment()

    with tempfile.TemporaryDirectory(prefix="phase1-installed-cli-") as raw_cwd:
        cwd = Path(raw_cwd)
        installed = _capture_product_provenance(
            python, runner=runner, cwd=cwd, environment=environment
        )
        provenance: dict[str, Any] = {
            "schema_version": PROVENANCE_VERSION,
            "producer": "scripts/run_meeting_memory_live_runner_e2e.py",
            "created_at": _utc_now(),
            "state": "prepared",
            "workflow": {
                "path": "workflow-packs/meeting-memory/workflow.json",
                "sha256_before": workflow_sha,
                "sha256_after": None,
            },
            "source": source_evidence,
            "installed": installed,
            "execution": {
                "interface": "livepeer-roboflow CLI",
                "command": "run-session",
                "provider": "endpoint",
                "real_network_requested": True,
                "duration_seconds": duration_seconds,
                "max_fps": max_fps,
                "vision_frame_budget": 1,
                "model_input_kind": "image",
                "video_uploaded_to_model": False,
                "audio_max_total_units": audio_max_total_units,
                "max_cost_usd": max_cost_usd,
            },
        }
        provenance_path = session_dir / PROVENANCE_NAME
        _write_json_atomic(provenance_path, provenance)

        common = ("--packs-root", str(PACKS_ROOT))
        validate = runner(
            _cli_argv(
                python,
                "validate",
                "meeting-memory",
                "--runners-toml",
                str(RUNNERS_TOML),
                *common,
                "--json",
            ),
            cwd,
            environment,
            120.0,
        )
        _write_json_atomic(session_dir / VALIDATE_CAPTURE_NAME, validate.payload)
        doctor = runner(
            _cli_argv(
                python,
                "doctor",
                "meeting-memory",
                "--source",
                str(source.resolve()),
                "--provider",
                "endpoint",
                "--runners-toml",
                str(RUNNERS_TOML),
                "--sessions-root",
                str(session_dir.parent),
                "--timeout",
                "30",
                *common,
                "--json",
            ),
            cwd,
            environment,
            120.0,
        )
        _write_json_atomic(session_dir / DOCTOR_CAPTURE_NAME, doctor.payload)
        _required_doctor_capabilities(doctor.payload)

        try:
            run = runner(
                _cli_argv(
                    python,
                    "run-session",
                    "meeting-memory",
                    "--source",
                    str(source.resolve()),
                    "--provider",
                    "endpoint",
                    "--duration",
                    str(duration_seconds),
                    "--max-fps",
                    str(max_fps),
                    "--audio-max-total-units",
                    str(audio_max_total_units),
                    "--max-cost-usd",
                    str(max_cost_usd),
                    "--session-dir",
                    str(session_dir),
                    "--runners-toml",
                    str(RUNNERS_TOML),
                    *common,
                    "--json",
                ),
                cwd,
                environment,
                1_200.0,
            )
        except BaseException:
            provenance["state"] = "failed"
            provenance["workflow"]["sha256_after"] = _sha256(CANONICAL_WORKFLOW)
            _write_json_atomic(provenance_path, provenance)
            raise
        run_capture = dict(run.payload)
        run_capture["request"] = {
            "provider": "endpoint",
            "duration_seconds": duration_seconds,
            "max_fps": max_fps,
            "vision_frame_budget": 1,
        }
        _write_json_atomic(session_dir / RUN_CAPTURE_NAME, run_capture)
        run_result = _cli_result(run.payload, "run-session")
        provenance["state"] = str(run_result.get("state") or "")
        provenance["session_id"] = run_result.get("session_id")
        provenance["workflow"]["sha256_after"] = _sha256(CANONICAL_WORKFLOW)
        _write_json_atomic(provenance_path, provenance)
        _require(provenance["state"] == "completed", "installed CLI session did not complete")


def _walk(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            yield from _walk(child)


def _paid_modalities(raw_result: Any) -> dict[str, dict[str, Any]]:
    observed: dict[str, list[dict[str, Any]]] = {"audio": [], "vision": []}
    for node in _walk(raw_result):
        usage = node.get("usage")
        if not isinstance(usage, Mapping):
            continue
        try:
            units = int(usage.get("actual_units") or 0)
            maximum = int(
                usage.get("max_total_units")
                or (usage.get("budget") or {}).get("max_total_units")
                or 0
            )
        except (TypeError, ValueError):
            continue
        if units < 1:
            continue
        context = json.dumps(node, sort_keys=True, default=str).lower()
        modality = None
        if any(token in context for token in ("transcript", "audio", "nemo", "whisper")):
            modality = "audio"
        elif any(token in context for token in ("visual", "vision", "florence", "image")):
            modality = "vision"
        if modality:
            visual_result = (
                node.get("visual_result")
                if isinstance(node.get("visual_result"), Mapping)
                else {}
            )
            observed[modality].append(
                {
                    "actual_units": units,
                    "max_total_units": maximum,
                    "payment_metadata_present": usage.get("payment_metadata_present") is True,
                    "jobs_opened": int(usage.get("jobs_opened") or 0),
                    "model_input_kind": usage.get("model_input_kind"),
                    "video_uploaded_to_model": usage.get("video_uploaded_to_model"),
                    "model_input_width": int(usage.get("model_input_width") or 0),
                    "model_input_height": int(usage.get("model_input_height") or 0),
                    "model_input_bytes": int(usage.get("model_input_bytes") or 0),
                    "model_input_sha256": str(
                        usage.get("model_input_sha256") or ""
                    ),
                    "model_input_frame_index": int(
                        usage.get("model_input_frame_index") or 0
                    ),
                    "capability": str(
                        usage.get("capability")
                        or node.get("capability")
                        or visual_result.get("capability")
                        or ""
                    ),
                    "offering": str(
                        usage.get("offering")
                        or node.get("offering")
                        or visual_result.get("offering")
                        or ""
                    ),
                    "job_ids": list(usage.get("job_ids") or []),
                    "catalog_compatibility_verified": usage.get(
                        "catalog_compatibility_verified"
                    ),
                    "catalog_selection_method": usage.get(
                        "catalog_selection_method"
                    ),
                    "interaction_mode": usage.get("interaction_mode"),
                    "accepts_image_input": usage.get("accepts_image_input"),
                    "image_generation": usage.get("image_generation"),
                    "text_only": usage.get("text_only"),
                    "catalog_selection": (
                        dict(usage.get("catalog_selection"))
                        if isinstance(usage.get("catalog_selection"), Mapping)
                        else {}
                    ),
                }
            )
    result: dict[str, dict[str, Any]] = {}
    for modality, rows in observed.items():
        _require(rows, f"workflow result lacks paid {modality} usage")
        units = max(int(row["actual_units"]) for row in rows)
        maximum = max(int(row["max_total_units"]) for row in rows)
        _require(maximum >= units, f"{modality} work units exceed the captured cap")
        payment = any(row["payment_metadata_present"] for row in rows)
        _require(payment, f"workflow result lacks {modality} payment metadata")
        result[modality] = {
            "actual_units": units,
            "max_total_units": maximum,
            "payment_metadata_present": True,
        }
        if modality == "vision":
            row = max(rows, key=lambda item: int(item["actual_units"]))
            _require(
                units == maximum == 1
                and row["jobs_opened"] == 1
                and row["model_input_kind"] == "image"
                and row["video_uploaded_to_model"] is False
                and 0 < row["model_input_width"] <= 512
                and 0 < row["model_input_height"] <= 512
                and 0 < row["model_input_bytes"] <= 1024 * 1024
                and row["catalog_compatibility_verified"] is True
                and row["catalog_selection_method"]
                == "livepeer_modules.choose_image_understanding"
                and row["interaction_mode"] == "http-reqresp@v0"
                and row["accepts_image_input"] is True
                and row["image_generation"] is False
                and row["text_only"] is False
                and row["catalog_selection"].get(
                    "catalog_compatibility_verified"
                )
                is True
                and row["catalog_selection"].get("selected_capability")
                == row["capability"]
                and row["catalog_selection"].get("selected_offering")
                == row["offering"],
                "paid vision must be one bounded image operation with no video upload",
            )
            _require(
                re.fullmatch(r"[0-9a-f]{64}", row["model_input_sha256"]) is not None,
                "paid vision usage lacks the actual model-input sha256",
            )
            result[modality].update(
                {
                    "provider": "endpoint",
                    "operation_count": 1,
                    "jobs_opened": 1,
                    "model_input_kind": "image",
                    "video_uploaded_to_model": False,
                    "model_input_width": row["model_input_width"],
                    "model_input_height": row["model_input_height"],
                    "model_input_bytes": row["model_input_bytes"],
                    "model_input_sha256": row["model_input_sha256"],
                    "model_input_frame_index": row["model_input_frame_index"],
                    "capability": row["capability"],
                    "offering": row["offering"],
                    "job_ids": row["job_ids"],
                    "catalog_compatibility_verified": True,
                    "catalog_selection_method": row["catalog_selection_method"],
                    "interaction_mode": row["interaction_mode"],
                    "accepts_image_input": True,
                    "image_generation": False,
                    "text_only": False,
                    "catalog_selection": dict(row["catalog_selection"]),
                }
            )
    return result


def _event_contract(session_dir: Path, session_id: str) -> tuple[list[Event], bool]:
    rows = _load_jsonl(session_dir / "events.jsonl", "session event log")
    _require(rows, "session event log is empty")
    try:
        events = [Event.model_validate(row) for row in rows]
    except ValidationError as exc:
        raise EvidenceError("session event log violates livepeer.event.v1") from exc
    _require(all(item.session_id == session_id for item in events), "event log has foreign session ids")
    event_ids = [item.event_id for item in events]
    _require(len(event_ids) == len(set(event_ids)), "event log contains duplicate ids")
    seen: set[str] = set()
    by_producer: dict[str, float] = {}
    ordering_valid = True
    for event in events:
        if any(cause not in seen for cause in event.causal_event_ids):
            ordering_valid = False
        seen.add(event.event_id)
        if (
            event.media_start_seconds is not None
            and event.media_end_seconds is not None
            and event.media_end_seconds < event.media_start_seconds
        ):
            ordering_valid = False
        if event.media_start_seconds is not None:
            producer = event.producer_step_id or ""
            previous = by_producer.get(producer)
            if previous is not None and event.media_start_seconds < previous:
                ordering_valid = False
            by_producer[producer] = event.media_start_seconds
    _require(ordering_valid, "session events are not causally/media ordered")
    return events, ordering_valid


def _artifact_contract(
    session_dir: Path, session_id: str
) -> tuple[ArtifactManifest, list[dict[str, Any]]]:
    try:
        manifest = ArtifactManifest.model_validate_json(
            (session_dir / "artifact-manifest.json").read_text(encoding="utf-8")
        )
    except (OSError, ValidationError) as exc:
        raise EvidenceError("session artifact manifest is invalid") from exc
    _require(manifest.session_id == session_id, "artifact manifest has a foreign session id")
    requirements = list(
        load_pack("meeting-memory", packs_root=PACKS_ROOT).manifest.artifacts.required
    )
    declared = {item.kind for item in requirements}
    observed = {item.kind for item in manifest.artifacts}
    _require(declared.issubset(observed), "artifact manifest omits declared pack artifacts")
    by_kind = {item.kind: item for item in manifest.artifacts}
    for requirement in requirements:
        entry = by_kind[requirement.kind]
        if requirement.on_missing == "fail":
            _require(not entry.missing, f"hard-required artifact {entry.kind!r} is missing")
        elif entry.missing:
            _require(
                manifest.degraded
                and any(requirement.kind in reason for reason in manifest.degradation_reasons),
                f"degradable artifact {entry.kind!r} is missing without an explanation",
            )
    artifacts: list[dict[str, Any]] = []
    for entry in manifest.artifacts:
        if entry.missing:
            continue
        _require(bool(entry.local_path and entry.checksum), f"artifact {entry.kind!r} lacks provenance")
        local_path = Path(str(entry.local_path)).resolve()
        _require(_inside(local_path, session_dir), "artifact path escapes the session directory")
        _require(local_path.is_file(), f"artifact file is missing: {entry.kind}")
        checksum = _sha256(local_path)
        _require(entry.checksum == f"sha256:{checksum}", f"artifact checksum mismatch: {entry.kind}")
        artifacts.append(
            {
                "artifact_id": entry.artifact_id,
                "kind": entry.kind,
                "name": Path(entry.uri).name or entry.kind,
                "sha256": checksum,
                "bytes": local_path.stat().st_size,
            }
        )
    _require(artifacts, "session has no artifacts")
    return manifest, artifacts


def _search_contract(
    session_dir: Path, session_id: str, event_ids: set[str]
) -> tuple[SearchIndex, list[SearchDocument]]:
    try:
        index = SearchIndex.model_validate_json(
            (session_dir / "search-index/index.json").read_text(encoding="utf-8")
        )
        documents = [
            SearchDocument.model_validate(row)
            for row in _load_jsonl(
                session_dir / "search-index/documents.jsonl", "search documents"
            )
        ]
    except (OSError, ValidationError) as exc:
        raise EvidenceError("session search index violates its schema") from exc
    _require(index.session_id == session_id, "search index has a foreign session id")
    _require(documents, "session search index is empty")
    _require(all(item.session_id == session_id for item in documents), "search has foreign session ids")
    _require(
        all(not item.source_event_id or item.source_event_id in event_ids for item in documents),
        "search document references an unknown event",
    )
    declared_count = (index.metadata or {}).get("document_count")
    if declared_count is not None:
        _require(int(declared_count) == len(documents), "search index count is stale")
    return index, documents


def _observe_budget_enforcement() -> bool:
    """Exercise active runtime cancellation locally without inference or network I/O."""

    pack = copy.deepcopy(load_pack("meeting-memory", packs_root=PACKS_ROOT))
    pack.manifest.runtime.max_duration_seconds = 0.05
    pack.manifest.runtime.heartbeat_seconds = 0.01
    pack.manifest.runtime.cancellation_grace_seconds = 0.5
    cancelled = threading.Event()
    stopped = threading.Event()

    def blocking_runner(_workflow: Any, _params: dict[str, Any]) -> list[Any]:
        try:
            cancelled.wait(2)
            return []
        finally:
            stopped.set()

    setattr(blocking_runner, "cancel", lambda _reason: cancelled.set())
    with tempfile.TemporaryDirectory(prefix="phase1-budget-evidence-") as raw_dir:
        try:
            SessionRuntime().run(
                pack,
                {"source": "local-budget-probe"},
                session_dir=raw_dir,
                duration_seconds=1,
                bounded=True,
                engine_runner=blocking_runner,
            )
        except BudgetExceededError:
            status = _load_json(Path(raw_dir) / "status.json", "budget probe status")
            return bool(
                status.get("state") == "expired"
                and (status.get("budget") or {}).get("exceeded") is True
                and stopped.wait(0.1)
                and not any(
                    item.name == "livepeer-workflow-supervised-run" and item.is_alive()
                    for item in threading.enumerate()
                )
            )
    return False


def _validate_provenance(
    provenance: Mapping[str, Any], status: Mapping[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    _require(provenance.get("schema_version") == PROVENANCE_VERSION, "provenance schema is invalid")
    _require(
        provenance.get("producer") == "scripts/run_meeting_memory_live_runner_e2e.py",
        "provenance has an unexpected producer",
    )
    _require(provenance.get("state") == "completed", "provenance is not completed")
    workflow = provenance.get("workflow")
    source = provenance.get("source")
    installed = provenance.get("installed")
    execution = provenance.get("execution")
    _require(isinstance(workflow, Mapping), "workflow provenance is missing")
    canonical_sha = _sha256(CANONICAL_WORKFLOW)
    _require(workflow.get("path") == "workflow-packs/meeting-memory/workflow.json", "workflow path differs")
    _require(workflow.get("sha256_before") == canonical_sha, "pre-run workflow hash differs")
    _require(workflow.get("sha256_after") == canonical_sha, "workflow changed during the run")
    _require(isinstance(source, Mapping), "source provenance is missing")
    source_path = Path(str(source.get("path") or ""))
    _require(source_path.is_file(), "captured source no longer exists")
    _require(_sha256(source_path) == source.get("sha256"), "captured source changed after the run")
    _require({"audio", "video"}.issubset(set(source.get("stream_types") or [])), "source is not A/V")
    _require(isinstance(installed, Mapping), "installed product provenance is missing")
    _require(installed.get("working_directory_outside_repo") is True, "CLI did not run outside repo")
    _require(installed.get("pythonpath_cleared") is True, "CLI run retained PYTHONPATH")
    inference = installed.get("inference")
    _require(isinstance(inference, Mapping) and inference.get("checkout_import") is False, "inference checkout import")
    _require(isinstance(execution, Mapping), "execution provenance is missing")
    _require(execution.get("command") == "run-session", "execution did not use run-session")
    _require(execution.get("provider") == "endpoint", "execution provider differs")
    _require(execution.get("real_network_requested") is True, "execution was not marked live")
    _require(provenance.get("session_id") == status.get("session_id"), "provenance/status ids differ")
    return dict(source), dict(installed)


def _safe_cli_capture(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the actual stable JSON envelope; CLI redaction has already run."""

    return json.loads(json.dumps(payload))


def _assert_secret_free(value: Mapping[str, Any]) -> None:
    encoded = json.dumps(value, sort_keys=True)
    secret_values = [
        os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", ""),
        os.getenv("LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON", ""),
    ]
    _require(not any(secret and secret in encoded for secret in secret_values), "evidence contains a configured secret")
    _require("Bearer " not in encoded and "-----BEGIN " not in encoded, "evidence contains credential material")


def build_evidence(
    inputs: EvidenceInputs,
    *,
    budget_observer: Callable[[], bool] = _observe_budget_enforcement,
) -> dict[str, Any]:
    """Validate captured product state and build the authoritative Phase 1 document."""

    session_dir = inputs.session_dir.expanduser().resolve()
    status = _load_json(session_dir / "status.json", "session status")
    _require(status.get("state") == "completed", "session runtime did not complete")
    _require(status.get("pack_id") == "meeting-memory", "status belongs to another pack")
    session_id = str(status.get("session_id") or "")
    _require(bool(session_id), "session status lacks an id")

    provenance = _load_json(
        inputs.provenance_path or session_dir / PROVENANCE_NAME, "session provenance"
    )
    source, installed = _validate_provenance(provenance, status)
    validate_capture = _load_json(
        inputs.validate_path or session_dir / VALIDATE_CAPTURE_NAME, "validate capture"
    )
    doctor_capture = _load_json(
        inputs.doctor_path or session_dir / DOCTOR_CAPTURE_NAME, "doctor capture"
    )
    run_capture = _load_json(inputs.run_path or session_dir / RUN_CAPTURE_NAME, "run capture")

    validate_result = _cli_result(validate_capture, "validate")
    _require(validate_result.get("pack") == "meeting-memory", "validate used another pack")
    ready_capabilities = _required_doctor_capabilities(doctor_capture)
    run_result = _cli_result(run_capture, "run-session")
    _require(run_result.get("pack") == "meeting-memory", "run-session used another pack")
    _require(run_result.get("provider") == "endpoint", "run-session used another provider")
    _require(run_result.get("state") == "completed", "run-session capture is not completed")
    _require(run_result.get("session_id") == session_id, "run-session/status ids differ")

    workflow_result = _load_json(session_dir / "workflow-result.json", "workflow result")
    modalities = _paid_modalities(workflow_result.get("raw_result"))
    vision = modalities["vision"]
    execution_provenance = (
        provenance.get("execution")
        if isinstance(provenance.get("execution"), Mapping)
        else {}
    )
    requested_duration, requested_max_fps = _paid_sampling_request(
        provenance, run_capture
    )
    vision.update(
        {
            "schema_version": "livepeer.paid_vision_t2.v1",
            "paid": True,
            "real_network": True,
            "operation": "screen_understanding",
            "input_kind": "extracted_frame",
            "input_count": 1,
            "operation_count": 1,
            "job_count": len(vision.get("job_ids") or []),
            "input": {
                "sha256": vision.get("model_input_sha256"),
                "bytes": vision.get("model_input_bytes"),
                "width": vision.get("model_input_width"),
                "height": vision.get("model_input_height"),
            },
            "extraction": {
                "frame_count": 1,
                "source_sha256": source.get("sha256"),
                "frame_index": vision.get("model_input_frame_index"),
            },
            "sampling": {
                "requested_duration_seconds": requested_duration,
                "requested_max_fps": requested_max_fps,
                "requested_frame_ceiling": 1,
            },
        }
    )
    events, ordering = _event_contract(session_dir, session_id)
    manifest, artifacts = _artifact_contract(session_dir, session_id)
    _index, documents = _search_contract(
        session_dir, session_id, {item.event_id for item in events}
    )
    status_counts = status.get("counts") or {}
    _require(int(status_counts.get("events") or 0) == len(events), "status/event count differs")
    _require(int(status_counts.get("artifacts") or 0) == len(manifest.artifacts), "status/artifact count differs")
    _require(int(status_counts.get("search_documents") or 0) == len(documents), "status/search count differs")
    _require(
        bool(status.get("degraded")) == bool(manifest.degraded),
        "status/manifest degradation flags differ",
    )
    _require(
        set(status.get("degradation_reasons") or [])
        == set(manifest.degradation_reasons or []),
        "status/manifest degradation reasons differ",
    )
    runtime_budget = status.get("budget")
    _require(isinstance(runtime_budget, Mapping), "runtime budget snapshot is missing")
    _require(runtime_budget.get("bounded") is True, "runtime session was not bounded")
    _require(runtime_budget.get("exceeded") is False, "runtime session exceeded its budget")
    budget_enforcement = budget_observer()
    _require(budget_enforcement, "active SessionRuntime budget cancellation was not observed")

    actual_units = sum(int(item["actual_units"]) for item in modalities.values())
    max_units = sum(int(item["max_total_units"]) for item in modalities.values())
    _require(actual_units > 0 and max_units >= actual_units, "paid work-unit evidence is invalid")
    captured_at = str(status.get("updated_at") or "")
    _require(bool(captured_at), "runtime status has no completion timestamp")

    evidence = {
        "schema_version": SCHEMA_VERSION,
        "evidence_kind": "phase1_meeting_memory_live_e2e",
        "evidence_id": f"phase1-meeting-memory-{_utc_id()}",
        "captured_at": captured_at,
        "composed_at": _utc_now(),
        "tier": "T2",
        "scope": "meeting-memory-merged-pack",
        "status": "passed",
        "secret_free": True,
        "real_network": True,
        "human_interaction_required": False,
        "producer": "scripts/run_meeting_memory_live_runner_e2e.py",
        "pack": "meeting-memory",
        "workflow": {
            "path": "workflow-packs/meeting-memory/workflow.json",
            "sha256": _sha256(CANONICAL_WORKFLOW),
            "unmodified_during_run": True,
        },
        "validate": {
            "passed": True,
            "command": "validate",
            "capture": _safe_cli_capture(validate_capture),
        },
        "doctor": {
            "passed": True,
            "command": "doctor",
            "live_remote_probes": True,
            "required_capabilities_ready": ready_capabilities,
            "capture": _safe_cli_capture(doctor_capture),
        },
        "execution": {
            "merged_canonical_repo": True,
            "interface": "livepeer-roboflow CLI",
            "command": "run-session",
            "real_audio_inference": True,
            "real_vision_inference": True,
            "runtime_supervised": True,
            "provider": "endpoint",
            "session_id": session_id,
            "source": {
                "agent_drivable": True,
                "name": source.get("name"),
                "sha256": source.get("sha256"),
                "bytes": source.get("bytes"),
                "duration_seconds": source.get("duration_seconds"),
                "stream_types": source.get("stream_types"),
            },
            "installed_product": installed,
            "capture": _safe_cli_capture(run_capture),
        },
        "session": {
            "state": status.get("state"),
            "degraded": bool(status.get("degraded")),
            "degradation_reasons": list(status.get("degradation_reasons") or []),
            "declared_artifact_count": len(manifest.artifacts),
            "materialized_artifact_count": len(artifacts),
            "missing_artifact_count": sum(1 for item in manifest.artifacts if item.missing),
            "degradation_policy_satisfied": True,
            "status_sha256": _sha256(session_dir / "status.json"),
            "events_sha256": _sha256(session_dir / "events.jsonl"),
            "artifact_manifest_sha256": _sha256(session_dir / "artifact-manifest.json"),
            "workflow_result_sha256": _sha256(session_dir / "workflow-result.json"),
            "search_index_sha256": _sha256(session_dir / "search-index/index.json"),
            "runtime_budget": dict(runtime_budget),
        },
        "assertions": {
            "events_schema_valid": True,
            "event_ordering_valid": ordering,
            "artifact_manifest_complete": True,
            "artifact_checksums_present": True,
            "usage_metadata_present": True,
            "payment_metadata_present": True,
            "budget_enforcement_observed": budget_enforcement,
        },
        "budget": {
            "bounded": True,
            "actual_units": actual_units,
            "max_units": max_units,
            "max_cost_usd": (provenance.get("execution") or {}).get("max_cost_usd"),
            "modalities": modalities,
        },
        "counts": {
            "events": len(events),
            "artifacts": len(artifacts),
            "search_documents": len(documents),
        },
        "artifacts": artifacts,
    }
    _assert_secret_free(evidence)
    return evidence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-session", action="store_true", help="perform the paid live CLI run")
    parser.add_argument("--source", type=Path, help="finite A/V file consumed by the product CLI")
    parser.add_argument("--frame", type=Path, help="compatibility input: still image")
    parser.add_argument("--audio", type=Path, help="compatibility input: WAV/audio file")
    parser.add_argument("--source-out", type=Path, help="output A/V path for --frame/--audio")
    parser.add_argument("--python", type=Path, default=Path(sys.executable), help="Python with the product wheel installed")
    parser.add_argument("--duration", type=float, default=8.0)
    parser.add_argument("--max-fps", type=float, default=0.1)
    parser.add_argument("--audio-max-total-units", type=int, default=24)
    parser.add_argument("--max-cost-usd", type=float, default=2.0)
    parser.add_argument("--session-dir", type=Path, required=True)
    parser.add_argument("--evidence-out", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.run_session:
            if args.source is not None:
                _require(args.frame is None and args.audio is None, "--source cannot be combined with --frame/--audio")
                source = args.source
            else:
                _require(args.frame is not None and args.audio is not None, "live mode requires --source or both --frame and --audio")
                source_out = args.source_out or args.session_dir.parent / "phase1-meeting-memory-source.mp4"
                source = _materialize_frame_audio_source(args.frame, args.audio, source_out)
            _run_live_session(
                session_dir=args.session_dir,
                source=source,
                python=args.python,
                duration_seconds=args.duration,
                max_fps=args.max_fps,
                audio_max_total_units=args.audio_max_total_units,
                max_cost_usd=args.max_cost_usd,
            )
        evidence = build_evidence(EvidenceInputs(session_dir=args.session_dir))
        _write_json_atomic(args.evidence_out, evidence)
    except EvidenceError as exc:
        print(f"phase1 evidence refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(evidence, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
