"""Shared Livepeer runtime injected into stock Roboflow executions."""

from __future__ import annotations

import asyncio
import contextvars
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import inspect
import math
import os
import re
import tempfile
import threading
import time
import weakref
import wave
from typing import Any, AsyncIterator, Callable, Literal, Mapping, Protocol, Sequence
from urllib.parse import urlsplit, urlunsplit

from .finite_workflow import FiniteWorkflowError, unknown_run_cost
from .agent_step import paid_call_key, paid_call_memo_get, paid_call_memo_put
from .extensions import merge_workflows_plugins_environ
from .capabilities import ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER
from .capabilities.audio_transcription import (
    AudioTranscriptionApplicationClient,
    AudioTranscriptionDriver,
    GATEWAY_AUDIO_APPLICATION,
)
from .capabilities.audio_promotions import (
    AUDIO_TTS_CAPABILITY,
    TextToSpeechDriver,
)
from .capabilities.bundles import (
    CapabilityApplicationBinding,
    CapabilityBundle,
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    InterfaceProfileDeclaration,
    capability_bundle_index,
    capability_bundles,
    gateway_adapter_application_bindings,
    gateway_json_driver_ids,
)
from .capabilities.adapters import (
    GatewaySDKConfig,
)
from .capabilities.gateway_sdk import (
    GATEWAY_TOKEN_ENV,
    GatewaySDKConfigurationError,
    gateway_configuration_fields_present,
    load_gateway_sdk,
)
from .capabilities.image_analysis import (
    IMAGE_ANALYSIS_TASK,
    ImageAnalysisApplicationClient,
    ImageAnalysisDriver,
)
from .capabilities.image_promotions import (
    IMAGE_TEXT_TO_IMAGE_APPLICATION,
    TextToImageDriver,
)
from .capabilities.loc_tts import EndpointKokoroTTSApplicationClient
from .endpoint_paid_json import (
    EndpointPaidJSONApplicationClient,
    UnconfiguredEndpointPaidJSONClient,
)
from .capabilities.gateway_call import (
    GenericGatewayCallDriver,
)
from .capabilities.gateway_http_adapters import (
    BufferedHTTPAdapter,
    GatewayHTTPAdapterError,
    HTTPStreamAdapter,
    MultipartHTTPAdapter,
    gateway_http_sdk_support,
)
from .capabilities.gateway_session_adapters import (
    GatewaySessionAdapterError,
    GatewaySessionConfig,
    ReservedWebSocketAdapter,
    TrickleSessionAdapter,
    TrickleSessionDescriptor,
)
from .capabilities.registry import GATEWAY_CONNECTION_TYPES
from .capabilities.streaming import (
    CapabilityStream,
    StreamingCapabilityDriver,
    close_capability_stream_once,
)
from .capabilities.text_completion import (
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionApplicationContract,
    TextCompletionInputs,
    TextCompletionProfileError,
    normalize_text_completion_response,
)

try:
    from roboflow_livepeer_blocks.client import (
        DEFAULT_CAPABILITY as ENDPOINT_AUDIO_CAPABILITY,
        DEFAULT_OFFERING as ENDPOINT_AUDIO_OFFERING,
        DEFAULT_RESPONSE_FORMAT as ENDPOINT_AUDIO_RESPONSE_FORMAT,
        LivepeerOpenClearinghouseClient,
    )
    from roboflow_livepeer_blocks.config import (
        DEFAULT_OPEN_CLEARINGHOUSE_URL,
        OPEN_CLEARINGHOUSE_API_KEY_ENV,
        OPEN_CLEARINGHOUSE_URL_ENV,
    )
    from roboflow_livepeer_blocks.loc_jobs import execute_paid_job
except ModuleNotFoundError:  # pragma: no cover - minimal package import path
    ENDPOINT_AUDIO_CAPABILITY = "openai:audio-transcriptions"
    ENDPOINT_AUDIO_OFFERING = "whisper-large-v3"
    ENDPOINT_AUDIO_RESPONSE_FORMAT = "json"
    DEFAULT_OPEN_CLEARINGHOUSE_URL = "https://loc.cloudspe.com"
    OPEN_CLEARINGHOUSE_API_KEY_ENV = "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
    OPEN_CLEARINGHOUSE_URL_ENV = "LIVEPEER_OPEN_CLEARINGHOUSE_URL"
    LivepeerOpenClearinghouseClient = None  # type: ignore[assignment]
    execute_paid_job = None  # type: ignore[assignment]


@dataclass
class CancellationState:
    """Minimal cancellation primitive shared by runtime calls."""

    def __post_init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(slots=True, eq=False, weakref_slot=True)
class RunLimits:
    deadline: float
    cancellation: CancellationState
    max_price_wei: int | None = None
    allow_unpriced_gateway_spend: bool = False
    authorized_wei: int = 0
    unpriced_authorization_count: int = 0

    def __post_init__(self) -> None:
        _RUN_LIMIT_LOCKS[self] = threading.Lock()

    def current_deadline(self) -> float:
        deadline = _ACTIVE_OPERATION_DEADLINES.get().get(id(self))
        if deadline is not None:
            return deadline
        return self.deadline

    def remaining_seconds(self) -> float:
        return max(0.0, self.current_deadline() - time.monotonic())

    def raise_if_inactive(self) -> None:
        if self.cancellation.cancelled:
            raise FiniteWorkflowError(
                "livepeer_runtime_cancelled", "Livepeer runtime execution was cancelled"
            )
        if self.remaining_seconds() <= 0:
            raise FiniteWorkflowError(
                "livepeer_runtime_timeout", "Livepeer runtime deadline expired"
            )

    def authorize(self, amount_wei: int) -> int:
        if type(amount_wei) is not int or amount_wei <= 0:
            raise FiniteWorkflowError(
                "native_authorization_invalid",
                "gateway authorization amount must be a positive integer",
            )
        with _RUN_LIMIT_LOCKS[self]:
            next_total = self.authorized_wei + amount_wei
            if self.max_price_wei is not None and next_total > self.max_price_wei:
                raise FiniteWorkflowError(
                    "native_budget_exceeded",
                    "the next gateway authorization exceeds --max-price-wei",
                )
            self.authorized_wei = next_total
            operation_spend = _ACTIVE_OPERATION_SPEND.get().get(id(self))
            if operation_spend is not None:
                operation_spend.authorized_wei += amount_wei
            return self.authorized_wei

    def authorize_unpriced(self) -> int:
        """Record one explicitly accepted Gateway attempt with no known price."""

        if not self.allow_unpriced_gateway_spend:
            raise FiniteWorkflowError(
                "native_authorization_invalid",
                "gateway payment attempt has no positive integer price; rerun with "
                "--allow-unpriced-gateway-spend to opt in",
            )
        with _RUN_LIMIT_LOCKS[self]:
            self.unpriced_authorization_count += 1
            operation_spend = _ACTIVE_OPERATION_SPEND.get().get(id(self))
            if operation_spend is not None:
                operation_spend.unpriced_authorization_count += 1
            return self.unpriced_authorization_count

    def authorization_snapshot(self) -> tuple[int, int]:
        with _RUN_LIMIT_LOCKS[self]:
            return self.authorized_wei, self.unpriced_authorization_count


_RUN_LIMIT_LOCKS: weakref.WeakKeyDictionary[RunLimits, threading.Lock] = (
    weakref.WeakKeyDictionary()
)
_ACTIVE_OPERATION_DEADLINES: contextvars.ContextVar[Mapping[int, float]] = (
    contextvars.ContextVar("livepeer_operation_deadlines", default={})
)


class _OperationSpend:
    def __init__(self) -> None:
        self.authorized_wei = 0
        self.unpriced_authorization_count = 0


_ACTIVE_OPERATION_SPEND: contextvars.ContextVar[Mapping[int, _OperationSpend]] = (
    contextvars.ContextVar("livepeer_operation_spend", default={})
)


@dataclass(frozen=True)
class PreparedTextCompletionCall:
    inputs: TextCompletionInputs


@dataclass(frozen=True)
class RuntimeDriverBinding:
    capability_id: str
    driver_id: str
    providers: tuple[str, ...]
    executability: Mapping[str, Mapping[str, Any]]

    def catalog_metadata(self) -> dict[str, Any]:
        return {
            "capability_id": self.capability_id,
            "driver_id": self.driver_id,
            "providers": list(self.providers),
            "executability": {
                provider: dict(status)
                for provider, status in self.executability.items()
            },
        }


@dataclass(frozen=True)
class GatewaySDKSpendControls:
    sdk: Any | None
    available: bool
    missing_capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class StreamingCapabilityProfileStatus:
    capability: str
    profile_id: str
    application: str
    connection_type: str
    provider: str
    driver_id: str = ""
    profile_available: bool = False
    connector_available: bool = False
    spend_controls_available: bool = True
    executable: bool = False
    reason: str = ""
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "profile_id": self.profile_id,
            "application": self.application,
            "connection_type": self.connection_type,
            "provider": self.provider,
            "driver_id": self.driver_id,
            "profile_available": self.profile_available,
            "connector_available": self.connector_available,
            "spend_controls_available": self.spend_controls_available,
            "executable": self.executable,
            "reason": self.reason,
            "metadata": dict(self.metadata),
        }


_GATEWAY_SPEND_CONTROL_SURFACES = ("call_runner", "reserve_session", "start_scope")
_GATEWAY_SPEND_CONTROL_PARAMETERS = ("max_price", "payment_authorizer")
_GATEWAY_SPEND_CONTROLS_MESSAGE = (
    "requested --max-price-wei requires installed livepeer_gateway call_runner, "
    "reserve_session, and start_scope max_price/payment_authorizer spend controls"
)
class TextCompletionApplicationClient(Protocol):
    application: str
    request_model: str

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]: ...


class CapabilityDriver(Protocol):
    driver_id: str

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> Any: ...

    async def invoke(self, application: Any, prepared: Any) -> Mapping[str, Any]: ...

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]: ...


class OpenAITextCompletionDriver:
    """OpenAI-compatible one-shot text completion driver."""

    driver_id = "text.completion.openai-chat@v1"

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedTextCompletionCall:
        timeout_seconds = max(0.001, min(30.0, deadline - time.monotonic()))
        try:
            validated = TextCompletionInputs.validate(
                {
                    "prompt": inputs.get("prompt"),
                    "max_tokens": inputs.get("max_tokens", 1),
                    "temperature": inputs.get("temperature", 0.0),
                    "stream": False,
                    "operation_count": 1,
                },
                options={"timeout_seconds": timeout_seconds},
            )
        except TextCompletionProfileError as exc:
            raise FiniteWorkflowError(exc.code, exc.summary) from exc
        return PreparedTextCompletionCall(inputs=validated)

    async def invoke(
        self,
        application: TextCompletionApplicationClient,
        prepared: PreparedTextCompletionCall,
    ) -> Mapping[str, Any]:
        payload = prepared.inputs.application_payload(
            application=application.application,
            model=application.request_model,
        )
        raw = await application.complete_chat(
            payload,
            timeout_seconds=max(0.001, prepared.inputs.timeout_seconds),
        )
        return {
            "raw": dict(raw),
            "inputs": prepared.inputs,
            "application": application.application,
        }

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        try:
            normalized = normalize_text_completion_response(
                result["raw"],
                inputs=result["inputs"],
                application=str(result["application"]),
            )
        except TextCompletionProfileError as exc:
            raise FiniteWorkflowError(exc.code, exc.summary) from exc
        inputs = result["inputs"]
        return {
            "status": "completed",
            "data": dict(normalized.data),
            "usage": dict(normalized.usage),
            "events": [],
            "provider_metadata": {
                "task_identity": TEXT_COMPLETION_TASK,
                "driver_id": self.driver_id,
                "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
                "request_bounds": inputs.request_bounds(),
                "response_sha256": normalized.response_sha256,
                "response_content_type": normalized.content_type,
                "operation_count": 1,
                "provider_fallback": False,
            },
        }

def runtime_driver_binding(
    capability_id: str,
    *,
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
) -> RuntimeDriverBinding | None:
    """Return the runtime binding descriptor for an installed capability."""

    binding = runtime_driver_bindings(
        extra_bundles=extra_bundles,
        environ=environ,
    ).get(str(capability_id or ""))
    if binding is None:
        return None
    return binding


def runtime_driver_bindings(
    *,
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
) -> Mapping[str, RuntimeDriverBinding]:
    return {
        bundle.capability_id: _binding_with_gateway_executability(
            _runtime_binding_from_bundle(bundle)
        )
        for bundle in capability_bundles(extra_bundles, environ=environ)
    }


def _runtime_binding_from_bundle(bundle: CapabilityBundle) -> RuntimeDriverBinding:
    default_executability = {
        provider: {
            "executable": True,
            "reason": "provider_binding_available",
        }
        for provider in bundle.providers
    }
    return RuntimeDriverBinding(
        capability_id=bundle.capability_id,
        driver_id=bundle.driver_id,
        providers=tuple(bundle.providers),
        executability=dict(bundle.executability or default_executability),
    )


