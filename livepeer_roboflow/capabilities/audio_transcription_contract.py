"""Profile-owned realtime transcription contracts.

The built-in transcription driver speaks reviewed persistent WebSocket and
hybrid Trickle-input/WebSocket-event families. Compatible applications may
vary profile-owned framing such as paths, terminal messages, audio bounds,
event names, and declared session parameters.

Those differences are *profile data*, not driver logic. This module turns the
``networkBinding.constraints`` block of a reviewed interface profile into a
:class:`WebSocketTranscriptionContract` and decodes server events into one
normalized frame shape, so the transport never branches on an application
name (see ``AGENTS.md``: "Transports never branch on task, block, model, or
application names").

Normalized frame shape::

    {"text": str, "final": bool, "start": float, "end": float,
     "language": str | None}
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping


FLAT_TRANSCRIPT_EVENTS = "flat_transcript_v1"
VLLM_TRICKLE_TRANSCRIPT_EVENTS = "vllm_realtime_trickle_v1"

SUPPORTED_EVENT_SCHEMAS = (
    FLAT_TRANSCRIPT_EVENTS,
    VLLM_TRICKLE_TRANSCRIPT_EVENTS,
)


class TranscriptionContractError(ValueError):
    """A reviewed profile declared a contract this kit cannot speak."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class WebSocketTranscriptionContract:
    """One application's reviewed realtime transcription protocol.

    The historical class name is retained for compatibility. ``connection_type``
    determines whether ``path`` is the direct WebSocket endpoint or whether the
    hybrid Trickle fields below are used.
    """

    connection_type: str = "persistent_websocket"
    path: str = "/transcribe"
    terminal_kind: str = "text"
    terminal_text: str = "eos"
    terminal_payload: Mapping[str, Any] = field(default_factory=dict)
    event_schema: str = FLAT_TRANSCRIPT_EVENTS
    sample_rate_hz: int = 16_000
    channels: int = 1
    sample_width_bytes: int = 2
    chunk_ms: int = 100
    segment_ms: int = 500
    input_mime_type: str = "audio/raw"
    websocket_path: str = "/ws"
    input_url_field: str = "in"
    websocket_path_field: str = "ws"
    progress_event_type: str = "progress"
    progress_bytes_field: str = "audio_bytes"
    delta_event_type: str = "delta"
    done_event_type: str = "done"
    stats_event_type: str = "stats"
    max_event_bytes: int = 1024 * 1024
    max_events: int = 20_000
    input_queue_size: int = 32
    event_queue_size: int = 256
    #: Session tuning the application reads from the connect query string,
    #: as ``{name: default}``. Only declared names are ever sent.
    query_parameters: Mapping[str, Any] = field(default_factory=dict)

    @property
    def bytes_per_second(self) -> int:
        return self.sample_rate_hz * self.channels * self.sample_width_bytes

    def terminal_message(self) -> tuple[str, str]:
        """Return ``(kind, payload)`` for the client's end-of-stream message."""

        if self.terminal_kind == "json":
            return "text", json.dumps(
                dict(self.terminal_payload), sort_keys=True, separators=(",", ":")
            )
        return "text", self.terminal_text


LEGACY_REALTIME_CONTRACT = WebSocketTranscriptionContract()


