"""Bounded adapters for the Gateway SDK's session-oriented public APIs.

These adapters deliberately keep SDK objects inside the transport boundary.  A
protocol handler receives only an immutable, JSON-safe view of the connection,
and every public result is finite and JSON serializable.

The module does not perform SDK discovery or read credentials.  The converged
runtime supplies resolved configuration, its payment authorizer, deadline, and
cancellation signal.  That lets these connection lifecycles share the same
wallet and clock as buffered runner calls without putting transport policy in a
Roboflow block.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import math
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Mapping
from urllib.parse import urlsplit, urlunsplit

import aiohttp


class GatewaySessionAdapterError(RuntimeError):
    """Stable failure raised before an SDK/session object crosses the boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class GatewaySessionConfig:
    """Resolved SDK configuration and runtime-owned execution controls."""

    signer_url: str = ""
    signer_headers: Mapping[str, str] = field(default_factory=dict)
    discovery_url: str = ""
    discovery_headers: Mapping[str, str] = field(default_factory=dict)
    orchestrators: tuple[str, ...] = ()
    max_price: Any = None
    payment_authorizer: Any = None
    deadline: float = field(default_factory=lambda: time.monotonic() + 5.0)
    cancellation: asyncio.Event | None = None
    cleanup_timeout_seconds: float = 5.0
    # Runtime/launcher policy only. Capability profiles and block inputs must
    # never set this. It permits signed SDK APIs without native spend hooks only
    # when no numeric ceiling was requested.
    allow_uncontrolled_sdk_spend: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.deadline, (int, float)) or isinstance(self.deadline, bool):
            raise GatewaySessionAdapterError(
                "invalid_deadline", "deadline must be monotonic seconds"
            )
        if not math.isfinite(float(self.deadline)):
            raise GatewaySessionAdapterError("invalid_deadline", "deadline must be finite")
        if (
            not isinstance(self.cleanup_timeout_seconds, (int, float))
            or isinstance(self.cleanup_timeout_seconds, bool)
            or not math.isfinite(float(self.cleanup_timeout_seconds))
            or self.cleanup_timeout_seconds <= 0
        ):
            raise GatewaySessionAdapterError(
                "invalid_cleanup_timeout", "cleanup_timeout_seconds must be positive and finite"
            )
        if not isinstance(self.allow_uncontrolled_sdk_spend, bool):
            raise GatewaySessionAdapterError(
                "invalid_spend_override", "allow_uncontrolled_sdk_spend must be boolean"
            )


@dataclass(frozen=True)
class ReservedApplicationView:
    """The application endpoint visible to a bounded WebSocket protocol handler."""

    application: str
    app_url: str


ProtocolHandler = Callable[[Any, float], Awaitable[Any]]


