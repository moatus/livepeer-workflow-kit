"""Command surface for the optional synchronized live-media application."""

from __future__ import annotations

import argparse
import contextlib
import json
import math
from pathlib import Path
from typing import Any, Sequence

from livepeer_roboflow.entrypoint import DotenvLoadError, load_project_dotenv
from livepeer_roboflow.runtime import (
    create_livepeer_runtime,
    create_streaming_capability_driver,
)

from .direct_endpoint import DirectEndpointApplicationClient

from .streaming_audio import (
    event_to_jsonl,
    LiveMediaApplicationError,
    LiveMediaStreamingApplication,
    StreamingAudioProfile,
    run_streaming_source_application,
)
from .meeting import (
    MeetingFlowConfig,
    _registry_for_source,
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
    parser.add_argument(
        "--env-file",
        default=None,
        help="dotenv path loaded before provider execution without overriding process env",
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
        "--audio-endpoint-url",
        default=None,
        help=(
            "explicit HTTP(S) base URL for a caller-owned streaming runner; "
            "requires --provider endpoint and stays outside workflow JSON"
        ),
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
        "--allow-unpriced-gateway-spend",
        action="store_true",
        help=(
            "explicitly allow gateway reservations without SDK spend-control hooks; "
            "account allowance and timeouts remain the safeguards"
        ),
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
        "--max-duration-seconds",
        type=_positive_float,
        default=None,
        help=(
            "optional graceful wall-clock limit for a live synchronized source; "
            "the source, audio session, video pipeline, and runtime are then closed"
        ),
    )
    parser.add_argument(
        "--max-video-height",
        type=_positive_int,
        default=None,
        help="optional maximum source rendition height for synchronized video",
    )
    parser.add_argument(
        "--jsonl-output",
        default="-",
        help=(
            "JSON Lines event output path; stream mode writes incrementally as events "
            "are emitted, '-' writes to stdout"
        ),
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
    stream_driver: Any = None
    application_clients: dict[str, Any] = {}
    if args.audio_endpoint_url:
        if args.audio_mode != "stream":
            raise LiveMediaApplicationError(
                "--audio-endpoint-url requires --audio-mode stream"
            )
        if args.provider != "endpoint":
            raise LiveMediaApplicationError(
                "--audio-endpoint-url requires --provider endpoint"
            )
        if args.fake_capability_client:
            raise LiveMediaApplicationError(
                "--audio-endpoint-url cannot be combined with --fake-capability-client"
            )
        stream_driver = create_streaming_capability_driver(
            capability=profile.capability,
            profile_id=profile.profile_id,
            application=profile.application,
        )
        application_clients[stream_driver.driver_id] = (
            DirectEndpointApplicationClient(
                application=profile.application,
                base_url=args.audio_endpoint_url,
                operation_timeout_seconds=args.stream_operation_timeout_seconds,
            )
        )
    elif (
        args.audio_mode == "stream"
        and args.provider == "endpoint"
        and not args.fake_capability_client
    ):
        raise LiveMediaApplicationError(
            "--provider endpoint streaming requires --audio-endpoint-url"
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
    if args.validate_only:
        print(json.dumps(report.as_dict(), sort_keys=True))
        return 0 if report.ok else 2
    if not report.ok:
        print(json.dumps(report.as_dict(), sort_keys=True))
        return 2
    if args.fake_capability_client:
        runtime = make_fake_capability_runtime()
    else:
        runtime = create_livepeer_runtime(
            provider=args.provider,
            max_price_wei=args.max_price_wei,
            allow_unpriced_gateway_spend=args.allow_unpriced_gateway_spend,
            timeout_seconds=args.timeout_seconds,
            execution_mode="pipeline",
            operation_timeout_seconds=args.operation_timeout_seconds,
            application_clients=application_clients,
        )
    if args.audio_mode == "stream":
        app = LiveMediaStreamingApplication(run_id="validation", runtime=runtime)
        report = app.validate(
            audio_mode=args.audio_mode,
            streaming_profile=profile,
            source_adapter="runtime_preflight",
            require_stream_entrypoint=True,
        )
    print(json.dumps(report.as_dict(), sort_keys=True))
    if not report.ok:
        _close_runtime(runtime)
        return 2
    pipeline_factory = (
        make_offline_pipeline_factory() if args.offline_fixture_host else None
    )
    jsonl_sink = _JsonlEventSink(args.jsonl_output)
    try:
        if args.audio_mode == "stream":
            result = _run_async(
                run_streaming_source_application(
                    run_id="live-media-cli",
                    source=args.source,
                    video_workflow=workflow,
                    runtime=runtime,
                    streaming_profile=profile,
                    session_dir=Path(".livepeer-live-media"),
                    stream_driver=stream_driver,
                    stream_inputs={
                        "operation_timeout_seconds": args.stream_operation_timeout_seconds,
                    },
                    max_duration_seconds=args.max_duration_seconds,
                    max_video_height=args.max_video_height,
                    pipeline_factory=pipeline_factory,
                    on_event=jsonl_sink.emit,
                    registry=_registry_for_source(args.source),
                )
            )
            jsonl_sink.write_result_events_if_unused(result.events)
        elif args.audio_mode == "windowed":
            assert audio_workflow is not None
            result = _run_async(
                run_windowed_source_application(
                    config=meeting_config,
                    video_workflow=workflow,
                    audio_workflow=audio_workflow,
                    runtime=runtime,
                    pipeline_factory=pipeline_factory,
                    on_event=jsonl_sink.emit,
                )
            )
            jsonl_sink.write_result_events_if_unused(result.events)
        else:
            raise LiveMediaApplicationError(
                "audio-mode off validation is available; execution requires a video-only application policy"
            )
    finally:
        jsonl_sink.close()
    return 0


class _JsonlEventSink:
    def __init__(self, output: str) -> None:
        self._path = None if output == "-" else Path(output)
        self._stream: Any = None
        self._emitted = 0

    @property
    def emitted(self) -> int:
        return self._emitted

    def emit(self, event: Any) -> None:
        # Stream-mode JSONL preserves callback arrival order. The returned
        # result may be timeline-normalized later for in-process callers.
        line = event_to_jsonl(event)
        if self._stream is None:
            if self._path is None:
                print(line, flush=True)
            else:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._stream = self._path.open("w", encoding="utf-8", buffering=1)
                self._stream.write(f"{line}\n")
                self._stream.flush()
        else:
            self._stream.write(f"{line}\n")
            self._stream.flush()
        self._emitted += 1

    def write_result_events_if_unused(self, events: Sequence[Any]) -> None:
        if self._emitted:
            return
        for event in events:
            self.emit(event)

    def close(self) -> None:
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.close()
            self._stream = None


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        load_project_dotenv(args.env_file)
        return int(args.func(args))
    except DotenvLoadError as exc:
        parser.exit(2, f"{parser.prog}: error: {exc}\n")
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
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return parsed


def _run_async(awaitable: Any) -> Any:
    import asyncio

    return asyncio.run(awaitable)


def _close_runtime(runtime: Any) -> None:
    close = getattr(runtime, "aclose", None)
    if callable(close):
        _run_async(close())
        return
    close = getattr(runtime, "close", None)
    if callable(close):
        close()


__all__ = ["build_parser", "cmd_live_media", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
