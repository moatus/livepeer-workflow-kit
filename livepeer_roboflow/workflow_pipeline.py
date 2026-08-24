"""Thin stock-Roboflow ``InferencePipeline`` integration for video workflows."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import threading
from typing import Any, Callable, Mapping, Sequence

from .finite_workflow import (
    FiniteWorkflowError,
    _canonical_json_bytes,
    _stable_stock_graph_error,
)
from .block_catalog import livepeer_runtime_init_parameters
from .inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from . import runtime as runtime_module
from .runtime import close_runtime_sync, validate_livepeer_runtime_options
from .workflow_executor import (
    _DeferredLivepeerRuntime,
    create_cli_livepeer_runtime,
    load_workflow_json,
    parse_workflow_inputs,
    workflow_contains_livepeer_block,
)


PredictionCallback = Callable[[Any, Any], None]
StatusUpdateHandler = Callable[[Any], None]


@dataclass(frozen=True)
class WorkflowPipelineResult:
    workflow: Mapping[str, Any]
    inputs: Mapping[str, Any]
    workflow_sha256: str
    inputs_sha256: str
    contains_livepeer_blocks: bool
    prediction_count: int
    state: str = "completed"
    termination_reason: str | None = None


class WorkflowPipelineTermination(BaseException):
    """Controlled stock-pipeline termination requested by the owning CLI."""

    def __init__(self, summary: str) -> None:
        super().__init__(summary)
        self.summary = summary


def run_workflow_pipeline(
    workflow: Mapping[str, Any],
    *,
    source: str | Path | int | Callable[[], Any],
    on_prediction: PredictionCallback,
    input_entries: Sequence[str] = (),
    image_input_name: str = "image",
    video_metadata_input_name: str = "video_metadata",
    max_fps: float | int | None = None,
    provider: str | None = None,
    max_price_wei: str | int | None = None,
    allow_unpriced_gateway_spend: bool = False,
    operation_timeout_seconds: str | int | float | None = None,
    load_livepeer_plugin: bool = True,
    status_update_handlers: Sequence[StatusUpdateHandler] = (),
    pipeline_factory: Callable[..., Any] | None = None,
    require_local_file_source: bool = True,
    termination_reason: Callable[[], str | None] | None = None,
) -> WorkflowPipelineResult:
    """Run a workflow through stock ``InferencePipeline`` until EOF."""

    livepeer_environ = dict(os.environ)
    video_reference = _video_reference(
        source,
        require_local_file=require_local_file_source,
    )
    configure_workflow_only_inference(
        plugin=DEFAULT_WORKFLOWS_PLUGIN if load_livepeer_plugin else None
    )
    _require_workflow_image_input(workflow, image_input_name)
    parameters = _parse_workflow_parameters(workflow, input_entries)
    uses_livepeer = workflow_contains_livepeer_block(workflow)
    init_parameters: dict[str, Any] = {}
    runtime: Any = None
    runtime_ref: _DeferredLivepeerRuntime | None = None
    if uses_livepeer:
        validate_livepeer_runtime_options(
            provider=provider,
            max_price_wei=max_price_wei,
            allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
        )
        if operation_timeout_seconds is not None:
            runtime_module._parse_timeout_seconds_for_option(
                operation_timeout_seconds,
                option_name="--operation-timeout-seconds",
            )
        runtime_ref = _DeferredLivepeerRuntime()
        init_parameters.update(livepeer_runtime_init_parameters(runtime_ref))

    error_updates: list[Any] = []
    prediction_count = 0
    pipeline: Any = None
    joined = False
    terminated = False
    runtime_cancelled = False
    lifecycle_lock = threading.Lock()
    termination_thread: threading.Thread | None = None

    def _on_prediction(prediction: Any, video_frame: Any) -> None:
        nonlocal prediction_count
        prediction_count += 1
        on_prediction(prediction, video_frame)

    def _status_update(update: Any) -> None:
        if _is_terminal_error_status(update):
            if _termination_reason() is None:
                _record_error_update(update)
            if uses_livepeer:
                _cancel_owned_runtime()
            _request_pipeline_termination()
        for handler in status_update_handlers:
            try:
                handler(update)
            except Exception:
                continue

    def _record_error_update(update: Any) -> None:
        with lifecycle_lock:
            error_updates.append(update)

    def _first_error_update() -> Any | None:
        with lifecycle_lock:
            if not error_updates:
                return None
            return error_updates[0]

    def _claim_pipeline_for_termination() -> Any | None:
        nonlocal terminated
        with lifecycle_lock:
            if pipeline is None or joined or terminated:
                return None
            terminated = True
            return pipeline

    def _request_pipeline_termination() -> None:
        nonlocal termination_thread
        target = _claim_pipeline_for_termination()
        if target is None:
            return
        thread = threading.Thread(
            target=_terminate_pipeline,
            args=(target,),
            name="livepeer-workflow-pipeline-terminator",
            daemon=True,
        )
        with lifecycle_lock:
            termination_thread = thread
        thread.start()

    def _terminate_owned_pipeline() -> None:
        target = _claim_pipeline_for_termination()
        if target is not None:
            _terminate_pipeline(target)

    def _cancel_owned_runtime() -> None:
        nonlocal runtime_cancelled
        if not uses_livepeer:
            return
        with lifecycle_lock:
            if runtime_cancelled:
                return
            runtime_cancelled = True
        _cancel_runtime(runtime_ref)

    def _join_owned_pipeline() -> None:
        nonlocal joined
        if pipeline is None:
            return
        with lifecycle_lock:
            if joined:
                return
            target = pipeline
        _join_pipeline(target)
        with lifecycle_lock:
            joined = True
        _join_termination_thread()

    def _join_termination_thread() -> None:
        with lifecycle_lock:
            thread = termination_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _termination_reason() -> str | None:
        if termination_reason is None:
            return None
        try:
            reason = termination_reason()
        except Exception:
            return None
        return reason or None

    def _result(
        *, state: str = "completed", reason: str | None = None
    ) -> WorkflowPipelineResult:
        return WorkflowPipelineResult(
            workflow=deepcopy(dict(workflow)),
            inputs=deepcopy(dict(parameters)),
            workflow_sha256=hashlib.sha256(_canonical_json_bytes(workflow)).hexdigest(),
            inputs_sha256=hashlib.sha256(_canonical_json_bytes(parameters)).hexdigest(),
            contains_livepeer_blocks=uses_livepeer,
            prediction_count=prediction_count,
            state=state,
            termination_reason=reason,
        )

    try:
        pipeline = _init_pipeline(
            pipeline_factory=pipeline_factory,
            load_livepeer_plugin=load_livepeer_plugin,
            video_reference=video_reference,
            workflow=workflow,
            init_parameters=init_parameters,
            image_input_name=image_input_name,
            video_metadata_input_name=video_metadata_input_name,
            parameters=parameters,
            max_fps=max_fps,
            on_prediction=_on_prediction,
            status_update_handlers=(_status_update,),
        )
        if (status_error := _first_error_update()) is not None:
            _request_pipeline_termination()
            _join_owned_pipeline()
            raise _pipeline_status_error(status_error, runtime_ref=runtime_ref)
        if uses_livepeer:
            runtime = create_cli_livepeer_runtime(
                provider=provider,
                max_price_wei=max_price_wei,
                timeout_seconds=None,
                allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
                operation_timeout_seconds=operation_timeout_seconds,
                execution_mode="pipeline",
                environ=livepeer_environ,
            )
            runtime_ref.bind(runtime)  # type: ignore[union-attr]
        if (reason := _termination_reason()) is not None:
            if uses_livepeer:
                _cancel_owned_runtime()
            _terminate_owned_pipeline()
            _join_owned_pipeline()
            return _result(state="terminated", reason=reason)
        pipeline.start(use_main_thread=True)
        _join_owned_pipeline()
        if (reason := _termination_reason()) is not None:
            if uses_livepeer:
                _cancel_owned_runtime()
            return _result(state="terminated", reason=reason)
        if (status_error := _first_error_update()) is not None:
            if uses_livepeer:
                _cancel_owned_runtime()
            raise _pipeline_status_error(status_error, runtime_ref=runtime_ref)
    except WorkflowPipelineTermination as exc:
        if uses_livepeer:
            _cancel_owned_runtime()
        _terminate_owned_pipeline()
        _join_owned_pipeline()
        return _result(state="terminated", reason=exc.summary)
    except FiniteWorkflowError:
        if uses_livepeer:
            _cancel_owned_runtime()
        _terminate_owned_pipeline()
        _join_owned_pipeline()
        raise
    except Exception as exc:
        if uses_livepeer:
            _cancel_owned_runtime()
        _terminate_owned_pipeline()
        _join_owned_pipeline()
        raise _stable_stock_graph_error(exc) from exc
    except BaseException:
        if uses_livepeer:
            _cancel_owned_runtime()
        _terminate_owned_pipeline()
        _join_owned_pipeline()
        raise
    finally:
        if runtime_ref is not None:
            close_runtime_sync(runtime_ref)

    return _result()


def _init_pipeline(
    *,
    pipeline_factory: Callable[..., Any] | None,
    load_livepeer_plugin: bool,
    video_reference: str | int | Callable[[], Any],
    workflow: Mapping[str, Any],
    init_parameters: Mapping[str, Any],
    image_input_name: str,
    video_metadata_input_name: str,
    parameters: Mapping[str, Any],
    max_fps: float | int | None,
    on_prediction: PredictionCallback,
    status_update_handlers: Sequence[StatusUpdateHandler],
) -> Any:
    kwargs = {
        "video_reference": video_reference,
        "workflow_specification": deepcopy(dict(workflow)),
        "image_input_name": image_input_name,
        "video_metadata_input_name": video_metadata_input_name,
        "workflows_parameters": dict(parameters),
        "workflow_init_parameters": dict(init_parameters),
        "on_prediction": on_prediction,
        "status_update_handlers": list(status_update_handlers),
        "max_fps": max_fps,
        "serialize_results": True,
    }
    if pipeline_factory is not None:
        return pipeline_factory(**kwargs)
    return _stock_pipeline(load_livepeer_plugin=load_livepeer_plugin, **kwargs)


def _stock_pipeline(*, load_livepeer_plugin: bool, **kwargs: Any) -> Any:
    configure_workflow_only_inference(
        plugin=DEFAULT_WORKFLOWS_PLUGIN if load_livepeer_plugin else None
    )
    from inference import InferencePipeline

    return InferencePipeline.init_with_workflow(**kwargs)


def _video_reference(
    source: str | Path | int | Callable[[], Any], *, require_local_file: bool
) -> str | int | Callable[[], Any]:
    if callable(source):
        if not require_local_file:
            return source
        raise FiniteWorkflowError(
            "workflow_pipeline_source_invalid",
            "stock pipeline tracer requires one local video file source",
        )
    if isinstance(source, int) and not isinstance(source, bool):
        if not require_local_file and source >= 0:
            return source
        raise FiniteWorkflowError(
            "workflow_pipeline_source_invalid",
            "stock pipeline tracer requires one local video file source",
        )
    if isinstance(source, Path):
        path = source.expanduser()
        if require_local_file:
            if not path.is_file():
                raise FiniteWorkflowError(
                    "workflow_pipeline_source_invalid",
                    "stock pipeline tracer requires one local video file source",
                )
            return str(path)
        return str(path)
    if isinstance(source, str) and source.strip():
        if not require_local_file:
            stripped = source.strip()
            if stripped.isascii() and stripped.isdecimal():
                return int(stripped)
            return source
        path = Path(source).expanduser()
    else:
        raise FiniteWorkflowError(
            "workflow_pipeline_source_invalid",
            "stock pipeline requires one non-empty source reference",
        )
    if not path.is_file():
        raise FiniteWorkflowError(
            "workflow_pipeline_source_invalid",
            "stock pipeline tracer requires one local video file source",
        )
    return str(path)


def _parse_workflow_parameters(
    workflow: Mapping[str, Any], input_entries: Sequence[str]
) -> Mapping[str, Any]:
    parameter_workflow = deepcopy(dict(workflow))
    inputs = workflow.get("inputs", [])
    if isinstance(inputs, Sequence) and not isinstance(inputs, (str, bytes)):
        parameter_workflow["inputs"] = [
            deepcopy(dict(item))
            for item in inputs
            if isinstance(item, Mapping)
            and item.get("type") in {"WorkflowParameter", "InferenceParameter"}
        ]
    else:
        parameter_workflow["inputs"] = []
    return parse_workflow_inputs(parameter_workflow, input_entries)


def _require_workflow_image_input(
    workflow: Mapping[str, Any], image_input_name: str
) -> None:
    if not str(image_input_name or "").strip():
        raise FiniteWorkflowError(
            "workflow_image_input_missing", "pipeline image input name is required"
        )
    inputs = workflow.get("inputs", [])
    if not isinstance(inputs, Sequence) or isinstance(inputs, (str, bytes)):
        raise FiniteWorkflowError(
            "workflow_image_input_missing",
            "pipeline workflow must declare a WorkflowImage input",
        )
    for item in inputs:
        if (
            isinstance(item, Mapping)
            and item.get("type") in {"WorkflowImage", "InferenceImage"}
            and item.get("name") == image_input_name
        ):
            return
    raise FiniteWorkflowError(
        "workflow_image_input_missing",
        f"pipeline workflow must declare {image_input_name!r} as WorkflowImage",
    )


def _is_terminal_error_status(update: Any) -> bool:
    severity = getattr(update, "severity", None)
    name = str(getattr(severity, "name", severity or "")).upper()
    if name != "ERROR":
        return False
    event_type = getattr(update, "event_type", None)
    event_name = str(getattr(event_type, "name", event_type or "")).upper()
    return event_name != "SOURCE_ERROR"


def _pipeline_status_error(
    update: Any,
    *,
    runtime_ref: _DeferredLivepeerRuntime | None = None,
) -> FiniteWorkflowError:
    product_error = _runtime_product_error(runtime_ref) or _status_product_error(update)
    if product_error is not None:
        return product_error
    event_type = getattr(update, "event_type", "error")
    event_name = str(getattr(event_type, "name", event_type or "error"))
    return FiniteWorkflowError(
        "workflow_pipeline_failed",
        f"stock Roboflow pipeline reported {event_name}",
    )


def _runtime_product_error(
    runtime_ref: _DeferredLivepeerRuntime | None,
) -> FiniteWorkflowError | None:
    if runtime_ref is None:
        return None
    try:
        return runtime_ref.first_safe_error()
    except Exception:
        return None


def _status_product_error(update: Any) -> FiniteWorkflowError | None:
    pending: list[Any] = [update]
    visited: set[int] = set()
    while pending and len(visited) < 24:
        current = pending.pop(0)
        if current is None or id(current) in visited:
            continue
        visited.add(id(current))
        if isinstance(current, FiniteWorkflowError):
            return current
        if isinstance(current, BaseException):
            mapped = _stable_stock_graph_error(current)
            if mapped.code != "workflow_graph_invalid":
                return mapped
            pending.extend(
                (
                    getattr(current, "__cause__", None),
                    getattr(current, "__context__", None),
                    getattr(current, "inner_error", None),
                )
            )
            continue
        if isinstance(current, Mapping):
            pending.extend(current.values())
            continue
        for attr in ("error", "exception", "inner_error", "cause", "payload"):
            try:
                value = getattr(current, attr, None)
            except Exception:
                continue
            if value is not None:
                pending.append(value)
    return None


def _terminate_pipeline(pipeline: Any) -> None:
    terminate = getattr(pipeline, "terminate", None)
    if callable(terminate):
        try:
            terminate()
        except Exception:
            return


def _join_pipeline(pipeline: Any) -> None:
    join = getattr(pipeline, "join", None)
    if callable(join):
        try:
            join()
        except Exception:
            return


def _cancel_runtime(runtime: Any) -> None:
    cancel = getattr(runtime, "cancel", None)
    if callable(cancel):
        try:
            cancel()
        except Exception:
            return


__all__ = [
    "WorkflowPipelineResult",
    "WorkflowPipelineTermination",
    "load_workflow_json",
    "run_workflow_pipeline",
]
