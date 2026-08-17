"""Decision-003 compatibility for the accepted Phase 2 offline producer.

This module is intentionally separate from the SDK-native production transport in
``adapters.py``.  The installed-SDK factory and every ``sdk=`` construction return
that production transport directly.  Only an explicit, complete set of injected
offline callbacks can construct the compatibility transport below.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from .adapters import (
    CapabilityInvocation,
    CapabilityProviderError,
    GatewaySDKConfig,
    GatewaySDKExecution,
    GatewaySDKSessionTransport as SDKNativeGatewaySDKSessionTransport,
)
from .registry import CapabilityManifestEntry


@dataclass(frozen=True)
class _InjectedOfflineResult:
    """Minimal result shape consumed by the provider-neutral normalizer."""

    data: Mapping[str, Any]
    runner_url: str = ""
    runner: Any = None
    session_id: str = ""
    payment_session: Any = None
    content: bytes | None = None
    content_type: str = ""


@dataclass(frozen=True)
class _InjectedOfflineRunner:
    """Non-network runner marker; its empty identities cannot leak fixture URLs."""

    url: str = ""
    orchestrator_url: str = ""


class InjectedOfflineGatewaySessionTransport:
    """Callback-only Phase 2 fixture boundary permitted by Decision 003.

    This is not an SDK adapter and it is never returned by the production factory.
    Its only purpose is to keep the provenance-bound deterministic Phase 2 producer
    executable without credentials or network access.
    """

    def __init__(
        self,
        *,
        reserve_session: Callable[..., Awaitable[Any]],
        call_runner: Callable[..., Awaitable[Mapping[str, Any]]],
        close_session: Callable[..., Awaitable[None]],
    ) -> None:
        if not all(callable(value) for value in (reserve_session, call_runner, close_session)):
            raise CapabilityProviderError(
                "offline gateway fixture requires three explicit async callbacks"
            )
        self._reserve_fixture = reserve_session
        self._call_fixture = call_runner
        self._close_fixture = close_session

    async def execute(
        self,
        *,
        config: GatewaySDKConfig,
        entry: CapabilityManifestEntry,
        invocation: CapabilityInvocation,
    ) -> GatewaySDKExecution:
        application = str(
            entry.runner_app or entry.metadata.get("runner_app") or ""
        ).strip()
        if not application:
            raise CapabilityProviderError("offline gateway fixture requires runner_app")

        session = await self._reserve_fixture(
            app=application,
            signer_url=config.signer_url,
            signer_headers=dict(config.signer_headers),
            discovery_url=config.discovery_url or None,
            orchestrators=list(config.orchestrators),
        )
        close_calls = 0
        try:
            raw = await self._call_fixture(
                session=session,
                payload=invocation.to_transport_payload(),
                signer_url=config.signer_url,
                signer_headers=dict(config.signer_headers),
            )
            if not isinstance(raw, Mapping):
                raise CapabilityProviderError(
                    "offline gateway fixture result must be a mapping"
                )
        finally:
            close_calls += 1
            await self._close_fixture(session=session)

        cleanup = {
            "required": True,
            "not_applicable": False,
            "attempted": True,
            "close_call_count": close_calls,
            "state": "closed",
        }
        application_result = {
            key: value
            for key, value in raw.items()
            if key not in {"provider_metadata", "session"}
        }
        return GatewaySDKExecution(
            result=_InjectedOfflineResult(data=application_result),
            application=application,
            execution_mode="reserved_session",
            runner=_InjectedOfflineRunner(),
            price={"currency": "none", "unit": "offline", "amount": 0},
            budget={"passed": True, "offline_fixture": True},
            candidate_rejections=(),
            cleanup=cleanup,
            session={"retained": False, "cleanup": cleanup},
            payment_observed=False,
            payment_observation_basis="none",
        )


class GatewaySDKSessionTransport:
    """Export facade separating explicit offline injection from production SDK use."""

    def __new__(
        cls,
        *,
        sdk: Any = None,
        reserve_session: Callable[..., Awaitable[Any]] | None = None,
        call_runner: Callable[..., Awaitable[Mapping[str, Any]]] | None = None,
        close_session: Callable[..., Awaitable[None]] | None = None,
    ) -> Any:
        callbacks = (reserve_session, call_runner, close_session)
        if sdk is not None:
            if any(value is not None for value in callbacks):
                raise CapabilityProviderError(
                    "SDK-native and injected-offline transports are mutually exclusive"
                )
            return SDKNativeGatewaySDKSessionTransport(sdk=sdk)
        if all(value is not None for value in callbacks):
            return InjectedOfflineGatewaySessionTransport(
                reserve_session=reserve_session,
                call_runner=call_runner,
                close_session=close_session,
            )
        raise CapabilityProviderError(
            "use sdk= for SDK-native execution or inject all offline fixture callbacks"
        )

    @classmethod
    def from_installed_sdk(cls) -> SDKNativeGatewaySDKSessionTransport:
        """Return the production SDK-native type without entering this facade."""

        return SDKNativeGatewaySDKSessionTransport.from_installed_sdk()


__all__ = [
    "GatewaySDKSessionTransport",
    "InjectedOfflineGatewaySessionTransport",
]
