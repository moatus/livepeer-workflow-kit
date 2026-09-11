"""Typed promoted audio task blocks backed by advertised Gateway apps."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Mapping, Optional, Type, Union

from pydantic import ConfigDict, Field

try:
    from inference.core.workflows.execution_engine.entities.base import OutputDefinition
    from inference.core.workflows.execution_engine.entities.types import (
        DICTIONARY_KIND,
        FLOAT_KIND,
        INTEGER_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        Selector,
    )
    from inference.core.workflows.prototypes.block import (
        AirGappedAvailability,
        BlockResult,
        WorkflowBlock,
        WorkflowBlockManifest,
    )
except ModuleNotFoundError:  # pragma: no cover - lightweight authoring path
    from .block import (
        DICTIONARY_KIND,
        FLOAT_KIND,
        INTEGER_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        AirGappedAvailability,
        BlockResult,
        OutputDefinition,
        Selector,
        WorkflowBlock,
        WorkflowBlockManifest,
    )


AUDIO_ASR_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_audio_asr@v1"
AUDIO_TTS_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_text_to_speech@v1"
AUDIO_STEM_SEPARATION_BLOCK_TYPE = (
    "roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1"
)
AUDIO_ASR_CAPABILITY_ID = "audio.asr"
AUDIO_TTS_CAPABILITY_ID = "audio.text_to_speech"
AUDIO_STEM_SEPARATION_CAPABILITY_ID = "audio.stem_separation"


class LivepeerAudioASRManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for single-shot ASR."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Audio ASR",
            "version": "v1",
            "short_description": "Transcribe one audio asset through a typed single-shot ASR app.",
            "long_description": (
                "Promoted typed block for the whisper-large-v3-asr family. The "
                "driver owns audio JSON encoding and transcript normalization; "
                "provider selection remains a run option."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "audio", "asr", "transcription", "whisper"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-waveform-lines",
                "blockPriority": 12,
            },
            "capability": {
                "task": "audio.asr",
                "offering": "whisper-large-v3-asr",
                "application": "whisper-large-v3-asr",
                "api_profile": "livepeer.audio-asr.single-shot-json@v1",
                "transport": "gateway-sdk-json",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "catalog_only": True,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_audio_asr@v1"]
    audio_path: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional local audio path. Exactly one audio source is required.",
    )
    audio_url: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional remote http(s) audio URL. Exactly one audio source is required.",
    )
    audio_base64: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional base64 audio content up to 10 MB decoded. Exactly one audio source is required.",
    )
    media_type: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional media type for audio_base64.",
    )
    language: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional requested language hint.",
    )
    prompt: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional ASR prompt/context hint.",
    )
    response_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="verbose_json",
        description="ASR response format; verbose_json gives trim-friendly segments.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-call timeout cap.")

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="segments", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="chunks", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="language", kind=[STRING_KIND]),
            OutputDefinition(name="duration_seconds", kind=[FLOAT_KIND]),
            OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires gateway_sdk execution against an advertised ASR application",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerTextToSpeechManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for single-shot TTS."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Text To Speech",
            "version": "v1",
            "short_description": "Synthesize speech audio from text through a typed TTS app.",
            "long_description": (
                "Typed text-to-speech over provider-compatible reviewed profiles. "
                "The driver owns profile-specific request encoding, bounded binary "
                "audio normalization, and artifact metadata."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "audio", "tts", "text-to-speech"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-volume-high",
                "blockPriority": 13,
            },
            "capability": {
                "task": "audio.text_to_speech",
                "offering": "provider-selected-reviewed-profile",
                "application": "provider-selected-reviewed-profile",
                "api_profile": "provider-selected",
                "transport": "profile-selected",
                "execution_mode": "single_shot",
                "price_unit": "profile-selected",
                "catalog_only": False,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_text_to_speech@v1"]
    text: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Text to synthesize into speech audio."
    )
    voice: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional reviewed voice/style name; the selected profile may supply a default.",
    )
    output_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="wav",
        description="Requested audio format supported by the selected profile.",
    )
    sample_rate: Union[Selector(kind=[INTEGER_KIND]), int, None] = Field(
        default=None,
        description="Optional requested output sample rate.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-call timeout cap.")

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="audio_url", kind=[STRING_KIND]),
            OutputDefinition(name="audio_base64", kind=[STRING_KIND]),
            OutputDefinition(name="content_type", kind=[STRING_KIND]),
            OutputDefinition(name="duration_seconds", kind=[FLOAT_KIND]),
            OutputDefinition(name="artifact", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires endpoint or gateway_sdk execution against a reviewed TTS profile",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerAudioStemSeparationManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for single-shot stem separation."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Audio Stem Separation",
            "version": "v1",
            "short_description": "Split one audio asset into named stems.",
            "long_description": (
                "Promoted typed block for demucs-stem-split. The driver owns "
                "audio JSON encoding and normalized stem output shaping."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "audio", "stem", "demucs", "separation"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-sliders",
                "blockPriority": 14,
            },
            "capability": {
                "task": "audio.stem_separation",
                "offering": "demucs-stem-split",
                "application": "demucs-stem-split",
                "api_profile": "livepeer.audio-stem-separation.single-shot-json@v1",
                "transport": "gateway-sdk-json",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "catalog_only": True,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1"]
    audio_path: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional local audio path. Exactly one audio source is required.",
    )
    audio_url: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional remote http(s) audio URL. Exactly one audio source is required.",
    )
    audio_base64: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional base64 audio content up to 10 MB decoded. Exactly one audio source is required.",
    )
    media_type: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional media type for audio_base64.",
    )
    stems: Union[Selector(kind=[LIST_OF_VALUES_KIND]), List[str]] = Field(
        default_factory=lambda: ["vocals", "drums", "bass", "other"],
        description="Requested stem names.",
    )
    output_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="wav",
        description="Requested audio format for separated stems.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-call timeout cap.")

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="stems", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="stem_urls", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="stem_names", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="content_type", kind=[STRING_KIND]),
            OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires gateway_sdk execution against an advertised stem-separation application",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerAudioASRV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerAudioASRManifest

    def run(
        self,
        audio_path: str | None = None,
        audio_url: str | None = None,
        audio_base64: str | None = None,
        media_type: str | None = None,
        language: str | None = None,
        prompt: str | None = None,
        response_format: str = "verbose_json",
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        result = _execute_capability(
            self._runtime,
            AUDIO_ASR_CAPABILITY_ID,
            {
                "audio_path": audio_path,
                "audio_url": audio_url,
                "audio_base64": audio_base64,
                "media_type": media_type,
                "language": language,
                "prompt": prompt,
                "response_format": response_format,
                "timeout_seconds": timeout_seconds,
            },
            capability="audio ASR",
        )
        data = _completed_data(result, capability="audio ASR")
        return {
            "text": data.get("text", ""),
            "segments": data.get("segments", []),
            "chunks": data.get("chunks", []),
            "language": data.get("language", ""),
            "duration_seconds": float(data.get("duration_seconds") or 0.0),
            "provider_metadata": result["provider_metadata"],
            "result": result,
        }


class LivepeerTextToSpeechV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerTextToSpeechManifest

    def run(
        self,
        text: str,
        voice: str | None = None,
        output_format: str = "wav",
        sample_rate: int | None = None,
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        result = _execute_capability(
            self._runtime,
            AUDIO_TTS_CAPABILITY_ID,
            {
                "text": text,
                "voice": voice,
                "output_format": output_format,
                "sample_rate": sample_rate,
                "timeout_seconds": timeout_seconds,
            },
            capability="text to speech",
        )
        data = _completed_data(result, capability="text to speech")
        return {
            "audio_url": data.get("audio_url", ""),
            "audio_base64": data.get("audio_base64", ""),
            "content_type": data.get("content_type", ""),
            "duration_seconds": float(data.get("duration_seconds") or 0.0),
            "artifact": data.get("artifact", {}),
            "provider_metadata": result["provider_metadata"],
            "result": result,
        }


class LivepeerAudioStemSeparationV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerAudioStemSeparationManifest

    def run(
        self,
        audio_path: str | None = None,
        audio_url: str | None = None,
        audio_base64: str | None = None,
        media_type: str | None = None,
        stems: List[str] | None = None,
        output_format: str = "wav",
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        result = _execute_capability(
            self._runtime,
            AUDIO_STEM_SEPARATION_CAPABILITY_ID,
            {
                "audio_path": audio_path,
                "audio_url": audio_url,
                "audio_base64": audio_base64,
                "media_type": media_type,
                "stems": stems or ["vocals", "drums", "bass", "other"],
                "output_format": output_format,
                "timeout_seconds": timeout_seconds,
            },
            capability="audio stem separation",
        )
        data = _completed_data(result, capability="audio stem separation")
        return {
            "stems": data.get("stems", {}),
            "stem_urls": data.get("stem_urls", {}),
            "stem_names": data.get("stem_names", []),
            "content_type": data.get("content_type", ""),
            "provider_metadata": result["provider_metadata"],
            "result": result,
        }


def _execute_capability(
    runtime: Any,
    capability_id: str,
    inputs: Mapping[str, Any],
    *,
    capability: str,
) -> Dict[str, Any]:
    if runtime is None or not callable(getattr(runtime, "execute_capability", None)):
        from livepeer_roboflow.finite_workflow import FiniteWorkflowError

        raise FiniteWorkflowError(
            "livepeer_runtime_missing",
            f"Livepeer {capability} requires an injected LivepeerRuntime",
        )
    from livepeer_roboflow.runtime import run_async_sync

    result = run_async_sync(runtime.execute_capability(capability_id, inputs))
    if not isinstance(result, dict):
        raise RuntimeError(f"{capability} runtime returned a non-object result")
    return result


def _completed_data(result: Mapping[str, Any], *, capability: str) -> Mapping[str, Any]:
    if result.get("status") != "completed":
        from livepeer_roboflow.finite_workflow import FiniteWorkflowError

        data = result.get("data")
        code = data.get("code") if isinstance(data, dict) else None
        summary = data.get("error") if isinstance(data, dict) else None
        raise FiniteWorkflowError(
            str(code or "audio_promotion_failed"),
            str(summary or f"{capability} operation failed"),
        )
    data = result.get("data")
    metadata = result.get("provider_metadata")
    if not isinstance(data, Mapping) or not isinstance(metadata, Mapping):
        raise RuntimeError(f"{capability} result omitted normalized data")
    return data


__all__ = [
    "AUDIO_ASR_BLOCK_TYPE",
    "AUDIO_STEM_SEPARATION_BLOCK_TYPE",
    "AUDIO_TTS_BLOCK_TYPE",
    "LivepeerAudioASRManifest",
    "LivepeerAudioASRV1",
    "LivepeerAudioStemSeparationManifest",
    "LivepeerAudioStemSeparationV1",
    "LivepeerTextToSpeechManifest",
    "LivepeerTextToSpeechV1",
]
