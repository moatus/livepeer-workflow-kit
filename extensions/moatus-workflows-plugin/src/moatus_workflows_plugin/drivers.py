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
from typing import Any, AsyncIterator, Mapping, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

AUDIO_DIARIZED_STREAM_CAPABILITY = "audio.diarized_transcription.stream"
AUDIO_DIARIZED_BATCH_CAPABILITY = "audio.diarized_transcription.batch"
MOATUS_AUDIO_DIARIZED_STREAM_APP = "moatus/audio-diarized-transcription-stream"
MOATUS_AUDIO_DIARIZED_BATCH_APP = "moatus/audio-diarized-transcription"
NEMO_AUDIO_DIARIZED_STREAM_APP = "nemo-diarized-asr"
AUDIO_DIARIZED_STREAM_PROFILE = "livepeer.audio-diarized-transcription.websocket@v1"
AUDIO_DIARIZED_BATCH_PROFILE = "openai.audio-transcriptions.multipart@1"

PCM_SAMPLE_WIDTH_BYTES = 2
DEFAULT_FRAME_BYTES = 2_560
MAX_PCM_BYTES = 32 * 1024 * 1024
MAX_STREAM_EVENTS = 20_000
MAX_EVENT_BYTES = 1024 * 1024
DEFAULT_STREAM_OPERATION_TIMEOUT_SECONDS = 5.0
MAX_STREAM_OPERATION_TIMEOUT_SECONDS = 300.0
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
    language: str | None
    preset: str | None
    max_speakers: int | None


