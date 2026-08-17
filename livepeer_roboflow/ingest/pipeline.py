"""Stock Roboflow ``InferencePipeline`` runner for portable image workflows."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime
from typing import Any, Callable, Optional

from ..session_runtime.timebase import MediaTimebase, SharedAVTimebase


def workflow_uses_image_input(workflow: Any, name: str = "image") -> bool:
    if not isinstance(workflow, dict):
        return False
    return any(
        isinstance(item, dict)
        and item.get("type") in {"WorkflowImage", "InferenceImage"}
        and item.get("name") == name
        for item in workflow.get("inputs", [])
    )


def _open_stock_video_producer(video_reference: str) -> Any:
    """Open a video with the producer shipped by the installed inference package."""

    from ..inference_environment import configure_workflow_only_inference

    configure_workflow_only_inference()
    from inference.core.interfaces.camera.video_source import CV2VideoFrameProducer

    return CV2VideoFrameProducer(video_reference)


class _NonReconnectableVideoProducer:
    """Delegate stock decoding while declaring a one-shot relay non-reconnectable."""

    def __init__(self, producer: Any) -> None:
        self._producer = producer

    def __getattr__(self, name: str) -> Any:
        return getattr(self._producer, name)

    def discover_source_properties(self) -> Any:
        properties = self._producer.discover_source_properties()
        return replace(properties, is_reconnectable=False)


class _FiniteRelayReference:
    """Lazy stock producer factory accepted by vanilla ``VideoSource.init``.

    A file relayed through ffmpeg over TCP is finite even though OpenCV sees a
    network URI.  Laziness preserves the stock pipeline's startup ordering; the
    property wrapper only disables its live-stream reconnection loop after EOF.
    """

    def __init__(self, video_reference: str) -> None:
        self.video_reference = video_reference

    def __call__(self) -> Any:
        return _NonReconnectableVideoProducer(
            _open_stock_video_producer(self.video_reference)
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(video_reference={self.video_reference!r})"
        )


class InferencePipelineWorkflowRunner:
    """Cancellable adapter around the unmodified Roboflow video pipeline."""

    def __init__(
        self,
        *,
        video_reference: str | int,
        pipeline_factory: Optional[Callable[..., Any]] = None,
        image_input_name: str = "image",
        max_fps: Optional[float] = None,
        shared_timebase: Optional[SharedAVTimebase] = None,
        pts_tracker: Any = None,
        finite_source: bool = False,
    ) -> None:
        self.video_reference = video_reference
        self.image_input_name = image_input_name
        self.max_fps = max_fps
        self.shared_timebase = shared_timebase
        self.pts_tracker = pts_tracker
        self.finite_source = bool(finite_source)
        self._pipeline_factory = pipeline_factory
        self._pipeline: Any = None
        self._lock = threading.Lock()

    @staticmethod
    def _stock_factory(**kwargs: Any) -> Any:
        # Match the stock ExecutionEngine plugin-discovery contract.  The default
        # non-pipeline runner already establishes these values, but
        # InferencePipeline initializes its own engine and therefore needs the
        # same configuration before importing ``inference``.
        from ..inference_environment import configure_workflow_only_inference

        configure_workflow_only_inference()
        from inference import InferencePipeline

        return InferencePipeline.init_with_workflow(**kwargs)

    def __call__(
        self,
        workflow_definition: Any,
        runtime_parameters: dict[str, Any],
    ) -> Any:
        if not workflow_uses_image_input(workflow_definition, self.image_input_name):
            raise ValueError(
                f"workflow must declare {self.image_input_name!r} as WorkflowImage"
            )
        predictions: list[Any] = []
        error_updates: list[Any] = []
        first_frame_timestamp: Optional[datetime] = None

        def _sink(prediction: Any, frame: Any) -> None:
            nonlocal first_frame_timestamp
            frames = frame if isinstance(frame, list) else [frame]
            if self.shared_timebase is not None:
                for item in frames:
                    frame_id = getattr(item, "frame_id", None)
                    if self.pts_tracker is not None and frame_id is not None:
                        media_pts = self.pts_tracker.video_pts(int(frame_id))
                        if media_pts is not None:
                            self.shared_timebase.observe("video", media_pts)
                            continue
                    fps = getattr(item, "fps", None) or self.max_fps
                    if frame_id is not None and fps:
                        self.shared_timebase.observe("video", float(frame_id) / float(fps))
                        continue
                    timestamp = getattr(item, "frame_timestamp", None)
                    if isinstance(timestamp, datetime):
                        if first_frame_timestamp is None:
                            first_frame_timestamp = timestamp
                        self.shared_timebase.observe(
                            "video",
                            max(
                                0.0,
                                (timestamp - first_frame_timestamp).total_seconds(),
                            ),
                        )
            if isinstance(prediction, list):
                predictions.extend(prediction)
            else:
                predictions.append(prediction)

        def _status(update: Any) -> None:
            severity = getattr(update, "severity", None)
            severity_name = str(getattr(severity, "name", severity or "")).upper()
            if severity_name == "ERROR":
                error_updates.append(update)

        declared_parameters = {
            str(item.get("name"))
            for item in workflow_definition.get("inputs", [])
            if isinstance(item, dict)
            and item.get("type") == "WorkflowParameter"
            and item.get("name")
        }
        workflow_parameters = {
            key: value
            for key, value in runtime_parameters.items()
            if key in declared_parameters
        }
        factory = self._pipeline_factory or self._stock_factory
        video_reference: Any = self.video_reference
        if self.finite_source and isinstance(video_reference, str):
            video_reference = _FiniteRelayReference(video_reference)
        workflow_init_parameters = {
            key: value
            for key, value in runtime_parameters.items()
            if key
            in {
                "roboflow_api_key",
                "roboflow_inference_url",
                "vision_backend",
                "florence2_runner_url",
                "livepeer_api_key",
                "livepeer_base_url",
            }
            and value not in (None, "")
        }
        # SessionRuntime keeps audio and vision capability names distinct.
        # Roboflow block initializers use the generic vision_* names, so retain
        # the broker-selected image-understanding identity when crossing into
        # the stock InferencePipeline engine.
        for source, target in (
            ("vision_livepeer_capability", "vision_capability"),
            ("vision_livepeer_offering", "vision_offering"),
        ):
            value = runtime_parameters.get(source)
            if value not in (None, ""):
                workflow_init_parameters[target] = value
        # Stock Roboflow resolves a plugin's registered, namespaced initializer
        # before an unqualified explicit parameter. Supply the explicit plugin
        # namespace as well so broker bindings win over environment defaults.
        workflow_init_parameters.update(
            {
                f"roboflow_livepeer_blocks.{key}": value
                for key, value in tuple(workflow_init_parameters.items())
            }
        )
        pipeline = factory(
            video_reference=video_reference,
            workflow_specification=workflow_definition,
            image_input_name=self.image_input_name,
            workflows_parameters=workflow_parameters,
            workflow_init_parameters=workflow_init_parameters,
            on_prediction=_sink,
            status_update_handlers=[_status],
            max_fps=self.max_fps,
            serialize_results=True,
        )
        with self._lock:
            self._pipeline = pipeline
        try:
            # SessionRuntime already runs this callable on its supervised worker.
            pipeline.start(use_main_thread=True)
            pipeline.join()
            if error_updates:
                update = error_updates[0]
                payload = getattr(update, "payload", {}) or {}
                message = payload.get("error_message") or str(payload) or "unknown error"
                raise RuntimeError(
                    f"InferencePipeline {getattr(update, 'event_type', 'error')}: {message}"
                )
        finally:
            with self._lock:
                self._pipeline = None
        return predictions

    def cancel(self, reason: str = "") -> None:
        del reason
        with self._lock:
            pipeline = self._pipeline
        if pipeline is not None:
            pipeline.terminate()


class AVInferencePipelineRunner:
    """Run stock video inference and runtime PCM transcription concurrently."""

    def __init__(
        self,
        *,
        video_runner: InferencePipelineWorkflowRunner,
        resolved_source: Any,
        audio_runner: Any,
        timebase: MediaTimebase,
        cancellation_grace_seconds: float = 5.0,
    ) -> None:
        self.video_runner = video_runner
        self.resolved_source = resolved_source
        self.audio_runner = audio_runner
        self.shared_timebase = SharedAVTimebase(timebase)
        self.video_runner.shared_timebase = self.shared_timebase
        self.video_runner.pts_tracker = resolved_source.media_pts_tracker
        self.cancellation_grace_seconds = float(cancellation_grace_seconds)

    def __call__(self, workflow_definition: Any, runtime_parameters: dict[str, Any]) -> Any:
        outcome: dict[str, Any] = {}
        error: list[BaseException] = []
        finite_runner_eof = (
            str(runtime_parameters.get("provider") or "") == "runner"
            and str(runtime_parameters.get("audio_transcription_mode") or "")
            == "bounded_http_at_eof"
            and bool(self.resolved_source.plan.metadata.get("finite_source", False))
        )

        def _audio() -> None:
            try:
                outcome["audio"] = self.audio_runner(
                    self.resolved_source,
                    runtime_parameters=runtime_parameters,
                    shared_timebase=self.shared_timebase,
                )
            except BaseException as exc:  # noqa: BLE001 - re-raised on supervisor
                error.append(exc)

        audio_thread = threading.Thread(
            target=_audio,
            name="livepeer-runtime-audio-tap",
            daemon=False,
        )
        audio_thread.start()
        video_failed = False
        try:
            video_result = self.video_runner(workflow_definition, runtime_parameters)
        except BaseException as video_error:
            video_failed = True
            self.resolved_source.stop()
            _cancel_audio_runner(self.audio_runner, "video workflow failed")
            audio_thread.join(timeout=max(0.0, self.cancellation_grace_seconds))
            if audio_thread.is_alive():
                raise RuntimeError(
                    "runtime audio worker violated the bounded shutdown contract "
                    "after video failure"
                ) from video_error
            raise
        finally:
            if video_failed:
                pass
            elif finite_runner_eof:
                # The audio worker owns the existing finite PCM tap through EOF and
                # then performs one bounded HTTP call. Stopping the fanout when video
                # returns would truncate that tap or abort the post-EOF request.
                request_timeout = float(
                    runtime_parameters.get("audio_bounded_request_timeout_seconds")
                    or 1800.0
                )
                completion_timeout = (
                    request_timeout
                    + (2 * max(0.0, self.cancellation_grace_seconds))
                    + 1.0
                )
                audio_thread.join(timeout=completion_timeout)
                if audio_thread.is_alive():
                    _cancel_audio_runner(
                        self.audio_runner,
                        "bounded EOF audio completion timed out",
                    )
                    self.resolved_source.stop()
                    audio_thread.join(timeout=max(0.0, self.cancellation_grace_seconds))
                    if audio_thread.is_alive():
                        raise RuntimeError(
                            "runtime bounded audio worker violated the bounded "
                            "shutdown contract after request timeout"
                        )
                    raise RuntimeError(
                        "runtime bounded audio worker exceeded its completion timeout"
                    )
                self.resolved_source.stop()
            else:
                # Streaming audio is tied to the video/session window. Closing the
                # single fanout process makes its PCM reader reach EOF.
                self.resolved_source.stop()
                audio_thread.join(timeout=max(0.0, self.cancellation_grace_seconds))
                if audio_thread.is_alive():
                    raise RuntimeError(
                        "runtime audio worker did not stop after source cancellation"
                    )
        if error:
            raise error[0]
        combined = list(video_result) if isinstance(video_result, list) else [video_result]
        if outcome.get("audio"):
            combined.append(outcome["audio"])
        return combined

    def cancel(self, reason: str = "") -> None:
        try:
            self.video_runner.cancel(reason)
        finally:
            try:
                _cancel_audio_runner(self.audio_runner, reason)
            finally:
                self.resolved_source.stop()


def _cancel_audio_runner(audio_runner: Any, reason: str) -> None:
    cancel = getattr(audio_runner, "cancel", None)
    if callable(cancel):
        cancel(reason)


__all__ = [
    "AVInferencePipelineRunner",
    "InferencePipelineWorkflowRunner",
    "workflow_uses_image_input",
]
