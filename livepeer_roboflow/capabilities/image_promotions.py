"""Typed single-shot image drivers for advertised Gateway applications."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import mimetypes
from dataclasses import dataclass
from pathlib import Path
import struct
import time
from typing import Any, Mapping, Protocol, Sequence
from urllib.parse import urlsplit


IMAGE_BACKGROUND_REMOVAL_CAPABILITY = "image.background_removal"
IMAGE_UPSCALE_CAPABILITY = "image.upscale"
IMAGE_TEXT_TO_IMAGE_CAPABILITY = "image.text_to_image"

IMAGE_BACKGROUND_REMOVAL_APPLICATION = "rembg-bg-remove"
IMAGE_UPSCALE_APPLICATION = "real-esrgan-upscale"
IMAGE_TEXT_TO_IMAGE_APPLICATION = "black-forest-labs/FLUX.1-dev"
IMAGE_TEXT_TO_IMAGE_MODEL = "black-forest-labs/FLUX.1-dev"

IMAGE_BACKGROUND_REMOVAL_PROFILE = "livepeer.image-background-removal.single-shot-json@v1"
IMAGE_UPSCALE_PROFILE = "livepeer.image-upscale.single-shot-json@v1"
IMAGE_TEXT_TO_IMAGE_PROFILE = "livepeer.image-text-to-image.single-shot-json@v1"

JSON_CONTENT_TYPE = "application/json"
IMAGE_JSON_MAX_MEDIA_BYTES = 10_000_000
IMAGE_JSON_MAX_OUTPUT_BYTES = 10_000_000
IMAGE_JSON_MAX_OUTPUTS = 4
DEFAULT_IMAGE_OUTPUT_FORMAT = "png"
DEFAULT_TEXT_TO_IMAGE_WIDTH = 1024
DEFAULT_TEXT_TO_IMAGE_HEIGHT = 1024
DEFAULT_TEXT_TO_IMAGE_GUIDANCE_SCALE = 3.5
DEFAULT_TEXT_TO_IMAGE_STEPS = 28
DEFAULT_TEXT_TO_IMAGE_OUTPUTS = 1


class ImagePromotionProtocolError(ValueError):
    """Stable, body-free failure at a typed image app boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class PreparedImageJSONCall:
    app: str
    payload: dict[str, Any]
    timeout_seconds: float
    request_bounds: Mapping[str, Any]
    protocol: str


class ImageJSONApplicationClient(Protocol):
    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]: ...


class ImageGenerationApplicationClient(Protocol):
    async def execute(
        self,
        *,
        payload: Mapping[str, Any],
        timeout_seconds: float,
        max_total_units: int,
    ) -> Mapping[str, Any]: ...


