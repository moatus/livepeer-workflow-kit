#!/usr/bin/env python3
"""Produce deterministic, secret-free Phase 2 local ingest evidence.

This producer deliberately does not download MediaMTX or call any remote
inference service.  It exercises the product's managed MediaMTX adapter and
single-upstream ffmpeg fanout against a synthetic AV source with two known
audio/video markers.
"""

from __future__ import annotations

import argparse
import hashlib
import http.server
import json
import math
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import URLError
from urllib.parse import quote, urlparse, urlunparse
from urllib.request import urlopen

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from livepeer_roboflow.ingest import (
    BrowserAdapter,
    CommandAdapter,
    DeviceAdapter,
    FileAdapter,
    FfmpegFanoutAdapter,
    HlsAdapter,
    HttpAdapter,
    MediaMtxAdapter,
    MicrophoneAdapter,
    ObsAdapter,
    RtmpPullAdapter,
    RtspAdapter,
    ScreenAdapter,
    SourceContext,
    TemplateValidationError,
    load_template_adapter,
    validate_template_definition,
)
from livepeer_roboflow.session_runtime.timebase import MediaTimebase, SharedAVTimebase


DEFAULT_EVIDENCE_DIR = REPO_ROOT / "gates" / "phase-2" / "evidence"
SCHEMA = "livepeer.phase2_evidence.v1"
EXPECTED_MARKERS_SECONDS = (1.0, 3.0)
FIXTURE_DURATION_SECONDS = 5.0
DRIFT_THRESHOLD_MS = 100.0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(
    argv: list[str],
    *,
    timeout: float = 30,
    check: bool = True,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        argv,
        cwd=cwd or REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and completed.returncode != 0:
        detail = (completed.stderr or completed.stdout)[-2000:]
        raise RuntimeError(f"{argv[0]} exited {completed.returncode}: {detail}")
    return completed


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _base(kind: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA,
        "evidence_kind": kind,
        "evidence_id": f"phase2-local-{kind}-v1",
        "status": "failed",
        "secret_free": True,
    }


def _capture_metadata() -> dict[str, Any]:
    producer_path = Path(__file__).resolve()
    return {
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
            "+00:00", "Z"
        ),
        "producer": {
            "path": producer_path.relative_to(REPO_ROOT).as_posix(),
            "sha256": _sha256(producer_path),
            "dependencies": {
                "livepeer_roboflow/ingest/pts.py": _sha256(
                    REPO_ROOT / "livepeer_roboflow" / "ingest" / "pts.py"
                ),
            },
        },
    }


def _fixture(ffmpeg: str, target: Path) -> dict[str, Any]:
    marker_expression = "+".join(
        f"between(t,{marker:.3f},{marker + 0.120:.3f})"
        for marker in EXPECTED_MARKERS_SECONDS
    )
    video = (
        f"color=c=black:s=320x180:r=30:d={FIXTURE_DURATION_SECONDS},"
        "drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:"
        f"enable='{marker_expression}'"
    )
    escaped = marker_expression.replace(",", r"\,")
    audio = (
        "aevalsrc="
        f"if({escaped}\\,0.8*sin(2*PI*1000*t)\\,0)"
        f":s=16000:d={FIXTURE_DURATION_SECONDS}"
    )
    _run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            video,
            "-f",
            "lavfi",
            "-i",
            audio,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-tune",
            "zerolatency",
            "-pix_fmt",
            "yuv420p",
            "-g",
            "30",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-shortest",
            str(target),
        ]
    )
    probe = json.loads(
        _run(
            [
                shutil.which("ffprobe") or "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,duration",
                "-of",
                "json",
                str(target),
            ]
        ).stdout
    )
    kinds = {stream.get("codec_type") for stream in probe.get("streams", [])}
    if not {"video", "audio"}.issubset(kinds):
        raise RuntimeError(f"fixture streams are incomplete: {sorted(kinds)}")
    return {
        "sha256": _sha256(target),
        "has_video": True,
        "has_audio": True,
        "duration_seconds": FIXTURE_DURATION_SECONDS,
        "known_markers_seconds": list(EXPECTED_MARKERS_SECONDS),
    }


