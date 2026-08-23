"""Image-first Livepeer client with legacy Florence runner compatibility."""

from __future__ import annotations

import base64
import json
import re
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Optional

from .config import (
    DEFAULT_OPEN_CLEARINGHOUSE_URL,
    DEFAULT_VISION_CAPABILITY,
    DEFAULT_VISION_OFFERING,
    init_florence2_runner_url,
)
from .loc_jobs import execute_paid_job, response_snapshot_sha256

try:
    import httpx
except ImportError:  # pragma: no cover - exercised only in minimal environments
    httpx = None  # type: ignore[assignment]


PRIMARY_VISION_ANALYZE_ENDPOINT = "/v1/vision/analyze"
LIVEPEER_CHAT_COMPLETIONS_ENDPOINT = "/v1/chat/completions"
COMPAT_LMM_INFER_ENDPOINT = "/infer/lmm"
DEFAULT_FLORENCE2_TASKS = ("<CAPTION>", "<DETAILED_CAPTION>", "<OCR>")
DEFAULT_IMAGE_UNDERSTANDING_PROMPT = (
    "Describe the important visible content in this image, including concise "
    "text transcription when text is present."
)
DEFAULT_IMAGE_UNDERSTANDING_TASKS = (DEFAULT_IMAGE_UNDERSTANDING_PROMPT,)
COMPATIBILITY_STATUS_CODES = {404, 405}
WORK_UNITS_HEADERS = ("Livepeer-Work-Units", "X-Livepeer-Work-Units")
MAX_PAID_IMAGE_SIDE_PIXELS = 512
MAX_PAID_IMAGE_BYTES = 1024 * 1024


class _BrokeredResponse:
    def __init__(self, *, status_code: int, body: Any, headers: Optional[Dict[str, Any]] = None) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        self.text = body if isinstance(body, str) else json.dumps(body)

    def json(self) -> Any:
        if isinstance(self._body, str):
            raise ValueError("response body is not JSON")
        return self._body


class _ExplicitImageUnderstandingOffering:
    def __init__(self, *, capability: str, offering: str) -> None:
        self.capability = capability
        self.offering = offering
        self.extra = {
            "interaction_mode": "http-reqresp@v0",
            "input_modalities": ["text", "image"],
            "task": "image-understanding",
        }
        self.interaction_mode = "http-reqresp@v0"


