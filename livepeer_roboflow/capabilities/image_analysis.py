"""Image-analysis driver used by the shared Livepeer runtime."""

from __future__ import annotations

import base64
import hashlib
import json
import math
from dataclasses import dataclass
import mimetypes
from pathlib import Path
import time
from typing import Any, Mapping, Protocol


IMAGE_ANALYSIS_TASK = "image.analysis"
IMAGE_ANALYSIS_PROFILE = "livepeer.image-analysis.http-json.v1"
IMAGE_ANALYSIS_DEFAULT_TASKS = ("<CAPTION>",)
IMAGE_ANALYSIS_REQUEST_PATH = "/v1/vision/analyze"
IMAGE_ANALYSIS_MAX_MEDIA_BYTES = 1024 * 1024


class ImageAnalysisProtocolError(ValueError):
    """Stable, body-free failure at the image application boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class PreparedImageAnalysisCall:
    image_path: str
    image_data_url: str
    image_sha256: str
    image_bytes: int
    media_type: str
    meeting_context_prompt: str
    tasks: tuple[str, ...]
    timeout_seconds: float
    capability: str
    offering: str
    max_total_units: int | None


class ImageAnalysisApplicationClient(Protocol):
    application: str

    async def analyze_image(
        self,
        *,
        image_path: str,
        meeting_context_prompt: str = "",
        tasks: tuple[str, ...] = IMAGE_ANALYSIS_DEFAULT_TASKS,
        timeout_seconds: float,
        capability: str = "",
        offering: str = "",
        max_total_units: int | None = None,
    ) -> Mapping[str, Any]: ...


class ImageAnalysisDriver:
    """Driver for one bounded image-analysis operation."""

    driver_id = "image.analysis.http-json@v1"

    def __init__(
        self,
        *,
        app: str = "",
        profile: str = IMAGE_ANALYSIS_PROFILE,
        request_path: str = IMAGE_ANALYSIS_REQUEST_PATH,
    ) -> None:
        self.app = str(app or "")
        self.profile = str(profile or IMAGE_ANALYSIS_PROFILE)
        self.request_path = str(request_path or IMAGE_ANALYSIS_REQUEST_PATH)

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedImageAnalysisCall:
        image_path = inputs.get("image_path")
        if not isinstance(image_path, str) or not image_path.strip():
            raise ImageAnalysisProtocolError(
                "image_input_invalid", "image analysis requires one local image path"
            )
        path = Path(image_path)
        if not path.is_file():
            raise ImageAnalysisProtocolError(
                "image_input_invalid", "image input is not a readable local file"
            )
        try:
            image_bytes = path.read_bytes()
        except OSError as exc:
            raise ImageAnalysisProtocolError(
                "image_input_invalid", "image input is not a readable local file"
            ) from exc
        if not image_bytes or len(image_bytes) > IMAGE_ANALYSIS_MAX_MEDIA_BYTES:
            raise ImageAnalysisProtocolError(
                "image_size_invalid",
                "image payload must be non-empty and no larger than 1 MiB",
            )
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if not media_type.startswith("image/"):
            raise ImageAnalysisProtocolError(
                "image_media_type_invalid", "image input must use an image media type"
            )
        tasks = _tasks(inputs.get("tasks", IMAGE_ANALYSIS_DEFAULT_TASKS))
        max_total_units = _optional_positive_int(
            inputs.get("max_total_units"),
            field="max_total_units",
            code="image_max_total_units_invalid",
        )
        if max_total_units != 1:
            raise ImageAnalysisProtocolError(
                "image_max_total_units_invalid",
                "image analysis requires max_total_units exactly 1",
            )
        if len(tasks) != 1:
            raise ImageAnalysisProtocolError(
                "image_operation_count_invalid",
                "image analysis requires exactly one paid operation",
            )
        return PreparedImageAnalysisCall(
            image_path=str(path),
            image_data_url=(
                f"data:{media_type};base64,"
                + base64.b64encode(image_bytes).decode("ascii")
            ),
            image_sha256=hashlib.sha256(image_bytes).hexdigest(),
            image_bytes=len(image_bytes),
            media_type=media_type,
            meeting_context_prompt=str(inputs.get("meeting_context_prompt") or ""),
            tasks=tasks,
            timeout_seconds=max(0.001, deadline - time.monotonic()),
            capability=str(inputs.get("capability") or ""),
            offering=str(inputs.get("offering") or ""),
            max_total_units=max_total_units,
        )

    async def invoke(
        self,
        application: ImageAnalysisApplicationClient,
        prepared: PreparedImageAnalysisCall,
    ) -> Mapping[str, Any]:
        execute = getattr(application, "execute", None)
        if callable(execute):
            payload: dict[str, Any] = {
                "image": prepared.image_data_url,
                "prompt": prepared.tasks[0],
            }
            if prepared.meeting_context_prompt:
                payload["frame_metadata"] = {
                    "meeting_context_prompt": prepared.meeting_context_prompt
                }
            raw = await execute(
                payload=payload,
                request_path=self.request_path,
                method="POST",
            )
        else:
            raw = await application.analyze_image(
                image_path=prepared.image_path,
                meeting_context_prompt=prepared.meeting_context_prompt,
                tasks=prepared.tasks,
                timeout_seconds=prepared.timeout_seconds,
                capability=prepared.capability,
                offering=prepared.offering,
                max_total_units=prepared.max_total_units,
            )
        if not isinstance(raw, Mapping):
            raise ImageAnalysisProtocolError(
                "malformed_result", "image application returned a non-object result"
            )
        return {
            "raw": dict(raw),
            "application": application.application,
            "protocol": self.profile if callable(execute) else IMAGE_ANALYSIS_PROFILE,
            "request": prepared,
        }

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw = result.get("raw")
        if not isinstance(raw, Mapping):
            raise ImageAnalysisProtocolError(
                "malformed_result", "image application returned a malformed result"
            )
        if raw.get("status") == "failed":
            data = raw.get("data") if isinstance(raw.get("data"), Mapping) else {}
            code = str(data.get("code") or "image_analysis_failed")
            summary = str(data.get("error") or "image analysis failed")
            raise ImageAnalysisProtocolError(code, summary)
        body = raw.get("data") if isinstance(raw.get("data"), Mapping) else raw
        if not isinstance(body, Mapping):
            raise ImageAnalysisProtocolError(
                "malformed_result", "image application returned a non-object result"
            )
        data = _domain_data(body)
        if not data:
            raise ImageAnalysisProtocolError(
                "malformed_result", "image application returned no domain fields"
            )
        raw_digest = ""
        try:
            raw_digest = hashlib.sha256(
                json.dumps(
                    raw,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError, UnicodeEncodeError):
            raw_digest = ""
        prepared = result.get("request")
        request_bounds: dict[str, Any] = {}
        if isinstance(prepared, PreparedImageAnalysisCall):
            request_bounds = {
                "tasks": list(prepared.tasks),
                "capability": prepared.capability,
                "offering": prepared.offering,
                "max_total_units": prepared.max_total_units,
                "timeout_seconds": prepared.timeout_seconds,
                "image_sha256": prepared.image_sha256,
                "image_bytes": prepared.image_bytes,
                "media_type": prepared.media_type,
            }
        metadata: dict[str, Any] = {
            "driver_id": self.driver_id,
            "application": str(result.get("application") or ""),
            "protocol": str(result.get("protocol") or self.profile),
            "request_bounds": request_bounds,
            **({"response_sha256": raw_digest} if raw_digest else {}),
        }
        metadata.update(_provider_usage_metadata(body))
        return {
            "status": "completed",
            "data": data,
            "usage": dict(raw.get("usage") if isinstance(raw.get("usage"), Mapping) else {}),
            "events": list(raw.get("events") if isinstance(raw.get("events"), list) else []),
            "provider_metadata": metadata,
        }


def _tasks(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        tasks = (value,)
    elif isinstance(value, (list, tuple)):
        tasks = tuple(str(item) for item in value)
    else:
        raise ImageAnalysisProtocolError(
            "image_tasks_invalid", "image analysis tasks must be a string or list"
        )
    tasks = tuple(item.strip() for item in tasks if item.strip())
    if not tasks:
        raise ImageAnalysisProtocolError(
            "image_tasks_invalid", "image analysis requires at least one task"
        )
    return tasks


def _optional_positive_int(value: Any, *, field: str, code: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ImageAnalysisProtocolError(code, f"{field} must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ImageAnalysisProtocolError(
            code, f"{field} must be a positive integer"
        ) from exc
    if parsed <= 0:
        raise ImageAnalysisProtocolError(code, f"{field} must be a positive integer")
    return parsed


def _domain_data(body: Mapping[str, Any]) -> dict[str, Any]:
    forbidden = {
        "actual_units",
        "artifacts",
        "events",
        "job_ids",
        "payment",
        "provider",
        "provider_metadata",
        "raw_responses",
        "status",
        "usage",
        "work_ids",
    }
    data: dict[str, Any] = {}
    for key, value in body.items():
        key_text = str(key)
        if key_text in forbidden:
            continue
        if _json_safe(value):
            data[key_text] = value
    return data


def _provider_usage_metadata(body: Mapping[str, Any]) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    actual_units = body.get("actual_units")
    if type(actual_units) is int and actual_units >= 0:
        metadata["actual_units"] = actual_units
    job_ids = body.get("job_ids")
    if isinstance(job_ids, list) and all(isinstance(item, str) for item in job_ids):
        metadata["job_ids"] = list(job_ids)
    work_ids = body.get("work_ids")
    if isinstance(work_ids, list) and all(isinstance(item, str) for item in work_ids):
        metadata["work_ids"] = list(work_ids)
    return metadata


def _json_safe(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool)):
        return True
    if isinstance(value, (int, float)):
        return not isinstance(value, bool) and math.isfinite(float(value))
    if isinstance(value, list):
        return all(_json_safe(item) for item in value)
    if isinstance(value, Mapping):
        return all(isinstance(key, str) and _json_safe(item) for key, item in value.items())
    return False


__all__ = [
    "IMAGE_ANALYSIS_DEFAULT_TASKS",
    "IMAGE_ANALYSIS_PROFILE",
    "IMAGE_ANALYSIS_REQUEST_PATH",
    "IMAGE_ANALYSIS_TASK",
    "ImageAnalysisApplicationClient",
    "ImageAnalysisDriver",
    "ImageAnalysisProtocolError",
    "PreparedImageAnalysisCall",
]