def resolve_streaming_capability_profile(
    *,
    capability: str,
    profile_id: str = "",
    application: str = "",
    provider: str = GATEWAY_SDK_PROVIDER,
    requested_max_price_wei: int | None = None,
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
    sdk: Any | None = None,
) -> StreamingCapabilityProfileStatus:
    """Resolve one persistent capability profile without media/provider I/O."""

    selected_provider = str(provider or "").strip()
    selected_capability = str(capability or "").strip()
    selected_profile = str(profile_id or "").strip()
    selected_app = str(application or "").strip()
    if selected_provider not in {ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER}:
        return StreamingCapabilityProfileStatus(
            capability=selected_capability,
            profile_id=selected_profile,
            application=selected_app,
            connection_type="",
            provider=selected_provider,
            reason="provider must be endpoint or gateway_sdk",
        )
    bundles = capability_bundle_index(
        extra_bundles,
        environ=merge_workflows_plugins_environ(environ),
    )
    bundle = bundles.get(selected_capability)
    if bundle is None:
        return StreamingCapabilityProfileStatus(
            capability=selected_capability,
            profile_id=selected_profile,
            application=selected_app,
            connection_type="",
            provider=selected_provider,
            reason="reviewed profile/driver unavailable",
        )
    if selected_provider not in bundle.providers:
        return StreamingCapabilityProfileStatus(
            capability=selected_capability,
            profile_id=selected_profile,
            application=selected_app,
            connection_type="",
            provider=selected_provider,
            driver_id=bundle.driver_id,
            reason="selected provider is not declared for this capability",
        )
    profile = _select_streaming_profile(
        bundle,
        profile_id=selected_profile,
        application=selected_app,
    )
    if profile is None:
        return StreamingCapabilityProfileStatus(
            capability=selected_capability,
            profile_id=selected_profile,
            application=selected_app,
            connection_type="",
            provider=selected_provider,
            driver_id=bundle.driver_id,
            reason="reviewed profile/driver unavailable",
        )
    connection_type = str(profile.connection_type or "buffered_http").strip()
    provider_status = dict(
        bundle.executability.get(
            selected_provider,
            {"executable": True, "reason": "provider_binding_available"},
        )
    )
    provider_executable = provider_status.get("executable") is not False
    controls = (
        detect_gateway_sdk_spend_controls(sdk)
        if selected_provider == GATEWAY_SDK_PROVIDER
        else GatewaySDKSpendControls(sdk=None, available=True)
    )
    adapter_declared = (
        bundle.application_client_binding == GATEWAY_ADAPTER_APPLICATION_CLIENT
        and bundle.driver_factory is not None
    )
    if connection_type == "persistent_websocket":
        connector_available = (
            selected_provider in {ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER}
            and adapter_declared
        )
    elif connection_type == "trickle_session":
        loaded_sdk = controls.sdk
        connector_available = (
            selected_provider == GATEWAY_SDK_PROVIDER
            and adapter_declared
            and loaded_sdk is not None
            and callable(getattr(loaded_sdk, "reserve_session", None))
            and callable(getattr(loaded_sdk, "TricklePublisher", None))
        )
    else:
        connector_available = False
    reserve_controls = _gateway_surface_has_spend_controls(
        getattr(controls.sdk, "reserve_session", None)
    )
    spend_controls_available = (
        selected_provider != GATEWAY_SDK_PROVIDER
        or requested_max_price_wei is None
        or reserve_controls
    )
    supported_stream_connection = connection_type in {
        "persistent_websocket",
        "trickle_session",
    }
    reason = f"reviewed {connection_type} profile is executable"
    if not supported_stream_connection:
        reason = "selected connection is not an executable audio stream family"
    elif not connector_available:
        reason = "application protocol connector is unavailable"
    elif not spend_controls_available:
        reason = "requested spend controls are unavailable"
    elif not provider_executable:
        reason = str(provider_status.get("reason") or "provider binding unavailable")
    executable = (
        supported_stream_connection
        and connector_available
        and spend_controls_available
        and provider_executable
    )
    return StreamingCapabilityProfileStatus(
        capability=selected_capability,
        profile_id=profile.api_profile_id,
        application=profile.app,
        connection_type=connection_type,
        provider=selected_provider,
        driver_id=bundle.driver_id,
        profile_available=True,
        connector_available=connector_available,
        spend_controls_available=spend_controls_available,
        executable=executable,
        reason=reason,
        metadata={
            "offering_id": profile.offering_id,
            "application_client_binding": bundle.application_client_binding,
            "provider_executability": provider_status,
            "spend_control_missing_capabilities": list(
                controls.missing_capabilities
            ),
        },
    )


def create_streaming_capability_driver(
    *,
    capability: str,
    profile_id: str = "",
    application: str = "",
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
) -> Any:
    """Instantiate the driver selected by a resolved streaming capability profile."""

    selected_capability = str(capability or "").strip()
    bundle = capability_bundle_index(
        extra_bundles,
        environ=merge_workflows_plugins_environ(environ),
    ).get(selected_capability)
    if bundle is None:
        raise FiniteWorkflowError(
            "capability_bundle_missing",
            "Livepeer runtime block has no loaded capability bundle. "
            "Install or enable the plugin capability hook.",
        )
    profile = _select_streaming_profile(
        bundle,
        profile_id=str(profile_id or "").strip(),
        application=str(application or "").strip(),
    )
    if profile is None:
        raise FiniteWorkflowError(
            "capability_profile_missing",
            "selected streaming capability profile is not installed",
        )
    return bundle.create_driver(profile)


def _select_streaming_profile(
    bundle: CapabilityBundle,
    *,
    profile_id: str,
    application: str,
) -> InterfaceProfileDeclaration | None:
    selected_profile = str(profile_id or "").strip()
    selected_app = str(application or "").strip()
    profiles = tuple(bundle.profiles)
    if selected_profile or selected_app:
        for profile in profiles:
            if selected_profile and profile.api_profile_id != selected_profile:
                continue
            if selected_app and profile.app != selected_app:
                continue
            return profile
        return None
    try:
        return bundle.default_profile()
    except ValueError:
        return None


def detect_gateway_sdk_spend_controls(sdk: Any | None = None) -> GatewaySDKSpendControls:
    """Feature-detect Gateway SDK caller spend controls without version pinning."""

    try:
        loaded_sdk = sdk if sdk is not None else load_gateway_sdk()
    except GatewaySDKConfigurationError as exc:
        return GatewaySDKSpendControls(
            sdk=None,
            available=False,
            missing_capabilities=(exc.code,),
        )
    missing: list[str] = []
    for surface in _GATEWAY_SPEND_CONTROL_SURFACES:
        callable_surface = getattr(loaded_sdk, surface, None)
        if not callable(callable_surface):
            missing.append(f"{surface} callable")
            continue
        try:
            parameters = inspect.signature(callable_surface).parameters
        except (TypeError, ValueError):
            missing.append(
                f"{surface}({', '.join(_GATEWAY_SPEND_CONTROL_PARAMETERS)})"
            )
            continue
        absent = [
            name
            for name in _GATEWAY_SPEND_CONTROL_PARAMETERS
            if name not in parameters
        ]
        if absent:
            missing.append(f"{surface}({', '.join(absent)})")
    runner_selector = getattr(loaded_sdk, "runner_selector", None)
    if not callable(runner_selector):
        missing.append("runner_selector callable")
    return GatewaySDKSpendControls(
        sdk=loaded_sdk,
        available=not missing,
        missing_capabilities=tuple(missing),
    )


def _binding_with_gateway_executability(
    binding: RuntimeDriverBinding,
) -> RuntimeDriverBinding:
    if GATEWAY_SDK_PROVIDER not in binding.providers:
        return binding
    controls = detect_gateway_sdk_spend_controls()
    status = _gateway_sdk_executability(binding, controls)
    executability = dict(binding.executability)
    executability[GATEWAY_SDK_PROVIDER] = status
    return RuntimeDriverBinding(
        capability_id=binding.capability_id,
        driver_id=binding.driver_id,
        providers=binding.providers,
        executability=executability,
    )


def _gateway_sdk_executability(
    binding: RuntimeDriverBinding,
    controls: GatewaySDKSpendControls,
) -> Mapping[str, Any]:
    del controls
    existing = binding.executability.get(GATEWAY_SDK_PROVIDER)
    if isinstance(existing, Mapping) and existing.get("executable") is False:
        return dict(existing)
    return {
        "executable": True,
        "reason": "provider_binding_available",
    }


class _GatewayPaymentAuthorizer:
    def __init__(self, limits: RunLimits) -> None:
        self._limits = limits
        self.refusal_error: FiniteWorkflowError | None = None

    async def __call__(self, attempt: Any) -> bool:
        self.refusal_error = None
        amount_wei = getattr(attempt, "max_price_wei", None)
        if type(amount_wei) is int and amount_wei == 0:
            return True
        if type(amount_wei) is not int:
            try:
                self._limits.authorize_unpriced()
            except FiniteWorkflowError as exc:
                self.refusal_error = exc
                return False
            return True
        try:
            self._limits.authorize(amount_wei)
        except FiniteWorkflowError as exc:
            self.refusal_error = exc
            return False
        return True


def _gateway_payment_authorizer(limits: RunLimits) -> Callable[[Any], Any]:
    return _GatewayPaymentAuthorizer(limits)


def _forward_gateway_price_ceiling(limits: RunLimits) -> bool:
    """Whether the SDK may require every selected runner to publish a price."""

    return (
        limits.max_price_wei is not None
        and not limits.allow_unpriced_gateway_spend
    )


def _require_spend_controls_for_ceiling(
    limits: RunLimits,
    controls: GatewaySDKSpendControls,
) -> None:
    if limits.max_price_wei is not None and not controls.available:
        raise FiniteWorkflowError(
            "sdk_spend_controls_unavailable",
            _GATEWAY_SPEND_CONTROLS_MESSAGE,
        )


def _require_gateway_surfaces_for_ceiling(
    limits: RunLimits,
    sdk: Any,
    *surface_names: str,
) -> None:
    """Fail a capped call only when its selected SDK surfaces lack controls."""

    if limits.max_price_wei is None:
        return
    missing = [
        name
        for name in surface_names
        if not _gateway_surface_has_spend_controls(getattr(sdk, name, None))
    ]
    if missing:
        raise FiniteWorkflowError(
            "sdk_spend_controls_unavailable",
            "requested --max-price-wei requires selected gateway_sdk surface(s) "
            f"{', '.join(missing)} to accept max_price/payment_authorizer",
        )


async def _close_retained_gateway_sessions(
    sessions: list[Any],
    closed_session_ids: set[int],
) -> None:
    first_error: Exception | None = None
    for session in tuple(sessions):
        session_id = id(session)
        if session_id in closed_session_ids:
            continue
        closed_session_ids.add(session_id)
        closer = getattr(session, "aclose", None)
        if not callable(closer):
            continue
        try:
            result = closer()
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            if first_error is None:
                first_error = exc
    sessions.clear()
    if first_error is not None:
        raise first_error


class _UnconfiguredEndpointTextClient:
    application = "endpoint/openai-compatible"
    request_model = application

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del payload, timeout_seconds
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            "endpoint text completion requires an injected application client",
        )


class _UnconfiguredEndpointTTSClient:
    application = "endpoint/kokoro-tts"

    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        del app, payload, content_type, timeout_seconds
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            f"endpoint text-to-speech requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}",
        )


class _UnconfiguredEndpointAudioTranscriptionClient:
    application = "endpoint/realtime-transcription"

    async def transcribe_pcm(
        self,
        pcm: bytes,
        *,
        timeout_seconds: float,
        chunk_size_seconds: float = 10.0,
        capability: str = ENDPOINT_AUDIO_CAPABILITY,
        offering: str = ENDPOINT_AUDIO_OFFERING,
        response_format: str = ENDPOINT_AUDIO_RESPONSE_FORMAT,
        max_total_units: int | None = None,
        max_total_units_per_chunk: int | None = None,
    ) -> Mapping[str, Any]:
        del (
            pcm,
            timeout_seconds,
            chunk_size_seconds,
            capability,
            offering,
            response_format,
            max_total_units,
            max_total_units_per_chunk,
        )
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            "endpoint audio transcription requires an injected application client",
        )


class _UnconfiguredEndpointImageAnalysisClient:
    application = "endpoint/image-analysis"

    async def analyze_image(
        self,
        *,
        image_path: str,
        meeting_context_prompt: str = "",
        tasks: tuple[str, ...] = ("<CAPTION>",),
        timeout_seconds: float,
        capability: str = "",
        offering: str = "",
        max_total_units: int | None = None,
    ) -> Mapping[str, Any]:
        del (
            image_path,
            meeting_context_prompt,
            tasks,
            timeout_seconds,
            capability,
            offering,
            max_total_units,
        )
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            "endpoint image analysis requires an injected application client",
        )


