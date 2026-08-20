"""Typed promoted image task blocks backed by advertised Gateway apps."""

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


IMAGE_BACKGROUND_REMOVAL_BLOCK_TYPE = (
    "roboflow_livepeer_blocks/livepeer_image_background_removal@v1"
)
IMAGE_UPSCALE_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_image_upscale@v1"
IMAGE_TEXT_TO_IMAGE_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_text_to_image@v1"


class LivepeerImageBackgroundRemovalManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for single-shot background removal."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Image Background Removal",
            "version": "v1",
            "short_description": "Remove an image background through a typed single-shot Gateway app.",
            "long_description": (
                "Promoted typed block for rembg-bg-remove. The driver owns "
                "remote-safe image JSON encoding and output normalization."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "image", "background", "removal", "rembg"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-image",
                "blockPriority": 16,
            },
            "capability": {
                "task": "image.background_removal",
                "offering": "rembg-bg-remove",
                "application": "rembg-bg-remove",
                "api_profile": "livepeer.image-background-removal.single-shot-json@v1",
                "transport": "gateway-sdk-json",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "catalog_only": True,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_image_background_removal@v1"]
    image_path: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional local image path. Exactly one image source is required.",
    )
    image_url: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional remote http(s) image URL. Exactly one image source is required.",
    )
    image_base64: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional base64 image content up to 10 MB decoded. Exactly one image source is required.",
    )
    media_type: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional media type for image_base64.",
    )
    output_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="png",
        description="Requested output image format.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-call timeout cap.")

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return _image_outputs()

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires gateway_sdk execution against an advertised background-removal application",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerImageUpscaleManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for single-shot image upscaling."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Image Upscale",
            "version": "v1",
            "short_description": "Upscale one image through a typed single-shot Gateway app.",
            "long_description": (
                "Promoted typed block for real-esrgan-upscale. The driver owns "
                "remote-safe image JSON encoding and output normalization."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "image", "upscale", "real-esrgan"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-expand",
                "blockPriority": 17,
            },
            "capability": {
                "task": "image.upscale",
                "offering": "real-esrgan-upscale",
                "application": "real-esrgan-upscale",
                "api_profile": "livepeer.image-upscale.single-shot-json@v1",
                "transport": "gateway-sdk-json",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "catalog_only": True,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_image_upscale@v1"]
    image_path: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional local image path. Exactly one image source is required.",
    )
    image_url: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional remote http(s) image URL. Exactly one image source is required.",
    )
    image_base64: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional base64 image content up to 10 MB decoded. Exactly one image source is required.",
    )
    media_type: Union[Selector(kind=[STRING_KIND]), str, None] = Field(
        default=None,
        description="Optional media type for image_base64.",
    )
    scale: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=2,
        ge=1,
        le=8,
        description="Requested integer upscale factor.",
    )
    output_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="png",
        description="Requested output image format.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-call timeout cap.")

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            *_image_outputs(),
            OutputDefinition(name="scale", kind=[INTEGER_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires gateway_sdk execution against an advertised upscaling application",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerTextToImageManifest(WorkflowBlockManifest):
    """Provider-neutral manifest for single-shot text-to-image."""

    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Text To Image",
            "version": "v1",
            "short_description": "Generate image artifacts from text through a typed FLUX Gateway app.",
            "long_description": (
                "Promoted typed block for the FLUX single-shot text-to-image "
                "family. The driver owns prompt JSON encoding and image result "
                "normalization."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": ["livepeer", "image", "text-to-image", "flux"],
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-wand-magic-sparkles",
                "blockPriority": 18,
            },
            "capability": {
                "task": "image.text_to_image",
                "offering": "image-generation/black-forest-labs/FLUX.1-dev",
                "application": "image-generation/black-forest-labs/FLUX.1-dev",
                "api_profile": "livepeer.image-text-to-image.single-shot-json@v1",
                "transport": "gateway-sdk-json",
                "execution_mode": "single_shot",
                "price_unit": "seconds",
                "catalog_only": True,
            },
        }
    )

    type: Literal["roboflow_livepeer_blocks/livepeer_text_to_image@v1"]
    prompt: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Text prompt for image generation."
    )
    width: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=1024,
        ge=1,
        le=2048,
        description="Requested image width in pixels.",
    )
    height: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=1024,
        ge=1,
        le=2048,
        description="Requested image height in pixels.",
    )
    output_format: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="png",
        description="Requested output image format.",
    )
    seed: Union[Selector(kind=[INTEGER_KIND]), int, None] = Field(
        default=None,
        ge=1,
        description="Optional positive generation seed.",
    )
    num_inference_steps: Union[Selector(kind=[INTEGER_KIND]), int, None] = Field(
        default=None,
        ge=1,
        description="Optional positive step count.",
    )
    guidance_scale: Union[Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None] = Field(
        default=None,
        description="Optional finite guidance scale.",
    )
    timeout_seconds: Union[
        Selector(kind=[FLOAT_KIND, INTEGER_KIND]), float, int, None
    ] = Field(default=None, gt=0, description="Optional per-call timeout cap.")

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="images", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="image_urls", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="image_url", kind=[STRING_KIND]),
            OutputDefinition(name="image_base64", kind=[STRING_KIND]),
            OutputDefinition(name="content_type", kind=[STRING_KIND]),
            OutputDefinition(name="artifacts", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            False,
            "requires gateway_sdk execution against an advertised text-to-image application",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerImageBackgroundRemovalV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerImageBackgroundRemovalManifest

    def run(
        self,
        image_path: str | None = None,
        image_url: str | None = None,
        image_base64: str | None = None,
        media_type: str | None = None,
        output_format: str = "png",
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        from livepeer_roboflow.capabilities.image_promotions import BackgroundRemovalDriver

        result = _execute_driver(
            self._runtime,
            BackgroundRemovalDriver(),
            {
                "image_path": image_path,
                "image_url": image_url,
                "image_base64": image_base64,
                "media_type": media_type,
                "output_format": output_format,
                "timeout_seconds": timeout_seconds,
            },
            capability="image background removal",
        )
        data = _completed_data(result, capability="image background removal")
        return _single_image_block_result(data, result)


class LivepeerImageUpscaleV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerImageUpscaleManifest

    def run(
        self,
        image_path: str | None = None,
        image_url: str | None = None,
        image_base64: str | None = None,
        media_type: str | None = None,
        scale: int = 2,
        output_format: str = "png",
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        from livepeer_roboflow.capabilities.image_promotions import ImageUpscaleDriver

        result = _execute_driver(
            self._runtime,
            ImageUpscaleDriver(),
            {
                "image_path": image_path,
                "image_url": image_url,
                "image_base64": image_base64,
                "media_type": media_type,
                "scale": scale,
                "output_format": output_format,
                "timeout_seconds": timeout_seconds,
            },
            capability="image upscale",
        )
        data = _completed_data(result, capability="image upscale")
        return {
            **_single_image_block_result(data, result),
            "scale": int(data.get("scale") or scale),
        }


class LivepeerTextToImageV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerTextToImageManifest

    def run(
        self,
        prompt: str,
        width: int = 1024,
        height: int = 1024,
        output_format: str = "png",
        seed: int | None = None,
        num_inference_steps: int | None = None,
        guidance_scale: float | int | None = None,
        timeout_seconds: float | int | None = None,
    ) -> BlockResult:
        from livepeer_roboflow.capabilities.image_promotions import TextToImageDriver

        result = _execute_driver(
            self._runtime,
            TextToImageDriver(),
            {
                "prompt": prompt,
                "width": width,
                "height": height,
                "output_format": output_format,
                "seed": seed,
                "num_inference_steps": num_inference_steps,
                "guidance_scale": guidance_scale,
                "timeout_seconds": timeout_seconds,
            },
            capability="text to image",
        )
        data = _completed_data(result, capability="text to image")
        return {
            "images": data.get("images", []),
            "image_urls": data.get("image_urls", []),
            "image_url": data.get("image_url", ""),
            "image_base64": data.get("image_base64", ""),
            "content_type": data.get("content_type", ""),
            "artifacts": data.get("artifacts", []),
            "provider_metadata": result["provider_metadata"],
            "result": result,
        }


def _image_outputs() -> List[OutputDefinition]:
    return [
        OutputDefinition(name="image", kind=[DICTIONARY_KIND]),
        OutputDefinition(name="image_url", kind=[STRING_KIND]),
        OutputDefinition(name="image_base64", kind=[STRING_KIND]),
        OutputDefinition(name="content_type", kind=[STRING_KIND]),
        OutputDefinition(name="artifact", kind=[DICTIONARY_KIND]),
        OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
        OutputDefinition(name="result", kind=[DICTIONARY_KIND]),
    ]


def _single_image_block_result(
    data: Mapping[str, Any],
    result: Mapping[str, Any],
) -> Dict[str, Any]:
    return {
        "image": data.get("image", {}),
        "image_url": data.get("image_url", ""),
        "image_base64": data.get("image_base64", ""),
        "content_type": data.get("content_type", ""),
        "artifact": data.get("artifact", {}),
        "provider_metadata": result["provider_metadata"],
        "result": result,
    }


def _execute_driver(
    runtime: Any,
    driver: Any,
    inputs: Mapping[str, Any],
    *,
    capability: str,
) -> Dict[str, Any]:
    if runtime is None or not callable(getattr(runtime, "execute", None)):
        from livepeer_roboflow.finite_workflow import FiniteWorkflowError

        raise FiniteWorkflowError(
            "livepeer_runtime_missing",
            f"Livepeer {capability} requires an injected LivepeerRuntime",
        )
    from livepeer_roboflow.runtime import run_async_sync

    result = run_async_sync(runtime.execute(driver, inputs))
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
            str(code or "image_promotion_failed"),
            str(summary or f"{capability} operation failed"),
        )
    data = result.get("data")
    metadata = result.get("provider_metadata")
    if not isinstance(data, Mapping) or not isinstance(metadata, Mapping):
        raise RuntimeError(f"{capability} result omitted normalized data")
    return data


__all__ = [
    "IMAGE_BACKGROUND_REMOVAL_BLOCK_TYPE",
    "IMAGE_TEXT_TO_IMAGE_BLOCK_TYPE",
    "IMAGE_UPSCALE_BLOCK_TYPE",
    "LivepeerImageBackgroundRemovalManifest",
    "LivepeerImageBackgroundRemovalV1",
    "LivepeerImageUpscaleManifest",
    "LivepeerImageUpscaleV1",
    "LivepeerTextToImageManifest",
    "LivepeerTextToImageV1",
]
