#!/usr/bin/env python3
"""Run or resume the canonical Phase 2 live session and emit T2 evidence.

The default/resume path is network-free: it inspects an already completed
three ``SessionRuntime`` directories (Tier 1 file, Tier 2 command sidecar, and
Tier 3 ``obs://`` backed by managed MediaMTX) and composes them with separately
captured stock, local-ingest, and paid-provider evidence. ``--run-session`` is
the only mode that performs inference calls. It intentionally runs all three
bounded sessions and records provenance before each execution so a later resume
can prove which workflow, adapter, source, installed Roboflow distribution, and
cleanup outcome were used.

Credentials are read from the process environment and are never persisted or printed.
Load ``.env`` in the calling shell when intentionally running the live mode.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import urlencode, urlparse
from urllib.request import urlopen


REPO_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_WORKFLOW = REPO_ROOT / "workflow-packs" / "meeting-memory" / "workflow.json"
PACKS_ROOT = REPO_ROOT / "workflow-packs"
DEFAULT_EVIDENCE_DIR = REPO_ROOT / "gates" / "phase-2" / "evidence"
DEFAULT_OUTPUT = DEFAULT_EVIDENCE_DIR / "phase2-live-e2e.json"
PROVENANCE_NAME = "phase2-session-provenance.json"
REFERENCE_CHECKOUTS = (
    REPO_ROOT / "references" / "roboflow-inference",
    REPO_ROOT.parent / "roboflow-inference",
)

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pydantic import ValidationError  # noqa: E402

from livepeer_roboflow.capabilities import CapabilityBroker  # noqa: E402
from livepeer_roboflow.ingest import default_registry  # noqa: E402
from livepeer_roboflow.packs.loader import load_pack  # noqa: E402
from livepeer_roboflow.schemas import (  # noqa: E402
    ArtifactManifest,
    Event,
    SearchDocument,
    SearchIndex,
)
from livepeer_roboflow.session_runtime import (  # noqa: E402
    BudgetExceededError,
    SessionRuntime,
)


class EvidenceError(RuntimeError):
    """Raised when captured material cannot honestly support passing evidence."""


@dataclass(frozen=True)
class EvidenceInputs:
    sessions_root: Path
    parity_path: Path = DEFAULT_EVIDENCE_DIR / "workflow-runtime-parity.json"
    local_path: Path = DEFAULT_EVIDENCE_DIR / "ingest-local-contract.json"
    mediamtx_path: Path = DEFAULT_EVIDENCE_DIR / "mediamtx-rtmp-e2e.json"
    provider_path: Path = DEFAULT_EVIDENCE_DIR / "capability-provider-parity.json"
    audio_path: Path = DEFAULT_EVIDENCE_DIR / "audio-runtime-live.json"


@dataclass(frozen=True)
class TierRunSpec:
    """One independently durable Phase 2 live ingest-tier execution."""

    tier: int
    source_type: str
    source_uri: str
    session_dir: Path
    source_fixture: Path

    @property
    def provenance_path(self) -> Path:
        return self.session_dir / PROVENANCE_NAME


TIER_SESSION_DIRS = {1: "tier-1-file", 2: "tier-2-command", 3: "tier-3-obs"}
TIER_SOURCE_TYPES = {1: "file", 2: "command", 3: "obs"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _utc_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} is unavailable or invalid JSON: {path}") from exc
    if not isinstance(payload, dict):
        raise EvidenceError(f"{label} must be a JSON object: {path}")
    return payload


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
        if not isinstance(row, dict):
            raise EvidenceError(f"{label} line {number} must be an object")
        rows.append(row)
    return rows


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise EvidenceError(message)


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _installed_inference() -> dict[str, Any]:
    """Return safe installed-distribution provenance or reject a checkout import."""

    import inference

    module_path = Path(inference.__file__ or "").resolve()
    _require(module_path.is_file(), "the imported inference module has no file provenance")
    for checkout in REFERENCE_CHECKOUTS:
        _require(
            not _inside(module_path, checkout),
            f"authoritative live proof cannot import inference from {checkout}",
        )
    try:
        distribution = importlib.metadata.distribution("inference")
    except importlib.metadata.PackageNotFoundError as exc:
        raise EvidenceError("the published inference distribution is not installed") from exc
    distribution_root = Path(distribution.locate_file("")).resolve()
    _require(
        _inside(module_path, distribution_root),
        "inference was imported outside its installed distribution",
    )
    return {
        "name": "inference",
        "version": distribution.version,
        "module_path": str(module_path),
        "distribution_path": str(distribution_root),
        "checkout_import": False,
    }


def _inspect_av_source(source: Path) -> dict[str, Any]:
    """Use ffprobe to prove a local fixture contains both audio and video."""

    source = source.resolve()
    _require(source.is_file(), f"live source is not a file: {source}")
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=index,codec_type,codec_name",
        "-of",
        "json",
        str(source),
    ]
    try:
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        probe = json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise EvidenceError("ffprobe could not validate the live A/V source") from exc
    streams = probe.get("streams") if isinstance(probe, dict) else None
    streams = streams if isinstance(streams, list) else []
    stream_types = {
        str(row.get("codec_type"))
        for row in streams
        if isinstance(row, dict) and row.get("codec_type")
    }
    _require({"audio", "video"}.issubset(stream_types), "source must contain audio and video")
    return {
        "path": str(source),
        "name": source.name,
        "sha256": _sha256(source),
        "bytes": source.stat().st_size,
        "duration_seconds": float((probe.get("format") or {}).get("duration") or 0.0),
        "stream_types": sorted(stream_types),
        "streams": [
            {
                "index": row.get("index"),
                "codec_type": row.get("codec_type"),
                "codec_name": row.get("codec_name"),
            }
            for row in streams
            if isinstance(row, dict)
        ],
    }


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _paid_sampling_request(
    provenance: Mapping[str, Any],
    run_manifest: Mapping[str, Any],
) -> tuple[float, float]:
    """Resolve and validate a tier's producer-owned one-frame request."""

    bounds = (
        run_manifest.get("bounds")
        if isinstance(run_manifest.get("bounds"), Mapping)
        else {}
    )
    candidates = (
        provenance.get("execution"),
        {
            "duration_seconds": bounds.get("per_tier_duration_seconds"),
            "max_fps": bounds.get("max_fps"),
        },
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
        "captured tier lacks requested duration_seconds/max_fps and the "
        "canonical phase2 live-run manifest cannot supply them"
    )


def _clock_id(timebase: Mapping[str, Any]) -> str:
    encoded = json.dumps(dict(timebase), sort_keys=True, separators=(",", ":")).encode()
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _process_running(process: Any) -> bool:
    return process is not None and callable(getattr(process, "poll", None)) and process.poll() is None