class LivepeerImageUnderstandingClient:
    """Image-first client for compatible Livepeer understanding offerings.

    The paid path dynamically validates the selected catalog offering before
    opening a job and sends one image in a multimodal request. The legacy
    runner endpoints remain available only for explicitly selected local
    compatibility backends.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout_seconds: float = 600.0,
        http_client: Any = None,
        livepeer_api_key: Optional[str] = None,
        livepeer_base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        capability: str = DEFAULT_VISION_CAPABILITY,
        offering: str = DEFAULT_VISION_OFFERING,
        use_livepeer_gateway: bool = False,
        max_total_units: int = 1,
        job_open_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        modules_provider: Any = None,
        selected_offering: Any = None,
    ) -> None:
        if max_total_units <= 0:
            raise ValueError("max_total_units must be greater than zero")
        self.base_url = (base_url or init_florence2_runner_url()).rstrip("/")
        self.livepeer_api_key = livepeer_api_key
        self.livepeer_base_url = (livepeer_base_url or DEFAULT_OPEN_CLEARINGHOUSE_URL).rstrip("/")
        self.capability = capability or DEFAULT_VISION_CAPABILITY
        self.offering = offering or DEFAULT_VISION_OFFERING
        self.use_livepeer_gateway = bool(use_livepeer_gateway)
        if self.use_livepeer_gateway and int(max_total_units) != 1:
            raise ValueError(
                "paid image understanding requires max_total_units exactly 1"
            )
        self.max_total_units = int(max_total_units)
        self.job_open_callback = job_open_callback
        self._modules_provider = modules_provider
        self._offering_validated = False
        self._remaining_units = self.max_total_units
        self._total_actual_units = 0
        self._jobs_opened = 0
        self._job_ids: list[str] = []
        self._work_ids: list[str] = []
        self._paid_operations_opened = 0
        self._analysis_lock = threading.Lock()
        self._model_input_metadata: Dict[str, Any] = {}
        self._catalog_selection_metadata: Dict[str, Any] = {}
        if selected_offering is not None:
            self._record_selected_offering(selected_offering)
        elif (
            self.use_livepeer_gateway
            and modules_provider is None
            and livepeer_api_key
            and self.capability
            and self.offering
        ):
            self._record_selected_offering(
                _ExplicitImageUnderstandingOffering(
                    capability=self.capability,
                    offering=self.offering,
                )
            )
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            if httpx is None:
                raise RuntimeError("httpx is required to call the image-understanding runner")
            self._client = httpx.Client(timeout=timeout_seconds)
            self._owns_client = True
        self.last_endpoint = ""
        self.last_usage: Dict[str, Any] = {}

    def close(self) -> None:
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()

    def __enter__(self) -> "LivepeerImageUnderstandingClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def analyze_image(
        self,
        *,
        image_path: str,
        model_id: str = "",
        meeting_context_prompt: str = "",
        tasks: Iterable[str] = DEFAULT_IMAGE_UNDERSTANDING_TASKS,
        timeout_seconds: float | None = None,
        max_total_units: int | None = None,
    ) -> Dict[str, Any]:
        with self._analysis_lock:
            self._paid_operations_opened = 0
            try:
                return self._analyze_image_once(
                    image_path=image_path,
                    model_id=model_id,
                    meeting_context_prompt=meeting_context_prompt,
                    tasks=tasks,
                    timeout_seconds=timeout_seconds,
                    max_total_units=max_total_units,
                )
            finally:
                self._paid_operations_opened = 0

    def _analyze_image_once(
        self,
        *,
        image_path: str,
        model_id: str = "",
        meeting_context_prompt: str = "",
        tasks: Iterable[str] = DEFAULT_IMAGE_UNDERSTANDING_TASKS,
        timeout_seconds: float | None = None,
        max_total_units: int | None = None,
    ) -> Dict[str, Any]:
        image = Path(image_path)
        if not image.is_file():
            raise ValueError(f"image-understanding input is not a file: {image}")
        if self.use_livepeer_gateway and not self.livepeer_api_key:
            raise ValueError(
                "image-understanding endpoint execution requires "
                "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
            )
        invocation_max_total_units = self._invocation_max_total_units(max_total_units)
        requested_tasks = tuple(tasks)
        if not requested_tasks:
            raise ValueError("image understanding requires exactly one operation")
        requested_operations = len(requested_tasks) + (
            1 if meeting_context_prompt and not self.use_livepeer_gateway else 0
        )
        if requested_operations > invocation_max_total_units:
            raise ValueError(
                "image-understanding operation count exceeds max_total_units "
                f"({requested_operations} > {invocation_max_total_units})"
            )
        if self.use_livepeer_gateway:
            if self._paid_operations_opened:
                raise RuntimeError(
                    "paid image understanding refuses more than one operation/job "
                    "per client lifecycle"
                )
            if len(requested_tasks) != 1:
                raise ValueError(
                    "paid image understanding requires exactly one operation"
                )
            self._model_input_metadata = _validate_paid_image(image)
            self._ensure_compatible_livepeer_offering()
            model_id = model_id or self.offering
        self.last_usage = {}
        self._remaining_units = invocation_max_total_units
        self._total_actual_units = 0
        self._jobs_opened = 0
        self._job_ids = []
        self._work_ids = []
        normalized: Dict[str, Any] = {
            "caption": "",
            "detailed_caption": "",
            "ocr_text": "",
            "meeting_context": {
                "supported": False,
                "prompt": meeting_context_prompt,
                "text": "",
                "error": "",
            },
        }
        for task_prompt in requested_tasks:
            prompt = (
                meeting_context_prompt
                if self.use_livepeer_gateway and meeting_context_prompt
                else task_prompt
            )
            response = self._post_primary(
                image_path=image_path,
                model_id=model_id,
                task_prompt=prompt,
                timeout_seconds=timeout_seconds,
                max_total_units=invocation_max_total_units,
            )
            if not self.use_livepeer_gateway and response.status_code in COMPATIBILITY_STATUS_CODES:
                response = self._post_compat(
                    image_path=image_path,
                    model_id=model_id,
                    task_prompt=task_prompt,
                    timeout_seconds=timeout_seconds,
                )
            body = _json_or_text(response)
            if response.status_code >= 400:
                raise RuntimeError(
                    "image-understanding runner failed with status "
                    f"{response.status_code}: {body}"
                )
            if not self.use_livepeer_gateway:
                self._record_self_hosted_usage(response, body)
            partial = _normalize_response_for_task(body, task_prompt)
            _merge_partial_analysis(normalized, partial)
            if self.use_livepeer_gateway and meeting_context_prompt:
                context_text = _best_text_from_partial(partial)
                normalized["meeting_context"] = {
                    "supported": bool(context_text),
                    "prompt": meeting_context_prompt,
                    "text": context_text,
                    "error": "",
                }

        if meeting_context_prompt and not self.use_livepeer_gateway:
            response = self._post_primary(
                image_path=image_path,
                model_id=model_id,
                task_prompt=meeting_context_prompt,
                task="custom",
                text=meeting_context_prompt,
                timeout_seconds=timeout_seconds,
                max_total_units=invocation_max_total_units,
            )
            body = _json_or_text(response)
            if response.status_code >= 400:
                normalized["meeting_context"]["error"] = str(body)
            else:
                context_text = _best_text_from_partial(
                    _normalize_response_for_task(body, meeting_context_prompt)
                )
                normalized["meeting_context"] = {
                    "supported": bool(context_text),
                    "prompt": meeting_context_prompt,
                    "text": context_text,
                    "error": "",
                }

        normalized["api_endpoint"] = self.last_endpoint
        normalized["model_input_kind"] = "image"
        normalized["video_uploaded_to_model"] = False
        normalized.update(self._model_input_metadata)
        if self.last_usage:
            normalized["usage"] = dict(self.last_usage)
        return normalized

    def _invocation_max_total_units(self, value: int | None) -> int:
        if value is None:
            return self.max_total_units
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_total_units must be greater than zero") from exc
        if parsed <= 0:
            raise ValueError("max_total_units must be greater than zero")
        if self.use_livepeer_gateway and parsed != 1:
            raise ValueError(
                "paid image understanding requires max_total_units exactly 1"
            )
        return parsed

    def _record_self_hosted_usage(self, response: Any, body: Any) -> None:
        """Preserve runner-reported work units for auditable direct execution."""

        headers = getattr(response, "headers", {}) or {}
        header_units: Any = None
        for name in WORK_UNITS_HEADERS:
            value = headers.get(name)
            if value not in (None, ""):
                header_units = value
                break
        body_usage = (
            body.get("usage")
            if isinstance(body, dict) and isinstance(body.get("usage"), dict)
            else {}
        )
        raw_units = header_units if header_units is not None else body_usage.get("work_units")
        raw_images = body_usage.get("images")
        try:
            units = int(raw_units)
        except (TypeError, ValueError):
            units = 0
        try:
            images = int(raw_images)
        except (TypeError, ValueError):
            images = 0
        if units < 1 and images < 1:
            return
        self.last_usage = {
            "provider": "self_hosted_runner",
            "images": int(self.last_usage.get("images") or 0) + max(0, images),
            "work_units": int(self.last_usage.get("work_units") or 0) + max(0, units),
            "operations": int(self.last_usage.get("operations") or 0) + 1,
        }

    def _ensure_compatible_livepeer_offering(self) -> None:
        if self._offering_validated:
            return
        if self._modules_provider is None:
            raise ValueError(
                "image-understanding endpoint execution requires a runtime-selected "
                "Livepeer offering"
            )
        self._record_selected_offering(
            self._modules_provider.choose_image_understanding(
                capability=self.capability or None,
                offering=self.offering or None,
            )
        )

    def _record_selected_offering(self, selected: Any) -> None:
        from .providers import (
            ProviderDiscoveryError,
            image_understanding_selection_metadata,
        )

        selection_metadata = image_understanding_selection_metadata(selected)
        if not selection_metadata["catalog_compatibility_verified"]:
            raise ProviderDiscoveryError(
                "selected Livepeer offering failed image-understanding "
                "compatibility verification"
            )
        selected_capability = str(selected.capability)
        selected_offering = str(selected.offering)
        if self.capability and self.capability != selected_capability:
            raise ProviderDiscoveryError(
                "catalog-selected image capability differs from the requested capability"
            )
        if self.offering and self.offering != selected_offering:
            raise ProviderDiscoveryError(
                "catalog-selected image offering differs from the requested offering"
            )
        self.capability = selected_capability
        self.offering = selected_offering
        self._catalog_selection_metadata = selection_metadata
        self._offering_validated = True

    def _post_primary(
        self,
        *,
        image_path: str,
        model_id: str,
        task_prompt: str,
        task: Optional[str] = None,
        text: str = "",
        timeout_seconds: float | None = None,
        max_total_units: int | None = None,
    ) -> Any:
        payload: Dict[str, Any] = {
            "model": model_id,
            "model_id": model_id,
            "input": _image_input_payload(image_path),
            "task": task or _prompt_to_task(task_prompt),
            "prompt": task_prompt,
        }
        if text:
            payload["text"] = text
        if self.use_livepeer_gateway:
            response = self._post_livepeer(
                payload=_chat_completions_payload(
                    image_path=image_path,
                    model_id=model_id,
                    prompt=text or task_prompt,
                ),
                timeout_seconds=timeout_seconds,
                max_total_units=max_total_units or self.max_total_units,
            )
            self.last_endpoint = LIVEPEER_CHAT_COMPLETIONS_ENDPOINT
        else:
            response = self._client.post(
                f"{self.base_url}{PRIMARY_VISION_ANALYZE_ENDPOINT}",
                json=payload,
                **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
            )
            self.last_endpoint = PRIMARY_VISION_ANALYZE_ENDPOINT
        return response

    def _post_compat(
        self,
        *,
        image_path: str,
        model_id: str,
        task_prompt: str,
        timeout_seconds: float | None = None,
    ) -> Any:
        payload = {
            "image": {"type": "base64", "value": _image_base64(image_path)},
            "model_id": model_id,
            "prompt": task_prompt,
        }
        response = self._client.post(
            f"{self.base_url}{COMPAT_LMM_INFER_ENDPOINT}",
            json=payload,
            **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
        )
        self.last_endpoint = COMPAT_LMM_INFER_ENDPOINT
        return response

    def _post_livepeer(
        self,
        *,
        payload: Dict[str, Any],
        timeout_seconds: float | None,
        max_total_units: int,
    ) -> Any:
        if not self.livepeer_api_key:
            raise ValueError(
                "vision_backend=livepeer_remote requires LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY "
                "or an explicit livepeer_api_key block initializer"
            )
        if self._remaining_units <= 0:
            raise RuntimeError(
                "vision analysis stopped before opening another job: "
                "max_total_units exhausted"
            )
        if self._paid_operations_opened:
            raise RuntimeError(
                "paid image understanding refuses more than one operation/job "
                "per client lifecycle"
            )
        # Burn the one-operation allowance before the open-job request so an
        # interrupted broker call cannot be retried into a second paid job.
        self._paid_operations_opened += 1
        paid = execute_paid_job(
            http_client=self._client,
            base_url=self.livepeer_base_url,
            api_key=self.livepeer_api_key,
            capability=self.capability,
            offering=self.offering,
            estimated_units=1,
            max_total_units=self._remaining_units,
            broker_call=lambda broker_url, headers: self._client.post(
                f"{broker_url.rstrip('/')}/v1/cap",
                headers=headers,
                json=payload,
                **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
            ),
            on_open=self.job_open_callback,
            timeout_seconds=timeout_seconds,
        )
        actual_units = paid.actual_units
        self._remaining_units -= actual_units
        self._total_actual_units += actual_units
        self._jobs_opened += 1
        if paid.job_id:
            self._job_ids.append(paid.job_id)
        if paid.work_id:
            self._work_ids.append(paid.work_id)
        open_snapshot = paid.raw_responses["open_job"]
        broker_snapshot = paid.raw_responses["broker"]
        settle_snapshot = paid.raw_responses["settle"]
        self.last_usage = {
            "provider": "endpoint",
            "capability": self.capability,
            "offering": self.offering,
            "actual_units": self._total_actual_units,
            "max_total_units": max_total_units,
            "remaining_units": self._remaining_units,
            "jobs_opened": self._jobs_opened,
            "job_ids": list(self._job_ids),
            "work_ids": list(self._work_ids),
            "request_id": paid.raw_responses["request_id"],
            "job_open_status": open_snapshot["status_code"],
            "inference_status": broker_snapshot["status_code"],
            "settlement_status": settle_snapshot["status_code"],
            "lifecycle_response_sha256": {
                "open_job": response_snapshot_sha256(open_snapshot),
                "inference": response_snapshot_sha256(broker_snapshot),
                "settlement": response_snapshot_sha256(settle_snapshot),
            },
            "usage_metadata_present": actual_units > 0,
            "payment_metadata_present": True,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            **self._catalog_selection_metadata,
            "catalog_selection": dict(self._catalog_selection_metadata),
            **self._model_input_metadata,
        }
        if self._remaining_units < 0:
            raise RuntimeError("vision provider exceeded max_total_units")
        return _BrokeredResponse(
            status_code=broker_snapshot["status_code"],
            body=paid.body,
            headers=broker_snapshot["headers"],
        )


class Florence2VisionRunnerClient(LivepeerImageUnderstandingClient):
    """Backward-compatible name for explicitly configured legacy callers."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        livepeer_api_key = kwargs.get("livepeer_api_key")
        if livepeer_api_key is None and len(args) > 3:
            livepeer_api_key = args[3]
        paid = bool(livepeer_api_key) or bool(kwargs.get("use_livepeer_gateway"))
        if paid:
            # Historical callers selected the gateway by supplying the key.
            kwargs["use_livepeer_gateway"] = True
        kwargs.setdefault("max_total_units", 1 if paid else 4)
        super().__init__(*args, **kwargs)

    def analyze_image(
        self,
        *,
        image_path: str,
        model_id: str = "",
        meeting_context_prompt: str = "",
        tasks: Iterable[str] = DEFAULT_FLORENCE2_TASKS,
        timeout_seconds: float | None = None,
        max_total_units: int | None = None,
    ) -> Dict[str, Any]:
        return super().analyze_image(
            image_path=image_path,
            model_id=model_id,
            meeting_context_prompt=meeting_context_prompt,
            tasks=tasks,
            timeout_seconds=timeout_seconds,
            max_total_units=max_total_units,
        )


