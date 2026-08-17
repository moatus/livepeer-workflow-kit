#!/usr/bin/env python3
"""Exercise the Phase 3 JSON CLI against LOC and emit secret-free T2 evidence.

The gate consumes the resulting document; it never makes paid calls itself.  This
producer deliberately invokes every product verb through a subprocess so the proof
covers the installed agent surface rather than Python implementation details.

Load endpoint credentials in the calling shell.  The credential values are passed
only through the subprocess environment and are never copied into evidence.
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
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_OUTPUT = REPO_ROOT / "gates" / "phase-3" / "evidence" / "cli-live-e2e.json"
PACKS_ROOT = REPO_ROOT / "workflow-packs"
CLI_SCHEMA_VERSION = "livepeer.cli.v1"
CLI_EVENT_SCHEMA_VERSION = "livepeer.cli.event.v1"
EVIDENCE_SCHEMA_VERSION = "livepeer.phase3_evidence.v1"
REQUIRED_COMMANDS = {
    "capabilities",
    "search",
    "resolve-source",
    "build",
    "validate",
    "doctor",
    "run",
    "run-session",
    "status",
    "events",
    "artifacts",
    "transcribe",
    "analyze",
}
SECRET_KEY_RE = re.compile(
    r"(?i)(?:api[_-]?key|authorization|credential|password|secret|signer[_-]?headers|token)"
)
# Evidence contract attestations are not credential-bearing fields.  Keep this
# allowlist exact and intentionally small so credential-shaped nested keys still
# redact normally.
NON_SECRET_EVIDENCE_FIELDS = frozenset({"secret_free"})
SECRET_TEXT_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*"),
    re.compile(r"(?i)([?&](?:api[_-]?key|key|token)=)[^&#\s]+"),
)


class EvidenceError(RuntimeError):
    """Raised when a command cannot support passing T2 evidence."""


class Executor(Protocol):
    """Small injectable boundary used by focused orchestration tests."""

    def invoke(self, command: str, arguments: Sequence[str]) -> Mapping[str, Any]:
        """Run one JSON CLI command and return its decoded envelope."""

    def follow_events(
        self,
        session: Path,
        *,
        sessions_root: Path,
    ) -> Sequence[Mapping[str, Any]]:
        """Run ``events --follow --json`` and return its NDJSON records."""


@dataclass(frozen=True)
class MediaInputs:
    source: Path
    audio: Path
    image: Path


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _utc_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_sha256(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def no_compatible_vision_evidence(
    *,
    catalog: Mapping[str, Any],
    observed_at: str | None = None,
) -> dict[str, Any]:
    timestamp = observed_at or _utc_now()
    return {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "evidence_kind": "cli_live_e2e",
        "evidence_id": f"phase3-cli-no-vision-{_utc_id()}",
        "status": "external_blocked",
        "secret_free": True,
        "tier": "T2",
        "real_network": False,
        "human_interaction_required": False,
        "captured_at": timestamp,
        "blocker": {
            "code": "loc_no_compatible_vision_offering",
            "catalog_checked": True,
            "catalog_sha256": _json_sha256(catalog),
            "requested_task": "image_understanding",
            "compatible_offering_count": 0,
            "paid_call_attempted": False,
            "observed_at": timestamp,
            "resume_command": (
                "refresh LOC discovery and rerun only after one compatible "
                "image-understanding offering appears"
            ),
        },
    }


def _walk(value: Any) -> Iterable[Mapping[str, Any]]:
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for child in value:
            yield from _walk(child)


def _actual_units(value: Any) -> int:
    """Return the largest observed work-unit count without double-counting envelopes."""

    units = [0]
    for node in _walk(value):
        usage = node.get("usage")
        candidates: list[Any] = [node.get("actual_units")]
        if isinstance(usage, Mapping):
            candidates.append(usage.get("actual_units"))
        for candidate in candidates:
            try:
                units.append(int(candidate or 0))
            except (TypeError, ValueError):
                continue
    return max(units)


def _usage_present(value: Any) -> bool:
    return any(
        isinstance(node.get("usage"), Mapping)
        and int((node.get("usage") or {}).get("actual_units") or 0) > 0
        for node in _walk(value)
    )


def _payment_present(value: Any) -> bool:
    for node in _walk(value):
        usage = node.get("usage")
        if isinstance(usage, Mapping) and usage.get("payment_metadata_present") is True:
            return True
        event_type = str(node.get("event_type") or "")
        if event_type.startswith("payment.") and (
            node.get("billing_session_id") or node.get("work_id")
        ):
            return True
    return False


def sanitize(value: Any, *, secret_values: Sequence[str] = ()) -> Any:
    """Recursively redact configured credentials and credential-shaped fields."""

    if isinstance(value, Mapping):
        clean: dict[str, Any] = {}
        for key, child in value.items():
            name = str(key)
            clean[name] = (
                "[REDACTED]"
                if name not in NON_SECRET_EVIDENCE_FIELDS
                and SECRET_KEY_RE.search(name)
                else sanitize(child, secret_values=secret_values)
            )
        return clean
    if isinstance(value, list):
        return [sanitize(child, secret_values=secret_values) for child in value]
    if isinstance(value, tuple):
        return [sanitize(child, secret_values=secret_values) for child in value]
    if not isinstance(value, str):
        return value
    clean = value
    for secret in secret_values:
        if secret:
            clean = clean.replace(secret, "[REDACTED]")
    clean = SECRET_TEXT_PATTERNS[0].sub("[REDACTED]", clean)
    clean = SECRET_TEXT_PATTERNS[1].sub("Bearer [REDACTED]", clean)
    clean = SECRET_TEXT_PATTERNS[2].sub(r"\1[REDACTED]", clean)
    return clean


def _assert_secret_free(value: Any, *, secret_values: Sequence[str] = ()) -> None:
    encoded = json.dumps(value, sort_keys=True)
    for secret in secret_values:
        if secret and secret in encoded:
            raise EvidenceError("configured credential leaked into evidence")
    for pattern in SECRET_TEXT_PATTERNS[:2]:
        if pattern.search(encoded):
            raise EvidenceError("credential-shaped text leaked into evidence")


class SubprocessCLI:
    """Invoke the actual module CLI and validate its stable JSON envelope."""

    def __init__(
        self,
        *,
        python: str,
        cwd: Path = REPO_ROOT,
        timeout_seconds: float = 300.0,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.python = python
        self.cwd = cwd
        self.timeout_seconds = timeout_seconds
        self.environment = dict(environment or os.environ)
        # A reference checkout may be useful for old developer diagnostics, but it
        # must never supply the installed-stock live validation path.
        entries = [
            entry
            for entry in self.environment.get("PYTHONPATH", "").split(os.pathsep)
            if entry and "references/roboflow-inference" not in entry
        ]
        if entries:
            self.environment["PYTHONPATH"] = os.pathsep.join(entries)
        else:
            self.environment.pop("PYTHONPATH", None)

    def invoke(self, command: str, arguments: Sequence[str]) -> Mapping[str, Any]:
        argv = [
            self.python,
            "-m",
            "livepeer_roboflow",
            command,
            *map(str, arguments),
            "--json",
        ]
        try:
            completed = subprocess.run(
                argv,
                cwd=self.cwd,
                env=self.environment,
                text=True,
                capture_output=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise EvidenceError(f"{command}: CLI subprocess failed to execute") from exc
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise EvidenceError(f"{command}: CLI did not emit one JSON envelope") from exc
        if not isinstance(payload, dict):
            raise EvidenceError(f"{command}: CLI envelope is not an object")
        if payload.get("schema_version") != CLI_SCHEMA_VERSION:
            raise EvidenceError(f"{command}: stable CLI schema was not observed")
        if payload.get("command") != command:
            raise EvidenceError(f"{command}: CLI returned the wrong command name")
        if completed.returncode != 0 or payload.get("ok") is not True:
            raise EvidenceError(f"{command}: live CLI command failed")
        return payload

    def follow_events(
        self,
        session: Path,
        *,
        sessions_root: Path,
    ) -> Sequence[Mapping[str, Any]]:
        argv = [
            self.python,
            "-m",
            "livepeer_roboflow",
            "events",
            str(session),
            "--sessions-root",
            str(sessions_root),
            "--follow",
            "--poll-interval",
            "0.05",
            "--timeout",
            "5",
            "--json",
        ]
        try:
            completed = subprocess.run(
                argv,
                cwd=self.cwd,
                env=self.environment,
                text=True,
                capture_output=True,
                timeout=min(self.timeout_seconds, 30.0),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise EvidenceError("events --follow: CLI subprocess failed to execute") from exc
        records: list[Mapping[str, Any]] = []
        try:
            for line in completed.stdout.splitlines():
                if not line.strip():
                    continue
                payload = json.loads(line)
                if not isinstance(payload, dict):
                    raise EvidenceError("events --follow: NDJSON record is not an object")
                records.append(payload)
        except json.JSONDecodeError as exc:
            raise EvidenceError("events --follow: CLI emitted invalid NDJSON") from exc
        if completed.returncode != 0:
            raise EvidenceError("events --follow: live CLI command failed")
        if not records:
            raise EvidenceError("events --follow: live session emitted no NDJSON records")
        for record in records:
            if (
                record.get("schema_version") != CLI_EVENT_SCHEMA_VERSION
                or record.get("command") != "events"
                or record.get("ok") is not True
                or not isinstance(record.get("event"), Mapping)
                or record.get("error") is not None
            ):
                raise EvidenceError(
                    "events --follow: stable successful NDJSON contract was not observed"
                )
        return records


def _command_row(
    command: str,
    payload: Mapping[str, Any],
    *,
    observations: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "command": command,
        "ok": payload.get("ok") is True,
        "schema_version": payload.get("schema_version"),
        "observations": sanitize(dict(observations or {})),
    }


def _prepare_media(work_dir: Path, source: Path | None) -> MediaInputs:
    """Create a one-second A/V fixture, or derive bounded helper inputs from one."""

    work_dir.mkdir(parents=True, exist_ok=True)
    av_path = work_dir / "phase3-tiny-av.mp4"
    if source is None:
        generation = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=2:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:sample_rate=16000:duration=1",
            "-shortest",
            "-c:v",
            "mpeg4",
            "-q:v",
            "8",
            "-c:a",
            "aac",
            str(av_path),
        ]
        _run_media_command(generation, "could not create the tiny A/V fixture")
    else:
        original = source.expanduser().resolve()
        if not original.is_file():
            raise EvidenceError(f"media source is not a file: {original}")
        if original == av_path.resolve():
            av_path = work_dir / "phase3-tiny-av.normalized.mp4"
        _run_media_command(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(original),
                "-t",
                "1",
                "-map",
                "0:v:0",
                "-map",
                "0:a:0",
                "-c:v",
                "mpeg4",
                "-q:v",
                "8",
                "-c:a",
                "aac",
                str(av_path),
            ],
            "could not normalize the supplied source to a tiny A/V fixture",
        )
    if not av_path.is_file():
        raise EvidenceError(f"media source is not a file: {av_path}")

    audio = work_dir / "phase3-tiny-audio.wav"
    image = work_dir / "phase3-tiny-frame.jpg"
    _run_media_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(av_path),
            "-t",
            "1",
            "-ac",
            "1",
            "-ar",
            "16000",
            str(audio),
        ],
        "could not extract the bounded audio helper input",
    )
    _run_media_command(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(av_path),
            "-frames:v",
            "1",
            str(image),
        ],
        "could not extract the bounded image helper input",
    )
    return MediaInputs(source=av_path, audio=audio, image=image)


def _run_media_command(argv: Sequence[str], failure: str) -> None:
    try:
        completed = subprocess.run(
            list(argv),
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError(failure) from exc
    if completed.returncode != 0:
        raise EvidenceError(failure)


def _observe_budget_enforcement() -> bool:
    """Exercise active runtime cancellation locally without network or inference."""

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from livepeer_roboflow.packs.loader import load_pack
    from livepeer_roboflow.session_runtime import BudgetExceededError, SessionRuntime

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
    with tempfile.TemporaryDirectory(prefix="phase3-budget-evidence-") as raw_dir:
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
            try:
                status = json.loads(
                    (Path(raw_dir) / "status.json").read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError):
                return False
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


def _session_dir(payload: Mapping[str, Any]) -> Path:
    status_path = payload.get("status")
    if not isinstance(status_path, str) or not status_path:
        raise EvidenceError("run-session did not expose its durable status path")
    return Path(status_path).expanduser().resolve().parent


def _artifact_identity(row: Mapping[str, Any]) -> str:
    for field in ("artifact_id", "uri", "filename"):
        value = row.get(field)
        if isinstance(value, str) and value:
            return value
    raise EvidenceError("artifact list contains a row with no retrievable identity")


def _load_session_result(session_dir: Path) -> Mapping[str, Any]:
    path = session_dir / "workflow-result.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError("completed session has no valid workflow result") from exc
    if not isinstance(value, Mapping):
        raise EvidenceError("completed session workflow result is not an object")
    return value


def produce_evidence(
    *,
    executor: Executor,
    media: MediaInputs,
    work_dir: Path,
    budget_observer: Callable[[], bool] = _observe_budget_enforcement,
    session_result_loader: Callable[[Path], Mapping[str, Any]] = _load_session_result,
    evidence_id: str | None = None,
    captured_at: str | None = None,
    secret_values: Sequence[str] = (),
) -> dict[str, Any]:
    """Orchestrate all required CLI verbs and return gate-assertable evidence."""

    sessions_root = work_dir / "sessions"
    run_dir = sessions_root / "run-compat"
    session_dir = sessions_root / "run-session"
    built = work_dir / "meeting-memory-av.workflow.json"
    source_state = work_dir / "source-resolution"
    commands: list[dict[str, Any]] = []

    capabilities = executor.invoke("capabilities", [])
    commands.append(
        _command_row(
            "capabilities",
            capabilities,
            observations={"count": int(capabilities.get("count") or 0), "provider": "endpoint"},
        )
    )
    search = executor.invoke("search", ["--provider", "endpoint"])
    commands.append(
        _command_row("search", search, observations={"count": int(search.get("count") or 0)})
    )
    resolved = executor.invoke(
        "resolve-source",
        [
            str(media.source),
            "--session-dir",
            str(source_state),
            "--session-id",
            "phase3_cli_evidence",
            "--preflight-only",
        ],
    )
    commands.append(
        _command_row(
            "resolve-source",
            resolved,
            observations={"source_resolved": resolved.get("ok") is True},
        )
    )
    build = executor.invoke(
        "build",
        ["meeting-memory-av", "--output", str(built), "--force"],
    )
    commands.append(
        _command_row(
            "build",
            build,
            observations={"step_count": int(build.get("step_count") or 0)},
        )
    )
    validate = executor.invoke("validate", ["meeting-memory"])
    commands.append(_command_row("validate", validate))
    doctor = executor.invoke(
        "doctor",
        [
            "meeting-memory",
            "--source",
            str(media.source),
            "--sessions-root",
            str(sessions_root),
            "--provider",
            "endpoint",
            "--timeout",
            "10",
        ],
    )
    commands.append(
        _command_row(
            "doctor",
            doctor,
            observations={"check_count": len(doctor.get("checks") or [])},
        )
    )

    bounded_run_args = [
        "meeting-memory",
        "--source",
        str(media.source),
        "--duration",
        "1",
        "--max-fps",
        "0.2",
        "--audio-max-total-units",
        "2",
        "--provider",
        "endpoint",
    ]
    run = executor.invoke("run", [*bounded_run_args, "--session-dir", str(run_dir)])
    commands.append(
        _command_row(
            "run",
            run,
            observations={
                "state": run.get("state"),
                "event_count": int((run.get("events") or {}).get("count") or 0),
                "search_count": int((run.get("search") or {}).get("doc_count") or 0),
                "budgets": run.get("budgets") or {},
            },
        )
    )
    run_session = executor.invoke(
        "run-session",
        [*bounded_run_args, "--session-dir", str(session_dir)],
    )
    commands.append(
        _command_row(
            "run-session",
            run_session,
            observations={
                "state": run_session.get("state"),
                "event_count": int((run_session.get("events") or {}).get("count") or 0),
                "search_count": int(
                    (run_session.get("search") or {}).get("doc_count") or 0
                ),
                "budgets": run_session.get("budgets") or {},
            },
        )
    )
    durable_session = _session_dir(run_session)

    status = executor.invoke(
        "status",
        [str(durable_session), "--sessions-root", str(sessions_root)],
    )
    status_body = status.get("status") if isinstance(status.get("status"), Mapping) else {}
    commands.append(
        _command_row(
            "status",
            status,
            observations={
                "state": status_body.get("state"),
                "counts": status_body.get("counts") or {},
            },
        )
    )
    events = executor.invoke(
        "events",
        [str(durable_session), "--sessions-root", str(sessions_root)],
    )
    followed_events = list(
        executor.follow_events(
            durable_session,
            sessions_root=sessions_root,
        )
    )
    follow_sequences = [record.get("sequence") for record in followed_events]
    follow_session_ids = {
        str(record.get("session_id") or "") for record in followed_events
    }
    follow_contract = {
        "mode": "follow",
        "schema_version": CLI_EVENT_SCHEMA_VERSION,
        "record_count": len(followed_events),
        "sequences_contiguous": follow_sequences
        == list(range(1, len(followed_events) + 1)),
        "single_session": len(follow_session_ids) == 1 and "" not in follow_session_ids,
        "real_network_session": True,
    }
    commands.append(
        _command_row(
            "events",
            events,
            observations={
                "count": int(events.get("count") or 0),
                "follow": follow_contract,
            },
        )
    )
    artifacts = executor.invoke(
        "artifacts",
        ["list", str(durable_session), "--sessions-root", str(sessions_root)],
    )
    artifact_rows = artifacts.get("artifacts")
    if not isinstance(artifact_rows, list):
        artifact_rows = []
    materialized_rows = [
        row
        for row in artifact_rows
        if isinstance(row, Mapping)
        and row.get("missing") is not True
        and row.get("checksum")
    ]
    verified = []
    for row in materialized_rows:
        fetched = executor.invoke(
            "artifacts",
            [
                "get",
                str(durable_session),
                _artifact_identity(row),
                "--sessions-root",
                str(sessions_root),
            ],
        )
        verified.append(fetched.get("verified") is True)
    commands.append(
        _command_row(
            "artifacts",
            artifacts,
            observations={
                "count": len(artifact_rows),
                "materialized_count": len(materialized_rows),
                "missing_count": len(artifact_rows) - len(materialized_rows),
                "all_checksums_verified": bool(verified) and all(verified),
            },
        )
    )

    transcribe = executor.invoke(
        "transcribe",
        [
            str(media.audio),
            "--provider",
            "endpoint",
            "--max-total-units",
            "2",
        ],
    )
    transcribe_units = _actual_units(transcribe)
    commands.append(
        _command_row(
            "transcribe",
            transcribe,
            observations={"actual_units": transcribe_units, "max_total_units": 2},
        )
    )
    analyze = executor.invoke(
        "analyze",
        [
            str(media.image),
            "--provider",
            "endpoint",
            "--max-total-units",
            "1",
        ],
    )
    analyze_units = _actual_units(analyze)
    commands.append(
        _command_row(
            "analyze",
            analyze,
            observations={
                "actual_units": analyze_units,
                "max_total_units": 1,
                "model_input_kind": "image",
                "video_uploaded_to_model": False,
            },
        )
    )

    workflow_result = session_result_loader(durable_session)
    search_count = int((run_session.get("search") or {}).get("doc_count") or 0)
    event_count = int(events.get("count") or 0)
    session_usage = _usage_present(workflow_result)
    session_payment = _payment_present(workflow_result)
    budget_enforced = bool(budget_observer())
    contract = {
        "session_completed": (
            run_session.get("state") == "completed"
            and status_body.get("state") == "completed"
        ),
        "events_present": event_count > 0,
        "artifacts_present": bool(materialized_rows),
        "checksums_valid": bool(verified) and all(verified),
        "search_present": search_count > 0,
        "usage_present": session_usage,
        "payment_present": session_payment,
        "budget_enforcement_observed": budget_enforced,
        "events_follow_present": (
            follow_contract["record_count"] > 0
            and follow_contract["sequences_contiguous"] is True
            and follow_contract["single_session"] is True
        ),
    }
    missing_commands = REQUIRED_COMMANDS - {
        str(row.get("command")) for row in commands if row.get("ok") is True
    }
    if missing_commands:
        raise EvidenceError(
            "required CLI commands were not observed: " + ", ".join(sorted(missing_commands))
        )
    failed_contract = [name for name, passed in contract.items() if passed is not True]
    if failed_contract:
        raise EvidenceError(
            "product contract assertions failed: " + ", ".join(failed_contract)
        )
    if transcribe_units < 1 or analyze_units < 1:
        raise EvidenceError("direct helper paid work units were not observed")

    evidence = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "evidence_kind": "cli_live_e2e",
        "evidence_id": evidence_id or f"phase3-cli-live-e2e-{_utc_id()}",
        "status": "passed",
        "secret_free": True,
        "captured_at": captured_at or _utc_now(),
        "tier": "T2",
        "real_network": True,
        "human_interaction_required": False,
        "source": {
            "kind": "tiny_local_av",
            "sha256": _sha256(media.source),
            "bytes": media.source.stat().st_size,
            "execution_duration_ceiling_seconds": 1,
        },
        "commands": commands,
        "product_contract": contract,
        "direct_helpers": {
            "transcribe": {
                "real_network": True,
                "provider": "endpoint",
                "actual_units": transcribe_units,
                "max_total_units": 2,
            },
            "analyze": {
                "real_network": True,
                "provider": "endpoint",
                "actual_units": analyze_units,
                "max_total_units": 4,
            },
        },
    }
    evidence = sanitize(evidence, secret_values=secret_values)
    _assert_secret_free(evidence, secret_values=secret_values)
    return evidence


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=None, help="optional tiny local A/V file")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--python", default=sys.executable, help="Python hosting the packaged CLI")
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--timeout", type=float, default=300.0)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not os.environ.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"):
        raise SystemExit(
            "endpoint credential is not loaded; source .env before intentional T2 execution"
        )
    managed = None
    work_dir = args.work_dir
    if work_dir is None:
        managed = tempfile.TemporaryDirectory(prefix="phase3-cli-live-")
        work_dir = Path(managed.name)
    else:
        work_dir = work_dir.resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
    secrets = tuple(
        value
        for name in (
            "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
            "ROBOFLOW_API_KEY",
        )
        if (value := os.environ.get(name))
    )
    from roboflow_livepeer_blocks.providers import LivepeerModulesProvider

    provider = LivepeerModulesProvider.from_env()
    catalog = provider.discover()
    compatible = catalog.image_understanding_offerings()
    if not compatible:
        blocked = no_compatible_vision_evidence(catalog=catalog.raw)
        _write_json_atomic(args.output.resolve(), blocked)
        sys.stderr.write(
            json.dumps(
                {
                    "status": "external_blocked",
                    "output": str(args.output.resolve()),
                    "blocker": blocked["blocker"],
                },
                sort_keys=True,
            )
            + "\n"
        )
        return 1
    try:
        media = _prepare_media(work_dir, args.source)
        executor = SubprocessCLI(
            python=args.python,
            timeout_seconds=args.timeout,
        )
        evidence = produce_evidence(
            executor=executor,
            media=media,
            work_dir=work_dir,
            secret_values=secrets,
        )
        _write_json_atomic(args.output.resolve(), evidence)
    except EvidenceError as exc:
        message = sanitize(str(exc), secret_values=secrets)
        sys.stderr.write(f"phase3 CLI evidence failed: {message}\n")
        return 1
    finally:
        if managed is not None:
            managed.cleanup()
    sys.stdout.write(
        json.dumps(
            {
                "status": "passed",
                "output": str(args.output.resolve()),
                "evidence_id": evidence["evidence_id"],
            }
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