class EndpointTextCompletionApplicationClient:
    """Open Clearinghouse endpoint application client for chat completions."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        http_client: Any = None,
        application: str = "endpoint/openai-chat-completions",
        capability: str = "openai:chat-completions",
        offering: str = "qwen",
    ) -> None:
        if not str(api_key or "").strip():
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"endpoint requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}",
            )
        if execute_paid_job is None:
            raise FiniteWorkflowError(
                "provider_incompatible",
                "endpoint text completion requires the Open Clearinghouse client",
            )
        self.api_key = str(api_key)
        self.base_url = str(base_url or DEFAULT_OPEN_CLEARINGHOUSE_URL).rstrip("/")
        self.application = str(application or offering)
        self.request_model = self.application
        self.capability = str(capability)
        self.offering = str(offering)
        self._client = http_client if http_client is not None else _httpx_client()
        self._owns_client = http_client is None

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        def broker_call(broker_url: str, broker_headers: dict[str, str]) -> Any:
            return self._client.post(
                f"{broker_url.rstrip('/')}/v1/cap",
                headers=broker_headers,
                json=dict(payload),
                timeout=timeout_seconds,
            )

        paid = await asyncio.to_thread(
            execute_paid_job,
            http_client=self._client,
            base_url=self.base_url,
            api_key=self.api_key,
            capability=self.capability,
            offering=self.offering,
            estimated_units=1,
            max_total_units=1,
            broker_call=broker_call,
            timeout_seconds=timeout_seconds,
        )
        body = paid.body
        if isinstance(body, Mapping) and isinstance(body.get("data"), Mapping):
            body = body["data"]
        if not isinstance(body, Mapping):
            raise FiniteWorkflowError(
                "provider_malformed_result",
                "endpoint text completion returned a non-object response",
            )
        return dict(body)

    async def aclose(self) -> None:
        if self._owns_client:
            closer = getattr(self._client, "close", None)
            if callable(closer):
                closer()


class EndpointAudioTranscriptionApplicationClient:
    """Adapter from the endpoint audio client to the realtime driver contract."""

    application = "endpoint/audio-transcription"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        client: Any = None,
    ) -> None:
        if not str(api_key or "").strip():
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"endpoint requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}",
            )
        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            if LivepeerOpenClearinghouseClient is None:
                raise FiniteWorkflowError(
                    "provider_incompatible",
                    "endpoint audio transcription requires the Open Clearinghouse client",
                )
            self._client = LivepeerOpenClearinghouseClient(
                api_key=str(api_key),
                base_url=str(base_url or DEFAULT_OPEN_CLEARINGHOUSE_URL),
            )
            self._owns_client = True

    async def transcribe_pcm(
        self,
        pcm: bytes,
        *,
        timeout_seconds: float,
        chunk_size_seconds: float = 10.0,
        capability: str = ENDPOINT_AUDIO_CAPABILITY,
        offering: str = ENDPOINT_AUDIO_OFFERING,
        response_format: str = ENDPOINT_AUDIO_RESPONSE_FORMAT,
        max_total_units: int | None = None,
        max_total_units_per_chunk: int | None = None,
    ) -> Mapping[str, Any]:
        with tempfile.NamedTemporaryFile(
            prefix="livepeer-runtime-audio-",
            suffix=".wav",
        ) as audio_file:
            with wave.open(audio_file.name, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(16_000)
                wav_file.writeframes(pcm)
            result = await asyncio.to_thread(
                self._client.transcribe_audio_file,
                audio_file.name,
                chunk_size_seconds=chunk_size_seconds,
                capability=capability,
                offering=offering,
                response_format=response_format,
                max_total_units=max_total_units,
                max_total_units_per_chunk=max_total_units_per_chunk,
                timeout_seconds=timeout_seconds,
            )
        if not isinstance(result, Mapping):
            raise FiniteWorkflowError(
                "provider_malformed_result",
                "endpoint audio transcription returned a non-object response",
            )
        return dict(result)

    async def aclose(self) -> None:
        if self._owns_client:
            closer = getattr(self._client, "close", None)
            if callable(closer):
                closer()


class EndpointImageAnalysisApplicationClient:
    """Open Clearinghouse endpoint application client for image analysis."""

    application = "endpoint/image-analysis"

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        client: Any = None,
        modules_provider: Any = None,
    ) -> None:
        if not str(api_key or "").strip():
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"endpoint requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}",
            )
        self._api_key = str(api_key)
        self._base_url = str(base_url or DEFAULT_OPEN_CLEARINGHOUSE_URL)
        self._client = client
        self._modules_provider = modules_provider
        self._owns_client = client is None

    async def analyze_image(
        self,
        *,
        image_path: str,
        meeting_context_prompt: str = "",
        tasks: tuple[str, ...] = ("<CAPTION>",),
        timeout_seconds: float,
        capability: str = "",
        offering: str = "",
        max_total_units: int | None = None,
    ) -> Mapping[str, Any]:
        client = self._client
        if client is None:
            try:
                from roboflow_livepeer_blocks.florence_client import (
                    LivepeerImageUnderstandingClient,
                )
            except ModuleNotFoundError as exc:  # pragma: no cover - minimal package path
                raise FiniteWorkflowError(
                    "provider_incompatible",
                    "endpoint image analysis requires the image-understanding client",
                ) from exc
            modules_provider = self._modules_provider
            if modules_provider is None:
                modules_provider = create_endpoint_modules_provider(
                    environ={
                        OPEN_CLEARINGHOUSE_API_KEY_ENV: self._api_key,
                        OPEN_CLEARINGHOUSE_URL_ENV: self._base_url,
                    }
                )
            selected = modules_provider.choose_image_understanding(
                capability=capability or None,
                offering=offering or None,
            )
            client = LivepeerImageUnderstandingClient(
                livepeer_api_key=self._api_key,
                livepeer_base_url=self._base_url,
                capability=selected.capability,
                offering=selected.offering,
                use_livepeer_gateway=True,
                max_total_units=max_total_units or 1,
                timeout_seconds=timeout_seconds,
                modules_provider=modules_provider,
            )
            self._client = client
        result = await asyncio.to_thread(
            client.analyze_image,
            image_path=image_path,
            meeting_context_prompt=meeting_context_prompt,
            tasks=tasks,
            timeout_seconds=timeout_seconds,
            max_total_units=max_total_units,
        )
        if not isinstance(result, Mapping):
            raise FiniteWorkflowError(
                "provider_malformed_result",
                "endpoint image analysis returned a non-object response",
            )
        return dict(result)

    async def aclose(self) -> None:
        if self._owns_client:
            closer = getattr(self._client, "close", None)
            if callable(closer):
                closer()


class _GatewaySDKTextClient:
    def __init__(
        self,
        *,
        limits: RunLimits,
        environ: Mapping[str, str] | None = None,
        sdk: Any | None = None,
        spend_controls: GatewaySDKSpendControls | None = None,
        payment_authorizer: Callable[[Any], Any] | None = None,
    ) -> None:
        self._environ = dict(os.environ if environ is None else environ)
        from .capabilities import build_capability_registry

        self._limits = limits
        self._spend_controls = (
            spend_controls
            if spend_controls is not None
            else detect_gateway_sdk_spend_controls(sdk)
        )
        self._sdk = self._spend_controls.sdk if sdk is None else sdk
        self._payment_authorizer = payment_authorizer or _gateway_payment_authorizer(limits)
        registry = build_capability_registry(
            environ=self._environ,
            endpoint_configured=False,
            gateway_configured=True,
        )
        matches = registry.search(
            task=TEXT_COMPLETION_TASK,
            provider=GATEWAY_SDK_PROVIDER,
            capability=TEXT_COMPLETION_TASK,
            offering="vllm-qwen3-coder-30b-sdk-canary",
        )
        if len(matches) != 1:
            raise FiniteWorkflowError(
                "provider_incompatible", "no gateway_sdk text profile exists"
            )
        self._entry = matches[0]
        contract = TextCompletionApplicationContract.from_entry(self._entry)
        self.application = contract.application
        self.request_model = contract.request_model
        self._request_path = contract.request_path

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        _require_gateway_surfaces_for_ceiling(
            self._limits, self._sdk, "runner_selector", "call_runner"
        )
        if self._sdk is None:
            raise FiniteWorkflowError(
                "sdk_unavailable",
                "gateway_sdk execution requires installed livepeer_gateway",
            )
        config = self._gateway_config()
        try:
            return await _gateway_call_runner_json(
                sdk=self._sdk,
                config=config,
                application=self.application,
                payload=payload,
                timeout_seconds=timeout_seconds,
                limits=self._limits,
                payment_authorizer=self._payment_authorizer,
                request_path=self._request_path,
            )
        except Exception as exc:
            raise _map_gateway_sdk_runtime_error(
                self._sdk,
                exc,
                application=self.application,
                payment_authorizer=self._payment_authorizer,
            ) from exc

    def _gateway_config(self) -> GatewaySDKConfig:
        try:
            return GatewaySDKConfig.from_env(self._environ, sdk=self._sdk)
        except Exception as exc:
            code = getattr(exc, "code", None)
            raise FiniteWorkflowError(
                str(code or "provider_credentials_missing"),
                "gateway_sdk configuration is invalid or incomplete",
            ) from exc


class _GatewaySDKUnavailableAudioTranscriptionClient:
    application = GATEWAY_AUDIO_APPLICATION

    def __init__(
        self,
        *,
        limits: RunLimits | None = None,
        environ: Mapping[str, str] | None = None,
        sdk: Any | None = None,
        spend_controls: GatewaySDKSpendControls | None = None,
        payment_authorizer: Callable[[Any], Any] | None = None,
        application: str | None = None,
    ) -> None:
        # The reserved application must be the one whose protocol the driver
        # speaks; both come from the same selected interface profile.
        if application and str(application).strip():
            self.application = str(application).strip()
        self._limits = limits
        self._environ = dict(os.environ if environ is None else environ)
        self._spend_controls = (
            spend_controls
            if spend_controls is not None
            else detect_gateway_sdk_spend_controls(sdk)
        )
        self._sdk = self._spend_controls.sdk if sdk is None else sdk
        self._payment_authorizer = (
            payment_authorizer
            or _gateway_payment_authorizer(
                limits
                if limits is not None
                else RunLimits(
                    deadline=time.monotonic(),
                    cancellation=CancellationState(),
                )
            )
        )
        self._sessions: list[Any] = []
        self._closed_session_ids: set[int] = set()
        self._close_count = 0

    async def reserve_session(self, *, timeout_seconds: float) -> Any:
        if self._close_count:
            raise FiniteWorkflowError(
                "sdk_persistent_session_closed",
                "gateway_sdk persistent session client is already closed",
            )
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        limits = self._require_limits()
        _require_gateway_surfaces_for_ceiling(limits, self._sdk, "reserve_session")
        try:
            config = GatewaySDKConfig.from_env(self._environ, sdk=self._sdk)
            reservation_kwargs: dict[str, Any] = {
                "signer_url": config.signer_url,
                "signer_headers": dict(config.signer_headers),
                "discovery_url": config.discovery_url or None,
                "discovery_headers": dict(config.discovery_headers) or None,
                "orchestrators": (
                    list(config.orchestrators) if config.orchestrators else None
                ),
                "app": self.application,
                "timeout": timeout_seconds,
            }
            if self._spend_controls.available:
                reservation_kwargs["payment_authorizer"] = self._payment_authorizer
                if _forward_gateway_price_ceiling(limits):
                    reservation_kwargs["max_price"] = limits.max_price_wei
            session = await asyncio.wait_for(
                self._sdk.reserve_session(**reservation_kwargs),
                timeout=timeout_seconds,
            )
        except Exception as exc:
            await self.aclose()
            raise _map_gateway_sdk_runtime_error(
                self._sdk,
                exc,
                application=self.application,
                payment_authorizer=self._payment_authorizer,
            ) from exc
        self._sessions.append(session)
        return session

    def _require_limits(self) -> RunLimits:
        if self._limits is None:
            raise FiniteWorkflowError(
                "native_budget_missing",
                "gateway authorization requires shared run limits",
            )
        return self._limits

    async def aclose(self) -> None:
        if self._close_count:
            return
        self._close_count += 1
        await _close_retained_gateway_sessions(
            self._sessions,
            self._closed_session_ids,
        )


class _GatewaySDKGatewayCallClient:
    """Dynamic single-shot Gateway SDK JSON application client."""

    application = "gateway_sdk/generic-single-shot-json"

    def __init__(
        self,
        *,
        limits: RunLimits,
        environ: Mapping[str, str] | None = None,
        sdk: Any | None = None,
        spend_controls: GatewaySDKSpendControls | None = None,
        payment_authorizer: Callable[[Any], Any] | None = None,
    ) -> None:
        self._limits = limits
        self._environ = dict(os.environ if environ is None else environ)
        self._spend_controls = (
            spend_controls
            if spend_controls is not None
            else detect_gateway_sdk_spend_controls(sdk)
        )
        self._sdk = self._spend_controls.sdk if sdk is None else sdk
        self._payment_authorizer = payment_authorizer or _gateway_payment_authorizer(limits)

    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        timeout_seconds: float,
        request_path: str = "",
    ) -> Mapping[str, Any]:
        if str(content_type).lower() != "application/json":
            raise FiniteWorkflowError(
                "gateway_content_type_unsupported",
                "generic gateway call only supports application/json request payloads",
            )
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        _require_gateway_surfaces_for_ceiling(
            self._limits, self._sdk, "runner_selector", "call_runner"
        )
        if self._sdk is None:
            raise FiniteWorkflowError(
                "sdk_unavailable",
                "gateway_sdk execution requires installed livepeer_gateway",
            )
        try:
            config = self._gateway_config()
            return await _gateway_call_runner_response(
                sdk=self._sdk,
                config=config,
                application=app,
                payload=payload,
                request_path=request_path,
                timeout_seconds=timeout_seconds,
                limits=self._limits,
                payment_authorizer=self._payment_authorizer,
            )
        except Exception as exc:
            raise _map_gateway_sdk_runtime_error(
                self._sdk,
                exc,
                application=app,
                payment_authorizer=self._payment_authorizer,
            ) from exc

    def _gateway_config(self) -> GatewaySDKConfig:
        try:
            return GatewaySDKConfig.from_env(self._environ, sdk=self._sdk)
        except Exception as exc:
            code = getattr(exc, "code", None)
            raise FiniteWorkflowError(
                str(code or "provider_credentials_missing"),
                "gateway_sdk configuration is invalid or incomplete",
            ) from exc


async def _gateway_call_runner_json(
    *,
    sdk: Any,
    config: GatewaySDKConfig,
    application: str,
    payload: Mapping[str, Any],
    timeout_seconds: float,
    limits: RunLimits,
    payment_authorizer: Callable[[Any], Any],
    request_path: str = "",
) -> Mapping[str, Any]:
    return await _gateway_call_runner(
        sdk=sdk,
        config=config,
        application=application,
        payload=payload,
        request_path=request_path,
        timeout_seconds=timeout_seconds,
        limits=limits,
        payment_authorizer=payment_authorizer,
        decode_result=_gateway_result_body,
    )


async def _gateway_call_runner_response(
    *,
    sdk: Any,
    config: GatewaySDKConfig,
    application: str,
    payload: Mapping[str, Any],
    timeout_seconds: float,
    limits: RunLimits,
    payment_authorizer: Callable[[Any], Any],
    request_path: str = "",
) -> Mapping[str, Any]:
    return await _gateway_call_runner(
        sdk=sdk,
        config=config,
        application=application,
        payload=payload,
        request_path=request_path,
        timeout_seconds=timeout_seconds,
        limits=limits,
        payment_authorizer=payment_authorizer,
        decode_result=_gateway_result_payload,
    )


async def _gateway_call_runner(
    *,
    sdk: Any,
    config: GatewaySDKConfig,
    application: str,
    payload: Mapping[str, Any],
    timeout_seconds: float,
    limits: RunLimits,
    payment_authorizer: Callable[[Any], Any],
    decode_result: Callable[[Any], Mapping[str, Any]],
    request_path: str = "",
    call_runner: Callable[..., Any] | None = None,
) -> Mapping[str, Any]:
    limits.raise_if_inactive()
    selector_kwargs: dict[str, Any] = {
        "signer_url": config.signer_url,
        "signer_headers": dict(config.signer_headers),
        "discovery_url": config.discovery_url or None,
        "discovery_headers": dict(config.discovery_headers) or None,
        "app": application,
        "timeout": timeout_seconds,
    }
    if config.orchestrators:
        selector_kwargs["orchestrators"] = list(config.orchestrators)
    if _callable_accepts_explicit_parameters(
        getattr(sdk, "runner_selector", None),
        *_GATEWAY_SPEND_CONTROL_PARAMETERS,
    ):
        selector_kwargs["payment_authorizer"] = payment_authorizer
        if _forward_gateway_price_ceiling(limits):
            selector_kwargs["max_price"] = limits.max_price_wei
    cursor = await asyncio.wait_for(
        sdk.runner_selector(**selector_kwargs),
        timeout=timeout_seconds,
    )
    candidates = tuple(getattr(cursor, "candidates", ()) or ())
    if not candidates:
        raise FiniteWorkflowError(
            "no_compatible_runner",
            "gateway SDK discovery found no compatible runner",
        )
    last_error: Exception | None = None
    for candidate in candidates:
        remaining = max(0.001, min(timeout_seconds, limits.remaining_seconds()))
        try:
            call_kwargs: dict[str, Any] = {
                "runner": candidate,
                "payload": dict(payload),
                "method": "POST",
                "signer_url": config.signer_url,
                "signer_headers": dict(config.signer_headers),
                "timeout": remaining,
            }
            if request_path:
                if not _callable_accepts_explicit_parameters(
                    getattr(sdk, "call_runner", None),
                    "runner_url",
                ):
                    raise FiniteWorkflowError(
                        "sdk_request_path_unsupported",
                        "gateway_sdk call_runner must accept runner_url to target request_path",
                    )
                call_kwargs["runner_url"] = _runner_url_with_request_path(
                    candidate,
                    request_path,
                )
            if _callable_accepts_explicit_parameters(
                getattr(sdk, "call_runner", None),
                *_GATEWAY_SPEND_CONTROL_PARAMETERS,
            ):
                call_kwargs["payment_authorizer"] = payment_authorizer
                if _forward_gateway_price_ceiling(limits):
                    call_kwargs["max_price"] = limits.max_price_wei
            selected_call_runner = call_runner or sdk.call_runner
            result = await asyncio.wait_for(
                selected_call_runner(**call_kwargs),
                timeout=remaining,
            )
            return decode_result(result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            mapped = _map_gateway_sdk_runtime_error(
                sdk,
                exc,
                application=application,
                payment_authorizer=payment_authorizer,
            )
            if isinstance(mapped, FiniteWorkflowError) and mapped.code in {
                "gateway_payment_not_authorized",
                "native_authorization_invalid",
                "native_budget_exceeded",
                "native_budget_missing",
            }:
                raise mapped from exc
            last_error = mapped
            continue
    if last_error is not None:
        raise last_error
    raise FiniteWorkflowError(
        "no_compatible_runner",
        "gateway SDK discovery found no compatible runner",
    )


def _runner_url_with_request_path(candidate: Any, request_path: str) -> str:
    runner_url = str(getattr(candidate, "url", "") or "").strip()
    parsed = urlsplit(runner_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise FiniteWorkflowError(
            "provider_malformed_result",
            "gateway SDK candidate did not expose an HTTP runner URL",
        )
    if parsed.query or parsed.fragment:
        raise FiniteWorkflowError(
            "provider_malformed_result",
            "gateway SDK candidate runner URL must not include query or fragment",
        )
    base_path = parsed.path.rstrip("/")
    path = f"{base_path}{request_path}" if base_path else request_path
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _gateway_result_body(result: Any) -> Mapping[str, Any]:
    data = getattr(result, "data", None)
    if isinstance(data, Mapping):
        return dict(data)
    if isinstance(result, Mapping):
        return dict(result)
    raise FiniteWorkflowError(
        "provider_malformed_result",
        "gateway SDK returned a non-object response",
    )


def _gateway_result_payload(result: Any) -> Mapping[str, Any]:
    data = getattr(result, "data", None)
    content = getattr(result, "content", None)
    content_type = str(getattr(result, "content_type", "") or "")
    if isinstance(content, (bytes, str)):
        return {
            "data": None,
            "content": content,
            "content_type": content_type,
        }
    if isinstance(data, Mapping):
        return {
            "data": dict(data),
            "content": None,
            "content_type": content_type or "application/json",
        }
    if isinstance(result, Mapping):
        if "data" in result or "content" in result or "content_type" in result:
            result_data = result.get("data")
            result_content = result.get("content")
            return {
                "data": (
                    None
                    if isinstance(result_content, (bytes, str))
                    else dict(result_data)
                    if isinstance(result_data, Mapping)
                    else None
                ),
                "content": result_content,
                "content_type": str(result.get("content_type") or ""),
            }
        return {
            "data": dict(result),
            "content": None,
            "content_type": "application/json",
        }
    raise FiniteWorkflowError(
        "provider_malformed_result",
        "gateway SDK returned a malformed response",
    )


def _map_gateway_sdk_runtime_error(
    sdk: Any,
    error: BaseException,
    *,
    application: str = "",
    payment_authorizer: Callable[[Any], Any] | None = None,
) -> Exception:
    if isinstance(error, FiniteWorkflowError):
        return error
    no_runner_error = getattr(sdk, "NoRunnerAvailableError", None)
    if (
        isinstance(no_runner_error, type)
        and _exception_chain_contains(error, no_runner_error)
    ) or "norunneravailableerror" in _exception_chain_type_names(error):
        app = str(application or "requested Gateway application")
        return FiniteWorkflowError(
            "gateway_no_runner_available",
            f"Gateway application {app!r} is advertised but has no live runner right now",
        )
    price_error = getattr(sdk, "PriceCeilingExceeded", None)
    payment_error = getattr(sdk, "PaymentNotAuthorized", None)
    if isinstance(price_error, type) and _exception_chain_contains(error, price_error):
        return FiniteWorkflowError(
            "gateway_price_ceiling_exceeded",
            "gateway_sdk runner price exceeds --max-price-wei",
        )
    if isinstance(payment_error, type) and _exception_chain_contains(error, payment_error):
        refusal = getattr(payment_authorizer, "refusal_error", None)
        if isinstance(refusal, FiniteWorkflowError):
            return FiniteWorkflowError(refusal.code, refusal.summary)
        return FiniteWorkflowError(
            "gateway_payment_not_authorized",
            "gateway_sdk payment authorizer refused the next spend tick",
        )
    return error if isinstance(error, Exception) else RuntimeError(str(type(error)))


def _exception_chain_contains(error: BaseException, error_type: type[BaseException]) -> bool:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        if isinstance(current, error_type):
            return True
        seen.add(id(current))
        cause = current.__cause__ or current.__context__
        current = cause if isinstance(cause, BaseException) else None
    return False


def _callable_accepts_explicit_parameters(
    callable_object: Any,
    *names: str,
) -> bool:
    if not callable(callable_object):
        return False
    try:
        parameters = inspect.signature(callable_object).parameters
    except (TypeError, ValueError):
        return False
    return all(name in parameters for name in names)


class GatewaySDKPersistentApplicationClient:
    """Generic Gateway SDK persistent-session reservation primitive."""

    def __init__(
        self,
        *,
        application: str,
        limits: RunLimits,
        sdk: Any | None = None,
        config: GatewaySDKConfig | None = None,
        environ: Mapping[str, str] | None = None,
        exact_spend_ceiling: bool = False,
        spend_controls: GatewaySDKSpendControls | None = None,
        payment_authorizer: Callable[[Any], Any] | None = None,
    ) -> None:
        del exact_spend_ceiling
        selected_application = str(application or "").strip()
        if not selected_application:
            raise FiniteWorkflowError(
                "provider_binding_invalid",
                "gateway_sdk persistent sessions require an application binding",
            )
        self.application = selected_application
        self._limits = limits
        self._spend_controls = (
            spend_controls
            if spend_controls is not None
            else detect_gateway_sdk_spend_controls(sdk)
        )
        self._sdk = self._spend_controls.sdk if sdk is None else sdk
        self._reserve_session = getattr(self._sdk, "reserve_session", None)
        if not callable(self._reserve_session):
            raise FiniteWorkflowError(
                "sdk_persistent_session_unavailable",
                "gateway_sdk transcription requires an SDK reserve_session primitive",
            )
        _require_gateway_surfaces_for_ceiling(
            self._limits, self._sdk, "reserve_session"
        )
        self._config = config or GatewaySDKConfig.from_env(
            os.environ if environ is None else environ, sdk=self._sdk
        )
        self._payment_authorizer = (
            payment_authorizer or _gateway_payment_authorizer(limits)
        )
        self._sessions: list[Any] = []
        self._closed_session_ids: set[int] = set()
        self._close_count = 0

    async def reserve_session(self, *, timeout_seconds: float) -> Any:
        if self._close_count:
            raise FiniteWorkflowError(
                "sdk_persistent_session_closed",
                "gateway_sdk persistent session client is already closed",
            )
        self._limits.raise_if_inactive()
        try:
            reservation_kwargs: dict[str, Any] = {
                "signer_url": self._config.signer_url,
                "signer_headers": dict(self._config.signer_headers),
                "discovery_url": self._config.discovery_url or None,
                "discovery_headers": dict(self._config.discovery_headers) or None,
                "app": self.application,
                "timeout": timeout_seconds,
                **(
                    {"orchestrators": list(self._config.orchestrators)}
                    if self._config.orchestrators
                    else {}
                ),
            }
            if self._spend_controls.available:
                reservation_kwargs["payment_authorizer"] = self._payment_authorizer
                if _forward_gateway_price_ceiling(self._limits):
                    reservation_kwargs["max_price"] = self._limits.max_price_wei
            session = await asyncio.wait_for(
                self._reserve_session(**reservation_kwargs),
                timeout=timeout_seconds,
            )
        except Exception as exc:
            await self.aclose()
            raise _map_gateway_sdk_runtime_error(
                self._sdk,
                exc,
                application=self.application,
                payment_authorizer=self._payment_authorizer,
            ) from exc
        self._sessions.append(session)
        return session

    async def aclose(self) -> None:
        if self._close_count:
            return
        self._close_count += 1
        await _close_retained_gateway_sessions(
            self._sessions,
            self._closed_session_ids,
        )


class GatewaySDKAdapterFacade:
    """Runtime-owned factory for profile-selected public SDK connections."""

    def __init__(
        self,
        *,
        sdk: Any,
        limits: RunLimits,
        environ: Mapping[str, str] | None = None,
        payment_authorizer: Callable[[Any], Any] | None = None,
    ) -> None:
        self._sdk = sdk
        self._limits = limits
        self._environ = dict(os.environ if environ is None else environ)
        self._payment_authorizer = payment_authorizer or _gateway_payment_authorizer(limits)

    def status(self, connection_type: str) -> Mapping[str, Any]:
        """Feature-detect one connection without discovery or signer I/O."""

        connection = _gateway_connection_type(connection_type)
        capped = self._limits.max_price_wei is not None
        http = gateway_http_sdk_support(getattr(self._sdk, "call_runner", None))
        if connection in {"buffered_http", "http_stream"}:
            available = bool(http[connection]) and callable(
                getattr(self._sdk, "runner_selector", None)
            )
            controls = _gateway_surface_has_spend_controls(
                getattr(self._sdk, "call_runner", None)
            ) and _gateway_surface_has_spend_controls(
                getattr(self._sdk, "runner_selector", None)
            )
            executable = available and (not capped or controls)
            return _gateway_connection_status(
                connection,
                executable=executable,
                state=(
                    "supported"
                    if executable
                    else "spend_controls_unavailable"
                    if available and capped
                    else "sdk_surface_unavailable"
                ),
                payment_controls=controls,
            )
        if connection == "multipart_http":
            return _gateway_connection_status(
                connection,
                executable=False,
                state="sdk_request_surface_unavailable",
                payment_controls=False,
                feature_detected=bool(http["multipart_http"]),
            )
        if connection == "trickle_session":
            reserve_session = getattr(self._sdk, "reserve_session", None)
            publisher = getattr(self._sdk, "TricklePublisher", None)
            available = callable(reserve_session) and callable(publisher)
            controls = _gateway_surface_has_spend_controls(reserve_session)
            executable = available and (not capped or controls)
            return _gateway_connection_status(
                connection,
                executable=executable,
                state=(
                    "supported_with_application_protocol"
                    if executable
                    else "spend_controls_unavailable"
                    if available and capped
                    else "sdk_surface_unavailable"
                ),
                payment_controls=controls,
                feature_detected=available,
            )
        if connection in {"live_media_session", "byoc_request", "async_job"}:
            return _gateway_connection_status(
                connection,
                executable=False,
                state="deferred_not_implemented_in_this_kit_version",
                payment_controls=False,
            )
        reserve_session = getattr(self._sdk, "reserve_session", None)
        available = callable(reserve_session)
        controls = _gateway_surface_has_spend_controls(reserve_session)
        executable = available and (not capped or controls)
        return _gateway_connection_status(
            connection,
            executable=executable,
            state=(
                "supported_with_application_protocol"
                if executable
                else "spend_controls_unavailable"
                if available
                else "sdk_surface_unavailable"
            ),
            payment_controls=controls,
        )

    def application_client(
        self, binding: CapabilityApplicationBinding
    ) -> "GatewaySDKCapabilityApplicationClient":
        return GatewaySDKCapabilityApplicationClient(self, binding)

    async def execute(
        self,
        binding: CapabilityApplicationBinding,
        *,
        payload: Mapping[str, Any] | None = None,
        request_path: str = "",
        method: str = "POST",
        framing: str = "auto",
        protocol: Callable[[Any, float], Any] | None = None,
        multipart_fields: Mapping[str, Any] | None = None,
        multipart_files: Sequence[Any] = (),
    ) -> Mapping[str, Any]:
        connection = _gateway_connection_type(binding.connection_type)
        status = self.status(connection)
        if not status.get("executable"):
            state = str(status["state"])
            summary = (
                f"gateway connection {connection} is deferred and not implemented in this kit version"
                if state == "deferred_not_implemented_in_this_kit_version"
                else f"gateway connection {connection} is unavailable: {state}"
            )
            raise FiniteWorkflowError(
                "gateway_connection_unavailable",
                summary,
            )
        try:
            if connection in {"buffered_http", "http_stream"}:
                return await self._execute_runner_http(
                    binding=binding,
                    payload=dict(payload or {}),
                    request_path=request_path,
                    method=method,
                    framing=framing,
                )
            if connection == "multipart_http":
                return await MultipartHTTPAdapter().execute(
                    self._sdk.call_runner,
                    fields=dict(multipart_fields or {}),
                    files=tuple(multipart_files),
                    limits=self._limits,
                )
            config = self._session_config()
            if connection == "persistent_websocket":
                return await ReservedWebSocketAdapter(sdk=self._sdk).execute(
                    application=binding.app,
                    config=config,
                    protocol=_required_gateway_protocol(protocol),
                )
            raise FiniteWorkflowError(
                "gateway_connection_unavailable",
                f"gateway connection {connection} is deferred and not implemented in this kit version",
            )
        except (GatewayHTTPAdapterError, GatewaySessionAdapterError) as exc:
            raise FiniteWorkflowError(exc.code, exc.summary) from exc

    async def open_persistent_websocket(
        self,
        binding: CapabilityApplicationBinding,
        *,
        protocol: Callable[[Any, float], Any] | None = None,
        operation_timeout_seconds: float,
    ) -> Mapping[str, Any]:
        connection = _gateway_connection_type(binding.connection_type)
        status = self.status(connection)
        if not status.get("executable"):
            state = str(status["state"])
            summary = (
                f"gateway connection {connection} is deferred and not implemented in this kit version"
                if state == "deferred_not_implemented_in_this_kit_version"
                else f"gateway connection {connection} is unavailable: {state}"
            )
            raise FiniteWorkflowError("gateway_connection_unavailable", summary)
        if connection != "persistent_websocket":
            raise FiniteWorkflowError(
                "gateway_connection_unavailable",
                f"gateway connection {connection} cannot open a persistent WebSocket stream",
            )
        try:
            return await ReservedWebSocketAdapter(sdk=self._sdk).open_persistent(
                application=binding.app,
                config=self._session_config(),
                protocol=_required_gateway_protocol(protocol),
                operation_timeout_seconds=operation_timeout_seconds,
            )
        except GatewaySessionAdapterError as exc:
            raise FiniteWorkflowError(exc.code, exc.summary) from exc

    async def open_trickle_session(
        self,
        binding: CapabilityApplicationBinding,
        *,
        descriptor: TrickleSessionDescriptor,
        operation_timeout_seconds: float,
    ) -> Any:
        connection = _gateway_connection_type(binding.connection_type)
        status = self.status(connection)
        if not status.get("executable"):
            state = str(status["state"])
            raise FiniteWorkflowError(
                "gateway_connection_unavailable",
                f"gateway connection {connection} is unavailable: {state}",
            )
        if connection != "trickle_session":
            raise FiniteWorkflowError(
                "gateway_connection_unavailable",
                f"gateway connection {connection} cannot open a Trickle session",
            )
        try:
            return await TrickleSessionAdapter(sdk=self._sdk).open_persistent(
                application=binding.app,
                config=self._session_config(),
                descriptor=descriptor,
                operation_timeout_seconds=operation_timeout_seconds,
            )
        except GatewaySessionAdapterError as exc:
            raise FiniteWorkflowError(exc.code, exc.summary) from exc

    async def _execute_runner_http(
        self,
        *,
        binding: CapabilityApplicationBinding,
        payload: Mapping[str, Any],
        request_path: str,
        method: str,
        framing: str,
    ) -> Mapping[str, Any]:
        async def adapter_call_runner(**call_kwargs: Any) -> Mapping[str, Any]:
            adapter_payload = call_kwargs.pop("payload")
            adapter_method = call_kwargs.pop("method")
            if binding.connection_type == "http_stream":
                return await HTTPStreamAdapter().execute(
                    self._sdk.call_runner,
                    payload=adapter_payload,
                    limits=self._limits,
                    framing=framing,  # type: ignore[arg-type]
                    method=adapter_method,
                    call_kwargs=call_kwargs,
                )
            return await BufferedHTTPAdapter().execute(
                self._sdk.call_runner,
                payload=adapter_payload,
                limits=self._limits,
                method=adapter_method,
                call_kwargs=call_kwargs,
            )

        return await _gateway_call_runner(
            sdk=self._sdk,
            config=self._config(),
            application=binding.app,
            payload=payload,
            request_path=request_path,
            timeout_seconds=max(0.001, self._limits.remaining_seconds()),
            limits=self._limits,
            payment_authorizer=self._payment_authorizer,
            decode_result=lambda result: dict(result),
            call_runner=adapter_call_runner,
        )

    def _config(self) -> GatewaySDKConfig:
        if not self._gateway_configured():
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        try:
            return GatewaySDKConfig.from_env(self._environ, sdk=self._sdk)
        except Exception as exc:
            code = getattr(exc, "code", None)
            raise FiniteWorkflowError(
                str(code or "provider_credentials_missing"),
                "gateway_sdk configuration is invalid or incomplete",
            ) from exc

    def _gateway_configured(self) -> bool:
        return bool(gateway_configuration_fields_present(self._environ))

    def _session_config(self) -> GatewaySessionConfig:
        config = self._config()
        session_kwargs: dict[str, Any] = {
            "signer_url": config.signer_url,
            "signer_headers": dict(config.signer_headers),
            "discovery_url": config.discovery_url,
            "discovery_headers": dict(config.discovery_headers),
            "orchestrators": tuple(config.orchestrators),
            "max_price": (
                self._limits.max_price_wei
                if _forward_gateway_price_ceiling(self._limits)
                else None
            ),
            "payment_authorizer": self._payment_authorizer,
            "deadline": self._limits.current_deadline(),
            "cancellation": _RunLimitsCancellationAdapter(self._limits.cancellation),
            "allow_uncontrolled_sdk_spend": (
                self._limits.max_price_wei is None
                and self._limits.allow_unpriced_gateway_spend
            ),
        }
        return GatewaySessionConfig(**session_kwargs)


class GatewaySDKCapabilityApplicationClient:
    """Profile-fixed application view exposed to an external driver."""

    def __init__(
        self,
        facade: GatewaySDKAdapterFacade,
        binding: CapabilityApplicationBinding,
    ) -> None:
        self._facade = facade
        self.binding = binding
        self.application = binding.app
        self.connection_type = binding.connection_type

    def status(self) -> Mapping[str, Any]:
        return self._facade.status(self.connection_type)

    async def execute(self, **kwargs: Any) -> Mapping[str, Any]:
        return await self._facade.execute(self.binding, **kwargs)

    async def open_persistent_websocket(self, **kwargs: Any) -> Mapping[str, Any]:
        return await self._facade.open_persistent_websocket(self.binding, **kwargs)

    async def open_trickle_session(self, **kwargs: Any) -> Any:
        return await self._facade.open_trickle_session(self.binding, **kwargs)


class _RunLimitsCancellationAdapter:
    def __init__(self, cancellation: CancellationState) -> None:
        self._cancellation = cancellation

    def is_set(self) -> bool:
        return self._cancellation.cancelled

    async def wait(self) -> bool:
        while not self._cancellation.cancelled:
            await asyncio.sleep(0.05)
        return True


def _gateway_connection_type(value: Any) -> str:
    connection = str(value or "").strip()
    if connection not in GATEWAY_CONNECTION_TYPES:
        raise FiniteWorkflowError(
            "gateway_connection_type_invalid",
            f"gateway connection type {connection!r} is unsupported",
        )
    return connection


def _gateway_surface_has_spend_controls(surface: Any) -> bool:
    return _callable_accepts_explicit_parameters(
        surface, *_GATEWAY_SPEND_CONTROL_PARAMETERS
    )


def _gateway_connection_status(
    connection_type: str,
    *,
    executable: bool,
    state: str,
    payment_controls: Any,
    **extra: Any,
) -> Mapping[str, Any]:
    return {
        "connection_type": connection_type,
        "executable": executable,
        "state": state,
        "payment_controls": payment_controls,
        **extra,
    }


def _required_gateway_protocol(
    protocol: Callable[[Any, float], Any] | None,
) -> Callable[[Any, float], Any]:
    if not callable(protocol):
        raise FiniteWorkflowError(
            "gateway_protocol_missing",
            "selected Gateway connection requires a bounded application protocol",
        )
    return protocol


def _require_streaming_application_available(application: Any) -> None:
    status_fn = getattr(application, "status", None)
    if not callable(status_fn):
        return
    status = status_fn()
    if inspect.isawaitable(status):
        raise FiniteWorkflowError(
            "gateway_connection_unavailable",
            "streaming application status must be available during static validation",
        )
    if not isinstance(status, Mapping) or status.get("executable") is not False:
        return
    state = str(status.get("state") or status.get("reason") or "unavailable")
    raise FiniteWorkflowError(
        "gateway_connection_unavailable",
        f"gateway connection {status.get('connection_type', 'streaming')} is unavailable: {state}",
    )


class LivepeerRuntime:
    provider: Literal["endpoint", "gateway_sdk"]

    def __init__(
        self,
        *,
        provider: Literal["endpoint", "gateway_sdk"],
        limits: RunLimits,
        execution_mode: Literal["finite", "pipeline"] = "finite",
        operation_timeout_seconds: float | None = None,
        text_client: TextCompletionApplicationClient | None = None,
        audio_transcription_client: AudioTranscriptionApplicationClient | None = None,
        image_analysis_client: ImageAnalysisApplicationClient | None = None,
        application_clients: Mapping[str, Any] | None = None,
        environ: Mapping[str, str] | None = None,
        extra_bundles: Sequence[CapabilityBundle] = (),
    ) -> None:
        self.provider = provider
        self.limits = limits
        self.execution_mode = _execution_mode(execution_mode)
        if self.execution_mode == "pipeline":
            if (
                not isinstance(operation_timeout_seconds, (int, float))
                or isinstance(operation_timeout_seconds, bool)
                or not math.isfinite(float(operation_timeout_seconds))
                or operation_timeout_seconds <= 0
            ):
                raise FiniteWorkflowError(
                    "gateway_timeout_invalid",
                    "pipeline operation timeout must be a positive decimal",
                )
            self.operation_timeout_seconds = float(operation_timeout_seconds)
        else:
            self.operation_timeout_seconds = None
        self._environ = merge_workflows_plugins_environ(environ)
        self._capability_bundles = capability_bundle_index(
            extra_bundles,
            environ=self._environ,
        )
        gateway_spend_controls = (
            detect_gateway_sdk_spend_controls()
            if provider == GATEWAY_SDK_PROVIDER
            else None
        )
        gateway_payment_authorizer = (
            _gateway_payment_authorizer(limits)
            if provider == GATEWAY_SDK_PROVIDER
            else None
        )
        text_binding = text_client or _default_text_client(
            provider=provider,
            limits=limits,
            gateway_spend_controls=gateway_spend_controls,
            gateway_payment_authorizer=gateway_payment_authorizer,
            environ=self._environ,
        )
        audio_binding = audio_transcription_client
        if audio_binding is None:
            audio_binding = _default_audio_transcription_client(
                provider=provider,
                limits=limits,
                gateway_spend_controls=gateway_spend_controls,
                gateway_payment_authorizer=gateway_payment_authorizer,
                environ=self._environ,
                application=_selected_audio_transcription_application(
                    self._capability_bundles
                ),
            )
        image_binding = image_analysis_client
        if image_binding is None:
            image_binding = _default_image_analysis_client(
                provider=provider,
                limits=limits,
                gateway_spend_controls=gateway_spend_controls,
                gateway_payment_authorizer=gateway_payment_authorizer,
                environ=self._environ,
            )
        self._application_clients: dict[str, Any] = {
            OpenAITextCompletionDriver.driver_id: text_binding,
        }
        self._profile_application_clients: dict[tuple[str, str], Any] = {}
        if audio_binding is not None:
            self._application_clients[AudioTranscriptionDriver.driver_id] = (
                audio_binding
            )
        if image_binding is not None:
            self._application_clients[ImageAnalysisDriver.driver_id] = image_binding
        self._application_clients.update(dict(application_clients or {}))
        explicitly_bound_driver_ids = set((application_clients or {}).keys())
        if (
            provider == GATEWAY_SDK_PROVIDER
            and gateway_spend_controls is not None
            and gateway_spend_controls.sdk is not None
        ):
            adapter_bindings = gateway_adapter_application_bindings(
                extra_bundles,
                environ=self._environ,
            )
            if adapter_bindings:
                adapter_facade = GatewaySDKAdapterFacade(
                    sdk=gateway_spend_controls.sdk,
                    limits=limits,
                    environ=self._environ,
                    payment_authorizer=gateway_payment_authorizer,
                )
                for binding in adapter_bindings:
                    if binding.driver_id in explicitly_bound_driver_ids:
                        continue
                    bundle = self._capability_bundles.get(binding.capability_id)
                    default_profile = bundle.default_profile() if bundle else None
                    if (
                        binding.driver_id == AudioTranscriptionDriver.driver_id
                        and default_profile is not None
                        and binding.app == default_profile.app
                        and callable(getattr(audio_binding, "transcribe_pcm", None))
                    ):
                        # Preserve an injected/default PCM client for the legacy
                        # profile. Non-default retained profiles still receive
                        # their exact profile-selected session adapter.
                        continue
                    client = adapter_facade.application_client(binding)
                    self._profile_application_clients[
                        (binding.driver_id, binding.app)
                    ] = client
                    if default_profile is not None and binding.app == default_profile.app:
                        self._application_clients.setdefault(binding.driver_id, client)
        self._close_lock = threading.Lock()
        self._loop_lock = threading.Lock()
        self._failure_lock = threading.Lock()
        self._first_safe_error: FiniteWorkflowError | None = None
        self._runtime_loop: asyncio.AbstractEventLoop | None = None
        self._runtime_loop_thread: threading.Thread | None = None
        self._retained_streams: list[Any] = []
        self._closed_stream_ids: set[int] = set()
        self.close_count = 0

    async def execute_capability(
        self,
        capability_id: str,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Resolve and execute the installed driver for a semantic capability."""

        try:
            self._raise_if_closed()
            if self._should_use_runtime_loop():
                return await self._run_on_runtime_loop(
                    self._execute_capability_inline(capability_id, inputs)
                )
            return await self._execute_capability_inline(capability_id, inputs)
        except FiniteWorkflowError as exc:
            self._record_safe_error(exc)
            raise

    async def _execute_capability_inline(
        self,
        capability_id: str,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        capability = str(capability_id or "").strip()
        bundle = self._capability_bundles.get(capability)
        if bundle is None:
            raise FiniteWorkflowError(
                "capability_bundle_missing",
                "Livepeer runtime block has no loaded capability bundle. "
                "Install or enable the plugin capability hook.",
            )
        requested_offering = str(inputs.get("offering") or "").strip()
        try:
            profile = bundle.profile_for_provider(
                self.provider,
                application_or_offering=requested_offering,
            )
        except ValueError as exc:
            raise FiniteWorkflowError(
                "capability_profile_provider_mismatch",
                "selected capability profile is not compatible with the runtime provider",
            ) from exc
        if bundle.profiles and profile is None:
            raise FiniteWorkflowError(
                "capability_profile_missing",
                "selected provider has no reviewed profile for this capability",
            )
        driver = bundle.create_driver(profile)
        return await self.execute(driver, inputs)

    async def execute(
        self,
        driver: CapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        try:
            self._raise_if_closed()
            if self._should_use_runtime_loop():
                return await self._run_on_runtime_loop(
                    self._execute_inline(driver, inputs)
                )
            return await self._execute_inline(driver, inputs)
        except FiniteWorkflowError as exc:
            self._record_safe_error(exc)
            raise

    async def open_stream(
        self,
        driver: StreamingCapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> CapabilityStream:
        """Open one retained Spec 004 capability stream through this runtime."""

        try:
            self._raise_if_closed()
            if self._should_use_runtime_loop():
                loop = self._ensure_runtime_loop()
                stream = await self._run_on_runtime_loop(
                    self._open_stream_inline(driver, inputs)
                )
                return _RuntimeLoopCapabilityStream(stream, loop)
            return await self._open_stream_inline(driver, inputs)
        except FiniteWorkflowError as exc:
            self._record_safe_error(exc)
            raise

    def first_safe_error(self) -> FiniteWorkflowError | None:
        """Return the first stable product error raised by this runtime."""

        with self._failure_lock:
            return self._first_safe_error

    def _record_safe_error(self, error: FiniteWorkflowError) -> None:
        with self._failure_lock:
            if self._first_safe_error is None:
                self._first_safe_error = error

    async def _execute_inline(
        self,
        driver: CapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        operation_deadline = self._operation_deadline()
        operation_spend = _OperationSpend()
        active_deadlines = dict(_ACTIVE_OPERATION_DEADLINES.get())
        active_deadlines[id(self.limits)] = operation_deadline
        active_spend = dict(_ACTIVE_OPERATION_SPEND.get())
        active_spend[id(self.limits)] = operation_spend
        deadline_token = _ACTIVE_OPERATION_DEADLINES.set(active_deadlines)
        spend_token = _ACTIVE_OPERATION_SPEND.set(active_spend)
        try:
            return await self._execute_with_deadline(
                driver,
                inputs,
                operation_deadline=operation_deadline,
                operation_spend=operation_spend,
            )
        finally:
            _ACTIVE_OPERATION_SPEND.reset(spend_token)
            _ACTIVE_OPERATION_DEADLINES.reset(deadline_token)

    async def _open_stream_inline(
        self,
        driver: StreamingCapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> CapabilityStream:
        prepare_stream = getattr(driver, "prepare_stream", None)
        driver_open_stream = getattr(driver, "open_stream", None)
        if not callable(prepare_stream) or not callable(driver_open_stream):
            raise FiniteWorkflowError(
                "driver_streaming_unsupported",
                f"driver {getattr(driver, 'driver_id', '')!r} does not expose a streaming contract",
            )
        operation_deadline = self._operation_deadline()
        active_deadlines = dict(_ACTIVE_OPERATION_DEADLINES.get())
        active_deadlines[id(self.limits)] = operation_deadline
        deadline_token = _ACTIVE_OPERATION_DEADLINES.set(active_deadlines)
        try:
            self.limits.raise_if_inactive()
            application = self._application_client_for_driver(driver)
            if application is None:
                raise FiniteWorkflowError(
                    "driver_unsupported",
                    f"driver {driver.driver_id!r} is not bound",
                )
            _require_streaming_application_available(application)
            try:
                prepared = await _wait_for_deadline(
                    prepare_stream(inputs, deadline=operation_deadline),
                    self.limits,
                )
            except Exception as exc:
                raise _driver_error(exc) from exc
            try:
                stream = await _wait_for_deadline(
                    driver_open_stream(application, prepared),
                    self.limits,
                )
            except Exception as exc:
                raise _provider_error(exc) from exc
            self._retained_streams.append(stream)
            return stream
        finally:
            _ACTIVE_OPERATION_DEADLINES.reset(deadline_token)

    async def _execute_with_deadline(
        self,
        driver: CapabilityDriver,
        inputs: Mapping[str, Any],
        *,
        operation_deadline: float,
        operation_spend: _OperationSpend,
    ) -> Mapping[str, Any]:
        self.limits.raise_if_inactive()
        try:
            prepared = await _wait_for_deadline(
                driver.prepare(inputs, deadline=operation_deadline),
                self.limits,
            )
        except Exception as exc:
            raise _driver_error(exc) from exc
        self.limits.raise_if_inactive()
        application = self._application_client_for_driver(driver)
        if application is None:
            raise FiniteWorkflowError(
                "driver_unsupported", f"driver {driver.driver_id!r} is not bound"
            )
        authorized_before, unpriced_before = self.limits.authorization_snapshot()
        memo_key = paid_call_key(
            provider=self.provider,
            driver_id=driver.driver_id,
            inputs=inputs,
            prepared=prepared,
        )
        memoized = paid_call_memo_get(memo_key)
        if isinstance(memoized, Mapping):
            return dict(memoized)
        try:
            raw = await _wait_for_deadline(
                driver.invoke(application, prepared),
                self.limits,
            )
        except Exception as exc:
            raise _provider_error(exc) from exc
        self.limits.raise_if_inactive()
        try:
            normalized = driver.normalize(raw)
        except Exception as exc:
            raise _driver_error(exc) from exc
        authorized_after, unpriced_after = self.limits.authorization_snapshot()
        authorized_delta = operation_spend.authorized_wei
        unpriced_delta = operation_spend.unpriced_authorization_count
        if authorized_delta == 0 and unpriced_delta == 0:
            authorized_delta = max(0, authorized_after - authorized_before)
            unpriced_delta = max(0, unpriced_after - unpriced_before)
        result = _compose_capability_result(
            normalized,
            provider=self.provider,
            authorized_before=0,
            authorized_after=authorized_delta,
            unpriced_before=0,
            unpriced_after=unpriced_delta,
        )
        paid_call_memo_put(memo_key, result)
        return result

    def _application_client_for_driver(self, driver: Any) -> Any:
        """Resolve a selected driver profile to the same reviewed app binding."""

        app = str(getattr(driver, "app", "") or "").strip()
        bundle = next(
            (
                candidate
                for candidate in self._capability_bundles.values()
                if candidate.driver_id == getattr(driver, "driver_id", "")
            ),
            None,
        )
        if bundle is not None and app:
            profile = next(
                (candidate for candidate in bundle.profiles if candidate.app == app),
                None,
            )
            if profile is not None and not profile.supports_provider(self.provider):
                return None
        if app:
            selected = self._profile_application_clients.get((driver.driver_id, app))
            if selected is not None:
                return selected
        return self._application_clients.get(driver.driver_id)

    def _operation_deadline(self) -> float:
        if self.execution_mode == "pipeline":
            return time.monotonic() + float(self.operation_timeout_seconds)
        return self.limits.deadline

    def cancel(self) -> None:
        self.limits.cancellation.cancel()

    async def aclose(self) -> None:
        runtime_loop = self._runtime_loop
        runtime_thread = self._runtime_loop_thread
        if (
            runtime_loop is not None
            and runtime_loop.is_running()
            and threading.current_thread() is not runtime_thread
        ):
            future = asyncio.run_coroutine_threadsafe(
                self._aclose_inline(),
                runtime_loop,
            )
            await asyncio.wrap_future(future)
            runtime_loop.call_soon_threadsafe(runtime_loop.stop)
            if runtime_thread is not None:
                runtime_thread.join(timeout=1.0)
            with self._loop_lock:
                if self._runtime_loop is runtime_loop:
                    self._runtime_loop = None
                    self._runtime_loop_thread = None
            return
        await self._aclose_inline()

    async def _aclose_inline(self) -> None:
        with self._close_lock:
            if self.close_count:
                return
            self.close_count += 1
        stream_error: Exception | None = None
        for stream in tuple(self._retained_streams):
            stream_id = id(stream)
            if stream_id in self._closed_stream_ids:
                continue
            self._closed_stream_ids.add(stream_id)
            try:
                await close_capability_stream_once(stream)
            except Exception as exc:
                if stream_error is None:
                    stream_error = exc
        self._retained_streams.clear()
        seen: set[int] = set()
        client_error: Exception | None = None
        for client in self._application_clients.values():
            if id(client) in seen:
                continue
            seen.add(id(client))
            closer = getattr(client, "aclose", None)
            if callable(closer):
                try:
                    result = closer()
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:
                    if client_error is None:
                        client_error = exc
        if stream_error is not None:
            raise stream_error
        if client_error is not None:
            raise client_error

    def _should_use_runtime_loop(self) -> bool:
        return (
            self.execution_mode == "pipeline"
            and threading.current_thread() is not self._runtime_loop_thread
        )

    async def _run_on_runtime_loop(self, awaitable: Any) -> Any:
        loop = self._ensure_runtime_loop()
        future = asyncio.run_coroutine_threadsafe(awaitable, loop)
        return await asyncio.wrap_future(future)

    def _ensure_runtime_loop(self) -> asyncio.AbstractEventLoop:
        with self._loop_lock:
            self._raise_if_closed()
            if self._runtime_loop is not None and self._runtime_loop.is_running():
                return self._runtime_loop
            ready = threading.Event()
            holder: dict[str, asyncio.AbstractEventLoop] = {}

            def runner() -> None:
                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                holder["loop"] = loop
                ready.set()
                try:
                    loop.run_forever()
                finally:
                    pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
                    for task in pending:
                        task.cancel()
                    if pending:
                        loop.run_until_complete(
                            asyncio.gather(*pending, return_exceptions=True)
                        )
                    loop.run_until_complete(loop.shutdown_asyncgens())
                    loop.close()

            thread = threading.Thread(
                target=runner,
                name="livepeer-runtime-pipeline-loop",
                daemon=True,
            )
            thread.start()
            ready.wait()
            self._runtime_loop = holder["loop"]
            self._runtime_loop_thread = thread
            return self._runtime_loop

    def _raise_if_closed(self) -> None:
        with self._close_lock:
            closed = bool(self.close_count)
        if closed:
            raise FiniteWorkflowError(
                "livepeer_runtime_closed",
                "Livepeer runtime is already closed",
            )


class _RuntimeLoopCapabilityStream:
    """Marshal retained stream operations onto the loop that owns the stream.

    Pipeline runtimes keep provider objects on one long-lived event loop.  A
    retained stream returned to the live-media coordinator must not expose its
    loop-bound queues and tasks directly to the coordinator's event loop.
    """

    def __init__(self, stream: CapabilityStream, loop: asyncio.AbstractEventLoop) -> None:
        self._stream = stream
        self._loop = loop
        self._events_iterator: Any = None

    async def _submit(self, awaitable: Any) -> Any:
        future = asyncio.run_coroutine_threadsafe(awaitable, self._loop)
        return await asyncio.wrap_future(future)

    async def send(self, item: Any) -> None:
        await self._submit(self._stream.send(item))

    def events(self) -> AsyncIterator[Mapping[str, Any]]:
        async def iterate() -> AsyncIterator[Mapping[str, Any]]:
            if self._events_iterator is None:
                self._events_iterator = await self._submit(
                    _capability_stream_events_iterator(self._stream)
                )
            while True:
                done, item = await self._submit(
                    _next_capability_stream_event(self._events_iterator)
                )
                if done:
                    return
                yield item

        return iterate()

    async def finish(self) -> None:
        await self._submit(self._stream.finish())

    async def aclose(self) -> None:
        await self._submit(self._stream.aclose())


async def _capability_stream_events_iterator(stream: CapabilityStream) -> Any:
    return stream.events().__aiter__()


async def _next_capability_stream_event(
    iterator: Any,
) -> tuple[bool, Mapping[str, Any]]:
    try:
        return False, await iterator.__anext__()
    except StopAsyncIteration:
        return True, {}


def _default_text_client(
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    limits: RunLimits,
    gateway_spend_controls: GatewaySDKSpendControls | None = None,
    gateway_payment_authorizer: Callable[[Any], Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> TextCompletionApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKTextClient(
            limits=limits,
            environ=environ,
            spend_controls=gateway_spend_controls,
            payment_authorizer=gateway_payment_authorizer,
        )
    if not _callable_accepts_explicit_parameters(
        _endpoint_text_client_from_env,
        "environ",
    ):
        return _endpoint_text_client_from_env()
    return _endpoint_text_client_from_env(environ=environ)


def _selected_audio_transcription_application(bundle_index: Any) -> str | None:
    """Return the app of the audio.transcription bundle's selected profile."""

    try:
        bundle = (bundle_index or {}).get("audio.transcription")
        profile = bundle.default_profile() if bundle is not None else None
    except (AttributeError, ValueError):
        return None
    return getattr(profile, "app", None) or None


def _default_audio_transcription_client(
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    limits: RunLimits,
    gateway_spend_controls: GatewaySDKSpendControls | None = None,
    gateway_payment_authorizer: Callable[[Any], Any] | None = None,
    environ: Mapping[str, str] | None = None,
    application: str | None = None,
) -> AudioTranscriptionApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKUnavailableAudioTranscriptionClient(
            limits=limits,
            environ=environ,
            spend_controls=gateway_spend_controls,
            payment_authorizer=gateway_payment_authorizer,
            application=application,
        )
    if not _callable_accepts_explicit_parameters(
        _endpoint_audio_transcription_client_from_env,
        "environ",
    ):
        return _endpoint_audio_transcription_client_from_env()
    return _endpoint_audio_transcription_client_from_env(environ=environ)


def _default_image_analysis_client(
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    limits: RunLimits,
    gateway_spend_controls: GatewaySDKSpendControls | None = None,
    gateway_payment_authorizer: Callable[[Any], Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> ImageAnalysisApplicationClient | None:
    if provider == GATEWAY_SDK_PROVIDER:
        return None
    if not _callable_accepts_explicit_parameters(
        _endpoint_image_analysis_client_from_env,
        "environ",
    ):
        return _endpoint_image_analysis_client_from_env()
    return _endpoint_image_analysis_client_from_env(environ=environ)


def _endpoint_text_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client: Any = None,
) -> EndpointTextCompletionApplicationClient:
    env = os.environ if environ is None else environ
    api_key = str(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV) or "")
    if not api_key:
        return _UnconfiguredEndpointTextClient()  # type: ignore[return-value]
    return EndpointTextCompletionApplicationClient(
        api_key=api_key,
        base_url=str(env.get(OPEN_CLEARINGHOUSE_URL_ENV) or DEFAULT_OPEN_CLEARINGHOUSE_URL),
        http_client=http_client,
    )


def _endpoint_audio_transcription_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    client: Any = None,
) -> AudioTranscriptionApplicationClient:
    env = os.environ if environ is None else environ
    api_key = str(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV) or "")
    if not api_key:
        return _UnconfiguredEndpointAudioTranscriptionClient()
    return EndpointAudioTranscriptionApplicationClient(
        api_key=api_key,
        base_url=str(env.get(OPEN_CLEARINGHOUSE_URL_ENV) or DEFAULT_OPEN_CLEARINGHOUSE_URL),
        client=client,
    )


def _endpoint_kokoro_tts_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client: Any = None,
) -> Any:
    env = os.environ if environ is None else environ
    api_key = str(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV) or "")
    if not api_key:
        return _UnconfiguredEndpointTTSClient()
    return EndpointKokoroTTSApplicationClient(
        api_key=api_key,
        base_url=str(env.get(OPEN_CLEARINGHOUSE_URL_ENV) or DEFAULT_OPEN_CLEARINGHOUSE_URL),
        http_client=http_client,
    )


def _endpoint_image_analysis_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    client: Any = None,
    modules_provider: Any = None,
) -> ImageAnalysisApplicationClient:
    env = os.environ if environ is None else environ
    api_key = str(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV) or "")
    if not api_key:
        return _UnconfiguredEndpointImageAnalysisClient()
    return EndpointImageAnalysisApplicationClient(
        api_key=api_key,
        base_url=str(env.get(OPEN_CLEARINGHOUSE_URL_ENV) or DEFAULT_OPEN_CLEARINGHOUSE_URL),
        client=client,
        modules_provider=modules_provider,
    )


def _endpoint_image_generation_client_from_env(
    environ: Mapping[str, str] | None = None,
    *,
    http_client: Any = None,
) -> EndpointPaidJSONApplicationClient | UnconfiguredEndpointPaidJSONClient:
    env = os.environ if environ is None else environ
    api_key = str(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV) or "")
    if not api_key:
        return UnconfiguredEndpointPaidJSONClient()
    client = http_client if http_client is not None else _httpx_client()
    return EndpointPaidJSONApplicationClient(
        api_key=api_key,
        base_url=str(env.get(OPEN_CLEARINGHOUSE_URL_ENV) or DEFAULT_OPEN_CLEARINGHOUSE_URL),
        capability="openai:images-generations",
        offering=IMAGE_TEXT_TO_IMAGE_APPLICATION,
        http_client=client,
        owns_client=http_client is None,
    )