def _release_checksum(binary: Path) -> dict[str, Any]:
    """Verify the adjacent release archive and that it contains this binary."""

    directory = binary.parent
    archives = sorted(directory.glob("mediamtx_v*_linux_*.tar.gz"))
    checksum_files = tuple(
        path
        for path in (
            directory / "selected.sha256",
            directory / "checksums.sha256",
        )
        if path.is_file()
    )
    if not archives or not checksum_files:
        raise RuntimeError(
            "MediaMTX release archive/checksum is absent beside the binary; "
            "provide a separately verified distribution directory"
        )
    archive = archives[0]
    expected: str | None = None
    checksum_source: Path | None = None
    for source in checksum_files:
        for line in source.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[-1].lstrip("*") == archive.name:
                expected = parts[0].lower()
                checksum_source = source
                break
        if expected:
            break
    actual_archive = _sha256(archive)
    if expected is None or expected != actual_archive:
        raise RuntimeError(
            f"MediaMTX release archive checksum mismatch for {archive.name}"
        )
    with tarfile.open(archive, "r:gz") as bundle:
        members = [
            member
            for member in bundle.getmembers()
            if member.isfile() and Path(member.name).name == "mediamtx"
        ]
        if len(members) != 1:
            raise RuntimeError("MediaMTX release archive has no unique mediamtx binary")
        stream = bundle.extractfile(members[0])
        if stream is None:
            raise RuntimeError("could not read MediaMTX binary from release archive")
        archived_binary_sha256 = hashlib.sha256(stream.read()).hexdigest()
    active_binary_sha256 = _sha256(binary)
    if archived_binary_sha256 != active_binary_sha256:
        raise RuntimeError("active MediaMTX binary differs from the verified archive")
    return {
        "checksum_verified": True,
        "release_archive": archive.name,
        "release_archive_sha256": actual_archive,
        "checksum_source": checksum_source.name if checksum_source else None,
        "binary_sha256": active_binary_sha256,
    }


def _version(binary: Path) -> str:
    completed = _run([str(binary), "--version"])
    text = (completed.stdout + completed.stderr).strip()
    for token in text.split():
        if token.startswith("v") and token[1:2].isdigit():
            return token
    raise RuntimeError(f"could not parse MediaMTX version from {text!r}")


def _get_json(url: str, timeout: float = 0.5) -> dict[str, Any]:
    with urlopen(url, timeout=timeout) as response:
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"{url} did not return a JSON object")
    return value


def _wait_for(
    operation: Callable[[], Any],
    predicate: Callable[[Any], bool],
    *,
    timeout: float,
    description: str,
) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        try:
            last = operation()
            if predicate(last):
                return last
        except (OSError, URLError, json.JSONDecodeError):
            pass
        time.sleep(0.05)
    raise RuntimeError(f"timed out waiting for {description}; last observation={last!r}")


