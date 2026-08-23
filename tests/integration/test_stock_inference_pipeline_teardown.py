"""Stock ``InferencePipeline`` EOF, error, and teardown coverage."""


from __future__ import annotations

from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

import pytest

import livepeer_roboflow.runtime as runtime_module
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.workflow_pipeline import run_workflow_pipeline
from tests.support.stock_pipeline import (
    CloseCountingRuntime,
    SlowPipelineTextClient,
    _mixed_pipeline_workflow,
    _native_pipeline_workflow,
    _status_event_name,
    _status_severity_name,
)


def test_real_stock_pipeline_invalid_video_fatal_status_raises_safely(
    tmp_path: Path,
) -> None:
    pytest.importorskip("cv2", reason="stock pipeline invalid-video path uses OpenCV")
    bad_video = tmp_path / "bad.avi"
    bad_video.write_bytes(b"not a valid video")
    statuses: list[Any] = []

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=bad_video,
            max_fps=30,
            on_prediction=lambda _prediction, _frame: None,
            status_update_handlers=(statuses.append,),
        )

    assert exc_info.value.code == "workflow_pipeline_failed"
    assert str(exc_info.value) == "stock Roboflow pipeline reported INFERENCE_ERROR"
    assert any(
        _status_severity_name(item) == "ERROR"
        and _status_event_name(item) == "INFERENCE_ERROR"
        for item in statuses
    )


def test_mixed_pipeline_injects_deferred_runtime_and_closes_once_on_eof(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: dict[str, Any] = {}

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls["use_main_thread"] = use_main_thread
            calls["kwargs"]["on_prediction"]({"ok": True}, object())

        def join(self) -> None:
            calls["joined"] = True

        def terminate(self) -> None:
            calls["terminated"] = True

    def factory(**kwargs: Any) -> FakePipeline:
        calls["kwargs"] = kwargs
        return FakePipeline()

    def create_runtime(**kwargs: Any) -> CloseCountingRuntime:
        calls["runtime_kwargs"] = kwargs
        return runtime

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", create_runtime)

    result = run_workflow_pipeline(
        _mixed_pipeline_workflow(),
        source=finite_video_source,
        provider="endpoint",
        operation_timeout_seconds=12,
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=factory,
    )

    init_parameters = calls["kwargs"]["workflow_init_parameters"]
    assert result.contains_livepeer_blocks is True
    assert result.prediction_count == 1
    assert init_parameters
    assert len({id(value) for value in init_parameters.values()}) == 1
    assert calls["runtime_kwargs"]["execution_mode"] == "pipeline"
    assert calls["runtime_kwargs"]["operation_timeout_seconds"] == 12
    assert calls["joined"] is True
    assert "terminated" not in calls
    assert runtime.cancel_count == 0
    assert runtime.close_count == 1


def test_pipeline_error_status_records_before_raising_status_handler(
    finite_video_source: Path,
) -> None:
    calls: list[str] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_CONNECTION_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            self._status_handler(Update())

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["status_update_handlers"][0])

    def raising_handler(_update: Any) -> None:
        calls.append("handler")
        raise RuntimeError("caller status handler failed")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            status_update_handlers=(raising_handler,),
            pipeline_factory=factory,
    )

    assert exc_info.value.code == "workflow_pipeline_failed"
    assert (
        str(exc_info.value)
        == "stock Roboflow pipeline reported SOURCE_CONNECTION_ERROR"
    )
    assert calls[0] == "start:True"
    assert calls.count("handler") == 1
    assert calls.count("terminate") == 1
    assert calls.count("join") == 1


def test_mixed_pipeline_status_error_cancels_terminates_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: list[str] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_CONNECTION_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            self._status_handler(Update())

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **kwargs: FakePipeline(
                kwargs["status_update_handlers"][0]
            ),
        )

    assert exc_info.value.code == "workflow_pipeline_failed"
    assert calls[0] == "start:True"
    assert calls.count("terminate") == 1
    assert calls.count("join") == 1
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_pipeline_source_error_from_worker_thread_remains_recoverable(
    finite_video_source: Path,
) -> None:
    calls: list[tuple[str, str]] = []
    updates: list[Any] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append((f"start:{use_main_thread}", threading.current_thread().name))

            def emit_status() -> None:
                calls.append(("status", threading.current_thread().name))
                self._status_handler(Update())

            worker = threading.Thread(
                target=emit_status,
                name="stock-video-source-consumption",
            )
            worker.start()
            worker.join()

        def join(self) -> None:
            calls.append(("join", threading.current_thread().name))

        def terminate(self) -> None:
            calls.append(("terminate", threading.current_thread().name))

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["status_update_handlers"][0])

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        on_prediction=lambda _prediction, _frame: None,
        status_update_handlers=(updates.append,),
        pipeline_factory=factory,
    )

    assert result.state == "completed"
    terminate_threads = [thread for action, thread in calls if action == "terminate"]
    assert terminate_threads == []
    assert ("status", "stock-video-source-consumption") in calls
    assert ("join", threading.current_thread().name) in calls
    assert len(updates) == 1
    assert updates[0].event_type.name == "SOURCE_ERROR"


