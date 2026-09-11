"""Retained audio transcription over profile-selected Trickle/WS sessions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import time
from typing import Any, AsyncIterator, Mapping

from .audio_transcription_contract import (
    TranscriptionContractError,
    WebSocketTranscriptionContract,
    decode_stream_event,
    selected_query_values,
)
from .gateway_session_adapters import TrickleSessionDescriptor


class TrickleTranscriptionError(ValueError):
    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class PreparedTrickleTranscriptionStream:
    operation_timeout_seconds: float
    sample_rate: int
    channels: int
    sample_format: str
    session_options: Mapping[str, Any]


def prepare_trickle_stream(
    inputs: Mapping[str, Any],
    *,
    contract: WebSocketTranscriptionContract,
    deadline: float,
) -> PreparedTrickleTranscriptionStream:
    if contract.connection_type != "trickle_session":
        raise TrickleTranscriptionError(
            "audio_stream_connection_unsupported",
            "selected transcription profile is not a Trickle session",
        )
    sample_rate = inputs.get("sample_rate")
    channels = inputs.get("channels")
    sample_format = str(inputs.get("sample_format") or "").strip().lower()
    if type(sample_rate) is not int or sample_rate != contract.sample_rate_hz:
        raise TrickleTranscriptionError(
            "audio_stream_sample_rate_invalid",
            f"sample_rate must be {contract.sample_rate_hz}",
        )
    if type(channels) is not int or channels != contract.channels:
        raise TrickleTranscriptionError(
            "audio_stream_channels_invalid",
            f"channels must be {contract.channels}",
        )
    if sample_format != "pcm_s16le":
        raise TrickleTranscriptionError(
            "audio_stream_sample_format_invalid",
            "streaming transcription requires pcm_s16le audio frames",
        )
    value = inputs.get("operation_timeout_seconds", inputs.get("timeout_seconds", 5.0))
    if isinstance(value, bool):
        raise TrickleTranscriptionError(
            "audio_stream_timeout_invalid", "operation timeout must be positive"
        )
    try:
        timeout = float(value)
    except (TypeError, ValueError) as exc:
        raise TrickleTranscriptionError(
            "audio_stream_timeout_invalid", "operation timeout must be positive"
        ) from exc
    remaining = deadline - time.monotonic()
    if not math.isfinite(timeout) or timeout <= 0 or remaining <= 0:
        raise TrickleTranscriptionError(
            "audio_stream_timeout_invalid", "operation timeout must be positive"
        )
    return PreparedTrickleTranscriptionStream(
        operation_timeout_seconds=min(timeout, max(0.001, remaining)),
        sample_rate=sample_rate,
        channels=channels,
        sample_format=sample_format,
        session_options={
            name: inputs.get(name)
            for name in contract.query_parameters
            if inputs.get(name) is not None
        },
    )


class TrickleTranscriptionCapabilityStream:
    """Domain stream with one-segment-in-flight acknowledgement backpressure."""

    def __init__(
        self,
        *,
        application: Any,
        app: str,
        profile: str,
        contract: WebSocketTranscriptionContract,
        prepared: PreparedTrickleTranscriptionStream,
    ) -> None:
        self._application = application
        self._app = app
        self._profile = profile
        self._contract = contract
        self._prepared = prepared
        self._connection: Any = None
        self._event_task: asyncio.Task[Any] | None = None
        self._event_queue: asyncio.Queue[Mapping[str, Any] | BaseException | None] = (
            asyncio.Queue(maxsize=contract.event_queue_size)
        )
        self._progress = asyncio.Condition()
        self._consumed_bytes = 0
        self._published_bytes = 0
        self._buffer = bytearray()
        self._finished = False
        self._closed = False
        self._final_seen = False
        self.sent_frame_count = 0

    async def open(self) -> None:
        opener = getattr(self._application, "open_trickle_session", None)
        if not callable(opener):
            raise TrickleTranscriptionError(
                "provider_incompatible",
                "selected provider does not expose a Trickle session application client",
            )
        descriptor = TrickleSessionDescriptor(
            start_path=self._contract.path,
            websocket_path=self._contract.websocket_path,
            input_url_field=self._contract.input_url_field,
            websocket_path_field=self._contract.websocket_path_field,
            input_mime_type=self._contract.input_mime_type,
            start_payload=selected_query_values(
                self._contract, self._prepared.session_options
            ),
            max_event_bytes=self._contract.max_event_bytes,
            max_events=self._contract.max_events,
        )
        self._connection = await opener(
            descriptor=descriptor,
            operation_timeout_seconds=self._prepared.operation_timeout_seconds,
        )
        self._event_task = asyncio.create_task(self._consume_events())

    async def send(self, item: Any) -> None:
        if self._closed or self._finished:
            raise TrickleTranscriptionError(
                "audio_stream_closed", "cannot send audio after stream finish or close"
            )
        self._raise_if_events_stopped()
        pcm = getattr(item, "pcm", None)
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % self._contract.sample_width_bytes:
            raise TrickleTranscriptionError(
                "audio_stream_pcm_invalid", "stream item must carry complete PCM16 bytes"
            )
        item_rate = getattr(item, "sample_rate", self._prepared.sample_rate)
        item_channels = getattr(item, "channels", self._prepared.channels)
        item_format = str(
            getattr(item, "sample_format", self._prepared.sample_format) or ""
        ).lower()
        if (
            item_rate != self._prepared.sample_rate
            or item_channels != self._prepared.channels
            or item_format != self._prepared.sample_format
        ):
            raise TrickleTranscriptionError(
                "audio_stream_format_changed",
                "audio stream format changed after session open",
            )
        self._buffer.extend(pcm)
        segment_bytes = (
            self._contract.bytes_per_second * self._contract.segment_ms // 1000
        )
        while len(self._buffer) >= segment_bytes:
            segment = bytes(self._buffer[:segment_bytes])
            del self._buffer[:segment_bytes]
            await self._publish_and_acknowledge(segment)
        self.sent_frame_count += 1

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def iterate() -> AsyncIterator[Mapping[str, Any]]:
            while True:
                item = await self._event_queue.get()
                if item is None:
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item

        return iterate()

    async def finish(self) -> None:
        if self._closed or self._finished:
            return
        self._finished = True
        if self._buffer:
            segment = bytes(self._buffer)
            self._buffer.clear()
            await self._publish_and_acknowledge(segment)
        await self._connection.finish_input()
        task = self._event_task
        if task is not None:
            try:
                await asyncio.wait_for(
                    asyncio.shield(task),
                    timeout=self._prepared.operation_timeout_seconds,
                )
            except TimeoutError as exc:
                raise TrickleTranscriptionError(
                    "audio_stream_finish_timeout",
                    "transcription did not emit a terminal event before timeout",
                ) from exc
            await task
        if not self._final_seen:
            raise TrickleTranscriptionError(
                "malformed_result", "transcription session returned no final transcript"
            )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        task = self._event_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._connection is not None:
            await self._connection.aclose()
        _queue_offer(self._event_queue, None)

    async def _publish_and_acknowledge(self, segment: bytes) -> None:
        self._raise_if_events_stopped()
        target = self._published_bytes + len(segment)
        await self._connection.send_segment(segment)
        self._published_bytes = target
        deadline = time.monotonic() + self._prepared.operation_timeout_seconds
        async with self._progress:
            while self._consumed_bytes < target:
                self._raise_if_events_stopped()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TrickleTranscriptionError(
                        "audio_stream_input_backpressure",
                        "runner did not acknowledge the published audio segment",
                    )
                try:
                    await asyncio.wait_for(self._progress.wait(), timeout=remaining)
                except TimeoutError as exc:
                    raise TrickleTranscriptionError(
                        "audio_stream_input_backpressure",
                        "runner did not acknowledge the published audio segment",
                    ) from exc

    async def _consume_events(self) -> None:
        try:
            async for raw in self._connection.events():
                try:
                    event = decode_stream_event(raw, self._contract)
                except TranscriptionContractError as exc:
                    raise TrickleTranscriptionError(exc.code, exc.summary) from None
                if event is None:
                    continue
                if event["event_type"] == "audio.progress":
                    async with self._progress:
                        self._consumed_bytes = max(
                            self._consumed_bytes, int(event["audio_bytes"])
                        )
                        self._progress.notify_all()
                    continue
                normalized = dict(event)
                normalized["provider_metadata"] = {
                    "application": self._app,
                    "protocol": self._profile,
                    "connection_type": self._contract.connection_type,
                }
                if normalized.get("event_type") == "transcript.session.finished":
                    self._final_seen = True
                await self._event_queue.put(normalized)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            _queue_offer(self._event_queue, exc)
            async with self._progress:
                self._progress.notify_all()
            raise
        finally:
            _queue_offer(self._event_queue, None)

    def _raise_if_events_stopped(self) -> None:
        task = self._event_task
        if task is None or not task.done():
            return
        if task.cancelled():
            raise TrickleTranscriptionError(
                "audio_stream_cancelled", "transcription event stream was cancelled"
            )
        error = task.exception()
        if error is not None:
            raise error
        if not self._finished:
            raise TrickleTranscriptionError(
                "audio_stream_closed", "transcription event stream closed unexpectedly"
            )


def _queue_offer(queue: asyncio.Queue[Any], value: Any) -> None:
    try:
        queue.put_nowait(value)
    except asyncio.QueueFull:
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            queue.put_nowait(value)
        except asyncio.QueueFull:
            pass


__all__ = [
    "PreparedTrickleTranscriptionStream",
    "TrickleTranscriptionCapabilityStream",
    "TrickleTranscriptionError",
    "prepare_trickle_stream",
]