def create_endpoint_modules_provider(
    environ: Mapping[str, str] | None = None,
) -> Any:
    env = os.environ if environ is None else environ
    api_key = str(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV) or "")
    if not api_key:
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            f"endpoint requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}",
        )
    try:
        from roboflow_livepeer_blocks.providers import LivepeerModulesProvider
    except ModuleNotFoundError as exc:  # pragma: no cover - minimal package path
        raise FiniteWorkflowError(
            "provider_incompatible",
            "endpoint discovery requires the Livepeer modules provider",
        ) from exc
    return LivepeerModulesProvider(
        base_url=str(env.get(OPEN_CLEARINGHOUSE_URL_ENV) or DEFAULT_OPEN_CLEARINGHOUSE_URL),
        api_key=api_key,
    )


def create_livepeer_runtime(
    *,
    provider: str | None,
    max_price_wei: str | int | None,
    timeout_seconds: str | int | float | None,
    allow_unpriced_gateway_spend: bool = False,
    operation_timeout_seconds: str | int | float | None = None,
    execution_mode: str = "finite",
    application_clients: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
    extra_bundles: Sequence[CapabilityBundle] = (),
) -> LivepeerRuntime:
    runtime_environ = merge_workflows_plugins_environ(environ)
    mode = _execution_mode(execution_mode)
    selected, native_budget = validate_livepeer_runtime_options(
        provider=provider,
        max_price_wei=max_price_wei,
        allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
    )
    timeout_source = (
        operation_timeout_seconds
        if mode == "pipeline" and operation_timeout_seconds is not None
        else timeout_seconds
    )
    timeout_option_name = (
        "--operation-timeout-seconds"
        if mode == "pipeline" and operation_timeout_seconds is not None
        else "--timeout-seconds"
    )
    parsed_timeout_seconds = _parse_timeout_seconds_for_option(
        timeout_source,
        option_name=timeout_option_name,
    )
    deadline = (
        float("inf")
        if mode == "pipeline"
        else time.monotonic() + parsed_timeout_seconds
    )
    limits = RunLimits(
        deadline=deadline,
        cancellation=CancellationState(),
        max_price_wei=native_budget,
        allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
    )
    bound_application_clients = dict(application_clients or {})
    if (
        selected == ENDPOINT_PROVIDER
        and TextToSpeechDriver.driver_id not in bound_application_clients
    ):
        bound_application_clients[TextToSpeechDriver.driver_id] = (
            _endpoint_kokoro_tts_client_from_env(runtime_environ)
        )
    if (
        selected == ENDPOINT_PROVIDER
        and TextToImageDriver.driver_id not in bound_application_clients
    ):
        bound_application_clients[TextToImageDriver.driver_id] = (
            _endpoint_image_generation_client_from_env(runtime_environ)
        )
    if selected == GATEWAY_SDK_PROVIDER:
        gateway_json_client = bound_application_clients.get(
            GenericGatewayCallDriver.driver_id
        )
        for driver_id in gateway_json_driver_ids(
            extra_bundles,
            environ=runtime_environ,
        ):
            if driver_id in bound_application_clients:
                continue
            if gateway_json_client is None:
                gateway_json_client = _GatewaySDKGatewayCallClient(
                    limits=limits,
                    environ=runtime_environ,
                )
            bound_application_clients[driver_id] = gateway_json_client
    return LivepeerRuntime(
        provider=selected,  # type: ignore[arg-type]
        limits=limits,
        execution_mode=mode,
        operation_timeout_seconds=(
            parsed_timeout_seconds if mode == "pipeline" else None
        ),
        application_clients=bound_application_clients,
        environ=runtime_environ,
        extra_bundles=extra_bundles,
    )


