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
import math
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping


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
]
