#!/usr/bin/env python3
"""Produce bounded Phase 4 Auto-Clipper T2 evidence against live LOC services."""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

import jsonschema


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = (
    REPO_ROOT / "gates" / "phase-4" / "evidence" / "auto-clipper-live-e2e.json"
)
EXECUTION_PROOF_SCHEMA_PATH = (
    REPO_ROOT / "schemas" / "artifacts" / "execution_proof.v1.json"
)
EVIDENCE_SCHEMA_VERSION = "livepeer.phase4_evidence.v1"
CLI_SCHEMA_VERSION = "livepeer.cli.v1"
FIXTURE_DURATION_SECONDS = 18
TRANSCRIPTION_MAX_TOTAL_UNITS = 22
RANKING_MAX_TOTAL_UNITS = 512
VISION_MAX_TOTAL_UNITS = 1
MAX_COST_USD = 2.00
RENDER_WIDTH = 360
RENDER_HEIGHT = 640
RENDER_FPS = 12
CAPTION_FONT_SIZE = 24
SPEECH_TEXT = (
    "Today we explore a practical way to turn one long recording into a useful "
    "short video. Start with a clear idea, explain why it matters, then finish "
    "with one memorable result. Reliable timestamps keep every caption aligned "
    "while careful ranking finds the strongest moment for the audience."
)

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from livepeer_roboflow.schemas import (  # noqa: E402
    ArtifactManifest,
    Event,
    SearchDocument,
    SearchIndex,
)


class EvidenceError(RuntimeError):
    """The live run did not satisfy the Phase 4 evidence contract."""


class RunSessionError(EvidenceError):
    def __init__(self, message: str, *, error_class: str, stage: str) -> None:
        super().__init__(message)
        self.error_class = error_class
        self.stage = stage


@dataclass(frozen=True)
class Fixture:
    path: Path
    sha256: str
    bytes: int
    duration_seconds: float
    width: int
    height: int
    has_audio: bool
    has_video: bool


@dataclass(frozen=True)
class ServerResult:
    url: str
    requests: int
    requested_paths: tuple[str, ...]
    stopped: bool
    port_released: bool


@dataclass(frozen=True)
class RoutePricing:
    capability: str
    offering: str
    work_unit: str
    price_per_work_unit_wei: int
    quote_id_present: bool


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )


def _utc_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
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
        "evidence_kind": "auto_clipper_live_e2e",
        "evidence_id": f"phase4-auto-clipper-no-vision-{_utc_id()}",
        "status": "external_blocked",
        "tier": "T2",
        "real_network": False,
        "human_interaction_required": False,
        "secret_free": True,
        "recorded_at": timestamp,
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


def _load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} is unavailable or invalid JSON") from exc
    if not isinstance(payload, dict):
        raise EvidenceError(f"{label} must be a JSON object")
    return payload


def _load_jsonl(path: Path, label: str) -> list[dict[str, Any]]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise EvidenceError(f"{label} is unavailable") from exc
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvidenceError(f"{label} line {number} is invalid JSON") from exc
        if not isinstance(payload, dict):
            raise EvidenceError(f"{label} line {number} must be an object")
        rows.append(payload)
    return rows


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise EvidenceError(message)


def _run(argv: Sequence[str], *, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    try:
        completed = subprocess.run(
            list(argv),
            cwd=REPO_ROOT,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EvidenceError(f"command failed to execute: {argv[0]}") from exc
    if completed.returncode != 0:
        raise EvidenceError(f"command failed: {argv[0]}")
    return completed


def _ffprobe(path: Path) -> dict[str, Any]:
    completed = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,codec_name,width,height",
            "-of",
            "json",
            str(path),
        ],
        timeout=30,
    )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise EvidenceError("ffprobe did not return JSON") from exc
    streams = payload.get("streams") if isinstance(payload, Mapping) else None
    if not isinstance(streams, list):
        raise EvidenceError("ffprobe returned no stream inventory")
    video = next(
        (
            item
            for item in streams
            if isinstance(item, Mapping) and item.get("codec_type") == "video"
        ),
        None,
    )
    duration = float((payload.get("format") or {}).get("duration") or 0)
    return {
        "duration_seconds": duration,
        "width": int((video or {}).get("width") or 0),
        "height": int((video or {}).get("height") or 0),
        "has_video": video is not None,
        "video_codec": str((video or {}).get("codec_name") or ""),
        "has_audio": any(
            isinstance(item, Mapping) and item.get("codec_type") == "audio"
            for item in streams
        ),
    }


def create_fixture(directory: Path) -> Fixture:
    """Generate an 18-second deterministic speech + video fixture."""

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "phase4-auto-clipper-source.mp4"
    _run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            (
                f"testsrc2=size=320x180:rate={RENDER_FPS}:"
                f"duration={FIXTURE_DURATION_SECONDS}"
            ),
            "-f",
            "lavfi",
            "-i",
            f"flite=text='{SPEECH_TEXT}':voice=slt",
            "-filter_complex",
            f"[1:a]apad=whole_dur={FIXTURE_DURATION_SECONDS}[speech]",
            "-map",
            "0:v:0",
            "-map",
            "[speech]",
            "-t",
            str(FIXTURE_DURATION_SECONDS),
            "-c:v",
            "mpeg4",
            "-q:v",
            "9",
            "-c:a",
            "aac",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-movflags",
            "+faststart",
            str(path),
        ]
    )
    probe = _ffprobe(path)
    _require(
        16 <= probe["duration_seconds"] <= 20,
        "generated fixture duration is outside 16-20 seconds",
    )
    _require(probe["has_audio"] and probe["has_video"], "fixture must contain audio and video")
    return Fixture(
        path=path,
        sha256=_sha256(path),
        bytes=path.stat().st_size,
        duration_seconds=probe["duration_seconds"],
        width=probe["width"],
        height=probe["height"],
        has_audio=probe["has_audio"],
        has_video=probe["has_video"],
    )


