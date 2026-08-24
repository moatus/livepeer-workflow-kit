"""Optional bounded audio consumer over the stock finite workflow host."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
import inspect
from pathlib import Path
import time
from typing import Any, Callable, Mapping, Sequence

from livepeer_roboflow.block_catalog import (
    livepeer_runtime_init_parameters,
    workflow_needs_livepeer_runtime,
)
from livepeer_roboflow.cli_contract import redact
from livepeer_roboflow.finite_workflow import (
    FiniteWorkflowError,
    _stable_stock_graph_error,
)
from livepeer_roboflow.inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from livepeer_roboflow.ingest import (
    AudioPort,
    AudioWindow,
    AudioWindowPolicy,
    MediaStatus,
    MediaTimeline,
    RoboflowVideoBinding,
    VideoPort,
    materialize_audio_windows,
)
from livepeer_roboflow.workflow_executor import parse_workflow_inputs
from livepeer_roboflow.workflow_pipeline import (
    _init_pipeline,
    _join_pipeline,
    _parse_workflow_parameters,
    _require_workflow_image_input,
    _terminate_pipeline,
)

SCHEMA_VERSION = "livepeer.live_media.event.v1"
EngineFactory = Callable[[Mapping[str, Any], Mapping[str, Any]], Any]
PipelineFactory = Callable[..., Any]
StatusUpdateHandler = Callable[[Any], None]
MediaStatusHandler = Callable[[MediaStatus], None]


@dataclass(frozen=True)
class TimelineEvent:
    """Normalized live-media application event."""

    schema_version: str
    run_id: str
    source_id: str
    timeline_id: str
    discontinuity_id: int
    event_sequence: int
    event_type: str
    start_ns: int | None
    end_ns: int | None
    state: str
    payload: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "run_id": self.run_id,
            "source_id": self.source_id,
            "timeline_id": self.timeline_id,
            "discontinuity_id": self.discontinuity_id,
            "event_sequence": self.event_sequence,
            "event_type": self.event_type,
            "start_ns": self.start_ns,
            "end_ns": self.end_ns,
            "state": self.state,
            "payload": deepcopy(dict(self.payload)),
        }


@dataclass(frozen=True)
class BoundedAudioConsumerResult:
    events: tuple[TimelineEvent, ...]
    windows: tuple[AudioWindow, ...]


@dataclass(frozen=True)
class BoundedVisualResult:
    audio: BoundedAudioConsumerResult
    visual_outputs: Sequence[Mapping[str, Any]]
    visual_event: TimelineEvent


class LiveMediaWindowedApplication:
    """Own one application runtime for bounded audio and optional visual work."""

    def __init__(
        self,
        *,
        run_id: str,
        runtime: Any,
        temp_dir: str | Path,
        engine_factory: EngineFactory | None = None,
        load_livepeer_plugin: bool = True,
    ) -> None:
        self.run_id = str(run_id)
        self.runtime = runtime
        self.temp_dir = Path(temp_dir)
        self.engine_factory = engine_factory
        self.load_livepeer_plugin = load_livepeer_plugin
        self._closed = False

    async def run_audio_windows(
        self,
        *,
        audio_port: AudioPort,
        timeline: MediaTimeline,
        workflow: Mapping[str, Any],
        policy: AudioWindowPolicy,
        max_concurrency: int = 1,
        input_name: str = "audio_path",
        retain_windows: bool = False,
        close_runtime: bool = True,
    ) -> BoundedAudioConsumerResult:
        windows: list[AudioWindow] = []
        pending: set[asyncio.Task[_WindowExecution]] = set()
        completed: list[_WindowExecution] = []
        temporary_paths: set[Path] = set()
        window_dir = self.temp_dir / "audio-windows"
        concurrency = max(1, int(max_concurrency))
        try:
            async for window in materialize_audio_windows(
                audio_port,
                output_dir=window_dir,
                policy=policy,
            ):
                windows.append(window)
                temporary_paths.add(window.path)
                task = asyncio.create_task(
                    self._execute_window(
                        workflow=workflow,
                        window=window,
                        input_name=input_name,
                        retain_window=retain_windows,
                    )
                )
                pending.add(task)
                if len(pending) >= concurrency:
                    completed.extend(await _collect_one(pending))
            while pending:
                completed.extend(await _collect_one(pending))
            completed.sort(key=lambda item: (item.window.start_ns, item.window.sequence))
            events = tuple(
                _audio_window_event(
                    run_id=self.run_id,
                    timeline=timeline,
                    execution=execution,
                    event_sequence=sequence,
                )
                for sequence, execution in enumerate(completed)
            )
            return BoundedAudioConsumerResult(
                events=events,
                windows=tuple(windows),
            )
        except BaseException:
            for task in tuple(pending):
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            raise
        finally:
            if not retain_windows:
                for path in tuple(temporary_paths):
                    path.unlink(missing_ok=True)
                try:
                    window_dir.rmdir()
                except OSError:
                    pass
            if close_runtime:
                await self.aclose()

    async def run_beside_inference_pipeline(
        self,
        *,
        video_port: VideoPort,
        video_workflow: Mapping[str, Any],
        audio_port: AudioPort,
        timeline: MediaTimeline,
        audio_workflow: Mapping[str, Any],
        policy: AudioWindowPolicy,
        video_input_entries: Sequence[str] = (),
        image_input_name: str = "image",
        video_metadata_input_name: str = "video_metadata",
        max_fps: float | int | None = None,
        max_audio_concurrency: int = 1,
        pipeline_factory: PipelineFactory | None = None,
        video_binding: RoboflowVideoBinding | None = None,
        on_media_status: MediaStatusHandler | None = None,
        status_update_handlers: Sequence[StatusUpdateHandler] = (),
        min_video_predictions: int = 0,
        video_settle_timeout_seconds: float = 5.0,
    ) -> tuple[BoundedAudioConsumerResult, tuple[Mapping[str, Any], ...]]:
        binding = (video_binding or RoboflowVideoBinding()).bind(
            video_port,
            on_media_status=on_media_status,
        )
        predictions: list[Mapping[str, Any]] = []
        pipeline: Any = None
        pipeline_holder: dict[str, Any] = {}

        def on_prediction(prediction: Any, frame: Any) -> None:
            predictions.append(redact(binding.enrich_prediction(prediction, frame)))

        audio_task: asyncio.Task[BoundedAudioConsumerResult] | None = None
        try:
            pipeline = await _run_to_thread_until_complete(
                _start_pipeline_with_runtime,
                workflow=video_workflow,
                source=binding.video_reference,
                runtime=self.runtime,
                on_prediction=on_prediction,
                input_entries=video_input_entries,
                image_input_name=image_input_name,
                video_metadata_input_name=video_metadata_input_name,
                max_fps=max_fps,
                load_livepeer_plugin=self.load_livepeer_plugin,
                pipeline_factory=pipeline_factory,
                status_update_handlers=(
                    binding.status_update_handler,
                    *tuple(status_update_handlers),
                ),
                pipeline_holder=pipeline_holder,
            )
            audio_task = asyncio.create_task(
                self.run_audio_windows(
                    audio_port=audio_port,
                    timeline=timeline,
                    workflow=audio_workflow,
                    policy=policy,
                    max_concurrency=max_audio_concurrency,
                    close_runtime=False,
                )
            )
            audio = await audio_task
            await _wait_for_predictions(
                predictions,
                minimum=min_video_predictions,
                timeout_seconds=video_settle_timeout_seconds,
            )
            return audio, tuple(predictions)
        finally:
            if audio_task is not None and not audio_task.done():
                audio_task.cancel()
            if audio_task is not None:
                await asyncio.gather(audio_task, return_exceptions=True)
            pipeline_to_close = pipeline or pipeline_holder.get("pipeline")
            if pipeline_to_close is not None:
                await _run_to_thread_until_complete(
                    _terminate_and_join_pipeline,
                    pipeline_to_close,
                )
            await self.aclose()

    async def run_beside_bounded_visual(
        self,
        *,
        visual_workflow: Mapping[str, Any],
        visual_inputs: Mapping[str, Any],
        visual_timing: Mapping[str, Any],
        audio_port: AudioPort,
        timeline: MediaTimeline,
        audio_workflow: Mapping[str, Any],
        policy: AudioWindowPolicy,
        max_audio_concurrency: int = 1,
    ) -> BoundedVisualResult:
        audio_task = asyncio.create_task(
            self.run_audio_windows(
                audio_port=audio_port,
                timeline=timeline,
                workflow=audio_workflow,
                policy=policy,
                max_concurrency=max_audio_concurrency,
                close_runtime=False,
            )
        )
        visual_task = asyncio.create_task(
            _run_to_thread_until_complete(
                execute_stock_workflow_with_runtime,
                visual_workflow,
                runtime=self.runtime,
                inputs=visual_inputs,
                engine_factory=self.engine_factory,
                load_livepeer_plugin=self.load_livepeer_plugin,
            )
        )
        try:
            audio, visual_outputs = await asyncio.gather(audio_task, visual_task)
            visual_event = _visual_event(
                run_id=self.run_id,
                timeline=timeline,
                timing=visual_timing,
                outputs=visual_outputs,
                event_sequence=len(audio.events),
            )
            return BoundedVisualResult(
                audio=audio,
                visual_outputs=visual_outputs,
                visual_event=visual_event,
            )
        finally:
            if not audio_task.done():
                audio_task.cancel()
            if not visual_task.done():
                visual_task.cancel()
            await asyncio.gather(audio_task, visual_task, return_exceptions=True)
            await self.aclose()

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        closer = getattr(self.runtime, "aclose", None)
        if callable(closer):
            result = closer()
            if inspect.isawaitable(result):
                await result
            return
        close = getattr(self.runtime, "close", None)
        if callable(close):
            close()

    async def _execute_window(
        self,
        *,
        workflow: Mapping[str, Any],
        window: AudioWindow,
        input_name: str,
        retain_window: bool,
    ) -> "_WindowExecution":
        try:
            outputs = await _run_to_thread_until_complete(
                execute_stock_workflow_with_runtime,
                workflow,
                runtime=self.runtime,
                inputs={input_name: str(window.path)},
                engine_factory=self.engine_factory,
                load_livepeer_plugin=self.load_livepeer_plugin,
            )
            return _WindowExecution(window=window, outputs=outputs)
        finally:
            if not retain_window:
                window.path.unlink(missing_ok=True)


@dataclass(frozen=True)
class _WindowExecution:
    window: AudioWindow
    outputs: Sequence[Mapping[str, Any]]


def execute_stock_workflow_with_runtime(
    workflow: Mapping[str, Any],
    *,
    runtime: Any,
    inputs: Mapping[str, Any],
    engine_factory: EngineFactory | None = None,
    load_livepeer_plugin: bool = True,
) -> Sequence[Mapping[str, Any]]:
    """Execute one finite workflow through stock ``ExecutionEngine``."""

    if engine_factory is None:
        configure_workflow_only_inference(
            plugin=DEFAULT_WORKFLOWS_PLUGIN if load_livepeer_plugin else None
        )
    runtime_parameters = _workflow_runtime_parameters(workflow, inputs)
    init_parameters = (
        livepeer_runtime_init_parameters(runtime)
        if workflow_needs_livepeer_runtime(workflow)
        else {}
    )
    try:
        engine = (
            engine_factory(workflow, init_parameters)
            if engine_factory is not None
            else _stock_engine(workflow, init_parameters)
        )
        outputs = engine.run(runtime_parameters=dict(runtime_parameters))
    except FiniteWorkflowError:
        raise
    except Exception as exc:
        raise _stable_stock_graph_error(exc) from exc
    if not isinstance(outputs, list) or not all(
        isinstance(item, Mapping) for item in outputs
    ):
        raise FiniteWorkflowError(
            "workflow_result_invalid",
            "stock Roboflow workflow did not return output objects",
        )
    safe_outputs = redact(outputs)
    return [deepcopy(dict(item)) for item in safe_outputs]


def _stock_engine(workflow: Mapping[str, Any], init_parameters: Mapping[str, Any]) -> Any:
    from inference.core.workflows.execution_engine.core import ExecutionEngine

    return ExecutionEngine.init(
        workflow_definition=deepcopy(dict(workflow)),
        init_parameters=dict(init_parameters),
        max_concurrent_steps=1,
    )


def _workflow_runtime_parameters(
    workflow: Mapping[str, Any],
    inputs: Mapping[str, Any],
) -> Mapping[str, Any]:
    entries = tuple(
        f"{name}={_json_input(value)}"
        for name, value in sorted(inputs.items(), key=lambda item: str(item[0]))
    )
    return parse_workflow_inputs(workflow, entries)


def _json_input(value: Any) -> str:
    import json

    return json.dumps(value)


async def _collect_one(
    pending: set[asyncio.Task[_WindowExecution]],
) -> tuple[_WindowExecution, ...]:
    done, remaining = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
    pending.clear()
    pending.update(remaining)
    collected: list[_WindowExecution] = []
    for task in done:
        collected.append(await task)
    return tuple(collected)


def _audio_window_event(
    *,
    run_id: str,
    timeline: MediaTimeline,
    execution: _WindowExecution,
    event_sequence: int,
) -> TimelineEvent:
    window = execution.window
    return TimelineEvent(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        source_id=window.source_id,
        timeline_id=timeline.timeline_id,
        discontinuity_id=window.discontinuity_id,
        event_sequence=event_sequence,
        event_type="audio.window.completed",
        start_ns=window.start_ns,
        end_ns=window.end_ns,
        state="final",
        payload={
            "window": _window_event_payload(window),
            "outputs": redact(deepcopy([dict(item) for item in execution.outputs])),
        },
    )


def _window_event_payload(window: AudioWindow) -> dict[str, Any]:
    payload = dict(window.as_dict())
    payload.pop("path", None)
    payload["temporary_input_removed"] = not window.path.exists()
    return payload


def _visual_event(
    *,
    run_id: str,
    timeline: MediaTimeline,
    timing: Mapping[str, Any],
    outputs: Sequence[Mapping[str, Any]],
    event_sequence: int,
) -> TimelineEvent:
    return TimelineEvent(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        source_id=str(timing.get("source_id") or "source"),
        timeline_id=timeline.timeline_id,
        discontinuity_id=int(timing.get("discontinuity_id") or 0),
        event_sequence=event_sequence,
        event_type="visual.prediction",
        start_ns=timing.get("start_ns") if isinstance(timing.get("start_ns"), int) else None,
        end_ns=timing.get("end_ns") if isinstance(timing.get("end_ns"), int) else None,
        state="final",
        payload={"outputs": redact(deepcopy([dict(item) for item in outputs]))},
    )


def _start_pipeline_with_runtime(
    *,
    workflow: Mapping[str, Any],
    source: str | int | Callable[[], Any],
    runtime: Any,
    on_prediction: Callable[[Any, Any], None],
    input_entries: Sequence[str],
    image_input_name: str,
    video_metadata_input_name: str,
    max_fps: float | int | None,
    load_livepeer_plugin: bool,
    pipeline_factory: PipelineFactory | None,
    status_update_handlers: Sequence[StatusUpdateHandler],
    pipeline_holder: dict[str, Any] | None = None,
) -> Any:
    if pipeline_factory is None:
        configure_workflow_only_inference(
            plugin=DEFAULT_WORKFLOWS_PLUGIN if load_livepeer_plugin else None
        )
    _require_workflow_image_input(workflow, image_input_name)
    parameters = _parse_workflow_parameters(workflow, input_entries)
    init_parameters = (
        livepeer_runtime_init_parameters(runtime)
        if workflow_needs_livepeer_runtime(workflow)
        else {}
    )
    pipeline: Any = None
    try:
        pipeline = _init_pipeline(
            pipeline_factory=pipeline_factory,
            load_livepeer_plugin=load_livepeer_plugin,
            video_reference=source,
            workflow=workflow,
            init_parameters=init_parameters,
            image_input_name=image_input_name,
            video_metadata_input_name=video_metadata_input_name,
            parameters=parameters,
            max_fps=max_fps,
            on_prediction=on_prediction,
            status_update_handlers=status_update_handlers,
        )
        if pipeline_holder is not None:
            pipeline_holder["pipeline"] = pipeline
        pipeline.start(use_main_thread=False)
        return pipeline
    except FiniteWorkflowError:
        if pipeline is not None:
            _terminate_and_join_pipeline_suppressing_errors(pipeline)
            if pipeline_holder is not None:
                pipeline_holder.pop("pipeline", None)
        raise
    except Exception as exc:
        if pipeline is not None:
            _terminate_and_join_pipeline_suppressing_errors(pipeline)
            if pipeline_holder is not None:
                pipeline_holder.pop("pipeline", None)
        raise _stable_stock_graph_error(exc) from exc


async def _wait_for_predictions(
    predictions: Sequence[Mapping[str, Any]],
    *,
    minimum: int,
    timeout_seconds: float,
) -> None:
    if minimum <= 0:
        return
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    while len(predictions) < minimum and time.monotonic() < deadline:
        await asyncio.sleep(0.02)


def _terminate_and_join_pipeline(pipeline: Any) -> None:
    _terminate_pipeline(pipeline)
    _join_pipeline(pipeline)


def _terminate_and_join_pipeline_suppressing_errors(pipeline: Any) -> None:
    try:
        _terminate_and_join_pipeline(pipeline)
    except Exception:
        pass


async def _run_to_thread_until_complete(
    function: Callable[..., Any],
    *args: Any,
    **kwargs: Any,
) -> Any:
    thread_task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(thread_task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if current is not None:
            uncancel = getattr(current, "uncancel", None)
            while callable(uncancel) and current.cancelling():
                uncancel()
        try:
            await asyncio.shield(thread_task)
        except Exception:
            pass
        raise


__all__ = [
    "BoundedAudioConsumerResult",
    "BoundedVisualResult",
    "LiveMediaWindowedApplication",
    "TimelineEvent",
    "execute_stock_workflow_with_runtime",
]