def execute_livepeer_capability(
    driver: CapabilityDriver,
    inputs: Mapping[str, Any],
    *,
    provider: str | None,
    max_price_wei: str | int | None = None,
    allow_unpriced_gateway_spend: bool = False,
    timeout_seconds: str | int | None = None,
) -> Mapping[str, Any]:
    """Run one convenience capability through the same runtime factory as workflows."""

    runtime = create_livepeer_runtime(
        provider=provider,
        max_price_wei=max_price_wei,
        allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
        timeout_seconds=timeout_seconds,
    )
    try:
        return run_async_sync(runtime.execute(driver, inputs))
    finally:
        close_runtime_sync(runtime)


def validate_livepeer_runtime_options(
    *,
    provider: str | None,
    max_price_wei: str | int | None,
    allow_unpriced_gateway_spend: bool = False,
) -> tuple[str, int | None]:
    """Validate run-wide provider and spend options without starting the deadline."""

    selected = str(provider or "").strip()
    if selected not in {ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER}:
        raise FiniteWorkflowError(
            "provider_required",
            "Livepeer workflows require --provider endpoint or --provider gateway_sdk",
        )
    if allow_unpriced_gateway_spend and selected != GATEWAY_SDK_PROVIDER:
        raise FiniteWorkflowError(
            "unpriced_gateway_spend_override_invalid",
            "--allow-unpriced-gateway-spend requires --provider gateway_sdk",
        )
    native_budget = None
    if selected == GATEWAY_SDK_PROVIDER and max_price_wei is not None:
        native_budget = _parse_positive_wei(max_price_wei)
    return selected, native_budget


