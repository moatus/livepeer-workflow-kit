"""Stock ``InferencePipeline`` host construction and surface coverage."""


from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.workflow_pipeline import run_workflow_pipeline
from tests.support.paths import repo_root
from tests.support.stock_pipeline import _native_pipeline_workflow

ROOT = repo_root(__file__)


def test_pipeline_factory_receives_stock_public_init_shape(
    finite_video_source: Path,
) -> None:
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

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=finite_video_source,
        input_entries=('label="factory"',),
        image_input_name="image",
        video_metadata_input_name="video_metadata",
        max_fps=2.5,
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=factory,
    )

    assert result.prediction_count == 1
    assert calls["use_main_thread"] is True
    assert calls["joined"] is True
    assert "terminated" not in calls
    assert calls["kwargs"] == {
        "video_reference": str(finite_video_source),
        "workflow_specification": _native_pipeline_workflow(),
        "image_input_name": "image",
        "video_metadata_input_name": "video_metadata",
        "workflows_parameters": {"label": "factory"},
        "workflow_init_parameters": {},
        "on_prediction": calls["kwargs"]["on_prediction"],
        "status_update_handlers": calls["kwargs"]["status_update_handlers"],
        "max_fps": 2.5,
        "serialize_results": True,
    }


def test_pipeline_rejects_invalid_local_source(tmp_path: Path) -> None:
    missing = tmp_path / "missing.mp4"

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=missing,
            on_prediction=lambda _prediction, _frame: None,
        )

    assert exc_info.value.code == "workflow_pipeline_source_invalid"
    assert (
        str(exc_info.value)
        == "stock pipeline tracer requires one local video file source"
    )


@pytest.mark.parametrize("source", [0, "0"])
def test_pipeline_preserves_stock_camera_device_reference(source: Any) -> None:
    captured: dict[str, Any] = {}

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            assert use_main_thread is True

        def join(self) -> None:
            return None

        def terminate(self) -> None:
            raise AssertionError("successful camera pipeline must not terminate")

    def factory(**kwargs: Any) -> FakePipeline:
        captured.update(kwargs)
        return FakePipeline()

    result = run_workflow_pipeline(
        _native_pipeline_workflow(),
        source=source,
        require_local_file_source=False,
        on_prediction=lambda _prediction, _frame: None,
        pipeline_factory=factory,
    )

    assert result.state == "completed"
    assert captured["video_reference"] == 0
    assert type(captured["video_reference"]) is int


def test_pipeline_requires_declared_image_input(finite_video_source: Path) -> None:
    workflow = _native_pipeline_workflow()
    workflow["inputs"] = [
        item for item in workflow["inputs"] if item.get("type") != "WorkflowImage"
    ]

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            workflow,
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
        )

    assert exc_info.value.code == "workflow_image_input_missing"


def test_pipeline_factory_exception_uses_safe_stock_graph_error(
    finite_video_source: Path,
) -> None:
    def factory(**_kwargs: Any) -> Any:
        raise RuntimeError("factory failed before stock pipeline was created")

    with pytest.raises(FiniteWorkflowError) as exc_info:
        run_workflow_pipeline(
            _native_pipeline_workflow(),
            source=finite_video_source,
            on_prediction=lambda _prediction, _frame: None,
            pipeline_factory=factory,
        )

    assert exc_info.value.code == "workflow_graph_invalid"


def test_direct_python_example_uses_stock_inference_pipeline_api() -> None:
    path = ROOT / "example-workflows/direct-python-stock-inference-pipeline.py"
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    assert "from inference import InferencePipeline" in source
    assert "configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)" in source
    assert "livepeer_runtime_init_parameters(runtime)" in source
    assert "run_workflow_pipeline" not in source
    assert "WorkflowPipeline" not in source

    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "init_with_workflow"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "InferencePipeline"
    ]
    assert len(calls) == 1
    keywords = {keyword.arg for keyword in calls[0].keywords}
    assert "workflow_init_parameters" in keywords
    assert "workflow_specification" in keywords
    assert "video_reference" in keywords


def test_stream_help_surface_is_minimal_and_identifies_stock_host(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = cli.build_parser()

    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["stream", "--help"])

    help_text = capsys.readouterr().out
    assert exc_info.value.code == 0
    assert "stock Roboflow InferencePipeline" in help_text
    assert "--workflow PATH" in help_text
    assert "--source SOURCE" in help_text
    for forbidden in (
        "session",
        "duration",
        "supervisor",
        "retry",
        "artifact",
        "search",
        "recipe",
        "runner",
        "capture",
        "backend",
    ):
        assert forbidden not in help_text.lower()
