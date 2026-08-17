"""Task-named Roboflow workflow blocks for the meeting-memory pack.

These blocks implement BUILD_PLAN section 5. They wrap the existing capability
blocks under task-oriented names and add event-normalizer / summary blocks that
emit ``livepeer.event.v1`` records. The two capability wrappers (stream
transcription and screen understanding) subclass the existing implementations so
they keep the exact same inputs, outputs, ``run`` behavior, and init parameters;
only their manifest ``type`` literal and display name change. The new manifests
use unique task-name discriminator literals. The original provider/model-named
block classes remain separately registered as compatibility aliases so existing
workflow JSON keeps resolving without duplicating a discriminator literal.

The event-normalizer and summary blocks intentionally build plain dictionaries
that match the ``livepeer.event.v1`` schema by hand instead of importing
``livepeer_roboflow``. Keeping the plugin self-contained means it can be loaded
by Roboflow Inference without the platform package on the path.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional, Type, Union

from pydantic import ConfigDict, Field

try:
    from inference.core.workflows.execution_engine.entities.base import OutputDefinition
    from inference.core.workflows.execution_engine.entities.types import (
        BOOLEAN_KIND,
        DICTIONARY_KIND,
        FLOAT_KIND,
        INTEGER_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        Selector,
    )
    from inference.core.workflows.prototypes.block import (
        AirGappedAvailability,
        BlockResult,
        WorkflowBlock,
        WorkflowBlockManifest,
    )
except ModuleNotFoundError:  # pragma: no cover - exercised only without inference
    from .block import (
        BOOLEAN_KIND,
        DICTIONARY_KIND,
        FLOAT_KIND,
        INTEGER_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        AirGappedAvailability,
        BlockResult,
        OutputDefinition,
        Selector,
        WorkflowBlock,
        WorkflowBlockManifest,
    )

from .block import (
    DEFAULT_FLORENCE2_MODEL_ID,
    DEFAULT_INGEST_OUTPUT_DIR,
    DEFAULT_VDO_SEGMENT_DURATION_SECONDS,
    DEFAULT_VDO_SEGMENT_STARTUP_SECONDS,
    DEFAULT_VDO_TRUE_STREAMING_INGEST_MODE,
    DEFAULT_VISION_CAPABILITY,
    DEFAULT_VISION_OFFERING,
    LivepeerFlorence2ScreenSlideAnalysisManifest,
    LivepeerFlorence2ScreenSlideAnalysisV1,
    LivepeerTrueStreamingTranscriptionSessionManifest,
    LivepeerTrueStreamingTranscriptionSessionV1,
)
from .providers import LivepeerModulesProvider, run_capability_adapter

EVENT_SCHEMA_VERSION = "livepeer.event.v1"

STREAM_TRANSCRIPTION_LONG_DESCRIPTION = """
Task-named capability block for live meeting transcription. It is the
true-streaming transcription session under the meeting-memory task name
``livepeer_stream_transcription``: it consumes a PCM16 stream descriptor, opens
the live source pipe, and feeds realtime-paced frames into the transcription
runner WebSocket. Inputs, outputs, and behavior are identical to the underlying
true-streaming transcription session block.
"""

SCREEN_UNDERSTANDING_LONG_DESCRIPTION = """
Task-named capability block for meeting screen understanding. Under the
``livepeer_screen_understanding`` name it captures a bounded frame and uses a
dynamically selected image-understanding offering for screen, slide, OCR, and
meeting-context events. The Florence-named block remains only as an explicit
self-hosted compatibility alias.
"""

TRANSCRIPT_EVENTS_LONG_DESCRIPTION = """
Event normalizer that turns a true-streaming transcription session into durable
``livepeer.event.v1`` records. Each diarized transcript segment becomes a
``meeting.transcript.segment`` event with media timestamps, a speaker, and a
dedupe key, while text, speaker count, session id, and status are passed through
for downstream workflow outputs.
"""

VISUAL_EVENTS_LONG_DESCRIPTION = """
Event normalizer that turns a Florence-2 screen understanding result into durable
``livepeer.event.v1`` records. Detected slides become ``meeting.visual.slide``
events and a single ``meeting.visual.context`` summary event captures the merged
slide, screen-share, and chat text for the analyzed window.
"""

MEETING_SUMMARY_LONG_DESCRIPTION = """
Optional capability block that produces a meeting summary and action items from a
transcript. When no summarization LLM capability is bound (the default), it falls
back to a deterministic extractive summary built from the first sentence and the
longest transcript segments, derives action items heuristically, sets
``degraded=true``, and emits a single ``meeting.summary`` event.
"""


def _utc_now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string with a trailing ``Z``."""

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _new_event_id() -> str:
    """Return a fresh event id with the ``evt_`` prefix."""

    return f"evt_{uuid.uuid4().hex}"


