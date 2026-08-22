"""Raw escape-hatch block for advertised Livepeer Gateway applications."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Type, Union

from pydantic import ConfigDict, Field

try:
    from inference.core.workflows.execution_engine.entities.base import OutputDefinition
    from inference.core.workflows.execution_engine.entities.types import (
        DICTIONARY_KIND,
        FLOAT_KIND,
        INTEGER_KIND,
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
        STRING_KIND,
        AirGappedAvailability,
        BlockResult,
        OutputDefinition,
        Selector,
        WorkflowBlock,
        WorkflowBlockManifest,
    )


GATEWAY_CALL_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"


class LivepeerGatewayCallManifest(WorkflowBlockManifest):
    """Manifest for a raw single-shot Gateway JSON call."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Gateway Call",
            "version": "v1",
            "short_description": (
                "Raw escape hatch for one advertised Livepeer Gateway single-shot app."
            ),
            "long_description": (
                "Calls a caller-selected Gateway app with a JSON object payload through "
                "the shared LivepeerRuntime. The caller owns payload correctness; "
                "catalog interface profiles, when present, describe app-specific shapes. "
                "Phase 1 accepts application/json requests only, caps the canonical "
                "JSON payload at 1 MB, and accepts request_path only as empty, '/', "
                "or a slash-prefixed path without query, fragment, dot segments, "
                "escapes, or backslashes."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "gateway",
                "generic",
                "raw",
                "single-shot",
                "escape-hatch",
            ],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-plug",
                "blockPriority": 50,
            },
            "capability": {
                "task": "gateway.call",
                "api_profile": "livepeer.gateway-call.single-shot-json@v1",
                "transport": "gateway-sdk-json",
                "execution_mode": "single_shot",
                "catalog_only": True,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_gateway_call@v1"]
    app: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Advertised Livepeer Gateway application id to call."
    )
    payload: Union[Selector(kind=[DICTIONARY_KIND]), Dict[str, Any]] = Field(
        description=(
            "JSON object passed through to the Gateway application; canonical "
            "encoded payload is capped at 1 MB."
        )
    )
    content_type: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description=(
            "Optional request content type; defaults to application/json. "
            "Phase 1 rejects other request content types."
        ),
    )
    request_path: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description=(
            "Optional app route path such as /v1/chat/completions. Empty or / "
            "uses the discovered runner root; absolute URLs, queries, fragments, "
            "dot segments, escapes, and backslashes are rejected."
        ),
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(
        default=None,
        gt=0,
        description="Optional per-call timeout cap in seconds.",
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="data", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="content", kind=[STRING_KIND]),
            OutputDefinition(name="content_type", kind=[STRING_KIND]),
            OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires gateway_sdk execution against an advertised Gateway application",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerGatewayCallV1(WorkflowBlock):
    """Roboflow wrapper over the injected Livepeer runtime."""

    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerGatewayCallManifest

    def run(
        self,
        app: str,
        payload: Dict[str, Any],
        content_type: str | None = None,
        request_path: str | None = None,
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        if self._runtime is None:
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Livepeer Gateway call requires an injected LivepeerRuntime",
            )
        execute = getattr(self._runtime, "execute", None)
        if not callable(execute):
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Livepeer Gateway call requires an injected LivepeerRuntime",
            )
        from livepeer_roboflow.capabilities.gateway_call import (
            GenericGatewayCallDriver,
        )
        from livepeer_roboflow.runtime import run_async_sync

        inputs: dict[str, Any] = {
            "app": app,
            "payload": payload,
            "content_type": content_type,
            "request_path": request_path,
            "timeout_seconds": timeout_seconds,
        }
        # Sanctioned generic path: the workflow input selects the Gateway app.
        result = run_async_sync(execute(GenericGatewayCallDriver(), inputs))
        return self._project_result(result)

    @staticmethod
    def _project_result(result: Any) -> BlockResult:
        if not isinstance(result, dict):
            raise RuntimeError("gateway call runtime returned a non-object result")
        if result.get("status") != "completed":
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            data = result.get("data")
            code = data.get("code") if isinstance(data, dict) else None
            summary = data.get("error") if isinstance(data, dict) else None
            raise FiniteWorkflowError(
                str(code or "gateway_call_failed"),
                str(summary or "gateway call operation failed"),
            )
        data = result.get("data")
        if not isinstance(data, dict):
            raise RuntimeError("gateway call result omitted normalized data")
        parsed = data.get("data")
        content = data.get("content")
        content_type = data.get("content_type")
        provider_metadata = result.get("provider_metadata")
        if not isinstance(parsed, dict):
            raise RuntimeError("gateway call result omitted parsed data object")
        if not isinstance(content, str) or not isinstance(content_type, str):
            raise RuntimeError("gateway call result omitted normalized content")
        if not isinstance(provider_metadata, dict):
            raise RuntimeError("gateway call result omitted provider metadata")
        return {
            "data": parsed,
            "content": content,
            "content_type": content_type,
            "provider_metadata": provider_metadata,
        }


__all__ = [
    "GATEWAY_CALL_BLOCK_TYPE",
    "LivepeerGatewayCallManifest",
    "LivepeerGatewayCallV1",
]