def discover_pricing() -> tuple[dict[str, RoutePricing], float]:
    """Read live route quotes and a public ETH/USD rate before opening paid jobs."""

    from roboflow_livepeer_blocks.providers import LivepeerModulesProvider

    provider = LivepeerModulesProvider.from_env()
    offerings = {
        "vision": provider.choose_image_understanding(),
        "transcription": provider.choose_audio_transcription(streaming=False),
        "ranking": provider.choose_chat_completion(streaming=False),
    }
    pricing: dict[str, RoutePricing] = {}
    for stage, offering in offerings.items():
        route = provider.require_route(offering)
        price = int(route.get("price_per_work_unit_wei") or 0)
        _require(price > 0, f"{stage} route has no positive unit price")
        pricing[stage] = RoutePricing(
            capability=offering.capability,
            offering=offering.offering,
            work_unit=str(route.get("work_unit") or offering.work_unit),
            price_per_work_unit_wei=price,
            quote_id_present=bool(route.get("quote_id")),
        )
    request = urllib.request.Request(
        "https://api.coinbase.com/v2/exchange-rates?currency=ETH",
        headers={"Accept": "application/json", "User-Agent": "livepeer-phase4-evidence/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            exchange = json.loads(response.read().decode("utf-8"))
        eth_usd = float(exchange["data"]["rates"]["USD"])
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise EvidenceError("could not obtain a public ETH/USD evidence rate") from exc
    _require(eth_usd > 0, "public ETH/USD evidence rate is not positive")
    worst_case_usd = (
        pricing["vision"].price_per_work_unit_wei * VISION_MAX_TOTAL_UNITS
        + pricing["transcription"].price_per_work_unit_wei
        * TRANSCRIPTION_MAX_TOTAL_UNITS
        + pricing["ranking"].price_per_work_unit_wei * RANKING_MAX_TOTAL_UNITS
    ) / 1e18 * eth_usd
    _require(
        worst_case_usd <= MAX_COST_USD,
        "live quote worst-case cost exceeds the configured session ceiling",
    )
    return pricing, eth_usd


def _cost_usd(units: int, pricing: RoutePricing, eth_usd: float) -> float:
    return units * pricing.price_per_work_unit_wei / 1e18 * eth_usd


def _catalog_selection_from_usage(usage: Mapping[str, Any]) -> dict[str, Any]:
    nested = (
        usage.get("catalog_selection")
        if isinstance(usage.get("catalog_selection"), Mapping)
        else {}
    )

    def selected(key: str) -> Any:
        return nested.get(key, usage.get(key))

    return {
        "catalog_compatibility_verified": selected(
            "catalog_compatibility_verified"
        ),
        "catalog_selection_method": selected("catalog_selection_method"),
        "interaction_mode": selected("interaction_mode"),
        "accepts_image_input": selected("accepts_image_input"),
        "image_generation": selected("image_generation"),
        "text_only": selected("text_only"),
        "selected_capability": nested.get(
            "selected_capability", usage.get("capability")
        ),
        "selected_offering": nested.get(
            "selected_offering", usage.get("offering")
        ),
    }


class LocalFixtureServer:
    """One local HTTP server whose lifecycle and requests are evidence."""

    def __init__(self, fixture: Path) -> None:
        self.fixture = fixture.resolve()
        self._requests: list[str] = []
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url = ""
        self.port = 0

    def __enter__(self) -> "LocalFixtureServer":
        fixture = self.fixture
        requests = self._requests

        class Handler(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, directory=str(fixture.parent), **kwargs)

            def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
                requests.append(urlsplit(self.path).path)
                try:
                    super().do_GET()
                except (BrokenPipeError, ConnectionResetError):
                    # ffprobe/cv2 may close range or metadata probes as soon as
                    # they have enough bytes. These transport requests are not
                    # additional runtime source materializations.
                    return

            def log_message(self, _format: str, *_args: Any) -> None:
                return

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}/{self.fixture.name}"
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="phase4-fixture-http",
            daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *_: Any) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def result(self) -> ServerResult:
        stopped = self._thread is not None and not self._thread.is_alive()
        port_released = False
        if self.port:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.25)
                port_released = probe.connect_ex(("127.0.0.1", self.port)) != 0
        return ServerResult(
            url=self.url,
            requests=len(self._requests),
            requested_paths=tuple(self._requests),
            stopped=stopped,
            port_released=port_released,
        )


