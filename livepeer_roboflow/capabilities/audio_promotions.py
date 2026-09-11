"""Typed single-shot audio drivers for advertised Gateway applications."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import mimetypes
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Any, Mapping, Protocol, Sequence
import unicodedata
from urllib.parse import urlsplit


AUDIO_ASR_CAPABILITY = "audio.asr"
AUDIO_TTS_CAPABILITY = "audio.text_to_speech"
AUDIO_STEM_SEPARATION_CAPABILITY = "audio.stem_separation"

AUDIO_ASR_APPLICATION = "whisper-large-v3-asr"
AUDIO_TTS_APPLICATION = "livepeer/parler-tts-mini"
AUDIO_TTS_KOKORO_APPLICATION = "kokoro"
AUDIO_STEM_SEPARATION_APPLICATION = "demucs-stem-split"

AUDIO_ASR_PROFILE = "livepeer.audio-asr.single-shot-json@v1"
AUDIO_TTS_PROFILE = "livepeer.audio-tts.single-shot-json@v1"
AUDIO_TTS_KOKORO_PROFILE = "livepeer.audio-tts.openai-speech-json-binary@v1"
AUDIO_STEM_SEPARATION_PROFILE = "livepeer.audio-stem-separation.single-shot-json@v1"

JSON_CONTENT_TYPE = "application/json"
AUDIO_JSON_MAX_MEDIA_BYTES = 10_000_000
AUDIO_JSON_MAX_TEXT_UTF8_BYTES = 20_000
AUDIO_TTS_MAX_RESPONSE_BYTES = 25_000_000
DEFAULT_ASR_RESPONSE_FORMAT = "verbose_json"
DEFAULT_AUDIO_OUTPUT_FORMAT = "wav"
AUDIO_TTS_KOKORO_DEFAULT_VOICE = "af_bella"
AUDIO_TTS_KOKORO_OUTPUT_FORMATS = frozenset(
    {"aac", "flac", "mp3", "opus", "pcm", "wav"}
)
AUDIO_TTS_KOKORO_VOICES = frozenset(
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
DEFAULT_STEMS = ("vocals", "drums", "bass", "other")


class AudioPromotionProtocolError(ValueError):
    """Stable, body-free failure at a typed audio app boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class PreparedAudioJSONCall:
    app: str
    payload: dict[str, Any]
    timeout_seconds: float
    request_bounds: Mapping[str, Any]
    protocol: str = ""


class AudioJSONApplicationClient(Protocol):
    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]: ...