def test_mixed_pipeline_source_error_does_not_cancel_runtime(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()

    class Severity:
        name = "ERROR"

    class EventType:
        name = "SOURCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            assert use_main_thread is True
            self._status_handler(Update())

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            raise AssertionError("recoverable source error must not terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    result = run_workflow_pipeline(
        _mixed_pipeline_workflow(),
        source=finite_video_source,
        provider="endpoint",
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=lambda **kwargs: FakePipeline(
            kwargs["status_update_handlers"][0]
        ),
    )

    assert result.state == "completed"
    assert runtime.cancel_count == 0
    assert runtime.close_count == 1


def test_pipeline_status_error_preserves_nested_livepeer_safe_code(
    finite_video_source: Path,
) -> None:
    calls: list[str] = []

    class Severity:
        name = "ERROR"

    class EventType:
        name = "INFERENCE_ERROR"

    class Update:
        severity = Severity()
        event_type = EventType()
        payload = {
            "exception": FiniteWorkflowError(
                "provider_credentials_missing",
                "provider credentials are not configured",
            )
        }

    class FakePipeline:
        def __init__(self, status_handler: Any) -> None:
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            self._status_handler(Update())

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **kwargs: FakePipeline(
                kwargs["status_update_handlers"][0]
            ),
        )

    assert exc_info.value.code == "provider_credentials_missing"
    assert str(exc_info.value) == "provider credentials are not configured"
    assert calls == ["start:True", "terminate", "join"]


def test_pipeline_finite_workflow_error_terminates_and_joins_before_reraise(
    finite_video_source: Path,
) -> None:
    calls: list[str] = []
    error = FiniteWorkflowError(
        "workflow_pipeline_failed",
        "stock Roboflow pipeline reported inference error",
    )

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            raise error

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **_kwargs: FakePipeline(),
        )

    assert exc_info.value is error
    assert calls == ["start:True", "terminate", "join"]


def test_mixed_pipeline_explicit_termination_cancels_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: list[str] = []
    error = FiniteWorkflowError(
        "workflow_pipeline_terminated",
        "explicit pipeline termination requested",
    )

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            raise error

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **_kwargs: FakePipeline(),
        )

    assert exc_info.value is error
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_mixed_pipeline_provider_failure_terminates_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime(fail_code="provider_transport_failed")
    calls: list[str] = []

    class FakePipeline:
        def __init__(self, runtime_ref: Any) -> None:
            self._runtime_ref = runtime_ref

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            runtime_module.run_async_sync(
                self._runtime_ref.execute_capability(
                    "text.completion",
                    {"prompt": "fail"},
                )
            )

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["workflow_init_parameters"]["livepeer_runtime"])

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "provider_transport_failed"
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.calls == 1
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1


def test_mixed_pipeline_operation_timeout_terminates_and_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[SlowPipelineTextClient] = []
    runtimes: list[Any] = []
    calls: list[str] = []
    real_create = runtime_module.create_livepeer_runtime

    class FakePipeline:
        def __init__(self, runtime_ref: Any) -> None:
            self._runtime_ref = runtime_ref

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            runtime_module.run_async_sync(
                self._runtime_ref.execute_capability(
                    "text.completion",
                    {
                        "prompt": "slow",
                        "max_tokens": 1,
                        "temperature": 0.0,
                    },
                )
            )

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(kwargs["workflow_init_parameters"]["livepeer_runtime"])

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: clients.append(SlowPipelineTextClient()) or clients[-1],
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=0.001,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "livepeer_runtime_timeout"
    assert calls == ["start:True", "terminate", "join"]
    assert len(runtimes) == 1
    assert runtimes[0].limits.cancellation.cancelled is True
    assert runtimes[0].close_count == 1
    assert clients[0].close_count == 1


def test_stock_stringified_runtime_error_preserves_safe_product_code(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[SlowPipelineTextClient] = []
    runtimes: list[Any] = []
    calls: list[str] = []
    real_create = runtime_module.create_livepeer_runtime

    class Severity:
        name = "ERROR"

    class EventType:
        name = "INFERENCE_ERROR"

    class FakePipeline:
        def __init__(self, runtime_ref: Any, status_handler: Any) -> None:
            self._runtime_ref = runtime_ref
            self._status_handler = status_handler

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            try:
                runtime_module.run_async_sync(
                    self._runtime_ref.execute_capability(
                        "text.completion",
                        {
                            "prompt": "slow",
                            "max_tokens": 1,
                            "temperature": 0.0,
                        },
                    )
                )
            except FiniteWorkflowError as error:
                self._status_handler(
                    SimpleNamespace(
                        severity=Severity(),
                        event_type=EventType(),
                        payload={
                            "error_type": type(error).__name__,
                            "error_message": str(error),
                            "error_context": "inference_thread",
                        },
                    )
                )

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        return FakePipeline(
            kwargs["workflow_init_parameters"]["livepeer_runtime"],
            kwargs["status_update_handlers"][0],
        )

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: clients.append(SlowPipelineTextClient()) or clients[-1],
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=0.001,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "livepeer_runtime_timeout"
    assert calls == ["start:True", "terminate", "join"]
    assert len(runtimes) == 1
    assert runtimes[0].first_safe_error() is exc_info.value
    assert runtimes[0].close_count == 1


def test_mixed_pipeline_start_failure_after_runtime_creation_closes_once(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = CloseCountingRuntime()
    calls: list[str] = []

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            raise RuntimeError("pipeline start failed after runtime creation")

        def join(self) -> None:
            calls.append("join")

        def terminate(self) -> None:
            calls.append("terminate")

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _mixed_pipeline_workflow(),
            source=finite_video_source,
            provider="endpoint",
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=lambda **_kwargs: FakePipeline(),
        )

    assert exc_info.value.code == "workflow_graph_invalid"
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1
