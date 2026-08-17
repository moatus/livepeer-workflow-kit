"""Portable task-named block for bounded Livepeer text completion.

The block is deliberately thin: it validates only the Roboflow-facing shape
and delegates the operation to the M3 provider-neutral
``TextCompletionCapabilityAdapter`` injected by the finite workflow runtime.
SDK discovery, signer, payment, reservation, and session ownership never enter
the workflow manifest or result projection.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Type, Union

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

TEXT_COMPLETION_BLOCK_TYPE = "livepeer_text_completion@v1"


class LivepeerTextCompletionManifest(WorkflowBlockManifest):
    """Exact portable v1 manifest fixed by the Gateway SDK integration spec."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Text Completion",
            "version": "v1",
            "short_description": (
                "Run one bounded, non-streaming text completion through an "
                "explicit Livepeer capability provider."
            ),
            "long_description": (
                "Task-named integration canary and bounded ranking primitive. "
                "The block delegates to the shared text.completion capability "
                "adapter and exposes no SDK, signer, payment, or session controls."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "text",
                "completion",
                "bounded",
                "ranking",
                "gateway-sdk",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-message-lines",
                "blockPriority": 11,
            },
            "capability": {
                "task": "text.completion",
                "offering": "vllm-qwen3-coder-30b-sdk-canary",
                "api_profile": "openai.chat-completions@v1",
                "transport": "http-json",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "bounded": True,
                # Installation proves authoring support, never route readiness.
                "catalog_only": True,
            },
        }
    )

    # Exactly one task-named discriminator. Provider/model compatibility aliases
    # are intentionally absent.
    type: Literal["livepeer_text_completion@v1"]
    prompt: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Required UTF-8 prompt, bounded to 256 bytes by the adapter."
    )
    provider: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Explicit provider: endpoint, gateway_sdk, or runner.",
        examples=["gateway_sdk"],
    )
    offering: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Optional catalog-owned offering selector.",
    )
    max_tokens: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=1,
        ge=1,
        le=16,
        description="Maximum completion tokens (1..16; default 1).",
    )
    temperature: Union[Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float] = Field(
        default=0.0,
        ge=0.0,
        le=2.0,
        description="Finite sampling temperature in [0, 2].",
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="usage", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="events", kind=[LIST_OF_VALUES_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires an explicitly configured capability provider or injected fixture",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerTextCompletionV1(WorkflowBlock):
    """Roboflow wrapper over the accepted M3 capability adapter."""

    def __init__(self, text_completion_adapter: Any) -> None:
        self._adapter = text_completion_adapter

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["text_completion_adapter"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerTextCompletionManifest

    def run(
        self,
        prompt: str,
        provider: str,
        offering: str = "",
        max_tokens: int = 1,
        temperature: float = 0.0,
    ) -> BlockResult:
        result = self._adapter.call(
            {
                "prompt": prompt,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "stream": False,
                "operation_count": 1,
            },
            provider=provider,
            capability="text.completion",
            offering=offering or None,
        )
        if not isinstance(result, dict):
            raise RuntimeError("text completion adapter returned a non-object result")
        if result.get("status") != "completed":
            data = result.get("data")
            code = data.get("code") if isinstance(data, dict) else None
            summary = data.get("error") if isinstance(data, dict) else None
            raise RuntimeError(
                f"{code or 'text_completion_failed'}: "
                f"{summary or 'text completion operation failed'}"
            )
        data = result.get("data")
        usage = result.get("usage")
        events = result.get("events")
        if not isinstance(data, dict) or not isinstance(data.get("text"), str):
            raise RuntimeError("text completion result omitted normalized text")
        if not isinstance(usage, dict) or not isinstance(events, list):
            raise RuntimeError("text completion result omitted normalized usage/events")
        return {
            "text": data["text"],
            "result": result,
            "usage": usage,
            "events": events,
        }


__all__ = [
    "TEXT_COMPLETION_BLOCK_TYPE",
    "LivepeerTextCompletionManifest",
    "LivepeerTextCompletionV1",
]
