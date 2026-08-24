"""Public streaming capability contracts for persistent provider sessions."""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Mapping, Protocol


class CapabilityStream(Protocol):
    """Driver-owned domain session returned by ``LivepeerRuntime.open_stream``."""

    async def send(self, item: Any) -> None: ...

    def events(self) -> AsyncIterator[Mapping[str, Any]]: ...

    async def finish(self) -> None: ...

    async def aclose(self) -> None: ...


class StreamingCapabilityDriver(Protocol):
    """Capability-owned persistent protocol driver."""

    driver_id: str

    async def prepare_stream(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> Any: ...

    async def open_stream(self, application: Any, prepared: Any) -> CapabilityStream: ...


class CapabilityStreamError(RuntimeError):
    """Stable failure raised by a driver-owned capability stream."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass
class InMemoryCapabilityStream:
    """Small fakeable stream useful for offline runtime and app tests."""

    event_queue: asyncio.Queue[Mapping[str, Any] | None] = field(
        default_factory=asyncio.Queue
    )
    sent: list[Any] = field(default_factory=list)
    finish_count: int = 0
    close_count: int = 0

    async def send(self, item: Any) -> None:
        self.sent.append(item)

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def _iter() -> AsyncIterator[Mapping[str, Any]]:
            while True:
                item = await self.event_queue.get()
                if item is None:
                    return
                yield item

        return _iter()

    async def finish(self) -> None:
        self.finish_count += 1
        await self.event_queue.put(None)

    async def aclose(self) -> None:
        self.close_count += 1
        await self.event_queue.put(None)


async def close_capability_stream_once(stream: Any) -> None:
    """Close one stream through its public ``aclose`` method when present."""

    closer = getattr(stream, "aclose", None)
    if not callable(closer):
        return
    result = closer()
    if inspect.isawaitable(result):
        await result


__all__ = [
    "CapabilityStream",
    "CapabilityStreamError",
    "InMemoryCapabilityStream",
    "StreamingCapabilityDriver",
    "close_capability_stream_once",
]
