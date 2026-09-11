"""Stock ``InferencePipeline`` frame scheduling coverage."""


from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
import livepeer_roboflow.runtime as runtime_module
from livepeer_roboflow.agent_step import agent_run_context
from livepeer_roboflow.block_catalog import livepeer_runtime_init_parameters
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.goldens import build_golden_workflow
from livepeer_roboflow.inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from livepeer_roboflow.workflow_pipeline import run_workflow_pipeline
from roboflow_livepeer_blocks.image_blocks import LivepeerImageScreenUnderstandingV1
from tests.support.paths import repo_root
from tests.support.stock_pipeline import (
    LoopBoundAuthorizingTextClient,
    PipelineImageClient,
    PipelineTextClient,
    _concurrent_text_worker_workflow,
    _image_pipeline_workflow,
    _image_prediction_digests,
    _json_lines,
    _mixed_pipeline_workflow,
    _native_pipeline_workflow,
    _numpy_frame,
    _status_event_name,
    _status_payload_state,
)

ROOT = repo_root(__file__)


def test_native_pipeline_processes_three_frames_and_reaches_eof(
    finite_video_source: Path,
) -> None:
    predictions: list[dict[str, Any]] = []
    statuses: list[Any] = []

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        input_entries=('label="phase-1"',),
        max_fps=30,
        on_prediction=lambda prediction, _frame: predictions.append(deepcopy(prediction)),
        status_update_handlers=(statuses.append,),
    )

    assert result.contains_livepeer_blocks is False
    assert result.inputs == {"label": "phase-1"}
    assert result.prediction_count == 3
    assert predictions == [
        {"label": "phase-1", "frame_number": 1, "history_len": 1},
        {"label": "phase-1", "frame_number": 2, "history_len": 2},
        {"label": "phase-1", "frame_number": 3, "history_len": 3},
    ]
    assert "VIDEO_CONSUMPTION_FINISHED" in {_status_event_name(item) for item in statuses}
    assert any(_status_payload_state(item) == "ENDED" for item in statuses)


def test_native_pipeline_never_invokes_livepeer_runtime_factory(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"factory": 0}

    def factory(**_kwargs: Any) -> Any:
        calls["factory"] += 1
        raise AssertionError("native-only pipeline must not create Livepeer runtime")

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", factory)

    run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        on_prediction=lambda _prediction, _frame: None,
    )

    assert calls == {"factory": 0}