class _ObservedResolvedSource:
    """Transparent resolved-source wrapper that records the runtime-owned stop."""

    def __init__(self, inner: Any, record: dict[str, Any]) -> None:
        self._inner = inner
        self._record = record
        self.adapter = inner.adapter
        self.plan = inner.plan

    def open_audio_tap(self) -> Any:
        return self._inner.open_audio_tap()

    @property
    def media_pts_tracker(self) -> Any:
        return self._inner.media_pts_tracker

    def stop(self) -> None:
        process = getattr(self.adapter, "_process", None)
        self._record["stop_called"] = True
        self._record["owned_process"] = process is not None
        self._record["process_pid"] = getattr(process, "pid", None)
        try:
            self._inner.stop()
        finally:
            self._record["process_stopped"] = not _process_running(process)
            self._record["cleanup_observed"] = self._record["process_stopped"]


class _RecordingRegistry:
    """Capture the exact source plans selected inside ``SessionRuntime.run``."""

    def __init__(self, registry: Any, *, on_listener: Callable[[Mapping[str, Any]], None] | None = None) -> None:
        self._registry = registry
        self._on_listener = on_listener
        self.records: list[dict[str, Any]] = []

    def resolve_source(self, uri: str, **kwargs: Any) -> Any:
        resolved = self._registry.resolve_source(uri, **kwargs)
        # All three evidence inputs are finite views of the same fixture. The
        # network-shaped Tier-2/3 branches would otherwise be treated as
        # reconnecting live streams and could only terminate by expiring the
        # runtime budget. Marking the runtime-owned fanout finite lets EOF yield
        # a completed session while the duration budget remains a safety bound.
        if resolved.plan.adapter_id == "ffmpeg-fanout":
            resolved.plan = replace(
                resolved.plan,
                metadata={**dict(resolved.plan.metadata), "finite_source": True},
            )
        record: dict[str, Any] = {
            "resolve_order": len(self.records) + 1,
            "adapter_id": resolved.plan.adapter_id,
            "tier": resolved.plan.tier,
            "plan": resolved.plan.as_dict(),
            "stop_called": False,
            "cleanup_observed": False,
        }
        self.records.append(record)
        observed = _ObservedResolvedSource(resolved, record)
        if resolved.plan.listener is not None and self._on_listener is not None:
            try:
                self._on_listener(resolved.plan.listener.as_dict())
            except BaseException:
                observed.stop()
                raise
        return observed


class _Publisher:
    """Bounded ffmpeg publisher used only by the Tier-3 OBS execution."""

    def __init__(self, source: Path) -> None:
        self.source = source.resolve()
        self.process: subprocess.Popen[Any] | None = None
        self.publish_uri: str | None = None
        self.started_at: str | None = None
        self.stopped_at: str | None = None
        self.returncode: int | None = None
        self.readiness_observed = False

    def start(self, listener: Mapping[str, Any]) -> None:
        _require(self.process is None, "Tier-3 publisher was started more than once")
        publish_uri = str(listener.get("publish_uri") or "")
        _require(publish_uri.startswith("rtmp://127.0.0.1:"), "OBS listener did not expose local RTMP")
        command = [
            "ffmpeg", "-nostdin", "-re", "-i", str(self.source),
            "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "ultrafast",
            "-tune", "zerolatency", "-c:a", "aac", "-f", "flv", publish_uri,
        ]
        try:
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                start_new_session=True,
            )
        except OSError as exc:
            raise EvidenceError("could not start the bounded Tier-3 ffmpeg publisher") from exc
        self.publish_uri = publish_uri
        self.started_at = _utc_now()
        video_uri = str(listener.get("video_uri") or "")
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                break
            try:
                with urlopen(video_uri, timeout=0.25) as response:
                    if int(response.status) == 200:
                        self.readiness_observed = True
                        break
            except OSError:
                time.sleep(0.05)
        if not self.readiness_observed:
            self.stop()
            raise EvidenceError("Tier-3 publisher did not make the managed HLS source readable")

    def stop(self) -> None:
        process = self.process
        if process is None:
            return
        if process.poll() is None:
            try:
                if hasattr(os, "killpg"):
                    os.killpg(process.pid, 15)
                else:
                    process.terminate()
                process.wait(timeout=5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        self.returncode = process.poll()
        self.stopped_at = _utc_now()

    def evidence(self) -> dict[str, Any]:
        process = self.process
        return {
            "required": True,
            "started": self.started_at is not None,
            "started_at": self.started_at,
            "readiness_observed": self.readiness_observed,
            "stopped_at": self.stopped_at,
            "stop_observed": process is not None and not _process_running(process),
            "orphan_processes": 1 if _process_running(process) else 0,
            "returncode": self.returncode,
            "input_open_count": 1,
            "transport": "rtmp_publish",
        }


def _tier_session_specs(sessions_root: Path, source: Path) -> tuple[TierRunSpec, ...]:
    """Build the three agent-drivable source URIs without starting any process."""

    source = source.resolve()
    # Reserve a loopback TCP port for the command sidecar. The sidecar listens,
    # opens the fixture once, and closes the MPEG-TS connection at finite EOF.
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    finally:
        sock.close()
    command_output_uri = f"tcp://127.0.0.1:{port}?listen=1"
    video_uri = f"tcp://127.0.0.1:{port}"
    command_args = [
        "-nostdin", "-re", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "ultrafast",
        "-tune", "zerolatency", "-c:a", "aac", "-f", "mpegts", command_output_uri,
    ]
    command_query = urlencode(
        [("arg", value) for value in command_args] + [("video_uri", video_uri)]
    )
    sources = {
        1: str(source),
        2: f"command://ffmpeg?{command_query}",
        3: "obs://phase2/live-evidence",
    }
    return tuple(
        TierRunSpec(
            tier=tier,
            source_type=TIER_SOURCE_TYPES[tier],
            source_uri=sources[tier],
            session_dir=sessions_root.resolve() / TIER_SESSION_DIRS[tier],
            source_fixture=source,
        )
        for tier in (1, 2, 3)
    )


def _run_tier_session(
    *,
    spec: TierRunSpec,
    duration_seconds: float,
    max_fps: float,
    audio_max_total_units: int,
    provider: str,
    runners_toml: Path,
    mediamtx_binary: Path | None,
) -> None:
    """Run one real tier session. This is the only paid/network execution path."""

    _require(provider == "endpoint", "Phase 2 live evidence currently requires endpoint")
    _require(
        duration_seconds > 0
        and max_fps > 0
        and duration_seconds * max_fps <= 1,
        "paid meeting-memory vision requires duration * max_fps <= 1 "
        "so each tier is architecturally one-frame",
    )
    api_key = os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "")
    base_url = os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL", "").rstrip("/")
    _require(bool(api_key and base_url), "endpoint credentials are not loaded")
    session_dir = spec.session_dir.resolve()
    if session_dir.exists():
        _require(
            not any(session_dir.iterdir()),
            f"run-session requires an empty session directory: {session_dir}",
        )

    source_evidence = _inspect_av_source(spec.source_fixture)
    _require(
        0 < float(source_evidence.get("duration_seconds") or 0) <= duration_seconds,
        "live fixture duration must be positive and no longer than the runtime bound",
    )
    inference_evidence = _installed_inference()
    canonical_sha = _sha256(CANONICAL_WORKFLOW)
    session_dir.mkdir(parents=True, exist_ok=True)
    provenance_path = session_dir / PROVENANCE_NAME
    provenance: dict[str, Any] = {
        "schema_version": "livepeer.phase2_session_provenance.v1",
        "created_at": _utc_now(),
        "producer": "scripts/run_phase2_live_evidence.py",
        "mode": "real_network_session_runtime",
        "state": "prepared",
        "workflow": {
            "path": "workflow-packs/meeting-memory/workflow.json",
            "sha256_before": canonical_sha,
            "sha256_after": None,
        },
        "source": source_evidence,
        "inference": inference_evidence,
        "execution": {
            "provider": provider,
            "runtime_supervised": True,
            "real_network_requested": True,
            "duration_seconds": duration_seconds,
            "max_fps": max_fps,
            "vision_frame_budget": 1,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "audio_max_total_units": audio_max_total_units,
            "tier": spec.tier,
            "source_type": spec.source_type,
            "source_scheme": urlparse(spec.source_uri).scheme or "file",
        },
        "ingest": {"state": "prepared"},
    }
    _write_json_atomic(provenance_path, provenance)

    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    _require(Path(pack.workflow_path).resolve() == CANONICAL_WORKFLOW.resolve(),
             "loaded pack does not point at the canonical workflow")
    broker = CapabilityBroker.from_toml(runners_toml, environ={})
    params = {
        "source": spec.source_uri,
        "provider": provider,
        "livepeer_api_key": api_key,
        "livepeer_base_url": base_url,
        "audio_max_total_units": audio_max_total_units,
        "max_fps": max_fps,
        "duration_seconds": duration_seconds,
    }
    publisher = _Publisher(spec.source_fixture) if spec.tier == 3 else None
    registry = _RecordingRegistry(
        default_registry(
            mediamtx_binary_path=(str(mediamtx_binary.resolve()) if mediamtx_binary else None)
        ),
        on_listener=publisher.start if publisher is not None else None,
    )
    result: Any = None
    run_error: BaseException | None = None
    try:
        result = SessionRuntime(source_registry=registry).run(
            pack,
            params,
            session_dir=session_dir,
            broker=broker,
            duration_seconds=duration_seconds,
            bounded=True,
        )
    except BaseException as exc:
        run_error = exc
    finally:
        if publisher is not None:
            publisher.stop()
        provenance["ingest"] = {
            "state": "captured",
            "observations": registry.records,
            "publisher": publisher.evidence() if publisher is not None else {
                "required": False,
                "started": False,
                "stop_observed": True,
                "orphan_processes": 0,
                "input_open_count": 0,
            },
        }
    if run_error is not None:
        provenance["state"] = "failed"
        provenance["workflow"]["sha256_after"] = _sha256(CANONICAL_WORKFLOW)
        _write_json_atomic(provenance_path, provenance)
        raise run_error

    assert result is not None
    provenance["state"] = result.state
    provenance["session_id"] = result.session_id
    provenance["workflow"]["sha256_after"] = _sha256(CANONICAL_WORKFLOW)
    _write_json_atomic(provenance_path, provenance)
    _require(result.state == "completed", f"SessionRuntime finished in state {result.state!r}")


