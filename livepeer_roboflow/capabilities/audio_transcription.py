"""Reviewed Live Runner realtime-transcription application bindings.

Wire differences are selected from interface profiles. The driver supports the
direct WebSocket example and the hybrid Trickle-input/WebSocket-event family
without branching on application names.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
import time
from typing import Any, Mapping, Protocol
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiohttp

from .audio_transcription_contract import (
    LEGACY_REALTIME_CONTRACT,
    TranscriptionContractError,
    WebSocketTranscriptionContract,
    decode_transcript_event,
    selected_query_values,
)
from .audio_trickle_transcription import (
    PreparedTrickleTranscriptionStream,
    TrickleTranscriptionCapabilityStream,
    prepare_trickle_stream,
)


GATEWAY_AUDIO_APPLICATION = "livepeer-example/realtime-transcription"
GATEWAY_AUDIO_PROFILE = "livepeer.realtime-transcription.websocket.v1"
VLLM_REALTIME_APPLICATION = "livepeer-sample/vllm-realtime"
VLLM_REALTIME_PROFILE = "livepeer.vllm-realtime.trickle-websocket@v1"
GATEWAY_AUDIO_SAMPLE_RATE = 16_000
GATEWAY_AUDIO_CHANNELS = 1
GATEWAY_AUDIO_SAMPLE_WIDTH = 2
GATEWAY_AUDIO_CHUNK_MS = 100
GATEWAY_AUDIO_BYTES_PER_SECOND = (
    GATEWAY_AUDIO_SAMPLE_RATE * GATEWAY_AUDIO_CHANNELS * GATEWAY_AUDIO_SAMPLE_WIDTH
)


class GatewayAudioProtocolError(ValueError):
    """Stable, body-free failure at the public application boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class GatewayAudioTranscript:
    text: str
    segments: tuple[Mapping[str, Any], ...]
    frame_count: int
    final_frame_count: int
    pcm_bytes: int

    def to_result(self) -> dict[str, Any]:
        return {
            "status": "completed",
            "text": self.text,
            "segments": [dict(segment) for segment in self.segments],
        }


@dataclass(frozen=True)
class PreparedAudioTranscriptionCall:
    audio_path: str
    pcm: bytes
    timeout_seconds: float
    chunk_size_seconds: float
    capability: str
    offering: str
    response_format: str
    max_total_units: int | None
    max_total_units_per_chunk: int | None
    session_options: Mapping[str, Any] = field(default_factory=dict)


class AudioTranscriptionApplicationClient(Protocol):
    application: str

    async def transcribe_pcm(
        self,
        pcm: bytes,
        *,
        timeout_seconds: float,
        chunk_size_seconds: float = 10.0,
        capability: str = "openai:audio-transcriptions",
        offering: str = "whisper-large-v3",
        response_format: str = "json",
        max_total_units: int | None = None,
        max_total_units_per_chunk: int | None = None,
    ) -> Mapping[str, Any] | GatewayAudioTranscript: ...

    async def reserve_session(self, *, timeout_seconds: float) -> Any: ...


