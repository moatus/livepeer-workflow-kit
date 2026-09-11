"""Open Clearinghouse application client for bounded OpenAI-compatible TTS."""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

from ..finite_workflow import FiniteWorkflowError

try:
    from roboflow_livepeer_blocks.config import (
        DEFAULT_OPEN_CLEARINGHOUSE_URL,
        OPEN_CLEARINGHOUSE_API_KEY_ENV,
    )
    from roboflow_livepeer_blocks.loc_jobs import (
        execute_paid_job,
        response_snapshot_sha256,
    )
except ModuleNotFoundError:  # pragma: no cover - minimal package import path
    DEFAULT_OPEN_CLEARINGHOUSE_URL = "https://loc.cloudspe.com"
    OPEN_CLEARINGHOUSE_API_KEY_ENV = "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
    execute_paid_job = None  # type: ignore[assignment]
    response_snapshot_sha256 = None  # type: ignore[assignment]


LOC_TTS_CAPABILITY = "openai:audio-speech"
LOC_TTS_OFFERING = "kokoro"
LOC_TTS_INTERACTION_MODE = "http-reqresp@v0"
LOC_TTS_WORK_UNIT = "characters"
LOC_TTS_PRICE_PER_CHARACTER_WEI = "252000000000"
LOC_TTS_BROKER_PATH = "/v1/cap"
LOC_TTS_MAX_INPUT_UTF8_BYTES = 20_000
LOC_TTS_MAX_AUDIO_BYTES = 25_000_000
LOC_TTS_OUTPUT_FORMATS = frozenset({"aac", "flac", "mp3", "opus", "pcm", "wav"})
LOC_TTS_VOICES = frozenset(
    {
        "af_bella",
        "af_sarah",
        "alloy",
        "am_adam",
        "am_michael",
        "ash",
        "ballad",
        "bf_emma",
        "bf_isabella",
        "bm_george",
        "bm_lewis",
        "coral",
        "echo",
        "fable",
        "nova",
        "onyx",
        "sage",
        "shimmer",
        "verse",
    }
)