def _validate_paid_image(image_path: Path) -> Dict[str, Any]:
    size_bytes = image_path.stat().st_size
    if size_bytes <= 0 or size_bytes > MAX_PAID_IMAGE_BYTES:
        raise ValueError(
            "paid image input must be non-empty and no larger than 1 MiB"
        )
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - package dependency
        raise RuntimeError("Pillow is required to validate paid image input") from exc
    try:
        with Image.open(image_path) as image:
            width, height = image.size
            image.verify()
    except Exception as exc:
        raise ValueError("paid vision accepts a raster image, not a video payload") from exc
    if width <= 0 or height <= 0:
        raise ValueError("paid image input has invalid dimensions")
    if width > MAX_PAID_IMAGE_SIDE_PIXELS or height > MAX_PAID_IMAGE_SIDE_PIXELS:
        raise ValueError(
            "paid image input dimensions must be at most 512px per side"
        )
    import hashlib

    digest = hashlib.sha256()
    with image_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    frame_index_match = re.search(r"frame-(\d+)", image_path.stem)
    return {
        "model_input_width": int(width),
        "model_input_height": int(height),
        "model_input_bytes": int(size_bytes),
        "model_input_sha256": digest.hexdigest(),
        "model_input_frame_index": (
            int(frame_index_match.group(1)) if frame_index_match else 0
        ),
    }