def _path_names(payload: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for key in ("items", "paths"):
        value = payload.get(key)
        if isinstance(value, list):
            for row in value:
                if isinstance(row, dict) and isinstance(row.get("name"), str):
                    names.add(row["name"])
        elif isinstance(value, dict):
            names.update(str(item) for item in value)
    return names


def _tcp_client_uri(listener_uri: str) -> str:
    parsed = urlparse(listener_uri)
    query = "&".join(
        item for item in parsed.query.split("&") if item and item != "listen=1"
    )
    return urlunparse(parsed._replace(query=query))


def _read_stream(stream: Any, target: Path) -> None:
    with target.open("wb") as output:
        while True:
            chunk = stream.read(64 * 1024)
            if not chunk:
                return
            output.write(chunk)


def _start_video_consumer(
    ffmpeg: str,
    source: str,
    target: Path,
    *,
    timeout: float,
) -> tuple[subprocess.Popen[str], list[subprocess.Popen[str]]]:
    """Connect after ffmpeg has opened its dynamically allocated TCP listener."""

    deadline = time.monotonic() + timeout
    attempts: list[subprocess.Popen[str]] = []
    last_error = ""
    while time.monotonic() < deadline:
        process = subprocess.Popen(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-nostdin",
                "-y",
                "-i",
                source,
                "-map",
                "0:v:0",
                "-an",
                "-c",
                "copy",
                str(target),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        attempts.append(process)
        time.sleep(0.1)
        if process.poll() is None:
            return process, attempts
        last_error = process.stderr.read() if process.stderr else ""
        time.sleep(0.05)
    raise RuntimeError(
        "could not connect to product video branch before timeout: "
        + last_error[-1000:]
    )


def _marker_regions(values: Iterable[tuple[int, float]], threshold: float) -> list[int]:
    starts: list[int] = []
    active = False
    for position, value in values:
        above = value >= threshold
        if above and not active:
            starts.append(position)
        active = above
    return starts


def _video_markers(ffmpeg: str, capture: Path) -> tuple[int, list[int]]:
    """Locate marker frame indices without using decoded-container timestamps."""

    completed = _run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(capture),
            "-an",
            "-vf",
            "signalstats,metadata=print:file=-:key=lavfi.signalstats.YAVG",
            "-f",
            "null",
            "-",
        ]
    )
    rows: list[tuple[int, float]] = []
    frame_index: int | None = None
    for line in completed.stdout.splitlines():
        if line.startswith("frame:"):
            frame_index = int(line.split()[0].split(":", 1)[1])
        elif "lavfi.signalstats.YAVG=" in line and frame_index is not None:
            rows.append((frame_index, float(line.rsplit("=", 1)[1])))
    if not rows:
        raise RuntimeError("decoded video branch emitted no signal statistics")
    return len(rows), _marker_regions(rows, threshold=180.0)


def _audio_markers(pcm: Path, *, sample_rate: int = 16_000) -> tuple[int, list[int]]:
    """Locate marker sample offsets without treating PCM byte zero as media time."""

    raw = pcm.read_bytes()
    if len(raw) % 2:
        raw = raw[:-1]
    samples = [
        int.from_bytes(raw[offset : offset + 2], "little", signed=True)
        for offset in range(0, len(raw), 2)
    ]
    window = sample_rate // 100  # 10 ms
    rows: list[tuple[int, float]] = []
    for offset in range(0, len(samples) - window + 1, window):
        chunk = samples[offset : offset + window]
        rms = math.sqrt(sum(value * value for value in chunk) / len(chunk))
        rows.append((offset, rms))
    return len(samples), _marker_regions(rows, threshold=2500.0)


def _process_stopped(process: subprocess.Popen[Any] | None) -> bool:
    return process is None or process.poll() is not None


def _exercise_adapter(
    source_type: str,
    tier: int,
    adapter: Any,
    uri: str,
    context: SourceContext,
) -> tuple[dict[str, Any], subprocess.Popen[Any] | None]:
    process: subprocess.Popen[Any] | None = None
    matched = bool(adapter.matches(uri))
    requirements = adapter.requirements()
    requirements_checked = hasattr(requirements, "as_dict")
    preflight = adapter.preflight(uri, context)
    plan = None
    started = False
    stopped = False
    cleanup = False
    error: str | None = None
    try:
        if not preflight.ok:
            raise RuntimeError(preflight.error or "preflight failed")
        plan = adapter.start(uri, context)
        process = getattr(adapter, "_process", None)
        started = True
    except Exception as exc:  # retained as explicit failed evidence
        error = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            adapter.stop()
            stopped = True
            cleanup = _process_stopped(process)
        except Exception as exc:
            error = error or f"{type(exc).__name__}: {exc}"
    return (
        {
            "source_type": source_type,
            "tier": tier,
            "adapter_id": getattr(adapter, "adapter_id", None),
            "matched": matched,
            "requirements_checked": requirements_checked,
            "resolved": plan is not None,
            "preflight_passed": bool(preflight.ok),
            "start_observed": started,
            "stop_observed": stopped,
            "cleanup_observed": cleanup,
            "plan_has_timebase": bool(plan and plan.timebase),
            "error": error,
        },
        process,
    )