def contract_from_profile_constraints(
    constraints: Mapping[str, Any] | None,
    *,
    connection_type: str = "persistent_websocket",
) -> WebSocketTranscriptionContract:
    """Build a contract from a reviewed profile's ``networkBinding.constraints``.

    Selected profile data is trusted installed code and therefore fails closed
    when its application contract is absent or incomplete. Silently speaking
    the legacy protocol for a different selected application can reserve one
    app and connect with another app's path or terminal message.
    """

    if not isinstance(constraints, Mapping):
        raise TranscriptionContractError(
            "profile_contract_missing",
            "interface profile omitted networkBinding.constraints",
        )
    application = constraints.get("applicationContract")
    if not isinstance(application, Mapping):
        raise TranscriptionContractError(
            "profile_contract_missing",
            "interface profile omitted constraints.applicationContract",
        )

    path = _optional_path(application.get("path"))
    event_schema = application.get("serverEventSchema")
    if not isinstance(event_schema, str) or not event_schema.strip():
        raise TranscriptionContractError(
            "profile_event_schema_missing",
            "interface profile omitted applicationContract.serverEventSchema",
        )
    if event_schema not in SUPPORTED_EVENT_SCHEMAS:
        raise TranscriptionContractError(
            "profile_event_schema_unsupported",
            f"interface profile declared unsupported server event schema {event_schema!r}",
        )

    if connection_type == "persistent_websocket":
        terminal_kind, terminal_text, terminal_payload = _terminal(
            application.get("clientTerminal")
        )
    elif connection_type == "trickle_session":
        terminal_kind, terminal_text, terminal_payload = ("close_input", "", {})
    else:
        raise TranscriptionContractError(
            "profile_connection_unsupported",
            f"transcription profile declared unsupported connection type {connection_type!r}",
        )
    audio = application.get("clientAudio")
    sample_rate = _positive_int(
        (audio or {}).get("sampleRateHz") if isinstance(audio, Mapping) else None,
        default=LEGACY_REALTIME_CONTRACT.sample_rate_hz,
        field="clientAudio.sampleRateHz",
    )
    channels = _positive_int(
        (audio or {}).get("channels") if isinstance(audio, Mapping) else None,
        default=LEGACY_REALTIME_CONTRACT.channels,
        field="clientAudio.channels",
    )
    chunk_ms = _positive_int(
        (audio or {}).get("chunkMs") if isinstance(audio, Mapping) else None,
        default=LEGACY_REALTIME_CONTRACT.chunk_ms,
        field="clientAudio.chunkMs",
    )
    trickle = application.get("trickleInput")
    websocket = application.get("websocketEvents")
    backpressure = application.get("backpressure")
    limits = application.get("limits")
    if connection_type == "trickle_session":
        if not isinstance(trickle, Mapping) or not isinstance(websocket, Mapping):
            raise TranscriptionContractError(
                "profile_contract_missing",
                "trickle transcription requires trickleInput and websocketEvents contracts",
            )
        websocket_path = _optional_path(websocket.get("path"))
        input_mime_type = _required_string(
            trickle.get("mimeType"), field="trickleInput.mimeType"
        )
        input_url_field = _required_string(
            trickle.get("responseField"), field="trickleInput.responseField"
        )
        websocket_path_field = _required_string(
            websocket.get("responseField"), field="websocketEvents.responseField"
        )
        progress_event_type = _required_string(
            (backpressure or {}).get("eventType")
            if isinstance(backpressure, Mapping)
            else None,
            field="backpressure.eventType",
        )
        progress_bytes_field = _required_string(
            (backpressure or {}).get("audioBytesField")
            if isinstance(backpressure, Mapping)
            else None,
            field="backpressure.audioBytesField",
        )
    else:
        websocket_path = "/ws"
        input_mime_type = "audio/raw"
        input_url_field = "in"
        websocket_path_field = "ws"
        progress_event_type = "progress"
        progress_bytes_field = "audio_bytes"
    return WebSocketTranscriptionContract(
        connection_type=connection_type,
        query_parameters=_query_parameters(application.get("queryParameters")),
        path=path,
        terminal_kind=terminal_kind,
        terminal_text=terminal_text,
        terminal_payload=terminal_payload,
        event_schema=event_schema,
        sample_rate_hz=sample_rate,
        channels=channels,
        chunk_ms=chunk_ms,
        segment_ms=_positive_int(
            (trickle or {}).get("segmentMs") if isinstance(trickle, Mapping) else None,
            default=500,
            field="trickleInput.segmentMs",
        ),
        input_mime_type=input_mime_type,
        websocket_path=websocket_path,
        input_url_field=input_url_field,
        websocket_path_field=websocket_path_field,
        progress_event_type=progress_event_type,
        progress_bytes_field=progress_bytes_field,
        delta_event_type=_optional_string(
            (websocket or {}).get("deltaEventType")
            if isinstance(websocket, Mapping)
            else None,
            default="delta",
        ),
        done_event_type=_optional_string(
            (websocket or {}).get("doneEventType")
            if isinstance(websocket, Mapping)
            else None,
            default="done",
        ),
        stats_event_type=_optional_string(
            (websocket or {}).get("statsEventType")
            if isinstance(websocket, Mapping)
            else None,
            default="stats",
        ),
        max_event_bytes=_positive_int(
            (limits or {}).get("maxEventBytes") if isinstance(limits, Mapping) else None,
            default=1024 * 1024,
            field="limits.maxEventBytes",
        ),
        max_events=_positive_int(
            (limits or {}).get("maxEvents") if isinstance(limits, Mapping) else None,
            default=20_000,
            field="limits.maxEvents",
        ),
        input_queue_size=_positive_int(
            (limits or {}).get("inputQueueSize") if isinstance(limits, Mapping) else None,
            default=32,
            field="limits.inputQueueSize",
        ),
        event_queue_size=_positive_int(
            (limits or {}).get("eventQueueSize") if isinstance(limits, Mapping) else None,
            default=256,
            field="limits.eventQueueSize",
        ),
    )