def run_live_tiers(
    *,
    sessions_root: Path,
    source: Path,
    duration_seconds: float,
    max_fps: float,
    audio_max_total_units: int,
    provider: str,
    runners_toml: Path,
    mediamtx_binary: Path | None,
    session_runner: Callable[..., None] = _run_tier_session,
) -> tuple[TierRunSpec, ...]:
    """Serially execute all tiers under one explicit aggregate bound.

    Serial execution keeps paid work and local listener ownership unambiguous.
    The injectable runner makes orchestration testable without network access.
    """

    _require(duration_seconds > 0, "--duration must be positive")
    _require(max_fps > 0, "--max-fps must be positive")
    _require(
        duration_seconds * max_fps <= 1,
        "paid meeting-memory vision requires duration * max_fps <= 1 "
        "so each tier is architecturally one-frame",
    )
    _require(audio_max_total_units > 0, "--audio-max-total-units must be positive")
    specs = _tier_session_specs(sessions_root, source)
    manifest_path = sessions_root.resolve() / "phase2-live-run-manifest.json"
    manifest: dict[str, Any] = {
        "schema_version": "livepeer.phase2_live_run.v1",
        "run_id": f"phase2-live-run-{_utc_id()}",
        "started_at": _utc_now(),
        "state": "running",
        "bounds": {
            "tier_count": 3,
            "per_tier_duration_seconds": duration_seconds,
            "max_total_duration_seconds": duration_seconds * 3,
            "per_tier_audio_max_total_units": audio_max_total_units,
            "max_total_audio_units": audio_max_total_units * 3,
            "max_fps": max_fps,
            "vision_frame_budget_per_tier": 1,
        },
        "tiers": [],
    }
    _write_json_atomic(manifest_path, manifest)
    try:
        for spec in specs:
            session_runner(
                spec=spec,
                duration_seconds=duration_seconds,
                max_fps=max_fps,
                audio_max_total_units=audio_max_total_units,
                provider=provider,
                runners_toml=runners_toml,
                mediamtx_binary=mediamtx_binary,
            )
            provenance = _load_json(spec.provenance_path, f"Tier {spec.tier} provenance")
            manifest["tiers"].append(
                {
                    "tier": spec.tier,
                    "source_type": spec.source_type,
                    "session_id": provenance.get("session_id"),
                    "provenance": str(spec.provenance_path),
                    "state": provenance.get("state"),
                }
            )
    except BaseException:
        manifest["state"] = "failed"
        manifest["finished_at"] = _utc_now()
        _write_json_atomic(manifest_path, manifest)
        raise
    manifest["state"] = "completed"
    manifest["finished_at"] = _utc_now()
    _write_json_atomic(manifest_path, manifest)
    return specs