class AudioTranscriptionDriver:
    """Profile-selected driver for realtime audio transcription applications.

    The application, reviewed profile id, and wire contract all arrive from
    the capability bundle's selected interface profile; nothing here is bound
    to one application name.
    """

    driver_id = "audio.transcription.realtime-websocket@v1"

    def __init__(
        self,
        *,
        app: str = GATEWAY_AUDIO_APPLICATION,
        profile: str = GATEWAY_AUDIO_PROFILE,
        contract: WebSocketTranscriptionContract = LEGACY_REALTIME_CONTRACT,
    ) -> None:
        self.app = app
        self.profile = profile
        self.contract = contract

    @classmethod
    def from_declaration(cls, declaration: Any) -> "AudioTranscriptionDriver":
        """Bind app, profile id, and wire contract from one profile declaration.

        Keeping the three together removes the mismatch that arises when a
        caller supplies a contract from one profile and an id from another.
        """

        from .audio_transcription_contract import contract_for_declaration

        if declaration is None:
            return cls()
        return cls(
            app=getattr(declaration, "app", "") or GATEWAY_AUDIO_APPLICATION,
            profile=getattr(declaration, "api_profile_id", "") or GATEWAY_AUDIO_PROFILE,
            contract=contract_for_declaration(declaration),
        )

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedAudioTranscriptionCall:
        audio_path = inputs.get("audio_path")
        if not isinstance(audio_path, str) or not audio_path.strip():
            raise GatewayAudioProtocolError(
                "audio_input_invalid", "transcription requires one local audio path"
            )
        chunk_size_seconds = _positive_finite_float(
            inputs.get("chunk_size_seconds", 10.0),
            field="chunk_size_seconds",
            code="audio_chunk_size_invalid",
        )
        capability = _non_empty_string(
            inputs.get("capability", "openai:audio-transcriptions"),
            field="capability",
            code="audio_capability_invalid",
        )
        offering = _non_empty_string(
            inputs.get("offering", "whisper-large-v3"),
            field="offering",
            code="audio_offering_invalid",
        )
        response_format = _non_empty_string(
            inputs.get("response_format", "json"),
            field="response_format",
            code="audio_response_format_invalid",
        )
        max_total_units_per_chunk = _optional_positive_int(
            inputs.get("max_total_units_per_chunk"),
            field="max_total_units_per_chunk",
            code="audio_max_total_units_invalid",
        )
        max_total_units = _optional_positive_int(
            inputs.get("max_total_units"),
            field="max_total_units",
            code="audio_max_total_units_invalid",
        )
        try:
            pcm = await asyncio.wait_for(
                asyncio.to_thread(materialize_pcm16_mono_16khz, audio_path),
                timeout=max(0.001, deadline - time.monotonic()),
            )
        except TimeoutError as exc:
            raise GatewayAudioProtocolError(
                "audio_materialization_timeout",
                "audio materialization exceeded the workflow deadline",
            ) from exc
        timeout_seconds = max(0.001, deadline - time.monotonic())
        return PreparedAudioTranscriptionCall(
            audio_path=audio_path,
            pcm=pcm,
            timeout_seconds=timeout_seconds,
            chunk_size_seconds=chunk_size_seconds,
            capability=capability,
            offering=offering,
            response_format=response_format,
            max_total_units=max_total_units,
            max_total_units_per_chunk=max_total_units_per_chunk,
            session_options={
                name: inputs.get(name)
                for name in self.contract.query_parameters
                if inputs.get(name) is not None
            },
        )

    async def prepare_stream(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> PreparedTrickleTranscriptionStream:
        return prepare_trickle_stream(
            inputs,
            contract=self.contract,
            deadline=deadline,
        )

    async def open_stream(
        self,
        application: Any,
        prepared: PreparedTrickleTranscriptionStream,
    ) -> TrickleTranscriptionCapabilityStream:
        stream = TrickleTranscriptionCapabilityStream(
            application=application,
            app=self.app,
            profile=self.profile,
            contract=self.contract,
            prepared=prepared,
        )
        await stream.open()
        return stream

    async def invoke(
        self,
        application: AudioTranscriptionApplicationClient,
        prepared: PreparedAudioTranscriptionCall,
    ) -> Mapping[str, Any]:
        transcribe_pcm = getattr(application, "transcribe_pcm", None)
        if callable(transcribe_pcm):
            result = await transcribe_pcm(
                prepared.pcm,
                timeout_seconds=prepared.timeout_seconds,
                chunk_size_seconds=prepared.chunk_size_seconds,
                capability=prepared.capability,
                offering=prepared.offering,
                response_format=prepared.response_format,
                max_total_units=prepared.max_total_units,
                max_total_units_per_chunk=prepared.max_total_units_per_chunk,
            )
        elif self.contract.connection_type == "trickle_session":
            result = await self._invoke_trickle(application, prepared)
        else:
            execute = getattr(application, "execute", None)
            if callable(execute):
                async def protocol(view: Any, remaining: float) -> Mapping[str, Any]:
                    del remaining
                    transcript = await stream_transcription_protocol(
                        view,
                        prepared.pcm,
                        contract=self.contract,
                        session_options=prepared.session_options,
                    )
                    return transcript.to_result()

                carrier = await execute(protocol=protocol)
                inner = carrier.get("result") if isinstance(carrier, Mapping) else None
                if isinstance(inner, Mapping):
                    result = dict(inner)
                else:
                    raise GatewayAudioProtocolError(
                        "malformed_result",
                        "transcription adapter returned a malformed result carrier",
                    )
            else:
                reserve_session = getattr(application, "reserve_session", None)
                if not callable(reserve_session):
                    raise GatewayAudioProtocolError(
                        "provider_incompatible",
                        "audio transcription driver requires a PCM or session application client",
                    )
                session = await reserve_session(timeout_seconds=prepared.timeout_seconds)
                result = await stream_transcription_protocol(
                    session,
                    prepared.pcm,
                    contract=self.contract,
                    session_options=prepared.session_options,
                )
        if isinstance(result, GatewayAudioTranscript):
            payload = result.to_result()
        else:
            payload = dict(result)
        return {
            "raw": payload,
            "application": application.application,
            "pcm_bytes": len(prepared.pcm),
            "request": prepared,
        }

    async def _invoke_trickle(
        self,
        application: Any,
        prepared: PreparedAudioTranscriptionCall,
    ) -> Mapping[str, Any]:
        stream_prepared = PreparedTrickleTranscriptionStream(
            operation_timeout_seconds=max(0.001, prepared.timeout_seconds),
            sample_rate=self.contract.sample_rate_hz,
            channels=self.contract.channels,
            sample_format="pcm_s16le",
            session_options=prepared.session_options,
        )
        stream = await self.open_stream(application, stream_prepared)
        events: list[Mapping[str, Any]] = []

        async def consume() -> None:
            async for event in stream.events():
                events.append(dict(event))

        consumer = asyncio.create_task(consume())
        frame_bytes = self.contract.bytes_per_second * self.contract.chunk_ms // 1000

        @dataclass(frozen=True)
        class PCMFrame:
            pcm: bytes
            sample_rate: int = self.contract.sample_rate_hz
            channels: int = self.contract.channels
            sample_format: str = "pcm_s16le"

        try:
            for offset in range(0, len(prepared.pcm), frame_bytes):
                await stream.send(PCMFrame(prepared.pcm[offset : offset + frame_bytes]))
            await stream.finish()
            await consumer
        finally:
            if not consumer.done():
                consumer.cancel()
                await asyncio.gather(consumer, return_exceptions=True)
            await stream.aclose()
        finals = [
            event
            for event in events
            if event.get("event_type") == "transcript.session.finished"
        ]
        if not finals:
            raise GatewayAudioProtocolError(
                "malformed_result", "transcription application returned no final transcript"
            )
        text = str(finals[-1].get("text") or "").strip()
        if not text:
            raise GatewayAudioProtocolError(
                "malformed_result", "transcription application returned an empty transcript"
            )
        return {"status": "completed", "text": text, "segments": []}

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw = result.get("raw")
        if not isinstance(raw, Mapping):
            raise GatewayAudioProtocolError(
                "malformed_result", "transcription application returned a malformed result"
            )
        body = raw.get("data") if isinstance(raw.get("data"), Mapping) else raw
        prepared = result.get("request")
        if isinstance(prepared, PreparedAudioTranscriptionCall):
            actual_units = body.get("actual_units") if isinstance(body, Mapping) else None
            if (
                prepared.max_total_units is not None
                and type(actual_units) is int
                and actual_units > prepared.max_total_units
            ):
                raise GatewayAudioProtocolError(
                    "audio_max_total_units_exceeded",
                    "transcription provider exceeded --max-total-units",
                )
        text = body.get("text") if isinstance(body, Mapping) else None
        segments = body.get("segments") if isinstance(body, Mapping) else None
        if not isinstance(text, str) or not text.strip():
            raise GatewayAudioProtocolError(
                "malformed_result",
                "transcription application returned an empty final transcript",
            )
        if segments is None:
            segments = []
        if not isinstance(segments, list) or not all(
            isinstance(item, Mapping) for item in segments
        ):
            raise GatewayAudioProtocolError(
                "malformed_result", "transcription application returned malformed segments"
            )
        safe_segments = [dict(item) for item in segments]
        raw_digest = ""
        try:
            raw_digest = hashlib.sha256(
                json.dumps(
                    raw,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError, UnicodeEncodeError):
            raw_digest = ""
        request_bounds: dict[str, Any] = {
            "sample_rate_hz": self.contract.sample_rate_hz,
            "channels": self.contract.channels,
            "sample_width_bytes": self.contract.sample_width_bytes,
            "chunk_ms": self.contract.chunk_ms,
        }
        if isinstance(prepared, PreparedAudioTranscriptionCall):
            request_bounds.update(
                {
                    "chunk_size_seconds": prepared.chunk_size_seconds,
                    "capability": prepared.capability,
                    "offering": prepared.offering,
                    "response_format": prepared.response_format,
                    "max_total_units": prepared.max_total_units,
                    "max_total_units_per_chunk": prepared.max_total_units_per_chunk,
                    "timeout_seconds": prepared.timeout_seconds,
                }
            )
            if prepared.session_options:
                request_bounds["session_options"] = dict(prepared.session_options)
        provider_metadata: dict[str, Any] = {
            "driver_id": self.driver_id,
            "application": str(result.get("application") or ""),
            "protocol": self.profile,
            "request_bounds": request_bounds,
            **({"response_sha256": raw_digest} if raw_digest else {}),
        }
        provider_usage = _provider_usage_metadata(body)
        if provider_usage:
            provider_metadata.update(provider_usage)
        return {
            "status": "completed",
            "data": {
                "text": text.strip(),
                "segments": safe_segments,
                "chunks": safe_segments,
            },
            "usage": {"pcm_bytes": int(result.get("pcm_bytes") or 0)},
            "events": [],
            "provider_metadata": provider_metadata,
        }


def _positive_finite_float(value: Any, *, field: str, code: str) -> float:
    if isinstance(value, bool):
        raise GatewayAudioProtocolError(code, f"{field} must be a positive number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise GatewayAudioProtocolError(code, f"{field} must be a positive number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise GatewayAudioProtocolError(code, f"{field} must be a positive number")
    return parsed


def _non_empty_string(value: Any, *, field: str, code: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GatewayAudioProtocolError(code, f"{field} must be a non-empty string")
    return value.strip()


def _optional_positive_int(value: Any, *, field: str, code: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise GatewayAudioProtocolError(code, f"{field} must be a positive integer")
    return value


def _provider_usage_metadata(body: Any) -> dict[str, Any]:
    if not isinstance(body, Mapping):
        return {}
    metadata: dict[str, Any] = {}
    actual_units = body.get("actual_units")
    if type(actual_units) is int and actual_units >= 0:
        metadata["actual_units"] = actual_units
    job_ids = body.get("job_ids")
    if isinstance(job_ids, list) and all(isinstance(item, str) for item in job_ids):
        metadata["job_ids"] = list(job_ids)
    work_ids = body.get("work_ids")
    if isinstance(work_ids, list) and all(isinstance(item, str) for item in work_ids):
        metadata["work_ids"] = list(work_ids)
    return metadata


def materialize_pcm16_mono_16khz(audio_path: str | Path) -> bytes:
    """Decode one local audio asset to the application's exact wire format."""

    path = Path(audio_path)
    if not path.is_file():
        raise GatewayAudioProtocolError(
            "audio_input_invalid", "audio input is not a readable local file"
        )
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-vn",
        "-ac",
        str(GATEWAY_AUDIO_CHANNELS),
        "-ar",
        str(GATEWAY_AUDIO_SAMPLE_RATE),
        "-f",
        "s16le",
        "pipe:1",
    ]
    try:
        completed = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GatewayAudioProtocolError(
            "audio_materialization_failed",
            f"audio could not be decoded ({type(exc).__name__})",
        ) from None
    if completed.returncode != 0 or not completed.stdout:
        raise GatewayAudioProtocolError(
            "audio_materialization_failed", "audio could not be decoded"
        )
    if len(completed.stdout) % GATEWAY_AUDIO_SAMPLE_WIDTH:
        raise GatewayAudioProtocolError(
            "audio_materialization_failed", "decoded audio ended with a partial sample"
        )
    return completed.stdout


def transcription_websocket_url(
    app_url: str,
    contract: WebSocketTranscriptionContract = LEGACY_REALTIME_CONTRACT,
    session_options: Mapping[str, Any] | None = None,
) -> str:
    """Bind the SDK session application URL to the profile's WS endpoint."""

    parsed = urlsplit(str(app_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise GatewayAudioProtocolError(
            "malformed_session", "SDK persistent session omitted a valid application URL"
        )
    scheme = "wss" if parsed.scheme == "https" else "ws"
    path = parsed.path.rstrip("/") + contract.path
    query = parsed.query
    declared = selected_query_values(contract, session_options)
    if declared:
        extra = urlencode(sorted(declared.items()))
        query = f"{query}&{extra}" if query else extra
    return urlunsplit((scheme, parsed.netloc, path, query, ""))


def _safe_transcript_frame(
    value: Any,
    contract: WebSocketTranscriptionContract = LEGACY_REALTIME_CONTRACT,
) -> dict[str, Any] | None:
    """Decode one server event, translating contract errors to protocol errors."""

    try:
        return decode_transcript_event(value, contract)
    except TranscriptionContractError as exc:
        raise GatewayAudioProtocolError(exc.code, exc.summary) from None


async def stream_transcription_protocol(
    session: Any,
    pcm: bytes,
    *,
    contract: WebSocketTranscriptionContract = LEGACY_REALTIME_CONTRACT,
    session_options: Mapping[str, Any] | None = None,
    budget_exceeded: asyncio.Event | None = None,
    session_factory: Any = aiohttp.ClientSession,
    sleep: Any = asyncio.sleep,
) -> GatewayAudioTranscript:
    """Run one reviewed application's WebSocket protocol on an SDK session."""

    ws_url = transcription_websocket_url(
        getattr(session, "app_url", ""), contract, session_options
    )
    chunk_bytes = contract.bytes_per_second * contract.chunk_ms // 1000
    frames: list[dict[str, Any]] = []

    async def send(ws: Any) -> None:
        for offset in range(0, len(pcm), chunk_bytes):
            await ws.send_bytes(pcm[offset : offset + chunk_bytes])
            await sleep(contract.chunk_ms / 1000)
        _, terminal = contract.terminal_message()
        await ws.send_str(terminal)

    async def receive(ws: Any) -> None:
        async for message in ws:
            if message.type == aiohttp.WSMsgType.TEXT:
                try:
                    decoded = json.loads(message.data)
                except (TypeError, ValueError, json.JSONDecodeError):
                    raise GatewayAudioProtocolError(
                        "malformed_result",
                        "transcription application returned non-JSON text",
                    ) from None
                frame = _safe_transcript_frame(decoded, contract)
                if frame is not None:
                    frames.append(frame)
                continue
            if message.type in {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED}:
                break
            if message.type == aiohttp.WSMsgType.ERROR:
                raise GatewayAudioProtocolError(
                    "runner_rejected", "transcription WebSocket ended with an error"
                )
            raise GatewayAudioProtocolError(
                "malformed_result", "transcription application returned a non-text frame"
            )

    async with session_factory() as client:
        async with client.ws_connect(ws_url, heartbeat=20) as websocket:
            protocol_task = asyncio.gather(send(websocket), receive(websocket))
            budget_task = (
                asyncio.create_task(budget_exceeded.wait())
                if budget_exceeded is not None
                else None
            )
            try:
                if budget_task is None:
                    await protocol_task
                else:
                    done, _ = await asyncio.wait(
                        {protocol_task, budget_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    if budget_task in done and budget_exceeded.is_set():
                        raise GatewayAudioProtocolError(
                            "native_budget_exceeded",
                            "the next SDK authorization tick exceeds the command native budget",
                        )
                    await protocol_task
            finally:
                for task in (protocol_task, budget_task):
                    if task is not None and not task.done():
                        task.cancel()
                await asyncio.gather(
                    *(task for task in (protocol_task, budget_task) if task is not None),
                    return_exceptions=True,
                )

    finals = [frame for frame in frames if frame["final"] is True]
    if not finals:
        raise GatewayAudioProtocolError(
            "malformed_result", "transcription application returned no final transcript"
        )
    text = " ".join(
        str(frame["text"]).strip() for frame in finals if str(frame["text"]).strip()
    )
    if not text:
        raise GatewayAudioProtocolError(
            "malformed_result", "transcription application returned an empty final transcript"
        )
    segments = tuple(
        {
            key: frame[key]
            for key in ("text", "start", "end", "language")
            if key in frame
        }
        for frame in finals
    )
    return GatewayAudioTranscript(
        text=text,
        segments=segments,
        frame_count=len(frames),
        final_frame_count=len(finals),
        pcm_bytes=len(pcm),
    )


__all__ = [
    "AudioTranscriptionApplicationClient",
    "AudioTranscriptionDriver",
    "GATEWAY_AUDIO_APPLICATION",
    "GATEWAY_AUDIO_PROFILE",
    "VLLM_REALTIME_APPLICATION",
    "VLLM_REALTIME_PROFILE",
    "GatewayAudioProtocolError",
    "GatewayAudioTranscript",
    "PreparedAudioTranscriptionCall",
    "materialize_pcm16_mono_16khz",
    "stream_transcription_protocol",
    "transcription_websocket_url",
]