def bound_image_for_paid_model(image_path: str) -> str:
    """Materialize a bounded JPEG model input beside an extracted frame."""

    source = Path(image_path)
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - package dependency
        raise RuntimeError("Pillow is required to bound paid image input") from exc
    target = source.with_name(source.stem + ".model-input.jpg")
    try:
        with Image.open(source) as image:
            bounded = image.convert("RGB")
            bounded.thumbnail(
                (MAX_PAID_IMAGE_SIDE_PIXELS, MAX_PAID_IMAGE_SIDE_PIXELS)
            )
            bounded.save(target, format="JPEG", quality=85, optimize=True)
            if target.stat().st_size > MAX_PAID_IMAGE_BYTES:
                bounded.save(target, format="JPEG", quality=60, optimize=True)
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise ValueError("paid vision accepts a raster image, not a video payload") from exc
    _validate_paid_image(target)
    return str(target)


def normalize_florence2_analysis_response(payload: Any) -> Dict[str, Any]:
    body = _unwrap_payload(payload)
    if isinstance(body, dict) and isinstance(body.get("results"), list) and body["results"]:
        first = body["results"][0]
        if isinstance(first, dict):
            body = first
    task_outputs = _task_outputs(body)

    caption = _first_text(
        body,
        task_outputs,
        keys=("caption", "short_caption", "<CAPTION>", "CAPTION", "response"),
    )
    detailed_caption = _first_text(
        body,
        task_outputs,
        keys=("detailed_caption", "description", "<DETAILED_CAPTION>", "DETAILED_CAPTION"),
    )
    ocr_text = _first_text(
        body,
        task_outputs,
        keys=("ocr_text", "ocr", "text", "<OCR>", "OCR"),
    )

    meeting_context = _coerce_meeting_context(body)
    return {
        "caption": caption,
        "detailed_caption": detailed_caption,
        "ocr_text": ocr_text,
        "meeting_context": meeting_context,
    }


