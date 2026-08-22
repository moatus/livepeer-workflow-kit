"""Finite HTTP response adapters for the public Livepeer Gateway SDK.

These adapters deliberately sit below capability drivers and above the SDK
call site.  The caller remains responsible for runner selection, payment
authorization, price policy, and retry policy; an adapter only chooses the
HTTP response mode and turns the SDK result into a bounded, JSON-serializable
carrier.

The current public ``livepeer_gateway.call_runner`` API accepts JSON request
payloads and supports buffered or streaming responses.  It does not expose a
multipart request body.  ``MultipartHTTPAdapter`` therefore fails closed with
a stable compatibility error instead of reaching into SDK-private HTTP
helpers or bypassing its payment flow.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol


DEFAULT_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_STREAM_EVENTS = 10_000
DEFAULT_MAX_STREAM_LINE_BYTES = 1024 * 1024


class GatewayHTTPAdapterError(RuntimeError):
    """Stable, credential-free failure at the Gateway HTTP boundary."""

    def __init__(self, code: str, summary: str) -> None:
        self.code = code
        self.summary = summary
        super().__init__(summary)


class RunLimitView(Protocol):
    """Read-only view of the runtime's existing wallet/clock object."""

    def raise_if_inactive(self) -> None: ...

    def remaining_seconds(self) -> float: ...


RunnerCall = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class HTTPResponseBounds:
    """Finite output bounds applied after the SDK accepts the request."""

    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES
    max_events: int = DEFAULT_MAX_STREAM_EVENTS
    max_line_bytes: int = DEFAULT_MAX_STREAM_LINE_BYTES

    def __post_init__(self) -> None:
        for field_name in ("max_response_bytes", "max_events", "max_line_bytes"):
            value = getattr(self, field_name)
            if type(value) is not int or value <= 0:
                raise GatewayHTTPAdapterError(
                    "gateway_http_bound_invalid",
                    f"{field_name} must be a positive integer",
                )


@dataclass(frozen=True)
class MultipartFile:
    """One bounded file part prepared by a capability driver."""

    field_name: str
    filename: str
    content_type: str
    content: bytes

    def __post_init__(self) -> None:
        if not _non_empty(self.field_name) or not _non_empty(self.filename):
            raise GatewayHTTPAdapterError(
                "gateway_multipart_file_invalid",
                "multipart file field_name and filename must be non-empty",
            )
        if not _non_empty(self.content_type):
            raise GatewayHTTPAdapterError(
                "gateway_multipart_file_invalid",
                "multipart file content_type must be non-empty",
            )
        if not isinstance(self.content, bytes):
            raise GatewayHTTPAdapterError(
                "gateway_multipart_file_invalid",
                "multipart file content must be bytes",
            )