def decode_transcript_event(
    payload: Any, contract: WebSocketTranscriptionContract
) -> dict[str, Any] | None:
    """Decode one flat-transcript server event into a normalized frame."""

    if contract.event_schema == FLAT_TRANSCRIPT_EVENTS:
        return _decode_flat_frame(payload)
    return decode_stream_event(payload, contract)


def decode_stream_event(
    payload: Any, contract: WebSocketTranscriptionContract
) -> dict[str, Any] | None:
    """Normalize one hybrid runner event without exposing transport objects."""

    if not isinstance(payload, Mapping):
        raise TranscriptionContractError(
            "malformed_result", "transcription application returned a malformed event"
        )
    event_type = payload.get("type")
    if not isinstance(event_type, str) or not event_type.strip():
        raise TranscriptionContractError(
            "malformed_result", "transcription application event omitted type"
        )
    if event_type == contract.progress_event_type:
        consumed = payload.get(contract.progress_bytes_field)
        if type(consumed) is not int or consumed < 0:
            raise TranscriptionContractError(
                "malformed_result", "transcription progress event omitted audio bytes"
            )
        return {
            "event_type": "audio.progress",
            "audio_bytes": consumed,
            "raw_event_type": event_type,
        }
    if event_type == contract.delta_event_type:
        delta = payload.get("delta")
        transcript = payload.get("transcript")
        if not isinstance(delta, str) or not isinstance(transcript, str):
            raise TranscriptionContractError(
                "malformed_result", "transcription delta event omitted text"
            )
        return {
            "event_type": "transcript.segment",
            "text": transcript,
            "delta": delta,
            "final": False,
            "is_final": False,
            "word_count": _optional_non_negative_int(payload.get("word_count")),
            "sentiment": _optional_text(payload.get("sentiment")),
            "raw_event_type": event_type,
        }
    if event_type == contract.done_event_type:
        transcript = payload.get("transcript")
        if not isinstance(transcript, str) or not transcript.strip():
            raise TranscriptionContractError(
                "malformed_result", "transcription done event omitted final text"
            )
        return {
            "event_type": "transcript.session.finished",
            "text": transcript.strip(),
            "final": True,
            "is_final": True,
            "word_count": _optional_non_negative_int(payload.get("word_count")),
            "sentiment": _optional_text(payload.get("sentiment")),
            "raw_event_type": event_type,
        }
    if event_type == contract.stats_event_type:
        return {
            "event_type": "audio.stream.stats",
            "final": True,
            "is_final": True,
            "payload": dict(payload),
            "raw_event_type": event_type,
        }
    if event_type == "error" or isinstance(payload.get("error"), Mapping):
        raise TranscriptionContractError(
            "runner_rejected", "transcription application reported an error"
        )
    return None


def _decode_flat_frame(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TranscriptionContractError(
            "malformed_result", "transcription application returned a malformed frame"
        )
    text = value.get("text")
    final = value.get("final")
    start = value.get("start")
    end = value.get("end")
    if (
        not isinstance(text, str)
        or type(final) is not bool
        or isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, (int, float))
        or not isinstance(end, (int, float))
    ):
        raise TranscriptionContractError(
            "malformed_result", "transcription application returned a malformed frame"
        )
    frame: dict[str, Any] = {
        "text": text,
        "final": final,
        "start": _finite_timing(start, end)[0],
        "end": _finite_timing(start, end)[1],
    }
    language = value.get("language")
    if isinstance(language, str) and language.strip():
        frame["language"] = language.strip()
    return frame


def _finite_timing(start: Any, end: Any) -> tuple[float, float]:
    start_value = float(start)
    end_value = float(end)
    if (
        not math.isfinite(start_value)
        or not math.isfinite(end_value)
        or start_value < 0
        or end_value < start_value
    ):
        raise TranscriptionContractError(
            "malformed_result", "transcription application returned invalid timing"
        )
    return start_value, end_value


def _terminal(value: Any) -> tuple[str, str, Mapping[str, Any]]:
    if not isinstance(value, Mapping):
        raise TranscriptionContractError(
            "profile_terminal_invalid",
            "applicationContract.clientTerminal must be an object",
        )
    kind = value.get("kind")
    if kind == "json":
        payload = value.get("payload")
        if not isinstance(payload, Mapping) or not payload:
            raise TranscriptionContractError(
                "profile_terminal_invalid",
                "json client terminal requires a non-empty payload object",
            )
        return ("json", "", dict(payload))
    text = value.get("text")
    if not isinstance(text, str) or not text.strip():
        raise TranscriptionContractError(
            "profile_terminal_invalid",
            "text client terminal requires a non-empty text value",
        )
    return ("text", text, {})