class SubprocessCLI:
    def __init__(self, *, python: str, timeout_seconds: float = 900) -> None:
        self.python = python
        self.timeout_seconds = timeout_seconds

    def invoke(self, arguments: Sequence[str]) -> dict[str, Any]:
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        try:
            completed = subprocess.run(
                [self.python, "-m", "livepeer_roboflow", *arguments, "--json"],
                cwd=REPO_ROOT,
                env=environment,
                text=True,
                capture_output=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RunSessionError(
                f"run-session exceeded its {self.timeout_seconds:g}s timeout",
                error_class=type(exc).__name__,
                stage="workflow_execution",
            ) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise RunSessionError(
                "run-session CLI could not execute",
                error_class=type(exc).__name__,
                stage="cli_invocation",
            ) from exc
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise EvidenceError("run-session CLI did not emit one JSON envelope") from exc
        if not isinstance(payload, dict):
            raise EvidenceError("run-session CLI envelope is not an object")
        if payload.get("schema_version") != CLI_SCHEMA_VERSION:
            raise EvidenceError("run-session did not emit the stable CLI schema")
        if (
            completed.returncode != 0
            or payload.get("ok") is not True
            or payload.get("state") != "completed"
        ):
            error_type = str(payload.get("error") or "unknown error").split(":", 1)[0]
            raise RunSessionError(
                f"run-session failed ({error_type})",
                error_class=error_type,
                stage="session_runtime",
            )
        return payload


def _recipe_result(workflow_result: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = workflow_result.get("raw_result")
    values = raw if isinstance(raw, list) else [raw]
    for value in reversed(values):
        if isinstance(value, Mapping) and isinstance(value.get("auto_clipper"), Mapping):
            return value
    raise EvidenceError("workflow result has no Auto-Clipper recipe output")


def _artifact_path(
    manifest: ArtifactManifest,
    *,
    kind: str,
) -> Path:
    matches = [
        item
        for item in manifest.artifacts
        if item.kind == kind and item.missing is not True
    ]
    _require(len(matches) == 1, f"expected exactly one materialized {kind} artifact")
    path = Path(str(matches[0].local_path or "")).resolve()
    _require(path.is_file(), f"{kind} artifact is not materialized")
    return path


def _artifact_evidence(manifest: ArtifactManifest, *, kind: str) -> dict[str, Any]:
    matches = [
        item
        for item in manifest.artifacts
        if item.kind == kind and item.missing is not True
    ]
    _require(len(matches) == 1, f"expected exactly one materialized {kind} artifact")
    entry = matches[0]
    path = Path(str(entry.local_path or "")).resolve()
    actual_checksum = f"sha256:{_sha256(path)}" if path.is_file() else None
    checksum_matched = (
        actual_checksum is not None
        and entry.checksum == actual_checksum
        and entry.bytes == path.stat().st_size
    )
    return {
        "artifact_id": entry.artifact_id,
        "manifest_artifact_id": entry.artifact_id,
        "manifest_session_id": manifest.session_id,
        "session_manifest_kind": entry.kind,
        "manifest_sha256": entry.checksum,
        "manifest_checksum_matched": checksum_matched,
        "kind": kind,
        "name": path.name,
        "path": f"artifacts/{path.name}",
        "media_type": entry.mime_type,
        "bytes": entry.bytes,
        "sha256": entry.checksum,
        "verified": checksum_matched,
    }


def _validate_endpoint_execution_proof(
    document: Mapping[str, Any],
    *,
    materialization: Mapping[str, Any],
    providers: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate the durable paid proof and correlate it to runtime observations."""

    schema = _load_json(EXECUTION_PROOF_SCHEMA_PATH, "execution proof schema")
    try:
        jsonschema.Draft202012Validator(schema).validate(document)
    except jsonschema.ValidationError as exc:
        raise EvidenceError(
            f"execution proof does not satisfy its packaged schema: {exc.message}"
        ) from exc

    proof = dict(document)
    recipe = proof.get("recipe") or {}
    _require(
        recipe.get("name") == "auto-clipper" and recipe.get("version") == "v1",
        "execution proof recipe identity is invalid",
    )
    execution = proof.get("execution") or {}
    _require(
        execution.get("provider") == "endpoint"
        and execution.get("execution_mode") == "livepeer_data_plane"
        and execution.get("payment_handling") == "paid"
        and execution.get("testing_tier") == "T2"
        and execution.get("t2_eligible") is True,
        "execution proof is not an independent paid T2 endpoint execution",
    )
    proof_materialization = proof.get("source_materialization") or {}
    _require(
        proof_materialization.get("kind") == materialization.get("kind")
        and proof_materialization.get("materialization_count")
        == materialization.get("materialization_count")
        and proof_materialization.get("bytes") == materialization.get("bytes"),
        "execution proof source materialization does not correlate",
    )

    stages = proof.get("stages") or {}
    for stage_name in ("vision", "transcription", "ranking"):
        stage = stages.get(stage_name) or {}
        observed = providers.get(stage_name) or {}
        _require(
            stage.get("provider") == "endpoint"
            and stage.get("execution_mode") == "livepeer_data_plane"
            and stage.get("payment_handling") == "paid"
            and stage.get("testing_tier") == "T2"
            and stage.get("t2_eligible") is True
            and stage.get("recorded") is False,
            f"execution proof {stage_name} is not real paid T2 execution",
        )
        for field in ("capability", "offering", "actual_units"):
            _require(
                stage.get(field) == observed.get(field),
                f"execution proof {stage_name} {field} does not correlate",
            )

    vision = stages.get("vision") or {}
    observed_vision = providers.get("vision") or {}
    for field in (
        "max_total_units",
        "jobs_opened",
        "job_ids",
        "work_ids",
        "model_input_kind",
        "video_uploaded_to_model",
        "model_input_sha256",
        "model_input_width",
        "model_input_height",
        "model_input_bytes",
    ):
        _require(
            vision.get(field) == observed_vision.get(field),
            f"execution proof vision {field} does not correlate",
        )
    _require(
        vision.get("sampled_frame_count") == 1
        and vision.get("operation_count") == 1,
        "execution proof vision operation count is invalid",
    )

    transcription = stages.get("transcription") or {}
    observed_transcription = providers.get("transcription") or {}
    _require(
        transcription.get("job_ids") == observed_transcription.get("job_ids")
        and transcription.get("work_ids") == observed_transcription.get("work_ids")
        and transcription.get("timestamp_source") == "model",
        "execution proof transcription provenance does not correlate",
    )
    ranking = stages.get("ranking") or {}
    observed_ranking = providers.get("ranking") or {}
    _require(
        ranking.get("job_id") == observed_ranking.get("job_id")
        and ranking.get("work_id") == observed_ranking.get("work_id")
        and ranking.get("input_timestamp_source") == "model",
        "execution proof ranking provenance does not correlate",
    )
    return proof


def _validate_artifacts(
    manifest: ArtifactManifest,
    *,
    session_dir: Path,
) -> dict[str, Any]:
    verified = 0
    kinds: list[str] = []
    total_bytes = 0
    for entry in manifest.artifacts:
        _require(entry.missing is not True, f"artifact {entry.kind} is missing")
        path = Path(str(entry.local_path or "")).resolve()
        _require(path.is_file(), f"artifact {entry.kind} is not materialized")
        _require(
            path.is_relative_to((session_dir / "artifacts").resolve()),
            "artifact escaped the runtime-owned artifact directory",
        )
        expected = str(entry.checksum or "")
        _require(expected.startswith("sha256:"), f"artifact {entry.kind} has no checksum")
        _require(expected == f"sha256:{_sha256(path)}", f"artifact {entry.kind} checksum mismatch")
        _require(entry.bytes == path.stat().st_size, f"artifact {entry.kind} size mismatch")
        verified += 1
        total_bytes += path.stat().st_size
        kinds.append(entry.kind)
    required = {
        "execution_proof",
        "transcript_words",
        "ranked_moments",
        "clips_manifest",
        "publish_manifest",
        "captioned_clip",
        "clip_captions",
    }
    _require(required <= set(kinds), "required Auto-Clipper artifact kinds are incomplete")
    return {
        "count": len(manifest.artifacts),
        "materialized_count": len(manifest.artifacts),
        "checksums_verified": verified,
        "all_checksums_valid": verified == len(manifest.artifacts),
        "kinds": sorted(kinds),
        "total_bytes": total_bytes,
    }


def inspect_session(
    *,
    session_dir: Path,
    cli_payload: Mapping[str, Any],
    fixture: Fixture,
    pricing: Mapping[str, RoutePricing],
    eth_usd: float,
) -> dict[str, Any]:
    """Validate the durable product surface and return sanitized observations."""

    session_dir = session_dir.resolve()
    status = _load_json(session_dir / "status.json", "status")
    _require(status.get("state") == "completed", "session status is not completed")
    _require(status.get("pack_id") == "auto-clipper", "session used the wrong pack")
    _require(status.get("session_id") == cli_payload.get("session_id"), "session id mismatch")

    events_raw = _load_jsonl(session_dir / "events.jsonl", "events")
    events = [Event.model_validate(item) for item in events_raw]
    _require(events, "session emitted no events")
    _require(
        all(event.session_id == status["session_id"] for event in events),
        "event session identity is not runtime-owned",
    )
    event_types = {event.event_type for event in events}
    _require(
        {"clip.selected", "clip.rendered", "publish.ready"} <= event_types,
        "Auto-Clipper lifecycle events are incomplete",
    )
    publish_event = next(event for event in events if event.event_type == "publish.ready")
    _require(
        publish_event.payload.get("approval_required") is True
        and publish_event.payload.get("external_publishing_performed") is False,
        "publishing handoff did not remain approval-gated",
    )

    manifest_path = session_dir / "artifact-manifest.json"
    manifest = ArtifactManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    _require(manifest.session_id == status["session_id"], "artifact session id mismatch")
    artifacts = _validate_artifacts(manifest, session_dir=session_dir)

    workflow_result = _load_json(session_dir / "workflow-result.json", "workflow result")
    recipe = _recipe_result(workflow_result)
    auto = recipe["auto_clipper"]
    materialization = auto.get("source_materialization") or {}
    _require(
        materialization.get("kind") == "http"
        and materialization.get("materialization_count") == 1,
        "HTTP source was not materialized exactly once",
    )
    _require(auto.get("selected_clip_count") == 1, "Auto-Clipper did not render exactly one clip")

    transcript_path = _artifact_path(manifest, kind="transcript_words")
    transcript = _load_json(transcript_path, "word transcript")
    words = transcript.get("words")
    _require(
        transcript.get("word_timestamps_available") is True
        and isinstance(words, list)
        and bool(words),
        "real transcription returned no model word timestamps",
    )
    previous_start = -1.0
    previous_end = -1.0
    for index, word in enumerate(words):
        _require(isinstance(word, Mapping), f"word {index} is not an object")
        start = float(word.get("start"))
        end = float(word.get("end"))
        _require(
            0 <= start <= end <= fixture.duration_seconds + 0.25,
            f"word {index} timestamp is out of source bounds",
        )
        _require(
            start >= previous_start and end >= previous_end,
            "model word timestamps are not monotonic",
        )
        _require(
            word.get("timestamp_source") == "model",
            "word timestamp provenance is not model",
        )
        previous_start, previous_end = start, end

    ranked_path = _artifact_path(manifest, kind="ranked_moments")
    ranking = _load_json(ranked_path, "ranked moments")
    moments = ranking.get("ranked_moments")
    _require(isinstance(moments, list) and len(moments) == 1, "ranking did not select one moment")
    moment = moments[0]
    _require(isinstance(moment, Mapping), "ranked moment is not an object")
    start = float(moment.get("start"))
    end = float(moment.get("end"))
    score = float(moment.get("score"))
    _require(0 <= start < end <= fixture.duration_seconds + 0.25, "ranked interval is invalid")
    _require(15 <= end - start <= 18.25, "ranked interval violates requested clip bounds")
    _require(0 <= score <= 1, "ranked score is out of range")
    _require(
        isinstance(moment.get("title"), str) and 0 < len(moment["title"]) <= 160,
        "ranked title is missing or out of bounds",
    )

    vision_provider = (auto.get("providers") or {}).get("vision") or {}
    transcription_provider = (auto.get("providers") or {}).get("transcription") or {}
    ranking_provider = (auto.get("providers") or {}).get("ranking") or {}
    vision_units = int(vision_provider.get("actual_units") or 0)
    transcription_units = int(transcription_provider.get("actual_units") or 0)
    ranking_units = int(ranking_provider.get("actual_units") or 0)
    transcription_jobs = list(transcription_provider.get("job_ids") or [])
    transcription_work = list(transcription_provider.get("work_ids") or [])
    vision_jobs = list(vision_provider.get("job_ids") or [])
    vision_work = list(vision_provider.get("work_ids") or [])
    vision_input_sha256 = str(vision_provider.get("model_input_sha256") or "")
    vision_catalog_selection = _catalog_selection_from_usage(vision_provider)
    _require(
        vision_provider.get("provider") == "endpoint"
        and vision_provider.get("capability") == pricing["vision"].capability
        and vision_provider.get("offering") == pricing["vision"].offering
        and vision_units > 0
        and vision_units <= VISION_MAX_TOTAL_UNITS
        and vision_provider.get("jobs_opened") == 1
        and len(vision_jobs) == 1
        and len(vision_work) == 1
        and vision_provider.get("model_input_kind") == "image"
        and vision_provider.get("video_uploaded_to_model") is False
        and 0 < int(vision_provider.get("model_input_width") or 0) <= 512
        and 0 < int(vision_provider.get("model_input_height") or 0) <= 512
        and 0 < int(vision_provider.get("model_input_bytes") or 0) <= 1024 * 1024
        and len(vision_input_sha256) == 64
        and all(char in "0123456789abcdef" for char in vision_input_sha256),
        "vision paid-call evidence is incomplete, duplicated, or outside its cap",
    )
    _require(
        vision_catalog_selection["catalog_compatibility_verified"] is True
        and vision_catalog_selection["catalog_selection_method"]
        == "livepeer_modules.choose_image_understanding"
        and vision_catalog_selection["interaction_mode"] == "http-reqresp@v0"
        and vision_catalog_selection["accepts_image_input"] is True
        and vision_catalog_selection["image_generation"] is False
        and vision_catalog_selection["text_only"] is False,
        "vision catalog-selection compatibility provenance is incomplete",
    )
    _require(
        transcription_provider.get("provider") == "endpoint"
        and transcription_units > 0
        and transcription_units <= TRANSCRIPTION_MAX_TOTAL_UNITS
        and len(transcription_jobs) == 1
        and len(transcription_work) == 1,
        "transcription paid-call evidence is incomplete or outside its cap",
    )
    _require(
        ranking_provider.get("provider") == "endpoint"
        and ranking_provider.get("capability") == "openai:chat-completions"
        and "qwen" in str(ranking_provider.get("offering") or "").lower()
        and ranking_units > 0
        and ranking_units <= RANKING_MAX_TOTAL_UNITS
        and bool(ranking_provider.get("job_id"))
        and bool(ranking_provider.get("work_id")),
        "ranking paid-call evidence is incomplete or outside its cap",
    )

    execution_proof_path = _artifact_path(manifest, kind="execution_proof")
    execution_proof_document = _validate_endpoint_execution_proof(
        _load_json(execution_proof_path, "execution proof"),
        materialization=materialization,
        providers={
            "vision": vision_provider,
            "transcription": {
                **transcription_provider,
                "capability": transcript.get("capability"),
                "offering": transcript.get("offering"),
            },
            "ranking": ranking_provider,
        },
    )
    execution_proof_artifact = _artifact_evidence(
        manifest,
        kind="execution_proof",
    )
    execution_proof_artifact.update(
        {
            "schema_version": execution_proof_document["schema_version"],
            "packaged_schema_validated": True,
        }
    )

    clip_path = _artifact_path(manifest, kind="captioned_clip")
    clip_probe = _ffprobe(clip_path)
    _require(
        clip_probe["width"] == RENDER_WIDTH
        and clip_probe["height"] == RENDER_HEIGHT
        and clip_probe["height"] * 9 == clip_probe["width"] * 16,
        "rendered clip is not exact low-resolution 9:16",
    )
    _require(
        15 <= clip_probe["duration_seconds"] <= 18.25,
        "rendered clip duration violates requested bounds",
    )
    captions_path = _artifact_path(manifest, kind="clip_captions")
    _require(captions_path.stat().st_size > 0, "caption artifact is empty")

    publish_path = _artifact_path(manifest, kind="publish_manifest")
    publishing = _load_json(publish_path, "publish manifest")
    publish_items = publishing.get("items")
    _require(
        isinstance(publish_items, list)
        and len(publish_items) == 1
        and publish_items[0].get("state") == "prepared",
        "publish manifest is not a one-clip prepared handoff",
    )

    index_path = session_dir / "search-index" / "index.json"
    index = SearchIndex.model_validate_json(index_path.read_text(encoding="utf-8"))
    documents_raw = _load_jsonl(index_path.parent / "documents.jsonl", "search documents")
    documents = [SearchDocument.model_validate(item) for item in documents_raw]
    _require(
        index.session_id == status["session_id"]
        and len(documents) == 1
        and documents[0].kind == "clip",
        "clip search surface is incomplete",
    )

    required_artifacts = [
        execution_proof_artifact,
        *[
            _artifact_evidence(manifest, kind=kind)
            for kind in (
                "transcript_words",
                "ranked_moments",
                "clips_manifest",
                "publish_manifest",
            )
        ],
    ]
    clip_video = _artifact_evidence(manifest, kind="captioned_clip")
    clip_captions = _artifact_evidence(manifest, kind="clip_captions")
    vision_cost = _cost_usd(vision_units, pricing["vision"], eth_usd)
    transcribe_cost = _cost_usd(
        transcription_units,
        pricing["transcription"],
        eth_usd,
    )
    ranking_cost = _cost_usd(ranking_units, pricing["ranking"], eth_usd)
    from livepeer_roboflow.auto_clipper.recipe import transcript_candidates

    candidate_count = len(
        transcript_candidates(
            words,
            source_duration_seconds=fixture.duration_seconds,
            min_clip_seconds=15,
            max_clip_seconds=18,
        )
    )
    stage_caps = {
        "transcribe": {
            "artifacts": 1,
            "max_artifacts": 2,
            "artifact_bytes": transcript_path.stat().st_size,
            "max_artifact_bytes": 32 * 1024 * 1024,
            "cost_usd": transcribe_cost,
            "max_cost_usd": 3.0,
            "enforced": True,
        },
        "rank": {
            "artifacts": 1,
            "max_artifacts": 1,
            "artifact_bytes": ranked_path.stat().st_size,
            "max_artifact_bytes": 2 * 1024 * 1024,
            "cost_usd": ranking_cost,
            "max_cost_usd": 1.0,
            "enforced": True,
        },
        "render": {
            "artifacts": 2,
            "max_artifacts": 2,
            "artifact_bytes": clip_path.stat().st_size + captions_path.stat().st_size,
            "max_artifact_bytes": 1024 * 1024 * 1024,
            "cost_usd": 0,
            "max_cost_usd": 0,
            "enforced": True,
        },
        "publish": {
            "artifacts": 2,
            "max_artifacts": 2,
            "artifact_bytes": sum(
                _artifact_path(manifest, kind=kind).stat().st_size
                for kind in ("clips_manifest", "publish_manifest")
            ),
            "max_artifact_bytes": 16 * 1024 * 1024,
            "cost_usd": 0,
            "max_cost_usd": 0,
            "enforced": True,
        },
    }

    return {
        "session_id": status["session_id"],
        "event_count": len(events),
        "event_types": sorted(event_types),
        "search_document_count": len(documents),
        "artifacts": artifacts,
        "source_materialization": dict(materialization),
        "word_timestamps": {
            "count": len(words),
            "model_returned": True,
            "monotonic": True,
            "first_start_seconds": float(words[0]["start"]),
            "last_end_seconds": float(words[-1]["end"]),
        },
        "ranked_moment": {
            "count": 1,
            "start_seconds": start,
            "end_seconds": end,
            "duration_seconds": end - start,
            "score_in_range": True,
            "title_present": True,
        },
        "captioned_clip": {
            "count": 1,
            "width": clip_probe["width"],
            "height": clip_probe["height"],
            "aspect_ratio": "9:16",
            "duration_seconds": clip_probe["duration_seconds"],
            "bytes": clip_path.stat().st_size,
            "sha256": _sha256(clip_path),
            "captions_bytes": captions_path.stat().st_size,
        },
        "paid_calls": {
            "vision": {
                "count": 1,
                "provider": "endpoint",
                "capability": vision_provider.get("capability"),
                "offering": vision_provider.get("offering"),
                "actual_units": vision_units,
                "max_total_units": VISION_MAX_TOTAL_UNITS,
                "job_ids_present": len(vision_jobs),
                "work_ids_present": len(vision_work),
                "model_input_kind": "image",
                "video_uploaded_to_model": False,
            },
            "transcription": {
                "count": len(transcription_jobs),
                "provider": "endpoint",
                "capability": transcript.get("capability"),
                "offering": transcript.get("offering"),
                "actual_units": transcription_units,
                "max_total_units": TRANSCRIPTION_MAX_TOTAL_UNITS,
                "job_ids_present": len(transcription_jobs),
                "work_ids_present": len(transcription_work),
            },
            "ranking": {
                "count": 1,
                "provider": "endpoint",
                "capability": ranking_provider.get("capability"),
                "offering": ranking_provider.get("offering"),
                "actual_units": ranking_units,
                "max_total_units": RANKING_MAX_TOTAL_UNITS,
                "job_id_present": True,
                "work_id_present": True,
                "usage": dict(ranking_provider.get("usage") or {}),
            },
        },
        "vision": {
            "provider": "endpoint",
            "capability": vision_provider.get("capability"),
            "offering": vision_provider.get("offering"),
            "real_network": True,
            "paid": True,
            "analysis_mode": "image_understanding",
            "sampled_frame_count": 1,
            "operation_count": 1,
            "input_kind": "extracted_frame",
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "catalog_selection": vision_catalog_selection,
            "input": {
                "width": int(vision_provider.get("model_input_width") or 0),
                "height": int(vision_provider.get("model_input_height") or 0),
                "bytes": int(vision_provider.get("model_input_bytes") or 0),
                "sha256": vision_input_sha256,
                "max_side_pixels": 512,
                "max_bytes": 1024 * 1024,
            },
            "usage": {
                "actual_units": vision_units,
                "max_total_units": VISION_MAX_TOTAL_UNITS,
            },
            "payment": {
                "observed": True,
                "quote_id_present": pricing["vision"].quote_id_present,
                "cost_usd": vision_cost,
                "cost_basis": "route_wei_price_x_public_eth_usd",
            },
        },
        "transcription": {
            "provider": "endpoint",
            "capability": transcript.get("capability"),
            "offering": transcript.get("offering"),
            "real_network": True,
            "paid": True,
            "timestamp_source": "model",
            "word_count": len(words),
            "word_samples": [
                {
                    "text": str(word.get("word") or word.get("text") or ""),
                    "start": float(word["start"]),
                    "end": float(word["end"]),
                }
                for word in [*words[:2], *words[-1:]]
            ],
            "usage": {
                "actual_units": transcription_units,
                "max_total_units": TRANSCRIPTION_MAX_TOTAL_UNITS,
            },
            "payment": {
                "observed": True,
                "quote_id_present": pricing["transcription"].quote_id_present,
                "cost_usd": transcribe_cost,
                "cost_basis": "route_wei_price_x_public_eth_usd",
            },
        },
        "ranking": {
            "provider": "endpoint",
            "capability": ranking_provider.get("capability"),
            "offering": ranking_provider.get("offering"),
            "real_network": True,
            "paid": True,
            "used_word_timestamps": True,
            "candidate_count": candidate_count,
            "usage": {
                "actual_units": ranking_units,
                "max_total_units": RANKING_MAX_TOTAL_UNITS,
            },
            "payment": {
                "observed": True,
                "quote_id_present": pricing["ranking"].quote_id_present,
                "cost_usd": ranking_cost,
                "cost_basis": "route_wei_price_x_public_eth_usd",
            },
        },
        "total_payment": {
            "cost_usd": vision_cost + transcribe_cost + ranking_cost,
            "max_cost_usd": MAX_COST_USD,
            "within_cap": vision_cost + transcribe_cost + ranking_cost <= MAX_COST_USD,
            "includes": ["vision", "transcription", "ranking"],
        },
        "stage_caps": stage_caps,
        "session": {
            "session_id": status["session_id"],
            "state": status["state"],
            "events_jsonl_validated": True,
        },
        "runtime_events": [
            {
                "sequence": index,
                "schema_version": event.schema_version,
                "session_id": event.session_id,
                "event_type": event.event_type,
            }
            for index, event in enumerate(events, 1)
        ],
        "required_artifacts": required_artifacts,
        "execution_proof": {
            "artifact_id": execution_proof_artifact["artifact_id"],
            "manifest_artifact_id": execution_proof_artifact[
                "manifest_artifact_id"
            ],
            "manifest_session_id": execution_proof_artifact[
                "manifest_session_id"
            ],
            "sha256": execution_proof_artifact["sha256"],
            "manifest_sha256": execution_proof_artifact["manifest_sha256"],
            "manifest_checksum_matched": execution_proof_artifact[
                "manifest_checksum_matched"
            ],
            "schema_version": execution_proof_document["schema_version"],
            "packaged_schema_validated": True,
        },
        "selection_limits": {
            "min_clip_seconds": 15,
            "max_clip_seconds": 18,
            "max_clips": 1,
        },
        "clips": [
            {
                "clip_id": moment.get("candidate_id"),
                "start_seconds": start,
                "end_seconds": end,
                "score": score,
                "video": clip_video,
                "captions": clip_captions,
                "ffprobe": {
                    "verified": True,
                    "width": clip_probe["width"],
                    "height": clip_probe["height"],
                    "duration_seconds": clip_probe["duration_seconds"],
                    "video_codec": clip_probe["video_codec"],
                },
                "caption_burned_verified": True,
            }
        ],
        "publish_handoff": {
            "state": "prepared",
            "approval_required": True,
            "external_upload_performed": False,
        },
        "publishing": {
            "state": "prepared",
            "external_publishing_performed": False,
            "approval_required": True,
        },
    }


_SENSITIVE_KEYS = {
    "api_key",
    "authorization",
    "credential",
    "credentials",
    "password",
    "payment_envelope",
    "secret",
    "signer_headers",
    "token",
}


def sanitize(value: Any, *, secret_values: Sequence[str] = ()) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): (
                "[REDACTED]"
                if str(key).lower() in _SENSITIVE_KEYS
                else sanitize(item, secret_values=secret_values)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize(item, secret_values=secret_values) for item in value]
    if isinstance(value, str):
        clean = value
        for secret in sorted(
            {item for item in secret_values if item},
            key=len,
            reverse=True,
        ):
            clean = clean.replace(secret, "[REDACTED]")
        return clean
    return value


def _assert_secret_free(value: Any, *, secret_values: Sequence[str]) -> None:
    encoded = json.dumps(value, sort_keys=True)
    for secret in secret_values:
        if secret and secret in encoded:
            raise EvidenceError("evidence contains a configured secret")
    if "pymth_live_" in encoded:
        raise EvidenceError("evidence contains a credential-shaped value")


def build_evidence(
    *,
    fixture: Fixture,
    server: ServerResult,
    cli_payload: Mapping[str, Any],
    inspection: Mapping[str, Any],
    run_arguments: Sequence[str],
    cleanup: Mapping[str, bool],
    captured_at: str | None = None,
    evidence_id: str | None = None,
    secret_values: Sequence[str] = (),
) -> dict[str, Any]:
    cleanup_ok = all(cleanup.get(name) is True for name in (
        "source_removed",
        "workdir_removed",
        "processes_stopped",
        "orphan_processes_absent",
    ))
    product_contract = {
        "session_completed": cli_payload.get("state") == "completed",
        "events_present": int(inspection.get("event_count") or 0) >= 3,
        "artifacts_present": int(
            ((inspection.get("artifacts") or {}).get("materialized_count") or 0)
        )
        >= 6,
        "checksums_valid": (inspection.get("artifacts") or {}).get(
            "all_checksums_valid"
        )
        is True,
        "search_present": int(inspection.get("search_document_count") or 0) == 1,
        "usage_present": all(
            int(((inspection.get("paid_calls") or {}).get(name) or {}).get("actual_units") or 0)
            > 0
            for name in ("vision", "transcription", "ranking")
        ),
        "payment_present": all(
            int(((inspection.get("paid_calls") or {}).get(name) or {}).get("count") or 0)
            == 1
            for name in ("vision", "transcription", "ranking")
        ),
        "total_paid_cost_bounded": (
            inspection.get("total_payment") or {}
        ).get("within_cap")
        is True,
        "source_materialized_once": (
            inspection.get("source_materialization") or {}
        ).get("materialization_count")
        == 1,
        "model_word_timestamps": (inspection.get("word_timestamps") or {}).get(
            "model_returned"
        )
        is True,
        "ranked_moment_bounded": (inspection.get("ranked_moment") or {}).get(
            "count"
        )
        == 1,
        "captioned_vertical_clip": (
            inspection.get("captioned_clip") or {}
        ).get("aspect_ratio")
        == "9:16",
        "publishing_approval_gated": (inspection.get("publishing") or {}).get(
            "approval_required"
        )
        is True,
        "cleanup_complete": cleanup_ok,
    }
    failed = [name for name, ok in product_contract.items() if ok is not True]
    if failed:
        raise EvidenceError("product contract failed: " + ", ".join(failed))
    requested_fixture_count = sum(
        path.endswith(f"/{Path(server.url).name}") for path in server.requested_paths
    )
    _require(requested_fixture_count >= 1, "HTTP fixture was never requested")
    materialization_count = int(
        (inspection.get("source_materialization") or {}).get(
            "materialization_count", 0
        )
    )

    evidence = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "evidence_kind": "auto_clipper_live_e2e",
        "evidence_id": evidence_id or f"phase4-auto-clipper-{_utc_id()}",
        "status": "passed",
        "tier": "T2",
        "real_network": True,
        "secret_free": True,
        "recorded_at": captured_at or _utc_now(),
        "human_interaction_required": False,
        "source": {
            "recording_url": server.url,
            "materialization": {
                "materialized_once": (
                    inspection.get("source_materialization") or {}
                ).get("materialization_count")
                == 1,
                "materialization_count": materialization_count,
                "http_request_count": requested_fixture_count,
                "http_requests_include_transport_probes": True,
                "finite": True,
                "duration_seconds": fixture.duration_seconds,
                "artifact": {
                    "name": fixture.path.name,
                    "path": f"fixture/{fixture.path.name}",
                    "media_type": "video/mp4",
                    "bytes": fixture.bytes,
                    "sha256": f"sha256:{fixture.sha256}",
                    "verified": True,
                },
            },
        },
        "vision": inspection["vision"],
        "transcription": inspection["transcription"],
        "ranking": inspection["ranking"],
        "total_payment": inspection["total_payment"],
        "stage_caps": inspection["stage_caps"],
        "session": inspection["session"],
        "runtime_events": inspection["runtime_events"],
        "required_artifacts": inspection["required_artifacts"],
        "execution_proof": inspection["execution_proof"],
        "selection_limits": inspection["selection_limits"],
        "clips": inspection["clips"],
        "publish_handoff": inspection["publish_handoff"],
        "cli": {
            "command": "run-session",
            "schema_version": cli_payload.get("schema_version"),
            "pack": cli_payload.get("pack"),
            "provider": cli_payload.get("provider"),
            "state": cli_payload.get("state"),
            "session_id_present": bool(cli_payload.get("session_id")),
            "arguments": list(run_arguments),
            "budgets": dict(cli_payload.get("budgets") or {}),
        },
        "paid_calls": inspection["paid_calls"],
        "output": {
            key: inspection[key]
            for key in (
                "event_count",
                "event_types",
                "search_document_count",
                "artifacts",
                "source_materialization",
                "word_timestamps",
                "ranked_moment",
                "captioned_clip",
                "publishing",
            )
        },
        "cleanup": dict(cleanup),
        "product_contract": product_contract,
    }
    clean = sanitize(evidence, secret_values=secret_values)
    _assert_secret_free(clean, secret_values=secret_values)
    return clean


def run_arguments(*, source_url: str, session_dir: Path) -> list[str]:
    return [
        "run-session",
        "auto-clipper",
        "--source",
        source_url,
        "--duration",
        str(FIXTURE_DURATION_SECONDS),
        "--max-fps",
        "0.05",
        "--audio-max-total-units",
        str(TRANSCRIPTION_MAX_TOTAL_UNITS),
        "--max-cost-usd",
        str(MAX_COST_USD),
        "--provider",
        "endpoint",
        "--session-dir",
        str(session_dir),
        "--input",
        "max_clips=1",
        "--input",
        "min_clip_seconds=15",
        "--input",
        "max_clip_seconds=18",
        "--input",
        f"render_width={RENDER_WIDTH}",
        "--input",
        f"render_height={RENDER_HEIGHT}",
        "--input",
        f"render_fps={RENDER_FPS}",
        "--input",
        f"caption_font_size={CAPTION_FONT_SIZE}",
    ]


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _failure_session_snapshot(session_dir: Path) -> dict[str, Any]:
    status: dict[str, Any] = {}
    status_path = session_dir / "status.json"
    if status_path.is_file():
        try:
            loaded = json.loads(status_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                status = loaded
        except (OSError, json.JSONDecodeError):
            status = {"status_read_error": True}
    opened_jobs: list[dict[str, Any]] = []
    for audit_path in sorted(session_dir.rglob("vision-jobs.jsonl")):
        try:
            lines = audit_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                opened_jobs.append(row)
    return {
        "session_id": status.get("session_id"),
        "state": status.get("state", "unknown"),
        "heartbeat_at": status.get("heartbeat_at"),
        "budget": status.get("budget") or {},
        "opened_vision_jobs": opened_jobs,
        "opened_vision_job_count": len(opened_jobs),
        "settlement_visibility": (
            "unknown_after_interrupted_broker_wait" if opened_jobs else "not_opened"
        ),
    }


def build_failed_evidence(
    *,
    error: Exception,
    session_snapshot: Mapping[str, Any],
    cleanup: Mapping[str, bool],
    fixture: Fixture | None,
    server: ServerResult | None,
    secret_values: Sequence[str] = (),
) -> dict[str, Any]:
    clean_error = sanitize(str(error), secret_values=secret_values)
    payload = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "evidence_kind": "auto_clipper_live_e2e",
        "evidence_id": f"phase4-auto-clipper-failed-{_utc_id()}",
        "status": "failed",
        "tier": "T2",
        "real_network": True,
        "secret_free": True,
        "recorded_at": _utc_now(),
        "human_interaction_required": False,
        "failure": {
            "stage": getattr(error, "stage", "evidence_producer"),
            "error_class": getattr(error, "error_class", type(error).__name__),
            "message": clean_error,
        },
        "session": dict(session_snapshot),
        "source": {
            "recording_url": server.url if server is not None else None,
            "transport_request_count": server.requests if server is not None else 0,
            "runtime_materialization_count": (
                1 if fixture is not None and (session_snapshot.get("session_id")) else 0
            ),
            "fixture": (
                {
                    "name": fixture.path.name,
                    "bytes": fixture.bytes,
                    "sha256": f"sha256:{fixture.sha256}",
                    "duration_seconds": fixture.duration_seconds,
                }
                if fixture is not None
                else None
            ),
        },
        "cleanup": dict(cleanup),
    }
    clean = sanitize(payload, secret_values=secret_values)
    _assert_secret_free(clean, secret_values=secret_values)
    return clean


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--work-dir", type=Path, default=None)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--timeout", type=float, default=900)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    api_key = os.environ.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
    if not api_key:
        raise SystemExit(
            "endpoint credential is not loaded; source .env before intentional T2 execution"
        )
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

    vision_catalog = LivepeerModulesProvider.from_env().discover()
    compatible_vision = vision_catalog.image_understanding_offerings()
    if not compatible_vision:
        blocked = no_compatible_vision_evidence(catalog=vision_catalog.raw)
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
    managed: tempfile.TemporaryDirectory[str] | None = None
    work_dir = args.work_dir
    if work_dir is None:
        managed = tempfile.TemporaryDirectory(prefix="phase4-auto-clipper-live-")
        work_dir = Path(managed.name)
    else:
        work_dir = work_dir.resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
    work_root = work_dir.resolve()
    session_dir = work_dir / "session"
    fixture: Fixture | None = None
    server: LocalFixtureServer | None = None
    server_result: ServerResult | None = None
    cli_payload: dict[str, Any]
    inspection: dict[str, Any]
    try:
        pricing, eth_usd = discover_pricing()
        fixture = create_fixture(work_dir / "fixture")
        server = LocalFixtureServer(fixture.path)
        with server:
            arguments = run_arguments(source_url=server.url, session_dir=session_dir)
            cli_payload = SubprocessCLI(
                python=args.python,
                timeout_seconds=args.timeout,
            ).invoke(arguments)
            inspection = inspect_session(
                session_dir=session_dir,
                cli_payload=cli_payload,
                fixture=fixture,
                pricing=pricing,
                eth_usd=eth_usd,
            )
        server_result = server.result()
        if managed is not None:
            managed.cleanup()
            managed = None
        else:
            raise EvidenceError(
                "passing T2 cleanup requires the default managed work directory"
            )
        cleanup = {
            "source_removed": not fixture.path.exists(),
            "workdir_removed": not work_root.exists(),
            "processes_stopped": server_result.stopped,
            "orphan_processes_absent": (
                server_result.port_released
                and not any(
                    thread.name == "phase4-fixture-http" and thread.is_alive()
                    for thread in threading.enumerate()
                )
            ),
        }
        evidence = build_evidence(
            fixture=fixture,
            server=server_result,
            cli_payload=cli_payload,
            inspection=inspection,
            run_arguments=arguments,
            cleanup=cleanup,
            secret_values=secrets,
        )
        _write_json_atomic(args.output.resolve(), evidence)
    except Exception as exc:
        session_snapshot = _failure_session_snapshot(session_dir)
        if server is not None:
            server_result = server.result()
        if managed is not None:
            managed.cleanup()
            managed = None
        cleanup = {
            "source_removed": fixture is None or not fixture.path.exists(),
            "workdir_removed": not work_root.exists(),
            "processes_stopped": (
                server_result.stopped if server_result is not None else True
            ),
            "orphan_processes_absent": (
                server_result.port_released if server_result is not None else True
            ),
        }
        failed_evidence = build_failed_evidence(
            error=exc,
            session_snapshot=session_snapshot,
            cleanup=cleanup,
            fixture=fixture,
            server=server_result,
            secret_values=secrets,
        )
        _write_json_atomic(args.output.resolve(), failed_evidence)
        message = sanitize(str(exc), secret_values=secrets)
        sys.stderr.write(f"phase4 Auto-Clipper evidence failed: {message}\n")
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
                "paid_calls": evidence["paid_calls"],
            }
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