def _execution_mode(value: str) -> Literal["finite", "pipeline"]:
    mode = str(value or "").strip()
    if mode not in {"finite", "pipeline"}:
        raise FiniteWorkflowError(
            "runtime_execution_mode_invalid",
            "Livepeer runtime execution mode must be finite or pipeline",
        )
    return mode  # type: ignore[return-value]


def run_async_sync(awaitable: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)

    result: dict[str, Any] = {}
    error: dict[str, BaseException] = {}

    def runner() -> None:
        try:
            result["value"] = asyncio.run(awaitable)
        except BaseException as exc:  # noqa: BLE001
            error["value"] = exc

    thread = threading.Thread(target=runner, name="livepeer-runtime-async-bridge")
    thread.start()
    thread.join()
    if error:
        raise error["value"]
    return result.get("value")


def close_runtime_sync(runtime: Any) -> None:
    closer = getattr(runtime, "aclose", None)
    if callable(closer):
        run_async_sync(closer())


async def _wait_for_deadline(awaitable: Any, limits: RunLimits) -> Any:
    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            if limits.cancellation.cancelled:
                task.cancel()
                await _swallow_cancelled_task(task)
                raise FiniteWorkflowError(
                    "livepeer_runtime_cancelled",
                    "Livepeer runtime execution was cancelled",
                )
            remaining = limits.remaining_seconds()
            if remaining <= 0:
                task.cancel()
                await _swallow_cancelled_task(task)
                raise FiniteWorkflowError(
                    "livepeer_runtime_timeout",
                    "Livepeer runtime deadline expired",
                )
            timeout = min(0.05, remaining) if math.isfinite(remaining) else 0.05
            done, _pending = await asyncio.wait({task}, timeout=timeout)
            if task in done:
                return await task
    except asyncio.CancelledError:
        task.cancel()
        await _swallow_cancelled_task(task)
        raise