class BufferedHTTPAdapter:
    """Execute a public SDK JSON request and normalize JSON or binary output."""

    connection_type = "buffered_http"

    def __init__(self, *, bounds: HTTPResponseBounds | None = None) -> None:
        self.bounds = bounds or HTTPResponseBounds()

    async def execute(
        self,
        call_runner: RunnerCall,
        *,
        payload: Mapping[str, Any],
        limits: RunLimitView,
        method: str = "POST",
        call_kwargs: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        limits.raise_if_inactive()
        kwargs = _base_call_kwargs(call_kwargs, payload=payload, method=method)
        kwargs["stream"] = False
        result = await _bounded_call(call_runner, kwargs, limits)
        limits.raise_if_inactive()
        return _normalize_buffered(result, self.bounds)


class HTTPStreamAdapter:
    """Consume a public SDK stream into a finite SSE, NDJSON, or byte result."""

    connection_type = "http_stream"

    def __init__(self, *, bounds: HTTPResponseBounds | None = None) -> None:
        self.bounds = bounds or HTTPResponseBounds()

    async def execute(
        self,
        call_runner: RunnerCall,
        *,
        payload: Mapping[str, Any],
        limits: RunLimitView,
        framing: Literal["auto", "sse", "ndjson", "bytes"] = "auto",
        method: str = "POST",
        call_kwargs: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        if framing not in {"auto", "sse", "ndjson", "bytes"}:
            raise GatewayHTTPAdapterError(
                "gateway_stream_framing_invalid",
                "stream framing must be auto, sse, ndjson, or bytes",
            )
        limits.raise_if_inactive()
        kwargs = _base_call_kwargs(call_kwargs, payload=payload, method=method)
        kwargs["stream"] = True
        stream = await _bounded_call(call_runner, kwargs, limits)
        if not callable(getattr(stream, "aclose", None)):
            raise GatewayHTTPAdapterError(
                "gateway_stream_result_invalid",
                "Gateway SDK streaming call did not return a closeable stream",
            )
        try:
            content_type = str(getattr(stream, "content_type", "") or "").lower()
            effective = _resolve_framing(framing, content_type)
            if effective == "bytes":
                body = await _collect_bytes(stream, limits, self.bounds)
                return {
                    "transport": self.connection_type,
                    "framing": "bytes",
                    "content_type": content_type or "application/octet-stream",
                    "content_base64": base64.b64encode(body).decode("ascii"),
                    "response_bytes": len(body),
                }
            lines = _iter_checked_lines(stream, limits, self.bounds)
            if effective == "sse":
                events, response_bytes, terminated = await _collect_sse(
                    lines, limits, self.bounds
                )
            else:
                events, response_bytes = await _collect_ndjson(
                    lines, limits, self.bounds
                )
                terminated = False
            return {
                "transport": self.connection_type,
                "framing": effective,
                "content_type": content_type or _default_stream_content_type(effective),
                "events": events,
                "event_count": len(events),
                "response_bytes": response_bytes,
                "terminated": terminated,
            }
        finally:
            await stream.aclose()


class MultipartHTTPAdapter:
    """Describe the multipart boundary while the public SDK lacks that API.

    Keeping this explicit is important: posting directly to a discovered URL
    would skip the SDK's 402/payment retry behavior.  Once the SDK publishes a
    multipart argument, this adapter can use it without changing blocks or
    capability drivers.
    """

    connection_type = "multipart_http"

    async def execute(
        self,
        call_runner: RunnerCall,
        *,
        fields: Mapping[str, str | int | float | bool],
        files: Sequence[MultipartFile],
        limits: RunLimitView,
        method: str = "POST",
        call_kwargs: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        del fields, files, method, call_kwargs
        limits.raise_if_inactive()
        if not sdk_call_supports_multipart(call_runner):
            raise GatewayHTTPAdapterError(
                "gateway_sdk_multipart_unsupported",
                "installed Gateway SDK does not expose a public multipart runner call",
            )
        # No public v1 SDK release defines the multipart parameter shape.  Do
        # not guess a wire contract merely because a callable accepts **kwargs.
        raise GatewayHTTPAdapterError(
            "gateway_sdk_multipart_contract_unknown",
            "Gateway SDK multipart support is present but its public contract is unknown",
        )


def sdk_call_supports_multipart(call_runner: RunnerCall) -> bool:
    """Return whether a runner callable explicitly advertises multipart input.

    ``**kwargs`` is intentionally insufficient evidence: treating it as
    support would make compatibility depend on an undocumented SDK detail.
    """

    try:
        parameters = inspect.signature(call_runner).parameters
    except (TypeError, ValueError):
        return False
    return any(name in parameters for name in ("multipart", "files", "form"))


def gateway_http_sdk_support(call_runner: RunnerCall) -> Mapping[str, bool]:
    """Report the HTTP connection modes supported by the public call surface."""

    try:
        parameters = inspect.signature(call_runner).parameters
    except (TypeError, ValueError):
        parameters = {}
    return {
        "buffered_http": "payload" in parameters,
        "http_stream": "payload" in parameters and "stream" in parameters,
        "multipart_http": sdk_call_supports_multipart(call_runner),
    }


def _base_call_kwargs(
    call_kwargs: Mapping[str, Any] | None,
    *,
    payload: Mapping[str, Any],
    method: str,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise GatewayHTTPAdapterError(
            "gateway_http_payload_invalid",
            "Gateway HTTP JSON payload must be an object",
        )
    normalized_method = str(method or "").strip().upper()
    if normalized_method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise GatewayHTTPAdapterError(
            "gateway_http_method_invalid",
            "Gateway HTTP method is unsupported",
        )
    kwargs = dict(call_kwargs or {})
    for owned in ("payload", "method", "stream"):
        if owned in kwargs:
            raise GatewayHTTPAdapterError(
                "gateway_http_call_kwargs_invalid",
                f"adapter-owned argument {owned} cannot be supplied in call_kwargs",
            )
    kwargs.update(payload=dict(payload), method=normalized_method)
    return kwargs


async def _bounded_call(
    call_runner: RunnerCall,
    kwargs: Mapping[str, Any],
    limits: RunLimitView,
) -> Any:
    remaining = max(0.001, float(limits.remaining_seconds()))
    try:
        return await asyncio.wait_for(call_runner(**dict(kwargs)), timeout=remaining)
    except TimeoutError as exc:
        raise GatewayHTTPAdapterError(
            "gateway_http_timeout",
            "Gateway HTTP call exceeded the workflow deadline",
        ) from exc


def _normalize_buffered(result: Any, bounds: HTTPResponseBounds) -> Mapping[str, Any]:
    data = getattr(result, "data", None)
    content = getattr(result, "content", None)
    content_type = str(getattr(result, "content_type", "") or "")
    if isinstance(content, bytes):
        _check_total_bytes(len(content), bounds)
        return {
            "transport": "buffered_http",
            "data": None,
            "content_base64": base64.b64encode(content).decode("ascii"),
            "content_type": content_type or "application/octet-stream",
            "response_bytes": len(content),
        }
    if isinstance(data, Mapping):
        normalized = dict(data)
    elif isinstance(result, Mapping):
        normalized = dict(result)
    else:
        raise GatewayHTTPAdapterError(
            "gateway_http_result_invalid",
            "Gateway SDK returned neither an object nor binary content",
        )
    encoded = _canonical_json(normalized)
    _check_total_bytes(len(encoded), bounds)
    return {
        "transport": "buffered_http",
        "data": normalized,
        "content_base64": None,
        "content_type": content_type or "application/json",
        "response_bytes": len(encoded),
    }


async def _collect_bytes(
    stream: Any,
    limits: RunLimitView,
    bounds: HTTPResponseBounds,
) -> bytes:
    iterator = getattr(stream, "aiter_bytes", None)
    if not callable(iterator):
        raise GatewayHTTPAdapterError(
            "gateway_stream_result_invalid",
            "Gateway SDK stream does not expose aiter_bytes",
        )
    chunks: list[bytes] = []
    total = 0
    async for chunk in _iterate_with_deadline(iterator(), limits):
        limits.raise_if_inactive()
        if not isinstance(chunk, bytes):
            raise GatewayHTTPAdapterError(
                "gateway_stream_chunk_invalid",
                "Gateway SDK byte stream yielded a non-bytes chunk",
            )
        total += len(chunk)
        _check_total_bytes(total, bounds)
        chunks.append(chunk)
    return b"".join(chunks)


async def _iter_checked_lines(
    stream: Any,
    limits: RunLimitView,
    bounds: HTTPResponseBounds,
) -> AsyncIterator[tuple[str, int]]:
    iterator = getattr(stream, "aiter_lines", None)
    if not callable(iterator):
        raise GatewayHTTPAdapterError(
            "gateway_stream_result_invalid",
            "Gateway SDK stream does not expose aiter_lines",
        )
    async for line in _iterate_with_deadline(iterator(), limits):
        limits.raise_if_inactive()
        if not isinstance(line, str):
            raise GatewayHTTPAdapterError(
                "gateway_stream_line_invalid",
                "Gateway SDK line stream yielded a non-string line",
            )
        size = len(line.encode("utf-8")) + 1
        if size > bounds.max_line_bytes:
            raise GatewayHTTPAdapterError(
                "gateway_stream_line_too_large",
                "Gateway HTTP stream line exceeded its configured bound",
            )
        yield line.rstrip("\r"), size


async def _iterate_with_deadline(
    source: AsyncIterator[Any],
    limits: RunLimitView,
) -> AsyncIterator[Any]:
    iterator = source.__aiter__()
    while True:
        limits.raise_if_inactive()
        remaining = max(0.001, float(limits.remaining_seconds()))
        try:
            item = await asyncio.wait_for(iterator.__anext__(), timeout=remaining)
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            raise GatewayHTTPAdapterError(
                "gateway_http_timeout",
                "Gateway HTTP stream exceeded the workflow deadline",
            ) from exc
        yield item


async def _collect_ndjson(
    lines: AsyncIterator[tuple[str, int]],
    limits: RunLimitView,
    bounds: HTTPResponseBounds,
) -> tuple[list[Any], int]:
    events: list[Any] = []
    total = 0
    async for line, size in lines:
        limits.raise_if_inactive()
        total += size
        _check_total_bytes(total, bounds)
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise GatewayHTTPAdapterError(
                "gateway_ndjson_malformed",
                "Gateway NDJSON stream yielded invalid JSON",
            ) from exc
        events.append(event)
        _check_event_count(events, bounds)
    return events, total


async def _collect_sse(
    lines: AsyncIterator[tuple[str, int]],
    limits: RunLimitView,
    bounds: HTTPResponseBounds,
) -> tuple[list[Mapping[str, Any]], int, bool]:
    events: list[Mapping[str, Any]] = []
    fields: dict[str, Any] = {}
    data_lines: list[str] = []
    total = 0
    terminated = False

    def flush() -> None:
        nonlocal fields, data_lines, terminated
        if not fields and not data_lines:
            return
        raw_data = "\n".join(data_lines)
        if raw_data == "[DONE]":
            terminated = True
            fields = {}
            data_lines = []
            return
        event = dict(fields)
        if data_lines:
            event["data"] = _json_or_text(raw_data)
        events.append(event)
        _check_event_count(events, bounds)
        fields = {}
        data_lines = []

    async for line, size in lines:
        limits.raise_if_inactive()
        total += size
        _check_total_bytes(total, bounds)
        if line == "":
            flush()
            if terminated:
                break
            continue
        if line.startswith(":"):
            continue
        name, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if name == "data":
            data_lines.append(value)
        elif name in {"event", "id"}:
            fields[name] = value
        elif name == "retry":
            try:
                fields[name] = int(value)
            except ValueError:
                continue
    if not terminated:
        flush()
    return events, total, terminated


def _resolve_framing(requested: str, content_type: str) -> str:
    if requested != "auto":
        return requested
    if "text/event-stream" in content_type:
        return "sse"
    if "ndjson" in content_type or "jsonl" in content_type:
        return "ndjson"
    return "bytes"


def _default_stream_content_type(framing: str) -> str:
    return "text/event-stream" if framing == "sse" else "application/x-ndjson"


def _check_total_bytes(total: int, bounds: HTTPResponseBounds) -> None:
    if total > bounds.max_response_bytes:
        raise GatewayHTTPAdapterError(
            "gateway_http_response_too_large",
            "Gateway HTTP response exceeded its configured byte bound",
        )


def _check_event_count(events: Sequence[Any], bounds: HTTPResponseBounds) -> None:
    if len(events) > bounds.max_events:
        raise GatewayHTTPAdapterError(
            "gateway_stream_event_limit_exceeded",
            "Gateway HTTP stream exceeded its configured event bound",
        )


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise GatewayHTTPAdapterError(
            "gateway_http_result_invalid",
            "Gateway HTTP JSON response was not serializable",
        ) from exc


def _json_or_text(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _non_empty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())