class LOCTTSApplicationError(RuntimeError):
    """Typed, credential-free LOC TTS failure."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


class EndpointKokoroTTSApplicationClient:
    """Execute one Kokoro request through LOC's handoff job lifecycle."""

    application = LOC_TTS_OFFERING

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        http_client: Any = None,
    ) -> None:
        if not str(api_key or "").strip():
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                f"endpoint requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}",
            )
        if execute_paid_job is None or response_snapshot_sha256 is None:
            raise FiniteWorkflowError(
                "provider_incompatible",
                "endpoint Kokoro TTS requires the Open Clearinghouse job client",
            )
        self._api_key = str(api_key)
        self._base_url = str(base_url or DEFAULT_OPEN_CLEARINGHOUSE_URL).rstrip("/")
        self._client = http_client if http_client is not None else _httpx_client()
        self._owns_client = http_client is None

    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        if app != LOC_TTS_OFFERING:
            raise LOCTTSApplicationError(
                "endpoint_tts_profile_mismatch",
                "endpoint TTS is bound only to the reviewed Kokoro profile",
            )
        if content_type.lower().split(";", 1)[0].strip() != "application/json":
            raise LOCTTSApplicationError(
                "endpoint_tts_request_invalid",
                "endpoint Kokoro TTS requires an application/json request",
            )
        request = _validated_openai_speech_payload(payload)
        estimated_units = len(request["input"])
        if estimated_units <= 0:
            raise LOCTTSApplicationError(
                "endpoint_tts_request_invalid",
                "endpoint Kokoro TTS input must contain at least one character",
            )
        return await asyncio.to_thread(
            self._call_sync,
            request=request,
            estimated_units=estimated_units,
            timeout_seconds=timeout_seconds,
        )

    def _call_sync(
        self,
        *,
        request: Mapping[str, Any],
        estimated_units: int,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        catalog = self._get_json(
            "/v1/capabilities",
            timeout_seconds=timeout_seconds,
            failure_code="endpoint_tts_discovery_failed",
        )
        offering = _select_catalog_offering(catalog)

        def broker_call(broker_url: str, broker_headers: dict[str, str]) -> Any:
            return self._client.post(
                f"{broker_url.rstrip('/')}{LOC_TTS_BROKER_PATH}",
                headers={**broker_headers, "Content-Type": "application/json"},
                json=dict(request),
                timeout=timeout_seconds,
            )

        paid = execute_paid_job(
            http_client=self._client,
            base_url=self._base_url,
            api_key=self._api_key,
            capability=LOC_TTS_CAPABILITY,
            offering=LOC_TTS_OFFERING,
            estimated_units=estimated_units,
            max_total_units=estimated_units,
            broker_call=broker_call,
            timeout_seconds=timeout_seconds,
        )
        audio = paid.body
        if not isinstance(audio, bytes) or not audio:
            raise LOCTTSApplicationError(
                "audio_tts_response_malformed",
                "endpoint Kokoro TTS returned no binary audio content",
            )
        if len(audio) > LOC_TTS_MAX_AUDIO_BYTES:
            raise LOCTTSApplicationError(
                "audio_tts_response_too_large",
                "endpoint Kokoro TTS audio exceeds the response safety bound",
            )

        broker_snapshot = paid.raw_responses["broker"]
        content_type = _audio_content_type(
            broker_snapshot.get("headers"),
            response_format=str(request["response_format"]),
        )
        lifecycle_hashes = {
            name: response_snapshot_sha256(paid.raw_responses[name])
            for name in ("open_job", "broker", "settle")
        }
        return {
            "content": audio,
            "content_type": content_type,
            "usage": {
                "characters": paid.actual_units,
                "work_units": paid.actual_units,
                "work_unit": LOC_TTS_WORK_UNIT,
            },
            "provider_metadata": {
                "endpoint_protocol": "loc-job-handoff@v1",
                "capability": LOC_TTS_CAPABILITY,
                "offering": LOC_TTS_OFFERING,
                "interaction_mode": LOC_TTS_INTERACTION_MODE,
                "work_unit": LOC_TTS_WORK_UNIT,
                "estimated_units": estimated_units,
                "actual_units": paid.actual_units,
                "price_per_work_unit_wei": str(offering["price_per_work_unit_wei"]),
                "catalog_verified": True,
                "job_id": paid.job_id or "",
                "work_id": paid.work_id or "",
                "lifecycle_response_sha256": lifecycle_hashes,
            },
        }

    def _get_json(
        self,
        path: str,
        *,
        timeout_seconds: float,
        failure_code: str,
        params: Mapping[str, str] | None = None,
    ) -> Mapping[str, Any]:
        try:
            response = self._client.get(
                f"{self._base_url}{path}",
                headers={"X-API-Key": self._api_key, "Accept": "application/json"},
                timeout=timeout_seconds,
                **({"params": dict(params)} if params is not None else {}),
            )
            _raise_for_status(response)
            body = response.json()
        except LOCTTSApplicationError:
            raise
        except Exception as exc:
            raise LOCTTSApplicationError(
                failure_code,
                "endpoint Kokoro TTS preflight did not return a usable response",
            ) from exc
        if not isinstance(body, Mapping):
            raise LOCTTSApplicationError(
                failure_code,
                "endpoint Kokoro TTS preflight returned a non-object response",
            )
        return body

    async def aclose(self) -> None:
        if not self._owns_client:
            return
        closer = getattr(self._client, "close", None)
        if callable(closer):
            closer()


def _validated_openai_speech_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    required = {"model", "input", "voice", "response_format"}
    if set(payload) != required:
        raise LOCTTSApplicationError(
            "endpoint_tts_request_invalid",
            "endpoint Kokoro TTS request does not match the reviewed OpenAI speech contract",
        )
    request = {key: payload[key] for key in required}
    if request["model"] != LOC_TTS_OFFERING:
        raise LOCTTSApplicationError(
            "endpoint_tts_profile_mismatch",
            "endpoint Kokoro TTS requires model kokoro",
        )
    if not all(
        isinstance(request[key], str) and bool(request[key].strip())
        for key in ("input", "voice", "response_format")
    ):
        raise LOCTTSApplicationError(
            "endpoint_tts_request_invalid",
            "endpoint Kokoro TTS input, voice, and response_format must be strings",
        )
    if len(request["input"].encode("utf-8")) > LOC_TTS_MAX_INPUT_UTF8_BYTES:
        raise LOCTTSApplicationError(
            "endpoint_tts_request_too_large",
            "endpoint Kokoro TTS input exceeds the reviewed UTF-8 safety bound",
        )
    if request["voice"] not in LOC_TTS_VOICES:
        raise LOCTTSApplicationError(
            "endpoint_tts_voice_invalid",
            "endpoint Kokoro TTS voice is not catalog-advertised",
        )
    if request["response_format"] not in LOC_TTS_OUTPUT_FORMATS:
        raise LOCTTSApplicationError(
            "endpoint_tts_output_format_invalid",
            "endpoint Kokoro TTS response_format is not catalog-advertised",
        )
    return request


def _select_catalog_offering(catalog: Mapping[str, Any]) -> Mapping[str, Any]:
    items = catalog.get("items")
    if not isinstance(items, list):
        raise LOCTTSApplicationError(
            "endpoint_tts_discovery_failed",
            "endpoint capability discovery omitted its items list",
        )
    for capability in items:
        if not isinstance(capability, Mapping) or capability.get("name") != LOC_TTS_CAPABILITY:
            continue
        offerings = capability.get("offerings")
        if not isinstance(offerings, list):
            break
        for offering in offerings:
            if not isinstance(offering, Mapping) or offering.get("id") != LOC_TTS_OFFERING:
                continue
            extra = offering.get("extra")
            extra = extra if isinstance(extra, Mapping) else {}
            openai = extra.get("openai")
            openai = openai if isinstance(openai, Mapping) else {}
            values = {
                "work_unit": offering.get("work_unit") or capability.get("work_unit"),
                "price": str(offering.get("price_per_work_unit_wei") or ""),
                "mode": extra.get("interaction_mode"),
                "model": openai.get("model") or extra.get("served_model_name"),
            }
            expected = {
                "work_unit": LOC_TTS_WORK_UNIT,
                "price": LOC_TTS_PRICE_PER_CHARACTER_WEI,
                "mode": LOC_TTS_INTERACTION_MODE,
                "model": LOC_TTS_OFFERING,
            }
            if values != expected:
                raise LOCTTSApplicationError(
                    "endpoint_tts_catalog_mismatch",
                    "endpoint Kokoro TTS catalog metadata differs from the reviewed profile",
                )
            return offering
    raise LOCTTSApplicationError(
        "endpoint_tts_offering_unavailable",
        "endpoint discovery did not advertise openai:audio-speech / kokoro",
    )


def _audio_content_type(headers: Any, *, response_format: str) -> str:
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            if str(key).lower() == "content-type" and isinstance(value, str):
                media_type = value.strip()
                if media_type.lower().startswith("audio/"):
                    return media_type
    return {"mp3": "audio/mpeg", "pcm": "audio/pcm"}.get(
        response_format, f"audio/{response_format}"
    )


def _raise_for_status(response: Any) -> None:
    status = getattr(response, "status_code", None)
    if type(status) is int and status >= 400:
        raise LOCTTSApplicationError(
            "endpoint_tts_preflight_http_failed",
            f"endpoint Kokoro TTS preflight returned HTTP {status}",
        )
    callback = getattr(response, "raise_for_status", None)
    if callable(callback):
        callback()


def _httpx_client() -> Any:
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - package dependency
        raise FiniteWorkflowError(
            "provider_incompatible",
            "endpoint Kokoro TTS requires httpx",
        ) from exc
    return httpx.Client()


__all__ = [
    "EndpointKokoroTTSApplicationClient",
    "LOC_TTS_CAPABILITY",
    "LOC_TTS_INTERACTION_MODE",
    "LOC_TTS_MAX_INPUT_UTF8_BYTES",
    "LOC_TTS_MAX_AUDIO_BYTES",
    "LOC_TTS_OFFERING",
    "LOC_TTS_OUTPUT_FORMATS",
    "LOC_TTS_PRICE_PER_CHARACTER_WEI",
    "LOC_TTS_VOICES",
    "LOC_TTS_WORK_UNIT",
    "LOCTTSApplicationError",
]