class ReservedWebSocketAdapter:
    """Reserve one paid persistent runner, execute a bounded protocol, then close.

    The SDK currently owns reservation/payment but intentionally does not expose
    a generic WebSocket client.  The supplied protocol handler therefore gets
    only ``ReservedApplicationView`` and the remaining seconds; it may use the
    application's documented WebSocket protocol without receiving the SDK
    session or payment objects.
    """

    connection_type = "persistent_websocket"

    def __init__(self, *, sdk: Any) -> None:
        _require_callable(sdk, "reserve_session")
        self._sdk = sdk

    async def execute(
        self,
        *,
        application: str,
        config: GatewaySessionConfig,
        protocol: ProtocolHandler,
    ) -> Mapping[str, Any]:
        app = _required_string(application, field_name="application")
        if not callable(protocol):
            raise GatewaySessionAdapterError("invalid_protocol", "protocol must be callable")

        paid = bool(config.signer_url or config.signer_headers)
        _require_spend_controls_or_override(
            self._sdk.reserve_session,
            config=config,
            surface="runner reservations",
            code="sdk_session_spend_controls_unavailable",
            paid=paid,
        )
        reserve_kwargs = _selection_kwargs(config, self._sdk.reserve_session)
        reserve_kwargs.update(app=app, timeout=_remaining(config))
        session = await _run_bounded(
            self._sdk.reserve_session(**reserve_kwargs),
            config=config,
            operation="reserve_session",
        )
        close = getattr(session, "aclose", None)
        if not callable(close):
            raise GatewaySessionAdapterError(
                "invalid_sdk_session", "reserve_session returned a session without aclose()"
            )

        try:
            app_url = _required_string(getattr(session, "app_url", ""), field_name="app_url")
            result = await _run_bounded(
                protocol(ReservedApplicationView(app, app_url), _remaining(config)),
                config=config,
                operation="persistent_websocket_protocol",
            )
            return _result_envelope(
                self.connection_type,
                result,
                cleanup="closed",
                provider_metadata=_uncontrolled_spend_metadata(
                    self._sdk.reserve_session,
                    config=config,
                    paid=paid,
                ),
            )
        finally:
            await _cleanup(close, config=config)

    async def open_persistent(
        self,
        *,
        application: str,
        config: GatewaySessionConfig,
        protocol: ProtocolHandler,
        operation_timeout_seconds: float,
    ) -> Mapping[str, Any]:
        """Reserve one paid runner and run a retained protocol until closed.

        Reservation/opening remains bounded by ``config.deadline``. The
        driver-owned protocol is not wrapped in that finite deadline; it owns
        bounded send/receive scopes and is stopped by cancellation/close.
        """

        app = _required_string(application, field_name="application")
        if not callable(protocol):
            raise GatewaySessionAdapterError("invalid_protocol", "protocol must be callable")
        if (
            not isinstance(operation_timeout_seconds, (int, float))
            or isinstance(operation_timeout_seconds, bool)
            or not math.isfinite(float(operation_timeout_seconds))
            or operation_timeout_seconds <= 0
        ):
            raise GatewaySessionAdapterError(
                "invalid_operation_timeout",
                "operation_timeout_seconds must be positive and finite",
            )

        paid = bool(config.signer_url or config.signer_headers)
        _require_spend_controls_or_override(
            self._sdk.reserve_session,
            config=config,
            surface="runner reservations",
            code="sdk_session_spend_controls_unavailable",
            paid=paid,
        )
        reserve_kwargs = _selection_kwargs(config, self._sdk.reserve_session)
        reserve_kwargs.update(app=app, timeout=_remaining(config))
        session = await _run_bounded(
            self._sdk.reserve_session(**reserve_kwargs),
            config=config,
            operation="reserve_session",
        )
        close = getattr(session, "aclose", None)
        if not callable(close):
            raise GatewaySessionAdapterError(
                "invalid_sdk_session", "reserve_session returned a session without aclose()"
            )

        try:
            app_url = _required_string(getattr(session, "app_url", ""), field_name="app_url")
            result = await _run_until_cancelled(
                protocol(
                    ReservedApplicationView(app, app_url),
                    float(operation_timeout_seconds),
                ),
                config=config,
                operation="persistent_websocket_protocol",
            )
            return _result_envelope(
                self.connection_type,
                result,
                cleanup="closed",
                provider_metadata=_uncontrolled_spend_metadata(
                    self._sdk.reserve_session,
                    config=config,
                    paid=paid,
                ),
            )
        finally:
            await _cleanup(close, config=config)


