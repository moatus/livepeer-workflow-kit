from __future__ import annotations

import asyncio
import importlib
import json
import time
from typing import Any

import pytest

from livepeer_roboflow.capabilities.gateway_session_adapters import (
    GatewaySessionAdapterError,
    GatewaySessionConfig,
    ReservedApplicationView,
    ReservedWebSocketAdapter,
)


def _config(**overrides: Any) -> GatewaySessionConfig:
    values: dict[str, Any] = {
        "signer_url": "https://signer.invalid",
        "signer_headers": {"Authorization": "Bearer secret"},
        "discovery_url": "https://discovery.invalid",
        "discovery_headers": {"X-Discovery": "secret"},
        "orchestrators": ("https://orch.invalid",),
        "max_price": 17,
        "payment_authorizer": object(),
        "deadline": time.monotonic() + 2,
        "cleanup_timeout_seconds": 0.5,
    }
    values.update(overrides)
    return GatewaySessionConfig(**values)


class _ReservedSession:
    app_url = "wss://app.invalid/ws"

    def __init__(self) -> None:
        self.closed = 0

    async def aclose(self) -> None:
        self.closed += 1


class _ReservationSDK:
    def __init__(self) -> None:
        self.session = _ReservedSession()
        self.kwargs: dict[str, Any] = {}

    async def reserve_session(
        self,
        *,
        max_price: Any = None,
        payment_authorizer: Any = None,
        **kwargs: Any,
    ) -> _ReservedSession:
        self.kwargs = {
            **kwargs,
            "max_price": max_price,
            "payment_authorizer": payment_authorizer,
        }
        return self.session


class _UncontrolledReservationSDK:
    def __init__(self) -> None:
        self.session = _ReservedSession()
        self.calls = 0

    async def reserve_session(self, **kwargs: Any) -> _ReservedSession:
        self.calls += 1
        return self.session


def test_reserved_websocket_is_bounded_paid_and_always_closed() -> None:
    sdk = _ReservationSDK()
    seen: list[Any] = []

    async def protocol(view: ReservedApplicationView, remaining: float) -> Any:
        seen.append((view, remaining))
        return {"events": [b"one", b"two"]}

    result = asyncio.run(
        ReservedWebSocketAdapter(sdk=sdk).execute(
            application="moatus/audio-diarized-transcription-stream",
            config=_config(),
            protocol=protocol,
        )
    )

    assert seen[0][0] == ReservedApplicationView(
        "moatus/audio-diarized-transcription-stream", "wss://app.invalid/ws"
    )
    assert 0 < seen[0][1] <= 2
    assert sdk.kwargs["max_price"] == 17
    assert sdk.kwargs["payment_authorizer"] is not None
    assert sdk.kwargs["orchestrators"] == ["https://orch.invalid"]
    assert sdk.session.closed == 1
    assert result == {
        "connection_type": "persistent_websocket",
        "result": {
            "events": [
                {"encoding": "base64", "content": "b25l"},
                {"encoding": "base64", "content": "dHdv"},
            ]
        },
        "cleanup": {"state": "closed"},
    }
    json.dumps(result, allow_nan=False)


def test_reserved_websocket_without_sdk_spend_controls_fails_closed_by_default() -> None:
    sdk = _UncontrolledReservationSDK()

    with pytest.raises(GatewaySessionAdapterError) as failure:
        asyncio.run(
            ReservedWebSocketAdapter(sdk=sdk).execute(
                application="stream-app",
                config=_config(max_price=None, payment_authorizer=None),
                protocol=lambda _view, _remaining: asyncio.sleep(0),
            )
        )

    assert failure.value.code == "sdk_session_spend_controls_unavailable"
    assert sdk.calls == 0


def test_reserved_websocket_allows_explicit_uncontrolled_spend_without_ceiling() -> None:
    sdk = _UncontrolledReservationSDK()

    async def protocol(view: ReservedApplicationView, remaining: float) -> Any:
        return {"app_url": view.app_url}

    result = asyncio.run(
        ReservedWebSocketAdapter(sdk=sdk).execute(
            application="stream-app",
            config=_config(
                max_price=None,
                payment_authorizer=None,
                allow_uncontrolled_sdk_spend=True,
            ),
            protocol=protocol,
        )
    )

    assert sdk.calls == 1
    assert sdk.session.closed == 1
    assert result["provider_metadata"] == {
        "sdk_spend_control": "unmetered_unknown",
        "authorized_wei": "unknown",
        "launcher_override_used": True,
    }


def test_reserved_websocket_override_never_bypasses_numeric_ceiling() -> None:
    sdk = _UncontrolledReservationSDK()

    with pytest.raises(GatewaySessionAdapterError) as failure:
        asyncio.run(
            ReservedWebSocketAdapter(sdk=sdk).execute(
                application="stream-app",
                config=_config(allow_uncontrolled_sdk_spend=True),
                protocol=lambda _view, _remaining: asyncio.sleep(0),
            )
        )

    assert failure.value.code == "sdk_session_spend_controls_unavailable"
    assert sdk.calls == 0


def test_reserved_websocket_closes_on_protocol_error_without_leaking_session() -> None:
    sdk = _ReservationSDK()

    async def protocol(view: ReservedApplicationView, remaining: float) -> Any:
        raise RuntimeError("protocol failed")

    with pytest.raises(RuntimeError, match="protocol failed"):
        asyncio.run(
            ReservedWebSocketAdapter(sdk=sdk).execute(
                application="stream-app",
                config=_config(),
                protocol=protocol,
            )
        )
    assert sdk.session.closed == 1


def test_reserved_websocket_cancellation_stops_protocol_and_closes() -> None:
    sdk = _ReservationSDK()

    async def scenario() -> None:
        cancelled = asyncio.Event()
        protocol_started = asyncio.Event()
        protocol_cancelled = asyncio.Event()

        async def protocol(view: ReservedApplicationView, remaining: float) -> Any:
            try:
                protocol_started.set()
                await asyncio.Event().wait()
            finally:
                protocol_cancelled.set()

        task = asyncio.create_task(
            ReservedWebSocketAdapter(sdk=sdk).execute(
                application="stream-app",
                config=_config(cancellation=cancelled),
                protocol=protocol,
            )
        )
        await protocol_started.wait()
        cancelled.set()
        with pytest.raises(GatewaySessionAdapterError) as failure:
            await task
        assert failure.value.code == "gateway_session_cancelled"
        assert protocol_cancelled.is_set()

    asyncio.run(scenario())
    assert sdk.session.closed == 1


def test_non_serializable_protocol_result_is_rejected_and_session_closed() -> None:
    sdk = _ReservationSDK()

    async def protocol(view: ReservedApplicationView, remaining: float) -> Any:
        return object()

    with pytest.raises(GatewaySessionAdapterError) as failure:
        asyncio.run(
            ReservedWebSocketAdapter(sdk=sdk).execute(
                application="stream-app",
                config=_config(),
                protocol=protocol,
            )
        )
    assert failure.value.code == "non_serializable_result"
    assert sdk.session.closed == 1


def test_missing_public_sdk_surface_fails_at_adapter_construction() -> None:
    with pytest.raises(GatewaySessionAdapterError) as failure:
        ReservedWebSocketAdapter(sdk=object())
    assert failure.value.code == "sdk_surface_unavailable"


def test_installed_sdk_exposes_every_public_surface_used_by_session_adapters() -> None:
    sdk = importlib.import_module("livepeer_gateway")
    assert callable(getattr(sdk, "reserve_session", None))
