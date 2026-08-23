"""Shared helpers for split stock InferencePipeline integration tests."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import json
from pathlib import Path
import threading
from typing import Any, Mapping, get_args

import pytest

from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from roboflow_livepeer_blocks import load_blocks
from tests.support.paths import repo_root


ROOT = repo_root(__file__)


LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"


LIVEPEER_AUDIO_ASR = "roboflow_livepeer_blocks/livepeer_audio_asr@v1"


LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"


LIVEPEER_AUDIO_STEM = "roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1"


LIVEPEER_AUDIO_TTS = "roboflow_livepeer_blocks/livepeer_text_to_speech@v1"


LIVEPEER_GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"


LIVEPEER_IMAGE_BACKGROUND = (
    "roboflow_livepeer_blocks/livepeer_image_background_removal@v1"
)


LIVEPEER_IMAGE = "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"


LIVEPEER_IMAGE_UPSCALE = "roboflow_livepeer_blocks/livepeer_image_upscale@v1"


LIVEPEER_LOCAL_MEDIA_TRIM = "roboflow_livepeer_blocks/livepeer_local_media_trim@v1"


LIVEPEER_TEXT_TO_IMAGE = "roboflow_livepeer_blocks/livepeer_text_to_image@v1"


PIPELINE_INPUT_MATRIX = {
    LIVEPEER_AUDIO_ASR: "bounded_media_path",
    LIVEPEER_AUDIO_STEM: "bounded_media_path",
    LIVEPEER_AUDIO: "bounded_media_path",
    LIVEPEER_GATEWAY_CALL: "constant_workflow_parameter",
    LIVEPEER_IMAGE_BACKGROUND: "bounded_media_path",
    LIVEPEER_IMAGE: "per_frame_image",
    LIVEPEER_IMAGE_UPSCALE: "bounded_media_path",
    LIVEPEER_LOCAL_MEDIA_TRIM: "bounded_media_path",
    LIVEPEER_TEXT_TO_IMAGE: "constant_workflow_parameter",
    LIVEPEER_AUDIO_TTS: "constant_workflow_parameter",
    LIVEPEER_TEXT: "constant_workflow_parameter",
}


EXPECTED_BOUNDED_MEDIA_FIELDS = {
    LIVEPEER_AUDIO_ASR: ["audio_base64", "audio_path", "audio_url"],
    LIVEPEER_AUDIO_STEM: ["audio_base64", "audio_path", "audio_url"],
    LIVEPEER_AUDIO: ["audio_path"],
    LIVEPEER_IMAGE_BACKGROUND: ["image_base64", "image_path", "image_url"],
    LIVEPEER_IMAGE_UPSCALE: ["image_base64", "image_path", "image_url"],
    LIVEPEER_LOCAL_MEDIA_TRIM: ["media_path"],
}


def _chat_completion(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-pipeline-test",
        "object": "chat.completion",
        "created": 1,
        "model": payload["model"],
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _native_pipeline_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {
                "type": "WorkflowParameter",
                "name": "label",
                "default_value": "default-label",
            },
        ],
        "steps": [
            {
                "type": "roboflow_core/property_definition@v1",
                "name": "frame_number",
                "data": "$inputs.image",
                "operations": [
                    {
                        "type": "ExtractFrameMetadata",
                        "property_name": "frame_number",
                    }
                ],
            },
            {
                "type": "roboflow_core/buffer@v1",
                "name": "history",
                "data": "$steps.frame_number.output",
                "length": 3,
                "pad": False,
            },
            {
                "type": "roboflow_core/property_definition@v1",
                "name": "history_len",
                "data": "$steps.history.output",
                "operations": [{"type": "SequenceLength"}],
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "label",
                "selector": "$inputs.label",
            },
            {
                "type": "JsonField",
                "name": "frame_number",
                "selector": "$steps.frame_number.output",
            },
            {
                "type": "JsonField",
                "name": "history_len",
                "selector": "$steps.history_len.output",
            },
        ],
    }


def _mixed_pipeline_workflow() -> dict[str, Any]:
    workflow = _native_pipeline_workflow()
    workflow["steps"].append(
        {
            "type": LIVEPEER_TEXT,
            "name": "completion",
            "prompt": "$inputs.label",
            "max_tokens": 1,
            "temperature": 0.0,
        }
    )
    workflow["outputs"].append(
        {
            "type": "JsonField",
            "name": "completion",
            "selector": "$steps.completion.text",
        }
    )
    return workflow


class PipelineTextClient:
    application = "test/openai-compatible"
    request_model = application

    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self.close_count = 0

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        self.calls.append(
            {
                "payload": dict(payload),
                "timeout_seconds": timeout_seconds,
            }
        )
        prompt = payload["messages"][0]["content"]
        return _chat_completion(payload, f"completion:{prompt}")

    async def aclose(self) -> None:
        self.close_count += 1


class SlowPipelineTextClient(PipelineTextClient):
    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        await asyncio.sleep(0.05)
        return await super().complete_chat(payload, timeout_seconds=timeout_seconds)


class LoopBoundAuthorizingTextClient(PipelineTextClient):
    def __init__(self) -> None:
        super().__init__()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.loop_lock = threading.Lock()
        self.limits: Any = None
        self.in_flight = 0
        self.max_in_flight = 0

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        loop = asyncio.get_running_loop()
        with self.loop_lock:
            if self.loop is None:
                self.loop = loop
            elif self.loop is not loop:
                raise RuntimeError("shared text client used from multiple event loops")
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.limits is not None:
                self.limits.authorize(1)
            await asyncio.sleep(0.05)
            return await super().complete_chat(
                payload,
                timeout_seconds=timeout_seconds,
            )
        finally:
            with self.loop_lock:
                self.in_flight -= 1


class PipelineImageClient:
    application = "test/image-analysis"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.close_count = 0

    async def analyze_image(
        self,
        *,
        image_path: str,
        meeting_context_prompt: str = "",
        tasks: tuple[str, ...] = ("<CAPTION>",),
        timeout_seconds: float,
        capability: str = "",
        offering: str = "",
        max_total_units: int | None = None,
    ) -> Mapping[str, Any]:
        del meeting_context_prompt, tasks, timeout_seconds, capability, offering
        path = Path(image_path)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        self.calls.append(
            {
                "image_path": str(path),
                "digest": digest,
                "exists_during_call": path.is_file(),
                "max_total_units": max_total_units,
            }
        )
        return {
            "status": "completed",
            "data": {
                "caption": f"caption:{digest[:12]}",
                "actual_units": 1,
            },
            "usage": {"images": 1, "digest": digest},
            "events": [{"event_type": "vision.frame", "digest": digest}],
        }

    async def aclose(self) -> None:
        self.close_count += 1


class CloseCountingRuntime:
    def __init__(self, *, fail_code: str | None = None) -> None:
        self.fail_code = fail_code
        self.calls = 0
        self.cancel_count = 0
        self.close_count = 0

    async def execute_capability(
        self, capability_id: str, inputs: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        del capability_id, inputs
        self.calls += 1
        if self.fail_code is not None:
            raise FiniteWorkflowError(
                self.fail_code,
                "fake Livepeer provider failed",
            )
        return {
            "status": "completed",
            "data": {"text": "ok"},
            "usage": {},
            "events": [],
            "provider_metadata": {"provider": "endpoint"},
        }

    def cancel(self) -> None:
        self.cancel_count += 1

    async def aclose(self) -> None:
        self.close_count += 1


def _default_livepeer_block_discriminators() -> set[str]:
    result: set[str] = set()
    for block in load_blocks():
        annotation = block.get_manifest().model_fields["type"].annotation
        for literal in get_args(annotation):
            text = str(literal)
            if text.startswith("roboflow_livepeer_blocks/"):
                result.add(text)
    return result


def _image_pipeline_workflow(*, output_dir: str) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
        ],
        "steps": [
            {
                "type": LIVEPEER_IMAGE,
                "name": "screen",
                "image": "$inputs.image",
                "output_dir": output_dir,
                "max_total_units": 1,
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "result", "selector": "$steps.screen.result"},
            {"type": "JsonField", "name": "usage", "selector": "$steps.screen.usage"},
            {"type": "JsonField", "name": "status", "selector": "$steps.screen.status"},
        ],
    }


def _concurrent_text_pipeline_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {"type": "WorkflowParameter", "name": "label", "default_value": "default"},
        ],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "completion_a",
                "prompt": "$inputs.label",
                "max_tokens": 1,
                "temperature": 0.0,
            },
            {
                "type": LIVEPEER_TEXT,
                "name": "completion_b",
                "prompt": "$inputs.label",
                "max_tokens": 1,
                "temperature": 0.0,
            },
        ],
        "outputs": [
            {"type": "JsonField", "name": "a", "selector": "$steps.completion_a.text"},
            {"type": "JsonField", "name": "b", "selector": "$steps.completion_b.text"},
        ],
    }


def _concurrent_text_worker_workflow() -> dict[str, Any]:
    workflow = _concurrent_text_pipeline_workflow()
    workflow["inputs"] = [
        {"type": "WorkflowParameter", "name": "label", "default_value": "default"}
    ]
    return workflow


def _single_text_pipeline_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowImage", "name": "image"},
            {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
            {"type": "WorkflowParameter", "name": "label", "default_value": "default"},
        ],
        "steps": [
            {
                "type": LIVEPEER_TEXT,
                "name": "completion",
                "prompt": "$inputs.label",
                "max_tokens": 1,
                "temperature": 0.0,
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "text", "selector": "$steps.completion.text"}
        ],
    }


def _image_prediction_digests(predictions: list[dict[str, Any]]) -> list[str]:
    digests: list[str] = []
    for prediction in predictions:
        usage = prediction.get("usage")
        if isinstance(usage, list):
            usage = usage[0] if usage else {}
        if isinstance(usage, Mapping) and isinstance(usage.get("digest"), str):
            digests.append(str(usage["digest"]))
            continue
        result = prediction.get("result")
        if isinstance(result, list):
            result = result[0] if result else {}
        if isinstance(result, Mapping):
            result_usage = result.get("usage")
            if isinstance(result_usage, Mapping) and isinstance(
                result_usage.get("digest"),
                str,
            ):
                digests.append(str(result_usage["digest"]))
    return digests


def _numpy_frame(seed: int) -> Any:
    np = pytest.importorskip("numpy", reason="stock pipeline frame fixtures use numpy")
    return np.full((16, 16, 3), (seed * 53) % 255, dtype=np.uint8)


def _terminate_and_join_pipeline(pipeline: Any) -> None:
    terminate = getattr(pipeline, "terminate", None)
    if callable(terminate):
        try:
            terminate()
        except Exception:
            pass
    join = getattr(pipeline, "join", None)
    if callable(join):
        try:
            join()
        except Exception:
            pass


def _json_lines(output: str) -> list[dict[str, Any]]:
    lines = [line for line in output.splitlines() if line.strip()]
    if not lines:
        raise RuntimeError("expected at least one JSON line")
    return [json.loads(line) for line in lines]


def _status_event_name(update: Any) -> str:
    event_type = getattr(update, "event_type", "")
    return str(getattr(event_type, "name", event_type or ""))


def _status_severity_name(update: Any) -> str:
    severity = getattr(update, "severity", "")
    return str(getattr(severity, "name", severity or ""))


def _status_payload_state(update: Any) -> str:
    payload = getattr(update, "payload", {}) or {}
    if not isinstance(payload, dict):
        return ""
    state = payload.get("new_state")
    return str(getattr(state, "value", getattr(state, "name", state or "")))


def _import_from_names(node: ast.ImportFrom, *, package: str) -> list[str]:
    module = _resolve_import_from_module(node, package=package)
    if node.module:
        return [module]
    return [f"{module}.{alias.name}" for alias in node.names]


def _resolve_import_from_module(node: ast.ImportFrom, *, package: str) -> str:
    if node.level == 0:
        return node.module or ""
    package_parts = package.split(".")
    if node.level > len(package_parts):
        return node.module or ""
    base = package_parts[: len(package_parts) - node.level + 1]
    if node.module:
        base.append(node.module)
    return ".".join(base)


def _package_name_for_path(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = relative.parts
    if path.name == "__init__.py":
        return ".".join(parts)
    return ".".join(parts[:-1])
