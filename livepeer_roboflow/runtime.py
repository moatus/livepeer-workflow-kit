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
from typing import Any, Literal, Mapping, Protocol

from .finite_workflow import FiniteWorkflowError
from .capabilities import ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER
from .capabilities.audio_transcription import (
    AudioTranscriptionApplicationClient,
    AudioTranscriptionDriver,
    GATEWAY_AUDIO_APPLICATION,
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
        if self.max_price_wei is None:
            raise FiniteWorkflowError(
                "native_budget_missing",
                "gateway authorization requires a caller-declared native budget",
            )
        with _RUN_LIMIT_LOCKS[self]:
            next_total = self.authorized_wei + amount_wei
            if next_total > self.max_price_wei:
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


class TextCompletionApplicationClient(Protocol):
    application: str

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
        payload = prepared.inputs.application_payload(application=application.application)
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

_RUNTIME_DRIVER_BINDINGS: Mapping[str, RuntimeDriverBinding] = {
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
                "executable": False,
                "reason": "sdk_spend_ceiling_unavailable",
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
                "executable": False,
                "reason": "sdk_persistent_spend_ceiling_unavailable",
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
                "reason": "sdk_spend_ceiling_unavailable",
            },
        },
    ),
}


def runtime_driver_binding(capability_id: str) -> RuntimeDriverBinding | None:
    """Return the runtime binding descriptor for an installed capability."""

    return _RUNTIME_DRIVER_BINDINGS.get(str(capability_id or ""))


def runtime_driver_bindings() -> Mapping[str, RuntimeDriverBinding]:
    return dict(_RUNTIME_DRIVER_BINDINGS)


class _UnconfiguredEndpointTextClient:
    application = "endpoint/openai-compatible"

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
    ) -> None:
        self._environ = dict(os.environ if environ is None else environ)
        from .capabilities import build_capability_registry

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
        self.application = TextCompletionApplicationContract.from_entry(
            self._entry
        ).application
        self._limits = limits
        self._sdk = sdk

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        del payload, timeout_seconds
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        try:
            GatewaySDKConfig.from_env(self._environ, sdk=self._sdk)
        except Exception as exc:
            code = getattr(exc, "code", None)
            raise FiniteWorkflowError(
                str(code or "provider_credentials_missing"),
                "gateway_sdk configuration is invalid or incomplete",
            ) from exc
        raise FiniteWorkflowError(
            "sdk_spend_ceiling_unavailable",
            "gateway_sdk text completion cannot prove exact spend bounds before Phase 10 SDK feature detection",
        )


