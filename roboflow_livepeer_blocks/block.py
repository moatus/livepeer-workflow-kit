"""Roboflow workflow block for Livepeer audio transcription."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Optional, Type, Union

from pydantic import BaseModel, ConfigDict, Field

try:
    from inference.core.workflows.execution_engine.entities.base import OutputDefinition
    from inference.core.workflows.execution_engine.entities.types import (
        DICTIONARY_KIND,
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
except ModuleNotFoundError:
    DICTIONARY_KIND = "Dictionary"
    INTEGER_KIND = "Integer"
    LIST_OF_VALUES_KIND = "List"
    STRING_KIND = "String"
    BlockResult = dict[str, Any]

    @dataclass(frozen=True)
    class OutputDefinition:
        name: str
        kind: list[str]

    @dataclass(frozen=True)
    class AirGappedAvailability:
        available: bool
        reason: str

    class WorkflowBlock:
        @classmethod
        def get_init_parameters(cls) -> List[str]:
            return []

    class WorkflowBlockManifest(BaseModel):
        pass

    def Selector(kind: list[str]) -> type[Any]:
        del kind
        return Any

from .client import (
    DEFAULT_CAPABILITY,
    DEFAULT_OFFERING,
    DEFAULT_RESPONSE_FORMAT,
    LivepeerOpenClearinghouseClient,
)
from .config import DEFAULT_OPEN_CLEARINGHOUSE_URL


TRANSCRIBE_LONG_DESCRIPTION = """
Transcribe a local audio file through the injected Livepeer runtime.
The Gateway application and its wire protocol come from the capability
bundle's reviewed interface profile, not from this block's inputs. The block
does not construct providers or clients; provider selection belongs to the
`livepeer-roboflow run` command.
"""


class LivepeerAudioTranscribeManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Audio Transcribe",
            "version": "v1",
            "short_description": "Transcribe local audio via Livepeer.",
            "long_description": TRANSCRIBE_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "audio",
                "transcription",
                "whisper",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-waveform-lines",
                "blockPriority": 5,
            },
        }
    )

    type: Literal[
        "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1",
        "LivepeerAudioTranscribe",
    ]
    audio_path: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Local path to the audio file to transcribe.",
        examples=["/tmp/audio.mp3", "$inputs.audio_path"],
    )
    chunk_size_seconds: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=10,
        description="Chunk size in seconds for local audio splitting.",
        examples=[10],
    )
    offering: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=DEFAULT_OFFERING,
        description=(
            "Offering/model label forwarded to the provider as request metadata. "
            "This does NOT select the Gateway application: the application and its "
            "wire protocol come from the capability bundle's reviewed interface "
            "profile. Use describe-block to see the bound profile."
        ),
        examples=[DEFAULT_OFFERING],
    )
    capability: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=DEFAULT_CAPABILITY,
        description=(
            "Capability label forwarded to the provider as request metadata. "
            "This does NOT select the Gateway application; see `offering`."
        ),
        examples=[DEFAULT_CAPABILITY],
    )
    response_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=DEFAULT_RESPONSE_FORMAT,
        description="Broker transcription response format.",
        examples=[DEFAULT_RESPONSE_FORMAT],
    )
    max_total_units_per_chunk: Optional[int] = Field(
        default=None,
        description="Optional max_total_units override for each opened chunk job.",
        examples=[20],
    )
    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="chunks", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(available=False, reason="requires_internet")

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerAudioTranscribeV1(WorkflowBlock):
    def __init__(
        self,
        api_key: Optional[str],
        base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        client_cls: Type[LivepeerOpenClearinghouseClient] = LivepeerOpenClearinghouseClient,
        capability_adapter: Any = None,
        livepeer_runtime: Any = None,
    ) -> None:
        del api_key, base_url, client_cls, capability_adapter
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["api_key", "base_url", "livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerAudioTranscribeManifest

    def run(
        self,
        audio_path: str,
        chunk_size_seconds: int = 10,
        offering: str = DEFAULT_OFFERING,
        capability: str = DEFAULT_CAPABILITY,
        response_format: str = DEFAULT_RESPONSE_FORMAT,
        max_total_units_per_chunk: Optional[int] = None,
        provider: str = "endpoint",
    ) -> BlockResult:
        if self._runtime is None:
            self._raise_missing_runtime()
        execute_capability = getattr(self._runtime, "execute_capability", None)
        if not callable(execute_capability):
            self._raise_missing_runtime()
        if str(provider or "").strip() not in {"", "endpoint"}:
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "workflow_provider_field_forbidden",
                "Livepeer provider selection is a run option, not an audio block input",
            )
        from livepeer_roboflow.runtime import run_async_sync

        result = run_async_sync(
            execute_capability(
                "audio.transcription",
                {
                    "audio_path": audio_path,
                    "chunk_size_seconds": chunk_size_seconds,
                    "capability": capability,
                    "offering": offering,
                    "response_format": response_format,
                    "max_total_units_per_chunk": max_total_units_per_chunk,
                },
            )
        )
        return self._project_runtime_result(result)

    @staticmethod
    def _raise_missing_runtime() -> None:
        from livepeer_roboflow.finite_workflow import FiniteWorkflowError

        raise FiniteWorkflowError(
            "livepeer_runtime_missing",
            "Livepeer audio transcription requires an injected LivepeerRuntime",
        )

    @staticmethod
    def _project_runtime_result(result: Any) -> BlockResult:
        if not isinstance(result, dict):
            raise RuntimeError("audio transcription runtime returned a non-object result")
        if result.get("status") != "completed":
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            data = result.get("data")
            code = data.get("code") if isinstance(data, dict) else None
            summary = data.get("error") if isinstance(data, dict) else None
            raise FiniteWorkflowError(
                str(code or "audio_transcription_failed"),
                str(summary or "audio transcription operation failed"),
            )
        data = result.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise RuntimeError("audio transcription result omitted normalized text")
        chunks = data.get("chunks", data.get("segments", []))
        if not isinstance(chunks, list):
            raise RuntimeError("audio transcription result omitted normalized chunks")
        return {
            "text": data["text"],
            "chunks": chunks,
            "result": result,
        }


__all__ = [
    "LivepeerAudioTranscribeManifest",
    "LivepeerAudioTranscribeV1",
]