def _yaml_adversarial(workdir: Path, context: SourceContext) -> dict[str, Any]:
    template = workdir / "safe-adapter.yaml"
    template.write_text(
        "id: phase2-safe\n"
        "tier: 2\n"
        "schemes: [phase2]\n"
        "command: [ffmpeg, -version]\n"
        "video_uri: '{output_dir}/video.ts'\n",
        encoding="utf-8",
    )
    spawn: dict[str, Any] = {}

    def recording_factory(argv: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
        spawn["shell"] = kwargs.get("shell")
        return subprocess.Popen(argv, **kwargs)

    adapter = load_template_adapter(template, process_factory=recording_factory)
    valid_accepted = False
    try:
        plan = adapter.start("phase2://fixture", context)
        valid_accepted = plan.adapter_id == "phase2-safe"
    finally:
        adapter.stop()

    cases: dict[str, dict[str, Any]] = {
        "path_traversal": {
            "id": "bad",
            "tier": 2,
            "schemes": ["bad"],
            "command": ["ffmpeg", "-version"],
            "video_uri": "../escape.ts",
        },
        "shell_string": {
            "id": "bad",
            "tier": 2,
            "schemes": ["bad"],
            "command": "ffmpeg -version",
        },
        "metacharacters": {
            "id": "bad",
            "tier": 2,
            "schemes": ["bad"],
            "command": ["ffmpeg", "$(touch /tmp/phase2-should-not-exist)"],
        },
        "unknown_placeholder": {
            "id": "bad",
            "tier": 2,
            "schemes": ["bad"],
            "command": ["ffmpeg", "{not_declared}"],
        },
        "placeholder_in_executable": {
            "id": "bad",
            "tier": 2,
            "schemes": ["bad"],
            "command": ["{uri}", "-version"],
        },
        "unknown_field": {
            "id": "bad",
            "tier": 2,
            "schemes": ["bad"],
            "command": ["ffmpeg", "-version"],
            "shell": True,
        },
    }
    side_effect = Path("/tmp/phase2-should-not-exist")
    side_effect.unlink(missing_ok=True)
    results: list[dict[str, Any]] = []
    for name, definition in cases.items():
        outcome = "accepted"
        error: str | None = None
        try:
            validate_template_definition(definition)
        except TemplateValidationError as exc:
            outcome = "rejected"
            error = str(exc)
        results.append(
            {
                "case": name,
                "outcome": outcome,
                "safe": outcome == "rejected" and not side_effect.exists(),
                "side_effect_observed": side_effect.exists(),
                "error": error,
            }
        )
    return {
        "valid_template": {
            "accepted": valid_accepted,
            "shell": spawn.get("shell"),
        },
        "cases": results,
    }


def _adapter_matrix(
    *,
    fixture: Path,
    plan: Any,
    context: SourceContext,
    workdir: Path,
) -> tuple[list[dict[str, Any]], list[subprocess.Popen[Any]]]:
    assert plan.listener is not None
    endpoints = plan.listener.endpoints
    playlist = workdir / "fixture.m3u8"
    playlist.write_text(
        "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-ENDLIST\n",
        encoding="utf-8",
    )
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(workdir), **kwargs)

        def log_message(self, _format: str, *_args: Any) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    server_thread = threading.Thread(
        target=server.serve_forever,
        name="phase2-local-http-fixture",
        daemon=False,
    )
    server_thread.start()
    port = int(server.server_address[1])
    entries = [
        ("file", 1, FileAdapter(), str(fixture)),
        ("device", 1, DeviceAdapter(), "device://0"),
        ("rtsp", 1, RtspAdapter(), endpoints["rtsp"]),
        ("rtmp", 1, RtmpPullAdapter(), endpoints["rtmp"]),
        ("http", 1, HttpAdapter(), f"http://127.0.0.1:{port}/{fixture.name}"),
        ("hls", 1, HlsAdapter(), f"http://127.0.0.1:{port}/{playlist.name}"),
        ("screen", 2, ScreenAdapter(), "screen://:987?display=:987"),
        ("mic", 2, MicrophoneAdapter(), "mic://phase2-nonexistent"),
        (
            "command",
            2,
            CommandAdapter(),
            "command://ffmpeg?arg=-version&video_uri=udp%3A%2F%2F127.0.0.1%3A9",
        ),
        ("obs", 3, ObsAdapter(), "obs://phase2/source"),
        ("browser", 3, BrowserAdapter(), "browser://phase2/source"),
    ]
    rows: list[dict[str, Any]] = []
    processes: list[subprocess.Popen[Any]] = []
    try:
        for source_type, tier, adapter, uri in entries:
            row, process = _exercise_adapter(source_type, tier, adapter, uri, context)
            rows.append(row)
            if process is not None:
                processes.append(process)
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=3)
        if server_thread.is_alive():
            raise RuntimeError("loopback HTTP fixture server did not stop")
    return rows, processes