def _coerce_float(value: Any) -> Optional[float]:
    """Coerce a value into a float, returning ``None`` when not possible."""

    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _unwrap_session(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Return the inner session/result dict from a possibly-wrapped payload."""

    if not isinstance(payload, dict):
        return {}
    for key in ("transcription_session", "result", "analysis_session"):
        inner = payload.get(key)
        if isinstance(inner, dict):
            return inner
    return payload


def _build_event(
    *,
    session_id: str,
    event_type: str,
    producer_step_id: str,
    created_at: str,
    media_start_seconds: Optional[float],
    media_end_seconds: Optional[float],
    confidence: Optional[float],
    dedupe_key: str,
    payload: Dict[str, Any],
    source_refs: Optional[List[Dict[str, Any]]] = None,
    artifact_refs: Optional[List[Dict[str, Any]]] = None,
    causal_event_ids: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Build a plain ``livepeer.event.v1`` dict."""

    return {
        "schema_version": EVENT_SCHEMA_VERSION,
        "event_id": _new_event_id(),
        "session_id": session_id,
        "event_type": event_type,
        "producer_step_id": producer_step_id,
        "created_at": created_at,
        "media_start_seconds": media_start_seconds,
        "media_end_seconds": media_end_seconds,
        "confidence": confidence,
        "dedupe_key": dedupe_key,
        "source_refs": list(source_refs or []),
        "artifact_refs": list(artifact_refs or []),
        "causal_event_ids": list(causal_event_ids or []),
        "payload": payload,
    }


# ---------------------------------------------------------------------------
# 1. livepeer_stream_transcription@v1 (capability wrapper)
# ---------------------------------------------------------------------------


class LivepeerStreamTranscriptionManifest(LivepeerTrueStreamingTranscriptionSessionManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Stream Transcription",
            "version": "v1",
            "short_description": "Transcribe a live meeting audio stream via the true-streaming runner.",
            "long_description": STREAM_TRANSCRIPTION_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "audio",
                "transcription",
                "stream",
                "meeting",
                "true-streaming",
                "task",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-tower-broadcast",
                "blockPriority": 12,
            },
        }
    )

    # Task-named identity only. The wrapped block
    # (livepeer_true_streaming_transcription_session@v1) stays registered under its own
    # name as the compat alias; duplicating its literal here would collide in Roboflow's
    # discriminated-union over block `type`.
    type: Literal[
        "roboflow_livepeer_blocks/livepeer_stream_transcription@v1",
        "LivepeerStreamTranscription",
    ]
    provider: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="endpoint",
        description="Capability provider path: endpoint or gateway_sdk.",
        examples=["endpoint", "gateway_sdk"],
    )