def _query_parameters(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    declared: dict[str, Any] = {}
    for name, spec in value.items():
        if not isinstance(name, str) or not name.strip():
            raise TranscriptionContractError(
                "profile_query_invalid", "queryParameters names must be non-empty strings"
            )
        default = spec.get("default") if isinstance(spec, Mapping) else None
        declared[name.strip()] = default
    return declared


def selected_query_values(
    contract: WebSocketTranscriptionContract, requested: Mapping[str, Any] | None
) -> dict[str, str]:
    """Keep only the query parameters the reviewed profile declares.

    An undeclared name is dropped rather than forwarded, so a block input can
    never smuggle an arbitrary parameter onto the application URL.
    """

    if not contract.query_parameters:
        return {}
    values: dict[str, str] = {}
    for name in contract.query_parameters:
        candidate = (requested or {}).get(name)
        if candidate is None or isinstance(candidate, bool):
            continue
        if isinstance(candidate, str) and not candidate.strip():
            continue
        values[name] = str(candidate).strip() if isinstance(candidate, str) else str(candidate)
    return values


def _optional_path(value: Any) -> str:
    if not isinstance(value, str) or not value.startswith("/"):
        raise TranscriptionContractError(
            "profile_path_invalid",
            "applicationContract.path must be an absolute path",
        )
    return value.rstrip("/") or "/"


def _positive_int(value: Any, *, default: int, field: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise TranscriptionContractError(
            "profile_audio_invalid", f"{field} must be a positive integer"
        )
    return value


def _required_string(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TranscriptionContractError(
            "profile_contract_invalid", f"{field} must be a non-empty string"
        )
    return value.strip()


def _optional_string(value: Any, *, default: str) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else default


def _optional_non_negative_int(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _optional_text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "FLAT_TRANSCRIPT_EVENTS",
    "VLLM_TRICKLE_TRANSCRIPT_EVENTS",
    "LEGACY_REALTIME_CONTRACT",
    "SUPPORTED_EVENT_SCHEMAS",
    "TranscriptionContractError",
    "WebSocketTranscriptionContract",
    "contract_from_profile_constraints",
    "decode_transcript_event",
    "decode_stream_event",
]


def _manifest_roots() -> tuple[Any, ...]:
    from ..resources import asset_path

    roots: list[Any] = [asset_path("capability-manifests")]
    try:
        from ..extensions import load_installed_livepeer_capabilities

        roots.extend(load_installed_livepeer_capabilities().manifest_roots)
    except Exception:
        # Installed-plugin discovery is additive; a broken plugin must not
        # stop a built-in profile from resolving its own contract.
        pass
    return tuple(roots)


@lru_cache(maxsize=None)
def contract_for_manifest(manifest: str) -> WebSocketTranscriptionContract:
    """Load one reviewed profile manifest and build its WebSocket contract."""

    if not manifest:
        raise TranscriptionContractError(
            "profile_manifest_missing", "selected interface profile omitted its manifest"
        )
    for root in _manifest_roots():
        candidate = Path(str(root)) / manifest
        if not candidate.is_file():
            continue
        try:
            document = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TranscriptionContractError(
                "profile_manifest_invalid",
                f"selected interface profile manifest {manifest!r} is unreadable or invalid",
            ) from exc
        if not isinstance(document, Mapping):
            raise TranscriptionContractError(
                "profile_manifest_invalid",
                f"selected interface profile manifest {manifest!r} must contain an object",
            )
        binding = document.get("networkBinding")
        if not isinstance(binding, Mapping):
            raise TranscriptionContractError(
                "profile_contract_missing",
                f"selected interface profile manifest {manifest!r} omitted networkBinding",
            )
        return contract_from_profile_constraints(
            binding.get("constraints"),
            connection_type=str(binding.get("connectionType") or "persistent_websocket"),
        )
    raise TranscriptionContractError(
        "profile_manifest_missing",
        f"selected interface profile manifest {manifest!r} is not installed",
    )


def contract_for_declaration(declaration: Any) -> WebSocketTranscriptionContract:
    """Build the contract for a bundle's selected interface-profile declaration."""

    manifest = getattr(declaration, "manifest", "") if declaration is not None else ""
    return contract_for_manifest(str(manifest or ""))


__all__ += [
    "contract_for_declaration",
    "contract_for_manifest",
    "selected_query_values",
]