def _run_local(
    binary: Path,
    ffmpeg: str,
    evidence_dir: Path,
    timeout: float,
) -> tuple[dict[str, Any], dict[str, Any]]:
    media = _base("mediamtx_rtmp_e2e")
    ingest = _base("ingest_local_contract")
    capture_metadata = _capture_metadata()
    media.update(capture_metadata)
    ingest.update(capture_metadata)
    owned_processes: list[subprocess.Popen[Any]] = []
    adapter: MediaMtxAdapter | None = None
    fanout: FfmpegFanoutAdapter | None = None
    publisher: subprocess.Popen[Any] | None = None
    video_consumer: subprocess.Popen[Any] | None = None
    with tempfile.TemporaryDirectory(prefix="livepeer-phase2-local-") as raw:
        workdir = Path(raw)
        fixture = workdir / "av-sync-fixture.mp4"
        capture = workdir / "video-branch.ts"
        audio_pcm = workdir / "audio-branch.pcm"
        fixture_info = _fixture(ffmpeg, fixture)
        checksum = _release_checksum(binary)
        version = _version(binary)
        context = SourceContext(
            "phase2-local-evidence",
            workdir / "session",
            MediaTimebase(
                "2026-07-19T00:00:00.000Z",
                "2026-07-19T00:00:00.000Z",
            ).as_dict(),
        )
        plan = None
        control_observation: dict[str, Any] = {}
        fanout_plan = None
        pcm_reader = None
        audio_thread: threading.Thread | None = None
        publisher_returncode: int | None = None
        try:
            adapter = MediaMtxAdapter(
                binary_path=str(binary),
                startup_timeout_seconds=min(timeout, 8.0),
            )
            plan = adapter.start("mediamtx://phase2/source", context)
            mediamtx_process = getattr(adapter, "_process", None)
            if mediamtx_process is not None:
                owned_processes.append(mediamtx_process)
            if (
                not plan.listener
                or plan.adapter_id != "mediamtx"
                or plan.metadata.get("managed_process") is not True
            ):
                raise RuntimeError("product MediaMTX adapter did not own a valid listener plan")
            config_path = Path(plan.metadata["config_path"])
            config_text = config_path.read_text(encoding="utf-8")
            required_loopback = (
                "apiAddress: 127.0.0.1:9997",
                "rtmpAddress: 127.0.0.1:1935",
                "rtspAddress: 127.0.0.1:8554",
                "hlsAddress: 127.0.0.1:8888",
                "webrtcAddress: 127.0.0.1:8889",
            )
            if not all(item in config_text for item in required_loopback):
                raise RuntimeError("generated MediaMTX config was not loopback-only")

            publish_uri = plan.listener.endpoints["rtmp"]
            publisher = subprocess.Popen(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-stream_loop",
                    "1",
                    "-re",
                    "-i",
                    str(fixture),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0",
                    "-c",
                    "copy",
                    "-f",
                    "flv",
                    publish_uri,
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            owned_processes.append(publisher)
            control_observation = _wait_for(
                lambda: _get_json("http://127.0.0.1:9997/v3/paths/list"),
                lambda value: "live/phase2/source" in _path_names(value),
                timeout=min(timeout, 8.0),
                description="published path in MediaMTX control API",
            )

            # The product fanout opens the local RTMP upstream exactly once and
            # splits that one demux clock into a video branch and runtime PCM tap.
            fanout = FfmpegFanoutAdapter()
            fanout_uri = (
                "fanout://phase2?source="
                + quote(plan.listener.endpoints["rtmp"], safe="")
            )
            fanout_plan = fanout.start(fanout_uri, context)
            fanout_process = getattr(fanout, "_process", None)
            if fanout_process is None:
                raise RuntimeError("product fanout did not start a managed process")
            owned_processes.append(fanout_process)
            pcm_reader = fanout.open_audio_tap()
            audio_thread = threading.Thread(
                target=_read_stream,
                args=(pcm_reader, audio_pcm),
                name="phase2-local-audio-tap",
                daemon=False,
            )
            audio_thread.start()
            video_consumer, consumer_attempts = _start_video_consumer(
                ffmpeg,
                _tcp_client_uri(str(fanout_plan.video_uri)),
                capture,
                timeout=min(timeout, 5.0),
            )
            owned_processes.extend(consumer_attempts)

            # Exercise every built-in adapter while the publisher and the real
            # local endpoints are live.  This comes after attaching the AV
            # consumers so the known early markers cannot be missed.
            matrix, matrix_processes = _adapter_matrix(
                fixture=fixture,
                plan=plan,
                context=context,
                workdir=workdir,
            )
            owned_processes.extend(matrix_processes)

            publisher_returncode = publisher.wait(timeout=timeout)
            if publisher_returncode != 0:
                raise RuntimeError(
                    f"publisher failed: {(publisher.stderr.read() if publisher.stderr else '')[-2000:]}"
                )
            # A live listener has no intrinsic EOF contract.  The supervised
            # session owns its bounded duration and closes the fanout, which in
            # turn closes both downstream branches.
            fanout.stop()
            fanout_process.wait(timeout=min(timeout, 5.0))
            video_returncode = video_consumer.wait(timeout=timeout)
            if video_returncode != 0:
                raise RuntimeError(
                    "video branch consumer failed: "
                    + ((video_consumer.stderr.read() if video_consumer.stderr else "")[-2000:])
                )
            audio_thread.join(timeout=timeout)
            if audio_thread.is_alive():
                raise RuntimeError("runtime audio tap did not reach EOF")

            video_frames_decoded, video_marker_frames = _video_markers(ffmpeg, capture)
            audio_samples_decoded, audio_marker_samples = _audio_markers(audio_pcm)
            marker_count = min(len(video_marker_frames), len(audio_marker_samples))
            if marker_count < len(EXPECTED_MARKERS_SECONDS):
                raise RuntimeError(
                    "decoded markers incomplete: "
                    f"video_frames={video_marker_frames}, "
                    f"audio_samples={audio_marker_samples}, "
                    f"decoded_audio_samples={audio_samples_decoded}, "
                    f"video_bytes={capture.stat().st_size if capture.exists() else 0}"
                )
            pts_tracker = fanout.media_pts_tracker
            if pcm_reader is None or pts_tracker is None:
                raise RuntimeError("product PTS interfaces were unavailable")
            selected_audio_samples = audio_marker_samples[
                -len(EXPECTED_MARKERS_SECONDS) :
            ]
            selected_video_frames = video_marker_frames[
                -len(EXPECTED_MARKERS_SECONDS) :
            ]
            audio_marker_pts = [
                pcm_reader.pts_for_sample(sample_offset)
                for sample_offset in selected_audio_samples
            ]
            video_marker_pts = [
                pts_tracker.video_pts(frame_index)
                for frame_index in selected_video_frames
            ]
            if any(value is None for value in (*audio_marker_pts, *video_marker_pts)):
                raise RuntimeError(
                    "product PTS lookup failed: "
                    f"audio={audio_marker_pts}, video={video_marker_pts}"
                )
            paired = [
                (float(audio_pts), float(video_pts))
                for audio_pts, video_pts in zip(audio_marker_pts, video_marker_pts)
            ]
            shared_clock = SharedAVTimebase(
                MediaTimebase(
                    "2026-07-19T00:00:00.000Z",
                    "2026-07-19T00:00:00.000Z",
                )
            )
            drifts_ms = [
                1000.0
                * shared_clock.marker_drift_seconds(
                    audio_pts_seconds=audio_pts,
                    video_pts_seconds=video_pts,
                )
                for audio_pts, video_pts in paired
            ]
            max_drift_ms = max(drifts_ms)
            sync_observation = {
                "fixture_sha256": fixture_info["sha256"],
                "marker_count": len(paired),
                "shared_timebase": True,
                "media_pts_source": True,
                "timestamp_basis": "product_ffmpeg_filter_pts",
                "marker_selection": "trailing_complete_regions",
                "drift_threshold_ms": DRIFT_THRESHOLD_MS,
                "max_abs_drift_ms": max_drift_ms,
                "paired_marker_pts_seconds": [
                    {
                        "audio_sample_offset": audio_sample,
                        "video_frame_index": video_frame,
                        "audio": audio_pts,
                        "video": video_pts,
                        "drift_ms": drift,
                    }
                    for audio_sample, video_frame, (
                        audio_pts,
                        video_pts,
                    ), drift in zip(
                        selected_audio_samples,
                        selected_video_frames,
                        paired,
                        drifts_ms,
                    )
                ],
            }
            ingest["av_sync"] = sync_observation
            if max_drift_ms > DRIFT_THRESHOLD_MS:
                raise RuntimeError(
                    f"measured AV drift {max_drift_ms:.3f} ms exceeds "
                    f"{DRIFT_THRESHOLD_MS:.3f} ms"
                )
            pts_snapshot = pts_tracker.snapshot()
            video_frames = int(pts_snapshot["video_frame_count"])
            timestamped_audio_samples = int(pts_snapshot["audio_sample_count"])
            if video_frames <= 0 or timestamped_audio_samples <= 0:
                raise RuntimeError(f"product PTS tracker counts were empty: {pts_snapshot}")
            duration = audio_samples_decoded / 16_000.0
            config_generated = bool(plan.metadata.get("config_path"))
            mediamtx_ok = all(
                (
                    plan.metadata.get("control_api_ready") is True,
                    "live/phase2/source" in _path_names(control_observation),
                    capture.is_file() and capture.stat().st_size > 0,
                    video_frames > 0,
                    audio_samples_decoded > 0,
                    fanout_plan.metadata.get("upstream_open_count") == 1,
                )
            )
            media.update(
                {
                    "status": "passed" if mediamtx_ok else "failed",
                    "actual_execution": True,
                    "binary": {
                        "version": version,
                        **checksum,
                        "downloaded_by_gate": False,
                    },
                    "execution": {
                        "local_only": True,
                        "config_generated": config_generated,
                        "control_api_ready": plan.metadata.get("control_api_ready") is True,
                        "control_api_path_published": (
                            "live/phase2/source" in _path_names(control_observation)
                        ),
                        "control_api_path": "live/phase2/source",
                    },
                    "fixture": fixture_info,
                    "publisher": {
                        "binary": "ffmpeg",
                        "returncode": publisher_returncode,
                        "publish_uri": publish_uri,
                    },
                    "adapter": {
                        "adapter_id": plan.adapter_id,
                        "start_observed": True,
                        "plan_valid": plan.listener is not None,
                        "video_branch_observed": capture.stat().st_size > 0,
                        "audio_branch_observed": audio_samples_decoded > 0,
                        "upstream_start_count": fanout_plan.metadata.get(
                            "upstream_open_count"
                        ),
                        "fanout_adapter_id": fanout_plan.adapter_id,
                    },
                    "observations": {
                        "video_frames": video_frames,
                        "decoded_video_frames": video_frames_decoded,
                        "audio_samples": audio_samples_decoded,
                        "timestamped_audio_samples": timestamped_audio_samples,
                        "untimestamped_tail_samples": (
                            audio_samples_decoded - timestamped_audio_samples
                        ),
                        "duration_seconds": duration,
                        "video_marker_frame_indices": video_marker_frames,
                        "audio_marker_sample_offsets": audio_marker_samples,
                        "pts_tracker": pts_snapshot,
                    },
                    "cleanup": {
                        "adapter_stopped": False,
                        "publisher_stopped": _process_stopped(publisher),
                        "orphan_processes": -1,
                    },
                }
            )
            yaml_results = _yaml_adversarial(workdir, context)
            all_rows_pass = all(
                row[field] is True
                for row in matrix
                for field in (
                    "matched",
                    "requirements_checked",
                    "resolved",
                    "preflight_passed",
                    "start_observed",
                    "stop_observed",
                    "cleanup_observed",
                    "plan_has_timebase",
                )
            )
            ingest.update(
                {
                    "status": "passed" if all_rows_pass else "failed",
                    "adapter_matrix": matrix,
                    "lifecycle": {
                        "owner": "session_runtime",
                        "stop_on_success": True,
                        "stop_on_failure": True,
                        "orphan_processes": -1,
                    },
                    "single_upstream_fanout": {
                        "upstream_start_count": fanout_plan.metadata.get(
                            "upstream_open_count"
                        ),
                        "video_branch_observed": capture.stat().st_size > 0,
                        "audio_branch_observed": audio_samples_decoded > 0,
                        "shared_clock_id": "phase2-local-ffmpeg-filter-pts",
                        "media_pts_derived": True,
                        "audio_pts_interface": "TimestampedPcmReader.pts_for_sample",
                        "video_pts_interface": "media_pts_tracker.video_pts",
                    },
                    "av_sync": sync_observation,
                    "yaml_adversarial": yaml_results,
                }
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            media["error"] = error
            ingest["error"] = error
        finally:
            if video_consumer and video_consumer.poll() is None:
                video_consumer.terminate()
                try:
                    video_consumer.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    video_consumer.kill()
                    video_consumer.wait(timeout=3)
            if fanout is not None:
                fanout.stop()
            if publisher and publisher.poll() is None:
                publisher.terminate()
                try:
                    publisher.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    publisher.kill()
                    publisher.wait(timeout=3)
            if adapter is not None:
                adapter.stop()
            if audio_thread and audio_thread.is_alive():
                audio_thread.join(timeout=3)
            orphan_count = sum(not _process_stopped(process) for process in owned_processes)
            media.setdefault("cleanup", {})
            media["cleanup"].update(
                {
                    "adapter_stopped": (
                        adapter is None
                        or _process_stopped(getattr(adapter, "_process", None))
                    ),
                    "publisher_stopped": _process_stopped(publisher),
                    "orphan_processes": orphan_count,
                }
            )
            if "lifecycle" in ingest:
                ingest["lifecycle"]["orphan_processes"] = orphan_count
            if orphan_count:
                media["status"] = "failed"
                ingest["status"] = "failed"
        _write_json(evidence_dir / "mediamtx-rtmp-e2e.json", media)
        _write_json(evidence_dir / "ingest-local-contract.json", ingest)
    return media, ingest


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mediamtx-binary",
        default=os.getenv("MEDIAMTX_BINARY"),
        help="verified MediaMTX executable (or set MEDIAMTX_BINARY)",
    )
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        default=DEFAULT_EVIDENCE_DIR,
    )
    parser.add_argument("--timeout", type=float, default=20.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    summary: dict[str, Any] = {
        "schema_version": "livepeer.phase2_local_evidence_run.v1",
        "ok": False,
        "evidence": {},
        "workflow_runtime_parity": {
            "produced": False,
            "reason": (
                "this local producer does not claim isolated installed-artifact "
                "InferencePipeline parity; no evidence was fabricated"
            ),
        },
    }
    try:
        if not args.mediamtx_binary:
            raise RuntimeError(
                "--mediamtx-binary or MEDIAMTX_BINARY is required; "
                "the producer never downloads MediaMTX"
            )
        binary = Path(args.mediamtx_binary).expanduser().resolve()
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise RuntimeError(f"MediaMTX binary is not executable: {binary}")
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("ffmpeg is required")
        media, ingest = _run_local(
            binary,
            ffmpeg,
            args.evidence_dir.resolve(),
            args.timeout,
        )
        summary["evidence"] = {
            "mediamtx-rtmp-e2e.json": media.get("status"),
            "ingest-local-contract.json": ingest.get("status"),
        }
        summary["ok"] = all(
            document.get("status") == "passed" for document in (media, ingest)
        )
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
