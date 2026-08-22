"""Drivers for the source-documented Moatus audio runner protocols."""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass
import json
import math
import re
import time
from typing import Any, Mapping, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

AUDIO_DIARIZED_STREAM_CAPABILITY = "audio.diarized_transcription.stream"
AUDIO_DIARIZED_BATCH_CAPABILITY = "audio.diarized_transcription.batch"
MOATUS_AUDIO_DIARIZED_STREAM_APP = "moatus/audio-diarized-transcription-stream"
MOATUS_AUDIO_DIARIZED_BATCH_APP = "moatus/audio-diarized-transcription"
AUDIO_DIARIZED_STREAM_PROFILE = "livepeer.audio-diarized-transcription.websocket@v1"
AUDIO_DIARIZED_BATCH_PROFILE = "openai.audio-transcriptions.multipart@1"

PCM_SAMPLE_WIDTH_BYTES = 2
DEFAULT_FRAME_BYTES = 2_560
MAX_PCM_BYTES = 32 * 1024 * 1024
MAX_STREAM_EVENTS = 20_000
MAX_EVENT_BYTES = 1024 * 1024
_SESSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class MoatusAudioProtocolError(ValueError):
    """Stable, body-free failure at the documented audio protocol boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


class GatewayConnectionApplicationClient(Protocol):
    async def execute(self, **kwargs: Any) -> Mapping[str, Any]: ...


@dataclass(frozen=True)
class PreparedStreamingCall:
    pcm16: bytes
    session_id: str
    frame_bytes: int
    timeout_seconds: float


class MoatusAudioDiarizedStreamingDriver:
    """Bounded client for the runner's documented PCM16 WebSocket framing.

    The sibling runner source precisely defines this protocol. The advertised
    Gateway app remains unverified, so its profile retains
    ``verification.status=unverified`` even though this driver is executable
    against an injected offline reservation and WebSocket fixture.
    """

    driver_id = "audio.diarized-transcription.websocket@v1"

    def __init__(
        self,
        *,
        app: str = MOATUS_AUDIO_DIARIZED_STREAM_APP,
        profile: str = AUDIO_DIARIZED_STREAM_PROFILE,
        websocket_connector: Any = None,
    ) -> None:
        self.app = str(app or MOATUS_AUDIO_DIARIZED_STREAM_APP)
        self.profile = str(profile or AUDIO_DIARIZED_STREAM_PROFILE)
        self._websocket_connector = websocket_connector

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedStreamingCall:
        pcm16 = _decode_base64_audio(
            inputs.get("pcm16_base64"),
            maximum=MAX_PCM_BYTES,
            code="audio_stream_pcm_invalid",
        )
        if len(pcm16) % PCM_SAMPLE_WIDTH_BYTES:
            raise MoatusAudioProtocolError(
                "audio_stream_pcm_invalid",
                "PCM16 content must contain complete little-endian int16 samples",
            )
        frame_bytes = _positive_even_int(
            inputs.get("frame_bytes", DEFAULT_FRAME_BYTES),
            code="audio_stream_frame_size_invalid",
            maximum=1024 * 1024,
        )
        session_id = _optional_session_id(inputs.get("stream_key"))
        return PreparedStreamingCall(
            pcm16=pcm16,
            session_id=session_id,
            frame_bytes=frame_bytes,
            timeout_seconds=_timeout_seconds(inputs.get("timeout_seconds"), deadline),
        )

    async def invoke(
        self,
        application: GatewayConnectionApplicationClient,
        prepared: PreparedStreamingCall,
    ) -> Mapping[str, Any]:
        async def protocol(view: Any, remaining: float) -> Mapping[str, Any]:
            app_url = str(getattr(view, "app_url", "") or "").strip()
            if not app_url:
                raise MoatusAudioProtocolError(
                    "audio_stream_reservation_invalid",
                    "reserved streaming application omitted its WebSocket URL",
                )
            return await self._run_protocol(
                app_url,
                prepared,
                timeout_seconds=min(prepared.timeout_seconds, remaining),
            )

        raw = await application.execute(protocol=protocol)
        if not isinstance(raw, Mapping):
            raise MoatusAudioProtocolError(
                "audio_stream_response_malformed",
                "streaming application returned a non-object carrier",
            )
        return dict(raw)

    async def _run_protocol(
        self,
        app_url: str,
        prepared: PreparedStreamingCall,
        *,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        connector = self._websocket_connector
        if connector is None:
            from websockets.asyncio.client import connect

            connector = connect
        uri = _session_uri(app_url, prepared.session_id)
        deadline = time.monotonic() + timeout_seconds
        events: list[dict[str, Any]] = []
        async with connector(uri, max_size=MAX_EVENT_BYTES) as websocket:
            snapshot = await _receive_event(websocket, deadline)
            _require_event_type(snapshot, "session.snapshot")
            events.append(snapshot)
            for offset in range(0, len(prepared.pcm16), prepared.frame_bytes):
                await _bounded_send(
                    websocket,
                    prepared.pcm16[offset : offset + prepared.frame_bytes],
                    deadline,
                )
            await _bounded_send(websocket, json.dumps({"type": "finish"}), deadline)
            while True:
                if len(events) >= MAX_STREAM_EVENTS:
                    raise MoatusAudioProtocolError(
                        "audio_stream_event_limit_exceeded",
                        "streaming application exceeded the finite event bound",
                    )
                event = await _receive_event(websocket, deadline)
                if isinstance(event.get("error"), Mapping):
                    error_type = str(event["error"].get("type") or "remote_error")
                    raise MoatusAudioProtocolError(
                        "audio_stream_remote_error",
                        f"streaming application reported {error_type}",
                    )
                event_type = str(event.get("event_type") or "").strip()
                if not event_type:
                    raise MoatusAudioProtocolError(
                        "audio_stream_event_malformed",
                        "streaming application event omitted event_type",
                    )
                events.append(event)
                if event_type == "transcript.session.finished":
                    break
        return _stream_result(events, sent_audio_bytes=len(prepared.pcm16))

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        inner = result.get("result")
        if not isinstance(inner, Mapping):
            raise MoatusAudioProtocolError(
                "audio_stream_response_malformed",
                "streaming adapter response omitted its finite result",
            )
        events = inner.get("events")
        if not isinstance(events, list) or not events:
            raise MoatusAudioProtocolError(
                "audio_stream_response_malformed",
                "streaming adapter response omitted transcript events",
            )
        return {
            "status": "completed",
            "data": {
                "text": str(inner.get("text") or ""),
                "segments": list(inner.get("segments") or []),
                "speakers": list(inner.get("speakers") or []),
                "session_id": str(inner.get("session_id") or ""),
                "duration_seconds": inner.get("duration_seconds", 0.0),
                "events": events,
            },
            "usage": {
                "audio_seconds": inner.get("duration_seconds", 0.0),
                "audio_bytes": inner.get("sent_audio_bytes", 0),
            },
            "events": events,
            "provider_metadata": {
                "driver_id": self.driver_id,
                "application": self.app,
                "protocol": self.profile,
                "connection_type": result.get("connection_type"),
                "cleanup": result.get("cleanup"),
            },
        }


class MoatusAudioDiarizedMultipartDriver:
    """Declaration-only driver for the deliberately unavailable SDK transport."""

    driver_id = "audio.diarized-transcription.multipart@v1"

    def __init__(
        self,
        *,
        app: str = MOATUS_AUDIO_DIARIZED_BATCH_APP,
        profile: str = AUDIO_DIARIZED_BATCH_PROFILE,
    ) -> None:
        self.app = str(app or MOATUS_AUDIO_DIARIZED_BATCH_APP)
        self.profile = str(profile or AUDIO_DIARIZED_BATCH_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> Mapping[str, Any]:
        # The current runtime rejects this profile before the prepared values
        # can reach an SDK surface. Preserve the public block fields without
        # guessing a multipart SDK request contract.
        del deadline
        return dict(inputs)

    async def invoke(
        self,
        application: GatewayConnectionApplicationClient,
        prepared: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        del application
        del prepared
        raise MoatusAudioProtocolError(
            "audio_multipart_body_not_implemented",
            "multipart request body construction is not yet implemented for "
            "moatus/audio-diarized-transcription",
        )

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        del result
        raise AssertionError("multipart transport must fail before normalization")


def _decode_base64_audio(value: Any, *, maximum: int, code: str) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise MoatusAudioProtocolError(code, "audio input must be non-empty base64")
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise MoatusAudioProtocolError(code, "audio input must be valid base64") from exc
    if not decoded or len(decoded) > maximum:
        raise MoatusAudioProtocolError(code, "decoded audio exceeds the finite byte bound")
    return decoded


def _positive_even_int(value: Any, *, code: str, maximum: int) -> int:
    if type(value) is not int or value <= 0 or value > maximum or value % 2:
        raise MoatusAudioProtocolError(code, "frame_bytes must be a bounded positive even integer")
    return value


def _optional_session_id(value: Any) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or _SESSION_ID.fullmatch(value) is None:
        raise MoatusAudioProtocolError(
            "audio_stream_session_id_invalid",
            "session_id must use 1..128 safe identifier characters",
        )
    return value


def _timeout_seconds(value: Any, deadline: float) -> float:
    remaining = float(deadline) - time.monotonic()
    if not math.isfinite(remaining) or remaining <= 0:
        raise MoatusAudioProtocolError("audio_timeout", "workflow deadline expired")
    if value is None:
        return remaining
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise MoatusAudioProtocolError(
            "audio_timeout_invalid", "timeout_seconds must be positive and finite"
        )
    return min(float(value), remaining)


def _session_uri(app_url: str, session_id: str) -> str:
    parsed = urlsplit(app_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise MoatusAudioProtocolError(
            "audio_stream_reservation_invalid",
            "reserved streaming application URL must use http or https",
        )
    query = [
        item
        for item in parse_qsl(parsed.query, keep_blank_values=True)
        if item[0] != "session_id"
    ]
    if session_id:
        query.append(("session_id", session_id))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = parsed.path.rstrip("/") + "/v1/audio/transcriptions/stream"
    return urlunsplit(
        (scheme, parsed.netloc, path, urlencode(query), "")
    )


async def _bounded_send(websocket: Any, value: str | bytes, deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MoatusAudioProtocolError("audio_stream_timeout", "stream deadline expired")
    try:
        await asyncio.wait_for(websocket.send(value), timeout=remaining)
    except TimeoutError as exc:
        raise MoatusAudioProtocolError(
            "audio_stream_timeout", "stream send exceeded the workflow deadline"
        ) from exc


async def _receive_event(websocket: Any, deadline: float) -> dict[str, Any]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise MoatusAudioProtocolError("audio_stream_timeout", "stream deadline expired")
    try:
        raw = await asyncio.wait_for(websocket.recv(), timeout=remaining)
    except TimeoutError as exc:
        raise MoatusAudioProtocolError(
            "audio_stream_timeout", "stream receive exceeded the workflow deadline"
        ) from exc
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_EVENT_BYTES:
        raise MoatusAudioProtocolError(
            "audio_stream_event_malformed",
            "streaming application event must be bounded JSON text",
        )
    try:
        event = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MoatusAudioProtocolError(
            "audio_stream_event_malformed",
            "streaming application event must be JSON",
        ) from exc
    if not isinstance(event, dict):
        raise MoatusAudioProtocolError(
            "audio_stream_event_malformed",
            "streaming application event must be a JSON object",
        )
    return event


def _require_event_type(event: Mapping[str, Any], expected: str) -> None:
    if event.get("event_type") != expected:
        raise MoatusAudioProtocolError(
            "audio_stream_event_malformed",
            f"streaming application must begin with {expected}",
        )


def _stream_result(
    events: list[dict[str, Any]], *, sent_audio_bytes: int
) -> Mapping[str, Any]:
    snapshots = [event for event in events if event.get("event_type") == "session.snapshot"]
    finished = [
        event
        for event in events
        if event.get("event_type") == "transcript.session.finished"
    ]
    if not snapshots or len(finished) != 1:
        raise MoatusAudioProtocolError(
            "audio_stream_response_malformed",
            "stream must contain one snapshot and one terminal event",
        )
    segments = [
        dict(event)
        for event in events
        if event.get("event_type") == "transcript.segment"
    ]
    texts: list[str] = []
    for segment in segments:
        text = str(segment.get("text") or "").strip()
        if text and (not texts or texts[-1] != text):
            texts.append(text)
    terminal = finished[0]
    duration = terminal.get("duration_seconds", snapshots[0].get("duration_seconds", 0.0))
    if not isinstance(duration, (int, float)) or isinstance(duration, bool):
        duration = 0.0
    return {
        "session_id": str(terminal.get("session_id") or snapshots[0].get("session_id") or ""),
        "text": " ".join(texts),
        "segments": segments,
        "speakers": _speakers(events),
        "duration_seconds": float(duration),
        "sent_audio_bytes": sent_audio_bytes,
        "events": events,
    }


def _speakers(events: Any) -> list[str]:
    if not isinstance(events, list):
        return []
    return sorted(
        {
            str(event.get("speaker"))
            for event in events
            if isinstance(event, Mapping) and str(event.get("speaker") or "").strip()
        }
    )


__all__ = [
    "AUDIO_DIARIZED_BATCH_CAPABILITY",
    "AUDIO_DIARIZED_BATCH_PROFILE",
    "AUDIO_DIARIZED_STREAM_CAPABILITY",
    "AUDIO_DIARIZED_STREAM_PROFILE",
    "MOATUS_AUDIO_DIARIZED_BATCH_APP",
    "MOATUS_AUDIO_DIARIZED_STREAM_APP",
    "MoatusAudioDiarizedMultipartDriver",
    "MoatusAudioDiarizedStreamingDriver",
    "MoatusAudioProtocolError",
]