class _GatewaySDKUnavailableAudioTranscriptionClient:
    application = GATEWAY_AUDIO_APPLICATION

    def __init__(
        self,
        *,
        limits: RunLimits | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._limits = limits
        self._environ = dict(os.environ if environ is None else environ)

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
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        raise FiniteWorkflowError(
            "sdk_persistent_spend_ceiling_unavailable",
            "gateway_sdk transcription cannot prove exact persistent-session spend bounds",
        )

    async def reserve_session(self, *, timeout_seconds: float) -> Any:
        del timeout_seconds
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        raise FiniteWorkflowError(
            "sdk_persistent_spend_ceiling_unavailable",
            "gateway_sdk transcription cannot prove exact persistent-session spend bounds",
        )


class _GatewaySDKUnavailableImageAnalysisClient:
    application = "gateway/image-analysis"

    def __init__(
        self,
        *,
        limits: RunLimits | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._limits = limits
        self._environ = dict(os.environ if environ is None else environ)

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
        if not gateway_configuration_fields_present(self._environ):
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"gateway_sdk requires {GATEWAY_TOKEN_ENV} or signer configuration",
            )
        raise FiniteWorkflowError(
            "sdk_spend_ceiling_unavailable",
            "gateway_sdk image analysis cannot prove exact spend bounds in this runtime",
        )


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
    ) -> None:
        selected_application = str(application or "").strip()
        if not selected_application:
            raise FiniteWorkflowError(
                "provider_binding_invalid",
                "gateway_sdk persistent sessions require an application binding",
            )
        self.application = selected_application
        self._limits = limits
        try:
            self._sdk = sdk if sdk is not None else load_gateway_sdk()
        except GatewaySDKConfigurationError as exc:
            raise FiniteWorkflowError(exc.code, "gateway SDK is unavailable") from exc
        self._reserve_session = getattr(self._sdk, "reserve_session", None)
        if not callable(self._reserve_session):
            raise FiniteWorkflowError(
                "sdk_persistent_session_unavailable",
                "gateway_sdk transcription requires an SDK reserve_session primitive",
            )
        if exact_spend_ceiling is not True:
            raise FiniteWorkflowError(
                "sdk_persistent_spend_ceiling_unavailable",
                "gateway_sdk persistent sessions require an exact spend-ceiling primitive",
            )
        self._config = config or GatewaySDKConfig.from_env(
            os.environ if environ is None else environ, sdk=self._sdk
        )
        self._session: Any = None
        self._close_count = 0

    async def reserve_session(self, *, timeout_seconds: float) -> Any:
        self._limits.raise_if_inactive()
        self._limits.authorize(1)
        session = await asyncio.wait_for(
            self._reserve_session(
                signer_url=self._config.signer_url,
                signer_headers=dict(self._config.signer_headers),
                discovery_url=self._config.discovery_url or None,
                discovery_headers=dict(self._config.discovery_headers) or None,
                app=self.application,
                timeout=timeout_seconds,
                **(
                    {"orchestrators": list(self._config.orchestrators)}
                    if self._config.orchestrators
                    else {}
                ),
            ),
            timeout=timeout_seconds,
        )
        self._session = session
        return session

    async def aclose(self) -> None:
        if self._close_count:
            return
        self._close_count += 1
        closer = getattr(self._session, "aclose", None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result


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
    ) -> None:
        self.provider = provider
        self.limits = limits
        text_binding = text_client or _default_text_client(provider=provider, limits=limits)
        audio_binding = audio_transcription_client
        if audio_binding is None:
            audio_binding = _default_audio_transcription_client(
                provider=provider,
                limits=limits,
            )
        image_binding = image_analysis_client
        if image_binding is None:
            image_binding = _default_image_analysis_client(
                provider=provider,
                limits=limits,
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
) -> TextCompletionApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKTextClient(limits=limits)
    return _endpoint_text_client_from_env()


def _default_audio_transcription_client(
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    limits: RunLimits,
) -> AudioTranscriptionApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKUnavailableAudioTranscriptionClient(limits=limits)
    return _endpoint_audio_transcription_client_from_env()


def _default_image_analysis_client(
    *,
    provider: Literal["endpoint", "gateway_sdk"],
    limits: RunLimits,
) -> ImageAnalysisApplicationClient:
    if provider == GATEWAY_SDK_PROVIDER:
        return _GatewaySDKUnavailableImageAnalysisClient(limits=limits)
    return _endpoint_image_analysis_client_from_env()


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
) -> LivepeerRuntime:
    selected, native_budget = validate_livepeer_runtime_options(
        provider=provider,
        max_price_wei=max_price_wei,
    )
    deadline = time.monotonic() + _parse_timeout_seconds(timeout_seconds)
    return LivepeerRuntime(
        provider=selected,  # type: ignore[arg-type]
        limits=RunLimits(
            deadline=deadline,
            cancellation=CancellationState(),
            max_price_wei=native_budget,
        ),
        application_clients=application_clients,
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
    if selected == GATEWAY_SDK_PROVIDER:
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
    code = getattr(error, "code", None)
    summary = getattr(error, "summary", None)
    if isinstance(code, str) and code.strip() and isinstance(summary, str):
        return FiniteWorkflowError(code, summary)
    return FiniteWorkflowError(
        "provider_transport_failed",
        f"Livepeer provider transport failed ({type(error).__name__})",
    )


def _parse_positive_wei(value: str | int | None) -> int:
    if value is None:
        raise FiniteWorkflowError(
            "gateway_max_price_required",
            "gateway_sdk requires positive --max-price-wei before workflow execution",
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
    "LivepeerRuntime",
    "GatewaySDKPersistentApplicationClient",
    "ImageAnalysisDriver",
    "OpenAITextCompletionDriver",
    "RunLimits",
    "RuntimeDriverBinding",
    "close_runtime_sync",
    "create_livepeer_runtime",
    "execute_livepeer_capability",
    "run_async_sync",
    "runtime_driver_binding",
    "runtime_driver_bindings",
    "validate_livepeer_runtime_options",
]
