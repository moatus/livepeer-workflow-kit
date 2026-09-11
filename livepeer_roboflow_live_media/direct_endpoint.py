"""Direct application binding for caller-owned HTTP(S) runner endpoints."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import math
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import urlsplit, urlunsplit

from .streaming_audio import LiveMediaApplicationError


ApplicationProtocol = Callable[[Any, float], Awaitable[Mapping[str, Any]]]


@dataclass(frozen=True)
class DirectEndpointApplicationView:
    """Protocol-safe view matching a reserved application's public URL view."""

    app_url: str


class DirectEndpointApplicationClient:
    """Run a profile-owned protocol against one explicitly configured endpoint.

    This client performs no discovery, payment, authentication, or task
    dispatch.  The selected capability driver still owns the WebSocket path,
    framing, controls, and event contract.
    """

    connection_type = "persistent_websocket"

    def __init__(
        self,
        *,
        application: str,
        base_url: str,
        operation_timeout_seconds: float,
    ) -> None:
        self.application = str(application or "").strip()
        if not self.application:
            raise LiveMediaApplicationError(
                "direct audio endpoint requires an application identity"
            )
        self.base_url = _validated_base_url(base_url)
        self.operation_timeout_seconds = _positive_timeout(operation_timeout_seconds)
        self.close_count = 0

    def status(self) -> Mapping[str, Any]:
        return {
            "connection_type": self.connection_type,
            "executable": True,
            "state": "direct_endpoint_configured",
        }

    async def execute(
        self,
        *,
        protocol: ApplicationProtocol,
        **_kwargs: Any,
    ) -> Mapping[str, Any]:
        return await self._run_protocol(protocol, self.operation_timeout_seconds)

    async def open_persistent_websocket(
        self,
        *,
        protocol: ApplicationProtocol,
        operation_timeout_seconds: float,
        **_kwargs: Any,
    ) -> Mapping[str, Any]:
        return await self._run_protocol(
            protocol,
            min(
                self.operation_timeout_seconds,
                _positive_timeout(operation_timeout_seconds),
            ),
        )

    async def _run_protocol(
        self,
        protocol: ApplicationProtocol,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        if not callable(protocol):
            raise LiveMediaApplicationError(
                "direct audio endpoint requires an application protocol"
            )
        result = protocol(
            DirectEndpointApplicationView(app_url=self.base_url),
            timeout_seconds,
        )
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, Mapping):
            raise LiveMediaApplicationError(
                "direct audio endpoint protocol returned a non-object result"
            )
        return dict(result)

    async def aclose(self) -> None:
        if self.close_count == 0:
            self.close_count = 1


def _validated_base_url(value: str) -> str:
    raw = str(value or "").strip()
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise LiveMediaApplicationError(
            "--audio-endpoint-url must be an http or https runner base URL"
        )
    if parsed.username is not None or parsed.password is not None:
        raise LiveMediaApplicationError(
            "--audio-endpoint-url must not contain embedded credentials"
        )
    if parsed.query or parsed.fragment:
        raise LiveMediaApplicationError(
            "--audio-endpoint-url must not contain a query string or fragment"
        )
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _positive_timeout(value: float) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise LiveMediaApplicationError(
            "direct audio endpoint timeout must be a positive decimal"
        )
    return float(value)


__all__ = ["DirectEndpointApplicationClient", "DirectEndpointApplicationView"]