async def _swallow_cancelled_task(task: asyncio.Future[Any]) -> None:
    try:
        await task
    except asyncio.CancelledError:
        return
    except Exception:
        return


def _driver_error(error: Exception) -> Exception:
    if isinstance(error, FiniteWorkflowError):
        return error
    code = getattr(error, "code", None)
    summary = getattr(error, "summary", None)
    if isinstance(code, str) and code.strip() and isinstance(summary, str):
        return FiniteWorkflowError(code, summary)
    return error


def _provider_error(error: Exception) -> Exception:
    if isinstance(error, FiniteWorkflowError):
        return error
    names = _exception_chain_type_names(error)
    if "priceceilingexceeded" in names:
        return FiniteWorkflowError(
            "gateway_price_ceiling_exceeded",
            "gateway_sdk runner price exceeds --max-price-wei",
        )
    if "paymentnotauthorized" in names:
        return FiniteWorkflowError(
            "gateway_payment_not_authorized",
            "gateway_sdk payment authorizer refused the next spend tick",
        )
    http_failure = _gateway_http_failure(error)
    if http_failure is not None:
        status = http_failure["http_status"]
        return FiniteWorkflowError(
            "provider_transport_failed",
            f"Livepeer provider returned HTTP {status}",
            gateway_execution_failure=http_failure,
            cost=unknown_run_cost(),
        )
    code = getattr(error, "code", None)
    summary = getattr(error, "summary", None)
    if isinstance(code, str) and code.strip() and isinstance(summary, str):
        return FiniteWorkflowError(code, summary)
    return FiniteWorkflowError(
        "provider_transport_failed",
        f"Livepeer provider transport failed ({type(error).__name__})",
        cost=unknown_run_cost(),
    )