class LivepeerStreamTranscriptionV1(LivepeerTrueStreamingTranscriptionSessionV1):
    def __init__(
        self,
        *args: Any,
        capability_adapter: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._capability_adapter = capability_adapter

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerStreamTranscriptionManifest

    def run(
        self,
        pcm_descriptor: Dict[str, Any],
        duration_seconds: float = 60.0,
        startup_timeout_seconds: float = 20.0,
        output_dir: str = str(DEFAULT_INGEST_OUTPUT_DIR / "direct-true-streaming"),
        session_id: str = "",
        language: str = "en",
        preset: str = "meeting",
        max_speakers: int = 4,
        transcription_backend: str = "",
        vdo_ingest_mode: str = DEFAULT_VDO_TRUE_STREAMING_INGEST_MODE,
        vdo_segment_duration_seconds: float = DEFAULT_VDO_SEGMENT_DURATION_SECONDS,
        vdo_segment_startup_seconds: float = DEFAULT_VDO_SEGMENT_STARTUP_SECONDS,
        livepeer_capability: str = "",
        livepeer_offering: str = "",
        livepeer_estimated_runway_units: Optional[int] = None,
        livepeer_max_total_units: Optional[int] = None,
        provider: str = "endpoint",
    ) -> BlockResult:
        payload = {
            "pcm_descriptor": pcm_descriptor,
            "duration_seconds": duration_seconds,
            "startup_timeout_seconds": startup_timeout_seconds,
            "output_dir": output_dir,
            "session_id": session_id,
            "language": language,
            "preset": preset,
            "max_speakers": max_speakers,
            "transcription_backend": transcription_backend,
            "vdo_ingest_mode": vdo_ingest_mode,
            "vdo_segment_duration_seconds": vdo_segment_duration_seconds,
            "vdo_segment_startup_seconds": vdo_segment_startup_seconds,
            "livepeer_capability": livepeer_capability,
            "livepeer_offering": livepeer_offering,
            "livepeer_estimated_runway_units": livepeer_estimated_runway_units,
            "livepeer_max_total_units": livepeer_max_total_units,
        }
        return run_capability_adapter(
            task="stream-transcribe",
            operation="stream_transcription",
            capability=livepeer_capability or self._livepeer_capability,
            offering=livepeer_offering or self._livepeer_offering,
            payload=payload,
            legacy_handler=(
                lambda **params: super(
                    LivepeerStreamTranscriptionV1,
                    self,
                ).run(**params)
            ),
            capability_adapter=self._capability_adapter,
            provider=provider,
        )


# ---------------------------------------------------------------------------
# 2. livepeer_transcript_events@v1 (event normalizer)
# ---------------------------------------------------------------------------


class LivepeerTranscriptEventsManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Transcript Events",
            "version": "v1",
            "short_description": "Normalize a transcription session into livepeer.event.v1 transcript events.",
            "long_description": TRANSCRIPT_EVENTS_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "transcript",
                "events",
                "normalizer",
                "meeting",
                "task",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-list-timeline",
                "blockPriority": 13,
            },
        }
    )

    type: Literal[
        "roboflow_livepeer_blocks/livepeer_transcript_events@v1",
        "LivepeerTranscriptEvents",
    ]
    transcription_session: Union[Selector(kind=[DICTIONARY_KIND]), Dict[str, Any]] = Field(
        description="Transcription session result emitted by the stream transcription block.",
        examples=["$steps.stream_transcription.transcription_session"],
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="events", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="event_count", kind=[INTEGER_KIND]),
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="speaker_count", kind=[INTEGER_KIND]),
            OutputDefinition(name="session_id", kind=[STRING_KIND]),
            OutputDefinition(name="status", kind=[STRING_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(available=True, reason="pure_event_normalizer")

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerTranscriptEventsV1(WorkflowBlock):
    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return []

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerTranscriptEventsManifest

    def run(self, transcription_session: Dict[str, Any]) -> BlockResult:
        if not isinstance(transcription_session, dict):
            raise ValueError("transcription_session must be a dictionary")
        session = _unwrap_session(transcription_session)
        session_id = str(session.get("session_id") or "")
        status = str(session.get("status") or "")
        text = str(session.get("text") or "")
        speaker_count = int(session.get("speaker_count") or 0)
        transcript_events = session.get("transcript_events")
        if not isinstance(transcript_events, list):
            transcript_events = []
        source_refs = _descriptor_source_refs(session.get("pcm_descriptor"))

        created_at = _utc_now_iso()
        events: List[Dict[str, Any]] = []
        seen_dedupe_keys: set[str] = set()
        for raw_event in transcript_events:
            if not isinstance(raw_event, dict):
                continue
            event_type = str(raw_event.get("event_type") or "")
            if event_type not in ("", "transcript.segment"):
                # Only diarized transcript segments become meeting transcript events.
                continue
            segment_text = str(raw_event.get("text") or "").strip()
            if not segment_text:
                continue
            start = _coerce_float(raw_event.get("start"))
            end = _coerce_float(raw_event.get("end"))
            speaker = raw_event.get("speaker")
            speaker_str = str(speaker) if speaker is not None else "unknown"
            confidence = _coerce_float(raw_event.get("confidence"))
            dedupe_key = f"{session_id}:transcript:{start}:{end}:{speaker_str}"
            if dedupe_key in seen_dedupe_keys:
                continue
            seen_dedupe_keys.add(dedupe_key)
            events.append(
                _build_event(
                    session_id=session_id,
                    event_type="meeting.transcript.segment",
                    producer_step_id="transcript_events",
                    created_at=created_at,
                    media_start_seconds=start,
                    media_end_seconds=end,
                    confidence=confidence,
                    dedupe_key=dedupe_key,
                    payload={"speaker": speaker, "text": segment_text},
                    source_refs=source_refs,
                )
            )

        return {
            "events": events,
            "event_count": len(events),
            "text": text,
            "speaker_count": speaker_count,
            "session_id": session_id,
            "status": status,
        }


# ---------------------------------------------------------------------------
# 3. livepeer_screen_understanding@v1 (capability wrapper)
# ---------------------------------------------------------------------------


class LivepeerScreenUnderstandingManifest(LivepeerFlorence2ScreenSlideAnalysisManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Screen Understanding",
            "version": "v1",
            "short_description": "Capture live meeting video frames and analyze them for screen and slide events.",
            "long_description": SCREEN_UNDERSTANDING_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "screen",
                "slides",
                "ocr",
                "vision",
                "meeting",
                "task",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-screen-users",
                "blockPriority": 15,
            },
        }
    )

    # Task-named identity only; the wrapped block
    # (livepeer_florence2_screen_slide_analysis@v1) stays registered under its own name as
    # the compat alias. Duplicating its literal here would collide in the discriminated union.
    type: Literal[
        "roboflow_livepeer_blocks/livepeer_screen_understanding@v1",
        "LivepeerScreenUnderstanding",
    ]
    model_id: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description=(
            "Optional user-directed model/offering id; empty selects a compatible "
            "image-understanding offering from the live catalog."
        ),
    )
    provider: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="endpoint",
        description="Capability provider path: endpoint or gateway_sdk.",
        examples=["endpoint", "gateway_sdk"],
    )


