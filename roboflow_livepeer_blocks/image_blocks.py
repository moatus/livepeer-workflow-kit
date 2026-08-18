"""Portable image-input blocks used by stock Roboflow InferencePipeline."""

from __future__ import annotations

import tempfile
import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Type, Union

from pydantic import ConfigDict, Field

try:
    from inference.core.workflows.execution_engine.entities.base import (
        Batch,
        OutputDefinition,
        WorkflowImageData,
    )
    from inference.core.workflows.execution_engine.entities.types import (
        DICTIONARY_KIND,
        IMAGE_KIND,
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
    from dataclasses import dataclass

    Batch = list
    WorkflowImageData = Any
    DICTIONARY_KIND = "Dictionary"
    IMAGE_KIND = "Image"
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
        pass

    from pydantic import BaseModel

    class WorkflowBlockManifest(BaseModel):
        pass

    def Selector(kind: list[str]) -> type[Any]:
        del kind
        return Any

from livepeer_roboflow.capabilities import (
    ENDPOINT_PROVIDER,
    GATEWAY_SDK_PROVIDER,
    CapabilityProviderError,
    VisionCapabilityAdapter,
)

from .config import (
    DEFAULT_FLORENCE2_RUNNER_URL,
    DEFAULT_OPEN_CLEARINGHOUSE_URL,
    DEFAULT_VISION_BACKEND,
    DEFAULT_VISION_CAPABILITY,
    DEFAULT_VISION_OFFERING,
    init_florence2_runner_url,
    init_open_clearinghouse_api_key,
    init_open_clearinghouse_url,
    init_vision_backend,
    init_vision_capability,
    init_vision_offering,
)
from .vision import Florence2InferenceAnalyzer
from .florence_client import (
    DEFAULT_FLORENCE2_TASKS,
    MAX_PAID_IMAGE_BYTES,
    MAX_PAID_IMAGE_SIDE_PIXELS,
)
from .providers import LivepeerModulesProvider, ProviderConfigurationError


DETAILED_CAPTION_TASKS = ("<DETAILED_CAPTION>",)
RUNTIME_IMAGE_ANALYSIS_TASKS = ("<CAPTION>",)
ANALYSIS_MODES = {
    "image_understanding": RUNTIME_IMAGE_ANALYSIS_TASKS,
    "screen": DEFAULT_FLORENCE2_TASKS,
    "detailed_caption": DETAILED_CAPTION_TASKS,
}


_SUCCESS_STATUSES = {"completed", "ok", "success", "succeeded", "complete"}
_LEGACY_RUNNER_PROVIDER = "runner"


def _require_successful_capability_result(result: Any, *, provider: str) -> None:
    """Fail closed unless the remote capability call genuinely succeeded.

    Providers turn an unreachable/timeout/HTTP/invalid remote call into a
    ``status=failed``, ``usage={}`` envelope rather than raising. A bounded image
    operation must therefore prove a positive success status AND genuine remote
    result/usage evidence before any local model-input provenance is attached;
    otherwise the local frame hash/dimensions could disguise a broken runner or
    paid endpoint as a successful bounded execution.

    Raises :class:`CapabilityProviderError` (which fails the workflow/session
    before any ``execution_proof`` or final artifacts are produced).
    """

    if not isinstance(result, Mapping):
        raise CapabilityProviderError(
            f"{provider} image-understanding returned a non-mapping result"
        )
    status = str(result.get("status") or "").strip().lower()
    if status not in _SUCCESS_STATUSES:
        detail = ""
        data = result.get("data")
        if isinstance(data, Mapping):
            detail = str(data.get("error") or data.get("error_type") or "")
        raise CapabilityProviderError(
            f"{provider} image-understanding did not succeed "
            f"(status={status or 'missing'!r}{'; ' + detail if detail else ''})"
        )
    data = result.get("data")
    if isinstance(data, Mapping) and (data.get("error") or data.get("error_type")):
        raise CapabilityProviderError(
            f"{provider} image-understanding returned an error payload"
        )
    events = result.get("events") or []
    if any(
        isinstance(event, Mapping)
        and str(event.get("event_type") or "").strip().lower().endswith("failed")
        for event in events
    ):
        raise CapabilityProviderError(
            f"{provider} image-understanding emitted a failure event"
        )
    # Genuine remote evidence must exist: real usage counters from the model call
    # or a non-error result payload. Local frame provenance is NOT evidence.
    usage = result.get("usage")
    usage_evidence = isinstance(usage, Mapping) and any(
        _positive_number(usage.get(key))
        for key in ("work_units", "operations", "images", "actual_units", "jobs_opened")
    )
    result_evidence = isinstance(data, Mapping) and any(
        key not in ("error", "error_type") and value not in (None, "", [], {})
        for key, value in data.items()
    )
    if not (usage_evidence or result_evidence):
        raise CapabilityProviderError(
            f"{provider} image-understanding produced no remote usage or result "
            "evidence; refusing to synthesize a successful bounded operation"
        )


def _positive_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _model_input_proof(image_path: Path, index: int) -> Dict[str, Any]:
    """Authoritative model-input provenance for the exact bytes handed to vision.

    Computed from the file this block wrote and passed to the analyzer, so the
    proof (SHA-256, byte size, dimensions, frame index) describes what the model
    actually received. Dimensions use Pillow (as the paid image validator does),
    falling back to OpenCV; neither is synthesized.
    """

    import hashlib

    data = image_path.read_bytes()
    width = 0
    height = 0
    try:
        from PIL import Image

        with Image.open(image_path) as image:
            width, height = image.size
    except Exception:  # pragma: no cover - Pillow-absent fallback
        try:
            import cv2

            decoded = cv2.imread(str(image_path))
            if decoded is not None:
                height, width = decoded.shape[:2]
        except Exception:
            width = height = 0
    return {
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "model_input_sha256": hashlib.sha256(data).hexdigest(),
        "model_input_bytes": len(data),
        "model_input_width": int(width),
        "model_input_height": int(height),
        "model_input_frame_index": int(index),
    }


def _enrich_bounded_usage(
    raw_usage: Any,
    proof: Dict[str, Any],
    *,
    provider: str,
    capability: str,
    offering: str,
    max_total_units: int,
) -> Dict[str, Any]:
    """Return the workflow ``usage`` for one bounded image operation.

    ``_workflow_vision_usage`` reads the emitted ``usage`` row, so it must carry
    the full single-image proof. Real paid job/payment/cost fields from the
    endpoint/gateway adapter are preserved and never overwritten; only missing
    provenance is filled. For the non-paid ``runner`` path the bounded-op fields
    are normalized (one unit, no jobs, zero cost) because the self-hosted runner
    reports only coarse ``work_units``/``operations``.
    """

    usage = dict(raw_usage or {})
    # Fill authoritative input provenance without clobbering an adapter that
    # already reported it (paid path computes the same values from the same file).
    for key, value in proof.items():
        usage.setdefault(key, value)
    usage.setdefault("capability", capability)
    usage.setdefault("offering", offering)

    if provider == _LEGACY_RUNNER_PROVIDER:
        # Non-paid self-hosted single frame: normalize the bounded proof.
        usage["actual_units"] = 1
        usage["max_total_units"] = 1
        usage["jobs_opened"] = 0
        usage["job_ids"] = []
        usage["work_ids"] = []
        usage["cost_usd"] = 0.0
        usage["usage_metadata_present"] = True
        usage["payment_metadata_present"] = False
    else:
        # Paid endpoint/gateway: preserve real job/payment/cost values; only
        # backfill a max ceiling and the usage-present marker if the adapter
        # omitted them.
        usage.setdefault("max_total_units", int(max_total_units))
        usage.setdefault("usage_metadata_present", True)
    return usage


class LivepeerImageScreenUnderstandingManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Image Screen Understanding",
            "version": "v1",
            "short_description": (
                "Analyze each InferencePipeline image through the shared Livepeer vision capability."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "vision", "screen", "image", "portable"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-screen-users",
                "blockPriority": 15,
            },
        }
    )

    type: Literal[
        "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1",
        "LivepeerImageScreenUnderstanding",
    ]
    image: Selector(kind=[IMAGE_KIND]) = Field(
        description="Portable WorkflowImage injected by InferencePipeline.",
        examples=["$inputs.image"],
    )
    session_id: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="", examples=["$inputs.session_id"]
    )
    output_dir: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="", examples=["$inputs.output_dir"]
    )
    model_id: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Optional user-directed model/offering id; empty selects from the live catalog.",
    )
    vision_backend: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Legacy compatibility field; runtime execution rejects non-empty values.",
    )
    florence2_runner_url: Union[Selector(kind=[STRING_KIND]), str] = Field(default="")
    livepeer_capability: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=DEFAULT_VISION_CAPABILITY
    )
    livepeer_offering: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=DEFAULT_VISION_OFFERING
    )
    provider: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=ENDPOINT_PROVIDER,
        description=(
                "Capability provider path: endpoint or gateway_sdk."
            ),
        examples=[ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER],
    )
    analysis_mode: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="image_understanding",
        description=(
            "Image-first understanding runs one model-agnostic operation. "
            "Legacy screen/detailed_caption modes remain explicit compatibility options."
        ),
        examples=["image_understanding", "screen", "detailed_caption"],
    )
    max_total_units: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=1,
        ge=1,
        description="Per-frame paid vision work-unit/job cap.",
    )

    @classmethod
    def get_parameters_accepting_batches(cls) -> List[str]:
        return ["image"]

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="events", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="artifacts", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="usage", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="status", kind=[STRING_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(False, "requires configured vision capability")

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerImageScreenUnderstandingV1(WorkflowBlock):
    """Thin Roboflow wrapper over :class:`VisionCapabilityAdapter`."""

    def __init__(
        self,
        roboflow_api_key: Optional[str] = None,
        roboflow_inference_url: str = "",
        vision_backend: Optional[str] = None,
        florence2_runner_url: Optional[str] = None,
        livepeer_api_key: Optional[str] = None,
        livepeer_base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        vision_capability: Optional[str] = None,
        vision_offering: Optional[str] = None,
        capability_adapter: Optional[VisionCapabilityAdapter] = None,
        analyzer_cls: Type[Florence2InferenceAnalyzer] = Florence2InferenceAnalyzer,
        livepeer_runtime: Any = None,
    ) -> None:
        self._roboflow_api_key = roboflow_api_key
        self._roboflow_inference_url = roboflow_inference_url
        self._vision_backend = vision_backend or init_vision_backend()
        self._runner_url = florence2_runner_url or init_florence2_runner_url()
        self._livepeer_api_key = livepeer_api_key
        self._livepeer_base_url = livepeer_base_url or init_open_clearinghouse_url()
        self._capability = vision_capability or init_vision_capability()
        self._offering = vision_offering or init_vision_offering()
        self._analyzer_cls = analyzer_cls
        self._capability_adapter = capability_adapter
        self._runtime = livepeer_runtime
        self._paid_operations_opened = 0

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return [
            "livepeer_api_key",
            "livepeer_base_url",
            "vision_capability",
            "vision_offering",
            "livepeer_runtime",
        ]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerImageScreenUnderstandingManifest

    def _adapter(
        self,
        *,
        model_id: str,
        backend: str,
        runner_url: str,
        capability: str,
        offering: str,
        provider: str,
        analysis_tasks: tuple[str, ...],
        max_total_units: int,
        job_audit_path: Path,
        selected_offering: Any = None,
    ) -> VisionCapabilityAdapter:
        if self._capability_adapter is not None:
            return self._capability_adapter
        del (
            model_id,
            backend,
            runner_url,
            capability,
            offering,
            provider,
            analysis_tasks,
            max_total_units,
            job_audit_path,
            selected_offering,
        )
        from livepeer_roboflow.finite_workflow import FiniteWorkflowError

        raise FiniteWorkflowError(
            "livepeer_runtime_missing",
            "Livepeer image analysis requires an injected LivepeerRuntime",
        )

    @staticmethod
    def _write_image(
        image: Any,
        directory: Path,
        index: int,
        *,
        bound_for_paid: bool,
    ) -> Path:
        numpy_image = getattr(image, "numpy_image", image)
        path = directory / f"frame-{index:06d}.jpg"
        try:
            import cv2

            if bound_for_paid:
                height, width = numpy_image.shape[:2]
                largest = max(int(width), int(height))
                if largest > MAX_PAID_IMAGE_SIDE_PIXELS:
                    scale = MAX_PAID_IMAGE_SIDE_PIXELS / largest
                    numpy_image = cv2.resize(
                        numpy_image,
                        (
                            max(1, round(width * scale)),
                            max(1, round(height * scale)),
                        ),
                        interpolation=cv2.INTER_AREA,
                    )
            if not cv2.imwrite(
                str(path),
                numpy_image,
                [int(cv2.IMWRITE_JPEG_QUALITY), 85],
            ):
                raise ValueError("cv2 could not encode workflow image")
        except ImportError as exc:
            raise RuntimeError("opencv-python is required for portable image analysis") from exc
        if bound_for_paid and path.stat().st_size > MAX_PAID_IMAGE_BYTES:
            if not cv2.imwrite(
                str(path),
                numpy_image,
                [int(cv2.IMWRITE_JPEG_QUALITY), 60],
            ):
                raise ValueError("cv2 could not re-encode bounded workflow image")
        if bound_for_paid and path.stat().st_size > MAX_PAID_IMAGE_BYTES:
            raise ValueError("paid extracted frame exceeds the 1 MiB model-input limit")
        return path

    def run(
        self,
        image: Any,
        session_id: str = "",
        output_dir: str = "",
        model_id: str = "",
        vision_backend: str = "",
        florence2_runner_url: str = "",
        livepeer_capability: str = DEFAULT_VISION_CAPABILITY,
        livepeer_offering: str = DEFAULT_VISION_OFFERING,
        provider: str = ENDPOINT_PROVIDER,
        analysis_mode: str = "image_understanding",
        max_total_units: int = 1,
    ) -> BlockResult:
        if self._runtime is None and self._capability_adapter is None:
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Livepeer image analysis requires an injected LivepeerRuntime",
            )
        if self._runtime is not None and hasattr(self._runtime, "execute"):
            self._reject_runtime_legacy_fields(
                session_id=session_id,
                model_id=model_id,
                vision_backend=vision_backend,
                florence2_runner_url=florence2_runner_url,
            )
            return self._run_with_runtime(
                image=image,
                output_dir=output_dir,
                livepeer_capability=livepeer_capability,
                livepeer_offering=livepeer_offering,
                provider=provider,
                analysis_mode=analysis_mode,
                max_total_units=max_total_units,
            )
        images = (
            list(image)
            if isinstance(image, (Batch, list, tuple))
            else [image]
        )
        directory = (
            Path(output_dir) / "vision-frames"
            if output_dir
            else Path(tempfile.mkdtemp(prefix="livepeer-vision-frame-"))
        )
        directory.mkdir(parents=True, exist_ok=True)
        backend = vision_backend or self._vision_backend
        runner_url = florence2_runner_url or self._runner_url
        capability = livepeer_capability or self._capability
        offering = livepeer_offering or self._offering
        normalized_mode = str(analysis_mode or "image_understanding").strip().lower()
        if normalized_mode not in ANALYSIS_MODES:
            raise ValueError(
                f"unsupported vision analysis_mode {analysis_mode!r}; "
                f"expected one of {sorted(ANALYSIS_MODES)}"
            )
        bounded_units = int(max_total_units)
        analysis_tasks = ANALYSIS_MODES[normalized_mode]
        if bounded_units < len(analysis_tasks):
            raise ValueError(
                "max_total_units cannot be lower than the selected vision "
                f"operation count ({len(analysis_tasks)})"
            )
        normalized_backend = backend.strip().lower().replace("-", "_")
        if provider == _LEGACY_RUNNER_PROVIDER and normalized_backend == "livepeer_remote":
            backend = "remote"
            normalized_backend = "remote"
        paid_execution = (
            normalized_backend == "livepeer_remote"
            or provider == GATEWAY_SDK_PROVIDER
        )
        bounded_image_execution = paid_execution or provider == _LEGACY_RUNNER_PROVIDER
        selected_catalog_offering: Any = None
        if bounded_image_execution:
            if bounded_units != 1:
                raise ValueError(
                    "bounded image understanding requires max_total_units exactly 1"
                )
            if len(analysis_tasks) != 1:
                raise ValueError(
                    "bounded image understanding requires exactly one operation"
                )
            if len(images) != 1:
                raise ValueError(
                    "bounded image understanding accepts exactly one extracted frame"
                )
            if self._paid_operations_opened:
                raise RuntimeError(
                    "bounded image understanding refuses more than one operation "
                    "per block lifecycle"
                )
        if (
            normalized_backend == "livepeer_remote"
            and self._capability_adapter is None
        ):
            livepeer_api_key = self._livepeer_api_key or init_open_clearinghouse_api_key()
            if not livepeer_api_key:
                raise ProviderConfigurationError(
                    "Livepeer image-understanding discovery requires "
                    "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
                )
            selected = LivepeerModulesProvider(
                base_url=self._livepeer_base_url,
                api_key=livepeer_api_key,
            ).choose_image_understanding(
                capability=capability or None,
                offering=offering or None,
            )
            capability = selected.capability
            offering = selected.offering
            selected_catalog_offering = selected
        resolved_model_id = model_id or offering
        if not resolved_model_id and self._capability_adapter is None:
            raise ProviderConfigurationError(
                "No compatible Livepeer image-understanding offering supplied a model id"
            )
        adapter = self._adapter(
            model_id=resolved_model_id,
            backend=backend,
            runner_url=runner_url,
            capability=capability,
            offering=offering,
            provider=provider,
            analysis_tasks=analysis_tasks,
            max_total_units=bounded_units,
            job_audit_path=directory / "vision-jobs.jsonl",
            selected_offering=selected_catalog_offering,
        )
        results = []
        for index, frame in enumerate(images):
            image_path = self._write_image(
                frame,
                directory,
                index,
                bound_for_paid=bounded_image_execution,
            )
            if bounded_image_execution:
                # Burn the allowance before delegation so a failed/ambiguous
                # call cannot be retried into another operation.
                self._paid_operations_opened += 1
            result = adapter.call(
                {"image_path": str(image_path)},
                provider=provider,
                capability=capability,
                offering=offering,
                session={"session_id": session_id},
            )
            usage = result.get("usage", {})
            if bounded_image_execution:
                # Fail closed on any failed/error/invalid remote result BEFORE
                # attaching local model-input proof, so a broken self-hosted
                # runner or paid endpoint can never be normalized into a
                # successful bounded operation.
                _require_successful_capability_result(result, provider=provider)
                # Enrich the emitted workflow usage with the authoritative proof
                # of the one image the analyzer received; the self-hosted runner
                # otherwise reports only coarse work_units/operations.
                proof = _model_input_proof(image_path, index)
                usage = _enrich_bounded_usage(
                    usage,
                    proof,
                    provider=provider,
                    capability=capability,
                    offering=offering,
                    max_total_units=bounded_units,
                )
                data = result.get("data") if isinstance(result, dict) else None
                if isinstance(data, dict):
                    for key, value in proof.items():
                        data.setdefault(key, value)
            results.append(
                {
                    "result": result,
                    "events": result.get("events", []),
                    "artifacts": result.get("artifacts", []),
                    "usage": usage,
                    "status": result.get("status", "completed"),
                }
            )
        return results

    @staticmethod
    def _reject_runtime_legacy_fields(
        *,
        session_id: str,
        model_id: str,
        vision_backend: str,
        florence2_runner_url: str,
    ) -> None:
        stale = [
            name
            for name, value in {
                "session_id": session_id,
                "model_id": model_id,
                "vision_backend": vision_backend,
                "florence2_runner_url": florence2_runner_url,
            }.items()
            if str(value or "").strip()
        ]
        if stale:
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "workflow_legacy_image_field_forbidden",
                "Livepeer image runtime rejects legacy source/session fields: "
                + ", ".join(stale),
            )

    def _run_with_runtime(
        self,
        *,
        image: Any,
        output_dir: str,
        livepeer_capability: str,
        livepeer_offering: str,
        provider: str,
        analysis_mode: str,
        max_total_units: int,
    ) -> BlockResult:
        if str(provider or "").strip() not in {"", ENDPOINT_PROVIDER}:
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "workflow_provider_field_forbidden",
                "Livepeer provider selection is a run option, not an image block input",
            )
        images = (
            list(image)
            if isinstance(image, (Batch, list, tuple))
            else [image]
        )
        normalized_mode = str(analysis_mode or "image_understanding").strip().lower()
        if normalized_mode not in ANALYSIS_MODES:
            raise ValueError(
                f"unsupported vision analysis_mode {analysis_mode!r}; "
                f"expected one of {sorted(ANALYSIS_MODES)}"
            )
        bounded_units = int(max_total_units)
        analysis_tasks = ANALYSIS_MODES[normalized_mode]
        if bounded_units < len(analysis_tasks):
            raise ValueError(
                "max_total_units cannot be lower than the selected vision "
                f"operation count ({len(analysis_tasks)})"
            )
        if bounded_units != 1:
            raise ValueError(
                "bounded image understanding requires max_total_units exactly 1"
            )
        if len(analysis_tasks) != 1:
            raise ValueError(
                "bounded image understanding requires exactly one operation"
            )
        if len(images) != 1:
            raise ValueError(
                "bounded image understanding accepts exactly one extracted frame"
            )
        if self._paid_operations_opened:
            raise RuntimeError(
                "bounded image understanding refuses more than one operation "
                "per block lifecycle"
            )
        directory = (
            Path(output_dir) / "vision-frames"
            if output_dir
            else Path(tempfile.mkdtemp(prefix="livepeer-vision-frame-"))
        )
        directory.mkdir(parents=True, exist_ok=True)
        from livepeer_roboflow.capabilities.image_analysis import ImageAnalysisDriver
        from livepeer_roboflow.runtime import run_async_sync

        results = []
        for index, frame in enumerate(images):
            image_path = self._write_image(
                frame,
                directory,
                index,
                bound_for_paid=True,
            )
            self._paid_operations_opened += 1
            result = run_async_sync(
                self._runtime.execute(
                    ImageAnalysisDriver(),
                    {
                        "image_path": str(image_path),
                        "capability": livepeer_capability or self._capability,
                        "offering": livepeer_offering or self._offering,
                        "tasks": analysis_tasks,
                        "max_total_units": bounded_units,
                    },
                )
            )
            if not isinstance(result, dict):
                raise RuntimeError("image analysis runtime returned a non-object result")
            if result.get("status") != "completed":
                from livepeer_roboflow.finite_workflow import FiniteWorkflowError

                data = result.get("data")
                code = data.get("code") if isinstance(data, dict) else None
                summary = data.get("error") if isinstance(data, dict) else None
                raise FiniteWorkflowError(
                    str(code or "image_analysis_failed"),
                    str(summary or "image analysis operation failed"),
                )
            results.append(
                {
                    "result": result,
                    "events": result.get("events", []),
                    "artifacts": [],
                    "usage": result.get("usage", {}),
                    "status": result.get("status", "completed"),
                }
            )
        return results


__all__ = [
    "LivepeerImageScreenUnderstandingManifest",
    "LivepeerImageScreenUnderstandingV1",
]