def _gateway_http_failure(error: BaseException) -> Mapping[str, Any] | None:
    """Extract body-free, URL-free diagnostics from an SDK HTTP failure chain."""

    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if type(status) is int and 400 <= status <= 599:
            raw_body = getattr(current, "body", "")
            if isinstance(raw_body, str):
                body = raw_body.encode("utf-8", errors="replace")
            elif isinstance(raw_body, bytes):
                body = raw_body
            else:
                body = b""
            return {
                "failure_stage": "provider_http_response",
                "exception_class": type(current).__name__,
                "http_status": status,
                "retryable": status in {408, 425, 429, 500, 502, 503, 504},
                "response_body_bytes": len(body),
                "response_body_sha256": hashlib.sha256(body).hexdigest(),
                "values_emitted": False,
            }
        cause = current.__cause__ or current.__context__
        current = cause if isinstance(cause, BaseException) else None
    return None


def _exception_chain_type_names(error: BaseException) -> set[str]:
    current: BaseException | None = error
    seen: set[int] = set()
    names: set[str] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        names.add(type(current).__name__.lower())
        cause = current.__cause__ or current.__context__
        current = cause if isinstance(cause, BaseException) else None
    return names


def _parse_positive_wei(value: str | int | None) -> int:
    if value is None:
        raise FiniteWorkflowError(
            "native_budget_invalid",
            "--max-price-wei must be a positive integer",
        )
    if isinstance(value, bool):
        raise FiniteWorkflowError(
            "native_budget_invalid", "--max-price-wei must be a positive integer"
        )
    try:
        parsed = int(str(value), 10)
    except (TypeError, ValueError) as exc:
        raise FiniteWorkflowError(
            "native_budget_invalid", "--max-price-wei must be a positive integer"
        ) from exc
    if parsed <= 0:
        raise FiniteWorkflowError(
            "native_budget_invalid", "--max-price-wei must be a positive integer"
        )
    return parsed


def _parse_timeout_seconds(value: str | int | float | None) -> float:
    return _parse_timeout_seconds_for_option(value, option_name="--timeout-seconds")


def _parse_timeout_seconds_for_option(
    value: str | int | float | None,
    *,
    option_name: str,
) -> float:
    if value is None:
        return 5.0
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            f"{option_name} must be a positive decimal",
        ) from exc
    if not parsed.is_finite() or parsed <= 0 or parsed > Decimal("3600"):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            f"{option_name} must be a decimal in (0, 3600]",
        )
    return float(parsed)


def _httpx_client() -> Any:
    try:
        import httpx
    except ModuleNotFoundError as exc:  # pragma: no cover - optional dependency
        raise FiniteWorkflowError(
            "provider_incompatible",
            "endpoint execution requires httpx",
        ) from exc
    return httpx.Client()


_RESULT_DOMAIN_KEYS = frozenset({"status", "data", "usage", "events"})
_DRIVER_METADATA_ALLOWLIST = frozenset(
    {
        "application",
        "actual_units",
        "content_encoding",
        "driver_id",
        "job_ids",
        "operation_count",
        "protocol",
        "request_bounds",
        "request_profile",
        "response_content_type",
        "response_sha256",
        "task_identity",
        "work_ids",
    }
)


def _compose_capability_result(
    normalized: Mapping[str, Any],
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    authorized_before: int,
    authorized_after: int,
    unpriced_before: int,
    unpriced_after: int,
) -> Mapping[str, Any]:
    result = {
        key: normalized[key]
        for key in _RESULT_DOMAIN_KEYS
        if key in normalized
    }
    driver_metadata = normalized.get("provider_metadata")
    metadata = (
        _driver_metadata(driver_metadata)
        if isinstance(driver_metadata, Mapping)
        else {}
    )
    metadata["provider"] = provider
    if provider == GATEWAY_SDK_PROVIDER:
        authorized_delta = max(0, authorized_after - authorized_before)
        unpriced_delta = max(0, unpriced_after - unpriced_before)
        metadata["cost"] = {
            "native": {
                "authorized_wei": str(authorized_delta),
                "paid_wei": "unknown",
                "unpriced_authorization_count": unpriced_delta,
                "unpriced_spend_override_used": unpriced_delta > 0,
            },
            "usd": "unknown",
        }
    result["provider_metadata"] = metadata
    return result


def _is_allowed_driver_metadata(key: str, value: Any) -> bool:
    del value
    normalized = re.sub(r"[^a-z0-9_]", "_", key.lower()).strip("_")
    if normalized not in _DRIVER_METADATA_ALLOWLIST:
        return False
    return True


def _driver_metadata(value: Mapping[str, Any]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    for key, item in value.items():
        key_text = str(key)
        if not _is_allowed_driver_metadata(key_text, item):
            continue
        sanitized = _sanitize_driver_metadata_value(item)
        if sanitized is not _METADATA_OMIT:
            metadata[key_text] = sanitized
    return metadata


_METADATA_OMIT = object()


def _sanitize_driver_metadata_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            if _metadata_key_has_provider_claim(key):
                continue
            nested = _sanitize_driver_metadata_value(item)
            if nested is not _METADATA_OMIT:
                sanitized[str(key)] = nested
        return sanitized
    if isinstance(value, list):
        return [
            nested
            for item in value
            if (nested := _sanitize_driver_metadata_value(item)) is not _METADATA_OMIT
        ]
    return value


def _metadata_key_has_provider_claim(key: Any) -> bool:
    forbidden = {
        "billing",
        "candidate",
        "charge",
        "cleanup",
        "cost",
        "lifecycle",
        "orchestrator",
        "payment",
        "price",
        "provider",
        "receipt",
        "retry",
        "session",
        "settlement",
        "transport",
    }
    parts = tuple(
        part
        for part in re.split(r"[^a-z0-9]+", str(key).lower())
        if part
    )
    return any(part in forbidden for part in parts)


__all__ = [
    "CancellationState",
    "GatewaySDKSpendControls",
    "GenericGatewayCallDriver",
    "LivepeerRuntime",
    "GatewaySDKPersistentApplicationClient",
    "ImageAnalysisDriver",
    "OpenAITextCompletionDriver",
    "RunLimits",
    "RuntimeDriverBinding",
    "close_runtime_sync",
    "create_livepeer_runtime",
    "create_streaming_capability_driver",
    "detect_gateway_sdk_spend_controls",
    "execute_livepeer_capability",
    "resolve_streaming_capability_profile",
    "run_async_sync",
    "runtime_driver_binding",
    "runtime_driver_bindings",
    "validate_livepeer_runtime_options",
]
