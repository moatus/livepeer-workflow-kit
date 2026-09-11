"""Meeting-flow configuration and offline fixtures for the optional app."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence
from urllib.parse import SplitResult, urlsplit, urlunsplit

from livepeer_roboflow.cli_contract import redact
from livepeer_roboflow.ingest import (
    AudioFrame,
    AudioWindowPolicy,
    MediaSelectionPolicy,
    MediaStatus,
    RoboflowVideoBinding,
    SourceContext,
    SourceResolutionError,
    SourceAdapterRegistry,
    SyntheticAvAdapter,
    default_registry,
    normalize_source_error_payload,
)

from .bounded_audio import (
    BoundedAudioConsumerResult,
    LiveMediaWindowedApplication,
    SCHEMA_VERSION,
    TimelineEvent,
)
from .streaming_audio import (
    LiveMediaApplicationError,
    StreamingAudioProfile,
    StreamingAudioRunResult,
    run_streaming_source_application,
    source_resolution_error_event,
)


@dataclass(frozen=True)
class MeetingFlowConfig:
    """Pure user configuration for optional meeting composition."""

    source: str
    video_workflow_path: Path
    audio_mode: str = "windowed"
    audio_workflow_path: Path | None = None
    provider: str = "gateway_sdk"
    run_id: str = "meeting-fixture"
    session_dir: Path = Path(".livepeer-live-media")
    jsonl_output: Path | None = None
    window_duration_seconds: float = 0.08
    window_overlap_seconds: float = 0.0
    max_audio_concurrency: int = 1
    fake_capability_client: bool = False
    streaming_profile: StreamingAudioProfile = field(default_factory=StreamingAudioProfile)

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "video_workflow_path": str(self.video_workflow_path),
            "audio_mode": self.audio_mode,
            "audio_workflow_path": (
                str(self.audio_workflow_path) if self.audio_workflow_path else None
            ),
            "provider": self.provider,
            "run_id": self.run_id,
            "session_dir": str(self.session_dir),
            "jsonl_output": str(self.jsonl_output) if self.jsonl_output else None,
            "window_duration_seconds": self.window_duration_seconds,
            "window_overlap_seconds": self.window_overlap_seconds,
            "max_audio_concurrency": self.max_audio_concurrency,
            "fake_capability_client": self.fake_capability_client,
            "streaming_profile": self.streaming_profile.as_dict(),
        }


@dataclass(frozen=True)
class MeetingValidationReport:
    ok: bool
    config: Mapping[str, Any]
    video_host: str
    audio_style: str
    source_adapter: str
    video_binding: Mapping[str, Any]
    audio_capability: Mapping[str, Any] | None
    spend_policy: Mapping[str, Any]
    composition_layer: str
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "config": deepcopy(dict(self.config)),
            "video_host": self.video_host,
            "audio_style": self.audio_style,
            "source_adapter": self.source_adapter,
            "video_binding": dict(self.video_binding),
            "audio_capability": (
                dict(self.audio_capability) if self.audio_capability else None
            ),
            "spend_policy": dict(self.spend_policy),
            "composition_layer": self.composition_layer,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class MeetingRunResult:
    events: tuple[TimelineEvent, ...]
    predictions: tuple[Mapping[str, Any], ...]
    validation: MeetingValidationReport


class FakeCapabilityRuntime:
    """Local fake capability client for credential-free fixture runs."""

    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self.stream_calls: list[Mapping[str, Any]] = []
        self.close_count = 0

    async def execute_capability(
        self,
        capability_id: str,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        self.calls.append(deepcopy(dict(inputs)))
        path = Path(str(inputs.get("audio_path") or ""))
        sequence = _window_sequence_from_path(path)
        text = "click" if sequence == 1 else "silence"
        start = sequence * 0.08
        end = start + 0.08
        return {
            "status": "completed",
            "data": {
                "text": text,
                "segments": [
                    {
                        "event_type": "transcript.segment",
                        "start": start,
                        "end": end,
                        "speaker": "speaker-1",
                        "text": text,
                    }
                ],
                "chunks": [
                    {
                        "event_type": "transcript.segment",
                        "start": start,
                        "end": end,
                        "speaker": "speaker-1",
                        "text": text,
                    }
                ],
            },
            "usage": {"calls": 1, "fake": True},
            "events": [],
            "provider_metadata": {"provider": "fake", "offline": True},
        }

    async def open_stream(
        self,
        driver: Any,
        inputs: Mapping[str, Any],
    ) -> FakeStreamingAudioStream:
        """Open a persistent fake stream without credentials or provider work."""

        self.stream_calls.append(
            {
                "driver_id": str(getattr(driver, "driver_id", "")),
                "inputs": deepcopy(dict(inputs)),
            }
        )
        return FakeStreamingAudioStream()

    async def aclose(self) -> None:
        self.close_count += 1


class FakeStreamingAudioStream:
    """Spec 004-shaped fake stream used by offline parity tests."""

    def __init__(self) -> None:
        self.sent: list[AudioFrame] = []
        self.finish_count = 0
        self.close_count = 0
        self._queue: asyncio.Queue[Mapping[str, Any] | None] = asyncio.Queue()

    async def send(self, item: Any) -> None:
        if not isinstance(item, AudioFrame):
            raise TypeError("fake streaming audio expects AudioFrame items")
        self.sent.append(item)
        relative_start = (item.start_ns - self.sent[0].start_ns) / 1_000_000_000
        relative_end = (item.end_ns - self.sent[0].start_ns) / 1_000_000_000
        text = "click" if item.metadata.get("fixture_event") == "click" else "silence"
        await self._queue.put(
            {
                "event_type": "transcript.segment",
                "start": relative_start,
                "end": relative_end,
                "final": False,
                "payload": {
                    "text": text,
                    "provider_metadata": {"provider": "fake", "offline": True},
                    **({"fixture_event": "click"} if text == "click" else {}),
                },
            }
        )
        if text == "click":
            await self._queue.put(
                {
                    "event_type": "speaker.update",
                    "start": relative_start,
                    "end": relative_end,
                    "final": False,
                    "payload": {
                        "speaker": "speaker-1",
                        "confidence": 0.9,
                        "provider_metadata": {"provider": "fake", "offline": True},
                    },
                }
            )

    def events(self) -> Any:
        async def _iter() -> Any:
            while True:
                item = await self._queue.get()
                if item is None:
                    return
                yield item

        return _iter()

    async def finish(self) -> None:
        self.finish_count += 1
        await self._queue.put(None)

    async def aclose(self) -> None:
        self.close_count += 1
        await self._queue.put(None)


class OfflineFixturePipeline:
    """Small test pipeline factory that preserves stock-host call shape offline."""

    start_count = 0
    terminate_count = 0
    join_count = 0

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self._terminated = False

    def start(self, *, use_main_thread: bool) -> None:
        if use_main_thread is not False:
            raise ValueError("offline fixture pipeline expects background start")
        type(self).start_count += 1
        producer = self.kwargs["video_reference"]()
        try:
            frame_id = 0
            while not self._terminated and producer.grab():
                ok, _image = producer.retrieve()
                if not ok:
                    break
                frame_id += 1
                self.kwargs["on_prediction"](
                    {"frame_id": frame_id, "fixture": "meeting"},
                    SimpleNamespace(frame_id=frame_id),
                )
        finally:
            producer.release()

    def terminate(self) -> None:
        self._terminated = True
        type(self).terminate_count += 1

    def join(self) -> None:
        type(self).join_count += 1


def validate_meeting_flow(config: MeetingFlowConfig) -> MeetingValidationReport:
    mode = _validated_audio_mode(config.audio_mode)
    ok = True
    reason = "validated"
    audio_style = {
        "windowed": "windowed_stock_execution_engine",
        "stream": "persistent_capability_stream",
        "off": "off",
    }[mode]
    audio_capability: Mapping[str, Any] | None = None
    if mode == "windowed":
        if config.audio_workflow_path is None:
            ok = False
            reason = "windowed meeting flow requires --audio-workflow"
        audio_capability = {
            "mode": "bounded_workflow",
            "workflow_path": (
                str(config.audio_workflow_path) if config.audio_workflow_path else None
            ),
            "client": "fake" if config.fake_capability_client else "runtime",
        }
    elif mode == "stream":
        audio_capability = {
            "mode": "streaming_profile",
            **config.streaming_profile.as_dict(),
        }
        if not config.streaming_profile.executable:
            ok = False
            reason = config.streaming_profile.reason or "streaming profile unavailable"
    return MeetingValidationReport(
        ok=ok,
        config=_public_config(config),
        video_host="stock_inference_pipeline",
        audio_style=audio_style,
        source_adapter="side_effect_free_preflight",
        video_binding={"mode": "producer", "selected_before_execution": True},
        audio_capability=audio_capability,
        spend_policy={
            "provider": config.provider,
            "max_price_wei": config.streaming_profile.requested_max_price_wei,
            "fake_capability_client": config.fake_capability_client,
        },
        composition_layer="optional_live_media_application_above_stock_hosts",
        reason=reason,
    )


async def run_windowed_source_application(
    *,
    config: MeetingFlowConfig,
    video_workflow: Mapping[str, Any],
    audio_workflow: Mapping[str, Any],
    runtime: Any,
    pipeline_factory: Any = None,
    video_binding: RoboflowVideoBinding | None = None,
    on_event: Any = None,
) -> MeetingRunResult:
    validation = validate_meeting_flow(config)
    if not validation.ok:
        raise LiveMediaApplicationError(validation.reason)
    registry = _registry_for_source(config.source)
    context = SourceContext(
        session_id=config.run_id,
        session_dir=config.session_dir,
        source_id="source",
        timebase={
            "kind": "media",
            "timeline_id": config.run_id,
            "origin_utc": "2026-08-23T00:00:00Z",
        },
    )
    source_policy = MediaSelectionPolicy(
        mode="auto",
        require_video=True,
        require_audio=True,
    )
    try:
        session = registry.open_media_session(
            config.source,
            session_id=context.session_id,
            session_dir=context.session_dir,
            source_id=context.source_id,
            timebase=context.timebase,
            source_policy=source_policy,
        )
    except SourceResolutionError as exc:
        if on_event is not None:
            on_event(
                source_resolution_error_event(
                    config.run_id,
                    context.source_id,
                    context,
                    exc,
                )
            )
        raise LiveMediaApplicationError("source resolution failed") from None
    try:
        if session.video is None or session.audio is None:
            exc = SourceResolutionError(
                "windowed meeting fixture requires one synchronized audio/video source",
                code="source_no_compatible_rendition",
            )
            if on_event is not None:
                on_event(
                    source_resolution_error_event(
                        config.run_id,
                        context.source_id,
                        context,
                        exc,
                    )
                )
            raise LiveMediaApplicationError(
                "windowed meeting fixture requires one synchronized audio/video source"
            )
        statuses = await _collect_windowed_statuses(
            session.status,
            config=config,
            context=context,
            on_event=on_event,
        )
        app = LiveMediaWindowedApplication(
            run_id=config.run_id,
            runtime=runtime,
            temp_dir=config.session_dir,
        )
        policy = AudioWindowPolicy.from_seconds(
            duration_seconds=config.window_duration_seconds,
            overlap_seconds=config.window_overlap_seconds,
        )
        audio, predictions = await app.run_beside_inference_pipeline(
            video_port=session.video,
            video_workflow=video_workflow,
            audio_port=session.audio,
            timeline=session.timeline,
            audio_workflow=audio_workflow,
            policy=policy,
            max_audio_concurrency=config.max_audio_concurrency,
            video_binding=video_binding or RoboflowVideoBinding(producer_supported=True),
            pipeline_factory=pipeline_factory,
            min_video_predictions=1,
        )
        events = _compose_meeting_events(
            run_id=config.run_id,
            timeline_id=session.timeline.timeline_id,
            statuses=statuses,
            audio=audio,
            predictions=predictions,
        )
        return MeetingRunResult(
            events=events,
            predictions=tuple(predictions),
            validation=validation,
        )
    finally:
        await session.aclose()


async def run_streaming_fixture_application(
    *,
    config: MeetingFlowConfig,
    video_workflow: Mapping[str, Any],
    runtime: Any,
    pipeline_factory: Any = None,
    extra_bundles: Sequence[Any] = (),
) -> MeetingRunResult:
    result: StreamingAudioRunResult = await run_streaming_source_application(
        run_id=config.run_id,
        source=config.source,
        video_workflow=video_workflow,
        runtime=runtime,
        streaming_profile=config.streaming_profile,
        session_dir=config.session_dir,
        pipeline_factory=pipeline_factory,
        video_binding=RoboflowVideoBinding(producer_supported=True),
        extra_bundles=extra_bundles,
        registry=_registry_for_source(config.source),
    )
    events = append_media_summary(result.events)
    return MeetingRunResult(
        events=events,
        predictions=result.predictions,
        validation=validate_meeting_flow(config),
    )


def append_media_summary(events: Sequence[TimelineEvent]) -> tuple[TimelineEvent, ...]:
    if any(event.event_type == "media.summary" for event in events):
        return tuple(events)
    if not events:
        return tuple()
    output = list(events)
    for discontinuity_id in _ordered_discontinuities(events):
        group = tuple(
            event for event in events if event.discontinuity_id == discontinuity_id
        )
        if not group:
            continue
        last = group[-1]
        transcript_excerpt = " ".join(
            str(event.payload.get("text") or "").strip()
            for event in group
            if event.event_type == "transcript.segment"
            and str(event.payload.get("text") or "").strip()
        ).strip()
        providers = _provider_metadata_from_events(group)
        payload: dict[str, Any] = {
            "summary_status": "degraded" if transcript_excerpt else "unavailable",
            "transcript_excerpt": transcript_excerpt,
            "method": "transcript_excerpt",
            "degraded": True,
            "degraded_reason": (
                "fixture_or_offline_input"
                if _contains_fake_or_offline_provider(providers)
                else "no_summary_extraction_workflow"
            ),
        }
        if providers:
            payload["provider_metadata"] = {"sources": providers}
        output.append(
            TimelineEvent(
                schema_version=SCHEMA_VERSION,
                run_id=last.run_id,
                source_id=last.source_id,
                timeline_id=last.timeline_id,
                discontinuity_id=discontinuity_id,
                event_sequence=len(output),
                event_type="media.summary",
                start_ns=_min_timed(group),
                end_ns=_max_timed(group),
                state="final",
                payload=payload,
            )
        )
    return tuple(output)


def normalized_event_families(events: Sequence[TimelineEvent]) -> tuple[str, ...]:
    families: set[str] = set()
    for event in events:
        if event.event_type == "visual.prediction":
            families.add("visual")
        elif event.event_type == "audio.window.completed":
            families.add("audio_window")
        elif event.event_type in {
            "session.snapshot",
            "audio.frame.received",
            "transcript.segment",
            "speaker.update",
            "transcript.session.finished",
        }:
            families.add("audio_semantics")
        elif event.event_type == "media.summary":
            families.add("summary")
        elif event.event_type.startswith("media."):
            families.add("media_lifecycle")
    return tuple(sorted(families))


def normalized_event_signature(
    events: Sequence[TimelineEvent],
) -> tuple[tuple[str, str, int], ...]:
    """Ordered normalized signature that keeps event-type distinctions visible."""

    signature: list[tuple[str, str, int]] = []
    for event in _normalized_event_order(events):
        if event.event_type == "media.closed":
            continue
        signature.append(
            (
                _semantic_family(event.event_type),
                event.event_type,
                event.discontinuity_id,
            )
        )
    return tuple(signature)


def make_fake_capability_runtime() -> FakeCapabilityRuntime:
    return FakeCapabilityRuntime()


def make_offline_pipeline_factory() -> Any:
    OfflineFixturePipeline.start_count = 0
    OfflineFixturePipeline.terminate_count = 0
    OfflineFixturePipeline.join_count = 0
    return lambda **kwargs: OfflineFixturePipeline(**kwargs)


def _compose_meeting_events(
    *,
    run_id: str,
    timeline_id: str,
    statuses: Sequence[MediaStatus],
    audio: BoundedAudioConsumerResult,
    predictions: Sequence[Mapping[str, Any]],
) -> tuple[TimelineEvent, ...]:
    events: list[TimelineEvent] = []
    for status in statuses:
        if status.event_type == "media.closed":
            continue
        events.append(_status_event(run_id, status, len(events)))
    for prediction in predictions:
        events.append(_visual_event(run_id, timeline_id, prediction, len(events)))
    for event in audio.events:
        events.append(
            TimelineEvent(
                schema_version=event.schema_version,
                run_id=event.run_id,
                source_id=event.source_id,
                timeline_id=event.timeline_id,
                discontinuity_id=event.discontinuity_id,
                event_sequence=len(events),
                event_type=event.event_type,
                start_ns=event.start_ns,
                end_ns=event.end_ns,
                state=event.state,
                payload=deepcopy(dict(event.payload)),
            )
        )
        events.extend(_window_semantic_events(event, len(events)))
    events.sort(key=_event_sort_key)
    resequenced = tuple(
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
        for sequence, event in enumerate(events)
    )
    return append_media_summary(resequenced)


def _window_semantic_events(
    event: TimelineEvent,
    base_sequence: int,
) -> tuple[TimelineEvent, ...]:
    outputs = event.payload.get("outputs")
    if not isinstance(outputs, list):
        return tuple()
    generated: list[TimelineEvent] = []
    for output in outputs:
        if not isinstance(output, Mapping):
            continue
        provider_metadata = _provider_metadata_from_output(output)
        for segment in _segments_from_output(output):
            payload: dict[str, Any] = {
                "text": str(segment.get("text") or ""),
                "speaker": str(segment.get("speaker") or "speaker-1"),
                "source": "windowed",
            }
            if provider_metadata:
                payload["provider_metadata"] = provider_metadata
            generated.append(
                TimelineEvent(
                    schema_version=event.schema_version,
                    run_id=event.run_id,
                    source_id=event.source_id,
                    timeline_id=event.timeline_id,
                    discontinuity_id=event.discontinuity_id,
                    event_sequence=base_sequence + len(generated),
                    event_type="transcript.segment",
                    start_ns=event.start_ns,
                    end_ns=event.end_ns,
                    state="final",
                    payload=payload,
                )
            )
    if generated:
        speaker_payload: dict[str, Any] = {"speaker": "speaker-1", "source": "windowed"}
        providers = _provider_metadata_from_events(generated)
        if providers:
            speaker_payload["provider_metadata"] = providers[0]
        generated.append(
            TimelineEvent(
                schema_version=event.schema_version,
                run_id=event.run_id,
                source_id=event.source_id,
                timeline_id=event.timeline_id,
                discontinuity_id=event.discontinuity_id,
                event_sequence=base_sequence + len(generated),
                event_type="speaker.update",
                start_ns=event.start_ns,
                end_ns=event.end_ns,
                state="final",
                payload=speaker_payload,
            )
        )
    return tuple(generated)


def _segments_from_output(output: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    for key in ("segments", "chunks"):
        value = output.get(key)
        if isinstance(value, list) and all(isinstance(item, Mapping) for item in value):
            return tuple(value)
    result = output.get("result")
    if isinstance(result, Mapping):
        data = result.get("data")
        if isinstance(data, Mapping):
            value = data.get("segments") or data.get("chunks")
            if isinstance(value, list) and all(isinstance(item, Mapping) for item in value):
                return tuple(value)
    text = output.get("text")
    if isinstance(text, str) and text.strip():
        return ({"text": text},)
    return tuple()


def _status_event(run_id: str, status: MediaStatus, sequence: int) -> TimelineEvent:
    return TimelineEvent(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        source_id=status.source_id,
        timeline_id=status.timeline_id,
        discontinuity_id=status.discontinuity_id,
        event_sequence=sequence,
        event_type=status.event_type,
        start_ns=status.start_ns,
        end_ns=status.end_ns,
        state="error" if status.event_type == "media.error" else "final",
        payload=redact(
            normalize_source_error_payload(
                {
                    "message": status.message,
                    "status_sequence": status.sequence,
                    **dict(status.metadata),
                }
            )
        ),
    )


def _visual_event(
    run_id: str,
    timeline_id: str,
    prediction: Mapping[str, Any],
    sequence: int,
) -> TimelineEvent:
    return TimelineEvent(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        source_id=str(prediction.get("source_id") or "source"),
        timeline_id=timeline_id,
        discontinuity_id=int(prediction.get("discontinuity_id") or 0),
        event_sequence=sequence,
        event_type="visual.prediction",
        start_ns=_optional_int(prediction.get("start_ns")),
        end_ns=_optional_int(prediction.get("end_ns")),
        state="final",
        payload={"roboflow": redact(deepcopy(dict(prediction)))},
    )


async def _collect_windowed_statuses(
    statuses: Any,
    *,
    config: MeetingFlowConfig,
    context: SourceContext,
    on_event: Any = None,
) -> tuple[MediaStatus, ...]:
    collected: list[MediaStatus] = []
    async for status in statuses:
        if _status_is_unbounded_live_platform_source(status):
            event = _windowed_unbounded_live_error_event(config, context, status)
            if on_event is not None:
                on_event(event)
            raise LiveMediaApplicationError(
                "windowed live-media requires a finite source; use --audio-mode stream "
                "with the reviewed streaming profile for unbounded live platform sources"
            ) from None
        collected.append(status)
    return tuple(collected)


def _status_is_unbounded_live_platform_source(status: MediaStatus) -> bool:
    resolution = status.metadata.get("platform_resolution")
    if not isinstance(resolution, Mapping):
        return False
    return str(resolution.get("mode") or "") == "live"


def _windowed_unbounded_live_error_event(
    config: MeetingFlowConfig,
    context: SourceContext,
    status: MediaStatus,
) -> TimelineEvent:
    return TimelineEvent(
        schema_version=SCHEMA_VERSION,
        run_id=config.run_id,
        source_id=context.source_id,
        timeline_id=str(context.timebase.get("timeline_id") or config.run_id),
        discontinuity_id=status.discontinuity_id,
        event_sequence=0,
        event_type="media.error",
        start_ns=None,
        end_ns=None,
        state="error",
        payload=redact(
            normalize_source_error_payload(
                {
                    "message": (
                        "windowed live-media requires a finite source; use stream mode "
                        "for unbounded live platform sources"
                    ),
                    "status_sequence": status.sequence,
                    "error_code": "source_resolution_failed",
                    "suggested_fix": (
                        "Use --audio-mode stream after installing the reviewed "
                        "streaming profile, or use a finite/local source for "
                        "windowed audio."
                    ),
                }
            )
        ),
    )


def _public_config(config: MeetingFlowConfig) -> Mapping[str, Any]:
    value = config.as_dict()
    forbidden = {
        "credentials",
        "provider_object",
        "runtime_recipe",
        "block_registry",
        "source_capture_block",
        "transport_implementation",
    }
    return {
        key: _public_config_value(key, item)
        for key, item in value.items()
        if key not in forbidden and not _contains_forbidden_config_token(key, item)
    }


def _public_config_value(key: str, value: Any) -> Any:
    if key == "source" and isinstance(value, str):
        return _public_source_reference(value)
    if isinstance(value, Mapping):
        return {
            str(child_key): _public_config_value(str(child_key), child_value)
            for child_key, child_value in value.items()
            if not _contains_forbidden_config_token(str(child_key), child_value)
        }
    if isinstance(value, (list, tuple)):
        return [_public_config_value(key, item) for item in value]
    return value


def _public_source_reference(source: str) -> str:
    parsed = urlsplit(source)
    if not (parsed.scheme and parsed.netloc):
        return source
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit(
        SplitResult(
            scheme=parsed.scheme,
            netloc=netloc,
            path=parsed.path,
            query="",
            fragment="",
        )
    )


def _registry_for_source(source: str) -> SourceAdapterRegistry:
    registry = default_registry()
    if str(source).startswith("synthetic-av://") and not registry.matching(source):
        registry.register(SyntheticAvAdapter())
    return registry


def _validated_audio_mode(value: str) -> str:
    mode = str(value or "").strip().lower()
    if mode not in {"windowed", "stream", "off"}:
        raise LiveMediaApplicationError("audio-mode must be windowed, stream, or off")
    return mode


def _window_sequence_from_path(path: Path) -> int:
    try:
        return int(path.stem.rsplit("-", 1)[1])
    except (IndexError, ValueError):
        return len(path.name) % 3


def _optional_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _min_timed(events: Sequence[TimelineEvent]) -> int | None:
    values = [event.start_ns for event in events if event.start_ns is not None]
    return min(values) if values else None


def _max_timed(events: Sequence[TimelineEvent]) -> int | None:
    values = [event.end_ns for event in events if event.end_ns is not None]
    return max(values) if values else None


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
        "transcript.segment": 5,
        "speaker.update": 6,
        "media.ended": 7,
        "media.summary": 8,
    }.get(event_type, 50)


def _ordered_discontinuities(events: Sequence[TimelineEvent]) -> tuple[int, ...]:
    seen: set[int] = set()
    ordered: list[int] = []
    for event in _normalized_event_order(events):
        if event.discontinuity_id in seen:
            continue
        seen.add(event.discontinuity_id)
        ordered.append(event.discontinuity_id)
    return tuple(ordered)


def _provider_metadata_from_output(output: Mapping[str, Any]) -> dict[str, Any]:
    candidates: list[Any] = [output.get("provider_metadata"), output.get("usage")]
    result = output.get("result")
    if isinstance(result, Mapping):
        candidates.extend((result.get("provider_metadata"), result.get("usage")))
    for candidate in candidates:
        if isinstance(candidate, Mapping):
            provider = dict(candidate)
            if provider:
                return provider
    return {}


def _provider_metadata_from_events(
    events: Sequence[TimelineEvent],
) -> tuple[dict[str, Any], ...]:
    providers: list[dict[str, Any]] = []
    encoded_seen: set[str] = set()
    for event in events:
        value = event.payload.get("provider_metadata") or event.payload.get("provider")
        if not isinstance(value, Mapping):
            continue
        provider = dict(value)
        encoded = repr(sorted(provider.items()))
        if encoded in encoded_seen:
            continue
        encoded_seen.add(encoded)
        providers.append(provider)
    return tuple(providers)


def _contains_fake_or_offline_provider(providers: Sequence[Mapping[str, Any]]) -> bool:
    for provider in providers:
        if provider.get("offline") is True or provider.get("fake") is True:
            return True
        if str(provider.get("provider") or "").lower() == "fake":
            return True
    return False


def _semantic_family(event_type: str) -> str:
    if event_type == "visual.prediction":
        return "visual"
    if event_type in {
        "audio.window.completed",
        "session.snapshot",
        "audio.frame.received",
        "transcript.segment",
        "speaker.update",
        "transcript.session.finished",
    }:
        return "audio"
    if event_type == "media.summary":
        return "summary"
    if event_type.startswith("media."):
        return "media"
    return "other"


def _contains_forbidden_config_token(key: str, value: Any) -> bool:
    forbidden = (
        "credential",
        "provider_object",
        "runtime_recipe",
        "block_registry",
        "source_capture_block",
        "transport_implementation",
    )
    lowered_key = str(key).lower()
    if any(token in lowered_key for token in forbidden):
        return True
    if isinstance(value, Mapping):
        return any(
            _contains_forbidden_config_token(str(child_key), child_value)
            for child_key, child_value in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_contains_forbidden_config_token(key, item) for item in value)
    return False


async def close_runtime(runtime: Any) -> None:
    closer = getattr(runtime, "aclose", None)
    if callable(closer):
        result = closer()
        if inspect.isawaitable(result):
            await result
        return
    close = getattr(runtime, "close", None)
    if callable(close):
        close()


__all__ = [
    "FakeCapabilityRuntime",
    "FakeStreamingAudioStream",
    "MeetingFlowConfig",
    "MeetingRunResult",
    "MeetingValidationReport",
    "OfflineFixturePipeline",
    "append_media_summary",
    "make_fake_capability_runtime",
    "make_offline_pipeline_factory",
    "normalized_event_families",
    "normalized_event_signature",
    "run_streaming_fixture_application",
    "run_windowed_source_application",
    "validate_meeting_flow",
]
