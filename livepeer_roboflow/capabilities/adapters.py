"""Shared task adapters and explicit product/development provider paths.

The adapters own the stable product envelope while transports own provider
mechanics.  This separation lets Roboflow blocks, direct Python calls, and
future CLI/MCP wrappers reuse behavior without embedding payment or endpoint
details in each surface.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import json
import math
import os
import re
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Protocol, Sequence

from ..schemas.capability import CapabilityResult
from .gateway_sdk import (
    GATEWAY_DISCOVERY_HEADERS_ENV,
    GATEWAY_DISCOVERY_URL_ENV,
    GATEWAY_ORCHESTRATORS_ENV,
    GATEWAY_SIGNER_HEADERS_ENV,
    GATEWAY_SIGNER_URL_COMPAT_ENV,
    GATEWAY_SIGNER_URL_ENV,
    GATEWAY_TOKEN_ENV,
    GatewaySDKConfigurationError,
    load_gateway_sdk,
    resolve_gateway_sdk_config,
)
from .registry import CapabilityManifestEntry, CapabilityRegistry
from .audio_transcription import (
    GATEWAY_AUDIO_APPLICATION,
    GatewayAudioProtocolError,
    materialize_pcm16_mono_16khz,
    stream_transcription_protocol,
)
from .text_completion import (
    TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
    TEXT_COMPLETION_OPERATION,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionApplicationContract,
    TextCompletionInputs,
    TextCompletionProfileError,
    normalize_text_completion_response,
)

ENDPOINT_PROVIDER = "endpoint"
GATEWAY_SDK_PROVIDER = "gateway_sdk"
RUNNER_PROVIDER = "runner"

_SENSITIVE_FIELD_NAMES = {
    "api_key",
    "apikey",
    "authorization",
    "bearer_token",
    "credential",
    "credentials",
    "password",
    "payment_envelope",
    "refresh_token",
    "secret",
    "signer_header",
    "signer_headers",
    "signer_headers_json",
    "access_token",
}
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_INLINE_SECRET_PATTERN = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret)"
    r"(\s*[:=]\s*)([^\s,;}\]]+)"
)
_PROTECTED_RESERVE_OPTIONS = {
    "discovery_headers",
    "discovery_url",
    "signer_headers",
    "signer_url",
}
_PROTECTED_INVOCATION_OPTIONS = _PROTECTED_RESERVE_OPTIONS

_SDK_PRICE_UNITS = {
    "720p",
    "720p-pixel-seconds",
    "fixed",
    "hour",
    "seconds",
}
_MAX_UINT256 = (1 << 256) - 1
_MAX_WEI_DIGITS = 78


@dataclass
class _GatewayCommandAuthorizationLedger:
    """Context-scoped native authorization ledger at the SDK signer boundary."""

    command_budget_wei: int
    payment_observed: bool = False
    authorization_attempts: int = 0
    cumulative_authorized_wei: int = 0
    authorization_ticks: list[Mapping[str, Any]] = field(default_factory=list)
    price_unit: str = ""
    per_unit_ceiling_wei: int = 0
    rejected_over_budget_ticks: int = 0
    budget_exceeded: asyncio.Event = field(default_factory=asyncio.Event)

    def configure_candidate(
        self, *, price_unit: str, per_unit_ceiling_wei: int
    ) -> None:
        if (
            price_unit not in _SDK_PRICE_UNITS
            or per_unit_ceiling_wei < 0
            or per_unit_ceiling_wei > _MAX_UINT256
        ):
            raise GatewaySDKExecutionError(
                "budget_preflight_failed",
                summary="candidate signer rate cannot be represented by the native ledger",
                failure_category="budget_preflight_failed",
                failure_stage="signer_payment_boundary",
            )
        self.price_unit = price_unit
        self.per_unit_ceiling_wei = per_unit_ceiling_wei

    def bind_max_price(
        self,
        *,
        payment_type: Any,
        max_price: Any,
    ) -> Mapping[str, Any]:
        if not isinstance(max_price, Mapping):
            raise GatewaySDKExecutionError(
                "budget_preflight_failed",
                summary="SDK signer call omitted maxPrice",
                failure_category="budget_preflight_failed",
                failure_stage="signer_payment_boundary",
            )
        if (
            str(max_price.get("currency") or "").strip().lower() != "wei"
            or str(max_price.get("unit") or "").strip().lower() != self.price_unit
            or payment_type
            != {
                "fixed": "fixed",
                "hour": "live",
                "seconds": "live",
                "720p": "lv2v",
                "720p-pixel-seconds": "lv2v",
            }[self.price_unit]
        ):
            raise GatewaySDKExecutionError(
                "budget_preflight_failed",
                summary="SDK signer maxPrice contract differs from discovered wei pricing",
                failure_category="budget_preflight_failed",
                failure_stage="signer_payment_boundary",
            )
        return {
            **dict(max_price),
            "price": str(self.per_unit_ceiling_wei),
            "currency": "wei",
            "unit": self.price_unit,
        }

    def begin_authorization(self) -> None:
        """Reserve one SDK signer request before it crosses the network boundary."""

        next_total = self.cumulative_authorized_wei + self.per_unit_ceiling_wei
        if next_total > self.command_budget_wei:
            self.rejected_over_budget_ticks += 1
            self.budget_exceeded.set()
            raise GatewaySDKExecutionError(
                "native_budget_exceeded",
                summary="the next SDK authorization tick exceeds the command native budget",
                may_have_been_charged=self.payment_observed,
                provider_metadata=self.evidence(),
                failure_category="budget_preflight_failed",
                failure_stage="signer_payment_boundary",
            )
        self.authorization_attempts += 1
        self.cumulative_authorized_wei = next_total
        self.payment_observed = True
        self.authorization_ticks.append(
            {
                "ordinal": self.authorization_attempts,
                "authorized_wei": str(self.per_unit_ceiling_wei),
                "cumulative_authorized_wei": str(self.cumulative_authorized_wei),
                "remaining_budget_wei": str(
                    self.command_budget_wei - self.cumulative_authorized_wei
                ),
                "price_unit": self.price_unit,
            }
        )

    def evidence(self) -> Mapping[str, Any]:
        return {
            "command_native_budget_wei": str(self.command_budget_wei),
            "cumulative_authorized_wei": str(self.cumulative_authorized_wei),
            "signer_authorization_attempts": self.authorization_attempts,
            "authorization_ticks": list(self.authorization_ticks),
            "payment_observed": self.payment_observed,
            "payment_observation_basis": self.observation_basis,
            "rejected_over_budget_ticks": self.rejected_over_budget_ticks,
        }

    @property
    def observation_basis(self) -> str:
        if self.payment_observed:
            return "enforcing_signer_boundary.authorization_attempt"
        return "none"


_GATEWAY_COMMAND_PAYMENT_GUARD: ContextVar[
    Optional[_GatewayCommandAuthorizationLedger]
] = ContextVar("livepeer_gateway_command_payment_guard", default=None)


def _install_gateway_payment_boundary_wrapper(sdk: Any) -> None:
    """Install a context-scoped wrapper used by official ``call_runner``.

    SDK 1.0 closes over ``LivePaymentSession`` in its public runner module.
    Replacing that class with a public-subclass wrapper keeps public SDK
    execution intact while enforcing the command-wide native ledger. Calls
    outside a guarded Decision-020 command delegate unchanged.
    """

    result_type = getattr(sdk, "LiveRunnerCallResult", None)
    module = inspect.getmodule(result_type)
    payment_type = getattr(sdk, "LivePaymentSession", None)
    if module is None or not isinstance(payment_type, type):
        return
    current = getattr(module, "LivePaymentSession", None)
    if not getattr(current, "_livepeer_command_budget_wrapper", False):
        if current is not payment_type:
            return

        class EnforcingLivePaymentSession(payment_type):  # type: ignore[misc, valid-type]
            _livepeer_command_budget_wrapper = True

            def __init__(self, *args: Any, **kwargs: Any) -> None:
                guard = _GATEWAY_COMMAND_PAYMENT_GUARD.get()
                if guard is not None:
                    kwargs["max_price"] = guard.bind_max_price(
                        payment_type=kwargs.get("type"),
                        max_price=kwargs.get("max_price"),
                    )
                super().__init__(*args, **kwargs)
                self._livepeer_command_guard = guard

            async def _payment_request(self) -> Any:
                guard = self._livepeer_command_guard
                if guard is not None:
                    guard.begin_authorization()
                return await super()._payment_request()

        EnforcingLivePaymentSession.__name__ = "LivePaymentSession"
        EnforcingLivePaymentSession.__qualname__ = "LivePaymentSession"
        setattr(module, "LivePaymentSession", EnforcingLivePaymentSession)

    # ``reserve_session`` owns persistent candidate iteration, so the exact
    # candidate rate must be bound before SDK 1.0's float-based pad helper can
    # expand it. This wrapper changes only guarded product commands; every
    # other SDK caller retains the official implementation unchanged.
    sdk_pad = getattr(module, "_pad_runner_price", None)
    if callable(sdk_pad) and not getattr(
        sdk_pad, "_livepeer_exact_integer_price_wrapper", False
    ):
        original_pad = sdk_pad

        def exact_integer_pad(price_info: Any) -> Any:
            guard = _GATEWAY_COMMAND_PAYMENT_GUARD.get()
            if guard is None:
                return original_pad(price_info)
            price, currency, unit = _gateway_price_info(price_info)
            if currency != "wei" or unit not in _SDK_PRICE_UNITS:
                raise GatewaySDKExecutionError(
                    "native_budget_unenforceable",
                    summary="runner price is not an SDK-supported native wei rate",
                )
            padded = int(
                (price * Decimal(1012) / Decimal(1000)).to_integral_value(
                    rounding=ROUND_CEILING
                )
            )
            guard.configure_candidate(
                price_unit=unit,
                per_unit_ceiling_wei=padded,
            )
            return replace(price_info, price=padded, currency="wei", unit=unit)

        exact_integer_pad._livepeer_exact_integer_price_wrapper = True  # type: ignore[attr-defined]
        exact_integer_pad._livepeer_original = original_pad  # type: ignore[attr-defined]
        setattr(module, "_pad_runner_price", exact_integer_pad)


class CapabilityProviderError(RuntimeError):
    """A provider could not configure or execute a capability."""


class EndpointTransport(Protocol):
    def call(
        self,
        invocation: "CapabilityInvocation",
        entry: CapabilityManifestEntry,
    ) -> Any:
        ...


class CapabilityProvider(Protocol):
    name: str

    async def aexecute(
        self,
        invocation: "CapabilityInvocation",
        entry: CapabilityManifestEntry,
    ) -> Dict[str, Any]:
        ...


@dataclass(frozen=True)
class CapabilityInvocation:
    task: str
    operation: str
    capability: str
    offering: str
    input: Mapping[str, Any] = field(default_factory=dict)
    options: Mapping[str, Any] = field(default_factory=dict)
    session: Mapping[str, Any] = field(default_factory=dict)

    def to_transport_payload(self) -> Dict[str, Any]:
        return {
            "task": self.task,
            "operation": self.operation,
            "capability": self.capability,
            "offering": self.offering,
            "input": dict(self.input),
            "options": dict(self.options),
            "session": dict(self.session),
        }


class HandlerEndpointTransport:
    """Endpoint transport backed by injected operation handlers.

    This is also the compatibility bridge for existing runner clients: callers
    can register the established transcription, streaming, Florence, detection,
    or session function without changing its endpoint behavior.
    """

    def __init__(self, handlers: Mapping[str, Callable[..., Any]]) -> None:
        self.handlers = dict(handlers)

    def call(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Any:
        handler = self.handlers.get(invocation.operation) or self.handlers.get(
            invocation.task
        )
        if handler is None:
            raise CapabilityProviderError(
                f"endpoint transport has no handler for {invocation.operation!r}"
            )
        return handler(invocation=invocation, entry=entry)


class ExistingClientEndpointTransport:
    """Concrete endpoint seam over clients already shipped by the plugin.

    It delegates to each client's established operation method instead of
    inventing a generic HTTP protocol. :class:`EndpointProvider` remains
    responsible for the stable normalized result envelope.
    """

    _METHODS = {
        "transcribe": ("transcribe_audio_file", "transcribe"),
        "stream_transcription": ("stream_transcription", "transcribe_stream"),
        "analyze_image": ("analyze_image",),
        "detect_objects": ("detect_objects",),
        "rank_moments": ("rank_moments",),
        "run_session": ("run_session",),
    }

    def __init__(self, clients: Mapping[str, Any]) -> None:
        self.clients = dict(clients)

    @property
    def secret_values(self) -> tuple[str, ...]:
        values = []
        for client in self.clients.values():
            for name in ("api_key", "_api_key"):
                value = getattr(client, name, None)
                if isinstance(value, str) and value:
                    values.append(value)
        return tuple(values)

    def call(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Any:
        client = self.clients.get(invocation.operation) or self.clients.get(
            invocation.task
        )
        if client is None:
            raise CapabilityProviderError(
                f"endpoint client is not configured for {invocation.operation!r}"
            )
        method = None
        for method_name in self._METHODS.get(
            invocation.operation, (invocation.operation,)
        ):
            candidate = getattr(client, method_name, None)
            if callable(candidate):
                method = candidate
                break
        if method is None:
            raise CapabilityProviderError(
                f"endpoint client for {invocation.operation!r} exposes no supported method"
            )
        kwargs = dict(invocation.input)
        if invocation.operation == "transcribe":
            kwargs.setdefault("capability", invocation.capability)
            kwargs.setdefault("offering", invocation.offering)
        elif invocation.operation == "analyze_image":
            kwargs.setdefault("model_id", invocation.offering)
        elif invocation.operation == "rank_moments":
            kwargs.setdefault("provider", ENDPOINT_PROVIDER)
        return method(**kwargs)


class EndpointProvider:
    """Provider adapter for URL-addressed runners and LOC endpoints."""

    name = ENDPOINT_PROVIDER

    def __init__(
        self,
        transport: EndpointTransport,
        *,
        secret_values: Sequence[str] = (),
    ) -> None:
        self.transport = transport
        transport_secrets = getattr(transport, "secret_values", ())
        self.secret_values = tuple(
            str(value)
            for value in (*secret_values, *transport_secrets)
            if str(value)
        )

    async def aexecute(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Dict[str, Any]:
        try:
            raw = self.transport.call(invocation, entry)
            raw = await _maybe_await(raw)
        except Exception as exc:
            return _failed_result(
                invocation=invocation,
                provider=self.name,
                entry=entry,
                error=exc,
                secret_values=self.secret_values,
            )
        return normalize_capability_result(
            raw,
            invocation=invocation,
            provider=self.name,
            entry=entry,
            secret_values=self.secret_values,
        )

    def execute(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Dict[str, Any]:
        return _run_sync(self.aexecute(invocation, entry))


class RunnerProvider(EndpointProvider):
    """Development-only adapter for an explicitly configured direct runner."""

    name = RUNNER_PROVIDER

    async def aexecute(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Dict[str, Any]:
        try:
            raw = self.transport.call(invocation, entry)
            raw = await _maybe_await(raw)
        except Exception as exc:
            return _failed_result(
                invocation=invocation,
                provider=self.name,
                entry=entry,
                error=exc,
                secret_values=self.secret_values,
                provider_metadata={
                    "execution_mode": "self_hosted",
                    "payment_handling": "none",
                    "testing_tier": "T1",
                },
            )
        return normalize_capability_result(
            raw,
            invocation=invocation,
            provider=self.name,
            entry=entry,
            secret_values=self.secret_values,
            provider_metadata={
                "execution_mode": "self_hosted",
                "payment_handling": "none",
                "testing_tier": "T1",
                "t2_eligible": False,
            },
        )


@dataclass(frozen=True, repr=False)
class GatewaySDKConfig:
    """Credential and discovery inputs for the Livepeer-native provider."""

    signer_url: str
    signer_headers: Mapping[str, str]
    discovery_url: str = ""
    discovery_headers: Mapping[str, str] = field(default_factory=dict)
    orchestrators: tuple[str, ...] = ()
    source_type: str = "decomposed"
    fields_present: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.signer_url.strip():
            raise CapabilityProviderError(
                f"gateway_sdk requires {GATEWAY_SIGNER_URL_ENV} "
                f"(or compatibility variable {GATEWAY_SIGNER_URL_COMPAT_ENV})"
            )
        if not self.signer_headers and self.source_type != "composite_sdk_token":
            raise CapabilityProviderError(
                f"gateway_sdk requires {GATEWAY_SIGNER_HEADERS_ENV}"
            )
        if not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in self.signer_headers.items()
        ):
            raise CapabilityProviderError(
                f"{GATEWAY_SIGNER_HEADERS_ENV} must decode to a string-to-string object"
            )
        if not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in self.discovery_headers.items()
        ):
            raise CapabilityProviderError(
                f"{GATEWAY_DISCOVERY_HEADERS_ENV} must decode to a string-to-string object"
            )
        if self.discovery_headers and not self.discovery_url:
            raise CapabilityProviderError(
                f"{GATEWAY_DISCOVERY_HEADERS_ENV} requires {GATEWAY_DISCOVERY_URL_ENV}"
            )

    @classmethod
    def from_env(
        cls,
        environ: Optional[Mapping[str, str]] = None,
        *,
        sdk: Any = None,
    ) -> "GatewaySDKConfig":
        env = os.environ if environ is None else environ
        try:
            resolved = resolve_gateway_sdk_config(env, sdk=sdk)
        except GatewaySDKConfigurationError as exc:
            message = exc.code
            if exc.code == "configuration_not_present":
                message = (
                    f"gateway_sdk requires {GATEWAY_TOKEN_ENV} (preferred) or "
                    f"{GATEWAY_SIGNER_URL_ENV} with {GATEWAY_SIGNER_HEADERS_ENV}"
                )
            raise CapabilityProviderError(message) from exc
        return cls(
            signer_url=resolved.signer_url,
            signer_headers=resolved.signer_headers,
            discovery_url=resolved.discovery_url,
            discovery_headers=resolved.discovery_headers,
            orchestrators=resolved.orchestrators,
            source_type=resolved.source_type,
            fields_present=resolved.fields_present,
        )


@dataclass(frozen=True)
class GatewaySDKExecution:
    """Safe transport state plus one real SDK ``LiveRunnerCallResult``."""

    result: Any
    application: str
    execution_mode: str
    runner: Any
    price: Mapping[str, Any]
    budget: Mapping[str, Any]
    candidate_rejections: tuple[Mapping[str, Any], ...]
    cleanup: Mapping[str, Any]
    session: Mapping[str, Any]
    payment_observed: bool
    payment_observation_basis: str
    attempt: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _GatewayApplicationResult:
    """Minimal SDK-result-compatible carrier for a persistent application."""

    data: Mapping[str, Any]
    content: bytes | None = None
    content_type: str = "application/json"


class GatewaySDKExecutionError(CapabilityProviderError):
    """Stable failure with only safe, provider-neutral diagnostic state."""

    def __init__(
        self,
        code: str,
        *,
        summary: str,
        retryable: bool = False,
        may_have_been_charged: bool = False,
        provider_metadata: Optional[Mapping[str, Any]] = None,
        session: Optional[Mapping[str, Any]] = None,
        failure_category: Optional[str] = None,
        failure_stage: Optional[str] = None,
        exception_class: Optional[str] = None,
        http_status: Optional[int] = None,
    ) -> None:
        super().__init__(summary)
        self.code = code
        self.retryable = retryable
        self.may_have_been_charged = may_have_been_charged
        self.provider_metadata = dict(provider_metadata or {})
        self.session = dict(session or {})
        default_category, default_stage = _gateway_failure_contract(code)
        self.failure_category = failure_category or default_category
        self.failure_stage = failure_stage or default_stage
        self.exception_class = exception_class
        self.http_status = http_status


class GatewaySDKSessionTransport:
    """SDK-1.x discovery/cursor parity plus a command native-spend ledger."""

    def __init__(self, *, sdk: Any) -> None:
        required_callables = ("runner_selector", "call_runner")
        required_types = (
            "LiveRunnerCallResult",
            "LiveRunnerInstance",
            "LiveRunnerSession",
        )
        missing = [
            name
            for name in (*required_callables, *required_types)
            if not callable(getattr(sdk, name, None))
        ]
        if missing:
            raise CapabilityProviderError(
                "sdk_public_api_incomplete: " + ", ".join(sorted(missing))
            )
        self.sdk = sdk
        _install_gateway_payment_boundary_wrapper(sdk)

    @classmethod
    def from_installed_sdk(cls) -> "GatewaySDKSessionTransport":
        try:
            return cls(sdk=load_gateway_sdk())
        except GatewaySDKConfigurationError as exc:  # pragma: no cover - environment dependent
            raise CapabilityProviderError(exc.code) from exc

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
            raise GatewaySDKExecutionError(
                "no_compatible_runner",
                summary=f"gateway_sdk capability {entry.id} has no runner application",
            )
        application_payload = _gateway_application_payload(
            invocation=invocation,
            entry=entry,
            application=application,
        )
        timeout = _gateway_timeout(
            invocation.options,
            text_completion=invocation.task == TEXT_COMPLETION_TASK,
        )
        command_budget = invocation.options.get("budget")
        if not isinstance(command_budget, Mapping):
            raise GatewaySDKExecutionError(
                "budget_preflight_failed",
                summary="gateway_sdk execution requires an explicit native budget",
            )
        command_native_budget = _gateway_native_wei_ceiling(
            command_budget.get("max_price_wei")
        )
        ledger = _GatewayCommandAuthorizationLedger(command_native_budget)
        if invocation.task == "transcribe":
            if application != GATEWAY_AUDIO_APPLICATION:
                raise GatewaySDKExecutionError(
                    "no_compatible_runner",
                    summary="gateway transcription capability is not bound to the public audio application",
                )
            return await self._execute_persistent_transcription(
                application=application,
                config=config,
                entry=entry,
                invocation=invocation,
                timeout=timeout,
                ledger=ledger,
            )
        selector_kwargs: Dict[str, Any] = {
            "signer_url": config.signer_url,
            "signer_headers": dict(config.signer_headers),
            "discovery_url": config.discovery_url or None,
            "discovery_headers": dict(config.discovery_headers) or None,
            "app": application,
            "timeout": timeout,
        }
        if config.orchestrators:
            selector_kwargs["orchestrators"] = list(config.orchestrators)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        try:
            cursor = await asyncio.wait_for(
                self.sdk.runner_selector(**selector_kwargs), timeout=timeout
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise GatewaySDKExecutionError(
                "command_timeout",
                summary="gateway SDK command timed out during discovery",
                retryable=True,
                provider_metadata=ledger.evidence(),
            ) from exc
        except Exception as exc:
            no_runner_type = getattr(self.sdk, "NoRunnerAvailableError", ())
            no_runner = (
                isinstance(exc, no_runner_type)
                if isinstance(no_runner_type, type)
                else False
            )
            raise GatewaySDKExecutionError(
                "no_compatible_runner" if no_runner else "discovery_unavailable",
                summary=(
                    "gateway SDK discovery found no compatible runner"
                    if no_runner
                    else f"gateway SDK discovery failed ({type(exc).__name__})"
                ),
                retryable=True,
                provider_metadata={
                    **ledger.evidence(),
                    "candidate_rejections": _safe_sdk_error_rejections(exc),
                },
            ) from exc

        candidates = tuple(getattr(cursor, "candidates", ()) or ())
        instance_type = self.sdk.LiveRunnerInstance
        if not candidates or any(
            not isinstance(item, instance_type) for item in candidates
        ):
            raise GatewaySDKExecutionError(
                "no_compatible_runner",
                summary="gateway SDK discovery returned no typed runner candidates",
                retryable=True,
                provider_metadata=ledger.evidence(),
            )
        return await self._execute_sdk_candidates(
            candidates=candidates,
            application=application,
            config=config,
            invocation=invocation,
            application_payload=application_payload,
            deadline=deadline,
            ledger=ledger,
        )

    async def _execute_persistent_transcription(
        self,
        *,
        application: str,
        config: GatewaySDKConfig,
        entry: CapabilityManifestEntry,
        invocation: CapabilityInvocation,
        timeout: float,
        ledger: _GatewayCommandAuthorizationLedger,
    ) -> GatewaySDKExecution:
        """Use the SDK's native persistent reservation and app WebSocket."""

        reserve_session = getattr(self.sdk, "reserve_session", None)
        if not callable(reserve_session):
            raise GatewaySDKExecutionError(
                "sdk_public_api_incomplete",
                summary="official SDK persistent session API is unavailable",
            )
        audio_path = invocation.input.get("audio_path")
        if not isinstance(audio_path, str) or not audio_path.strip():
            raise GatewaySDKExecutionError(
                "audio_input_invalid", summary="transcription requires one local audio path"
            )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        try:
            pcm = await asyncio.wait_for(
                asyncio.to_thread(materialize_pcm16_mono_16khz, audio_path),
                timeout=max(0.001, deadline - loop.time()),
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise GatewaySDKExecutionError(
                "command_timeout",
                summary="gateway transcription timed out during audio materialization",
                retryable=True,
                provider_metadata=ledger.evidence(),
                failure_stage="audio_materialization",
            ) from exc
        except GatewayAudioProtocolError as exc:
            raise GatewaySDKExecutionError(
                exc.code,
                summary=exc.summary,
                provider_metadata=ledger.evidence(),
                failure_stage="audio_materialization",
            ) from exc

        reserve_kwargs: dict[str, Any] = {
            "signer_url": config.signer_url,
            "signer_headers": dict(config.signer_headers),
            "discovery_url": config.discovery_url or None,
            "discovery_headers": dict(config.discovery_headers) or None,
            "app": application,
            "timeout": max(0.001, deadline - loop.time()),
        }
        if config.orchestrators:
            reserve_kwargs["orchestrators"] = list(config.orchestrators)
        session = None
        cleanup = {
            "required": True,
            "not_applicable": False,
            "attempted": False,
            "close_call_count": 0,
            "state": "not_reserved",
        }
        token = _GATEWAY_COMMAND_PAYMENT_GUARD.set(ledger)
        try:
            session = await asyncio.wait_for(
                reserve_session(**reserve_kwargs),
                timeout=max(0.001, deadline - loop.time()),
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise GatewaySDKExecutionError(
                "command_timeout",
                summary="gateway transcription timed out during SDK reservation",
                retryable=True,
                may_have_been_charged=ledger.payment_observed,
                provider_metadata=ledger.evidence(),
                failure_stage="sdk_reserve_session",
            ) from exc
        except Exception as exc:
            no_runner_type = getattr(self.sdk, "NoRunnerAvailableError", ())
            no_runner = (
                isinstance(exc, no_runner_type)
                if isinstance(no_runner_type, type)
                else False
            )
            code = (
                "native_budget_exceeded"
                if ledger.budget_exceeded.is_set()
                else "no_compatible_runner"
                if no_runner and not getattr(exc, "rejections", None)
                else "runner_rejected"
            )
            safe = _gateway_safe_public_exception(self.sdk, exc)
            raise GatewaySDKExecutionError(
                code,
                summary=(
                    "the next SDK authorization tick exceeds the command native budget"
                    if code == "native_budget_exceeded"
                    else "gateway SDK found no compatible transcription runner"
                    if code == "no_compatible_runner"
                    else "gateway SDK transcription reservation was rejected"
                ),
                retryable=code != "native_budget_exceeded",
                may_have_been_charged=ledger.payment_observed,
                provider_metadata=ledger.evidence(),
                failure_category=str(safe["failure_category"]),
                failure_stage="sdk_reserve_session",
                exception_class=str(safe["exception_class"]),
                http_status=safe["http_status"],
            ) from exc
        finally:
            _GATEWAY_COMMAND_PAYMENT_GUARD.reset(token)

        if not isinstance(session, self.sdk.LiveRunnerSession):
            raise GatewaySDKExecutionError(
                "malformed_session",
                summary="SDK persistent reservation returned an invalid session",
                may_have_been_charged=ledger.payment_observed,
                provider_metadata=ledger.evidence(),
                failure_stage="sdk_reserve_session",
            )

        selected_runner = getattr(session, "runner", None)
        try:
            price, budget = _gateway_budget_preflight(
                selected_runner,
                invocation=invocation,
                execution_mode="reserved_session",
            )
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise GatewaySDKExecutionError(
                    "command_timeout",
                    summary="gateway transcription command timeout elapsed",
                    may_have_been_charged=ledger.payment_observed,
                    provider_metadata={**ledger.evidence(), "cleanup": cleanup},
                )
            transcript = await asyncio.wait_for(
                stream_transcription_protocol(
                    session,
                    pcm,
                    budget_exceeded=ledger.budget_exceeded,
                ),
                timeout=remaining,
            )
        except asyncio.CancelledError:
            raise
        except TimeoutError as exc:
            raise GatewaySDKExecutionError(
                "command_timeout",
                summary="gateway transcription command timed out",
                retryable=True,
                may_have_been_charged=ledger.payment_observed,
                provider_metadata={**ledger.evidence(), "cleanup": cleanup},
                failure_stage="application_websocket",
                exception_class="TimeoutError",
            ) from exc
        except GatewayAudioProtocolError as exc:
            raise GatewaySDKExecutionError(
                exc.code,
                summary=exc.summary,
                retryable=exc.code == "runner_rejected",
                may_have_been_charged=ledger.payment_observed,
                provider_metadata={**ledger.evidence(), "cleanup": cleanup},
                failure_stage=(
                    "signer_payment_boundary"
                    if exc.code == "native_budget_exceeded"
                    else "application_websocket"
                ),
            ) from exc
        except GatewaySDKExecutionError as exc:
            raise GatewaySDKExecutionError(
                exc.code,
                summary=str(exc),
                retryable=exc.retryable,
                may_have_been_charged=(
                    exc.may_have_been_charged or ledger.payment_observed
                ),
                provider_metadata={
                    **ledger.evidence(),
                    "cleanup": cleanup,
                    **exc.provider_metadata,
                },
                failure_category=exc.failure_category,
                failure_stage=exc.failure_stage,
                exception_class=exc.exception_class,
                http_status=exc.http_status,
            ) from exc
        except Exception as exc:
            safe = _gateway_safe_public_exception(self.sdk, exc)
            raise GatewaySDKExecutionError(
                "runner_rejected",
                summary="gateway transcription application request failed",
                retryable=True,
                may_have_been_charged=ledger.payment_observed,
                provider_metadata={**ledger.evidence(), "cleanup": cleanup},
                failure_category=str(safe["failure_category"]),
                failure_stage="application_websocket",
                exception_class=str(safe["exception_class"]),
                http_status=safe["http_status"],
            ) from exc
        finally:
            cleanup["attempted"] = True
            cleanup["close_call_count"] = 1
            try:
                await asyncio.wait_for(session.aclose(), timeout=5.0)
            except Exception:
                cleanup["state"] = "close_failed"
            else:
                cleanup["state"] = "closed"

        budget = {
            **dict(budget),
            **ledger.evidence(),
            "timeout_seconds": timeout,
            "total_bound_enforcement": "cumulative_signer_ledger_and_timeout",
            "signer_bound_enforcement": "per_tick_exact_integer",
        }
        return GatewaySDKExecution(
            result=_GatewayApplicationResult(data=transcript.to_result()),
            application=application,
            execution_mode="reserved_session",
            runner=selected_runner,
            price=price,
            budget=budget,
            candidate_rejections=(),
            cleanup=cleanup,
            session={"retained": False, "cleanup": cleanup},
            payment_observed=ledger.payment_observed,
            payment_observation_basis=ledger.observation_basis,
            attempt={
                "candidate_iteration": "sdk_native_reserve_session_cursor",
                "candidate_attempt_count": {
                    "status": "unknown",
                    "value": None,
                    "source": "sdk_not_exposed",
                },
                "protocol": {
                    "application": GATEWAY_AUDIO_APPLICATION,
                    "transport": "persistent_websocket",
                    "pcm_bytes": transcript.pcm_bytes,
                    "transcript_frame_count": transcript.frame_count,
                    "final_frame_count": transcript.final_frame_count,
                },
                **ledger.evidence(),
            },
        )

    async def _execute_sdk_candidates(
        self,
        *,
        candidates: Sequence[Any],
        application: str,
        config: GatewaySDKConfig,
        invocation: CapabilityInvocation,
        application_payload: Mapping[str, Any],
        deadline: float,
        ledger: _GatewayCommandAuthorizationLedger,
    ) -> GatewaySDKExecution:
        """Mirror the SDK cursor's discovery-order iteration under one ledger."""

        cleanup = {
            "required": False,
            "not_applicable": True,
            "attempted": False,
            "close_call_count": 0,
            "state": "no_retained_session",
        }
        attempts: list[Mapping[str, Any]] = []
        rejections: list[Mapping[str, Any]] = []
        last_exception: Mapping[str, Any] = {
            "failure_category": "runner_rejected",
            "exception_class": "SDKError",
            "http_status": None,
        }
        last_code = "all_candidates_rejected"
        for ordinal, candidate in enumerate(candidates, start=1):
            execution_mode = (
                _gateway_execution_mode(getattr(candidate, "mode", ""))
                or "sdk_call_runner"
            )
            try:
                price, budget = _gateway_budget_preflight(
                    candidate,
                    invocation=invocation,
                    execution_mode=execution_mode,
                )
            except GatewaySDKExecutionError as exc:
                rejections.append(
                    {
                        "candidate_ordinal": ordinal,
                        "reason": exc.code,
                        "stage": "native_budget_binding",
                    }
                )
                continue
            ledger.configure_candidate(
                price_unit=str(price["unit"]),
                per_unit_ceiling_wei=int(budget["padded_per_unit_wei"]),
            )
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise GatewaySDKExecutionError(
                    "command_timeout",
                    summary="gateway SDK command timeout elapsed",
                    may_have_been_charged=ledger.payment_observed,
                    provider_metadata={
                        **ledger.evidence(),
                        "candidate_attempts": attempts,
                    },
                )
            base_attempt = {
                "candidate_attempt_ordinal": ordinal,
                "price": dict(price),
                "padded_per_unit_wei": budget["padded_per_unit_wei"],
                "command_native_budget_wei": str(ledger.command_budget_wei),
                "sdk_payment_challenge_behavior": "sdk_default",
            }
            token = _GATEWAY_COMMAND_PAYMENT_GUARD.set(ledger)
            try:
                result = await asyncio.wait_for(
                    self.sdk.call_runner(
                        runner=candidate,
                        payload=dict(application_payload),
                        method="POST",
                        signer_url=config.signer_url,
                        signer_headers=dict(config.signer_headers),
                        timeout=remaining,
                    ),
                    timeout=remaining,
                )
                _require_sdk_call_result(self.sdk, result)
            except asyncio.CancelledError:
                raise
            except TimeoutError as exc:
                attempts.append(
                    {
                        **base_attempt,
                        "outcome": "command_timeout",
                        **ledger.evidence(),
                    }
                )
                raise GatewaySDKExecutionError(
                    "command_timeout",
                    summary="gateway SDK command timed out",
                    may_have_been_charged=ledger.payment_observed,
                    provider_metadata={
                        **ledger.evidence(),
                        "candidate_attempts": attempts,
                        "candidate_rejections": rejections,
                        "cleanup": cleanup,
                    },
                    exception_class="TimeoutError",
                ) from exc
            except GatewaySDKExecutionError as exc:
                last_code = exc.code
                last_exception = {
                    "failure_category": exc.failure_category,
                    "exception_class": exc.exception_class or "SDKError",
                    "http_status": exc.http_status,
                }
                attempts.append(
                    {
                        **base_attempt,
                        "outcome": exc.code,
                        **ledger.evidence(),
                    }
                )
                rejections.append(
                    {
                        "candidate_ordinal": ordinal,
                        "reason": exc.code,
                        "stage": exc.failure_stage,
                    }
                )
                continue
            except Exception as exc:
                safe_exception = _gateway_safe_public_exception(self.sdk, exc)
                last_code = _gateway_exception_code(exc)
                last_exception = safe_exception
                attempts.append(
                    {
                        **base_attempt,
                        "outcome": "runner_rejected",
                        "exception_class": safe_exception["exception_class"],
                        "http_status": safe_exception["http_status"],
                        **ledger.evidence(),
                    }
                )
                rejections.append(
                    {
                        "candidate_ordinal": ordinal,
                        "reason": safe_exception["failure_category"],
                        "stage": "sdk_call_runner",
                    }
                )
                continue
            finally:
                _GATEWAY_COMMAND_PAYMENT_GUARD.reset(token)

            attempts.append(
                {
                    **base_attempt,
                    "outcome": "completed",
                    **ledger.evidence(),
                }
            )
            budget = {
                **dict(budget),
                **ledger.evidence(),
                "timeout_seconds": _gateway_timeout(
                    invocation.options,
                    text_completion=invocation.task == TEXT_COMPLETION_TASK,
                ),
                "total_bound_enforcement": "cumulative_signer_ledger_and_timeout",
                "signer_bound_enforcement": "per_tick_exact_integer",
            }
            return GatewaySDKExecution(
                result=result,
                application=application,
                execution_mode=execution_mode,
                runner=candidate,
                price=price,
                budget=budget,
                candidate_rejections=tuple(rejections),
                cleanup=cleanup,
                session={},
                payment_observed=ledger.payment_observed,
                payment_observation_basis=ledger.observation_basis,
                attempt={
                    "candidate_attempts": attempts,
                    "candidate_iteration": "sdk_discovery_order",
                    **ledger.evidence(),
                },
            )

        raise GatewaySDKExecutionError(
            last_code,
            summary="all SDK runner candidates were rejected",
            may_have_been_charged=ledger.payment_observed,
            provider_metadata={
                "application": application,
                "execution_mode": "sdk_call_runner",
                "candidate_attempts": attempts,
                "candidate_rejections": rejections,
                "cleanup": cleanup,
                **ledger.evidence(),
            },
            failure_category=str(last_exception["failure_category"]),
            failure_stage="sdk_call_runner",
            exception_class=str(last_exception["exception_class"]),
            http_status=last_exception["http_status"],
        )


class GatewaySDKProvider:
    """Livepeer-native provider over the SDK-1.x transport boundary."""

    name = GATEWAY_SDK_PROVIDER

    def __init__(
        self,
        config: GatewaySDKConfig,
        *,
        transport: Optional[GatewaySDKSessionTransport] = None,
    ) -> None:
        self.config = config
        self.transport = transport or GatewaySDKSessionTransport.from_installed_sdk()

    @classmethod
    def from_env(
        cls,
        *,
        environ: Optional[Mapping[str, str]] = None,
        transport: Optional[GatewaySDKSessionTransport] = None,
    ) -> "GatewaySDKProvider":
        return cls(GatewaySDKConfig.from_env(environ), transport=transport)

    async def aexecute(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Dict[str, Any]:
        try:
            protected = _protected_option_paths(invocation.options)
            if protected:
                raise CapabilityProviderError(
                    "gateway_sdk invocation options cannot override provider-owned "
                    f"configuration: {', '.join(protected)}"
                )
            execution = await self.transport.execute(
                config=self.config,
                entry=entry,
                invocation=invocation,
            )
            result = normalize_capability_result(
                _gateway_sdk_result_body(execution.result),
                invocation=invocation,
                provider=self.name,
                entry=entry,
                authoritative_provider_boundary=True,
                provider_metadata={
                    "signer_configured": True,
                    "discovery_configured": bool(self.config.discovery_url),
                    "orchestrator_count": len(self.config.orchestrators),
                    "application": execution.application,
                    "execution_mode": execution.execution_mode,
                    "price": dict(execution.price),
                    "budget_preflight": dict(execution.budget),
                    "work": _safe_gateway_work(execution.result),
                    "payment_observed": execution.payment_observed,
                    "payment_evidence_class": (
                        "functional_sdk_payment"
                        if execution.payment_observed
                        else "none"
                    ),
                    "decision_013_verified": False,
                    "provider_lifecycle": {
                        "payment_observed": execution.payment_observed,
                        "payment_observation_basis": (
                            execution.payment_observation_basis
                        ),
                        "sdk_payment_challenge_behavior": "sdk_default",
                        "runner_request_count": {
                            "status": "unknown",
                            "value": None,
                            "source": "sdk_not_exposed",
                        },
                        "payment_challenge_retry_count": {
                            "status": "unknown",
                            "value": None,
                            "source": "sdk_not_exposed",
                        },
                        "max_payment_challenge_retries": {
                            "status": "unknown",
                            "value": None,
                            "source": "sdk_default_not_exposed",
                        },
                        "signer_authorization_attempt_count": {
                            "status": "known",
                            "value": execution.attempt.get(
                                "signer_authorization_attempts", 0
                            ),
                            "source": "command_authorization_ledger",
                        },
                    },
                    "sdk_payment_exchange": "sdk_native",
                    "candidate_rejections": list(execution.candidate_rejections),
                    "cleanup": dict(execution.cleanup),
                    "attempt": dict(execution.attempt),
                },
                session=execution.session,
                secret_values=_gateway_secret_values(self.config),
            )
        except asyncio.CancelledError:
            raise
        except GatewaySDKExecutionError as exc:
            payment_observed = bool(
                exc.provider_metadata.get("payment_observed", False)
            )
            result = _failed_result(
                invocation=invocation,
                provider=self.name,
                entry=entry,
                error=exc,
                provider_metadata={
                    "signer_configured": True,
                    "discovery_configured": bool(self.config.discovery_url),
                    "orchestrator_count": len(self.config.orchestrators),
                    "payment_observed": payment_observed,
                    "completed_operation_count": 0,
                    "failure_category": exc.failure_category,
                    "failure_stage": exc.failure_stage,
                    "exception_class": exc.exception_class,
                    "http_status": exc.http_status,
                    "provider_lifecycle": {
                        "payment_observed": payment_observed,
                        "payment_observation_basis": (
                            "enforcing_signer_boundary.authorization_attempt"
                            if payment_observed
                            else "none"
                        ),
                        "sdk_payment_challenge_behavior": "sdk_default",
                        "runner_request_count": {
                            "status": "unknown",
                            "value": None,
                            "source": "sdk_not_exposed",
                        },
                        "payment_challenge_retry_count": {
                            "status": "unknown",
                            "value": None,
                            "source": "sdk_not_exposed",
                        },
                        "max_payment_challenge_retries": {
                            "status": "unknown",
                            "value": None,
                            "source": "sdk_default_not_exposed",
                        },
                        "signer_authorization_attempt_count": {
                            "status": "known",
                            "value": exc.provider_metadata.get(
                                "signer_authorization_attempts", 0
                            ),
                            "source": "command_authorization_ledger",
                        },
                    },
                    **exc.provider_metadata,
                },
                session=exc.session,
                secret_values=_gateway_secret_values(self.config),
            )
            result["data"].update(
                {
                    "code": exc.code,
                    "retryable": exc.retryable,
                    "may_have_been_charged": exc.may_have_been_charged,
                    "payment_observed": payment_observed,
                    "completed_operation_count": 0,
                    "failure_category": exc.failure_category,
                    "failure_stage": exc.failure_stage,
                    "exception_class": exc.exception_class,
                    "http_status": exc.http_status,
                }
            )
            return result
        except Exception as exc:
            return _failed_result(
                invocation=invocation,
                provider=self.name,
                entry=entry,
                error=exc,
                provider_metadata={
                    "signer_configured": True,
                    "discovery_configured": bool(self.config.discovery_url),
                    "orchestrator_count": len(self.config.orchestrators),
                },
                secret_values=_gateway_secret_values(self.config),
            )
        return result

    def execute(
        self,
        invocation: CapabilityInvocation,
        entry: CapabilityManifestEntry,
    ) -> Dict[str, Any]:
        return _run_sync(self.aexecute(invocation, entry))


class CapabilityAdapter:
    """One task-level adapter backed by the shared provider interface."""

    task = ""
    operation = ""

    def __init__(
        self,
        *,
        registry: CapabilityRegistry,
        providers: Mapping[str, CapabilityProvider],
    ) -> None:
        self.registry = registry
        self.providers = dict(providers)

    async def acall(
        self,
        input: Optional[Mapping[str, Any]] = None,
        *,
        provider: str = ENDPOINT_PROVIDER,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
        transport: Optional[str] = None,
        options: Optional[Mapping[str, Any]] = None,
        session: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        provider_impl = self.providers.get(provider)
        if provider_impl is None:
            raise CapabilityProviderError(f"provider {provider!r} is not configured")
        entry = self.registry.require(
            task=self.task,
            provider=provider,
            capability=capability,
            offering=offering,
            transport=transport,
        )
        invocation = CapabilityInvocation(
            task=self.task,
            operation=self.operation,
            capability=entry.capability,
            offering=entry.offering,
            input=dict(input or {}),
            options=dict(options or {}),
            session=dict(session or {}),
        )
        return await provider_impl.aexecute(invocation, entry)

    def call(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        return _run_sync(self.acall(*args, **kwargs))


class TranscriptionCapabilityAdapter(CapabilityAdapter):
    task = "transcribe"
    operation = "transcribe"


class StreamTranscriptionCapabilityAdapter(CapabilityAdapter):
    task = "stream-transcribe"
    operation = "stream_transcription"


class VisionCapabilityAdapter(CapabilityAdapter):
    task = "vision"
    operation = "analyze_image"

    async def acall(
        self,
        input: Optional[Mapping[str, Any]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        payload = dict(input or {})
        provider = str(kwargs.get("provider") or ENDPOINT_PROVIDER)
        if payload.get("capture_descriptor") is not None:
            if provider != ENDPOINT_PROVIDER:
                raise CapabilityProviderError(
                    "capture descriptors must be materialized locally; paid providers "
                    "accept only one image and never a video payload"
                )
            return await super().acall(payload, **kwargs)
        image_fields = [
            name
            for name in ("image_path", "image_url", "image")
            if payload.get(name) not in (None, "")
        ]
        plural = payload.get("images") or payload.get("image_paths")
        if plural:
            raise CapabilityProviderError(
                "image understanding accepts exactly one image per operation"
            )
        if len(image_fields) != 1:
            raise CapabilityProviderError(
                "image understanding requires exactly one image input "
                "(image_path, image_url, or image)"
            )
        image_value = payload[image_fields[0]]
        if isinstance(image_value, (list, tuple, set)):
            raise CapabilityProviderError(
                "image understanding accepts exactly one image per operation"
            )
        return await super().acall(payload, **kwargs)


class DetectionCapabilityAdapter(CapabilityAdapter):
    task = "detect"
    operation = "detect_objects"


class ChatRankingCapabilityAdapter(CapabilityAdapter):
    task = "chat"
    operation = "rank_moments"

    async def acall(
        self,
        input: Optional[Mapping[str, Any]] = None,
        *,
        provider: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        if provider is None:
            raise CapabilityProviderError(
                "chat ranking requires an explicit provider; no fallback is allowed"
            )
        return await super().acall(input, provider=provider, **kwargs)


class TextCompletionCapabilityAdapter(CapabilityAdapter):
    """Strict one-operation direct canary shared by recorded and SDK providers."""

    task = TEXT_COMPLETION_TASK
    operation = TEXT_COMPLETION_OPERATION

    async def acall(
        self,
        input: Optional[Mapping[str, Any]] = None,
        *,
        provider: Optional[str] = None,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
        transport: Optional[str] = None,
        options: Optional[Mapping[str, Any]] = None,
        session: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if provider is None:
            raise CapabilityProviderError(
                "text completion requires an explicit provider; no fallback is allowed"
            )
        provider_impl = self.providers.get(provider)
        if provider_impl is None:
            raise CapabilityProviderError(f"provider {provider!r} is not configured")
        entry = self.registry.require(
            task=self.task,
            provider=provider,
            capability=capability,
            offering=offering,
            transport=transport,
        )
        try:
            inputs = TextCompletionInputs.validate(
                dict(input or {}), options=options, session=session
            )
            application = ""
            if provider == GATEWAY_SDK_PROVIDER:
                application = TextCompletionApplicationContract.from_entry(
                    entry
                ).application
            invocation = CapabilityInvocation(
                task=self.task,
                operation=self.operation,
                capability=entry.capability,
                offering=entry.offering,
                input={
                    "prompt": inputs.prompt,
                    "max_tokens": inputs.max_tokens,
                    "temperature": inputs.temperature,
                    "stream": False,
                    "operation_count": 1,
                },
                options=dict(options or {}),
                session={},
            )
        except TextCompletionProfileError as exc:
            return _text_completion_profile_failure(
                provider=provider,
                entry=entry,
                error=exc,
            )
        result = await provider_impl.aexecute(invocation, entry)
        if result.get("status") != "completed":
            return result
        try:
            normalized = normalize_text_completion_response(
                result.get("data", {}),
                inputs=inputs,
                application=application or entry.runner_app or entry.offering,
            )
        except TextCompletionProfileError as exc:
            return _text_completion_profile_failure(
                provider=provider,
                entry=entry,
                error=exc,
                base_result=result,
            )
        metadata = dict(result.get("provider_metadata") or {})
        metadata.update(
            {
                "task_identity": TEXT_COMPLETION_TASK,
                "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
                "reserved_block_discriminator": (
                    TEXT_COMPLETION_BLOCK_DISCRIMINATOR
                ),
                "request_bounds": inputs.request_bounds(),
                "response_sha256": normalized.response_sha256,
                "response_content_type": normalized.content_type,
                "operation_count": 1,
                "provider_fallback": False,
            }
        )
        return {
            **result,
            "data": dict(normalized.data),
            "usage": dict(normalized.usage),
            "provider_metadata": metadata,
        }


class SessionCapabilityAdapter(CapabilityAdapter):
    task = "session"
    operation = "run_session"


class LivepeerCapabilityClient:
    """Direct SDK-style surface shared by blocks and future agent verbs."""

    def __init__(
        self,
        *,
        registry: CapabilityRegistry,
        providers: Mapping[str, CapabilityProvider],
    ) -> None:
        kwargs = {"registry": registry, "providers": providers}
        self.transcription = TranscriptionCapabilityAdapter(**kwargs)
        self.streaming = StreamTranscriptionCapabilityAdapter(**kwargs)
        self.vision = VisionCapabilityAdapter(**kwargs)
        self.detection = DetectionCapabilityAdapter(**kwargs)
        self.ranking = ChatRankingCapabilityAdapter(**kwargs)
        self.text_completion = TextCompletionCapabilityAdapter(**kwargs)
        self.sessions = SessionCapabilityAdapter(**kwargs)

    def transcribe(self, input: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self.transcription.call(input, **kwargs)

    def stream_transcription(
        self, input: Mapping[str, Any], **kwargs: Any
    ) -> Dict[str, Any]:
        return self.streaming.call(input, **kwargs)

    def analyze_image(self, input: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self.vision.call(input, **kwargs)

    def detect_objects(self, input: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self.detection.call(input, **kwargs)

    def rank_moments(self, input: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self.ranking.call(input, **kwargs)

    def complete_text(self, input: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self.text_completion.call(input, **kwargs)

    def run_session(self, input: Mapping[str, Any], **kwargs: Any) -> Dict[str, Any]:
        return self.sessions.call(input, **kwargs)


def normalize_capability_result(
    raw: Any,
    *,
    invocation: CapabilityInvocation,
    provider: str,
    entry: CapabilityManifestEntry,
    provider_metadata: Optional[Mapping[str, Any]] = None,
    session: Optional[Mapping[str, Any]] = None,
    secret_values: Sequence[str] = (),
    authoritative_provider_boundary: bool = False,
) -> Dict[str, Any]:
    body = _mapping(raw)
    if isinstance(raw, CapabilityResult):
        body = raw.model_dump(mode="json")
    is_envelope = (
        isinstance(body.get("data"), Mapping)
        and any(
            key in body
            for key in (
                "provider",
                "provider_metadata",
                "usage",
                "events",
                "artifacts",
                "session",
            )
        )
    )
    if is_envelope:
        data = dict(body["data"])
    else:
        data = dict(body)
    events = body.get("events")
    artifacts = body.get("artifacts")
    usage = body.get("usage")
    if not isinstance(usage, Mapping):
        extension = body.get("x_livepeer")
        usage = extension.get("usage") if isinstance(extension, Mapping) else {}
    if not isinstance(usage, Mapping):
        usage = {}
    if "actual_units" in body and "actual_units" not in usage:
        usage = {**dict(usage), "actual_units": body["actual_units"]}
    non_authoritative_claims: dict[str, Any] = {}
    if authoritative_provider_boundary:
        data, data_claims = _partition_provider_claims(data)
        events, event_claims = _partition_provider_claims(
            list(events) if isinstance(events, list) else []
        )
        events = [item for item in events if isinstance(item, Mapping) and item]
        artifacts, artifact_claims = _partition_provider_claims(
            _artifact_list(artifacts)
        )
        artifacts = [
            item for item in artifacts if isinstance(item, Mapping) and item
        ]
        usage, usage_claims = _partition_provider_claims(dict(usage))
        for section, claims in (
            ("data", data_claims),
            ("events", event_claims),
            ("artifacts", artifact_claims),
            ("usage", usage_claims),
        ):
            if claims:
                non_authoritative_claims[section] = claims
        consumed = {
            "actual_units",
            "artifacts",
            "data",
            "events",
            "status",
            "usage",
            "x_livepeer",
        }
        if is_envelope:
            for key, value in body.items():
                if key not in consumed:
                    non_authoritative_claims[key] = value
        raw_status = str(body.get("status") or "completed")
        if raw_status.lower() not in {
            "cancelled",
            "canceled",
            "complete",
            "completed",
            "error",
            "failed",
            "ok",
            "success",
            "succeeded",
        }:
            non_authoritative_claims["status"] = raw_status
        if non_authoritative_claims:
            data["non_authoritative_runner_claims"] = non_authoritative_claims
    raw_metadata = (
        dict(body["provider_metadata"])
        if isinstance(body.get("provider_metadata"), Mapping)
        and not authoritative_provider_boundary
        else {}
    )
    metadata = {
        **raw_metadata,
        "sources": list(entry.sources),
        "transports": list(entry.transports),
        "runner_app": entry.runner_app,
        **dict(provider_metadata or {}),
    }
    session_data = (
        dict(body["session"])
        if isinstance(body.get("session"), Mapping)
        and not authoritative_provider_boundary
        else {}
    )
    session_data.update(dict(session or {}))
    status = str(body.get("status") or "completed")
    if status.lower() in {"ok", "success", "succeeded", "complete"}:
        status = "completed"
    elif authoritative_provider_boundary and status.lower() not in {
        "cancelled",
        "canceled",
        "completed",
        "error",
        "failed",
    }:
        status = "completed"
    result = CapabilityResult(
        capability=invocation.capability,
        offering=invocation.offering,
        provider=provider,
        status=status,
        data=_redact_secrets(data, secret_values=secret_values),
        events=_redact_secrets(
            list(events) if isinstance(events, list) else [],
            secret_values=secret_values,
        ),
        artifacts=_redact_secrets(
            _artifact_list(artifacts),
            secret_values=secret_values,
        ),
        usage=_redact_secrets(dict(usage), secret_values=secret_values),
        provider_metadata=_redact_secrets(
            metadata,
            secret_values=secret_values,
        ),
        session=_redact_secrets(session_data, secret_values=secret_values),
    )
    return result.model_dump(mode="json")


_NON_AUTHORITATIVE_RUNNER_CLAIMS = "non_authoritative_runner_claims"
_PROVIDER_CLAIM_KEYS = {
    "application",
    "budgetpreflight",
    "cleanup",
    "decision013verified",
    "executionmode",
    "paid",
    "paidretrycount",
    "payment",
    "paymentevidenceclass",
    "paymentobserved",
    "price",
    "provider",
    "providerfallback",
    "providerlifecycle",
    "providermetadata",
    "retained",
    "runnerapp",
}
_PROVIDER_CLAIM_PREFIXES = (
    "billing",
    "candidate",
    "charge",
    "fallback",
    "manifest",
    "orchestrator",
    "payment",
    "provider",
    "receipt",
    "retry",
    "session",
    "settlement",
)


def _is_provider_claim(key: Any, value: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
    if normalized == re.sub(
        r"[^a-z0-9]", "", _NON_AUTHORITATIVE_RUNNER_CLAIMS
    ):
        return True
    if normalized in _PROVIDER_CLAIM_KEYS or normalized.startswith(
        _PROVIDER_CLAIM_PREFIXES
    ):
        return True
    if normalized in {"eventtype", "kind", "type"} and isinstance(value, str):
        claim_value = value.lower()
        return any(
            marker in claim_value
            for marker in ("billing", "payment", "receipt", "settlement")
        )
    return False


def _partition_provider_claims(value: Any) -> tuple[Any, Any]:
    """Separate runner control-shaped claims without discarding their payload."""

    if isinstance(value, Mapping):
        if any(
            re.sub(r"[^a-z0-9]", "", str(key).lower())
            in {"eventtype", "kind", "type"}
            and _is_provider_claim(key, item)
            for key, item in value.items()
        ):
            return {}, dict(value)
        if any(_is_provider_claim(key, item) for key, item in value.items()):
            safe: dict[str, Any] = {}
            claims: dict[str, Any] = {}
            for key, item in value.items():
                if _is_provider_claim(key, item):
                    claims[str(key)] = item
                    continue
                safe_item, nested_claims = _partition_provider_claims(item)
                safe[str(key)] = safe_item
                if nested_claims:
                    claims[str(key)] = nested_claims
            return safe, claims
        safe = {}
        claims = {}
        for key, item in value.items():
            safe_item, nested_claims = _partition_provider_claims(item)
            safe[str(key)] = safe_item
            if nested_claims:
                claims[str(key)] = nested_claims
        return safe, claims
    if isinstance(value, list):
        safe_items: list[Any] = []
        claims_by_index: dict[str, Any] = {}
        for index, item in enumerate(value):
            safe_item, nested_claims = _partition_provider_claims(item)
            safe_items.append(safe_item)
            if nested_claims:
                claims_by_index[str(index)] = nested_claims
        return safe_items, claims_by_index
    return value, {}


def _failed_result(
    *,
    invocation: CapabilityInvocation,
    provider: str,
    entry: CapabilityManifestEntry,
    error: Exception,
    provider_metadata: Optional[Mapping[str, Any]] = None,
    session: Optional[Mapping[str, Any]] = None,
    secret_values: Sequence[str] = (),
) -> Dict[str, Any]:
    metadata = {
        "sources": list(entry.sources),
        "transports": list(entry.transports),
        "runner_app": entry.runner_app,
        **dict(provider_metadata or {}),
    }
    return CapabilityResult(
        capability=invocation.capability,
        offering=invocation.offering,
        provider=provider,
        status="failed",
        data={
            "error": _redact_string(str(error), secret_values),
            "error_type": type(error).__name__,
        },
        events=[
            {
                "event_type": "capability.failed",
                "capability": invocation.capability,
                "offering": invocation.offering,
                "provider": provider,
                "error_type": type(error).__name__,
            }
        ],
        artifacts=[],
        usage={},
        provider_metadata=_redact_secrets(metadata, secret_values=secret_values),
        session=_redact_secrets(dict(session or {}), secret_values=secret_values),
    ).model_dump(mode="json")


def _text_completion_profile_failure(
    *,
    provider: str,
    entry: CapabilityManifestEntry,
    error: TextCompletionProfileError,
    base_result: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Return no hostile/raw response material on a profile validation failure."""

    prior = dict(base_result or {})
    prior_metadata = prior.get("provider_metadata")
    metadata = (
        dict(prior_metadata)
        if provider == GATEWAY_SDK_PROVIDER
        and isinstance(prior_metadata, Mapping)
        else {
            "sources": list(entry.sources),
            "transports": list(entry.transports),
            "runner_app": entry.runner_app,
        }
    )
    metadata.update(
        {
            "task_identity": TEXT_COMPLETION_TASK,
            "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
            "provider_fallback": False,
            "response_rejected": bool(base_result),
        }
    )
    may_have_been_charged = bool(base_result) and provider == GATEWAY_SDK_PROVIDER
    return CapabilityResult(
        capability=entry.capability,
        offering=entry.offering,
        provider=provider,
        status="failed",
        data={
            "code": error.code,
            "error": error.summary,
            "retryable": False,
            "may_have_been_charged": may_have_been_charged,
        },
        events=[
            {
                "event_type": "capability.failed",
                "capability": entry.capability,
                "offering": entry.offering,
                "provider": provider,
                "code": error.code,
            }
        ],
        artifacts=[],
        usage={},
        provider_metadata=metadata,
        session=(
            dict(prior["session"])
            if provider == GATEWAY_SDK_PROVIDER
            and isinstance(prior.get("session"), Mapping)
            else {}
        ),
    ).model_dump(mode="json")


def _gateway_application_payload(
    *,
    invocation: CapabilityInvocation,
    entry: CapabilityManifestEntry,
    application: str,
) -> Mapping[str, Any]:
    """Construct an app-native body only for a reviewed typed profile.

    M2 generic invocation behavior remains available for its already accepted
    non-profile regression fixtures.  M3's public task never uses that envelope.
    """

    if invocation.task != TEXT_COMPLETION_TASK:
        return invocation.to_transport_payload()
    try:
        contract = TextCompletionApplicationContract.from_entry(entry)
        if contract.application != application:
            raise TextCompletionProfileError(
                "sdk_application_contract_mismatch",
                "selected application differs from the reviewed request contract",
            )
        inputs = TextCompletionInputs.validate(
            invocation.input,
            options=invocation.options,
            session=invocation.session,
        )
    except TextCompletionProfileError as exc:
        raise GatewaySDKExecutionError(exc.code, summary=exc.summary) from exc
    return inputs.application_payload(application=contract.application)


def _gateway_timeout(
    options: Mapping[str, Any], *, text_completion: bool = False
) -> float:
    if text_completion and "timeout_seconds" not in options:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary="text completion requires an explicit timeout_seconds bound",
        )
    raw = options.get("timeout_seconds", 5.0)
    if isinstance(raw, bool):
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary="timeout_seconds must be positive"
        )
    try:
        timeout = float(raw)
    except (TypeError, ValueError):
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary="timeout_seconds must be positive"
        ) from None
    maximum = 30.0 if text_completion else 3600.0
    if not 0 < timeout <= maximum:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary=f"timeout_seconds must be in (0, {maximum:g}]",
        )
    return timeout




def _gateway_execution_mode(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized == "persistent":
        return "reserved_session"
    if normalized in {"single_shot", "reserved_session"}:
        return normalized
    return ""


def _gateway_budget_preflight(
    candidate: Any,
    *,
    invocation: CapabilityInvocation,
    execution_mode: str,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """Bind an SDK runner's native rate to the command authorization ledger."""

    price_value, currency, unit = _gateway_candidate_price(candidate)
    currency = currency.lower()
    unit = unit.lower()
    if currency != "wei" or unit not in _SDK_PRICE_UNITS:
        raise GatewaySDKExecutionError(
            "native_budget_unenforceable",
            summary="runner price is not an SDK-supported native wei rate",
        )
    budget = invocation.options.get("budget")
    if not isinstance(budget, Mapping):
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary="gateway_sdk execution requires an explicit native budget",
        )
    command_budget = _gateway_native_wei_ceiling(budget.get("max_price_wei"))
    padded_per_unit = int(
        (price_value * Decimal(1012) / Decimal(1000)).to_integral_value(
            rounding=ROUND_CEILING
        )
    )
    if padded_per_unit < 0 or padded_per_unit > _MAX_UINT256:
        raise GatewaySDKExecutionError(
            "native_budget_unenforceable",
            summary="runner native rate cannot be represented as an exact uint256",
        )
    price = {
        "value": _decimal_json(price_value),
        "currency": "wei",
        "unit": unit,
    }
    return price, {
        "passed": True,
        "command_native_budget_wei": str(command_budget),
        "max_price_wei": str(command_budget),
        "authorization_padding": "1012/1000",
        "padded_per_unit_wei": str(padded_per_unit),
        "price_unit": unit,
        "execution_mode": execution_mode,
        "signer_bound_enforcement": "per_tick_exact_integer",
        "total_bound_enforcement": "cumulative_signer_ledger_and_timeout",
        "usd_actual_status": "unknown",
        "usd_actual_source": None,
        "account_allowance_backstop": "dashboard_verified_no_payment_method",
    }


def _gateway_candidate_price(candidate: Any) -> tuple[Decimal, str, str]:
    price_info = getattr(candidate, "price_info", None)
    if price_info is None:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary="runner discovery omitted required price metadata",
        )
    return _gateway_price_info(price_info)


def _gateway_price_info(price_info: Any) -> tuple[Decimal, str, str]:
    """Parse the official SDK price fields without passing through float."""

    currency_raw = getattr(price_info, "currency", None)
    unit_raw = getattr(price_info, "unit", None)
    value_raw = getattr(price_info, "price", None)
    if (
        not isinstance(currency_raw, str)
        or not currency_raw.strip()
        or not isinstance(unit_raw, str)
        or not unit_raw.strip()
    ):
        raise GatewaySDKExecutionError(
            "unsupported_price_unit",
            summary="runner price currency and unit must be explicit public fields",
        )
    if isinstance(value_raw, bool) or not isinstance(value_raw, (str, int, float)):
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary="runner discovery price is not numeric"
        )
    raw = str(value_raw).strip()
    if not raw:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary="runner discovery price is invalid"
        )
    try:
        price_value = Decimal(raw)
    except InvalidOperation:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary="runner discovery price is invalid"
        ) from None
    if not price_value.is_finite() or price_value < 0:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary="runner discovery price is invalid"
        )
    return price_value, currency_raw.strip().lower(), unit_raw.strip().lower()


def _gateway_native_wei_ceiling(value: Any, *, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (str, int)):
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary="budget.max_price_wei must be an exact positive integer",
        )
    raw = str(value)
    pattern = r"(?:0|[1-9][0-9]*)" if allow_zero else r"[1-9][0-9]*"
    if not re.fullmatch(pattern, raw) or len(raw) > _MAX_WEI_DIGITS:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary="budget.max_price_wei must be an exact positive uint256 integer",
        )
    parsed = int(raw)
    if parsed > _MAX_UINT256:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed",
            summary="budget.max_price_wei exceeds uint256",
        )
    return parsed


def _gateway_decimal(value: Any, *, field_name: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary=f"{field_name} is required and numeric"
        )
    try:
        result = Decimal(str(value).strip())
    except InvalidOperation:
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary=f"{field_name} must be numeric"
        ) from None
    if not result.is_finite():
        raise GatewaySDKExecutionError(
            "budget_preflight_failed", summary=f"{field_name} must be finite"
        )
    return result


def _decimal_json(value: Decimal) -> int | str:
    if value == value.to_integral_value():
        return int(value)
    return format(value, "f")


def _require_sdk_call_result(sdk: Any, result: Any) -> None:
    if not isinstance(result, sdk.LiveRunnerCallResult):
        raise GatewaySDKExecutionError(
            "response_invalid",
            summary="gateway SDK call did not return LiveRunnerCallResult",
            may_have_been_charged=True,
        )


def _required_sdk_string(value: Mapping[str, Any], field_name: str) -> str:
    result = value.get(field_name)
    if not isinstance(result, str) or not result.strip():
        raise GatewaySDKExecutionError(
            "response_invalid",
            summary=f"gateway SDK reservation response omitted {field_name}",
            may_have_been_charged=True,
        )
    return result.strip()




def _safe_sdk_error_rejections(error: BaseException) -> list[Mapping[str, Any]]:
    rejections = getattr(error, "rejections", None)
    if not isinstance(rejections, list):
        return []
    safe = []
    for ordinal, rejection in enumerate(rejections, start=1):
        safe.append(
            {
                "candidate_ordinal": ordinal,
                "error_type": type(rejection).__name__,
                "code": "candidate_rejected",
            }
        )
    return safe


def _gateway_failure_contract(code: str) -> tuple[str, str]:
    """Map provider codes to a closed, non-upstream diagnostic vocabulary."""

    if code == "command_timeout":
        return "command_timeout", "command_timeout"
    if code == "payment_challenge_failed":
        return "payment_challenge_failed", "single_shot_call_runner"
    if code == "runner_rejected":
        return "runner_rejected", "single_shot_call_runner"
    if code in {"budget_preflight_failed", "unsupported_price_unit"}:
        return "budget_preflight_failed", "native_budget_preflight"
    if code in {
        "discovery_unavailable",
        "no_compatible_runner",
        "candidate_projection_incomplete",
        "ambiguous_candidate_identity",
        "mixed_candidate_price_contract",
    }:
        return "discovery_failed", "execution_rediscovery"
    if code in {"response_invalid", "normalization_failed"}:
        return "response_invalid", "single_shot_result_validation"
    return "runner_rejected", "single_shot_call_runner"


def _gateway_safe_public_exception(sdk: Any, error: BaseException) -> Mapping[str, Any]:
    """Read only public exception class/status fields; never message/body/URL."""

    public_http_type = getattr(sdk, "LivepeerHTTPError", None)
    current: BaseException | None = error
    seen: set[int] = set()
    saw_timeout = False
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        saw_timeout = saw_timeout or isinstance(current, TimeoutError)
        if isinstance(public_http_type, type) and isinstance(current, public_http_type):
            raw_status = getattr(current, "status_code", None)
            status = (
                raw_status
                if type(raw_status) is int and 100 <= raw_status <= 599
                else None
            )
            return {
                "failure_category": "runner_http_rejected",
                "exception_class": "LivepeerHTTPError",
                "http_status": status,
            }
        cause = current.__cause__ or current.__context__
        current = cause if isinstance(cause, BaseException) else None
    if saw_timeout:
        return {
            "failure_category": "command_timeout",
            "exception_class": "TimeoutError",
            "http_status": None,
        }
    return {
        "failure_category": "runner_rejected",
        "exception_class": "SDKError",
        "http_status": None,
    }


def _gateway_exception_code(error: BaseException) -> str:
    current: BaseException | None = error
    seen: set[int] = set()
    names: list[str] = []
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        names.append(type(current).__name__.lower())
        cause = current.__cause__ or current.__context__
        current = cause if isinstance(cause, BaseException) else None
    if any("norunner" in name for name in names):
        return "no_compatible_runner"
    if any("timeout" in name for name in names):
        return "command_timeout"
    if any("payment" in name or "signer" in name for name in names):
        return "payment_challenge_failed"
    if any("http" in name for name in names):
        return "runner_rejected"
    return "runner_rejected"


def _gateway_sdk_result_body(result: Any) -> Mapping[str, Any]:
    data = getattr(result, "data", None)
    if not isinstance(data, Mapping):
        raise GatewaySDKExecutionError(
            "normalization_failed",
            summary="LiveRunnerCallResult.data is not a JSON object",
            may_have_been_charged=True,
        )
    content = getattr(result, "content", None)
    content_type = str(getattr(result, "content_type", "") or "")
    if content is None:
        body = dict(data)
        if content_type and "content_type" not in body:
            body["content_type"] = content_type
        return body
    if not isinstance(content, bytes):
        raise GatewaySDKExecutionError(
            "normalization_failed",
            summary="LiveRunnerCallResult.content is not bytes",
            may_have_been_charged=True,
        )
    return {
        "content_base64": base64.b64encode(content).decode("ascii"),
        "content_type": content_type or "application/octet-stream",
        "content_bytes": len(content),
        "content_sha256": hashlib.sha256(content).hexdigest(),
    }


def _safe_gateway_work(result: Any) -> Mapping[str, Any]:
    data = getattr(result, "data", None)
    if not isinstance(data, Mapping):
        return {"observed": False}
    usage = data.get("usage")
    if not isinstance(usage, Mapping):
        return {"observed": False}
    allowed = {
        "actual_units",
        "audio_seconds",
        "completion_tokens",
        "duration_seconds",
        "image_count",
        "prompt_tokens",
        "total_tokens",
        "work_units",
    }
    work = {
        str(key): value
        for key, value in usage.items()
        if str(key) in allowed and isinstance(value, (int, float, str))
        and not isinstance(value, bool)
    }
    return {"observed": bool(work), **work}


def _gateway_secret_values(config: GatewaySDKConfig) -> tuple[str, ...]:
    values: list[str] = [
        config.signer_url,
        config.discovery_url,
        *config.orchestrators,
    ]
    for value in (*config.signer_headers.values(), *config.discovery_headers.values()):
        if not isinstance(value, str) or not value:
            continue
        values.append(value)
        scheme, separator, credential = value.partition(" ")
        if separator and scheme.lower() == "bearer" and credential:
            values.append(credential)
    return tuple(values)


def _protected_option_paths(
    value: Any,
    *,
    prefix: str = "options",
) -> list[str]:
    paths: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = _normalized_secret_key(key)
            path = f"{prefix}.{key}"
            if normalized in _PROTECTED_INVOCATION_OPTIONS:
                paths.append(path)
                continue
            paths.extend(_protected_option_paths(item, prefix=path))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            paths.extend(_protected_option_paths(item, prefix=f"{prefix}[{index}]"))
    return sorted(paths)


def _normalized_secret_key(key: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(key).strip().lower()).strip("_")


def _is_sensitive_key(key: Any) -> bool:
    normalized = _normalized_secret_key(key)
    return (
        normalized in _SENSITIVE_FIELD_NAMES
        or normalized == "livepeer_payment"
        or normalized.endswith("_api_key")
        or normalized.endswith("_authorization")
        or normalized.endswith("_password")
        or normalized.endswith("_payment_envelope")
        or normalized.endswith("_secret")
        or (
            normalized.endswith("_token")
            and normalized not in {"token_count", "input_token", "output_token"}
        )
    )


def _redact_string(value: str, secret_values: Sequence[str]) -> str:
    redacted = value
    for secret in sorted(
        {str(item) for item in secret_values if str(item)},
        key=len,
        reverse=True,
    ):
        redacted = redacted.replace(secret, "[REDACTED]")
    redacted = _BEARER_PATTERN.sub("Bearer [REDACTED]", redacted)
    redacted = _INLINE_SECRET_PATTERN.sub(
        lambda match: f"{match.group(1)}{match.group(2)}[REDACTED]",
        redacted,
    )
    return redacted


def _redact_secrets(
    value: Any,
    *,
    secret_values: Sequence[str] = (),
) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): (
                "[REDACTED]"
                if _is_sensitive_key(key)
                else _redact_secrets(item, secret_values=secret_values)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _redact_secrets(item, secret_values=secret_values)
            for item in value
        ]
    if isinstance(value, str):
        return _redact_string(value, secret_values)
    return value


def _mapping(value: Any) -> Dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    json_method = getattr(value, "json", None)
    if callable(json_method):
        candidate = json_method()
        if isinstance(candidate, Mapping):
            return dict(candidate)
    return {"result": value}


def _artifact_list(value: Any) -> list[Dict[str, Any]]:
    if isinstance(value, list):
        return [dict(item) for item in value if isinstance(item, Mapping)]
    if isinstance(value, Mapping):
        return [
            {"name": str(name), **(dict(item) if isinstance(item, Mapping) else {"value": item})}
            for name, item in value.items()
        ]
    return []


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _run_sync(awaitable: Awaitable[Dict[str, Any]]) -> Dict[str, Any]:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    if inspect.iscoroutine(awaitable):
        awaitable.close()
    raise CapabilityProviderError(
        "synchronous capability call used inside an active event loop; use acall/aexecute"
    )


__all__ = [
    "ENDPOINT_PROVIDER",
    "GATEWAY_SDK_PROVIDER",
    "RUNNER_PROVIDER",
    "GATEWAY_SIGNER_URL_ENV",
    "GATEWAY_SIGNER_URL_COMPAT_ENV",
    "GATEWAY_SIGNER_HEADERS_ENV",
    "GATEWAY_TOKEN_ENV",
    "GATEWAY_DISCOVERY_URL_ENV",
    "GATEWAY_DISCOVERY_HEADERS_ENV",
    "GATEWAY_ORCHESTRATORS_ENV",
    "CapabilityProviderError",
    "CapabilityInvocation",
    "HandlerEndpointTransport",
    "ExistingClientEndpointTransport",
    "EndpointProvider",
    "RunnerProvider",
    "GatewaySDKConfig",
    "GatewaySDKExecution",
    "GatewaySDKExecutionError",
    "GatewaySDKSessionTransport",
    "GatewaySDKProvider",
    "CapabilityAdapter",
    "TranscriptionCapabilityAdapter",
    "StreamTranscriptionCapabilityAdapter",
    "VisionCapabilityAdapter",
    "DetectionCapabilityAdapter",
    "ChatRankingCapabilityAdapter",
    "SessionCapabilityAdapter",
    "LivepeerCapabilityClient",
    "normalize_capability_result",
]