class LivepeerScreenUnderstandingV1(LivepeerFlorence2ScreenSlideAnalysisV1):
    def __init__(
        self,
        *args: Any,
        capability_adapter: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._capability_adapter = capability_adapter

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerScreenUnderstandingManifest

    def run(
        self,
        capture_descriptor: Dict[str, Any],
        output_dir: str = "",
        model_id: str = "",
        meeting_context_prompt: str = "",
        vision_backend: str = "",
        florence2_runner_url: str = "",
        livepeer_capability: str = DEFAULT_VISION_CAPABILITY,
        livepeer_offering: str = DEFAULT_VISION_OFFERING,
        provider: str = "endpoint",
    ) -> BlockResult:
        resolved_capability = livepeer_capability or self._vision_capability
        resolved_offering = livepeer_offering or self._vision_offering
        resolved_backend = (
            vision_backend or self._vision_backend
        ).strip().lower().replace("-", "_")
        selected_catalog_offering: Any = None
        if (
            resolved_backend in {"livepeer_remote", "livepeer", "livepeer_gateway"}
            and self._capability_adapter is None
        ):
            if not self._livepeer_api_key:
                raise ValueError(
                    "Livepeer image-understanding discovery requires "
                    "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
                )
            selected = LivepeerModulesProvider(
                base_url=self._livepeer_base_url,
                api_key=self._livepeer_api_key,
            ).choose_image_understanding(
                capability=resolved_capability or None,
                offering=resolved_offering or None,
            )
            resolved_capability = selected.capability
            resolved_offering = selected.offering
            selected_catalog_offering = selected
            model_id = model_id or selected.offering
        payload = {
            "capture_descriptor": capture_descriptor,
            "output_dir": output_dir,
            "model_id": model_id,
            "meeting_context_prompt": meeting_context_prompt,
            "vision_backend": vision_backend,
            "florence2_runner_url": florence2_runner_url,
            "livepeer_capability": resolved_capability,
            "livepeer_offering": resolved_offering,
        }
        if selected_catalog_offering is not None:
            payload["selected_livepeer_offering"] = selected_catalog_offering
        return run_capability_adapter(
            task="vision",
            operation="analyze_image",
            capability=resolved_capability,
            offering=resolved_offering,
            payload=payload,
            legacy_handler=(
                lambda **params: super(
                    LivepeerScreenUnderstandingV1,
                    self,
                ).run(**params)
            ),
            capability_adapter=self._capability_adapter,
            provider=provider,
        )


# ---------------------------------------------------------------------------
# 4. livepeer_visual_events@v1 (event normalizer)
# ---------------------------------------------------------------------------


class LivepeerVisualEventsManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Visual Events",
            "version": "v1",
            "short_description": "Normalize a screen understanding result into livepeer.event.v1 visual events.",
            "long_description": VISUAL_EVENTS_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "visual",
                "events",
                "slides",
                "normalizer",
                "meeting",
                "task",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-images",
                "blockPriority": 16,
            },
        }
    )

    type: Literal[
        "roboflow_livepeer_blocks/livepeer_visual_events@v1",
        "LivepeerVisualEvents",
    ]
    analysis_result: Union[Selector(kind=[DICTIONARY_KIND]), Dict[str, Any]] = Field(
        description="Screen understanding analysis result emitted by the screen understanding block.",
        examples=["$steps.screen_understanding.analysis_session"],
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="events", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="event_count", kind=[INTEGER_KIND]),
            OutputDefinition(name="slide_count", kind=[INTEGER_KIND]),
            OutputDefinition(name="status", kind=[STRING_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(available=True, reason="pure_event_normalizer")

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerVisualEventsV1(WorkflowBlock):
    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return []

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerVisualEventsManifest

    def run(self, analysis_result: Dict[str, Any]) -> BlockResult:
        if not isinstance(analysis_result, dict):
            raise ValueError("analysis_result must be a dictionary")
        analysis = _unwrap_session(analysis_result)
        session_provenance = analysis.get("session_provenance")
        provenance_session_id = ""
        if isinstance(session_provenance, dict):
            provenance_session_id = str(session_provenance.get("session_id") or "")
        session_id = str(
            analysis.get("session_id")
            or provenance_session_id
            or analysis.get("analysis_id")
            or ""
        )
        status = str(analysis.get("status") or "")
        source_refs = _descriptor_source_refs(analysis.get("capture_descriptor"))

        slides = analysis.get("slides")
        if not isinstance(slides, list):
            slides = []
        visual_events = analysis.get("visual_events")
        if not isinstance(visual_events, list):
            visual_events = []
        meeting_visual_events = analysis.get("meeting_visual_events")
        if not isinstance(meeting_visual_events, list):
            meeting_visual_events = []

        created_at = _utc_now_iso()
        events: List[Dict[str, Any]] = []

        # Slide events: prefer the curated slide list, fall back to slide_changed frames.
        slide_entries: List[Dict[str, Any]] = []
        if slides:
            slide_entries = [entry for entry in slides if isinstance(entry, dict)]
        else:
            for entry in visual_events:
                if isinstance(entry, dict) and entry.get("slide_changed"):
                    slide_entries.append(entry)
            if not slide_entries:
                for entry in meeting_visual_events:
                    if isinstance(entry, dict) and entry.get("slide_changed"):
                        slide_entries.append(entry)

        for position, entry in enumerate(slide_entries):
            slide_index = int(entry.get("index") or (position + 1))
            timestamp = _coerce_float(entry.get("timestamp_seconds"))
            caption = str(entry.get("caption") or "")
            ocr_text = str(entry.get("ocr_text") or "")
            slide_text = str(entry.get("slide_text") or "")
            frame_uri = str(
                entry.get("image_path")
                or entry.get("source_frame_path")
                or entry.get("frame_uri")
                or ""
            )
            payload = {
                "slide_index": slide_index,
                "caption": caption,
                "ocr_text": ocr_text,
                "slide_text": slide_text,
                "frame_uri": frame_uri,
            }
            dedupe_key = f"{session_id}:visual:slide:{slide_index}:{timestamp}"
            events.append(
                _build_event(
                    session_id=session_id,
                    event_type="meeting.visual.slide",
                    producer_step_id="visual_events",
                    created_at=created_at,
                    media_start_seconds=timestamp,
                    media_end_seconds=timestamp,
                    confidence=_coerce_float(entry.get("separation_confidence")),
                    dedupe_key=dedupe_key,
                    payload=payload,
                    source_refs=source_refs,
                )
            )

        # A single context summary event for the analyzed window.
        context_start, context_end = _visual_time_bounds(visual_events, meeting_visual_events)
        slide_text = str(analysis.get("slide_text") or "")
        screen_share_text = str(analysis.get("screen_share_text") or "")
        chat_text = str(analysis.get("chat_text") or "")
        summary = analysis.get("meeting_visual_summary")
        if isinstance(summary, dict):
            slide_text = str(summary.get("slide_text") or slide_text)
            screen_share_text = str(summary.get("screen_share_text") or screen_share_text)
            chat_text = str(summary.get("chat_text") or chat_text)
        events.append(
            _build_event(
                session_id=session_id,
                event_type="meeting.visual.context",
                producer_step_id="visual_events",
                created_at=created_at,
                media_start_seconds=context_start,
                media_end_seconds=context_end,
                confidence=None,
                dedupe_key=f"{session_id}:visual:context:{context_start}:{context_end}",
                payload={
                    "slide_text": slide_text,
                    "screen_share_text": screen_share_text,
                    "chat_text": chat_text,
                },
                source_refs=source_refs,
            )
        )

        return {
            "events": events,
            "event_count": len(events),
            "slide_count": len(slide_entries),
            "status": status,
        }


def _visual_time_bounds(
    visual_events: List[Any],
    meeting_visual_events: List[Any],
) -> tuple[Optional[float], Optional[float]]:
    """Derive a (start, end) media window from frame timestamps when present."""

    timestamps: List[float] = []
    for collection in (visual_events, meeting_visual_events):
        for entry in collection:
            if not isinstance(entry, dict):
                continue
            value = _coerce_float(entry.get("timestamp_seconds"))
            if value is not None:
                timestamps.append(value)
    if not timestamps:
        return None, None
    return min(timestamps), max(timestamps)


def _descriptor_source_refs(descriptor: Any) -> List[Dict[str, Any]]:
    """Build portable source refs from an additive descriptor envelope."""

    if not isinstance(descriptor, dict):
        return []
    envelope = descriptor.get("descriptor_envelope")
    descriptor_id = str(descriptor.get("descriptor_id") or "")
    uri = ""
    if isinstance(envelope, dict):
        descriptor_id = str(envelope.get("descriptor_id") or descriptor_id)
        uri = str(envelope.get("uri") or "")
    if not uri:
        uri = str(descriptor.get("uri") or "")
    if not descriptor_id and not uri:
        return []
    return [{"descriptor_id": descriptor_id or None, "uri": uri or None}]


# ---------------------------------------------------------------------------
# 5. livepeer_meeting_summary@v1 (optional capability)
# ---------------------------------------------------------------------------

_ACTION_KEYWORDS = ("action", "todo", "to-do", "to do", "will ", "follow up", "follow-up")


class LivepeerMeetingSummaryManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Meeting Summary",
            "version": "v1",
            "short_description": "Summarize a meeting transcript and extract action items.",
            "long_description": MEETING_SUMMARY_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "summary",
                "action items",
                "meeting",
                "transcript",
                "task",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-clipboard-list",
                "blockPriority": 17,
            },
        }
    )

    type: Literal[
        "roboflow_livepeer_blocks/livepeer_meeting_summary@v1",
        "LivepeerMeetingSummary",
    ]
    transcript_text: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Full meeting transcript text to summarize.",
        examples=["$steps.transcript_events.text"],
    )
    transcript_events: Union[Selector(kind=[LIST_OF_VALUES_KIND]), List[Any]] = Field(
        default_factory=list,
        description="Optional list of livepeer.event.v1 transcript events for finer-grained summarization.",
        examples=["$steps.transcript_events.events"],
    )
    session_id: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Optional session id to stamp on the emitted summary event.",
        examples=["$steps.transcript_events.session_id"],
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="summary", kind=[STRING_KIND]),
            OutputDefinition(name="action_items", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="events", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="degraded", kind=[BOOLEAN_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(available=True, reason="extractive_summary_fallback")

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerMeetingSummaryV1(WorkflowBlock):
    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return []

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerMeetingSummaryManifest

    def run(
        self,
        transcript_text: str = "",
        transcript_events: Optional[List[Any]] = None,
        session_id: str = "",
    ) -> BlockResult:
        events_input = transcript_events if isinstance(transcript_events, list) else []
        segments = _summary_segments(transcript_text=transcript_text, transcript_events=events_input)
        resolved_session_id = str(session_id or "")
        if not resolved_session_id:
            resolved_session_id = _session_id_from_events(events_input)

        # No summarization LLM capability is bound in this block, so we always run
        # the deterministic extractive fallback and mark the result as degraded.
        degraded = True
        summary = _extractive_summary(transcript_text=transcript_text, segments=segments)
        action_items = _extract_action_items(transcript_text=transcript_text, segments=segments)

        created_at = _utc_now_iso()
        media_start, media_end = _segment_time_bounds(events_input)
        event = _build_event(
            session_id=resolved_session_id,
            event_type="meeting.summary",
            producer_step_id="meeting_summary",
            created_at=created_at,
            media_start_seconds=media_start,
            media_end_seconds=media_end,
            confidence=None,
            dedupe_key=f"{resolved_session_id}:summary",
            payload={
                "summary": summary,
                "action_items": action_items,
                "degraded": degraded,
                "method": "extractive",
            },
        )

        return {
            "summary": summary,
            "action_items": action_items,
            "events": [event],
            "degraded": degraded,
        }


def _summary_segments(
    *,
    transcript_text: str,
    transcript_events: List[Any],
) -> List[str]:
    """Collect candidate text segments from events, falling back to the raw text."""

    segments: List[str] = []
    for event in transcript_events:
        if not isinstance(event, dict):
            continue
        payload = event.get("payload")
        text = ""
        if isinstance(payload, dict):
            text = str(payload.get("text") or "")
        if not text:
            text = str(event.get("text") or "")
        text = text.strip()
        if text:
            segments.append(text)
    if not segments and transcript_text:
        segments = _split_sentences(transcript_text)
    return segments


def _split_sentences(text: str) -> List[str]:
    """Split text into trimmed, non-empty sentences."""

    pieces = re.split(r"(?<=[.!?])\s+", str(text or "").strip())
    return [piece.strip() for piece in pieces if piece.strip()]


def _extractive_summary(*, transcript_text: str, segments: List[str]) -> str:
    """Build an extractive summary from the first sentence plus longest segments."""

    sentences = _split_sentences(transcript_text)
    first_sentence = sentences[0] if sentences else (segments[0] if segments else "")

    longest = sorted(segments, key=lambda seg: len(seg), reverse=True)[:3]
    ordered: List[str] = []
    for candidate in [first_sentence, *longest]:
        candidate = candidate.strip()
        if candidate and candidate not in ordered:
            ordered.append(candidate)
    if not ordered and transcript_text.strip():
        ordered.append(transcript_text.strip())
    return " ".join(ordered)


def _extract_action_items(*, transcript_text: str, segments: List[str]) -> List[str]:
    """Heuristically extract action items from lines/segments."""

    candidates: List[str] = list(segments)
    if transcript_text:
        candidates.extend(line for line in str(transcript_text).splitlines())
        candidates.extend(_split_sentences(transcript_text))

    action_items: List[str] = []
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text:
            continue
        lowered = text.lower()
        if any(keyword in lowered for keyword in _ACTION_KEYWORDS):
            if text not in action_items:
                action_items.append(text)
    return action_items


def _segment_time_bounds(transcript_events: List[Any]) -> tuple[Optional[float], Optional[float]]:
    """Derive a (start, end) media window from transcript event timestamps."""

    starts: List[float] = []
    ends: List[float] = []
    for event in transcript_events:
        if not isinstance(event, dict):
            continue
        start = _coerce_float(event.get("media_start_seconds"))
        if start is None:
            start = _coerce_float(event.get("start"))
        end = _coerce_float(event.get("media_end_seconds"))
        if end is None:
            end = _coerce_float(event.get("end"))
        if start is not None:
            starts.append(start)
        if end is not None:
            ends.append(end)
    media_start = min(starts) if starts else None
    media_end = max(ends) if ends else None
    return media_start, media_end


def _session_id_from_events(transcript_events: List[Any]) -> str:
    """Pull a session id from the first transcript event that carries one."""

    for event in transcript_events:
        if isinstance(event, dict):
            value = event.get("session_id")
            if value:
                return str(value)
    return ""


__all__ = [
    "LivepeerStreamTranscriptionManifest",
    "LivepeerStreamTranscriptionV1",
    "LivepeerTranscriptEventsManifest",
    "LivepeerTranscriptEventsV1",
    "LivepeerScreenUnderstandingManifest",
    "LivepeerScreenUnderstandingV1",
    "LivepeerVisualEventsManifest",
    "LivepeerVisualEventsV1",
    "LivepeerMeetingSummaryManifest",
    "LivepeerMeetingSummaryV1",
]