class SingleShotASRDriver:
    """Driver for a JSON single-shot ASR app in the Whisper family."""

    driver_id = "audio.asr.single-shot-json@v1"

    def __init__(
        self,
        *,
        app: str = AUDIO_ASR_APPLICATION,
        profile: str = AUDIO_ASR_PROFILE,
    ) -> None:
        self.app = str(app or AUDIO_ASR_APPLICATION)
        self.profile = str(profile or AUDIO_ASR_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedAudioJSONCall:
        source, source_bounds = _audio_source_payload(inputs, code_prefix="audio_asr")
        response_format = _non_empty_string(
            inputs.get("response_format", DEFAULT_ASR_RESPONSE_FORMAT),
            field="response_format",
            code="audio_asr_response_format_invalid",
            max_length=64,
        )
        payload: dict[str, Any] = {
            "audio": source,
            "response_format": response_format,
        }
        language = _optional_string(
            inputs.get("language"),
            field="language",
            code="audio_asr_language_invalid",
            max_length=32,
        )
        prompt = _optional_string(
            inputs.get("prompt"),
            field="prompt",
            code="audio_asr_prompt_invalid",
            max_length=512,
        )
        if language:
            payload["language"] = language
        if prompt:
            payload["prompt"] = prompt
        timeout_seconds = _timeout_seconds(
            inputs.get("timeout_seconds"),
            deadline,
            code="audio_asr_timeout_invalid",
        )
        request_bounds = {
            **source_bounds,
            "response_format": response_format,
            "language": bool(language),
            "prompt_utf8_bytes": len(prompt.encode("utf-8")) if prompt else 0,
            "payload_bytes": len(_canonical_json_bytes(payload)),
            "timeout_seconds": timeout_seconds,
        }
        return PreparedAudioJSONCall(
            app=self.app,
            payload=payload,
            timeout_seconds=timeout_seconds,
            request_bounds=request_bounds,
            protocol=self.profile,
        )

    async def invoke(
        self,
        application: AudioJSONApplicationClient,
        prepared: PreparedAudioJSONCall,
    ) -> Mapping[str, Any]:
        raw = await application.call_json(
            app=prepared.app,
            payload=prepared.payload,
            content_type=JSON_CONTENT_TYPE,
            timeout_seconds=prepared.timeout_seconds,
        )
        if not isinstance(raw, Mapping):
            raise AudioPromotionProtocolError(
                "audio_asr_response_malformed",
                "ASR application returned a non-object response carrier",
            )
        return {"raw": dict(raw), "request": prepared}

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw, prepared = _raw_and_request(
            result,
            expected=PreparedAudioJSONCall,
            code="audio_asr_response_malformed",
            summary="ASR driver returned a malformed response envelope",
        )
        body = _response_body(
            raw,
            code="audio_asr_response_malformed",
            summary="ASR application returned a malformed response body",
        )
        text = _first_string(body, ("text", "transcript"))
        if not text:
            raise AudioPromotionProtocolError(
                "audio_asr_response_malformed",
                "ASR application returned no transcript text",
            )
        segments = _transcript_segments(body)
        language = _first_string(body, ("language", "detected_language"))
        duration = _optional_number_from(body, ("duration", "duration_seconds"))
        chunks = [dict(segment) for segment in segments]
        return _completed_result(
            driver_id=self.driver_id,
            app=prepared.app,
            protocol=prepared.protocol or AUDIO_ASR_PROFILE,
            raw=raw,
            request_bounds=prepared.request_bounds,
            data={
                "text": text,
                "segments": segments,
                "chunks": chunks,
                "language": language,
                "duration_seconds": duration,
            },
            malformed_code="audio_asr_response_malformed",
        )


class TextToSpeechDriver:
    """Driver for a JSON single-shot text-to-speech app."""

    driver_id = "audio.text-to-speech.single-shot-json@v1"

    def __init__(
        self,
        *,
        app: str = AUDIO_TTS_APPLICATION,
        profile: str = AUDIO_TTS_PROFILE,
    ) -> None:
        self.app = str(app or AUDIO_TTS_APPLICATION)
        self.profile = str(profile or AUDIO_TTS_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedAudioJSONCall:
        text = _non_empty_string(
            inputs.get("text"),
            field="text",
            code="audio_tts_text_invalid",
            max_length=AUDIO_JSON_MAX_TEXT_UTF8_BYTES,
        )
        text_bytes = len(text.encode("utf-8"))
        if text_bytes > AUDIO_JSON_MAX_TEXT_UTF8_BYTES:
            raise AudioPromotionProtocolError(
                "audio_tts_text_invalid",
                "text exceeds the typed TTS JSON safety bound",
            )
        output_format = _non_empty_string(
            inputs.get("output_format", DEFAULT_AUDIO_OUTPUT_FORMAT),
            field="output_format",
            code="audio_tts_output_format_invalid",
            max_length=16,
        ).lstrip(".").lower()
        voice = _optional_string(
            inputs.get("voice"),
            field="voice",
            code="audio_tts_voice_invalid",
            max_length=128,
        )
        sample_rate = _optional_positive_int(
            inputs.get("sample_rate"),
            field="sample_rate",
            code="audio_tts_sample_rate_invalid",
        )
        if self.profile == AUDIO_TTS_KOKORO_PROFILE:
            if output_format not in AUDIO_TTS_KOKORO_OUTPUT_FORMATS:
                raise AudioPromotionProtocolError(
                    "audio_tts_output_format_invalid",
                    "Kokoro output_format must be a catalog-advertised audio format",
                )
            selected_voice = voice or AUDIO_TTS_KOKORO_DEFAULT_VOICE
            if selected_voice not in AUDIO_TTS_KOKORO_VOICES:
                raise AudioPromotionProtocolError(
                    "audio_tts_voice_invalid",
                    "Kokoro voice must be a catalog-advertised native voice or alias",
                )
            if sample_rate is not None:
                raise AudioPromotionProtocolError(
                    "audio_tts_sample_rate_unsupported",
                    "the reviewed OpenAI Kokoro profile does not accept sample_rate",
                )
            payload: dict[str, Any] = {
                "model": AUDIO_TTS_KOKORO_APPLICATION,
                "input": text,
                "voice": selected_voice,
                "response_format": output_format,
            }
        else:
            payload = {"text": text, "format": output_format}
            if voice:
                payload["voice"] = voice
            if sample_rate is not None:
                payload["sample_rate"] = sample_rate
        timeout_seconds = _timeout_seconds(
            inputs.get("timeout_seconds"),
            deadline,
            code="audio_tts_timeout_invalid",
        )
        return PreparedAudioJSONCall(
            app=self.app,
            payload=payload,
            timeout_seconds=timeout_seconds,
            request_bounds={
                "characters": len(text),
                "text_utf8_bytes": text_bytes,
                "voice": str(payload.get("voice") or ""),
                "output_format": output_format,
                "sample_rate": sample_rate,
                "payload_bytes": len(_canonical_json_bytes(payload)),
                "timeout_seconds": timeout_seconds,
            },
            protocol=self.profile,
        )

    async def invoke(
        self,
        application: AudioJSONApplicationClient,
        prepared: PreparedAudioJSONCall,
    ) -> Mapping[str, Any]:
        raw = await application.call_json(
            app=prepared.app,
            payload=prepared.payload,
            content_type=JSON_CONTENT_TYPE,
            timeout_seconds=prepared.timeout_seconds,
        )
        if not isinstance(raw, Mapping):
            raise AudioPromotionProtocolError(
                "audio_tts_response_malformed",
                "TTS application returned a non-object response carrier",
            )
        return {"raw": dict(raw), "request": prepared}

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw, prepared = _raw_and_request(
            result,
            expected=PreparedAudioJSONCall,
            code="audio_tts_response_malformed",
            summary="TTS driver returned a malformed response envelope",
        )
        body = _response_body_or_empty(raw)
        if body is None:
            raise AudioPromotionProtocolError(
                "audio_tts_response_malformed",
                "TTS application returned a malformed response body",
            )
        audio_url = _first_string(
            body,
            ("audio_url", "url", "output_url", "file_url"),
        )
        if audio_url:
            audio_url = _validated_url_output(
                audio_url,
                allowed_schemes={"http", "https"},
                code="audio_tts_response_malformed",
                summary="TTS audio URL must be an http(s) URL",
            )
        audio_base64 = _first_string(
            body,
            ("audio_base64", "b64_json", "base64", "audio"),
        )
        content = raw.get("content")
        if isinstance(content, bytes):
            if len(content) > AUDIO_TTS_MAX_RESPONSE_BYTES:
                raise AudioPromotionProtocolError(
                    "audio_tts_response_too_large",
                    "TTS audio exceeds the response safety bound",
                )
            audio_base64 = audio_base64 or base64.b64encode(content).decode("ascii")
        elif isinstance(content, str) and content:
            if _looks_like_url(content) and not audio_url:
                audio_url = _validated_url_output(
                    content,
                    allowed_schemes={"http", "https"},
                    code="audio_tts_response_malformed",
                    summary="TTS audio URL must be an http(s) URL",
                )
            else:
                audio_base64 = audio_base64 or _validated_base64_output(
                    content,
                    code="audio_tts_response_malformed",
                    summary="TTS audio content base64 must be valid",
                    max_bytes=AUDIO_TTS_MAX_RESPONSE_BYTES,
                )
        if not audio_url and not audio_base64:
            raise AudioPromotionProtocolError(
                "audio_tts_response_malformed",
                "TTS application returned no audio URL or base64 content",
            )
        if audio_base64:
            audio_base64 = _validated_base64_output(
                audio_base64,
                code="audio_tts_response_malformed",
                summary="TTS audio content base64 must be valid",
                max_bytes=AUDIO_TTS_MAX_RESPONSE_BYTES,
            )
        output_format = str(
            prepared.payload.get("response_format")
            or prepared.payload.get("format")
            or DEFAULT_AUDIO_OUTPUT_FORMAT
        )
        content_type = _response_media_type(
            raw,
            body,
            default=("audio/mpeg" if output_format == "mp3" else f"audio/{output_format}"),
        )
        artifact: dict[str, Any]
        if audio_base64:
            audio_bytes = _decode_base64(audio_base64)
            artifact = {
                "kind": "inline_base64",
                "content_type": content_type,
                "bytes": len(audio_bytes),
                "sha256": hashlib.sha256(audio_bytes).hexdigest(),
            }
        else:
            artifact = {
                "kind": "remote_url",
                "content_type": content_type,
                "url": audio_url,
            }
        return _completed_result(
            driver_id=self.driver_id,
            app=prepared.app,
            protocol=prepared.protocol or AUDIO_TTS_PROFILE,
            raw=raw,
            request_bounds=prepared.request_bounds,
            data={
                "text": str(
                    prepared.payload.get("input") or prepared.payload.get("text") or ""
                ),
                "audio_url": audio_url,
                "audio_base64": audio_base64,
                "content_type": content_type,
                "duration_seconds": _optional_number_from(
                    body, ("duration", "duration_seconds")
                ),
                "artifact": artifact,
            },
            response_content_type=content_type,
            malformed_code="audio_tts_response_malformed",
        )


class StemSeparationDriver:
    """Driver for a JSON single-shot audio stem-separation app."""

    driver_id = "audio.stem-separation.single-shot-json@v1"

    def __init__(
        self,
        *,
        app: str = AUDIO_STEM_SEPARATION_APPLICATION,
        profile: str = AUDIO_STEM_SEPARATION_PROFILE,
    ) -> None:
        self.app = str(app or AUDIO_STEM_SEPARATION_APPLICATION)
        self.profile = str(profile or AUDIO_STEM_SEPARATION_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedAudioJSONCall:
        source, source_bounds = _audio_source_payload(inputs, code_prefix="audio_stem")
        stems = _stem_list(inputs.get("stems", DEFAULT_STEMS))
        output_format = _non_empty_string(
            inputs.get("output_format", DEFAULT_AUDIO_OUTPUT_FORMAT),
            field="output_format",
            code="audio_stem_output_format_invalid",
            max_length=16,
        ).lstrip(".").lower()
        payload = {
            "audio": source,
            "stems": stems,
            "format": output_format,
        }
        timeout_seconds = _timeout_seconds(
            inputs.get("timeout_seconds"),
            deadline,
            code="audio_stem_timeout_invalid",
        )
        return PreparedAudioJSONCall(
            app=self.app,
            payload=payload,
            timeout_seconds=timeout_seconds,
            request_bounds={
                **source_bounds,
                "stems": stems,
                "output_format": output_format,
                "payload_bytes": len(_canonical_json_bytes(payload)),
                "timeout_seconds": timeout_seconds,
            },
            protocol=self.profile,
        )

    async def invoke(
        self,
        application: AudioJSONApplicationClient,
        prepared: PreparedAudioJSONCall,
    ) -> Mapping[str, Any]:
        raw = await application.call_json(
            app=prepared.app,
            payload=prepared.payload,
            content_type=JSON_CONTENT_TYPE,
            timeout_seconds=prepared.timeout_seconds,
        )
        if not isinstance(raw, Mapping):
            raise AudioPromotionProtocolError(
                "audio_stem_response_malformed",
                "stem-separation application returned a non-object response carrier",
            )
        return {"raw": dict(raw), "request": prepared}

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw, prepared = _raw_and_request(
            result,
            expected=PreparedAudioJSONCall,
            code="audio_stem_response_malformed",
            summary="stem-separation driver returned a malformed response envelope",
        )
        body = _response_body(
            raw,
            code="audio_stem_response_malformed",
            summary="stem-separation application returned a malformed response body",
        )
        stems_raw = body.get("stems")
        if not isinstance(stems_raw, Mapping):
            stems_raw = body.get("outputs")
        if not isinstance(stems_raw, Mapping) or not stems_raw:
            raise AudioPromotionProtocolError(
                "audio_stem_response_malformed",
                "stem-separation application returned no stems object",
            )
        stems: dict[str, Any] = {}
        for raw_name, value in stems_raw.items():
            name = str(raw_name).strip()
            if not name:
                continue
            stems[name] = _stem_payload(value)
        if not stems:
            raise AudioPromotionProtocolError(
                "audio_stem_response_malformed",
                "stem-separation application returned no usable stem outputs",
            )
        stem_urls = {
            name: str(value["url"])
            for name, value in stems.items()
            if isinstance(value.get("url"), str) and value.get("url")
        }
        content_type = _response_media_type(
            raw,
            body,
            default=f"audio/{prepared.payload['format']}",
        )
        return _completed_result(
            driver_id=self.driver_id,
            app=prepared.app,
            protocol=prepared.protocol or AUDIO_STEM_SEPARATION_PROFILE,
            raw=raw,
            request_bounds=prepared.request_bounds,
            data={
                "stems": stems,
                "stem_urls": stem_urls,
                "stem_names": sorted(stems),
                "content_type": content_type,
            },
            response_content_type=content_type,
            malformed_code="audio_stem_response_malformed",
        )


def gateway_single_shot_audio_driver_ids() -> tuple[str, ...]:
    return (
        SingleShotASRDriver.driver_id,
        TextToSpeechDriver.driver_id,
        StemSeparationDriver.driver_id,
    )


def _audio_source_payload(
    inputs: Mapping[str, Any],
    *,
    code_prefix: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    candidates = {
        "url": _optional_string(
            inputs.get("audio_url"),
            field="audio_url",
            code=f"{code_prefix}_audio_url_invalid",
            max_length=2048,
        ),
        "base64": _optional_base64_string(
            inputs.get("audio_base64"),
            field="audio_base64",
            code=f"{code_prefix}_audio_base64_invalid",
            max_length=AUDIO_JSON_MAX_MEDIA_BYTES * 2,
        ),
        "path": _optional_string(
            inputs.get("audio_path"),
            field="audio_path",
            code=f"{code_prefix}_audio_path_invalid",
            max_length=4096,
        ),
    }
    supplied = [name for name, value in candidates.items() if value]
    if len(supplied) != 1:
        raise AudioPromotionProtocolError(
            f"{code_prefix}_audio_source_invalid",
            "exactly one of audio_url, audio_base64, or audio_path is required",
        )
    if candidates["url"]:
        url = _validated_url_output(
            candidates["url"],
            allowed_schemes={"http", "https"},
            code=f"{code_prefix}_audio_url_invalid",
            summary="audio_url must be an http(s) URL",
        )
        return (
            {"url": url},
            {
                "source_type": "url",
                "media_type": "",
                "audio_bytes": None,
            },
        )
    if candidates["base64"]:
        try:
            decoded = _decode_base64(candidates["base64"])
        except (ValueError, TypeError, binascii.Error) as exc:
            raise AudioPromotionProtocolError(
                f"{code_prefix}_audio_base64_invalid",
                "audio_base64 must be valid base64",
            ) from exc
        _enforce_media_size(decoded, code_prefix=code_prefix)
        media_type = _optional_string(
            inputs.get("media_type"),
            field="media_type",
            code=f"{code_prefix}_media_type_invalid",
            max_length=128,
        )
        payload = {"base64": candidates["base64"]}
        if media_type:
            payload["media_type"] = media_type
        return (
            payload,
            {
                "source_type": "inline_base64",
                "media_type": media_type,
                "audio_bytes": len(decoded),
            },
        )
    path = Path(str(candidates["path"]))
    try:
        audio_bytes = path.read_bytes()
    except OSError as exc:
        raise AudioPromotionProtocolError(
            f"{code_prefix}_audio_path_invalid",
            "audio_path is not a readable local file",
        ) from exc
    _enforce_media_size(audio_bytes, code_prefix=code_prefix)
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return (
        {
            "base64": base64.b64encode(audio_bytes).decode("ascii"),
            "media_type": media_type,
        },
        {
            "source_type": "local_file_base64",
            "media_type": media_type,
            "audio_bytes": len(audio_bytes),
        },
    )


def _enforce_media_size(audio: bytes, *, code_prefix: str) -> None:
    if not audio or len(audio) > AUDIO_JSON_MAX_MEDIA_BYTES:
        raise AudioPromotionProtocolError(
            f"{code_prefix}_audio_size_invalid",
            "audio payload must be non-empty and within the typed JSON safety bound",
        )


def _stem_list(value: Any) -> list[str]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise AudioPromotionProtocolError(
            "audio_stem_stems_invalid", "stems must be a list of non-empty strings"
        )
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        stem = _non_empty_string(
            item,
            field="stems",
            code="audio_stem_stems_invalid",
            max_length=64,
        ).lower()
        if stem not in seen:
            seen.add(stem)
            result.append(stem)
    if not result:
        raise AudioPromotionProtocolError(
            "audio_stem_stems_invalid", "stems must include at least one stem name"
        )
    return result


def _stem_payload(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        stripped = _strip_url_string(value)
        if _looks_like_url(stripped):
            return {
                "url": _validated_url_output(
                    stripped,
                    allowed_schemes={"http", "https", "ipfs", "ar"},
                    code="audio_stem_response_malformed",
                    summary="stem output URL must be http(s), ipfs, or ar",
                )
            }
        return {
            "audio_base64": _validated_base64_output(
                stripped,
                code="audio_stem_response_malformed",
                summary="stem output base64 must be valid",
            )
        }
    if not isinstance(value, Mapping):
        raise AudioPromotionProtocolError(
            "audio_stem_response_malformed",
            "stem output must be an object, URL, or base64 string",
        )
    url = _first_string(value, ("url", "audio_url", "output_url", "file_url"))
    audio_base64 = _first_string(value, ("audio_base64", "base64", "b64_json"))
    if not url and not audio_base64:
        raise AudioPromotionProtocolError(
            "audio_stem_response_malformed",
            "stem output omitted URL or base64 content",
        )
    result: dict[str, Any] = {}
    if url:
        result["url"] = _validated_url_output(
            url,
            allowed_schemes={"http", "https", "ipfs", "ar"},
            code="audio_stem_response_malformed",
            summary="stem output URL must be http(s), ipfs, or ar",
        )
    if audio_base64:
        result["audio_base64"] = _validated_base64_output(
            audio_base64,
            code="audio_stem_response_malformed",
            summary="stem output base64 must be valid",
        )
    content_type = _first_string(value, ("content_type", "mime_type"))
    if content_type:
        result["content_type"] = content_type
    return result


def _raw_and_request(
    result: Mapping[str, Any],
    *,
    expected: type[PreparedAudioJSONCall],
    code: str,
    summary: str,
) -> tuple[Mapping[str, Any], PreparedAudioJSONCall]:
    raw = result.get("raw")
    prepared = result.get("request")
    if not isinstance(raw, Mapping) or not isinstance(prepared, expected):
        raise AudioPromotionProtocolError(code, summary)
    return raw, prepared


def _response_body(raw: Mapping[str, Any], *, code: str, summary: str) -> Mapping[str, Any]:
    data = raw.get("data")
    if isinstance(data, Mapping):
        return data
    carrier_keys = {"data", "content", "content_type"}
    if not carrier_keys.intersection(raw):
        return raw
    raise AudioPromotionProtocolError(code, summary)


def _response_body_or_empty(raw: Mapping[str, Any]) -> Mapping[str, Any] | None:
    data = raw.get("data")
    if isinstance(data, Mapping):
        return data
    carrier_keys = {"data", "content", "content_type"}
    if not carrier_keys.intersection(raw):
        return raw
    if isinstance(raw.get("content"), (bytes, str)):
        return {}
    return None


def _completed_result(
    *,
    driver_id: str,
    app: str,
    protocol: str,
    raw: Mapping[str, Any],
    request_bounds: Mapping[str, Any],
    data: Mapping[str, Any],
    response_content_type: str = JSON_CONTENT_TYPE,
    malformed_code: str,
) -> Mapping[str, Any]:
    response_bytes, content_encoding = _response_hash_bytes(
        raw,
        code=malformed_code,
    )
    provider_metadata: dict[str, Any] = {
        "driver_id": driver_id,
        "application": app,
        "protocol": protocol,
        "request_bounds": dict(request_bounds),
        "response_content_type": response_content_type,
        "response_sha256": hashlib.sha256(response_bytes).hexdigest(),
        "operation_count": 1,
    }
    if content_encoding is not None:
        provider_metadata["content_encoding"] = content_encoding
    transport_metadata = _safe_tts_transport_metadata(raw.get("provider_metadata"))
    actual_units = transport_metadata.get("actual_units")
    if isinstance(actual_units, int) and actual_units >= 0:
        provider_metadata["actual_units"] = actual_units
    job_id = transport_metadata.get("job_id")
    if isinstance(job_id, str) and job_id:
        provider_metadata["job_ids"] = [job_id]
    work_id = transport_metadata.get("work_id")
    if isinstance(work_id, str) and work_id:
        provider_metadata["work_ids"] = [work_id]
    return {
        "status": "completed",
        "data": dict(data),
        "usage": _safe_audio_usage(raw.get("usage")),
        "events": [],
        "provider_metadata": provider_metadata,
    }


def _transcript_segments(body: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_segments = body.get("segments")
    if raw_segments is None:
        raw_segments = body.get("chunks")
    if raw_segments is None:
        return []
    if not isinstance(raw_segments, list):
        raise AudioPromotionProtocolError(
            "audio_asr_response_malformed",
            "ASR transcript segments must be a list",
        )
    segments: list[dict[str, Any]] = []
    for item in raw_segments:
        if not isinstance(item, Mapping):
            raise AudioPromotionProtocolError(
                "audio_asr_response_malformed",
                "ASR transcript segment must be an object",
            )
        text = _first_string(item, ("text", "transcript"))
        start = _optional_number_from(item, ("start", "start_seconds", "start_time"))
        end = _optional_number_from(item, ("end", "end_seconds", "end_time"))
        if end is None and start is not None:
            duration = _optional_number_from(item, ("duration", "duration_seconds"))
            if duration is not None:
                end = start + duration
        if not text or start is None or end is None or end <= start:
            raise AudioPromotionProtocolError(
                "audio_asr_response_malformed",
                "ASR transcript segment omitted text or valid timing",
            )
        segment = {
            "text": text,
            "start": float(start),
            "end": float(end),
        }
        language = _first_string(item, ("language",))
        if language:
            segment["language"] = language
        segments.append(segment)
    return segments


def _first_string(value: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _optional_string(
    value: Any,
    *,
    field: str,
    code: str,
    max_length: int,
) -> str:
    if value is None:
        return ""
    return _non_empty_string(value, field=field, code=code, max_length=max_length)


def _optional_base64_string(
    value: Any,
    *,
    field: str,
    code: str,
    max_length: int,
) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise AudioPromotionProtocolError(code, f"{field} must be a base64 string")
    compact = _compact_base64(value)
    if not compact or len(compact) > max_length:
        raise AudioPromotionProtocolError(code, f"{field} must be a base64 string")
    return compact


def _non_empty_string(
    value: Any,
    *,
    field: str,
    code: str,
    max_length: int,
) -> str:
    if not isinstance(value, str):
        raise AudioPromotionProtocolError(code, f"{field} must be a non-empty string")
    stripped = value.strip()
    if not stripped or len(stripped) > max_length:
        raise AudioPromotionProtocolError(code, f"{field} must be a non-empty string")
    if any(character in stripped for character in "\r\n\t"):
        raise AudioPromotionProtocolError(code, f"{field} contains control characters")
    return stripped


def _optional_positive_int(value: Any, *, field: str, code: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise AudioPromotionProtocolError(code, f"{field} must be a positive integer")
    return value


def _optional_number_from(value: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for key in keys:
        raw = value.get(key)
        if isinstance(raw, bool) or raw is None:
            continue
        if not isinstance(raw, (int, float)):
            continue
        parsed = float(raw)
        if math.isfinite(parsed):
            return parsed
    return None


def _timeout_seconds(value: Any, deadline: float, *, code: str) -> float:
    remaining = max(0.001, deadline - time.monotonic())
    if value is None:
        return remaining
    if isinstance(value, bool):
        raise AudioPromotionProtocolError(code, "timeout_seconds must be positive")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise AudioPromotionProtocolError(
            code, "timeout_seconds must be positive"
        ) from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise AudioPromotionProtocolError(code, "timeout_seconds must be positive")
    return max(0.001, min(parsed, remaining))


def _response_media_type(
    raw: Mapping[str, Any],
    body: Mapping[str, Any],
    *,
    default: str,
) -> str:
    for key in ("content_type", "mime_type"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raw_content_type = raw.get("content_type")
    if isinstance(raw_content_type, str) and raw_content_type.strip():
        parsed = raw_content_type.strip()
        if parsed.lower().split(";", 1)[0].strip() != JSON_CONTENT_TYPE:
            return parsed
    return default


def _canonical_json_bytes(value: Mapping[str, Any]) -> bytes:
    try:
        return json.dumps(
            value,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise AudioPromotionProtocolError(
            "audio_response_malformed",
            "audio application returned a non-JSON-encodable response",
        ) from exc


def _response_hash_bytes(
    raw: Mapping[str, Any],
    *,
    code: str,
) -> tuple[bytes, str | None]:
    content = raw.get("content")
    data = raw.get("data")
    if isinstance(content, bytes):
        return content, "base64"
    if isinstance(content, str):
        if content or not isinstance(data, Mapping):
            return content.encode("utf-8"), "utf-8"
    value = data if isinstance(data, Mapping) else raw
    try:
        return _canonical_json_bytes(value), None
    except AudioPromotionProtocolError as exc:
        raise AudioPromotionProtocolError(
            code,
            "audio application returned a non-JSON-encodable response",
        ) from exc


def _looks_like_url(value: str) -> bool:
    return bool(
        _normalized_url(value, allowed_schemes={"http", "https", "ipfs", "ar"})
    )


def _strip_url_string(value: str) -> str:
    return value.strip()


def _validated_url_output(
    value: str,
    *,
    allowed_schemes: set[str],
    code: str,
    summary: str,
) -> str:
    normalized = _normalized_url(value, allowed_schemes=allowed_schemes)
    if normalized:
        return normalized
    raise AudioPromotionProtocolError(code, summary)


def _normalized_url(value: str, *, allowed_schemes: set[str]) -> str:
    normalized = _strip_url_string(value)
    if not normalized or _contains_control_character(normalized):
        return ""
    try:
        parsed = urlsplit(normalized)
    except ValueError:
        return ""
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        return ""
    if scheme in {"http", "https"}:
        return normalized if parsed.netloc else ""
    if scheme in {"ipfs", "ar"}:
        return normalized if parsed.path or parsed.netloc else ""
    return ""


def _contains_control_character(value: str) -> bool:
    return any(unicodedata.category(character) == "Cc" for character in value)


def _compact_base64(value: str) -> str:
    return "".join(value.split())


def _decode_base64(value: str) -> bytes:
    return base64.b64decode(_compact_base64(value), validate=True)


def _validated_base64_output(
    value: str,
    *,
    code: str,
    summary: str,
    max_bytes: int | None = None,
) -> str:
    compact = _compact_base64(value)
    try:
        decoded = _decode_base64(compact)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise AudioPromotionProtocolError(
            code,
            summary,
        ) from exc
    if not decoded:
        raise AudioPromotionProtocolError(
            code,
            summary,
        )
    if max_bytes is not None and len(decoded) > max_bytes:
        raise AudioPromotionProtocolError(
            "audio_tts_response_too_large",
            "TTS audio exceeds the response safety bound",
        )
    return compact


def _safe_audio_usage(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    allowed = {"characters", "work_units", "work_unit"}
    return {str(key): nested for key, nested in value.items() if key in allowed}


def _safe_tts_transport_metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    allowed = {
        "actual_units",
        "capability",
        "catalog_verified",
        "endpoint_protocol",
        "estimated_units",
        "interaction_mode",
        "job_id",
        "lifecycle_response_sha256",
        "offering",
        "price_per_work_unit_wei",
        "work_id",
        "work_unit",
    }
    return {str(key): nested for key, nested in value.items() if key in allowed}


__all__ = [
    "AUDIO_ASR_APPLICATION",
    "AUDIO_ASR_CAPABILITY",
    "AUDIO_ASR_PROFILE",
    "AUDIO_STEM_SEPARATION_APPLICATION",
    "AUDIO_STEM_SEPARATION_CAPABILITY",
    "AUDIO_STEM_SEPARATION_PROFILE",
    "AUDIO_TTS_APPLICATION",
    "AUDIO_TTS_CAPABILITY",
    "AUDIO_TTS_KOKORO_APPLICATION",
    "AUDIO_TTS_KOKORO_DEFAULT_VOICE",
    "AUDIO_TTS_KOKORO_OUTPUT_FORMATS",
    "AUDIO_TTS_KOKORO_PROFILE",
    "AUDIO_TTS_KOKORO_VOICES",
    "AUDIO_TTS_MAX_RESPONSE_BYTES",
    "AUDIO_TTS_PROFILE",
    "AudioJSONApplicationClient",
    "AudioPromotionProtocolError",
    "PreparedAudioJSONCall",
    "SingleShotASRDriver",
    "StemSeparationDriver",
    "TextToSpeechDriver",
    "gateway_single_shot_audio_driver_ids",
]
