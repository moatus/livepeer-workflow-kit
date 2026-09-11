"""Optional true-streaming audio coordinator for synchronized live media."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import inspect
import json
import math
from pathlib import Path
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Literal, Mapping, Sequence

from livepeer_roboflow.capabilities.audio_transcription import (
    GATEWAY_AUDIO_CHANNELS,
    GATEWAY_AUDIO_SAMPLE_RATE,
)
from livepeer_roboflow.capabilities.streaming import CapabilityStream
from livepeer_roboflow.cli_contract import redact
from livepeer_roboflow.ingest import (
    AudioFrame,
    AudioPort,
    MediaSelectionPolicy,
    MediaSession,
    MediaStatus,
    MediaTimeline,
    RoboflowVideoBinding,
    SourceContext,
    SourceResolutionError,
    VideoPort,
    default_registry,
    normalize_source_error_payload,
    source_error_suggested_fix,
)
from livepeer_roboflow.runtime import (
    create_streaming_capability_driver,
    resolve_streaming_capability_profile,
)

from .bounded_audio import (
    PipelineFactory,
    SCHEMA_VERSION,
    StatusUpdateHandler,
    TimelineEvent,
    _run_to_thread_until_complete,
    _start_pipeline_with_runtime,
    _terminate_and_join_pipeline,
)

AudioMode = Literal["windowed", "stream", "off"]
StreamEventHandler = Callable[[TimelineEvent], None]
StreamFactory = Callable[
    ["StreamingAudioProfile", AudioFrame],
    Awaitable["CapabilityStream"] | "CapabilityStream",
]

DEFAULT_STREAM_CAPABILITY = "audio.diarized_transcription.stream"
DEFAULT_STREAM_PROFILE = "livepeer.audio-diarized-transcription.websocket@v1"
DEFAULT_STREAM_APPLICATION = "moatus/audio-diarized-transcription-stream"


@dataclass(frozen=True)
class StreamingAudioProfile:
    """Side-effect-free executable profile decision for audio-mode=stream."""

    profile_id: str = DEFAULT_STREAM_PROFILE
    capability: str = DEFAULT_STREAM_CAPABILITY
    application: str = DEFAULT_STREAM_APPLICATION
    connection_type: str = "persistent_websocket"
    provider: str = "gateway_sdk"
    profile_available: bool = True
    connector_available: bool = True
    spend_controls_available: bool = True
    executable: bool = True
    requested_max_price_wei: int | None = None
    reason: str = "reviewed persistent WebSocket profile is executable"
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "capability": self.capability,
            "application": self.application,
            "connection_type": self.connection_type,
            "provider": self.provider,
            "profile_available": self.profile_available,
            "connector_available": self.connector_available,
            "spend_controls_available": self.spend_controls_available,
            "executable": self.executable,
            "requested_max_price_wei": self.requested_max_price_wei,
            "reason": self.reason,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class LiveMediaValidationReport:
    ok: bool
    audio_mode: AudioMode
    video_host: str
    audio_style: str
    source_adapter: str
    video_binding: Mapping[str, Any]
    streaming_profile: Mapping[str, Any] | None
    spend_policy: Mapping[str, Any]
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "audio_mode": self.audio_mode,
            "video_host": self.video_host,
            "audio_style": self.audio_style,
            "source_adapter": self.source_adapter,
            "video_binding": dict(self.video_binding),
            "streaming_profile": (
                dict(self.streaming_profile) if self.streaming_profile else None
            ),
            "spend_policy": dict(self.spend_policy),
            "reason": self.reason,
        }


@dataclass(frozen=True)
class StreamingAudioRunResult:
    events: tuple[TimelineEvent, ...]
    predictions: tuple[Mapping[str, Any], ...]
    validation: LiveMediaValidationReport


class LiveMediaApplicationError(RuntimeError):
    """Stable optional-application lifecycle failure."""


class LiveMediaStreamingApplication:
    """Coordinate one source, one stock video host, and streaming audio sessions."""

    def __init__(
        self,
        *,
        run_id: str,
        runtime: Any,
        stream_factory: StreamFactory | None = None,
        stream_driver: Any = None,
        stream_inputs: Mapping[str, Any] | None = None,
        load_livepeer_plugin: bool = True,
        extra_bundles: Sequence[Any] = (),
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.run_id = str(run_id)
        self.runtime = runtime
        self.stream_factory = stream_factory
        self.stream_driver = stream_driver
        self.stream_inputs = dict(stream_inputs or {})
        self.load_livepeer_plugin = load_livepeer_plugin
        self.extra_bundles = tuple(extra_bundles)
        self.environ = dict(environ) if environ is not None else None
        self._closed = False
        self._paid_work_started = False
        self._audio_style: AudioMode = "stream"
        self.opened_stream_count = 0

    def validate(
        self,
        *,
        audio_mode: AudioMode,
        streaming_profile: StreamingAudioProfile,
        video_binding: Mapping[str, Any] | None = None,
        source_adapter: str = "unknown",
        require_stream_entrypoint: bool = False,
    ) -> LiveMediaValidationReport:
        resolved_profile = self._resolved_profile(streaming_profile)
        profile = resolved_profile.as_dict()
        ok = True
        reason = "validated"
        if audio_mode != "stream":
            ok = False
            reason = "Phase 5 true-streaming lifecycle requires audio-mode=stream"
        elif not resolved_profile.profile_available:
            ok = False
            reason = "reviewed streaming profile is unavailable"
        elif resolved_profile.connection_type not in {
            "persistent_websocket",
            "trickle_session",
        }:
            ok = False
            reason = "selected connection is not an executable audio stream family"
        elif not resolved_profile.connector_available:
            ok = False
            reason = "application protocol connector is unavailable"
        elif not resolved_profile.spend_controls_available:
            ok = False
            reason = "requested spend controls are unavailable"
        elif not resolved_profile.executable:
            ok = False
            reason = resolved_profile.reason or "streaming profile is unavailable"
        elif require_stream_entrypoint and not self._has_stream_entrypoint():
            ok = False
            reason = (
                "runtime does not expose a persistent streaming capability entrypoint"
            )
        return LiveMediaValidationReport(
            ok=ok,
            audio_mode=audio_mode,
            video_host="stock_inference_pipeline",
            audio_style="persistent_capability_stream",
            source_adapter=source_adapter,
            video_binding=dict(video_binding or {"mode": "producer"}),
            streaming_profile=profile,
            spend_policy={
                "provider": resolved_profile.provider,
                "max_price_wei": resolved_profile.requested_max_price_wei,
                "spend_controls_available": resolved_profile.spend_controls_available,
            },
            reason=reason,
        )

    def _has_stream_entrypoint(self) -> bool:
        if self.stream_factory is not None:
            return True
        return callable(getattr(self.runtime, "open_stream", None))

    def _resolved_profile(
        self,
        streaming_profile: StreamingAudioProfile,
    ) -> StreamingAudioProfile:
        status = resolve_streaming_capability_profile(
            capability=streaming_profile.capability,
            profile_id=streaming_profile.profile_id,
            application=streaming_profile.application,
            provider=streaming_profile.provider,
            requested_max_price_wei=streaming_profile.requested_max_price_wei,
            extra_bundles=self.extra_bundles,
            environ=self.environ,
        )
        values = status.as_dict()
        profile_available = (
            streaming_profile.profile_available and bool(values["profile_available"])
        )
        connector_available = (
            streaming_profile.connector_available and bool(values["connector_available"])
        )
        spend_controls_available = (
            streaming_profile.spend_controls_available
            and bool(values["spend_controls_available"])
        )
        executable = (
            streaming_profile.executable
            and bool(values["executable"])
            and profile_available
            and connector_available
            and spend_controls_available
        )
        reason = str(values.get("reason") or streaming_profile.reason)
        if not streaming_profile.profile_available:
            reason = "reviewed streaming profile is unavailable"
        elif not streaming_profile.connector_available:
            reason = "application protocol connector is unavailable"
        elif not streaming_profile.spend_controls_available:
            reason = "requested spend controls are unavailable"
        return StreamingAudioProfile(
            profile_id=str(values.get("profile_id") or streaming_profile.profile_id),
            capability=str(values.get("capability") or streaming_profile.capability),
            application=str(values.get("application") or streaming_profile.application),
            connection_type=str(
                values.get("connection_type") or streaming_profile.connection_type
            ),
            provider=str(values.get("provider") or streaming_profile.provider),
            profile_available=profile_available,
            connector_available=connector_available,
            spend_controls_available=spend_controls_available,
            executable=executable,
            requested_max_price_wei=streaming_profile.requested_max_price_wei,
            reason=reason,
            metadata={
                **dict(streaming_profile.metadata),
                "resolved": dict(values),
            },
        )

    async def run_beside_inference_pipeline(
        self,
        *,
        video_port: VideoPort,
        video_workflow: Mapping[str, Any],
        audio_port: AudioPort,
        timeline: MediaTimeline,
        streaming_profile: StreamingAudioProfile,
        audio_mode: AudioMode = "stream",
        video_input_entries: Sequence[str] = (),
        image_input_name: str = "image",
        video_metadata_input_name: str = "video_metadata",
        max_fps: float | int | None = None,
        pipeline_factory: PipelineFactory | None = None,
        video_binding: RoboflowVideoBinding | None = None,
        status_update_handlers: Sequence[StatusUpdateHandler] = (),
        media_statuses: AsyncIterator[MediaStatus] | None = None,
        min_video_predictions: int = 0,
        video_settle_timeout_seconds: float = 5.0,
        on_event: StreamEventHandler | None = None,
    ) -> StreamingAudioRunResult:
        binding = (video_binding or RoboflowVideoBinding()).bind(video_port)
        validation = self.validate(
            audio_mode=audio_mode,
            streaming_profile=streaming_profile,
            video_binding={
                "mode": binding.mode,
                "selected_before_execution": binding.selected_before_execution,
            },
            source_adapter="typed_media_session",
            require_stream_entrypoint=True,
        )
        if not validation.ok:
            raise LiveMediaApplicationError(validation.reason)

        events: list[TimelineEvent] = []
        predictions: list[Mapping[str, Any]] = []
        event_lock = asyncio.Lock()
        loop = asyncio.get_running_loop()
        status_queue: asyncio.Queue[MediaStatus] = asyncio.Queue()
        scheduled_events: set[asyncio.Future[TimelineEvent]] = set()
        pipeline: Any = None
        pipeline_holder: dict[str, Any] = {}

        async def emit(
            event_type: str,
            *,
            source_id: str,
            discontinuity_id: int,
            start_ns: int | None,
            end_ns: int | None,
            state: str,
            payload: Mapping[str, Any],
        ) -> TimelineEvent:
            async with event_lock:
                event = TimelineEvent(
                    schema_version=SCHEMA_VERSION,
                    run_id=self.run_id,
                    source_id=source_id,
                    timeline_id=timeline.timeline_id,
                    discontinuity_id=discontinuity_id,
                    event_sequence=len(events),
                    event_type=event_type,
                    start_ns=start_ns,
                    end_ns=end_ns,
                    state=state,
                    payload=redact(deepcopy(dict(payload))),
                )
                events.append(event)
            if on_event is not None:
                on_event(event)
            return event

        def schedule_event(coro: Awaitable[TimelineEvent]) -> None:
            future = asyncio.run_coroutine_threadsafe(coro, loop)
            scheduled_events.add(future)

        async def wait_scheduled_events() -> None:
            if not scheduled_events:
                return
            await asyncio.gather(
                *(asyncio.wrap_future(future) for future in tuple(scheduled_events))
            )

        def on_prediction(prediction: Any, frame: Any) -> None:
            enriched = redact(binding.enrich_prediction(prediction, frame))
            predictions.append(deepcopy(dict(enriched)))
            schedule_event(
                emit(
                    "visual.prediction",
                    source_id=str(enriched.get("source_id") or video_port.source_id),
                    discontinuity_id=int(enriched.get("discontinuity_id") or 0),
                    start_ns=_optional_int(enriched.get("start_ns")),
                    end_ns=_optional_int(enriched.get("end_ns")),
                    state="final",
                    payload={"roboflow": enriched},
                )
            )

        def on_media_status(status: MediaStatus) -> None:
            schedule_event(_media_status_event(self.run_id, timeline, status, emit))

        binding._media_status_handler = on_media_status
        audio_task: asyncio.Task[None] | None = None
        session_status_task: asyncio.Task[None] | None = None
        resolved_profile = self._resolved_profile(streaming_profile)
        try:
            if media_statuses is not None:
                session_status_task = asyncio.create_task(
                    self._drain_media_statuses(
                        media_statuses=media_statuses,
                        status_queue=status_queue,
                        emit=emit,
                    )
                )
            audio_task = asyncio.create_task(
                self._run_audio_streams(
                    audio_port=audio_port,
                    streaming_profile=resolved_profile,
                    status_queue=status_queue,
                    emit=emit,
                )
            )
            await asyncio.sleep(0)
            if audio_task.done():
                await audio_task
            pipeline = await _run_to_thread_until_complete(
                _start_pipeline_with_runtime,
                workflow=video_workflow,
                source=binding.video_reference,
                runtime=self.runtime,
                on_prediction=on_prediction,
                input_entries=video_input_entries,
                image_input_name=image_input_name,
                video_metadata_input_name=video_metadata_input_name,
                max_fps=max_fps,
                load_livepeer_plugin=self.load_livepeer_plugin,
                pipeline_factory=pipeline_factory,
                status_update_handlers=(
                    binding.status_update_handler,
                    *tuple(status_update_handlers),
                ),
                pipeline_holder=pipeline_holder,
            )
            await audio_task
            if session_status_task is not None:
                await session_status_task
            await _wait_for_predictions(
                predictions,
                minimum=min_video_predictions,
                timeout_seconds=video_settle_timeout_seconds,
            )
        finally:
            if audio_task is not None and not audio_task.done():
                audio_task.cancel()
            if audio_task is not None:
                await asyncio.gather(audio_task, return_exceptions=True)
            if session_status_task is not None and not session_status_task.done():
                session_status_task.cancel()
            if session_status_task is not None:
                await asyncio.gather(session_status_task, return_exceptions=True)
            pipeline_to_close = pipeline or pipeline_holder.get("pipeline")
            if pipeline_to_close is not None:
                await _run_to_thread_until_complete(
                    _terminate_and_join_pipeline,
                    pipeline_to_close,
                )
            await wait_scheduled_events()
            await self.aclose()
        return StreamingAudioRunResult(
            events=_normalized_event_order(events),
            predictions=tuple(predictions),
            validation=validation,
        )

    async def _drain_media_statuses(
        self,
        *,
        media_statuses: AsyncIterator[MediaStatus],
        status_queue: asyncio.Queue[MediaStatus],
        emit: Callable[..., Awaitable[TimelineEvent]],
    ) -> None:
        async for status in media_statuses:
            await emit(
                status.event_type,
                source_id=status.source_id,
                discontinuity_id=status.discontinuity_id,
                start_ns=status.start_ns,
                end_ns=status.end_ns,
                state="final" if status.event_type != "media.error" else "error",
                payload=_media_status_payload(status),
            )
            if _status_rotates_audio_stream(status):
                status_queue.put_nowait(status)

    async def _run_audio_streams(
        self,
        *,
        audio_port: AudioPort,
        streaming_profile: StreamingAudioProfile,
        status_queue: asyncio.Queue[MediaStatus],
        emit: Callable[..., Awaitable[TimelineEvent]],
    ) -> None:
        current_stream: CapabilityStream | None = None
        current_events_task: asyncio.Task[None] | None = None
        current_discontinuity_id: int | None = None
        anchor_ns: int | None = None

        async def close_current(*, finish: bool) -> None:
            nonlocal current_stream, current_events_task, anchor_ns
            stream = current_stream
            if stream is None:
                return
            current_stream = None
            try:
                if finish:
                    await stream.finish()
            finally:
                await stream.aclose()
                if current_events_task is not None:
                    await asyncio.gather(current_events_task, return_exceptions=True)
                    current_events_task = None
                anchor_ns = None

        async def drain_statuses() -> None:
            nonlocal current_discontinuity_id
            while True:
                try:
                    status = status_queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                if _status_rotates_audio_stream(status):
                    new_discontinuity_id = int(
                        status.metadata.get("new_discontinuity_id")
                        or status.discontinuity_id
                    )
                    if (
                        current_discontinuity_id is not None
                        and new_discontinuity_id <= current_discontinuity_id
                    ):
                        continue
                    await close_current(finish=True)
                    current_discontinuity_id = new_discontinuity_id

        try:
            async for frame in audio_port.frames():
                await drain_statuses()
                if current_discontinuity_id is None:
                    current_discontinuity_id = frame.discontinuity_id
                if frame.discontinuity_id != current_discontinuity_id:
                    previous = current_discontinuity_id
                    await close_current(finish=True)
                    current_discontinuity_id = frame.discontinuity_id
                    await emit(
                        "media.discontinuity",
                        source_id=frame.source_id,
                        discontinuity_id=frame.discontinuity_id,
                        start_ns=frame.start_ns,
                        end_ns=frame.start_ns,
                        state="final",
                        payload={
                            "reason": "audio_frame_discontinuity",
                            "previous_discontinuity_id": previous,
                            "new_discontinuity_id": frame.discontinuity_id,
                        },
                    )
                if current_stream is None:
                    current_stream = await self._open_stream(streaming_profile, frame)
                    self.opened_stream_count += 1
                    anchor_ns = frame.start_ns
                    current_events_task = asyncio.create_task(
                        self._consume_stream_events(
                            stream=current_stream,
                            source_id=frame.source_id,
                            discontinuity_id=frame.discontinuity_id,
                            anchor_ns=anchor_ns,
                            emit=emit,
                        )
                    )
                await current_stream.send(frame)
            await drain_statuses()
            await close_current(finish=True)
        except BaseException:
            await close_current(finish=False)
            raise

    async def _open_stream(
        self,
        profile: StreamingAudioProfile,
        first_frame: AudioFrame,
    ) -> CapabilityStream:
        if self._audio_style != "stream":
            raise LiveMediaApplicationError(
                "audio execution style changed after validation"
            )
        if self.stream_factory is not None:
            stream = self.stream_factory(profile, first_frame)
            if inspect.isawaitable(stream):
                stream = await stream
            self._paid_work_started = True
            return stream
        open_stream = getattr(self.runtime, "open_stream", None)
        if not callable(open_stream):
            raise LiveMediaApplicationError(
                "runtime does not expose a persistent streaming capability entrypoint"
            )
        driver = self.stream_driver
        if driver is None:
            driver = create_streaming_capability_driver(
                capability=profile.capability,
                profile_id=profile.profile_id,
                application=profile.application,
                extra_bundles=self.extra_bundles,
                environ=self.environ,
            )
        stream = open_stream(
            driver,
            {
                **self.stream_inputs,
                "profile_id": profile.profile_id,
                "capability": profile.capability,
                "application": profile.application,
                "connection_type": profile.connection_type,
                "expected_sample_rate": GATEWAY_AUDIO_SAMPLE_RATE,
                "expected_channels": GATEWAY_AUDIO_CHANNELS,
                "sample_rate": first_frame.sample_rate,
                "channels": first_frame.channels,
                "sample_format": first_frame.sample_format,
            },
        )
        if inspect.isawaitable(stream):
            stream = await stream
        self._paid_work_started = True
        return stream

    async def _consume_stream_events(
        self,
        *,
        stream: CapabilityStream,
        source_id: str,
        discontinuity_id: int,
        anchor_ns: int,
        emit: Callable[..., Awaitable[TimelineEvent]],
    ) -> None:
        async for event in stream.events():
            projected = _project_stream_event(
                event,
                source_id=source_id,
                discontinuity_id=discontinuity_id,
                anchor_ns=anchor_ns,
            )
            await emit(**projected)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        closer = getattr(self.runtime, "aclose", None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result
            return
        close = getattr(self.runtime, "close", None)
        if callable(close):
            close()


async def run_streaming_source_application(
    *,
    run_id: str,
    source: str,
    video_workflow: Mapping[str, Any],
    runtime: Any,
    streaming_profile: StreamingAudioProfile,
    session_dir: str | Path,
    stream_factory: StreamFactory | None = None,
    stream_driver: Any = None,
    stream_inputs: Mapping[str, Any] | None = None,
    max_duration_seconds: float | None = None,
    max_video_height: int | None = None,
    pipeline_factory: PipelineFactory | None = None,
    on_event: StreamEventHandler | None = None,
    source_id: str = "source",
    video_binding: RoboflowVideoBinding | None = None,
    extra_bundles: Sequence[Any] = (),
    environ: Mapping[str, str] | None = None,
    registry: Any = None,
) -> StreamingAudioRunResult:
    duration_limit = _validated_max_duration(max_duration_seconds)
    video_height_limit = _validated_max_video_height(max_video_height)
    app = LiveMediaStreamingApplication(
        run_id=run_id,
        runtime=runtime,
        stream_factory=stream_factory,
        stream_driver=stream_driver,
        stream_inputs=stream_inputs,
        extra_bundles=extra_bundles,
        environ=environ,
    )
    validation = app.validate(
        audio_mode="stream",
        streaming_profile=streaming_profile,
        source_adapter="pending_preflight",
        require_stream_entrypoint=True,
    )
    if not validation.ok:
        raise LiveMediaApplicationError(validation.reason)
    registry = registry or default_registry()
    context = SourceContext(
        session_id=run_id,
        session_dir=Path(session_dir),
        source_id=source_id,
        timebase={
            "kind": "media",
            "timeline_id": run_id,
            "origin_utc": "2026-08-23T00:00:00Z",
        },
    )
    source_policy = MediaSelectionPolicy(
        mode="auto",
        require_video=True,
        require_audio=True,
        max_height=video_height_limit,
        max_duration_seconds=(
            max(1, int(duration_limit))
            if duration_limit is not None
            else None
        ),
    )
    try:
        session = registry.open_media_session(
            source,
            session_id=context.session_id,
            session_dir=context.session_dir,
            source_id=context.source_id,
            timebase=context.timebase,
            source_policy=source_policy,
        )
    except SourceResolutionError as exc:
        if on_event is not None:
            on_event(source_resolution_error_event(run_id, source_id, context, exc))
        raise LiveMediaApplicationError(_source_error_message(exc)) from None
    duration_task: asyncio.Task[None] | None = None
    try:
        if session.video is None or session.audio is None:
            exc = SourceResolutionError(
                "streaming live-media command requires one synchronized audio/video source",
                code="source_no_compatible_rendition",
            )
            if on_event is not None:
                on_event(source_resolution_error_event(run_id, source_id, context, exc))
            raise LiveMediaApplicationError(
                "streaming live-media command requires one synchronized audio/video source"
            )
        if duration_limit is not None:
            duration_task = asyncio.create_task(
                _close_media_session_after(
                    session,
                    max_duration_seconds=duration_limit,
                )
            )
        return await app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=video_workflow,
            audio_port=session.audio,
            timeline=session.timeline,
            streaming_profile=streaming_profile,
            pipeline_factory=pipeline_factory,
            video_binding=video_binding,
            media_statuses=session.status,
            min_video_predictions=1,
            on_event=on_event,
        )
    finally:
        if duration_task is not None and not duration_task.done():
            duration_task.cancel()
        if duration_task is not None:
            await asyncio.gather(duration_task, return_exceptions=True)
        await session.aclose()


async def _close_media_session_after(
    session: MediaSession,
    *,
    max_duration_seconds: float,
) -> None:
    duration = _validated_max_duration(max_duration_seconds)
    assert duration is not None
    await asyncio.sleep(duration)
    await session.aclose()


def _validated_max_duration(value: float | None) -> float | None:
    if value is None:
        return None
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or value <= 0
    ):
        raise LiveMediaApplicationError("max duration must be a positive finite number")
    return float(value)


def _validated_max_video_height(value: int | None) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise LiveMediaApplicationError("max video height must be a positive integer")
    return value


def source_resolution_error_event(
    run_id: str,
    source_id: str,
    context: SourceContext,
    exc: SourceResolutionError,
) -> TimelineEvent:
    return TimelineEvent(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        source_id=source_id,
        timeline_id=str(context.timebase.get("timeline_id") or run_id),
        discontinuity_id=0,
        event_sequence=0,
        event_type="media.error",
        start_ns=None,
        end_ns=None,
        state="error",
        payload=redact(
            {
                "message": _source_error_message(exc),
                "error_code": exc.code,
                "suggested_fix": source_error_suggested_fix(exc.code),
            }
        ),
    )


def _source_error_message(exc: SourceResolutionError) -> str:
    code = str(exc.code or "source_resolution_failed")
    if code == "source_resolver_unavailable":
        return "platform source resolver is unavailable"
    if code == "source_unsupported":
        return "source is not supported by the live-media application"
    if code == "source_no_compatible_rendition":
        return "source has no compatible synchronized audio/video rendition"
    if code == "source_download_limit_exceeded":
        return "finite platform source exceeded the requested acquisition limit"
    if code == "source_access_denied":
        return "platform source access was denied"
    if code == "source_drm_unsupported":
        return "platform source requires unsupported protected playback"
    if code == "source_refresh_failed":
        return "live platform source refresh failed"
    if code == "source_open_failed":
        return "source could not be opened"
    return "source resolution failed"


def event_to_jsonl(event: TimelineEvent) -> str:
    row = event.as_dict()
    payload = row.get("payload")
    if isinstance(payload, Mapping):
        row["payload"] = normalize_source_error_payload(payload)
    return json.dumps(
        row,
        sort_keys=True,
        separators=(",", ":"),
        default=_jsonl_default,
    )


def write_jsonl_events(path: str | Path, events: Sequence[TimelineEvent]) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        "".join(f"{event_to_jsonl(event)}\n" for event in events),
        encoding="utf-8",
    )


async def _media_status_event(
    run_id: str,
    timeline: MediaTimeline,
    status: MediaStatus,
    emit: Callable[..., Awaitable[TimelineEvent]],
) -> TimelineEvent:
    del run_id
    return await emit(
        status.event_type,
        source_id=status.source_id,
        discontinuity_id=status.discontinuity_id,
        start_ns=status.start_ns,
        end_ns=status.end_ns,
        state="final" if status.event_type != "media.error" else "error",
        payload=_media_status_payload(status),
    )


def _media_status_payload(status: MediaStatus) -> dict[str, Any]:
    return normalize_source_error_payload(
        {
            "message": status.message,
            "status_sequence": status.sequence,
            **dict(status.metadata),
        }
    )


def _status_rotates_audio_stream(status: MediaStatus) -> bool:
    if status.event_type != "media.gap":
        return False
    reason = str(status.metadata.get("reason") or "")
    return reason in {"spool_exhausted", "spool_write_failed", "audio_gap"}


def _project_stream_event(
    event: Mapping[str, Any],
    *,
    source_id: str,
    discontinuity_id: int,
    anchor_ns: int,
) -> dict[str, Any]:
    event_type = str(event.get("event_type") or event.get("type") or "").strip()
    if not event_type:
        event_type = "audio.stream.event"
    payload = deepcopy(
        dict(
            event.get("payload")
            if isinstance(event.get("payload"), Mapping)
            else event
        )
    )
    provider_metadata = payload.pop("provider_metadata", None)
    if isinstance(provider_metadata, Mapping):
        payload["provider"] = dict(provider_metadata)
    start_ns = _event_time_ns(event, "start_ns", "start", "start_seconds", anchor_ns)
    end_ns = _event_time_ns(event, "end_ns", "end", "end_seconds", anchor_ns)
    if end_ns is None and event_type == "transcript.session.finished":
        duration = event.get("duration_seconds")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool):
            end_ns = anchor_ns + int(float(duration) * 1_000_000_000)
    final = event.get("is_final", event.get("final"))
    if final is None:
        final = payload.get("is_final", payload.get("final"))
    if event_type == "transcript.session.finished":
        final = True
    state = "final" if final is True else "provisional"
    return {
        "event_type": event_type,
        "source_id": str(event.get("source_id") or source_id),
        "discontinuity_id": discontinuity_id,
        "start_ns": start_ns,
        "end_ns": end_ns,
        "state": state,
        "payload": payload,
    }


def _event_time_ns(
    event: Mapping[str, Any],
    ns_key: str,
    seconds_key: str,
    alternate_seconds_key: str,
    anchor_ns: int,
) -> int | None:
    direct = _optional_int(event.get(ns_key))
    if direct is not None:
        return direct
    value = event.get(seconds_key, event.get(alternate_seconds_key))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return anchor_ns + int(float(value) * 1_000_000_000)


def _optional_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _jsonl_default(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
            return value.isoformat().replace("+00:00", "Z")
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _normalized_event_order(events: Sequence[TimelineEvent]) -> tuple[TimelineEvent, ...]:
    ordered = sorted(events, key=_event_sort_key)
    return tuple(
        TimelineEvent(
            schema_version=event.schema_version,
            run_id=event.run_id,
            source_id=event.source_id,
            timeline_id=event.timeline_id,
            discontinuity_id=event.discontinuity_id,
            event_sequence=sequence,
            event_type=event.event_type,
            start_ns=event.start_ns,
            end_ns=event.end_ns,
            state=event.state,
            payload=deepcopy(dict(event.payload)),
        )
        for sequence, event in enumerate(ordered)
    )


def _event_sort_key(event: TimelineEvent) -> tuple[int, int, int, int]:
    terminal_rank = 1
    if event.event_type == "media.started":
        terminal_rank = 0
    elif (
        event.event_type == "media.error"
        and event.start_ns is None
        and event.end_ns is None
    ):
        terminal_rank = 2
    if event.event_type in {"media.ended", "media.closed"}:
        terminal_rank = 3
    elif event.event_type == "media.summary":
        terminal_rank = 4
    timeline_ns = event.start_ns if event.start_ns is not None else event.end_ns
    if timeline_ns is None:
        timeline_ns = -1
    return (
        terminal_rank,
        int(timeline_ns),
        _event_order(event.event_type),
        event.event_sequence,
    )


def _event_order(event_type: str) -> int:
    return {
        "media.started": 0,
        "media.discontinuity": 1,
        "media.gap": 2,
        "visual.prediction": 3,
        "audio.window.completed": 4,
        "session.snapshot": 5,
        "audio.frame.received": 6,
        "speaker.update": 7,
        "transcript.segment": 8,
        "transcript.session.finished": 9,
        "media.ended": 10,
        "media.summary": 11,
    }.get(event_type, 50)


async def _wait_for_predictions(
    predictions: Sequence[Mapping[str, Any]],
    *,
    minimum: int,
    timeout_seconds: float,
) -> None:
    if minimum <= 0:
        return
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    while len(predictions) < minimum and time.monotonic() < deadline:
        await asyncio.sleep(0.02)


__all__ = [
    "CapabilityStream",
    "LiveMediaApplicationError",
    "LiveMediaStreamingApplication",
    "LiveMediaValidationReport",
    "StreamingAudioProfile",
    "StreamingAudioRunResult",
    "event_to_jsonl",
    "run_streaming_source_application",
    "source_resolution_error_event",
    "write_jsonl_events",
]
