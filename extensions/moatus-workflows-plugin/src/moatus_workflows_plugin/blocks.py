"""Stock Roboflow block wrappers for the external Moatus extension."""

from __future__ import annotations

from typing import Any, List, Literal, Mapping, Optional, Type, Union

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
from pydantic import ConfigDict, Field

from .drivers import (
    AUDIO_DIARIZED_BATCH_CAPABILITY,
    AUDIO_DIARIZED_BATCH_PROFILE,
    AUDIO_DIARIZED_STREAM_CAPABILITY,
    AUDIO_DIARIZED_STREAM_PROFILE,
    MOATUS_AUDIO_DIARIZED_BATCH_APP,
    MOATUS_AUDIO_DIARIZED_STREAM_APP,
)


AUDIO_DIARIZED_STREAM_BLOCK_TYPE = (
    "moatus_workflows_plugin/audio_diarized_transcription_stream@v1"
)
AUDIO_DIARIZED_BATCH_BLOCK_TYPE = (
    "moatus_workflows_plugin/audio_diarized_transcribe@v1"
)


class MoatusAudioDiarizedTranscriptionStreamManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for documented PCM16 streaming transcription."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Moatus Audio Diarized Transcription Stream",
            "version": "v1",
            "short_description": (
                "Stream bounded PCM16 audio through the source-documented "
                "diarized transcription WebSocket protocol."
            ),
            "long_description": (
                "The driver owns binary PCM16 framing, JSON finish control, "
                "event validation, and transcript normalization. The advertised "
                "Moatus Gateway binding remains explicitly unverified."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "moatus",
                "audio",
                "transcription",
                "diarization",
                "websocket",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-waveform-lines",
                "blockPriority": 30,
            },
            "capability": {
                "task": AUDIO_DIARIZED_STREAM_CAPABILITY,
                "offering": MOATUS_AUDIO_DIARIZED_STREAM_APP,
                "application": MOATUS_AUDIO_DIARIZED_STREAM_APP,
                "api_profile": AUDIO_DIARIZED_STREAM_PROFILE,
                "transport": "gateway-sdk-reserved-websocket",
                "execution_mode": "persistent_bounded",
                "price_unit": "seconds",
                "verification_status": "unverified",
                "catalog_only": True,
            },
        }
    )

    type: Literal[
        "moatus_workflows_plugin/audio_diarized_transcription_stream@v1"
    ]
    pcm16_base64: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Little-endian 16 kHz mono int16 PCM encoded as base64."
    )
    stream_key: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Optional safe stream key mapped to the runner's session_id query.",
    )
    frame_bytes: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=2560,
        ge=2,
        le=1048576,
        description="Even byte count per binary WebSocket frame.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-protocol timeout cap.")
    language: Optional[str] = Field(
        default=None,
        description="Optional streaming language; the reviewed runner currently supports only 'en'.",
    )
    preset: Optional[str] = Field(
        default=None,
        description="Optional diarization preset; the reviewed runner currently supports only 'meeting'.",
    )
    max_speakers: Optional[int] = Field(
        default=None,
        ge=1,
        le=4,
        description="Optional streaming Sortformer speaker upper bound (1 through 4).",
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="segments", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="speakers", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="events", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="session_id", kind=[STRING_KIND]),
            OutputDefinition(name="duration_seconds", kind=[FLOAT_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires a Gateway SDK reservation and the documented application WebSocket",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class MoatusAudioDiarizedTranscribeManifest(WorkflowBlockManifest):
    """Manifest for a known multipart API that is intentionally non-executable."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Moatus Audio Diarized Transcribe",
            "version": "v1",
            "short_description": (
                "Declare the documented diarized batch transcription capability; "
                "Gateway SDK execution currently fails closed."
            ),
            "long_description": (
                "The runner's multipart fields are source documented. The public "
                "Gateway SDK has no paid multipart runner-call contract, so this "
                "block reports an actionable compatibility failure before SDK I/O."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "moatus",
                "audio",
                "transcription",
                "diarization",
                "multipart",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-file-audio",
                "blockPriority": 31,
            },
            "capability": {
                "task": AUDIO_DIARIZED_BATCH_CAPABILITY,
                "offering": MOATUS_AUDIO_DIARIZED_BATCH_APP,
                "application": MOATUS_AUDIO_DIARIZED_BATCH_APP,
                "api_profile": AUDIO_DIARIZED_BATCH_PROFILE,
                "transport": "gateway-sdk-multipart-unavailable",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "verification_status": "unverified",
                "catalog_only": True,
            },
        }
    )

    type: Literal["moatus_workflows_plugin/audio_diarized_transcribe@v1"]
    audio_base64: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Bounded audio file content encoded as base64."
    )
    filename: Union[Selector(kind=[STRING_KIND]), str] = Field(default="audio.wav")
    content_type: Union[Selector(kind=[STRING_KIND]), str] = Field(default="audio/wav")
    model: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="nemo-diarized-transcription-meeting-v0"
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0)

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="segments", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="speakers", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "public Gateway SDK multipart execution is unavailable",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class _RuntimeCapabilityBlock(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    def _execute(self, capability_id: str, inputs: Mapping[str, Any]) -> Mapping[str, Any]:
        execute = getattr(self._runtime, "execute_capability", None)
        if not callable(execute):
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Moatus capability block requires an injected LivepeerRuntime",
            )
        from livepeer_roboflow.runtime import run_async_sync

        result = run_async_sync(execute(capability_id, inputs))
        if not isinstance(result, Mapping):
            raise RuntimeError("Moatus capability runtime returned a non-object result")
        return result


class MoatusAudioDiarizedTranscriptionStreamV1(_RuntimeCapabilityBlock):
    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return MoatusAudioDiarizedTranscriptionStreamManifest

    def run(
        self,
        pcm16_base64: str,
        stream_key: str = "",
        frame_bytes: int = 2560,
        timeout_seconds: float | int | None = None,
        language: str | None = None,
        preset: str | None = None,
        max_speakers: int | None = None,
    ) -> BlockResult:
        result = self._execute(
            AUDIO_DIARIZED_STREAM_CAPABILITY,
            {
                "pcm16_base64": pcm16_base64,
                "stream_key": stream_key,
                "frame_bytes": frame_bytes,
                "timeout_seconds": timeout_seconds,
                "language": language,
                "preset": preset,
                "max_speakers": max_speakers,
            },
        )
        data = _completed_data(result, capability="streaming transcription")
        events = data.get("events")
        if not isinstance(events, list):
            raise RuntimeError("streaming transcription result omitted events")
        return {
            "text": str(data.get("text") or ""),
            "segments": list(data.get("segments") or []),
            "speakers": list(data.get("speakers") or []),
            "events": events,
            "session_id": str(data.get("session_id") or ""),
            "duration_seconds": float(data.get("duration_seconds") or 0.0),
            "result": dict(result),
        }


class MoatusAudioDiarizedTranscribeV1(_RuntimeCapabilityBlock):
    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return MoatusAudioDiarizedTranscribeManifest

    def run(
        self,
        audio_base64: str,
        filename: str = "audio.wav",
        content_type: str = "audio/wav",
        model: str = "nemo-diarized-transcription-meeting-v0",
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        result = self._execute(
            AUDIO_DIARIZED_BATCH_CAPABILITY,
            {
                "audio_base64": audio_base64,
                "filename": filename,
                "content_type": content_type,
                "model": model,
                "timeout_seconds": timeout_seconds,
            },
        )
        data = _completed_data(result, capability="batch transcription")
        return {
            "text": str(data.get("text") or ""),
            "segments": list(data.get("segments") or []),
            "speakers": list(data.get("speakers") or []),
            "result": dict(result),
        }


def _completed_data(result: Mapping[str, Any], *, capability: str) -> Mapping[str, Any]:
    if result.get("status") != "completed" or not isinstance(result.get("data"), Mapping):
        raise RuntimeError(f"{capability} operation did not complete")
    return result["data"]


__all__ = [
    "AUDIO_DIARIZED_BATCH_BLOCK_TYPE",
    "AUDIO_DIARIZED_STREAM_BLOCK_TYPE",
    "MoatusAudioDiarizedTranscribeManifest",
    "MoatusAudioDiarizedTranscribeV1",
    "MoatusAudioDiarizedTranscriptionStreamManifest",
    "MoatusAudioDiarizedTranscriptionStreamV1",
]