class BackgroundRemovalDriver:
    """Driver for a JSON single-shot background-removal app."""

    driver_id = "image.background-removal.single-shot-json@v1"

    def __init__(
        self,
        *,
        app: str = IMAGE_BACKGROUND_REMOVAL_APPLICATION,
        profile: str = IMAGE_BACKGROUND_REMOVAL_PROFILE,
    ) -> None:
        self.app = str(app or IMAGE_BACKGROUND_REMOVAL_APPLICATION)
        self.profile = str(profile or IMAGE_BACKGROUND_REMOVAL_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedImageJSONCall:
        image, image_bounds = _image_source_payload(
            inputs,
            code_prefix="image_background_removal",
        )
        output_format = _output_format(
            inputs.get("output_format", DEFAULT_IMAGE_OUTPUT_FORMAT),
            code="image_background_removal_output_format_invalid",
        )
        payload = {
            "image": image,
            "format": output_format,
        }
        timeout_seconds = _timeout_seconds(
            inputs.get("timeout_seconds"),
            deadline,
            code="image_background_removal_timeout_invalid",
        )
        return PreparedImageJSONCall(
            app=self.app,
            payload=payload,
            timeout_seconds=timeout_seconds,
            protocol=self.profile,
            request_bounds={
                **image_bounds,
                "output_format": output_format,
                "payload_bytes": len(_canonical_json_bytes(payload)),
                "timeout_seconds": timeout_seconds,
            },
        )

    async def invoke(
        self,
        application: ImageJSONApplicationClient,
        prepared: PreparedImageJSONCall,
    ) -> Mapping[str, Any]:
        return await _invoke_json_application(
            application,
            prepared,
            malformed_code="image_background_removal_response_malformed",
        )

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw, prepared = _raw_and_request(
            result,
            code="image_background_removal_response_malformed",
            summary="background-removal driver returned a malformed response envelope",
        )
        image = _single_image_output(
            raw,
            default_content_type=f"image/{prepared.payload['format']}",
            malformed_code="image_background_removal_response_malformed",
            summary="background-removal application returned no image output",
        )
        return _completed_result(
            driver_id=self.driver_id,
            prepared=prepared,
            raw=raw,
            data={
                "image": image,
                "image_url": image.get("url", ""),
                "image_base64": image.get("base64", ""),
                "content_type": image.get("content_type", ""),
                "artifact": _artifact_metadata(image),
            },
            response_content_type=str(image.get("content_type") or "application/json"),
            malformed_code="image_background_removal_response_malformed",
        )


class ImageUpscaleDriver:
    """Driver for a JSON single-shot image upscaling app."""

    driver_id = "image.upscale.single-shot-json@v1"

    def __init__(
        self,
        *,
        app: str = IMAGE_UPSCALE_APPLICATION,
        profile: str = IMAGE_UPSCALE_PROFILE,
    ) -> None:
        self.app = str(app or IMAGE_UPSCALE_APPLICATION)
        self.profile = str(profile or IMAGE_UPSCALE_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedImageJSONCall:
        image, image_bounds = _image_source_payload(inputs, code_prefix="image_upscale")
        output_format = _output_format(
            inputs.get("output_format", DEFAULT_IMAGE_OUTPUT_FORMAT),
            code="image_upscale_output_format_invalid",
        )
        scale = _positive_int(
            inputs.get("scale", 2),
            field="scale",
            code="image_upscale_scale_invalid",
            maximum=8,
        )
        payload = {
            "image": image,
            "scale": scale,
            "format": output_format,
        }
        timeout_seconds = _timeout_seconds(
            inputs.get("timeout_seconds"),
            deadline,
            code="image_upscale_timeout_invalid",
        )
        return PreparedImageJSONCall(
            app=self.app,
            payload=payload,
            timeout_seconds=timeout_seconds,
            protocol=self.profile,
            request_bounds={
                **image_bounds,
                "scale": scale,
                "output_format": output_format,
                "payload_bytes": len(_canonical_json_bytes(payload)),
                "timeout_seconds": timeout_seconds,
            },
        )

    async def invoke(
        self,
        application: ImageJSONApplicationClient,
        prepared: PreparedImageJSONCall,
    ) -> Mapping[str, Any]:
        return await _invoke_json_application(
            application,
            prepared,
            malformed_code="image_upscale_response_malformed",
        )

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw, prepared = _raw_and_request(
            result,
            code="image_upscale_response_malformed",
            summary="upscale driver returned a malformed response envelope",
        )
        image = _single_image_output(
            raw,
            default_content_type=f"image/{prepared.payload['format']}",
            malformed_code="image_upscale_response_malformed",
            summary="upscale application returned no image output",
        )
        return _completed_result(
            driver_id=self.driver_id,
            prepared=prepared,
            raw=raw,
            data={
                "image": image,
                "image_url": image.get("url", ""),
                "image_base64": image.get("base64", ""),
                "content_type": image.get("content_type", ""),
                "scale": prepared.payload["scale"],
                "artifact": _artifact_metadata(image),
            },
            response_content_type=str(image.get("content_type") or "application/json"),
            malformed_code="image_upscale_response_malformed",
        )


class TextToImageDriver:
    """Driver for the finite OpenAI-compatible FLUX image contract."""

    driver_id = "image.text-to-image.single-shot-json@v1"

    def __init__(
        self,
        *,
        app: str = IMAGE_TEXT_TO_IMAGE_APPLICATION,
        profile: str = IMAGE_TEXT_TO_IMAGE_PROFILE,
    ) -> None:
        self.app = str(app or IMAGE_TEXT_TO_IMAGE_APPLICATION)
        self.profile = str(profile or IMAGE_TEXT_TO_IMAGE_PROFILE)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedImageJSONCall:
        prompt = _non_empty_string(
            inputs.get("prompt"),
            field="prompt",
            code="image_text_to_image_prompt_invalid",
            max_length=4000,
        )
        width = _bounded_int(
            inputs.get("width", DEFAULT_TEXT_TO_IMAGE_WIDTH),
            field="width",
            code="image_text_to_image_size_invalid",
            minimum=128,
            maximum=2048,
        )
        height = _bounded_int(
            inputs.get("height", DEFAULT_TEXT_TO_IMAGE_HEIGHT),
            field="height",
            code="image_text_to_image_size_invalid",
            minimum=128,
            maximum=2048,
        )
        if width % 8 or height % 8:
            raise ImagePromotionProtocolError(
                "image_text_to_image_size_invalid",
                "width and height must be divisible by eight",
            )
        guidance = _bounded_number(
            inputs.get("guidance_scale", DEFAULT_TEXT_TO_IMAGE_GUIDANCE_SCALE),
            field="guidance_scale",
            code="image_text_to_image_guidance_invalid",
            minimum=0.0,
            maximum=20.0,
        )
        steps = _bounded_int(
            inputs.get("num_inference_steps", DEFAULT_TEXT_TO_IMAGE_STEPS),
            field="num_inference_steps",
            code="image_text_to_image_steps_invalid",
            minimum=1,
            maximum=100,
        )
        output_count = _bounded_int(
            inputs.get("num_images_per_prompt", DEFAULT_TEXT_TO_IMAGE_OUTPUTS),
            field="num_images_per_prompt",
            code="image_text_to_image_output_count_invalid",
            minimum=1,
            maximum=IMAGE_JSON_MAX_OUTPUTS,
        )
        payload: dict[str, Any] = {
            "model": IMAGE_TEXT_TO_IMAGE_MODEL,
            "prompt": prompt,
            "n": output_count,
            "size": f"{width}x{height}",
            "response_format": "b64_json",
            "guidance_scale": guidance,
            "num_inference_steps": steps,
        }
        seed = _optional_bounded_int(
            inputs.get("seed"),
            field="seed",
            code="image_text_to_image_seed_invalid",
            minimum=0,
            maximum=2**32 - 1,
        )
        if seed is not None:
            payload["seed"] = seed
        timeout_seconds = _timeout_seconds(
            inputs.get("timeout_seconds"),
            deadline,
            code="image_text_to_image_timeout_invalid",
        )
        return PreparedImageJSONCall(
            app=self.app,
            payload=payload,
            timeout_seconds=timeout_seconds,
            protocol=self.profile,
            request_bounds={
                "prompt_utf8_bytes": len(prompt.encode("utf-8")),
                "width": width,
                "height": height,
                "output_pixels": width * height * output_count,
                "output_count": output_count,
                "seed": seed,
                "num_inference_steps": steps,
                "guidance_scale": guidance,
                "payload_bytes": len(_canonical_json_bytes(payload)),
                "timeout_seconds": timeout_seconds,
            },
        )

    async def invoke(
        self,
        application: ImageGenerationApplicationClient,
        prepared: PreparedImageJSONCall,
    ) -> Mapping[str, Any]:
        raw = await application.execute(
            payload=prepared.payload,
            timeout_seconds=prepared.timeout_seconds,
            max_total_units=int(prepared.payload["n"]),
        )
        if not isinstance(raw, Mapping):
            raise ImagePromotionProtocolError(
                "image_text_to_image_response_malformed",
                "text-to-image application returned a non-object response carrier",
            )
        return {"raw": dict(raw), "request": prepared}

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw, prepared = _raw_and_request(
            result,
            code="image_text_to_image_response_malformed",
            summary="text-to-image driver returned a malformed response envelope",
        )
        images = _image_outputs(
            raw,
            default_content_type="image/png",
            malformed_code="image_text_to_image_response_malformed",
            summary="text-to-image application returned no image outputs",
        )
        expected_count = int(prepared.payload["n"])
        if len(images) != expected_count:
            raise ImagePromotionProtocolError(
                "image_text_to_image_response_malformed",
                "text-to-image application returned a different image count than requested",
            )
        requested_dimensions = (
            int(prepared.request_bounds["width"]),
            int(prepared.request_bounds["height"]),
        )
        for image in images:
            dimensions = _png_dimensions(
                image,
                malformed_code="image_text_to_image_response_malformed",
            )
            if dimensions != requested_dimensions:
                raise ImagePromotionProtocolError(
                    "image_text_to_image_response_malformed",
                    "generated PNG dimensions do not match the requested size",
                )
            image["width"], image["height"] = dimensions
        primary = images[0]
        return _completed_result(
            driver_id=self.driver_id,
            prepared=prepared,
            raw=raw,
            data={
                "images": images,
                "image_urls": [
                    image["url"]
                    for image in images
                    if isinstance(image.get("url"), str) and image.get("url")
                ],
                "image_base64": primary.get("base64", ""),
                "image_url": primary.get("url", ""),
                "content_type": primary.get("content_type", ""),
                "artifacts": [_artifact_metadata(image) for image in images],
            },
            usage={
                "images": len(images),
                "requested_images": expected_count,
                **_endpoint_usage(raw),
                "output_pixels": (
                    int(prepared.request_bounds["width"])
                    * int(prepared.request_bounds["height"])
                    * len(images)
                ),
            },
            response_content_type=str(primary.get("content_type") or "application/json"),
            malformed_code="image_text_to_image_response_malformed",
        )


def gateway_single_shot_image_driver_ids() -> tuple[str, ...]:
    return (
        BackgroundRemovalDriver.driver_id,
        ImageUpscaleDriver.driver_id,
        TextToImageDriver.driver_id,
    )


async def _invoke_json_application(
    application: ImageJSONApplicationClient,
    prepared: PreparedImageJSONCall,
    *,
    malformed_code: str,
) -> Mapping[str, Any]:
    raw = await application.call_json(
        app=prepared.app,
        payload=prepared.payload,
        content_type=JSON_CONTENT_TYPE,
        timeout_seconds=prepared.timeout_seconds,
    )
    if not isinstance(raw, Mapping):
        raise ImagePromotionProtocolError(
            malformed_code,
            "image application returned a non-object response carrier",
        )
    return {"raw": dict(raw), "request": prepared}


def _image_source_payload(
    inputs: Mapping[str, Any],
    *,
    code_prefix: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    candidates = {
        "url": _optional_string(
            inputs.get("image_url"),
            field="image_url",
            code=f"{code_prefix}_image_url_invalid",
            max_length=2048,
        ),
        "base64": _optional_base64_string(
            inputs.get("image_base64"),
            field="image_base64",
            code=f"{code_prefix}_image_base64_invalid",
            max_length=IMAGE_JSON_MAX_MEDIA_BYTES * 2,
        ),
        "path": _optional_string(
            inputs.get("image_path"),
            field="image_path",
            code=f"{code_prefix}_image_path_invalid",
            max_length=4096,
        ),
    }
    supplied = [name for name, value in candidates.items() if value]
    if len(supplied) != 1:
        raise ImagePromotionProtocolError(
            f"{code_prefix}_image_source_invalid",
            "exactly one of image_url, image_base64, or image_path is required",
        )
    if candidates["url"]:
        url = _validated_url(
            candidates["url"],
            allowed_schemes={"http", "https"},
            code=f"{code_prefix}_image_url_invalid",
            summary="image_url must be an http(s) URL",
        )
        return (
            {"url": url},
            {"source_type": "url", "media_type": "", "image_bytes": None},
        )
    if candidates["base64"]:
        decoded = _decode_base64_or_raise(
            candidates["base64"],
            code=f"{code_prefix}_image_base64_invalid",
            summary="image_base64 must be valid base64",
        )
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
                "image_bytes": len(decoded),
            },
        )
    path = Path(str(candidates["path"]))
    try:
        image_bytes = path.read_bytes()
    except OSError as exc:
        raise ImagePromotionProtocolError(
            f"{code_prefix}_image_path_invalid",
            "image_path is not a readable local file",
        ) from exc
    _enforce_media_size(image_bytes, code_prefix=code_prefix)
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return (
        {
            "base64": base64.b64encode(image_bytes).decode("ascii"),
            "media_type": media_type,
        },
        {
            "source_type": "local_file_base64",
            "media_type": media_type,
            "image_bytes": len(image_bytes),
        },
    )


def _enforce_media_size(data: bytes, *, code_prefix: str) -> None:
    if not data or len(data) > IMAGE_JSON_MAX_MEDIA_BYTES:
        raise ImagePromotionProtocolError(
            f"{code_prefix}_image_size_invalid",
            "image payload must be non-empty and within the typed JSON safety bound",
        )


def _single_image_output(
    raw: Mapping[str, Any],
    *,
    default_content_type: str,
    malformed_code: str,
    summary: str,
) -> dict[str, Any]:
    images = _image_outputs(
        raw,
        default_content_type=default_content_type,
        malformed_code=malformed_code,
        summary=summary,
    )
    return images[0]


def _image_outputs(
    raw: Mapping[str, Any],
    *,
    default_content_type: str,
    malformed_code: str,
    summary: str,
) -> list[dict[str, Any]]:
    body = _response_body_or_empty(raw)
    if body is None:
        raise ImagePromotionProtocolError(malformed_code, summary)
    content_type = _response_media_type(raw, body, default=default_content_type)
    raw_images = None
    if isinstance(body, Mapping):
        raw_images = body.get("images")
        if raw_images is None:
            raw_images = body.get("data")
    if isinstance(raw_images, list):
        if not raw_images or len(raw_images) > IMAGE_JSON_MAX_OUTPUTS:
            raise ImagePromotionProtocolError(
                malformed_code,
                "image response count exceeds the typed safety bound",
            )
        outputs = [
            _image_output(
                item,
                content_type=default_content_type,
                malformed_code=malformed_code,
            )
            for item in raw_images
        ]
        outputs = [item for item in outputs if item]
        if outputs:
            _enforce_output_bytes(outputs, malformed_code=malformed_code)
            return outputs
    output = _image_output(body, content_type=content_type, malformed_code=malformed_code)
    content = raw.get("content")
    if not output and isinstance(content, bytes):
        output = {
            "base64": base64.b64encode(content).decode("ascii"),
            "content_type": content_type,
            "sha256": hashlib.sha256(content).hexdigest(),
            "bytes": len(content),
        }
    elif not output and isinstance(content, str) and content.strip():
        output = _image_output(
            content,
            content_type=content_type,
            malformed_code=malformed_code,
        )
    if output:
        _enforce_output_bytes([output], malformed_code=malformed_code)
        return [output]
    raise ImagePromotionProtocolError(malformed_code, summary)


def _image_output(value: Any, *, content_type: str, malformed_code: str) -> dict[str, Any]:
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lower().startswith("data:"):
            return _data_url_image(stripped, malformed_code=malformed_code)
        if _looks_like_url(stripped):
            return {
                "url": _validated_url(
                    stripped,
                    allowed_schemes={"http", "https", "ipfs", "ar"},
                    code=malformed_code,
                    summary="image output URL must be http(s), ipfs, or ar",
                ),
                "content_type": content_type,
            }
        base64_value = _validated_base64(
            stripped,
            code=malformed_code,
            summary="image output base64 must be valid",
        )
        decoded = _decode_base64_or_raise(
            base64_value,
            code=malformed_code,
            summary="image output base64 must be valid",
        )
        return {
            "base64": base64_value,
            "content_type": content_type,
            "sha256": hashlib.sha256(decoded).hexdigest(),
            "bytes": len(decoded),
        }
    if not isinstance(value, Mapping):
        return {}
    url = _first_string(value, ("image_url", "url", "output_url", "file_url"))
    base64_value = _first_string(
        value,
        ("image_base64", "base64", "b64_json", "image"),
    )
    result: dict[str, Any] = {}
    if url:
        if url.lower().startswith("data:"):
            result.update(_data_url_image(url, malformed_code=malformed_code))
        else:
            result["url"] = _validated_url(
                url,
                allowed_schemes={"http", "https", "ipfs", "ar"},
                code=malformed_code,
                summary="image output URL must be http(s), ipfs, or ar",
            )
    if base64_value:
        base64_value = _validated_base64(
            base64_value,
            code=malformed_code,
            summary="image output base64 must be valid",
        )
        decoded = _decode_base64_or_raise(
            base64_value,
            code=malformed_code,
            summary="image output base64 must be valid",
        )
        result.update(
            {
                "base64": base64_value,
                "sha256": hashlib.sha256(decoded).hexdigest(),
                "bytes": len(decoded),
            }
        )
    if not result:
        return {}
    media_type = (
        _first_string(value, ("content_type", "mime_type"))
        or str(result.get("content_type") or "")
        or content_type
    )
    result["content_type"] = media_type
    width = _optional_number_from(value, ("width",))
    height = _optional_number_from(value, ("height",))
    if width is not None:
        result["width"] = int(width)
    if height is not None:
        result["height"] = int(height)
    seed = value.get("seed")
    if type(seed) is int:
        result["seed"] = seed
    nsfw = value.get("nsfw")
    if isinstance(nsfw, bool):
        result["nsfw"] = nsfw
    return result


def _data_url_image(value: str, *, malformed_code: str) -> dict[str, Any]:
    header, separator, encoded = value.partition(",")
    if not separator or not header.lower().startswith("data:image/"):
        raise ImagePromotionProtocolError(
            malformed_code,
            "image data URL must contain base64-encoded image media",
        )
    media_declaration = header[5:]
    media_type, *parameters = media_declaration.split(";")
    normalized_media_type = media_type.strip().lower()
    if (
        not normalized_media_type.startswith("image/")
        or not normalized_media_type[6:].replace("+", "").replace("-", "").isalnum()
        or [item.strip().lower() for item in parameters] != ["base64"]
    ):
        raise ImagePromotionProtocolError(
            malformed_code,
            "image data URL must use a bounded image/*;base64 payload",
        )
    base64_value = _validated_base64(
        encoded,
        code=malformed_code,
        summary="image data URL base64 must be valid",
    )
    decoded = _decode_base64_or_raise(
        base64_value,
        code=malformed_code,
        summary="image data URL base64 must be valid",
    )
    if not decoded or len(decoded) > IMAGE_JSON_MAX_OUTPUT_BYTES:
        raise ImagePromotionProtocolError(
            malformed_code,
            "generated image exceeds the typed artifact byte bound",
        )
    return {
        "base64": base64_value,
        "content_type": normalized_media_type,
        "sha256": hashlib.sha256(decoded).hexdigest(),
        "bytes": len(decoded),
    }


def _png_dimensions(
    image: Mapping[str, Any], *, malformed_code: str
) -> tuple[int, int]:
    if str(image.get("content_type") or "").lower() != "image/png":
        raise ImagePromotionProtocolError(
            malformed_code,
            "text-to-image output must be a PNG image",
        )
    encoded = image.get("base64")
    if not isinstance(encoded, str) or not encoded:
        raise ImagePromotionProtocolError(
            malformed_code,
            "text-to-image output must contain inline base64 image data",
        )
    decoded = _decode_base64_or_raise(
        encoded,
        code=malformed_code,
        summary="text-to-image output base64 must be valid",
    )
    if len(decoded) < 24 or decoded[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ImagePromotionProtocolError(
            malformed_code,
            "text-to-image output must contain a PNG IHDR",
        )
    width, height = struct.unpack(">II", decoded[16:24])
    if width <= 0 or height <= 0 or width > 2048 or height > 2048:
        raise ImagePromotionProtocolError(
            malformed_code,
            "text-to-image PNG dimensions exceed the typed safety bound",
        )
    return width, height


def _enforce_output_bytes(
    images: Sequence[Mapping[str, Any]], *, malformed_code: str
) -> None:
    total = sum(
        int(image.get("bytes") or 0)
        for image in images
        if type(image.get("bytes")) is int
    )
    if total > IMAGE_JSON_MAX_OUTPUT_BYTES:
        raise ImagePromotionProtocolError(
            malformed_code,
            "generated images exceed the typed aggregate artifact byte bound",
        )


def _artifact_metadata(image: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in {
            "kind": "image",
            "url": image.get("url"),
            "content_type": image.get("content_type"),
            "sha256": image.get("sha256"),
            "bytes": image.get("bytes"),
            "width": image.get("width"),
            "height": image.get("height"),
            "seed": image.get("seed"),
            "nsfw": image.get("nsfw"),
        }.items()
        if value not in (None, "", [], {})
    }


def _raw_and_request(
    result: Mapping[str, Any],
    *,
    code: str,
    summary: str,
) -> tuple[Mapping[str, Any], PreparedImageJSONCall]:
    raw = result.get("raw")
    prepared = result.get("request")
    if not isinstance(raw, Mapping) or not isinstance(prepared, PreparedImageJSONCall):
        raise ImagePromotionProtocolError(code, summary)
    return raw, prepared


def _response_body_or_empty(raw: Mapping[str, Any]) -> Mapping[str, Any] | None:
    data = raw.get("data")
    if isinstance(data, Mapping):
        return data
    if isinstance(data, list):
        return raw
    carrier_keys = {"data", "content", "content_type"}
    if not carrier_keys.intersection(raw):
        return raw
    if isinstance(raw.get("content"), (bytes, str)):
        return {}
    return None


def _completed_result(
    *,
    driver_id: str,
    prepared: PreparedImageJSONCall,
    raw: Mapping[str, Any],
    data: Mapping[str, Any],
    response_content_type: str,
    malformed_code: str,
    usage: Mapping[str, Any] | None = None,
) -> Mapping[str, Any]:
    response_bytes, content_encoding = _response_hash_bytes(raw, code=malformed_code)
    provider_metadata: dict[str, Any] = {
        "driver_id": driver_id,
        "application": prepared.app,
        "protocol": prepared.protocol,
        "request_bounds": dict(prepared.request_bounds),
        "response_content_type": response_content_type,
        "response_sha256": hashlib.sha256(response_bytes).hexdigest(),
        "operation_count": 1,
    }
    if content_encoding is not None:
        provider_metadata["content_encoding"] = content_encoding
    for key in ("actual_units", "job_ids", "work_ids"):
        value = raw.get(key)
        if value not in (None, "", [], {}):
            provider_metadata[key] = value
    return {
        "status": "completed",
        "data": dict(data),
        "usage": dict(usage or {}),
        "events": [],
        "provider_metadata": provider_metadata,
    }


def _endpoint_usage(raw: Mapping[str, Any]) -> dict[str, Any]:
    actual_units = raw.get("actual_units")
    if type(actual_units) is int and actual_units >= 0:
        return {"actual_units": actual_units}
    return {}


def _response_hash_bytes(raw: Mapping[str, Any], *, code: str) -> tuple[bytes, str | None]:
    content = raw.get("content")
    if isinstance(content, bytes) and content:
        return content, "base64"
    body = raw.get("data") if isinstance(raw.get("data"), Mapping) else raw
    try:
        return _canonical_json_bytes(body), None
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ImagePromotionProtocolError(
            code,
            "image application returned a non-canonical JSON response",
        ) from exc


def _response_media_type(raw: Mapping[str, Any], body: Mapping[str, Any], *, default: str) -> str:
    for value in (
        body.get("content_type"),
        body.get("mime_type"),
        raw.get("content_type"),
        default,
    ):
        if isinstance(value, str) and value.strip():
            return value.split(";", 1)[0].strip().lower()
    return default


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _timeout_seconds(value: Any, deadline: float, *, code: str) -> float:
    remaining = max(0.001, deadline - time.monotonic())
    if value is None:
        return min(30.0, remaining)
    parsed = _finite_number(value, field="timeout_seconds", code=code)
    if parsed <= 0:
        raise ImagePromotionProtocolError(code, "timeout_seconds must be positive")
    return max(0.001, min(parsed, remaining))


def _output_format(value: Any, *, code: str) -> str:
    output_format = _non_empty_string(
        value,
        field="output_format",
        code=code,
        max_length=16,
    ).lstrip(".").lower()
    if not output_format.replace("-", "").isalnum():
        raise ImagePromotionProtocolError(code, "output_format must be a simple token")
    return output_format


def _non_empty_string(value: Any, *, field: str, code: str, max_length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ImagePromotionProtocolError(code, f"{field} must be a non-empty string")
    stripped = value.strip()
    if len(stripped) > max_length:
        raise ImagePromotionProtocolError(code, f"{field} exceeds the safety bound")
    return stripped


def _optional_string(value: Any, *, field: str, code: str, max_length: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ImagePromotionProtocolError(code, f"{field} must be a string")
    stripped = value.strip()
    if len(stripped) > max_length:
        raise ImagePromotionProtocolError(code, f"{field} exceeds the safety bound")
    return stripped


def _optional_base64_string(value: Any, *, field: str, code: str, max_length: int) -> str:
    text = _optional_string(value, field=field, code=code, max_length=max_length)
    return "".join(text.split()) if text else ""


def _positive_int(value: Any, *, field: str, code: str, maximum: int) -> int:
    parsed = _optional_positive_int(value, field=field, code=code)
    if parsed is None:
        raise ImagePromotionProtocolError(code, f"{field} must be a positive integer")
    if parsed > maximum:
        raise ImagePromotionProtocolError(code, f"{field} exceeds the safety bound")
    return parsed


def _bounded_int(
    value: Any,
    *,
    field: str,
    code: str,
    minimum: int,
    maximum: int,
) -> int:
    parsed = _optional_bounded_int(
        value,
        field=field,
        code=code,
        minimum=minimum,
        maximum=maximum,
    )
    if parsed is None:
        raise ImagePromotionProtocolError(code, f"{field} must be an integer")
    return parsed


def _optional_bounded_int(
    value: Any,
    *,
    field: str,
    code: str,
    minimum: int,
    maximum: int,
) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ImagePromotionProtocolError(code, f"{field} must be an integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ImagePromotionProtocolError(code, f"{field} must be an integer") from exc
    if parsed < minimum or parsed > maximum:
        raise ImagePromotionProtocolError(code, f"{field} is outside the safety bound")
    return parsed


def _bounded_number(
    value: Any,
    *,
    field: str,
    code: str,
    minimum: float,
    maximum: float,
) -> float:
    parsed = _finite_number(value, field=field, code=code)
    if parsed < minimum or parsed > maximum:
        raise ImagePromotionProtocolError(code, f"{field} is outside the safety bound")
    return parsed


def _boolean(value: Any, *, field: str, code: str) -> bool:
    if not isinstance(value, bool):
        raise ImagePromotionProtocolError(code, f"{field} must be a boolean")
    return value


def _optional_positive_int(value: Any, *, field: str, code: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ImagePromotionProtocolError(code, f"{field} must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ImagePromotionProtocolError(
            code,
            f"{field} must be a positive integer",
        ) from exc
    if parsed <= 0:
        raise ImagePromotionProtocolError(code, f"{field} must be a positive integer")
    return parsed


def _optional_finite_number(value: Any, *, field: str, code: str) -> float | None:
    if value is None:
        return None
    return _finite_number(value, field=field, code=code)


def _finite_number(value: Any, *, field: str, code: str) -> float:
    if isinstance(value, bool):
        raise ImagePromotionProtocolError(code, f"{field} must be a finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ImagePromotionProtocolError(
            code,
            f"{field} must be a finite number",
        ) from exc
    if not math.isfinite(parsed):
        raise ImagePromotionProtocolError(code, f"{field} must be a finite number")
    return parsed


def _optional_number_from(value: Mapping[str, Any], keys: Sequence[str]) -> float | None:
    for key in keys:
        raw = value.get(key)
        if raw is None:
            continue
        parsed = _finite_number(
            raw,
            field=str(key),
            code="image_promotion_response_malformed",
        )
        return parsed
    return None


def _first_string(value: Mapping[str, Any], keys: Sequence[str]) -> str:
    for key in keys:
        raw = value.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ""


def _looks_like_url(value: str) -> bool:
    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return False
    return bool(parsed.scheme and parsed.netloc)


def _validated_url(
    value: str,
    *,
    allowed_schemes: set[str],
    code: str,
    summary: str,
) -> str:
    stripped = value.strip()
    try:
        parsed = urlsplit(stripped)
    except ValueError as exc:
        raise ImagePromotionProtocolError(code, summary) from exc
    if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
        raise ImagePromotionProtocolError(code, summary)
    if any(char in stripped for char in ("\x00", "\\", "\r", "\n")):
        raise ImagePromotionProtocolError(code, summary)
    return stripped


def _validated_base64(value: str, *, code: str, summary: str) -> str:
    normalized = "".join(value.split())
    maximum_decoded_bytes = max(
        IMAGE_JSON_MAX_MEDIA_BYTES,
        IMAGE_JSON_MAX_OUTPUT_BYTES,
    )
    maximum_encoded_length = 4 * ((maximum_decoded_bytes + 2) // 3)
    if len(normalized) > maximum_encoded_length:
        raise ImagePromotionProtocolError(code, summary)
    _decode_base64_or_raise(normalized, code=code, summary=summary)
    return normalized


def _decode_base64_or_raise(value: str, *, code: str, summary: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, TypeError, binascii.Error) as exc:
        raise ImagePromotionProtocolError(code, summary) from exc


__all__ = [
    "BackgroundRemovalDriver",
    "IMAGE_BACKGROUND_REMOVAL_APPLICATION",
    "IMAGE_BACKGROUND_REMOVAL_CAPABILITY",
    "IMAGE_BACKGROUND_REMOVAL_PROFILE",
    "IMAGE_TEXT_TO_IMAGE_APPLICATION",
    "IMAGE_TEXT_TO_IMAGE_CAPABILITY",
    "IMAGE_TEXT_TO_IMAGE_MODEL",
    "IMAGE_TEXT_TO_IMAGE_PROFILE",
    "IMAGE_UPSCALE_APPLICATION",
    "IMAGE_UPSCALE_CAPABILITY",
    "IMAGE_UPSCALE_PROFILE",
    "ImagePromotionProtocolError",
    "ImageUpscaleDriver",
    "PreparedImageJSONCall",
    "TextToImageDriver",
    "gateway_single_shot_image_driver_ids",
]
