"""Map a raw workflow result into events + artifacts + search documents.

The Roboflow workflow returns the canonical outputs declared in BUILD_PLAN §7. This module
turns that raw result into the runtime's product contract:

- ``events``            list of ``livepeer.event.v1`` dicts (transcript + visual)
- ``artifacts``         list of ``{kind, path, step_id}`` for the artifact store
- ``search_documents``  list of ``SearchDocument`` dicts (transcript, visual, summary)

It prefers the ready-made event lists (``transcript_events`` / ``visual_events``) that the
event-normalizer blocks already emit; if those are absent it derives transcript events from
a raw ``transcript_events`` list (segment dicts). The video pipeline returns a ``list`` of
result dicts (one per frame/output set) — this module accepts either a dict or a list and
merges every result. Event/artifact lists are concatenated and later scalar fields win.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .. import ids
from .timebase import utc_now_iso

# Workflow result -> (artifact kind, producer step id). Path fields the runtime persists.
_ARTIFACT_PATH_FIELDS: List[tuple[str, str, str]] = [
    ("transcript_events_jsonl_path", "transcript", "transcript_events"),
    ("transcript_text_path", "transcript_text", "transcript_events"),
    ("transcript_result_json_path", "transcript_result", "stream_transcription"),
    ("slides_manifest_path", "slides_manifest", "screen_understanding"),
    ("visual_events_jsonl_path", "visual", "visual_events"),
    ("visual_result_json_path", "visual_result", "screen_understanding"),
    ("recording_path", "recording", "vdo_media_source"),
]


def _merge_results(raw_result: Any) -> Dict[str, Any]:
    """Accept a dict or pipeline ``list[dict]`` and merge every result."""

    if isinstance(raw_result, list):
        merged: Dict[str, Any] = {}
        list_fields = {
            "events",
            "transcript_events",
            "visual_events",
            "artifacts",
            "visual_artifacts",
            "search_documents",
        }
        for item in raw_result:
            if not isinstance(item, dict):
                continue
            for key, value in item.items():
                if key in list_fields and isinstance(value, list):
                    merged.setdefault(key, []).extend(value)
                else:
                    merged[key] = value
        return merged
    if isinstance(raw_result, dict):
        return raw_result
    return {}


def _coerce_float(value: Any) -> Optional[float]:
    try:
        if value is None:
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _coerce_event(
    session_id: str,
    raw_event: Any,
    *,
    default_event_type: str,
    producer_step_id: Optional[str],
    created_at: str,
) -> Optional[Dict[str, Any]]:
    """Normalize a single event-like dict into the ``livepeer.event.v1`` shape."""

    if not isinstance(raw_event, dict):
        return None

    event: Dict[str, Any] = dict(raw_event)
    foreign_session_id = event.get("session_id")
    # The persisted envelope is runtime-owned even when the runner has its own
    # transport-event schema.
    event["schema_version"] = "livepeer.event.v1"
    event["session_id"] = session_id
    event.setdefault("event_id", ids.event_id())
    event.setdefault("event_type", default_event_type)
    # Runner protocols may expose epoch-valued transport timestamps under
    # ``created_at``. The durable event schema requires an ISO string; preserve
    # valid producer strings, but use the runtime timestamp for incompatible
    # foreign values instead of allowing normalization to fail.
    if not isinstance(event.get("created_at"), str) or not event["created_at"].strip():
        event["created_at"] = created_at
    if producer_step_id is not None:
        event.setdefault("producer_step_id", producer_step_id)
    event.setdefault("source_refs", [])
    event.setdefault("artifact_refs", [])
    event.setdefault("causal_event_ids", [])
    payload = event.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    if foreign_session_id and foreign_session_id != session_id:
        payload.setdefault("source_session_id", foreign_session_id)
    event["payload"] = payload
    dedupe_key = event.get("dedupe_key")
    if dedupe_key and not str(dedupe_key).startswith(f"{session_id}:"):
        event["dedupe_key"] = f"{session_id}:{dedupe_key}"
    return event


def _event_identity(event: Dict[str, Any]) -> tuple[str, str] | None:
    """Return a stable producer identity for cross-field event de-duplication."""

    event_id = str(event.get("event_id") or "").strip()
    if event_id:
        return ("event_id", event_id)
    dedupe_key = str(event.get("dedupe_key") or "").strip()
    if dedupe_key:
        return ("dedupe_key", dedupe_key)
    return None


def _derive_transcript_events(
    session_id: str,
    segments: Any,
    *,
    created_at: str,
    producer_step_id: str = "stream_transcription",
) -> List[Dict[str, Any]]:
    """Derive transcript events from a list of raw segment dicts."""

    events: List[Dict[str, Any]] = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        start = _coerce_float(segment.get("media_start_seconds"))
        if start is None:
            start = _coerce_float(segment.get("start") or segment.get("start_seconds"))
        end = _coerce_float(segment.get("media_end_seconds"))
        if end is None:
            end = _coerce_float(segment.get("end") or segment.get("end_seconds"))
        speaker = segment.get("speaker") or segment.get("speaker_id")
        text = segment.get("text", "")
        payload = segment.get("payload")
        if not isinstance(payload, dict):
            payload = {"text": text}
            if speaker is not None:
                payload["speaker"] = speaker
        dedupe = segment.get("dedupe_key")
        if dedupe is None:
            dedupe = f"{session_id}:transcript:{start}:{end}:{speaker}"
        elif not str(dedupe).startswith(f"{session_id}:"):
            dedupe = f"{session_id}:{dedupe}"
        events.append(
            {
                "schema_version": "livepeer.event.v1",
                "event_id": segment.get("event_id") or ids.event_id(),
                "session_id": session_id,
                "event_type": segment.get("event_type", "meeting.transcript.segment"),
                "producer_step_id": producer_step_id,
                "created_at": created_at,
                "media_start_seconds": start,
                "media_end_seconds": end,
                "confidence": _coerce_float(segment.get("confidence")),
                "dedupe_key": dedupe,
                "source_refs": [],
                "artifact_refs": [],
                "causal_event_ids": [],
                "payload": payload,
            }
        )
    return events


def _transcript_search_doc(session_id: str, event: Dict[str, Any]) -> Dict[str, Any]:
    payload = event.get("payload") or {}
    text = payload.get("text") if isinstance(payload, dict) else ""
    return {
        "schema_version": "livepeer.search_document.v1",
        "doc_id": ids.document_id(),
        "session_id": session_id,
        "kind": "transcript",
        "text": text or "",
        "media_start_seconds": event.get("media_start_seconds"),
        "media_end_seconds": event.get("media_end_seconds"),
        "source_event_id": event.get("event_id"),
        "metadata": {
            "speaker": payload.get("speaker") if isinstance(payload, dict) else None,
            "event_type": event.get("event_type"),
        },
    }


def _visual_search_doc(session_id: str, event: Dict[str, Any]) -> Dict[str, Any]:
    payload = event.get("payload") or {}
    text = ""
    if isinstance(payload, dict):
        text = (
            payload.get("text")
            or payload.get("slide_text")
            or payload.get("caption")
            or payload.get("description")
            or ""
        )
    return {
        "schema_version": "livepeer.search_document.v1",
        "doc_id": ids.document_id(),
        "session_id": session_id,
        "kind": "visual",
        "text": text or "",
        "media_start_seconds": event.get("media_start_seconds"),
        "media_end_seconds": event.get("media_end_seconds"),
        "source_event_id": event.get("event_id"),
        "metadata": {"event_type": event.get("event_type")},
    }


def _coerce_search_document(
    session_id: str,
    raw_document: Any,
) -> Optional[Dict[str, Any]]:
    """Normalize a recipe/workflow supplied search document.

    Recipe results are allowed to contribute arbitrary product-specific search
    documents, but identity and session provenance remain runtime-owned.
    """

    if not isinstance(raw_document, dict):
        return None
    document = dict(raw_document)
    document.setdefault("schema_version", "livepeer.search_document.v1")
    document["session_id"] = session_id
    document.setdefault("doc_id", ids.document_id())
    document.setdefault("kind", "workflow")
    document.setdefault("text", "")
    metadata = document.get("metadata")
    document["metadata"] = metadata if isinstance(metadata, dict) else {}
    return document


def _extract_summary_text(result: Dict[str, Any]) -> Optional[str]:
    """Find a summary string in the result, if a summary step produced one."""

    summary = result.get("summary")
    if isinstance(summary, str) and summary.strip():
        return summary
    if isinstance(summary, dict):
        text = summary.get("summary") or summary.get("text")
        if isinstance(text, str) and text.strip():
            return text
    meeting = result.get("meeting_summary")
    if isinstance(meeting, dict):
        text = meeting.get("summary") or meeting.get("text")
        if isinstance(text, str) and text.strip():
            return text
    if isinstance(meeting, str) and meeting.strip():
        return meeting
    return None


def normalize_result(
    session: Any,
    raw_result: Any,
    *,
    step_ids: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Normalize a raw workflow result into events + artifacts + search docs.

    ``session`` provides ``session_id`` (a :class:`Session` or anything with that
    attribute). ``raw_result`` may be a dict or the engine's ``list[dict]``. ``step_ids``
    optionally overrides the producer step id used per logical role
    (``transcription`` / ``visual`` / ``summary``).
    """

    session_id = getattr(session, "session_id", None) or "sess_unknown"
    result = _merge_results(raw_result)
    steps = step_ids or {}
    created_at = utc_now_iso()

    transcript_step = steps.get("transcription", "stream_transcription")
    visual_step = steps.get("visual", "screen_understanding")
    summary_step = steps.get("summary", "meeting_summary")

    events: List[Dict[str, Any]] = []
    search_documents: List[Dict[str, Any]] = []

    # --- transcript events: prefer ready-made list, else derive from segments ---
    transcript_events_raw = result.get("transcript_events")
    transcript_events: List[Dict[str, Any]] = []
    if isinstance(transcript_events_raw, list) and transcript_events_raw:
        looks_like_events = isinstance(transcript_events_raw[0], dict) and (
            "event_type" in transcript_events_raw[0]
            or "event_id" in transcript_events_raw[0]
            or transcript_events_raw[0].get("schema_version") == "livepeer.event.v1"
        )
        if looks_like_events:
            for raw_event in transcript_events_raw:
                coerced = _coerce_event(
                    session_id,
                    raw_event,
                    default_event_type="meeting.transcript.segment",
                    producer_step_id=transcript_step,
                    created_at=created_at,
                )
                if coerced is not None:
                    transcript_events.append(coerced)
        else:
            transcript_events = _derive_transcript_events(
                session_id,
                transcript_events_raw,
                created_at=created_at,
                producer_step_id=transcript_step,
            )
    events.extend(transcript_events)
    for event in transcript_events:
        search_documents.append(_transcript_search_doc(session_id, event))

    # --- visual events: prefer ready-made list ---
    visual_events_raw = result.get("visual_events")
    visual_events: List[Dict[str, Any]] = []
    if isinstance(visual_events_raw, list):
        for raw_event in visual_events_raw:
            coerced = _coerce_event(
                session_id,
                raw_event,
                default_event_type="meeting.visual.context",
                producer_step_id=visual_step,
                created_at=created_at,
            )
            if coerced is not None:
                visual_events.append(coerced)
    events.extend(visual_events)
    for event in visual_events:
        search_documents.append(_visual_search_doc(session_id, event))
    normalized_event_identities = {
        identity
        for event in events
        if (identity := _event_identity(event)) is not None
    }

    # --- generic recipe/workflow events and search documents ---
    # Whole-media recipes emit product-specific event kinds (for example
    # clip.selected and publish.ready). They use the same runtime-owned
    # envelope rather than adding pack-specific normalizers.
    generic_events_raw = result.get("events")
    if isinstance(generic_events_raw, list):
        for raw_event in generic_events_raw:
            coerced = _coerce_event(
                session_id,
                raw_event,
                default_event_type="workflow.event",
                producer_step_id=None,
                created_at=created_at,
            )
            if coerced is not None:
                identity = _event_identity(coerced)
                if identity is not None and identity in normalized_event_identities:
                    continue
                events.append(coerced)
                if identity is not None:
                    normalized_event_identities.add(identity)

    generic_search_raw = result.get("search_documents")
    if isinstance(generic_search_raw, list):
        for raw_document in generic_search_raw:
            coerced = _coerce_search_document(session_id, raw_document)
            if coerced is not None:
                search_documents.append(coerced)

    # --- summary doc (if a summary is present) ---
    summary_text = _extract_summary_text(result)
    if summary_text:
        summary_event_id = ids.event_id()
        events.append(
            {
                "schema_version": "livepeer.event.v1",
                "event_id": summary_event_id,
                "session_id": session_id,
                "event_type": "meeting.summary",
                "producer_step_id": summary_step,
                "created_at": created_at,
                "media_start_seconds": None,
                "media_end_seconds": None,
                "confidence": None,
                "dedupe_key": f"{session_id}:summary",
                "source_refs": [],
                "artifact_refs": [],
                "causal_event_ids": [],
                "payload": {"summary": summary_text},
            }
        )
        search_documents.append(
            {
                "schema_version": "livepeer.search_document.v1",
                "doc_id": ids.document_id(),
                "session_id": session_id,
                "kind": "summary",
                "text": summary_text,
                "media_start_seconds": None,
                "media_end_seconds": None,
                "source_event_id": summary_event_id,
                "metadata": {"event_type": "meeting.summary"},
            }
        )

    # --- artifacts: every present path field maps to one artifact entry ---
    artifacts: List[Dict[str, Any]] = []
    generic_artifacts = result.get("artifacts")
    if isinstance(generic_artifacts, list):
        for raw_artifact in generic_artifacts:
            if not isinstance(raw_artifact, dict) or not raw_artifact.get("path"):
                continue
            artifact = dict(raw_artifact)
            artifact.setdefault("kind", "artifact")
            artifact.setdefault("step_id", "runtime_recipe")
            artifacts.append(artifact)
    for field_name, kind, step_id in _ARTIFACT_PATH_FIELDS:
        path_value = result.get(field_name)
        if path_value:
            artifacts.append(
                {
                    "kind": kind,
                    "path": str(path_value),
                    "step_id": steps.get(kind, step_id),
                    "result_field": field_name,
                }
            )

    return {
        "events": events,
        "artifacts": artifacts,
        "search_documents": search_documents,
    }


__all__ = ["normalize_result"]