@dataclass(frozen=True)
class PreparedPersistentStreamingCall:
    session_id: str
    frame_bytes: int
    operation_timeout_seconds: float
    sample_rate: int
    channels: int
    sample_format: str
    language: str | None
    preset: str | None
    max_speakers: int | None

    @property
    def timeout_seconds(self) -> float:
        return self.operation_timeout_seconds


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
            language=_optional_exact_string(
                inputs.get("language"), expected="en", field="language"
            ),
            preset=_optional_exact_string(
                inputs.get("preset"), expected="meeting", field="preset"
            ),
            max_speakers=_optional_bounded_int(
                inputs.get("max_speakers"), minimum=1, maximum=4, field="max_speakers"
            ),
        )

    async def prepare_stream(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> PreparedPersistentStreamingCall:
        sample_rate = _exact_int(
            inputs.get("sample_rate"),
            expected=16_000,
            code="audio_stream_sample_rate_invalid",
            field="sample_rate",
        )
        channels = _exact_int(
            inputs.get("channels"),
            expected=1,
            code="audio_stream_channels_invalid",
            field="channels",
        )
        sample_format = str(inputs.get("sample_format") or "").strip().lower()
        if sample_format != "pcm_s16le":
            raise MoatusAudioProtocolError(
                "audio_stream_sample_format_invalid",
                "streaming transcription requires pcm_s16le audio frames",
            )
        frame_bytes = _positive_even_int(
            inputs.get("frame_bytes", DEFAULT_FRAME_BYTES),
            code="audio_stream_frame_size_invalid",
            maximum=1024 * 1024,
        )
        return PreparedPersistentStreamingCall(
            session_id=_optional_session_id(inputs.get("stream_key")),
            frame_bytes=frame_bytes,
            operation_timeout_seconds=_stream_operation_timeout_seconds(
                inputs.get("operation_timeout_seconds", inputs.get("timeout_seconds")),
                deadline=deadline,
            ),
            sample_rate=sample_rate,
            channels=channels,
            sample_format=sample_format,
            language=_optional_exact_string(
                inputs.get("language"), expected="en", field="language"
            ),
            preset=_optional_exact_string(
                inputs.get("preset"), expected="meeting", field="preset"
            ),
            max_speakers=_optional_bounded_int(
                inputs.get("max_speakers"), minimum=1, maximum=4, field="max_speakers"
            ),
        )

    async def open_stream(
        self,
        application: GatewayConnectionApplicationClient,
        prepared: PreparedPersistentStreamingCall,
    ) -> "MoatusDiarizedCapabilityStream":
        stream = MoatusDiarizedCapabilityStream(self, prepared)
        await stream.open(application)
        return stream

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
        uri = _session_uri(
            app_url,
            prepared.session_id,
            language=prepared.language,
            preset=prepared.preset,
            max_speakers=prepared.max_speakers,
            sample_rate=16_000,
        )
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

    async def _run_persistent_protocol(
        self,
        app_url: str,
        prepared: PreparedPersistentStreamingCall,
        *,
        input_queue: "asyncio.Queue[bytes | str | None]",
        event_queue: "asyncio.Queue[Mapping[str, Any] | BaseException | None]",
        ready: asyncio.Event,
        timeout_seconds: float,
    ) -> None:
        connector = self._websocket_connector
        if connector is None:
            from websockets.asyncio.client import connect

            connector = connect
        uri = _session_uri(
            app_url,
            prepared.session_id,
            language=prepared.language,
            preset=prepared.preset,
            max_speakers=prepared.max_speakers,
            sample_rate=prepared.sample_rate,
        )
        async with connector(uri, max_size=MAX_EVENT_BYTES) as websocket:
            snapshot = await _receive_event(
                websocket,
                time.monotonic() + timeout_seconds,
            )
            _require_event_type(snapshot, "session.snapshot")
            await event_queue.put(snapshot)
            ready.set()

            async def send_loop() -> None:
                while True:
                    item = await input_queue.get()
                    if item is None:
                        await _bounded_send_for_scope(
                            websocket,
                            json.dumps({"type": "finish"}),
                            timeout_seconds,
                        )
                        return
                    await _bounded_send_for_scope(websocket, item, timeout_seconds)

            async def receive_loop() -> None:
                event_count = 1
                while True:
                    if event_count >= MAX_STREAM_EVENTS:
                        raise MoatusAudioProtocolError(
                            "audio_stream_event_limit_exceeded",
                            "streaming application exceeded the finite event bound",
                        )
                    event = await _receive_event_for_scope(websocket, timeout_seconds)
                    if event is None:
                        continue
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
                    await event_queue.put(event)
                    event_count += 1
                    if event_type == "transcript.session.finished":
                        return

            tasks = (asyncio.create_task(send_loop()), asyncio.create_task(receive_loop()))
            try:
                await asyncio.gather(*tasks)
            finally:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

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


class MoatusDiarizedCapabilityStream:
    """Driver-owned persistent stream over the profile-selected app connection."""

    def __init__(
        self,
        driver: MoatusAudioDiarizedStreamingDriver,
        prepared: PreparedPersistentStreamingCall,
    ) -> None:
        self._driver = driver
        self._prepared = prepared
        self._input_queue: asyncio.Queue[bytes | str | None] = asyncio.Queue(maxsize=32)
        self._event_queue: asyncio.Queue[Mapping[str, Any] | BaseException | None] = (
            asyncio.Queue(maxsize=256)
        )
        self._ready = asyncio.Event()
        self._task: asyncio.Task[Any] | None = None
        self._open_error: BaseException | None = None
        self._terminal_error: BaseException | None = None
        self._finished = False
        self._closed = False
        self.sent_frame_count = 0

    async def open(self, application: GatewayConnectionApplicationClient) -> None:
        async def protocol(view: Any, remaining: float) -> Mapping[str, Any]:
            app_url = str(getattr(view, "app_url", "") or "").strip()
            if not app_url:
                raise MoatusAudioProtocolError(
                    "audio_stream_reservation_invalid",
                    "reserved streaming application omitted its WebSocket URL",
                )
            await self._driver._run_persistent_protocol(
                app_url,
                self._prepared,
                input_queue=self._input_queue,
                event_queue=self._event_queue,
                ready=self._ready,
                timeout_seconds=self._prepared.operation_timeout_seconds,
            )
            return {"status": "completed"}

        self._task = asyncio.create_task(self._run_application(application, protocol))
        try:
            await self._ready.wait()
            if self._open_error is not None:
                await self.aclose()
                raise self._open_error
        except BaseException:
            await self.aclose()
            raise

    async def _run_application(self, application: Any, protocol: Any) -> None:
        try:
            persistent = getattr(application, "open_persistent_websocket", None)
            if callable(persistent):
                await persistent(
                    protocol=protocol,
                    operation_timeout_seconds=self._prepared.operation_timeout_seconds,
                )
            else:
                await application.execute(protocol=protocol)
        except asyncio.CancelledError as exc:
            self._terminal_error = exc
            if not self._ready.is_set():
                self._open_error = exc
                self._ready.set()
            raise
        except BaseException as exc:
            self._terminal_error = exc
            if not self._ready.is_set():
                self._open_error = exc
                self._ready.set()
            _queue_offer(self._event_queue, exc)
            raise
        finally:
            _queue_offer(self._event_queue, None)

    async def send(self, item: Any) -> None:
        if self._closed or self._finished:
            raise MoatusAudioProtocolError(
                "audio_stream_closed",
                "cannot send audio after stream finish or close",
            )
        self._raise_if_protocol_stopped()
        pcm = getattr(item, "pcm", None)
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % PCM_SAMPLE_WIDTH_BYTES:
            raise MoatusAudioProtocolError(
                "audio_stream_pcm_invalid",
                "stream items must carry complete PCM16 bytes",
            )
        await self._put_input_or_fail(pcm)
        self.sent_frame_count += 1

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def _iter() -> AsyncIterator[Mapping[str, Any]]:
            while True:
                item = await self._event_queue.get()
                if item is None:
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item

        return _iter()

    async def finish(self) -> None:
        if self._finished or self._closed:
            return
        self._raise_if_protocol_stopped()
        self._finished = True
        await self._put_input_or_fail(None)
        task = self._task
        if task is None:
            return
        try:
            done, _ = await asyncio.wait(
                {task},
                timeout=self._prepared.operation_timeout_seconds,
            )
        except asyncio.CancelledError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise
        if task not in done:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            raise MoatusAudioProtocolError(
                "audio_stream_finish_timeout",
                "stream finish did not receive a terminal transcript event before the operation timeout",
            )
        await task

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._ready.set()
        if not self._finished:
            _queue_offer(self._input_queue, None)
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await asyncio.wait_for(
                    asyncio.gather(self._task, return_exceptions=True),
                    timeout=self._prepared.operation_timeout_seconds,
                )
            except TimeoutError:
                pass
        elif self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
        _queue_offer(self._event_queue, None)

    async def _put_input_or_fail(self, item: bytes | None) -> None:
        task = self._task
        if task is None:
            raise MoatusAudioProtocolError(
                "audio_stream_not_open",
                "stream protocol task has not started",
            )
        self._raise_if_protocol_stopped()
        put_task = asyncio.create_task(self._input_queue.put(item))
        done, _ = await asyncio.wait(
            {put_task, task},
            timeout=self._prepared.operation_timeout_seconds,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if task in done and put_task not in done:
            put_task.cancel()
            await asyncio.gather(put_task, return_exceptions=True)
            self._raise_if_protocol_stopped()
        if put_task not in done:
            put_task.cancel()
            await asyncio.gather(put_task, return_exceptions=True)
            self._raise_if_protocol_stopped()
            raise MoatusAudioProtocolError(
                "audio_stream_input_backpressure",
                "stream input queue did not accept media before the operation timeout",
            )
        await put_task
        self._raise_if_protocol_stopped()

    def _raise_if_protocol_stopped(self) -> None:
        task = self._task
        if task is None or not task.done():
            return
        if task.cancelled():
            raise MoatusAudioProtocolError(
                "audio_stream_cancelled",
                "stream protocol was cancelled",
            )
        try:
            exc = task.exception()
        except asyncio.CancelledError as cancel_exc:
            raise MoatusAudioProtocolError(
                "audio_stream_cancelled",
                "stream protocol was cancelled",
            ) from cancel_exc
        if exc is not None:
            raise exc
        raise MoatusAudioProtocolError(
            "audio_stream_closed",
            "stream protocol stopped before accepting more audio",
        )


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


def _exact_int(value: Any, *, expected: int, code: str, field: str) -> int:
    if type(value) is not int or value != expected:
        raise MoatusAudioProtocolError(code, f"{field} must be {expected}")
    return value


def _optional_exact_string(value: Any, *, expected: str, field: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or value.strip() != expected:
        raise MoatusAudioProtocolError(
            f"audio_stream_{field}_invalid",
            f"{field} must be {expected!r}",
        )
    return expected


def _optional_bounded_int(
    value: Any, *, minimum: int, maximum: int, field: str
) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not minimum <= value <= maximum:
        raise MoatusAudioProtocolError(
            f"audio_stream_{field}_invalid",
            f"{field} must be an integer from {minimum} through {maximum}",
        )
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


def _stream_operation_timeout_seconds(value: Any, *, deadline: float) -> float:
    remaining = float(deadline) - time.monotonic()
    if not math.isfinite(remaining) or remaining <= 0:
        raise MoatusAudioProtocolError("audio_timeout", "workflow deadline expired")
    if value is None:
        return DEFAULT_STREAM_OPERATION_TIMEOUT_SECONDS
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise MoatusAudioProtocolError(
            "audio_timeout_invalid",
            "operation_timeout_seconds must be positive and finite",
        )
    return min(float(value), MAX_STREAM_OPERATION_TIMEOUT_SECONDS)


def _queue_offer(queue_: asyncio.Queue[Any], item: Any) -> None:
    try:
        queue_.put_nowait(item)
        return
    except asyncio.QueueFull:
        pass
    try:
        queue_.get_nowait()
    except asyncio.QueueEmpty:
        pass
    try:
        queue_.put_nowait(item)
    except asyncio.QueueFull:
        pass


def _session_uri(
    app_url: str,
    session_id: str,
    *,
    language: str | None = None,
    preset: str | None = None,
    max_speakers: int | None = None,
    sample_rate: int | None = None,
) -> str:
    parsed = urlsplit(app_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise MoatusAudioProtocolError(
            "audio_stream_reservation_invalid",
            "reserved streaming application URL must use http or https",
        )
    query = [
        item
        for item in parse_qsl(parsed.query, keep_blank_values=True)
        if item[0]
        not in {"session_id", "language", "preset", "max_speakers", "sample_rate"}
    ]
    if session_id:
        query.append(("session_id", session_id))
    for name, value in (
        ("language", language),
        ("preset", preset),
        ("max_speakers", max_speakers),
        ("sample_rate", sample_rate),
    ):
        if value is not None:
            query.append((name, str(value)))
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


async def _bounded_send_for_scope(
    websocket: Any, value: str | bytes, timeout_seconds: float
) -> None:
    try:
        await asyncio.wait_for(websocket.send(value), timeout=timeout_seconds)
    except TimeoutError as exc:
        raise MoatusAudioProtocolError(
            "audio_stream_timeout",
            "stream send exceeded the operation timeout",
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


async def _receive_event_for_scope(
    websocket: Any, timeout_seconds: float
) -> dict[str, Any] | None:
    try:
        raw = await asyncio.wait_for(websocket.recv(), timeout=timeout_seconds)
    except TimeoutError:
        return None
    return _parse_event(raw)


def _parse_event(raw: Any) -> dict[str, Any]:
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
    "NEMO_AUDIO_DIARIZED_STREAM_APP",
    "MoatusDiarizedCapabilityStream",
    "MoatusAudioDiarizedMultipartDriver",
    "MoatusAudioDiarizedStreamingDriver",
    "MoatusAudioProtocolError",
]