def normalize_vision_backend(backend: str, *, fallback: str = "local") -> str:
    resolved = str(backend or fallback).strip().lower().replace("-", "_")
    if resolved in {"", "default"}:
        resolved = fallback
    if resolved in {"runner", "remote_runner", "local_runner"}:
        resolved = "remote"
    if resolved in {"livepeer", "livepeer_gateway", "clearinghouse"}:
        resolved = "livepeer_remote"
    if resolved not in {"local", "remote", "livepeer_remote"}:
        raise ValueError("vision_backend must be 'local', 'remote', or 'livepeer_remote'")
    return resolved


def _json_or_text(response: Any) -> Any:
    try:
        return response.json()
    except Exception:
        return response.text


def _append_path(base_url: str, path_or_url: str) -> str:
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return path_or_url
    return f"{base_url.rstrip('/')}/{path_or_url.lstrip('/')}"


def _get_header(headers: Any, names: tuple[str, ...]) -> Optional[str]:
    for name in names:
        value = headers.get(name)
        if value is not None:
            return value
        value = headers.get(name.lower())
        if value is not None:
            return value
    return None


def _extract_actual_units(response: Any) -> int:
    actual_units = _get_header(response.headers, WORK_UNITS_HEADERS)
    if actual_units is None:
        raise RuntimeError("Broker response missing Livepeer-Work-Units header")
    try:
        return int(actual_units)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Invalid Livepeer-Work-Units header value: {actual_units!r}") from exc