def _validate_provenance(
    provenance: Mapping[str, Any],
    status: Mapping[str, Any],
    *,
    expected_tier: int,
    expected_source_type: str,
) -> dict[str, Any]:
    canonical_sha = _sha256(CANONICAL_WORKFLOW)
    workflow = provenance.get("workflow")
    source = provenance.get("source")
    inference = provenance.get("inference")
    execution = provenance.get("execution")
    _require(provenance.get("schema_version") == "livepeer.phase2_session_provenance.v1",
             "session provenance schema is invalid")
    _require(provenance.get("producer") == "scripts/run_phase2_live_evidence.py",
             "session provenance was not created by the Phase 2 producer")
    _require(provenance.get("state") == "completed", "session provenance is not completed")
    _require(isinstance(workflow, Mapping), "session workflow provenance is missing")
    _require(workflow.get("path") == "workflow-packs/meeting-memory/workflow.json",
             "session did not use the canonical workflow path")
    _require(workflow.get("sha256_before") == canonical_sha, "session workflow hash differs")
    _require(workflow.get("sha256_after") == canonical_sha, "workflow changed during session")
    _require(isinstance(source, Mapping), "session source provenance is missing")
    _require({"audio", "video"}.issubset(set(source.get("stream_types") or [])),
             "session provenance does not prove a real A/V source")
    _require(isinstance(source.get("sha256"), str) and len(source["sha256"]) == 64,
             "session source checksum is missing")
    source_path = Path(str(source.get("path") or ""))
    _require(source_path.is_file(), "the captured live A/V source is no longer available")
    _require(_sha256(source_path) == source.get("sha256"),
             "the captured live A/V source changed after execution")
    _require(isinstance(inference, Mapping), "installed inference provenance is missing")
    _require(inference.get("checkout_import") is False,
             "session imported inference from a checkout")
    _require(str(inference.get("name")) == "inference" and bool(inference.get("version")),
             "installed inference distribution provenance is incomplete")
    _require(isinstance(execution, Mapping), "session execution provenance is missing")
    _require(execution.get("runtime_supervised") is True, "session was not runtime-supervised")
    _require(execution.get("real_network_requested") is True, "session was not a live run")
    _require(execution.get("provider") == "endpoint", "session provider was not endpoint")
    _require(execution.get("tier") == expected_tier, "session provenance tier differs")
    _require(
        execution.get("source_type") == expected_source_type,
        "session provenance source type differs",
    )
    _require(provenance.get("session_id") == status.get("session_id"),
             "session provenance/status ids differ")
    return dict(source)


def _validate_ingest_capture(
    provenance: Mapping[str, Any],
    status: Mapping[str, Any],
    *,
    tier: int,
    source_type: str,
) -> dict[str, Any]:
    ingest = provenance.get("ingest")
    _require(isinstance(ingest, Mapping) and ingest.get("state") == "captured",
             f"Tier {tier} runtime ingest capture is missing")
    observations = ingest.get("observations")
    _require(isinstance(observations, list) and len(observations) == 2,
             f"Tier {tier} did not capture original source plus runtime fanout")
    original = observations[0] if isinstance(observations[0], Mapping) else {}
    fanout = observations[1] if isinstance(observations[1], Mapping) else {}
    expected_adapter = {1: "file", 2: "command", 3: "mediamtx"}[tier]
    _require(original.get("adapter_id") == expected_adapter,
             f"Tier {tier} used the wrong original source adapter")
    _require(original.get("tier") == tier, f"Tier {tier} original plan tier differs")
    _require(fanout.get("adapter_id") == "ffmpeg-fanout",
             f"Tier {tier} did not use the runtime-owned AV fanout")
    original_plan = original.get("plan") if isinstance(original.get("plan"), Mapping) else {}
    fanout_plan = fanout.get("plan") if isinstance(fanout.get("plan"), Mapping) else {}
    status_timebase = status.get("timebase") if isinstance(status.get("timebase"), Mapping) else {}
    _require(bool(status_timebase), f"Tier {tier} status has no runtime timebase")
    _require(original_plan.get("timebase") == status_timebase,
             f"Tier {tier} original adapter did not share the session timebase")
    _require(fanout_plan.get("timebase") == status_timebase,
             f"Tier {tier} AV fanout did not share the session timebase")
    fanout_metadata = (
        fanout_plan.get("metadata") if isinstance(fanout_plan.get("metadata"), Mapping) else {}
    )
    _require(fanout_metadata.get("upstream_open_count") == 1,
             f"Tier {tier} runtime fanout did not record one upstream open")
    for label, observation in (("source", original), ("fanout", fanout)):
        _require(observation.get("stop_called") is True,
                 f"Tier {tier} {label} stop was not runtime-owned")
        _require(observation.get("cleanup_observed") is True,
                 f"Tier {tier} {label} cleanup was not observed")
    publisher = ingest.get("publisher") if isinstance(ingest.get("publisher"), Mapping) else {}
    if tier == 3:
        _require(publisher.get("required") is True and publisher.get("started") is True,
                 "Tier 3 did not publish the fixture into the managed OBS listener")
        _require(publisher.get("readiness_observed") is True,
                 "Tier 3 managed listener never became readable")
        _require(publisher.get("stop_observed") is True,
                 "Tier 3 publisher cleanup was not observed")
        _require(publisher.get("orphan_processes") == 0,
                 "Tier 3 publisher left an orphan process")
        _require(publisher.get("input_open_count") == 1,
                 "Tier 3 publisher did not preserve one external source open")
        external_open_count = 1
    elif tier == 2:
        argv = (
            original_plan.get("metadata", {}).get("argv", [])
            if isinstance(original_plan.get("metadata"), Mapping)
            else []
        )
        source_path = str((provenance.get("source") or {}).get("path") or "")
        external_open_count = sum(1 for value in argv if str(value) == source_path)
        _require(external_open_count == 1,
                 "Tier 2 command sidecar did not open the external source exactly once")
    else:
        external_open_count = int(fanout_metadata.get("upstream_open_count") or 0)
    return {
        "adapter_id": expected_adapter,
        "source_type": source_type,
        "original_plan_tier": original.get("tier"),
        "fanout_adapter_id": fanout.get("adapter_id"),
        "external_upstream_open_count": external_open_count,
        "fanout_upstream_open_count": fanout_metadata.get("upstream_open_count"),
        "shared_clock_id": _clock_id(status_timebase),
        "shared_timebase": True,
        "runtime_owned_cleanup": True,
        "source_stop_observed": original.get("stop_called") is True,
        "fanout_stop_observed": fanout.get("stop_called") is True,
        "orphan_processes": int(publisher.get("orphan_processes") or 0),
        "publisher": dict(publisher),
    }