@dataclass(frozen=True)
class TrickleSessionDescriptor:
    """Profile-selected wire declaration for a Trickle/WS application session."""

    start_path: str
    websocket_path: str
    input_url_field: str
    websocket_path_field: str
    input_mime_type: str
    start_payload: Mapping[str, Any] = field(default_factory=dict)
    max_event_bytes: int = 1024 * 1024
    max_events: int = 20_000

    def __post_init__(self) -> None:
        for field_name in ("start_path", "websocket_path"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.startswith("/"):
                raise GatewaySessionAdapterError(
                    "gateway_session_invalid_request",
                    f"{field_name} must be an absolute application path",
                )
        for field_name in (
            "input_url_field",
            "websocket_path_field",
            "input_mime_type",
        ):
            _required_string(getattr(self, field_name), field_name=field_name)
        for field_name in ("max_event_bytes", "max_events"):
            value = getattr(self, field_name)
            if type(value) is not int or value <= 0:
                raise GatewaySessionAdapterError(
                    "gateway_session_invalid_request",
                    f"{field_name} must be a positive integer",
                )


class TrickleSessionConnection:
    """Driver-safe ordered byte/event primitives for one reserved session.

    Session ids, control URLs, channel URLs, payment objects, and SDK publisher
    objects remain private to this adapter.
    """

    def __init__(
        self,
        *,
        session: Any,
        publisher: Any,
        websocket: Any,
        http_session: Any,
        descriptor: TrickleSessionDescriptor,
        config: GatewaySessionConfig,
        operation_timeout_seconds: float,
    ) -> None:
        self._session = session
        self._publisher = publisher
        self._websocket = websocket
        self._http_session = http_session
        self._descriptor = descriptor
        self._config = config
        self._operation_timeout_seconds = operation_timeout_seconds
        self._send_lock = asyncio.Lock()
        self._close_lock = asyncio.Lock()
        self._input_finished = False
        self._closed = False
        self._event_count = 0
        self.sent_segment_count = 0
        self.sent_bytes = 0
        self.close_count = 0

    async def send_segment(self, payload: bytes) -> None:
        if self._closed or self._input_finished:
            raise GatewaySessionAdapterError(
                "gateway_session_closed", "cannot publish after Trickle input closure"
            )
        if not isinstance(payload, bytes) or not payload:
            raise GatewaySessionAdapterError(
                "gateway_session_invalid_request", "Trickle segment must be non-empty bytes"
            )

        async def publish() -> None:
            writer = await self._publisher.next()
            async with writer:
                await writer.write(payload)

        async with self._send_lock:
            await self._retained_operation(publish(), "trickle_segment_publish")
            self.sent_segment_count += 1
            self.sent_bytes += len(payload)

    async def send_control(self, payload: Mapping[str, Any]) -> None:
        if self._closed:
            raise GatewaySessionAdapterError(
                "gateway_session_closed", "cannot send control after session closure"
            )
        try:
            encoded = json.dumps(
                dict(payload), sort_keys=True, separators=(",", ":"), allow_nan=False
            )
        except (TypeError, ValueError) as exc:
            raise GatewaySessionAdapterError(
                "gateway_session_invalid_request", "control event must be JSON serializable"
            ) from exc
        await self._retained_operation(
            self._websocket.send_str(encoded), "trickle_session_control_send"
        )

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def iterate() -> AsyncIterator[Mapping[str, Any]]:
            while not self._closed:
                message = await self._retained_operation(
                    self._websocket.receive(), "trickle_session_event_receive"
                )
                if message.type == aiohttp.WSMsgType.TEXT:
                    raw = message.data
                    if not isinstance(raw, str) or len(raw.encode("utf-8")) > self._descriptor.max_event_bytes:
                        raise GatewaySessionAdapterError(
                            "gateway_session_event_limit_exceeded",
                            "Trickle session event exceeded the reviewed byte limit",
                        )
                    try:
                        event = json.loads(raw)
                    except (TypeError, ValueError, json.JSONDecodeError) as exc:
                        raise GatewaySessionAdapterError(
                            "gateway_session_event_malformed",
                            "Trickle session returned non-JSON text",
                        ) from exc
                    if not isinstance(event, Mapping):
                        raise GatewaySessionAdapterError(
                            "gateway_session_event_malformed",
                            "Trickle session event must be a JSON object",
                        )
                    self._event_count += 1
                    if self._event_count > self._descriptor.max_events:
                        raise GatewaySessionAdapterError(
                            "gateway_session_event_limit_exceeded",
                            "Trickle session exceeded the reviewed event limit",
                        )
                    yield dict(event)
                    continue
                if message.type in {
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.CLOSING,
                }:
                    return
                if message.type == aiohttp.WSMsgType.ERROR:
                    raise GatewaySessionAdapterError(
                        "gateway_session_transport_failed",
                        "Trickle session WebSocket ended with an error",
                    )
                raise GatewaySessionAdapterError(
                    "gateway_session_event_malformed",
                    "Trickle session returned a non-text event",
                )

        return iterate()

    async def finish_input(self) -> None:
        if self._closed or self._input_finished:
            return
        self._input_finished = True
        await self._retained_operation(
            _call_close(self._publisher), "trickle_input_close"
        )

    async def aclose(self) -> None:
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self.close_count += 1
        first_error: BaseException | None = None
        resources = [self._websocket, self._http_session, self._session]
        if not self._input_finished:
            resources.insert(0, self._publisher)
            self._input_finished = True
        for resource in resources:
            try:
                await _cleanup(
                    lambda item=resource: _call_close(item), config=self._config
                )
            except BaseException as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    async def _retained_operation(self, awaitable: Awaitable[Any], operation: str) -> Any:
        try:
            return await asyncio.wait_for(
                _run_until_cancelled(
                    awaitable,
                    config=self._config,
                    operation=operation,
                ),
                timeout=self._operation_timeout_seconds,
            )
        except TimeoutError as exc:
            raise GatewaySessionAdapterError(
                "gateway_session_operation_timeout",
                f"{operation} exceeded the operation timeout",
            ) from exc


class TrickleSessionAdapter:
    """Reserve one SDK session and open profile-declared Trickle/WS channels."""

    connection_type = "trickle_session"

    def __init__(self, *, sdk: Any, session_factory: Any = aiohttp.ClientSession) -> None:
        _require_callable(sdk, "reserve_session")
        _require_callable(sdk, "TricklePublisher")
        self._sdk = sdk
        self._session_factory = session_factory

    async def open_persistent(
        self,
        *,
        application: str,
        config: GatewaySessionConfig,
        descriptor: TrickleSessionDescriptor,
        operation_timeout_seconds: float,
    ) -> TrickleSessionConnection:
        app = _required_string(application, field_name="application")
        if (
            not isinstance(operation_timeout_seconds, (int, float))
            or isinstance(operation_timeout_seconds, bool)
            or not math.isfinite(float(operation_timeout_seconds))
            or operation_timeout_seconds <= 0
        ):
            raise GatewaySessionAdapterError(
                "invalid_operation_timeout",
                "operation_timeout_seconds must be positive and finite",
            )
        paid = bool(config.signer_url or config.signer_headers)
        _require_spend_controls_or_override(
            self._sdk.reserve_session,
            config=config,
            surface="runner reservations",
            code="sdk_session_spend_controls_unavailable",
            paid=paid,
        )
        reserve_kwargs = _selection_kwargs(config, self._sdk.reserve_session)
        reserve_kwargs.update(app=app, timeout=_remaining(config))
        session = await _run_bounded(
            self._sdk.reserve_session(**reserve_kwargs),
            config=config,
            operation="reserve_session",
        )
        session_close = getattr(session, "aclose", None)
        if not callable(session_close):
            raise GatewaySessionAdapterError(
                "invalid_sdk_session", "reserve_session returned a session without aclose()"
            )
        http_session = None
        publisher = None
        websocket = None
        try:
            app_url = _required_string(getattr(session, "app_url", ""), field_name="app_url")
            http_session = self._session_factory()
            start_url = _application_url(app_url, descriptor.start_path)
            response = await _run_bounded(
                http_session.post(
                    start_url,
                    json=dict(descriptor.start_payload),
                    timeout=_remaining(config),
                ),
                config=config,
                operation="trickle_session_start",
            )
            try:
                if int(getattr(response, "status", 0)) < 200 or int(
                    getattr(response, "status", 0)
                ) >= 300:
                    raise GatewaySessionAdapterError(
                        "gateway_session_start_failed",
                        "Trickle application rejected session startup",
                    )
                body = await _bounded_json_response(response, descriptor.max_event_bytes)
            finally:
                release = getattr(response, "release", None)
                if callable(release):
                    release()
            input_url = _validated_http_url(body.get(descriptor.input_url_field))
            returned_ws_path = body.get(descriptor.websocket_path_field)
            if returned_ws_path not in (None, descriptor.websocket_path):
                raise GatewaySessionAdapterError(
                    "gateway_session_start_malformed",
                    "Trickle application returned an unexpected WebSocket path",
                )
            ws_url = _websocket_url(app_url, descriptor.websocket_path)
            publisher = self._sdk.TricklePublisher(
                input_url,
                descriptor.input_mime_type,
            )
            websocket = await _run_bounded(
                http_session.ws_connect(
                    ws_url,
                    heartbeat=20,
                    max_msg_size=descriptor.max_event_bytes,
                ),
                config=config,
                operation="trickle_session_websocket_open",
            )
            return TrickleSessionConnection(
                session=session,
                publisher=publisher,
                websocket=websocket,
                http_session=http_session,
                descriptor=descriptor,
                config=config,
                operation_timeout_seconds=float(operation_timeout_seconds),
            )
        except BaseException:
            for resource in (publisher, websocket, http_session, session):
                if resource is None:
                    continue
                try:
                    await _cleanup(lambda item=resource: _call_close(item), config=config)
                except BaseException:
                    pass
            raise

def _selection_kwargs(config: GatewaySessionConfig, reserve: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "signer_url": config.signer_url or None,
        "signer_headers": dict(config.signer_headers) or None,
        "discovery_url": config.discovery_url or None,
        "discovery_headers": dict(config.discovery_headers) or None,
        "orchestrators": list(config.orchestrators) or None,
    }
    if _supports_spend_controls(reserve) and config.max_price is not None:
        kwargs["max_price"] = config.max_price
    if _supports_spend_controls(reserve) and config.payment_authorizer is not None:
        kwargs["payment_authorizer"] = config.payment_authorizer
    return kwargs


def _require_spend_controls_or_override(
    call: Any,
    *,
    config: GatewaySessionConfig,
    surface: str,
    code: str,
    paid: bool,
) -> None:
    if not paid or _supports_spend_controls(call):
        return
    if config.max_price is not None:
        raise GatewaySessionAdapterError(
            code,
            f"capped {surface} require SDK max_price and payment_authorizer support",
        )
    if config.allow_uncontrolled_sdk_spend:
        return
    raise GatewaySessionAdapterError(
        code,
        f"paid {surface} require SDK spend controls or an explicit launcher override",
    )


def _uncontrolled_spend_metadata(
    call: Any, *, config: GatewaySessionConfig, paid: bool
) -> Mapping[str, Any] | None:
    if (
        paid
        and not _supports_spend_controls(call)
        and config.max_price is None
        and config.allow_uncontrolled_sdk_spend
    ):
        return {
            "sdk_spend_control": "unmetered_unknown",
            "authorized_wei": "unknown",
            "launcher_override_used": True,
        }
    return None


def _supports_spend_controls(call: Any) -> bool:
    if not callable(call):
        return False
    try:
        parameters = inspect.signature(call).parameters
    except (TypeError, ValueError):
        return False
    return "max_price" in parameters and "payment_authorizer" in parameters


async def _run_bounded(
    awaitable: Awaitable[Any],
    *,
    config: GatewaySessionConfig,
    operation: str,
) -> Any:
    remaining = _remaining(config)
    operation_task = asyncio.ensure_future(awaitable)
    cancellation_task: asyncio.Task[bool] | None = None
    if config.cancellation is not None:
        cancellation_task = asyncio.create_task(config.cancellation.wait())
    try:
        wait_for = {operation_task}
        if cancellation_task is not None:
            wait_for.add(cancellation_task)
        done, _ = await asyncio.wait(
            wait_for,
            timeout=remaining,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancellation_task is not None and cancellation_task in done:
            operation_task.cancel()
            await _swallow_cancel(operation_task)
            raise GatewaySessionAdapterError(
                "gateway_session_cancelled", f"{operation} was cancelled"
            )
        if operation_task not in done:
            operation_task.cancel()
            await _swallow_cancel(operation_task)
            raise GatewaySessionAdapterError(
                "gateway_session_deadline_exceeded",
                f"{operation} exceeded the deadline",
            )
        return await operation_task
    except asyncio.CancelledError:
        operation_task.cancel()
        await _swallow_cancel(operation_task)
        raise
    finally:
        if cancellation_task is not None:
            cancellation_task.cancel()
            await _swallow_cancel(cancellation_task)


async def _run_until_cancelled(
    awaitable: Awaitable[Any],
    *,
    config: GatewaySessionConfig,
    operation: str,
) -> Any:
    operation_task = asyncio.ensure_future(awaitable)
    cancellation_task: asyncio.Task[bool] | None = None
    if config.cancellation is not None:
        cancellation_task = asyncio.create_task(config.cancellation.wait())
    try:
        if cancellation_task is None:
            return await operation_task
        done, _ = await asyncio.wait(
            {operation_task, cancellation_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        if cancellation_task in done:
            operation_task.cancel()
            await _swallow_cancel(operation_task)
            raise GatewaySessionAdapterError(
                "gateway_session_cancelled", f"{operation} was cancelled"
            )
        return await operation_task
    except asyncio.CancelledError:
        operation_task.cancel()
        await _swallow_cancel(operation_task)
        raise
    finally:
        if cancellation_task is not None:
            cancellation_task.cancel()
            await _swallow_cancel(cancellation_task)


async def _cleanup(close: Callable[[], Any], *, config: GatewaySessionConfig) -> None:
    cleanup_task: asyncio.Future[Any] | None = None
    try:
        value = close()
        if inspect.isawaitable(value):
            cleanup_task = asyncio.ensure_future(value)
            await asyncio.wait_for(
                asyncio.shield(cleanup_task), timeout=float(config.cleanup_timeout_seconds)
            )
    except asyncio.CancelledError:
        if cleanup_task is not None and not cleanup_task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(cleanup_task),
                    timeout=float(config.cleanup_timeout_seconds),
                )
            except (asyncio.CancelledError, Exception):
                pass
        raise
    except Exception as exc:
        raise GatewaySessionAdapterError(
            "gateway_session_cleanup_failed", "SDK session cleanup failed"
        ) from exc


async def _swallow_cancel(task: asyncio.Future[Any]) -> None:
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


def _remaining(config: GatewaySessionConfig) -> float:
    if config.cancellation is not None and config.cancellation.is_set():
        raise GatewaySessionAdapterError("gateway_session_cancelled", "execution was cancelled")
    remaining = float(config.deadline) - time.monotonic()
    if remaining <= 0:
        raise GatewaySessionAdapterError(
            "gateway_session_deadline_exceeded", "execution deadline has elapsed"
        )
    return max(0.001, remaining)


def _application_url(app_url: str, path: str) -> str:
    parsed = urlsplit(str(app_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise GatewaySessionAdapterError(
            "invalid_sdk_session", "reserved session omitted a valid application URL"
        )
    joined_path = parsed.path.rstrip("/") + path
    return urlunsplit((parsed.scheme, parsed.netloc, joined_path, parsed.query, ""))


def _websocket_url(app_url: str, path: str) -> str:
    parsed = urlsplit(_application_url(app_url, path))
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return urlunsplit((scheme, parsed.netloc, parsed.path, parsed.query, ""))


def _validated_http_url(value: Any) -> str:
    url = _required_string(value, field_name="Trickle input URL")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise GatewaySessionAdapterError(
            "gateway_session_start_malformed",
            "Trickle application returned an invalid input channel URL",
        )
    return url


async def _bounded_json_response(response: Any, maximum: int) -> Mapping[str, Any]:
    content_length = getattr(response, "content_length", None)
    if type(content_length) is int and content_length > maximum:
        raise GatewaySessionAdapterError(
            "gateway_session_start_malformed",
            "Trickle application startup response exceeded the byte limit",
        )
    read = getattr(response, "read", None)
    if callable(read):
        raw = await read()
        if not isinstance(raw, bytes) or len(raw) > maximum:
            raise GatewaySessionAdapterError(
                "gateway_session_start_malformed",
                "Trickle application startup response exceeded the byte limit",
            )
        try:
            body = json.loads(raw)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            raise GatewaySessionAdapterError(
                "gateway_session_start_malformed",
                "Trickle application startup response was not JSON",
            ) from exc
    else:
        json_method = getattr(response, "json", None)
        if not callable(json_method):
            raise GatewaySessionAdapterError(
                "gateway_session_start_malformed",
                "Trickle application startup response was unreadable",
            )
        body = await json_method()
    if not isinstance(body, Mapping):
        raise GatewaySessionAdapterError(
            "gateway_session_start_malformed",
            "Trickle application startup response must be an object",
        )
    return dict(body)


async def _call_close(resource: Any) -> None:
    close = getattr(resource, "aclose", None)
    if not callable(close):
        close = getattr(resource, "close", None)
    if not callable(close):
        return
    result = close()
    if inspect.isawaitable(result):
        await result


def _result_envelope(
    connection_type: str,
    result: Any,
    *,
    cleanup: str,
    provider_metadata: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    envelope: dict[str, Any] = {
        "connection_type": connection_type,
        "result": _json_value(result),
        "cleanup": {"state": cleanup},
    }
    if provider_metadata is not None:
        envelope["provider_metadata"] = _json_value(provider_metadata)
    return envelope


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        if isinstance(value, float) and not math.isfinite(value):
            raise GatewaySessionAdapterError(
                "non_serializable_result", "result contains a non-finite number"
            )
        return value
    if isinstance(value, bytes):
        return {
            "encoding": "base64",
            "content": base64.b64encode(value).decode("ascii"),
        }
    if isinstance(value, Mapping):
        if not all(isinstance(key, str) for key in value):
            raise GatewaySessionAdapterError(
                "non_serializable_result", "result object keys must be strings"
            )
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    raise GatewaySessionAdapterError(
        "non_serializable_result", f"result contains unsupported {type(value).__name__}"
    )


def _required_string(value: Any, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GatewaySessionAdapterError(
            "gateway_session_invalid_request",
            f"{field_name} must be a non-empty string",
        )
    return value.strip()


def _require_callable(value: Any, name: str) -> None:
    if not callable(getattr(value, name, None)):
        raise GatewaySessionAdapterError(
            "sdk_surface_unavailable", f"installed Gateway SDK does not expose {name}"
        )


__all__ = [
    "GatewaySessionAdapterError",
    "GatewaySessionConfig",
    "ReservedApplicationView",
    "ReservedWebSocketAdapter",
    "TrickleSessionAdapter",
    "TrickleSessionConnection",
    "TrickleSessionDescriptor",
]
