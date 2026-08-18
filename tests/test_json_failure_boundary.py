"""Decision 020 JSON and stock-workflow failure-boundary regressions."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import sys
from typing import Any

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.finite_workflow import (
    FiniteWorkflowError,
    prepayment_run_cost,
    unknown_run_cost,
)
import livepeer_roboflow.workflow_executor as workflow_executor


def _native_workflow(path: Path) -> Path:
    workflow = {
        "version": "1.0",
        "inputs": [{"type": "WorkflowParameter", "name": "seed", "default_value": "x"}],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "first",
                "data": {},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {"type": "StaticCaseResult", "value": "native-ok"},
                },
            }
        ],
        "outputs": [
            {"type": "JsonField", "name": "message", "selector": "$steps.first.output"}
        ],
    }
    path.write_text(json.dumps(workflow), encoding="utf-8")
    return path


def _workflow_arguments(workflow: Path) -> list[str]:
    return [
        "run",
        "--workflow",
        str(workflow),
        "--json",
    ]


def test_product_failure_is_one_safe_json_document(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    workflow = _native_workflow(tmp_path / "workflow.json")

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise FiniteWorkflowError(
            "synthetic_product_failure",
            "synthetic product failure",
            cost=unknown_run_cost(),
        )

    monkeypatch.setattr(workflow_executor, "_stock_engine", fail)

    # This handler deliberately retains stdout before the CLI redirects it.
    retained_stdout_handler = logging.StreamHandler(sys.stdout)
    retained_stdout_handler.setLevel(logging.ERROR)
    root_logger = logging.getLogger()
    root_logger.addHandler(retained_stdout_handler)
    try:
        rc = cli.main(_workflow_arguments(workflow))
    finally:
        root_logger.removeHandler(retained_stdout_handler)

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert rc == 1
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["ok"] is False
    assert payload["error_code"] == "synthetic_product_failure"
    assert payload["error"] == "synthetic product failure"
    cost = payload["result"]["cost"]
    assert cost["native"]["authorized_wei"] == {"status": "unknown", "value": None}
    assert cost["native"]["paid_wei"] == {"status": "unknown", "value": None}
    assert cost["native"]["per_unit_enforcement"] == "unknown"
    assert cost["native"]["total_bound_enforcement"] == "unknown"
    assert cost["usd"] == {"status": "unknown", "actual": None, "source": None}
    assert captured.err == ""
    assert captured.out.lstrip().startswith("{")
    assert captured.out.count('"schema_version": "livepeer.cli.v1"') == 1
    assert "Traceback" not in captured.out
    assert "https://" not in captured.out
    assert "Authorization" not in captured.out


def test_arbitrary_nested_exception_is_generic_and_never_leaks(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    workflow = _native_workflow(tmp_path / "workflow.json")

    hostile = "Bearer nested-secret https://runner.invalid/private"

    class Engine:
        def run(self, **_kwargs: Any) -> Any:
            inner = RuntimeError(hostile)
            inner.headers = {"Authorization": hostile}
            raise RuntimeError("outer " + hostile) from inner

    monkeypatch.setattr(workflow_executor, "_stock_engine", lambda *_args, **_kwargs: Engine())
    rc = cli.main(_workflow_arguments(workflow))
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert rc == 1
    assert payload["error_code"] == "workflow_graph_invalid"
    assert payload["error"] == "workflow failed installed Roboflow graph validation"
    assert payload["result"]["cost"] == prepayment_run_cost()
    encoded = captured.out + captured.err
    assert "nested-secret" not in encoded
    assert "runner.invalid" not in encoded
    assert "Authorization" not in encoded
    assert "Traceback" not in encoded


def test_stock_wrapper_preserves_nested_product_safe_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    workflow = _native_workflow(tmp_path / "workflow.json")

    class Engine:
        def run(self, **_kwargs: Any) -> Any:
            inner = FiniteWorkflowError(
                "provider_credentials_missing",
                "provider credentials are not configured",
            )
            try:
                from inference.core.workflows.errors import StepExecutionError
            except Exception:  # pragma: no cover - fallback for lightweight installs
                raise RuntimeError("stock workflow step failed") from inner
            raise StepExecutionError(
                block_id="livepeer",
                block_type="roboflow_livepeer_blocks/livepeer_text_completion@v1",
                public_message=str(inner),
                context="workflow_execution | step_execution",
                inner_error=inner,
            ) from inner

    monkeypatch.setattr(workflow_executor, "_stock_engine", lambda *_args, **_kwargs: Engine())
    rc = cli.main(_workflow_arguments(workflow))
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["error_code"] == "provider_credentials_missing"
    assert payload["error"] == "provider credentials are not configured"


def test_success_json_remains_one_cli_envelope(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["list", "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert rc == 0
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["command"] == "list"
    assert payload["ok"] is True
    assert captured.err == ""
    assert captured.out.count('"schema_version": "livepeer.cli.v1"') == 1