def _unwrap_payload(payload: Any) -> Any:
    current = payload
    if isinstance(current, list) and current:
        current = current[0]
    if isinstance(current, dict):
        chat_text = _chat_completion_text(current)
        if chat_text and not any(
            key in current
            for key in (
                "analysis",
                "result",
                "results",
                "output",
                "data",
                "caption",
                "detailed_caption",
                "ocr_text",
                "ocr",
                "text",
            )
        ):
            return {"response": chat_text}
    while isinstance(current, dict):
        for key in ("analysis", "result", "results", "output", "data"):
            nested = current.get(key)
            if isinstance(nested, dict):
                current = nested
                break
            if isinstance(nested, list) and nested:
                current = nested[0]
                break
        else:
            return current
    return current


def _task_outputs(body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict):
        return {}
    for key in ("tasks", "task_outputs", "outputs", "predictions"):
        value = body.get(key)
        if isinstance(value, dict):
            return value
        if isinstance(value, list):
            outputs: Dict[str, Any] = {}
            for item in value:
                if not isinstance(item, dict):
                    continue
                task = item.get("task") or item.get("prompt") or item.get("name")
                if task:
                    outputs[str(task)] = item.get("text", item.get("response", item))
            if outputs:
                return outputs
    return {}


def _first_text(*payloads: Any, keys: tuple[str, ...]) -> str:
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        for key in keys:
            if key in payload:
                return _normalize_text(payload[key])
    return ""


def _coerce_meeting_context(body: Any) -> Dict[str, Any]:
    context: Any = {}
    if isinstance(body, dict):
        context = (
            body.get("meeting_context")
            or body.get("meeting_context_text")
            or body.get("screen_context")
            or body.get("visual_context")
            or {}
        )
    if isinstance(context, dict):
        text = _normalize_text(context.get("text") or context.get("response") or context.get("raw_output"))
        return {
            "supported": bool(context.get("supported", bool(text))),
            "prompt": _normalize_text(context.get("prompt")),
            "text": text,
            "error": _normalize_text(context.get("error")),
        }
    text = _normalize_text(context)
    return {"supported": bool(text), "prompt": "", "text": text, "error": ""}


