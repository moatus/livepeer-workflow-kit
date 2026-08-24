"""Command surface for the optional synchronized live-media application."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from livepeer_roboflow.runtime import create_livepeer_runtime

from .streaming_audio import (
    event_to_jsonl,
    LiveMediaApplicationError,
    LiveMediaStreamingApplication,
    StreamingAudioProfile,
    run_streaming_source_application,
    write_jsonl_events,
)
from .meeting import (
    MeetingFlowConfig,
    make_fake_capability_runtime,
    make_offline_pipeline_factory,
    run_windowed_source_application,
    validate_meeting_flow,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="livepeer-roboflow-live-media",
        description="Optional synchronized media coordinator above stock Roboflow hosts.",
    )
    parser.add_argument("source", metavar="SOURCE", help="one synchronized media source")
    parser.add_argument(
        "video_workflow",
        metavar="VIDEO_WORKFLOW",
        help="portable Roboflow workflow JSON for stock InferencePipeline video",
    )
    parser.add_argument(
        "--audio-mode",
        choices=("windowed", "stream", "off"),
        default="windowed",
        help="explicit audio execution style; windowed is the default",
    )
    parser.add_argument(
        "--audio-workflow",
        default=None,
        help="bounded audio workflow JSON required for windowed mode",
    )
    parser.add_argument(
        "--audio-profile",
        default="livepeer.audio-diarized-transcription.websocket@v1",
        help="reviewed streaming audio interface profile",
    )
    parser.add_argument(
        "--audio-capability",
        default="audio.diarized_transcription.stream",
        help="installed streaming audio capability id",
    )
    parser.add_argument(
        "--audio-application",
        default="moatus/audio-diarized-transcription-stream",
        help="reviewed streaming Gateway application binding",
    )
    parser.add_argument(
        "--provider",
        default="gateway_sdk",
        help="provider selected before source or paid work",
    )
    parser.add_argument(
        "--max-price-wei",
        type=_positive_int,
        default=None,
        help="optional gateway native spend ceiling",
    )
    parser.add_argument(
        "--timeout-seconds",
        type=_positive_float,
        default=30.0,
        help="finite startup/runtime validation timeout in seconds",
    )
    parser.add_argument(
        "--operation-timeout-seconds",
        type=_positive_float,
        default=30.0,
        help="bounded runtime operation timeout for setup and finite calls",
    )
    parser.add_argument(
        "--stream-operation-timeout-seconds",
        type=_positive_float,
        default=5.0,
        help="bounded send/receive timeout for each persistent audio stream operation",
    )
    parser.add_argument(
        "--jsonl-output",
        default="-",
        help="JSON Lines event output path; '-' writes to stdout after execution",
    )
    parser.add_argument(
        "--fake-capability-client",
        action="store_true",
        help="use local fake capability clients for credential-free fixtures",
    )
    parser.add_argument(
        "--offline-fixture-host",
        action="store_true",
        help="use the deterministic offline fixture video host in tests only",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="print the validation report without source or provider work",
    )
    parser.set_defaults(func=cmd_live_media)
    return parser


def cmd_live_media(args: argparse.Namespace) -> int:
    workflow_path = Path(args.video_workflow)
    try:
        workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LiveMediaApplicationError(f"video workflow is not readable: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LiveMediaApplicationError(f"video workflow is not JSON: {exc}") from exc
    if not isinstance(workflow, dict):
        raise LiveMediaApplicationError("video workflow must be a JSON object")
    audio_workflow: dict[str, Any] | None = None
    if args.audio_mode == "windowed":
        if not args.audio_workflow:
            raise LiveMediaApplicationError(
                "--audio-workflow is required for --audio-mode windowed"
            )
        audio_workflow_path = Path(args.audio_workflow)
        try:
            loaded = json.loads(audio_workflow_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise LiveMediaApplicationError(
                f"audio workflow is not readable: {exc}"
            ) from exc
        except json.JSONDecodeError as exc:
            raise LiveMediaApplicationError(f"audio workflow is not JSON: {exc}") from exc
        if not isinstance(loaded, dict):
            raise LiveMediaApplicationError("audio workflow must be a JSON object")
        audio_workflow = loaded
    else:
        audio_workflow_path = None

    profile = StreamingAudioProfile(
        profile_id=args.audio_profile,
        capability=args.audio_capability,
        application=args.audio_application,
        provider=args.provider,
        requested_max_price_wei=args.max_price_wei,
    )
    meeting_config = MeetingFlowConfig(
        source=args.source,
        video_workflow_path=workflow_path,
        audio_mode=args.audio_mode,
        audio_workflow_path=audio_workflow_path,
        provider=args.provider,
        run_id="live-media-cli",
        session_dir=Path(".livepeer-live-media"),
        jsonl_output=None if args.jsonl_output == "-" else Path(args.jsonl_output),
        fake_capability_client=args.fake_capability_client,
        streaming_profile=profile,
    )
    if args.audio_mode == "stream":
        app = LiveMediaStreamingApplication(run_id="validation", runtime=None)
        report = app.validate(
            audio_mode=args.audio_mode,
            streaming_profile=profile,
            source_adapter="side_effect_free_preflight",
        )
    else:
        report = validate_meeting_flow(meeting_config)
    print(json.dumps(report.as_dict(), sort_keys=True))
    if args.validate_only:
        return 0 if report.ok else 2
    if not report.ok:
        return 2
    runtime = (
        make_fake_capability_runtime()
        if args.fake_capability_client
        else create_livepeer_runtime(
            provider=args.provider,
            max_price_wei=args.max_price_wei,
            timeout_seconds=args.timeout_seconds,
            execution_mode="pipeline",
            operation_timeout_seconds=args.operation_timeout_seconds,
        )
    )
    pipeline_factory = (
        make_offline_pipeline_factory() if args.offline_fixture_host else None
    )
    if args.audio_mode == "stream":
        result = _run_async(
            run_streaming_source_application(
                run_id="live-media-cli",
                source=args.source,
                video_workflow=workflow,
                runtime=runtime,
                streaming_profile=profile,
                session_dir=Path(".livepeer-live-media"),
                stream_inputs={
                    "operation_timeout_seconds": args.stream_operation_timeout_seconds,
                },
                pipeline_factory=pipeline_factory,
            )
        )
    elif args.audio_mode == "windowed":
        assert audio_workflow is not None
        result = _run_async(
            run_windowed_source_application(
                config=meeting_config,
                video_workflow=workflow,
                audio_workflow=audio_workflow,
                runtime=runtime,
                pipeline_factory=pipeline_factory,
            )
        )
    else:
        raise LiveMediaApplicationError(
            "audio-mode off validation is available; execution requires a video-only application policy"
        )
    if args.jsonl_output == "-":
        for event in result.events:
            print(event_to_jsonl(event))
    else:
        write_jsonl_events(args.jsonl_output, result.events)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except LiveMediaApplicationError as exc:
        parser.exit(2, f"{parser.prog}: error: {exc}\n")


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive number") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return parsed


def _run_async(awaitable: Any) -> Any:
    import asyncio

    return asyncio.run(awaitable)


__all__ = ["build_parser", "cmd_live_media", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