def _walk(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            yield from _walk(child)


def _paid_modalities(raw_result: Any) -> dict[str, dict[str, Any]]:
    """Extract distinct paid audio/vision usage from the live session result."""

    observed: dict[str, list[dict[str, Any]]] = {"audio": [], "vision": []}
    for node in _walk(raw_result):
        usage = node.get("usage")
        if not isinstance(usage, Mapping):
            continue
        try:
            units = int(usage.get("actual_units") or 0)
        except (TypeError, ValueError):
            units = 0
        if units < 1:
            continue
        context = json.dumps(node, sort_keys=True, default=str).lower()
        modality = None
        if any(token in context for token in ("transcript", "audio", "nemo", "whisper")):
            modality = "audio"
        elif any(token in context for token in ("visual", "vision", "florence", "image")):
            modality = "vision"
        if modality is None:
            continue
        visual_result = (
            node.get("visual_result")
            if isinstance(node.get("visual_result"), Mapping)
            else {}
        )
        observed[modality].append(
            {
                "actual_units": units,
                "max_total_units": int(
                    usage.get("max_total_units")
                    or (usage.get("budget") or {}).get("max_total_units")
                    or 0
                ),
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
        _require(rows, f"live SessionRuntime result lacks paid {modality} usage")
        result[modality] = {
            "actual_units": max(row["actual_units"] for row in rows),
            "max_total_units": max(row["max_total_units"] for row in rows),
            "payment_metadata_present": any(
                row["payment_metadata_present"] for row in rows
            ),
        }
        _require(result[modality]["payment_metadata_present"],
                 f"live SessionRuntime result lacks {modality} payment metadata")
        if modality == "vision":
            row = max(rows, key=lambda item: int(item["actual_units"]))
            _require(
                result[modality]["actual_units"]
                == result[modality]["max_total_units"]
                == 1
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
            model_input_sha256 = str(row["model_input_sha256"])
            _require(
                len(model_input_sha256) == 64
                and all(char in "0123456789abcdef" for char in model_input_sha256),
                "paid vision usage lacks the actual model-input sha256",
            )
            result[modality].update(
                {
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
                    "provider": "endpoint",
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


def _runtime_audio_capture(raw_result: Any, *, session_id: str) -> dict[str, Any]:
    candidates = [
        node
        for node in _walk(raw_result)
        if isinstance(node.get("sent_frame_count"), int)
        and isinstance(node.get("usage"), Mapping)
        and isinstance(node.get("provider_metadata"), Mapping)
    ]
    _require(candidates, f"session {session_id} has no runtime audio result")
    node = max(candidates, key=lambda row: int(row.get("sent_frame_count") or 0))
    usage = node.get("usage") if isinstance(node.get("usage"), Mapping) else {}
    budget = usage.get("budget") if isinstance(usage.get("budget"), Mapping) else {}
    provider_metadata = (
        node.get("provider_metadata")
        if isinstance(node.get("provider_metadata"), Mapping)
        else {}
    )
    events = [
        event for event in node.get("events", [])
        if isinstance(event, Mapping)
    ]
    event_types = [str(event.get("event_type")) for event in events if event.get("event_type")]
    actual_units = int(usage.get("actual_units") or 0)
    max_units = int(budget.get("max_total_units") or 0)
    _require(int(node.get("sent_frame_count") or 0) > 0,
             f"session {session_id} did not feed PCM frames to transcription")
    _require(actual_units > 0 and max_units >= actual_units,
             f"session {session_id} runtime audio usage is unbounded or absent")
    _require(usage.get("usage_metadata_present") is True,
             f"session {session_id} runtime audio usage metadata is absent")
    _require(usage.get("payment_metadata_present") is True,
             f"session {session_id} runtime audio payment metadata is absent")
    _require(bool(str(node.get("text") or "").strip()),
             f"session {session_id} runtime audio transcript text is absent")
    timebase = node.get("timebase") if isinstance(node.get("timebase"), Mapping) else {}
    _require(timebase.get("clock_source") == "shared_upstream_pts",
             f"session {session_id} runtime audio did not use shared upstream PTS")
    return {
        "session_id": session_id,
        "sent_frame_count": int(node.get("sent_frame_count") or 0),
        "sent_audio_seconds": float(node.get("sent_audio_seconds") or 0.0),
        "text_present": bool(str(node.get("text") or "").strip()),
        "actual_units": actual_units,
        "max_total_units": max_units,
        "usage_metadata_present": True,
        "payment_metadata_present": True,
        "observed_transport": str(provider_metadata.get("transport") or ""),
        "fallback_used": provider_metadata.get("fallback_used") is True,
        "fallback_primary_session_closed": (
            "payment.session.closed" in event_types
            if provider_metadata.get("fallback_used") is True
            else True
        ),
        "event_count": len(events),
        "event_types": sorted(set(event_types)),
        "shared_clock_id": _clock_id({
            key: timebase[key]
            for key in ("kind", "session_started_at", "media_time_zero_wallclock")
            if key in timebase
        }),
        "clock_source": timebase.get("clock_source"),
    }


def _event_contract(session_dir: Path, session_id: str) -> tuple[list[Event], bool]:
    rows = _load_jsonl(session_dir / "events.jsonl", "session event log")
    _require(rows, "session event log is empty")
    try:
        events = [Event.model_validate(row) for row in rows]
    except ValidationError as exc:
        raise EvidenceError("session event log violates livepeer.event.v1") from exc
    _require(all(event.session_id == session_id for event in events),
             "event log contains a foreign session id")
    ids = [event.event_id for event in events]
    _require(len(ids) == len(set(ids)), "event log contains duplicate event ids")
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
    session_dir: Path,
    session_id: str,
) -> tuple[ArtifactManifest, list[dict[str, Any]]]:
    path = session_dir / "artifact-manifest.json"
    try:
        manifest = ArtifactManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as exc:
        raise EvidenceError("session artifact manifest is invalid") from exc
    _require(manifest.session_id == session_id, "artifact manifest has a foreign session id")
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    requirements = list(pack.manifest.artifacts.required)
    by_kind = {entry.kind: entry for entry in manifest.artifacts}
    for requirement in requirements:
        entry = by_kind.get(requirement.kind)
        _require(entry is not None, f"artifact manifest omits declared {requirement.kind!r}")
        if requirement.on_missing == "fail":
            _require(not entry.missing, f"required artifact {requirement.kind!r} is missing")
        elif entry.missing:
            _require(
                any(requirement.kind in reason for reason in manifest.degradation_reasons),
                f"missing degradable artifact {requirement.kind!r} is not explained",
            )

    artifacts: list[dict[str, Any]] = []
    for entry in manifest.artifacts:
        if entry.missing:
            continue
        _require(bool(entry.local_path and entry.checksum),
                 f"materialized artifact {entry.kind!r} lacks path/checksum")
        local_path = Path(str(entry.local_path)).resolve()
        _require(_inside(local_path, session_dir), "artifact path escapes the session directory")
        _require(local_path.is_file(), f"artifact file is missing: {entry.kind}")
        expected = str(entry.checksum)
        actual = _sha256(local_path)
        _require(expected == f"sha256:{actual}", f"artifact checksum mismatch: {entry.kind}")
        artifacts.append(
            {
                "artifact_id": entry.artifact_id,
                "kind": entry.kind,
                "name": Path(entry.uri).name or entry.kind,
                "sha256": actual,
                "bytes": local_path.stat().st_size,
            }
        )
    _require(artifacts, "session has no materialized artifacts")
    return manifest, artifacts


def _search_contract(
    session_dir: Path,
    session_id: str,
    event_ids: set[str],
) -> tuple[SearchIndex, list[SearchDocument]]:
    index_path = session_dir / "search-index" / "index.json"
    docs_path = session_dir / "search-index" / "documents.jsonl"
    try:
        index = SearchIndex.model_validate_json(index_path.read_text(encoding="utf-8"))
        docs = [
            SearchDocument.model_validate(row)
            for row in _load_jsonl(docs_path, "session search documents")
        ]
    except (OSError, ValidationError) as exc:
        raise EvidenceError("session search index violates its exported schemas") from exc
    _require(index.session_id == session_id, "search index has a foreign session id")
    _require(bool(docs), "session search index is empty")
    _require(all(doc.session_id == session_id for doc in docs),
             "search documents contain a foreign session id")
    _require(
        all(not doc.source_event_id or doc.source_event_id in event_ids for doc in docs),
        "search document references an event outside the durable log",
    )
    declared_count = (index.metadata or {}).get("document_count")
    if declared_count is not None:
        _require(int(declared_count) == len(docs), "search index document count is stale")
    return index, docs


def _observe_budget_enforcement() -> bool:
    """Exercise active cancellation locally; this performs no inference or network I/O."""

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
    with tempfile.TemporaryDirectory(prefix="phase2-budget-evidence-") as raw_dir:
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
            status = _load_json(Path(raw_dir) / "status.json", "budget status")
            return bool(
                status.get("state") == "expired"
                and (status.get("budget") or {}).get("exceeded") is True
                and stopped.wait(0.1)
                and not any(
                    thread.name == "livepeer-workflow-supervised-run" and thread.is_alive()
                    for thread in threading.enumerate()
                )
            )
    return False


def _tier_coverage(
    local: Mapping[str, Any],
    mediamtx: Mapping[str, Any],
) -> list[dict[str, Any]]:
    _require(local.get("status") == "passed", "local ingest evidence is not passing")
    _require(mediamtx.get("status") == "passed", "MediaMTX evidence is not passing")
    rows = local.get("adapter_matrix")
    rows = rows if isinstance(rows, list) else []
    tier1 = any(
        isinstance(row, Mapping)
        and row.get("tier") == 1
        and row.get("source_type") == "file"
        and row.get("resolved") is True
        and row.get("cleanup_observed") is True
        for row in rows
    )
    tier2 = any(
        isinstance(row, Mapping)
        and row.get("tier") == 2
        and row.get("source_type") == "command"
        and row.get("resolved") is True
        and row.get("cleanup_observed") is True
        for row in rows
    )
    mediamtx_passed = bool(
        mediamtx.get("actual_execution") is True
        and (mediamtx.get("execution") or {}).get("control_api_path_published") is True
        and (mediamtx.get("publisher") or {}).get("returncode") == 0
        and (mediamtx.get("adapter") or {}).get("adapter_id") == "mediamtx"
        and (mediamtx.get("cleanup") or {}).get("orphan_processes") == 0
    )
    _require(tier1 and tier2 and mediamtx_passed, "ingest tier evidence is incomplete")
    return [
        {"tier": 1, "source_type": "file", "agent_drivable": True, "passed": True},
        {"tier": 2, "source_type": "command", "agent_drivable": True, "passed": True},
        {"tier": 3, "source_type": "obs", "agent_drivable": True, "passed": True},
    ]


def build_evidence(
    inputs: EvidenceInputs,
    *,
    budget_observer: Callable[[], bool] = _observe_budget_enforcement,
) -> dict[str, Any]:
    """Validate three independent captures and build the gate's secret-free T2 document."""

    parity = _load_json(inputs.parity_path, "stock workflow parity evidence")
    local = _load_json(inputs.local_path, "local ingest evidence")
    mediamtx = _load_json(inputs.mediamtx_path, "MediaMTX evidence")
    provider = _load_json(inputs.provider_path, "provider evidence")
    run_manifest_path = inputs.sessions_root / "phase2-live-run-manifest.json"
    run_manifest: Mapping[str, Any] = {}
    if run_manifest_path.is_file():
        run_manifest = _load_json(
            run_manifest_path,
            "Phase 2 live-run manifest",
        )
        _require(
            run_manifest.get("schema_version") == "livepeer.phase2_live_run.v1"
            and run_manifest.get("state") == "completed",
            "Phase 2 live-run manifest is not a completed canonical capture",
        )
    canonical_sha = _sha256(CANONICAL_WORKFLOW)
    parity_workflow = parity.get("canonical_workflow") or {}
    stock = parity.get("stock_inference_pipeline") or {}
    parity_session = parity.get("session_runtime") or {}
    _require(parity.get("status") == "passed", "stock workflow parity evidence is not passing")
    _require(parity_workflow.get("sha256") == canonical_sha,
             "stock parity used a different workflow")
    _require(stock.get("ok") is True and stock.get("installed_artifact") is True,
             "stock installed InferencePipeline parity is absent")
    _require(parity_session.get("ok") is True and
             parity_session.get("workflow_sha256") == canonical_sha,
             "session workflow parity is absent")

    endpoint = provider.get("endpoint") or {}
    _require(
        provider.get("status") in {"passed", "external_blocked"}
        and endpoint.get("real_network") is True
        and endpoint.get("paid_usage_observed") is True
        and int(endpoint.get("actual_units") or 0) > 0,
        "real-network vision provider evidence is absent",
    )

    # Local evidence is still required for the complete built-in adapter matrix,
    # but it never supplies a live tier identity.
    expected_rows = _tier_coverage(local, mediamtx)
    captures: list[dict[str, Any]] = []
    for expected in expected_rows:
        tier = int(expected["tier"])
        source_type = str(expected["source_type"])
        session_dir = (inputs.sessions_root / TIER_SESSION_DIRS[tier]).resolve()
        status = _load_json(session_dir / "status.json", f"Tier {tier} session status")
        _require(status.get("state") == "completed", f"Tier {tier} SessionRuntime session is not completed")
        session_id = str(status.get("session_id") or "")
        _require(bool(session_id), f"Tier {tier} SessionRuntime status lacks a session id")
        provenance_path = session_dir / PROVENANCE_NAME
        provenance = _load_json(provenance_path, f"Tier {tier} session provenance")
        source = _validate_provenance(
            provenance,
            status,
            expected_tier=tier,
            expected_source_type=source_type,
        )
        ingest = _validate_ingest_capture(
            provenance,
            status,
            tier=tier,
            source_type=source_type,
        )
        workflow_result = _load_json(session_dir / "workflow-result.json", f"Tier {tier} workflow result")
        raw_result = workflow_result.get("raw_result")
        modalities = _paid_modalities(raw_result)
        vision = modalities["vision"]
        execution_provenance = (
            provenance.get("execution")
            if isinstance(provenance.get("execution"), Mapping)
            else {}
        )
        requested_duration, requested_max_fps = _paid_sampling_request(
            provenance, run_manifest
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
        audio_capture = _runtime_audio_capture(raw_result, session_id=session_id)
        events, event_ordering_valid = _event_contract(session_dir, session_id)
        manifest, artifacts = _artifact_contract(session_dir, session_id)
        _index, docs = _search_contract(
            session_dir,
            session_id,
            {event.event_id for event in events},
        )
        status_counts = status.get("counts") or {}
        _require(int(status_counts.get("events") or 0) == len(events),
                 f"Tier {tier} status/event-log counts differ")
        _require(int(status_counts.get("artifacts") or 0) == len(manifest.artifacts),
                 f"Tier {tier} status/artifact-manifest counts differ")
        _require(int(status_counts.get("search_documents") or 0) == len(docs),
                 f"Tier {tier} status/search-index counts differ")
        _require(bool(status.get("degraded")) == bool(manifest.degraded),
                 f"Tier {tier} status/artifact degradation flags differ")
        _require(
            set(status.get("degradation_reasons") or [])
            == set(manifest.degradation_reasons or []),
            f"Tier {tier} status/artifact degradation reasons differ",
        )
        payment_metadata = all(
            row.get("payment_metadata_present") is True for row in modalities.values()
        )
        _require(payment_metadata, f"Tier {tier} session lacks modality payment metadata")
        evidence_id = f"phase2-live-tier-{tier}-{session_id}"
        captures.append(
            {
                "tier": tier,
                "source_type": source_type,
                "agent_drivable": True,
                "passed": True,
                "real_network": True,
                "evidence_tier": "T2",
                "evidence_id": evidence_id,
                "session_id": session_id,
                "captured_at": status.get("updated_at"),
                "source": {
                    "fixture_name": source.get("name"),
                    "fixture_sha256": source.get("sha256"),
                    "fixture_bytes": source.get("bytes"),
                    "duration_seconds": source.get("duration_seconds"),
                    "stream_types": source.get("stream_types"),
                    "requested_scheme": (provenance.get("execution") or {}).get("source_scheme"),
                },
                "provenance": {
                    "producer": provenance.get("producer"),
                    "path": str(provenance_path),
                    "sha256": _sha256(provenance_path),
                    "workflow_sha256": (provenance.get("workflow") or {}).get("sha256_after"),
                    "runtime_supervised": (provenance.get("execution") or {}).get("runtime_supervised"),
                },
                "execution": {
                    "state": status.get("state"),
                    "provider": "endpoint",
                    "real_audio_inference": True,
                    "real_vision_inference": True,
                    "paid_units": modalities,
                    "budget": dict(status.get("budget") or {}),
                    "installed_inference": dict(provenance.get("inference") or {}),
                },
                "ingest": ingest,
                "audio": audio_capture,
                "events": {
                    "count": len(events),
                    "schema_valid": True,
                    "ordering_valid": event_ordering_valid,
                },
                "artifacts": {
                    "materialized_count": len(artifacts),
                    "manifest_count": len(manifest.artifacts),
                    "missing_count": sum(1 for artifact in manifest.artifacts if artifact.missing),
                    "checksums_valid": True,
                    "records": artifacts,
                },
                "search": {"document_count": len(docs), "documents_present": bool(docs)},
                "cleanup": {
                    "runtime_owned": ingest["runtime_owned_cleanup"],
                    "source_stop_observed": ingest["source_stop_observed"],
                    "fanout_stop_observed": ingest["fanout_stop_observed"],
                    "publisher_stop_observed": ingest["publisher"].get("stop_observed"),
                    "orphan_processes": ingest["orphan_processes"],
                },
            }
        )
    session_ids = [str(row["session_id"]) for row in captures]
    evidence_ids = [str(row["evidence_id"]) for row in captures]
    _require(len(set(session_ids)) == 3, "live ingest tiers do not have distinct session ids")
    _require(len(set(evidence_ids)) == 3, "live ingest tiers do not have distinct evidence ids")

    audio_rows = [
        dict(
            row["audio"],
            tier=row["tier"],
            evidence_id=row["evidence_id"],
            source_type=row["source_type"],
            source_fixture_sha256=row["source"]["fixture_sha256"],
            provenance_sha256=row["provenance"]["sha256"],
        )
        for row in captures
    ]
    transports = sorted({str(row["observed_transport"]) for row in audio_rows})
    fallback_used = any(row["fallback_used"] for row in audio_rows)
    audio = {
        "schema_version": "livepeer.phase2_supporting_evidence.v1",
        "evidence_id": f"phase2-runtime-audio-{'-'.join(session_ids)}",
        "status": "passed",
        "secret_free": True,
        "real_network": True,
        "captured_at": max(str(row.get("captured_at") or "") for row in captures),
        "producer": {
            "script": "scripts/run_phase2_live_evidence.py",
            "mode": "three_tier_session_runtime_aggregation",
            "workflow_sha256": canonical_sha,
            "command": "python3 scripts/run_phase2_live_evidence.py --run-session",
        },
        "implementation": "livepeer_roboflow.ingest.RuntimeAudioTranscriptionRunner",
        "provider": "endpoint",
        "requested_transport": "loc_ws_realtime",
        "observed_transport": transports[0] if len(transports) == 1 else "mixed",
        "fallback_reason": (
            "runtime audio result emitted transcript.transport.fallback"
            if fallback_used else None
        ),
        "fallback_primary_session_closed": all(
            row["fallback_primary_session_closed"] for row in audio_rows
        ),
        "sessions": audio_rows,
        "audio": {
            "fixture_sha256": captures[0]["source"]["fixture_sha256"],
            "sent_frame_count": sum(int(row["sent_frame_count"]) for row in audio_rows),
            "real_pcm_consumer": True,
            "text_present": all(row["text_present"] for row in audio_rows),
            "shared_timebase": True,
        },
        "usage": {
            "actual_units": sum(int(row["actual_units"]) for row in audio_rows),
            "max_total_units": sum(int(row["max_total_units"]) for row in audio_rows),
            "usage_metadata_present": all(row["usage_metadata_present"] for row in audio_rows),
            "payment_metadata_present": all(row["payment_metadata_present"] for row in audio_rows),
        },
        "events": {
            "count": sum(int(row["event_count"]) for row in audio_rows),
            "types": sorted({event for row in audio_rows for event in row["event_types"]}),
        },
    }
    _write_json_atomic(inputs.audio_path, audio)
    budget_enforcement = budget_observer()
    _require(budget_enforcement, "active SessionRuntime budget cancellation was not observed")
    primary = captures[0]
    primary_status = _load_json(
        (inputs.sessions_root / TIER_SESSION_DIRS[1] / "status.json"), "Tier 1 status"
    )
    primary_artifacts = list(primary["artifacts"]["records"])
    primary_modalities = dict(primary["execution"]["paid_units"])
    work_units = sum(int(row["actual_units"]) for row in primary_modalities.values())
    payment_metadata = all(row.get("payment_metadata_present") is True for row in primary_modalities.values())

    return {
        "schema_version": "livepeer.phase2_evidence.v1",
        "evidence_kind": "phase2_live_e2e",
        "evidence_id": f"phase2-live-e2e-{_utc_id()}",
        "status": "passed",
        "secret_free": True,
        "captured_at": max(str(row.get("captured_at") or "") for row in captures),
        "composed_at": _utc_now(),
        "tier": "T2",
        "real_network": True,
        "human_interaction_required": False,
        "workflow": {
            "path": "workflow-packs/meeting-memory/workflow.json",
            "sha256": canonical_sha,
            "stock_sha256": canonical_sha,
            "session_sha256": canonical_sha,
            "unmodified": True,
        },
        "execution": {
            "stock_inference_pipeline_ok": True,
            "session_runtime_ok": True,
            "real_audio_inference": True,
            "real_vision_inference": True,
            "runtime_supervised": True,
            "session_id": primary["session_id"],
            "provider": "endpoint",
            "installed_inference": primary["execution"]["installed_inference"],
            "source": dict(primary["source"]),
            "paid_units": primary_modalities,
        },
        "session": {
            "session_id": primary["session_id"],
            "state": primary_status.get("state"),
            "degraded": bool(primary_status.get("degraded")),
            "degradation_reasons": list(primary_status.get("degradation_reasons") or []),
            "status_counts": dict(primary_status.get("counts") or {}),
            "manifest_artifact_count": primary["artifacts"]["manifest_count"],
            "materialized_artifact_count": primary["artifacts"]["materialized_count"],
            "missing_artifact_count": primary["artifacts"]["missing_count"],
            "budget": dict(primary_status.get("budget") or {}),
        },
        "ingest_tier_coverage": captures,
        "contract_assertions": {
            "events_schema_valid": True,
            "event_ordering_valid": all(row["events"]["ordering_valid"] for row in captures),
            "artifact_manifest_complete": True,
            "artifact_checksums_valid": True,
            "usage_metadata_present": True,
            "payment_metadata_present": payment_metadata,
            "budget_enforcement_observed": budget_enforcement,
            "search_documents_present": True,
        },
        "counts": {
            "events": primary["events"]["count"],
            "artifacts": len(primary_artifacts),
            "search_documents": primary["search"]["document_count"],
            "work_units": work_units,
        },
        "artifacts": primary_artifacts,
        "supporting_evidence": {
            "stock_parity_id": parity.get("evidence_id"),
            "stock_parity_sha256": _sha256(inputs.parity_path),
            "local_ingest_id": local.get("evidence_id"),
            "local_ingest_sha256": _sha256(inputs.local_path),
            "mediamtx_id": mediamtx.get("evidence_id"),
            "mediamtx_sha256": _sha256(inputs.mediamtx_path),
            "provider_id": provider.get("evidence_id"),
            "provider_sha256": _sha256(inputs.provider_path),
            "runtime_audio_id": audio.get("evidence_id"),
            "runtime_audio_sha256": _sha256(inputs.audio_path),
        },
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sessions-root", "--session-dir", dest="sessions_root", type=Path, required=True,
        help="root containing tier-1-file, tier-2-command, and tier-3-obs session directories",
    )
    parser.add_argument(
        "--run-session",
        action="store_true",
        help="intentionally run all three bounded paid real-network sessions before composing evidence",
    )
    parser.add_argument("--source", type=Path, help="local A/V file for --run-session")
    parser.add_argument("--duration", type=float, default=4.0)
    parser.add_argument("--max-fps", type=float, default=0.1)
    parser.add_argument("--audio-max-total-units", type=int, default=11)
    parser.add_argument("--provider", default="endpoint", choices=("endpoint",))
    parser.add_argument("--runners-toml", type=Path, default=REPO_ROOT / "runners.toml")
    parser.add_argument(
        "--mediamtx-binary", type=Path,
        help="explicit installed MediaMTX binary for the managed Tier-3 listener",
    )
    parser.add_argument("--parity-evidence", type=Path,
                        default=DEFAULT_EVIDENCE_DIR / "workflow-runtime-parity.json")
    parser.add_argument("--local-evidence", type=Path,
                        default=DEFAULT_EVIDENCE_DIR / "ingest-local-contract.json")
    parser.add_argument("--mediamtx-evidence", type=Path,
                        default=DEFAULT_EVIDENCE_DIR / "mediamtx-rtmp-e2e.json")
    parser.add_argument("--provider-evidence", type=Path,
                        default=DEFAULT_EVIDENCE_DIR / "capability-provider-parity.json")
    parser.add_argument("--audio-evidence", type=Path,
                        default=DEFAULT_EVIDENCE_DIR / "audio-runtime-live.json")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.run_session:
            _require(args.source is not None, "--source is required with --run-session")
            _require(args.mediamtx_binary is not None,
                     "--mediamtx-binary is required with --run-session")
            run_live_tiers(
                sessions_root=args.sessions_root.resolve(),
                source=args.source,
                duration_seconds=args.duration,
                max_fps=args.max_fps,
                audio_max_total_units=args.audio_max_total_units,
                provider=args.provider,
                runners_toml=args.runners_toml,
                mediamtx_binary=args.mediamtx_binary,
            )
        evidence = build_evidence(
            EvidenceInputs(
                sessions_root=args.sessions_root,
                parity_path=args.parity_evidence,
                local_path=args.local_evidence,
                mediamtx_path=args.mediamtx_evidence,
                provider_path=args.provider_evidence,
                audio_path=args.audio_evidence,
            )
        )
        _write_json_atomic(args.output, evidence)
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "passed",
                    "session_ids": [
                        row["session_id"] for row in evidence["ingest_tier_coverage"]
                    ],
                    "evidence": str(args.output),
                }
            )
        )
        return 0
    except EvidenceError as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "error": str(exc),
                }
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - keep credentials out of unexpected errors
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: live evidence production failed",
                }
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