def test_native_pipeline_outputs_match_with_livepeer_plugin_loaded_and_absent(
    finite_video_source: Path,
    tmp_path: Path,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    loaded = _run_pipeline_subprocess(
        workflow_path, finite_video_source, load_livepeer_plugin=True
    )
    absent = _run_pipeline_subprocess(
        workflow_path, finite_video_source, load_livepeer_plugin=False
    )

    assert loaded == absent == [
        {"label": "subprocess", "frame_number": 1, "history_len": 1},
        {"label": "subprocess", "frame_number": 2, "history_len": 2},
        {"label": "subprocess", "frame_number": 3, "history_len": 3},
    ]


def test_mixed_pipeline_processes_frames_with_one_runtime_and_persistent_blocks(
    finite_video_source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[PipelineTextClient] = []
    runtimes: list[Any] = []
    predictions: list[dict[str, Any]] = []
    real_create = runtime_module.create_livepeer_runtime

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: clients.append(PipelineTextClient()) or clients[-1],
    )

    result = run_workflow_pipeline(
        _mixed_pipeline_workflow(),
        source=finite_video_source,
        input_entries=('label="phase-2"',),
        provider="endpoint",
        operation_timeout_seconds=30,
        max_fps=30,
        on_prediction=lambda prediction, _frame: predictions.append(deepcopy(prediction)),
    )

    assert result.contains_livepeer_blocks is True
    assert result.prediction_count == 3
    assert len(runtimes) == 1
    assert runtimes[0].execution_mode == "pipeline"
    assert runtimes[0].close_count == 1
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert len(clients[0].calls) == 3
    assert predictions == [
        {
            "label": "phase-2",
            "frame_number": 1,
            "history_len": 1,
            "completion": "completion:phase-2",
        },
        {
            "label": "phase-2",
            "frame_number": 2,
            "history_len": 2,
            "completion": "completion:phase-2",
        },
        {
            "label": "phase-2",
            "frame_number": 3,
            "history_len": 3,
            "completion": "completion:phase-2",
        },
    ]


def test_pipeline_counts_list_prediction_records(finite_video_source: Path) -> None:
    predictions: list[Any] = []

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            assert use_main_thread is True
            self.on_prediction([{"frame": 1}, {"frame": 2}], object())

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            raise AssertionError("successful finite pipeline should not terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        pipeline = FakePipeline()
        pipeline.on_prediction = kwargs["on_prediction"]
        return pipeline

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        on_prediction=lambda prediction, _frame: predictions.append(prediction),
        pipeline_factory=factory,
    )

    assert result.prediction_count == 1
    assert predictions == [[{"frame": 1}, {"frame": 2}]]


def test_native_stateful_example_build_validate_and_streams_offline(
    finite_video_source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "stock-history.workflow.json"

    rc = cli.main(
        [
            "build",
            "stock-pipeline-frame-history",
            "--output",
            str(workflow_path),
            "--json",
        ]
    )
    build_payload = json.loads(capsys.readouterr().out)
    assert rc == 0, build_payload

    rc = cli.main(["validate", str(workflow_path), "--json"])
    validate_payload = json.loads(capsys.readouterr().out)
    assert rc == 0, validate_payload
    assert validate_payload["ok"] is True

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(finite_video_source),
            "--input",
            'label="offline-example"',
            "--max-fps",
            "30",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert [record["record_type"] for record in records] == [
        "prediction",
        "prediction",
        "prediction",
        "summary",
    ]
    assert [record["prediction"] for record in records[:-1]] == [
        {
            "label": "offline-example",
            "frame_number": 1,
            "recent_frames": [1],
            "recent_count": 1,
        },
        {
            "label": "offline-example",
            "frame_number": 2,
            "recent_frames": [2, 1],
            "recent_count": 2,
        },
        {
            "label": "offline-example",
            "frame_number": 3,
            "recent_frames": [3, 2, 1],
            "recent_count": 3,
        },
    ]
    assert records[-1]["record_type"] == "summary"
    assert records[-1]["prediction_count"] == 3
    assert records[-1]["contains_livepeer_blocks"] is False


def test_mixed_streaming_example_uses_fake_livepeer_image_client(
    finite_video_source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = build_golden_workflow(
        "rate-limited-screen-understanding-stream"
    ).workflow
    clients: list[PipelineImageClient] = []
    runtimes: list[Any] = []
    predictions: list[dict[str, Any]] = []
    real_create = runtime_module.create_livepeer_runtime

    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_image_analysis_client_from_env",
        lambda environ=None: clients.append(PipelineImageClient()) or clients[-1],
    )

    with agent_run_context():
        result = run_workflow_pipeline(
            workflow,
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=30,
            max_fps=30,
            on_prediction=lambda prediction, _frame: predictions.append(
                deepcopy(prediction)
            ),
        )

    assert result.contains_livepeer_blocks is True
    assert result.prediction_count == 3
    assert len(runtimes) == 1
    assert runtimes[0].execution_mode == "pipeline"
    assert runtimes[0].close_count == 1
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert len(clients[0].calls) == 1
    assert [prediction["frame_number"] for prediction in predictions] == [1, 2, 3]
    allowed, *gated = predictions
    assert allowed["status"] == "completed"
    assert allowed["result"]["data"]["caption"].startswith("caption:")
    assert allowed["usage"]["digest"] == clients[0].calls[0]["digest"]
    assert gated == [
        {"frame_number": 2, "status": None, "result": None, "usage": None},
        {"frame_number": 3, "status": None, "result": None, "usage": None},
    ]


def test_frame_compatible_image_block_processes_three_frames_without_stale_results(
    finite_video_source: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[PipelineImageClient] = []
    runtimes: list[Any] = []
    run_instance_ids: list[int] = []
    predictions: list[dict[str, Any]] = []
    real_create = runtime_module.create_livepeer_runtime
    real_run = LivepeerImageScreenUnderstandingV1.run

    def tracking_run(self: Any, *args: Any, **kwargs: Any) -> Any:
        run_instance_ids.append(id(self))
        return real_run(self, *args, **kwargs)

    monkeypatch.setattr(LivepeerImageScreenUnderstandingV1, "run", tracking_run)
    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **kwargs: runtimes.append(real_create(**kwargs)) or runtimes[-1],
    )
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_image_analysis_client_from_env",
        lambda environ=None: clients.append(PipelineImageClient()) or clients[-1],
    )
    output_dir = tmp_path / "vision-output"

    with agent_run_context():
        result = run_workflow_pipeline(
            _image_pipeline_workflow(output_dir=str(output_dir)),
            source=finite_video_source,
            provider="endpoint",
            operation_timeout_seconds=30,
            max_fps=30,
            on_prediction=lambda prediction, _frame: predictions.append(
                deepcopy(prediction)
            ),
        )

    assert result.prediction_count == 3
    assert len(runtimes) == 1
    assert runtimes[0].execution_mode == "pipeline"
    assert runtimes[0].close_count == 1
    assert len(clients) == 1
    assert clients[0].close_count == 1
    assert len(clients[0].calls) == 3
    assert all(call["exists_during_call"] for call in clients[0].calls)
    assert len(set(run_instance_ids)) == 1
    call_digests = [call["digest"] for call in clients[0].calls]
    assert len(set(call_digests)) == 3
    assert _image_prediction_digests(predictions) == call_digests
    for call in clients[0].calls:
        assert not Path(call["image_path"]).exists()
    assert not output_dir.exists()
    assert not list(tmp_path.rglob("livepeer-vision-frame-*"))


def test_stock_workflow_workers_share_pipeline_runtime_loop_and_spend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference.core.workflows.execution_engine.core import ExecutionEngine

    client = LoopBoundAuthorizingTextClient()
    monkeypatch.setattr(
        runtime_module,
        "_endpoint_text_client_from_env",
        lambda environ=None: client,
    )
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=None,
        execution_mode="pipeline",
        operation_timeout_seconds=30,
    )
    client.limits = runtime.limits
    executor = ThreadPoolExecutor(
        max_workers=2,
        thread_name_prefix="stock-workflow-worker",
    )
    try:
        engine = ExecutionEngine.init(
            workflow_definition=_concurrent_text_worker_workflow(),
            init_parameters=livepeer_runtime_init_parameters(runtime),
            max_concurrent_steps=2,
            executor=executor,
        )
        outputs = engine.run(
            runtime_parameters={
                "label": "threaded",
            }
        )
    finally:
        executor.shutdown(wait=True, cancel_futures=True)
        runtime_module.close_runtime_sync(runtime)

    assert outputs == [{"a": "completion:threaded", "b": "completion:threaded"}]
    assert len(client.calls) >= 2
    assert client.max_in_flight >= 2
    assert runtime.limits.authorized_wei == len(client.calls)
    assert runtime.close_count == 1
    assert client.close_count == 1


