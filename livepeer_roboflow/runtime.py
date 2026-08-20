"""Shared Livepeer runtime injected into stock Roboflow executions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import inspect
import os
import re
import tempfile
import threading
import time
import weakref
import wave
from typing import Any, Callable, Literal, Mapping, Protocol
from urllib.parse import urlsplit, urlunsplit

from .finite_workflow import FiniteWorkflowError
from .capabilities import ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER
from .capabilities.audio_transcription import (
    AudioTranscriptionApplicationClient,
    AudioTranscriptionDriver,
    GATEWAY_AUDIO_APPLICATION,
)
from .capabilities.audio_promotions import (
    AUDIO_ASR_CAPABILITY,
    AUDIO_STEM_SEPARATION_CAPABILITY,
    AUDIO_TTS_CAPABILITY,
    SingleShotASRDriver,
    StemSeparationDriver,
    TextToSpeechDriver,
    gateway_single_shot_audio_driver_ids,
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
    IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
    IMAGE_TEXT_TO_IMAGE_CAPABILITY,
    IMAGE_UPSCALE_CAPABILITY,
    BackgroundRemovalDriver,
    ImageUpscaleDriver,
    TextToImageDriver,
    gateway_single_shot_image_driver_ids,
)
from .capabilities.gateway_call import (
    GATEWAY_CALL_CAPABILITY,
    GenericGatewayCallDriver,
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
    authorized_wei: int = 0

    def __post_init__(self) -> None:
        _RUN_LIMIT_LOCKS[self] = threading.Lock()

    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - time.monotonic())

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
            return self.authorized_wei


_RUN_LIMIT_LOCKS: weakref.WeakKeyDictionary[RunLimits, threading.Lock] = (
    weakref.WeakKeyDictionary()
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


_GATEWAY_SPEND_CONTROL_SURFACES = ("call_runner", "reserve_session", "start_scope")
_GATEWAY_SPEND_CONTROL_PARAMETERS = ("max_price", "payment_authorizer")
_GATEWAY_SPEND_CONTROLS_MESSAGE = (
    "requested --max-price-wei requires installed livepeer_gateway call_runner, "
    "reserve_session, and start_scope max_price/payment_authorizer spend controls"
)
_GATEWAY_IMAGE_PAYLOAD_MESSAGE = (
    "gateway_sdk image analysis is not executable until a remote-safe image "
    "bytes or URL payload contract is available"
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

_BASE_RUNTIME_DRIVER_BINDINGS: Mapping[str, RuntimeDriverBinding] = {
    TEXT_COMPLETION_TASK: RuntimeDriverBinding(
        capability_id=TEXT_COMPLETION_TASK,
        driver_id=OpenAITextCompletionDriver.driver_id,
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        executability={
            ENDPOINT_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    "audio.transcription": RuntimeDriverBinding(
        capability_id="audio.transcription",
        driver_id=AudioTranscriptionDriver.driver_id,
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        executability={
            ENDPOINT_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    GATEWAY_CALL_CAPABILITY: RuntimeDriverBinding(
        capability_id=GATEWAY_CALL_CAPABILITY,
        driver_id=GenericGatewayCallDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    AUDIO_ASR_CAPABILITY: RuntimeDriverBinding(
        capability_id=AUDIO_ASR_CAPABILITY,
        driver_id=SingleShotASRDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    AUDIO_TTS_CAPABILITY: RuntimeDriverBinding(
        capability_id=AUDIO_TTS_CAPABILITY,
        driver_id=TextToSpeechDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    AUDIO_STEM_SEPARATION_CAPABILITY: RuntimeDriverBinding(
        capability_id=AUDIO_STEM_SEPARATION_CAPABILITY,
        driver_id=StemSeparationDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    IMAGE_BACKGROUND_REMOVAL_CAPABILITY: RuntimeDriverBinding(
        capability_id=IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
        driver_id=BackgroundRemovalDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    IMAGE_UPSCALE_CAPABILITY: RuntimeDriverBinding(
        capability_id=IMAGE_UPSCALE_CAPABILITY,
        driver_id=ImageUpscaleDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    IMAGE_TEXT_TO_IMAGE_CAPABILITY: RuntimeDriverBinding(
        capability_id=IMAGE_TEXT_TO_IMAGE_CAPABILITY,
        driver_id=TextToImageDriver.driver_id,
        providers=(GATEWAY_SDK_PROVIDER,),
        executability={
            GATEWAY_SDK_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
        },
    ),
    IMAGE_ANALYSIS_TASK: RuntimeDriverBinding(
        capability_id=IMAGE_ANALYSIS_TASK,
        driver_id=ImageAnalysisDriver.driver_id,
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        executability={
            ENDPOINT_PROVIDER: {
                "executable": True,
                "reason": "provider_binding_available",
            },
            GATEWAY_SDK_PROVIDER: {
                "executable": False,
                "reason": "gateway_image_payload_unsupported",
                "message": _GATEWAY_IMAGE_PAYLOAD_MESSAGE,
            },
        },
    ),
}


def runtime_driver_binding(capability_id: str) -> RuntimeDriverBinding | None:
    """Return the runtime binding descriptor for an installed capability."""

    binding = _BASE_RUNTIME_DRIVER_BINDINGS.get(str(capability_id or ""))
    if binding is None:
        return None
    return _binding_with_gateway_executability(binding)


def runtime_driver_bindings() -> Mapping[str, RuntimeDriverBinding]:
    return {
        capability: _binding_with_gateway_executability(binding)
        for capability, binding in _BASE_RUNTIME_DRIVER_BINDINGS.items()
    }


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
    if binding.capability_id == IMAGE_ANALYSIS_TASK:
        return {
            "executable": False,
            "reason": "gateway_image_payload_unsupported",
            "message": _GATEWAY_IMAGE_PAYLOAD_MESSAGE,
        }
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
        if amount_wei == 0 and self._limits.max_price_wei is None:
            return True
        if type(amount_wei) is not int:
            if self._limits.max_price_wei is None:
                return True
            self.refusal_error = FiniteWorkflowError(
                "native_authorization_invalid",
                "gateway payment attempt requires a positive integer max_price_wei",
            )
            return False
        try:
            self._limits.authorize(amount_wei)
        except FiniteWorkflowError as exc:
            self.refusal_error = exc
            return False
        return True


def _gateway_payment_authorizer(limits: RunLimits) -> Callable[[Any], Any]:
    return _GatewayPaymentAuthorizer(limits)


def _require_spend_controls_for_ceiling(
    limits: RunLimits,
    controls: GatewaySDKSpendControls,
) -> None:
    if limits.max_price_wei is not None and not controls.available:
        raise FiniteWorkflowError(
            "sdk_spend_controls_unavailable",
            _GATEWAY_SPEND_CONTROLS_MESSAGE,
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
        if not self._spend_controls.available:
            _require_spend_controls_for_ceiling(self._limits, self._spend_controls)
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
    ) -> None:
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
        _require_spend_controls_for_ceiling(limits, self._spend_controls)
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
                if limits.max_price_wei is not None:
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


class _GatewaySDKUnavailableImageAnalysisClient:
    application = "livepeer/vision"

    def __init__(
        self,
        *,
        limits: RunLimits | None = None,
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
            "gateway_image_payload_unsupported",
            _GATEWAY_IMAGE_PAYLOAD_MESSAGE,
        )

    def _require_limits(self) -> RunLimits:
        if self._limits is None:
            raise FiniteWorkflowError(
                "native_budget_missing",
                "gateway authorization requires shared run limits",
            )
        return self._limits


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
        if not self._spend_controls.available:
            _require_spend_controls_for_ceiling(self._limits, self._spend_controls)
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
        if limits.max_price_wei is not None:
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
                if limits.max_price_wei is not None:
                    call_kwargs["max_price"] = limits.max_price_wei
            result = await asyncio.wait_for(
                sdk.call_runner(**call_kwargs),
                timeout=remaining,
            )
            return decode_result(result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            mapped = _map_gateway_sdk_runtime_error(
                sdk,
                exc,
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
    payment_authorizer: Callable[[Any], Any] | None = None,
) -> Exception:
    if isinstance(error, FiniteWorkflowError):
        return error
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
        if not self._spend_controls.available:
            _require_spend_controls_for_ceiling(self._limits, self._spend_controls)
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
                if self._limits.max_price_wei is not None:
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


class LivepeerRuntime:
    provider: Literal["endpoint", "gateway_sdk"]

    def __init__(
        self,
        *,
        provider: Literal["endpoint", "gateway_sdk"],
        limits: RunLimits,
        text_client: TextCompletionApplicationClient | None = None,
        audio_transcription_client: AudioTranscriptionApplicationClient | None = None,
        image_analysis_client: ImageAnalysisApplicationClient | None = None,
        application_clients: Mapping[str, Any] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.provider = provider
        self.limits = limits
        self._environ = dict(os.environ if environ is None else environ)
        gateway_spend_controls = (
            detect_gateway_sdk_spend_controls()
            if provider == GATEWAY_SDK_PROVIDER
            else None
        )
        if provider == GATEWAY_SDK_PROVIDER and gateway_spend_controls is not None:
            _require_spend_controls_for_ceiling(limits, gateway_spend_controls)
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
        if audio_binding is not None:
            self._application_clients[AudioTranscriptionDriver.driver_id] = (
                audio_binding
            )
        if image_binding is not None:
            self._application_clients[ImageAnalysisDriver.driver_id] = image_binding
        self._application_clients.update(dict(application_clients or {}))
        self._close_lock = threading.Lock()
        self.close_count = 0

    async def execute(
        self,
        driver: CapabilityDriver,
        inputs: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        self.limits.raise_if_inactive()
        try:
            prepared = await _wait_for_deadline(
                driver.prepare(inputs, deadline=self.limits.deadline),
                self.limits,
            )
        except Exception as exc:
            raise _driver_error(exc) from exc
        self.limits.raise_if_inactive()
        application = self._application_clients.get(driver.driver_id)
        if application is None:
            raise FiniteWorkflowError(
                "driver_unsupported", f"driver {driver.driver_id!r} is not bound"
            )
        authorized_before = self.limits.authorized_wei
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
        return _compose_capability_result(
            normalized,
            provider=self.provider,
            authorized_before=authorized_before,
            authorized_after=self.limits.authorized_wei,
        )

    async def aclose(self) -> None:
        with self._close_lock:
            if self.close_count:
                return
            self.close_count += 1
        seen: set[int] = set()
        for client in self._application_clients.values():
            if id(client) in seen:
                continue
            seen.add(id(client))
            closer = getattr(client, "aclose", None)
            if callable(closer):
                result = closer()
                if inspect.isawaitable(result):
                    await result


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


def _default_audio_transcription_client(
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    limits: RunLimits,
    gateway_spend_controls: GatewaySDKSpendControls | None = None,
    gateway_payment_authorizer: Callable[[Any], Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> AudioTranscriptionApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKUnavailableAudioTranscriptionClient(
            limits=limits,
            environ=environ,
            spend_controls=gateway_spend_controls,
            payment_authorizer=gateway_payment_authorizer,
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
) -> ImageAnalysisApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKUnavailableImageAnalysisClient(
            limits=limits,
            environ=environ,
            spend_controls=gateway_spend_controls,
            payment_authorizer=gateway_payment_authorizer,
        )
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
    timeout_seconds: str | int | None,
    application_clients: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> LivepeerRuntime:
    selected, native_budget = validate_livepeer_runtime_options(
        provider=provider,
        max_price_wei=max_price_wei,
    )
    deadline = time.monotonic() + _parse_timeout_seconds(timeout_seconds)
    limits = RunLimits(
        deadline=deadline,
        cancellation=CancellationState(),
        max_price_wei=native_budget,
    )
    bound_application_clients = dict(application_clients or {})
    if selected == GATEWAY_SDK_PROVIDER:
        gateway_json_client = bound_application_clients.get(
            GenericGatewayCallDriver.driver_id
        )
        for driver_id in (
            GenericGatewayCallDriver.driver_id,
            *gateway_single_shot_audio_driver_ids(),
            *gateway_single_shot_image_driver_ids(),
        ):
            if driver_id in bound_application_clients:
                continue
            if gateway_json_client is None:
                gateway_json_client = _GatewaySDKGatewayCallClient(
                    limits=limits,
                    environ=environ,
                )
            bound_application_clients[driver_id] = gateway_json_client
    return LivepeerRuntime(
        provider=selected,  # type: ignore[arg-type]
        limits=limits,
        application_clients=bound_application_clients,
        environ=environ,
    )


def execute_livepeer_capability(
    driver: CapabilityDriver,
    inputs: Mapping[str, Any],
    *,
    provider: str | None,
    max_price_wei: str | int | None = None,
    timeout_seconds: str | int | None = None,
) -> Mapping[str, Any]:
    """Run one convenience capability through the same runtime factory as workflows."""

    runtime = create_livepeer_runtime(
        provider=provider,
        max_price_wei=max_price_wei,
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
) -> tuple[str, int | None]:
    """Validate run-wide provider and spend options without starting the deadline."""

    selected = str(provider or "").strip()
    if selected not in {ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER}:
        raise FiniteWorkflowError(
            "provider_required",
            "Livepeer workflows require --provider endpoint or --provider gateway_sdk",
        )
    native_budget = None
    if selected == GATEWAY_SDK_PROVIDER and max_price_wei is not None:
        native_budget = _parse_positive_wei(max_price_wei)
    return selected, native_budget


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
    try:
        return await asyncio.wait_for(
            awaitable,
            timeout=max(0.001, limits.remaining_seconds()),
        )
    except TimeoutError as exc:
        raise FiniteWorkflowError(
            "livepeer_runtime_timeout", "Livepeer runtime deadline expired"
        ) from exc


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
    code = getattr(error, "code", None)
    summary = getattr(error, "summary", None)
    if isinstance(code, str) and code.strip() and isinstance(summary, str):
        return FiniteWorkflowError(code, summary)
    return FiniteWorkflowError(
        "provider_transport_failed",
        f"Livepeer provider transport failed ({type(error).__name__})",
    )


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


def _parse_timeout_seconds(value: str | int | None) -> float:
    if value is None:
        return 5.0
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise FiniteWorkflowError(
            "gateway_timeout_invalid", "--timeout-seconds must be a positive decimal"
        ) from exc
    if not parsed.is_finite() or parsed <= 0 or parsed > Decimal("3600"):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            "--timeout-seconds must be a decimal in (0, 3600]",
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
        metadata["cost"] = {
            "native": {
                "authorized_wei": str(authorized_delta),
                "paid_wei": "unknown",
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
    "detect_gateway_sdk_spend_controls",
    "execute_livepeer_capability",
    "run_async_sync",
    "runtime_driver_binding",
    "runtime_driver_bindings",
    "validate_livepeer_runtime_options",
]
