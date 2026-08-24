#!/usr/bin/env python3
"""Archived pre-Phase-6 meeting harness kept for historical tests only.

The supported meeting product surface is the optional
``livepeer-roboflow-live-media`` application above stock ``run`` and ``stream``.
Do not use this script as a production or documented meeting flow.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List


REPO_ROOT = Path(__file__).resolve().parents[1]
ROBOFLOW_REFERENCE = REPO_ROOT / "references" / "roboflow-inference"
DEFAULT_OUTPUT_ROOT = REPO_ROOT / "artifacts" / "meeting-copilot-e2e"

for path in (REPO_ROOT, ROBOFLOW_REFERENCE):
    path_string = str(path)
    if path_string not in sys.path:
        sys.path.insert(0, path_string)


def utc_run_id(prefix: str = "meeting-copilot") -> str:
    return f"{prefix}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"


def build_workflow(
    *,
    source: str,
    signaling_server: str,
    password: str,
    run_dir: Path,
    duration_seconds: float,
    audio_startup_timeout_seconds: float,
    startup_seconds: float,
    frame_interval_seconds: float,
    max_frames: int,
    min_slide_gap_seconds: float,
    slide_change_threshold: float,
    model_id: str,
    max_speakers: int,
    transcription_backend: str,
    transcription_capability: str,
    transcription_offering: str,
    transcription_estimated_runway_units: int,
    transcription_max_total_units: int,
    vision_backend: str,
    florence2_runner_url: str,
    livepeer_capability: str,
    livepeer_offering: str,
) -> Dict[str, Any]:
    """Build a finite self-hosted visual+audio workflow for one E2E window."""
    audio_output_dir = run_dir / "audio-true-streaming"
    visual_capture_dir = run_dir / "visual-capture"
    visual_analysis_dir = run_dir / "visual-analysis"
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "source"},
        ],
        "steps": [
            {
                "type": "roboflow_livepeer_blocks/livepeer_vdo_ninja_media_source@v1",
                "name": "vdo_media_source",
                "source": "$inputs.source",
                "signaling_server": signaling_server,
                "password": password,
                "buffer_ms": 300,
                "audio_enabled": True,
                "video_enabled": True,
                "audio_sample_rate": 48000,
                "audio_channels": 1,
                "video_frame_rate": 1.0 / frame_interval_seconds,
            },
            {
                "type": "roboflow_livepeer_blocks/livepeer_pcm16_audio_transform@v1",
                "name": "pcm16_transform",
                "source_descriptor": "$steps.vdo_media_source.audio_source_descriptor",
                "sample_rate": 16000,
                "channels": 1,
                "frame_duration_seconds": 0.08,
            },
            {
                "type": "roboflow_livepeer_blocks/livepeer_true_streaming_transcription_session@v1",
                "name": "true_streaming_transcription",
                "pcm_descriptor": "$steps.pcm16_transform.pcm_descriptor",
                "duration_seconds": duration_seconds,
                "startup_timeout_seconds": audio_startup_timeout_seconds,
                "output_dir": str(audio_output_dir),
                "session_id": "",
                "language": "en",
                "preset": "meeting",
                "max_speakers": max_speakers,
                "transcription_backend": transcription_backend,
                "livepeer_capability": transcription_capability,
                "livepeer_offering": transcription_offering,
                "livepeer_estimated_runway_units": transcription_estimated_runway_units,
                "livepeer_max_total_units": transcription_max_total_units,
            },
            {
                "type": "roboflow_livepeer_blocks/livepeer_transcript_output@v1",
                "name": "transcript_output",
                "transcription_session": "$steps.true_streaming_transcription.transcription_session",
            },
            {
                "type": "roboflow_livepeer_blocks/livepeer_screen_slide_capture@v1",
                "name": "screen_slide_capture",
                "video_source_descriptor": "$steps.vdo_media_source.video_source_descriptor",
                "duration_seconds": duration_seconds,
                "startup_seconds": startup_seconds,
                "frame_interval_seconds": frame_interval_seconds,
                "max_frames": max_frames,
                "min_slide_gap_seconds": min_slide_gap_seconds,
                "slide_change_threshold": slide_change_threshold,
                "output_dir": str(visual_capture_dir),
            },
            {
                "type": "roboflow_livepeer_blocks/livepeer_florence2_screen_slide_analysis@v1",
                "name": "florence2_screen_slide_analysis",
                "capture_descriptor": "$steps.screen_slide_capture.capture_descriptor",
                "output_dir": str(visual_analysis_dir),
                "model_id": model_id,
                "vision_backend": vision_backend,
                "florence2_runner_url": florence2_runner_url,
                "livepeer_capability": livepeer_capability,
                "livepeer_offering": livepeer_offering,
            },
        ],
        "outputs": [
            {"type": "JsonField", "name": "run_source", "selector": "$steps.vdo_media_source.source"},
            {"type": "JsonField", "name": "stream_id", "selector": "$steps.vdo_media_source.stream_id"},
            {"type": "JsonField", "name": "tracks", "selector": "$steps.vdo_media_source.tracks"},
            {"type": "JsonField", "name": "media_descriptor", "selector": "$steps.vdo_media_source.media_descriptor"},
            {"type": "JsonField", "name": "audio_status", "selector": "$steps.transcript_output.status"},
            {"type": "JsonField", "name": "audio_session_id", "selector": "$steps.transcript_output.session_id"},
            {"type": "JsonField", "name": "sent_audio_seconds", "selector": "$steps.transcript_output.sent_audio_seconds"},
            {"type": "JsonField", "name": "sent_frame_count", "selector": "$steps.transcript_output.sent_frame_count"},
            {"type": "JsonField", "name": "text", "selector": "$steps.transcript_output.text"},
            {"type": "JsonField", "name": "speaker_count", "selector": "$steps.transcript_output.speaker_count"},
            {"type": "JsonField", "name": "transcript_events", "selector": "$steps.transcript_output.transcript_events"},
            {"type": "JsonField", "name": "transcript_events_jsonl_path", "selector": "$steps.transcript_output.events_jsonl_path"},
            {"type": "JsonField", "name": "transcript_result_json_path", "selector": "$steps.transcript_output.result_json_path"},
            {"type": "JsonField", "name": "transcript_text_path", "selector": "$steps.transcript_output.transcript_text_path"},
            {"type": "JsonField", "name": "visual_status", "selector": "$steps.florence2_screen_slide_analysis.status"},
            {"type": "JsonField", "name": "recording_path", "selector": "$steps.florence2_screen_slide_analysis.recording_path"},
            {"type": "JsonField", "name": "frame_count", "selector": "$steps.florence2_screen_slide_analysis.frame_count"},
            {"type": "JsonField", "name": "slide_count", "selector": "$steps.florence2_screen_slide_analysis.slide_count"},
            {"type": "JsonField", "name": "sampled_frames", "selector": "$steps.florence2_screen_slide_analysis.sampled_frames"},
            {"type": "JsonField", "name": "visual_events", "selector": "$steps.florence2_screen_slide_analysis.visual_events"},
            {"type": "JsonField", "name": "meeting_visual_events", "selector": "$steps.florence2_screen_slide_analysis.meeting_visual_events"},
            {"type": "JsonField", "name": "meeting_visual_summary", "selector": "$steps.florence2_screen_slide_analysis.meeting_visual_summary"},
            {"type": "JsonField", "name": "slide_text", "selector": "$steps.florence2_screen_slide_analysis.slide_text"},
            {"type": "JsonField", "name": "screen_share_text", "selector": "$steps.florence2_screen_slide_analysis.screen_share_text"},
            {"type": "JsonField", "name": "chat_text", "selector": "$steps.florence2_screen_slide_analysis.chat_text"},
            {"type": "JsonField", "name": "call_ui_text", "selector": "$steps.florence2_screen_slide_analysis.call_ui_text"},
            {"type": "JsonField", "name": "browser_or_player_chrome_text", "selector": "$steps.florence2_screen_slide_analysis.browser_or_player_chrome_text"},
            {"type": "JsonField", "name": "slides", "selector": "$steps.florence2_screen_slide_analysis.slides"},
            {"type": "JsonField", "name": "slides_manifest_path", "selector": "$steps.florence2_screen_slide_analysis.slides_manifest_path"},
            {"type": "JsonField", "name": "visual_events_jsonl_path", "selector": "$steps.florence2_screen_slide_analysis.events_jsonl_path"},
            {"type": "JsonField", "name": "meeting_visual_events_jsonl_path", "selector": "$steps.florence2_screen_slide_analysis.meeting_events_jsonl_path"},
            {"type": "JsonField", "name": "visual_result_json_path", "selector": "$steps.florence2_screen_slide_analysis.result_json_path"},
        ],
    }


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def append_event(path: Path, event: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True))
        handle.write("\n")


def terminate_child_process_groups(*, timeout_seconds: float = 5.0) -> List[int]:
    """Terminate direct child process groups left by live capture helpers."""
    try:
        completed = subprocess.run(
            ["pgrep", "-P", str(os.getpid())],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except (FileNotFoundError, OSError):
        return []

    child_pids: List[int] = []
    for line in completed.stdout.splitlines():
        try:
            pid = int(line.strip())
        except ValueError:
            continue
        if pid > 0 and pid != os.getpid():
            child_pids.append(pid)
    if not child_pids:
        return []

    deadline = time.monotonic() + max(0.1, timeout_seconds)
    remaining = _signal_process_groups(child_pids, signal.SIGINT)
    while remaining and time.monotonic() < deadline:
        time.sleep(0.1)
        remaining = [pid for pid in remaining if _process_is_running(pid)]
    remaining = _signal_process_groups(remaining, signal.SIGTERM)
    deadline = time.monotonic() + max(0.1, timeout_seconds)
    while remaining and time.monotonic() < deadline:
        time.sleep(0.1)
        remaining = [pid for pid in remaining if _process_is_running(pid)]
    _signal_process_groups(remaining, signal.SIGKILL)
    return child_pids


def _signal_process_groups(pids: List[int], sig: signal.Signals) -> List[int]:
    remaining: List[int] = []
    for pid in pids:
        if not _process_is_running(pid):
            continue
        try:
            os.killpg(pid, sig)
            remaining.append(pid)
        except ProcessLookupError:
            continue
        except OSError:
            try:
                os.kill(pid, sig)
                remaining.append(pid)
            except (ProcessLookupError, OSError):
                continue
    return remaining


def _process_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def architecture_envelope(*, run_id: str, run_dir: Path) -> Dict[str, Any]:
    """Describe this harness in the agent media architecture vocabulary."""
    return {
        "workflow_pack": "meeting-memory",
        "session_id": run_id,
        "capture_id": run_id,
        "agent_contract": "input + workflow + session = events + artifacts",
        "thin_glue_layer": True,
        "workflow_brain": "roboflow-workflows",
        "media_compute_substrate": "livepeer-runners-local-first",
        "event_log_path": str(run_dir / "events.jsonl"),
        "artifact_root": str(run_dir),
        "remote_endpoint_ready": True,
        "swappable_endpoints": {
            "audio_transcription_runner": "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL or NEMO_DIARIZED_RUNNER_URL",
            "visual_inference_runner": "LIVEPEER_OPEN_CLEARINGHOUSE_URL plus LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
            "vdo_signaling": "VDO_SIGNALING_SERVER_URL or --signaling-server",
        },
    }


def preflight_stream(
    *,
    source: str,
    signaling_server: str,
    password: str = "",
    timeout_seconds: float = 5.0,
) -> Dict[str, Any]:
    from roboflow_livepeer_blocks.ingest import resolve_vdo_stream_source

    try:
        resolved = resolve_vdo_stream_source(
            source=source,
            signaling_server=signaling_server,
            password=password,
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=0.5,
        )
        return {"ok": True, "resolved": resolved}
    except BaseException as exc:
        return {
            "ok": False,
            "error_type": exc.__class__.__name__,
            "error": str(exc),
        }


def summarize_result(result: List[Dict[str, Any]]) -> Dict[str, Any]:
    row = result[0] if result else {}
    return {
        "stream_id": row.get("stream_id", ""),
        "audio_status": row.get("audio_status", ""),
        "visual_status": row.get("visual_status", ""),
        "sent_audio_seconds": row.get("sent_audio_seconds", 0.0),
        "sent_frame_count": row.get("sent_frame_count", 0),
        "frame_count": row.get("frame_count", 0),
        "slide_count": row.get("slide_count", 0),
        "has_text": bool(str(row.get("text") or "").strip()),
        "recording_path": row.get("recording_path", ""),
        "transcript_result_json_path": row.get("transcript_result_json_path", ""),
        "visual_result_json_path": row.get("visual_result_json_path", ""),
        "meeting_visual_events_jsonl_path": row.get("meeting_visual_events_jsonl_path", ""),
        "chat_or_ui_text_separated": bool(
            str(row.get("chat_text") or "").strip()
            or str(row.get("call_ui_text") or "").strip()
            or str(row.get("browser_or_player_chrome_text") or "").strip()
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run a repeatable bounded meeting-copilot visual+audio E2E test window "
            "against a live VDO.Ninja stream without stopping the publisher."
        )
    )
    parser.add_argument("--source", default="auto", help='VDO stream ID, viewer URL, bridge URL, or "auto".')
    parser.add_argument(
        "--signaling-server",
        default=os.environ.get("VDO_SIGNALING_SERVER_URL", "wss://localhost:9443"),
        help="Self-hosted VDO signaling bridge URL used for auto resolution and Raspberry.Ninja capture.",
    )
    parser.add_argument(
        "--password",
        default="",
        help=(
            'VDO.Ninja stream password. Use "false" for unencrypted streams; empty allows '
            "auto preflight to infer default encrypted vs unencrypted bridge streams."
        ),
    )
    parser.add_argument("--duration-seconds", type=float, default=30.0)
    parser.add_argument(
        "--audio-startup-timeout-seconds",
        type=float,
        default=15.0,
        help=(
            "Maximum wait for live VDO PCM audio before failing the test window."
        ),
    )
    parser.add_argument(
        "--preflight-timeout-seconds",
        type=float,
        default=5.0,
        help="Maximum wait for a live VDO bridge stream before failing before workflow materialization.",
    )
    parser.add_argument("--startup-seconds", type=float, default=8.0)
    parser.add_argument("--frame-interval-seconds", type=float, default=5.0)
    parser.add_argument(
        "--max-frames",
        type=int,
        default=1,
        help="Vision frame ceiling (default: 1; paid image-first tests must remain 1).",
    )
    parser.add_argument("--min-slide-gap-seconds", type=float, default=4.0)
    parser.add_argument("--slide-change-threshold", type=float, default=0.72)
    parser.add_argument("--model-id", default="")
    parser.add_argument("--max-speakers", type=int, default=4)
    parser.add_argument(
        "--max-concurrent-steps",
        type=int,
        default=1,
        help=(
            "Roboflow workflow parallelism. Default 1 avoids two concurrent VDO viewers "
            "replacing each other on single-viewer publishers; use 2 only for multiviewer sources."
        ),
    )
    parser.add_argument("--output-root", default=str(DEFAULT_OUTPUT_ROOT))
    parser.add_argument("--run-id", default="")
    args = parser.parse_args()

    if args.duration_seconds <= 0:
        raise SystemExit("--duration-seconds must be positive for repeatable test windows")
    if args.audio_startup_timeout_seconds <= 0:
        raise SystemExit("--audio-startup-timeout-seconds must be positive")
    if args.preflight_timeout_seconds <= 0:
        raise SystemExit("--preflight-timeout-seconds must be positive")
    if args.startup_seconds < 0:
        raise SystemExit("--startup-seconds must not be negative")
    if args.frame_interval_seconds <= 0:
        raise SystemExit("--frame-interval-seconds must be positive")
    if args.max_frames <= 0:
        raise SystemExit("--max-frames must be positive")
    if args.max_concurrent_steps <= 0:
        raise SystemExit("--max-concurrent-steps must be positive")

    run_id = args.run_id or utc_run_id()
    run_dir = Path(args.output_root).resolve() / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    max_frames = args.max_frames
    vision_backend = os.environ.get("LIVEPEER_VISION_BACKEND", "livepeer_remote")
    if vision_backend.strip().lower().replace("-", "_") == "livepeer_remote" and max_frames != 1:
        raise SystemExit(
            "paid Livepeer vision tests require --max-frames 1; "
            "use one small image or one extracted frame"
        )
    paid_vision = (
        os.environ.get("LIVEPEER_VISION_BACKEND", "livepeer_remote")
        .strip()
        .lower()
        .replace("-", "_")
        == "livepeer_remote"
    )
    if paid_vision:
        if args.max_frames not in (0, 1):
            raise SystemExit("paid vision evidence requires --max-frames 1")
        max_frames = 1

    os.environ.setdefault("WORKFLOWS_PLUGIN_ONLY_CORE", "true")
    os.environ.setdefault("WORKFLOWS_PLUGINS", "roboflow_livepeer_blocks")

    metadata = {
        "schema_version": "livepeer.meeting_copilot_e2e_window.v1",
        "run_id": run_id,
        "session_id": run_id,
        "capture_id": run_id,
        "run_dir": str(run_dir),
        "source": args.source,
        "signaling_server": args.signaling_server,
        "password": args.password,
        "duration_seconds": args.duration_seconds,
        "audio_startup_timeout_seconds": args.audio_startup_timeout_seconds,
        "preflight_timeout_seconds": args.preflight_timeout_seconds,
        "startup_seconds": args.startup_seconds,
        "frame_interval_seconds": args.frame_interval_seconds,
        "max_frames": max_frames,
        "vision_operation_limit": 1 if paid_vision else None,
        "vision_max_total_units": 1 if paid_vision else None,
        "model_input_kind": "image" if paid_vision else None,
        "video_uploaded_to_model": False if paid_vision else None,
        "model_input_max_side_pixels": 512 if paid_vision else None,
        "model_input_max_bytes": 1024 * 1024 if paid_vision else None,
        "model_id": args.model_id,
        "self_hosted": True,
        "architecture": architecture_envelope(run_id=run_id, run_dir=run_dir),
        "configured_endpoints": {
            "audio_diarized_transcription_runner_url": os.environ.get(
                "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL",
                os.environ.get("NEMO_DIARIZED_RUNNER_URL", "http://localhost:8080"),
            ),
            "true_streaming_transcription_backend": os.environ.get(
                "LIVEPEER_TRUE_STREAMING_TRANSCRIPTION_BACKEND",
                "livepeer_remote",
            ),
            "true_streaming_capability": os.environ.get(
                "LIVEPEER_TRUE_STREAMING_CAPABILITY",
                "openai:audio-transcriptions",
            ),
            "true_streaming_offering": os.environ.get(
                "LIVEPEER_TRUE_STREAMING_OFFERING",
                "nemo-meeting-stream",
            ),
            "florence2_runner_url": os.environ.get("FLORENCE2_RUNNER_URL", "http://localhost:8081"),
            "vision_backend": vision_backend,
            "vision_capability": os.environ.get("LIVEPEER_VISION_CAPABILITY", ""),
            "vision_offering": os.environ.get("LIVEPEER_VISION_OFFERING", ""),
            "roboflow_inference_url": os.environ.get("ROBOFLOW_INFERENCE_URL", ""),
            "vdo_signaling_server_url": args.signaling_server,
        },
        "started_at_epoch": time.time(),
    }
    write_json(run_dir / "run-metadata.json", metadata)
    append_event(
        run_dir / "events.jsonl",
        {
            "event_type": "session.started",
            "session_id": run_id,
            "workflow_pack": "meeting-memory",
            "source": args.source,
            "timestamp_epoch": metadata["started_at_epoch"],
        },
    )

    preflight = preflight_stream(
        source=args.source,
        signaling_server=args.signaling_server,
        password=args.password,
        timeout_seconds=args.preflight_timeout_seconds,
    )
    write_json(run_dir / "preflight.json", preflight)
    append_event(
        run_dir / "events.jsonl",
        {
            "event_type": "capture.preflight.completed" if preflight["ok"] else "capture.preflight.failed",
            "session_id": run_id,
            "ok": preflight["ok"],
            "timestamp_epoch": time.time(),
        },
    )
    if not preflight["ok"]:
        status = {
            **metadata,
            "completed_at_epoch": time.time(),
            "status": "preflight_failed",
            "preflight": preflight,
        }
        write_json(run_dir / "status.json", status)
        append_event(
            run_dir / "events.jsonl",
            {
                "event_type": "session.failed",
                "session_id": run_id,
                "reason": "preflight_failed",
                "timestamp_epoch": status["completed_at_epoch"],
            },
        )
        print(json.dumps(status, indent=2, sort_keys=True))
        return 2

    preflight_resolved = preflight.get("resolved") or {}
    runtime_source = str(preflight_resolved.get("source") or args.source)
    runtime_password = str(preflight_resolved.get("password") if "password" in preflight_resolved else args.password)
    workflow = build_workflow(
        source=runtime_source,
        signaling_server=args.signaling_server,
        password=runtime_password,
        run_dir=run_dir,
        duration_seconds=args.duration_seconds,
        audio_startup_timeout_seconds=args.audio_startup_timeout_seconds,
        startup_seconds=args.startup_seconds,
        frame_interval_seconds=args.frame_interval_seconds,
        max_frames=max_frames,
        min_slide_gap_seconds=args.min_slide_gap_seconds,
        slide_change_threshold=args.slide_change_threshold,
        model_id=args.model_id,
        max_speakers=args.max_speakers,
        transcription_backend=os.environ.get(
            "LIVEPEER_TRUE_STREAMING_TRANSCRIPTION_BACKEND",
            "livepeer_remote",
        ),
        transcription_capability=os.environ.get(
            "LIVEPEER_TRUE_STREAMING_CAPABILITY",
            "openai:audio-transcriptions",
        ),
        transcription_offering=os.environ.get(
            "LIVEPEER_TRUE_STREAMING_OFFERING",
            "nemo-meeting-stream",
        ),
        transcription_estimated_runway_units=max(1, int(math.ceil(args.duration_seconds))),
        transcription_max_total_units=max(
            max(1, int(math.ceil(args.duration_seconds))) + 30,
            int(math.ceil(max(1.0, args.duration_seconds) * 1.25)),
        ),
        vision_backend=vision_backend,
        florence2_runner_url=os.environ.get("FLORENCE2_RUNNER_URL", "http://localhost:8081"),
        livepeer_capability=os.environ.get("LIVEPEER_VISION_CAPABILITY", ""),
        livepeer_offering=os.environ.get("LIVEPEER_VISION_OFFERING", ""),
    )
    runtime_parameters = {"source": runtime_source}
    write_json(run_dir / "workflow.json", workflow)
    write_json(run_dir / "runtime-parameters.json", runtime_parameters)
    append_event(
        run_dir / "events.jsonl",
        {
            "event_type": "workflow.materialized",
            "session_id": run_id,
            "workflow_json_path": str(run_dir / "workflow.json"),
            "timestamp_epoch": time.time(),
        },
    )

    try:
        from inference.core.workflows.execution_engine.core import ExecutionEngine

        append_event(
            run_dir / "events.jsonl",
            {
                "event_type": "workflow.run.started",
                "session_id": run_id,
                "max_concurrent_steps": args.max_concurrent_steps,
                "timestamp_epoch": time.time(),
            },
        )
        engine = ExecutionEngine.init(
            workflow_definition=workflow,
            init_parameters={},
            max_concurrent_steps=args.max_concurrent_steps,
        )
        result = engine.run(runtime_parameters=runtime_parameters)
        write_json(run_dir / "workflow-result.json", result)
        status = {
            **metadata,
            "completed_at_epoch": time.time(),
            "status": "completed",
            "preflight": preflight,
            "summary": summarize_result(result),
            "artifacts": {
                "workflow_json_path": str(run_dir / "workflow.json"),
                "workflow_result_json_path": str(run_dir / "workflow-result.json"),
                "status_json_path": str(run_dir / "status.json"),
                "events_jsonl_path": str(run_dir / "events.jsonl"),
                "artifact_root": str(run_dir),
            },
            "workflow_json_path": str(run_dir / "workflow.json"),
            "workflow_result_json_path": str(run_dir / "workflow-result.json"),
            "status_json_path": str(run_dir / "status.json"),
        }
        write_json(run_dir / "status.json", status)
        append_event(
            run_dir / "events.jsonl",
            {
                "event_type": "session.completed",
                "session_id": run_id,
                "summary": status["summary"],
                "timestamp_epoch": status["completed_at_epoch"],
            },
        )
        print(json.dumps(status, indent=2, sort_keys=True))
        return 0
    except BaseException as exc:
        terminated_child_pids = terminate_child_process_groups()
        failure = {
            **metadata,
            "completed_at_epoch": time.time(),
            "status": "failed",
            "preflight": preflight,
            "error_type": exc.__class__.__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
            "terminated_child_pids": terminated_child_pids,
            "artifacts": {
                "workflow_json_path": str(run_dir / "workflow.json"),
                "status_json_path": str(run_dir / "status.json"),
                "events_jsonl_path": str(run_dir / "events.jsonl"),
                "artifact_root": str(run_dir),
            },
            "workflow_json_path": str(run_dir / "workflow.json"),
            "status_json_path": str(run_dir / "status.json"),
        }
        write_json(run_dir / "status.json", failure)
        append_event(
            run_dir / "events.jsonl",
            {
                "event_type": "session.failed",
                "session_id": run_id,
                "error_type": failure["error_type"],
                "error": failure["error"],
                "terminated_child_pids": terminated_child_pids,
                "timestamp_epoch": failure["completed_at_epoch"],
            },
        )
        print(json.dumps(failure, indent=2, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