def test_frame_image_temporary_media_cleanup_on_success_and_failure(
    tmp_path: Path,
) -> None:
    class Runtime:
        def __init__(self) -> None:
            self.calls = 0

        async def execute_capability(
            self, _capability_id: str, inputs: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            self.calls += 1
            assert Path(str(inputs["image_path"])).is_file()
            if self.calls == 3:
                raise FiniteWorkflowError("provider_transport_failed", "failed")
            return {
                "status": "completed",
                "data": {"caption": f"ok-{self.calls}"},
                "usage": {"images": 1},
                "events": [],
                "provider_metadata": {"provider": "endpoint"},
            }

    runtime = Runtime()
    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=runtime)
    for _index in range(2):
        result = block.run(
            image=_numpy_frame(runtime.calls),
            output_dir=str(tmp_path),
            max_total_units=1,
        )
        assert result[0]["status"] == "completed"
        assert not list(tmp_path.rglob("livepeer-vision-frame-*"))

    with pytest.raises(FiniteWorkflowError) as exc_info:
        block.run(
            image=_numpy_frame(runtime.calls),
            output_dir=str(tmp_path),
            max_total_units=1,
        )

    assert exc_info.value.code == "provider_transport_failed"
    assert runtime.calls == 3
    assert not list(tmp_path.rglob("livepeer-vision-frame-*"))
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("analysis_mode", "expected_task"),
    [
        ("image_understanding", "<CAPTION>"),
        ("screen", "<OCR>"),
        ("detailed_caption", "<DETAILED_CAPTION>"),
    ],
)
def test_frame_image_analysis_modes_each_use_one_bounded_operation(
    analysis_mode: str,
    expected_task: str,
) -> None:
    class Runtime:
        inputs: Mapping[str, Any] | None = None

        async def execute_capability(
            self, _capability_id: str, inputs: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            self.inputs = dict(inputs)
            return {
                "status": "completed",
                "data": {"response": "ok"},
                "usage": {"images": 1},
                "events": [],
                "provider_metadata": {"provider": "endpoint"},
            }

    runtime = Runtime()
    result = LivepeerImageScreenUnderstandingV1(livepeer_runtime=runtime).run(
        image=_numpy_frame(1),
        analysis_mode=analysis_mode,
        max_total_units=1,
    )

    assert result[0]["status"] == "completed"
    assert runtime.inputs is not None
    assert runtime.inputs["tasks"] == (expected_task,)
    assert runtime.inputs["max_total_units"] == 1


def _run_pipeline_subprocess(
    workflow_path: Path, video_path: Path, *, load_livepeer_plugin: bool
) -> list[dict[str, Any]]:
    code = """
import json
import logging
import os
import sys
from copy import deepcopy
from livepeer_roboflow.workflow_pipeline import load_workflow_json, run_workflow_pipeline
logging.disable(logging.CRITICAL)
workflow = load_workflow_json(sys.argv[1])
predictions = []
result = run_workflow_pipeline(
    workflow,
    source=sys.argv[2],
    input_entries=('label="subprocess"',),
    load_livepeer_plugin=sys.argv[3] == "1",
    on_prediction=lambda prediction, _frame: predictions.append(deepcopy(prediction)),
)
print(json.dumps({"predictions": predictions, "count": result.prediction_count}, sort_keys=True))
"""
    env = os.environ.copy()
    env.pop("WORKFLOWS_PLUGINS", None)
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(workflow_path),
            str(video_path),
            "1" if load_livepeer_plugin else "0",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["count"] == 3
    return payload["predictions"]