def _normalize_text(value: Any) -> str:
    if not value:
        return ""
    if isinstance(value, dict):
        parts = [_normalize_text(item) for item in value.values()]
        return " ".join(part for part in parts if part).strip()
    if isinstance(value, list):
        parts = [_normalize_text(item) for item in value]
        return " ".join(part for part in parts if part).strip()
    text = str(value).strip()
    text = re.sub(r"\s+", " ", text)
    return text


def _image_base64(image_path: str) -> str:
    return base64.b64encode(Path(image_path).read_bytes()).decode("ascii")


def _image_input_payload(image_path: str) -> Dict[str, Any]:
    return {"type": "image_base64", "data": _image_base64(image_path)}


def _prompt_to_task(prompt: str) -> str:
    normalized = str(prompt or "").strip()
    mapping = {
        "<CAPTION>": "caption",
        "<DETAILED_CAPTION>": "detailed_caption",
        "<MORE_DETAILED_CAPTION>": "more_detailed_caption",
        "<OCR>": "ocr",
        "<OCR_WITH_REGION>": "ocr_with_region",
        "<OD>": "object_detection",
        "<DENSE_REGION_CAPTION>": "dense_region_caption",
        "<REGION_PROPOSAL>": "region_proposal",
        "<CAPTION_TO_PHRASE_GROUNDING>": "phrase_grounding",
        "<OPEN_VOCABULARY_DETECTION>": "open_vocabulary_detection",
        "<REGION_TO_DESCRIPTION>": "region_to_description",
        "<REGION_TO_OCR>": "region_to_ocr",
    }
    return mapping.get(normalized, "custom")


def _merge_partial_analysis(target: Dict[str, Any], partial: Dict[str, Any]) -> None:
    for key in ("caption", "detailed_caption", "ocr_text"):
        if partial.get(key):
            target[key] = partial[key]


def _best_text_from_partial(partial: Dict[str, Any]) -> str:
    for key in ("caption", "detailed_caption", "ocr_text"):
        if partial.get(key):
            return str(partial[key])
    return ""


def _normalize_response_for_task(payload: Any, task_prompt: str) -> Dict[str, Any]:
    partial = normalize_florence2_analysis_response(payload)
    generic_text = _generic_response_text(payload)
    if not generic_text:
        return partial

    task = _prompt_to_task(task_prompt)
    normalized = {
        "caption": "",
        "detailed_caption": "",
        "ocr_text": "",
        "meeting_context": partial.get("meeting_context") or {
            "supported": False,
            "prompt": "",
            "text": "",
            "error": "",
        },
    }
    if task == "caption":
        normalized["caption"] = partial.get("caption") or generic_text
        return normalized
    if task == "detailed_caption":
        normalized["detailed_caption"] = partial.get("detailed_caption") or generic_text
        return normalized
    if task == "ocr":
        normalized["ocr_text"] = partial.get("ocr_text") or generic_text
        return normalized
    normalized["caption"] = _best_text_from_partial(partial) or generic_text
    return normalized


def _generic_response_text(payload: Any) -> str:
    chat_text = _chat_completion_text(payload)
    if chat_text:
        return chat_text
    body = _unwrap_payload(payload)
    if isinstance(body, dict):
        for key in ("response", "text", "raw_output", "content"):
            if key in body:
                return _normalize_text(body[key])
    return ""


def _chat_completion_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message") or {}
    if not isinstance(message, dict):
        return ""
    return _normalize_chat_content(message.get("content"))


def _normalize_chat_content(content: Any) -> str:
    if isinstance(content, str):
        return _normalize_text(content)
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                item_type = item.get("type")
                if item_type in {None, "text", "output_text"}:
                    parts.append(_normalize_text(item.get("text") or item.get("content")))
            else:
                parts.append(_normalize_text(item))
        return " ".join(part for part in parts if part).strip()
    return _normalize_text(content)


def _chat_completions_payload(*, image_path: str, model_id: str, prompt: str) -> Dict[str, Any]:
    return {
        "model": model_id,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": str(prompt or "").strip()},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": _image_data_url(image_path),
                        },
                    },
                ],
            }
        ],
        "temperature": 0,
    }


def _image_data_url(image_path: str) -> str:
    suffix = Path(image_path).suffix.lower()
    mime_type = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }.get(suffix, "image/jpeg")
    return f"data:{mime_type};base64,{_image_base64(image_path)}"
