"""Decision 020 JSON and stock-workflow failure-boundary regressions."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import sys
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.finite_workflow import unknown_run_cost
from livepeer_roboflow.resources import asset_path


WORKFLOW = asset_path("example-workflows/text-completion-single-block.json", required=True)


def _gateway_unknown_failure() -> Mapping[str, Any]:
    return {
        "status": "failed",
        "provider": "gateway_sdk",
        "data": {
            "code": "all_candidates_rejected",
            "failure_category": "runner_rejected",
            "failure_stage": "sdk_call_runner",
            "exception_class": "LivepeerHTTPError",
            "http_status": None,
            "retryable": None,
            "may_have_been_charged": None,
            "payment_observed": None,
            "completed_operation_count": 0,
        },
        "provider_metadata": {
            "command_native_budget_wei": "300000000000",
            "cumulative_authorized_wei": None,
        },
        "usage": {},
        "events": [],
        "artifacts": [],
        "session": {},
    }


class _GatewayFailureAdapter:
    def call(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        return _gateway_unknown_failure()


def _gateway_arguments(session_dir: Path) -> list[str]:
    return [
        "run",
        "--workflow",
        str(WORKFLOW),
        "--input",
        'prompt="Reply with OK."',
        "--input",
        'provider="gateway_sdk"',
        "--provider",
        "gateway_sdk",
        "--max-price-wei",
        "300000000000",
        "--timeout-seconds",
        "5",
        "--session-dir",
        str(session_dir),
        "--json",
    ]


def test_installed_stock_wrapped_product_failure_is_one_safe_json_document(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    pytest.importorskip("inference")
    import livepeer_roboflow.finite_workflow as finite

    observed_outer: list[str] = []
    real_unwrap = finite._nested_safe_product_error

    def observe(exc: BaseException) -> Any:
        observed_outer.append(type(exc).__name__)
        return real_unwrap(exc)

    monkeypatch.setattr(finite, "_nested_safe_product_error", observe)
    monkeypatch.setattr(cli, "_finite_workflow_adapter", lambda *_: _GatewayFailureAdapter())

    # This handler deliberately retains stdout before the CLI redirects it.
    retained_stdout_handler = logging.StreamHandler(sys.stdout)
    retained_stdout_handler.setLevel(logging.ERROR)
    root_logger = logging.getLogger()
    root_logger.addHandler(retained_stdout_handler)
    try:
        rc = cli.main(_gateway_arguments(tmp_path / "stock-failure"))
    finally:
        root_logger.removeHandler(retained_stdout_handler)

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert rc == 1
    assert observed_outer == ["StepExecutionError"]
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["ok"] is False
    assert payload["error_code"] == "all_candidates_rejected"
    assert payload["error"] == "gateway SDK operation failed"
    failure = payload["result"]["gateway_execution_failure"]
    assert failure["failure_stage"] == "sdk_call_runner"
    assert failure["exception_class"] == "LivepeerHTTPError"
    assert failure["http_status"] is None
    for field in (
        "candidate_attempts",
        "authorization_ticks",
        "runner_request_count",
        "signer_authorization_attempt_count",
    ):
        assert failure[field]["status"] == "unknown"
        assert failure[field]["value"] is None
    cost = payload["result"]["cost"]
    assert cost["native"]["authorized_wei"] == {"status": "unknown", "value": None}
    assert cost["native"]["paid_wei"] == {"status": "unknown", "value": None}
    assert cost["native"]["per_unit_enforcement"] == "unknown"
    assert cost["native"]["total_bound_enforcement"] == "unknown"
    assert cost["usd"] == {"status": "unknown", "actual": None, "source": None}
    assert json.loads((tmp_path / "stock-failure/status.json").read_text())["cost"] == cost
    assert captured.err == ""
    assert captured.out.lstrip().startswith("{")
    assert "Traceback" not in captured.out
    assert "https://" not in captured.out
    assert "Authorization" not in captured.out


def test_arbitrary_nested_exception_is_generic_and_never_leaks(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    hostile = "Bearer nested-secret https://runner.invalid/private"

    class Engine:
        def run(self, **_kwargs: Any) -> Any:
            inner = RuntimeError(hostile)
            inner.headers = {"Authorization": hostile}
            raise RuntimeError("outer " + hostile) from inner

    monkeypatch.setattr(finite, "_validate_stock_graph", lambda _workflow: None)
    monkeypatch.setattr(finite, "_stock_engine", lambda *_args, **_kwargs: Engine())
    rc = cli.main(
        [
            "run",
            "--workflow",
            str(WORKFLOW),
            "--recorded-local",
            "--input",
            'prompt="offline"',
            "--input",
            'provider="runner"',
            "--provider",
            "runner",
            "--max-cost-usd",
            "0",
            "--session-dir",
            str(tmp_path / "arbitrary"),
            "--json",
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    status = json.loads((tmp_path / "arbitrary/status.json").read_text())

    assert rc == 1
    assert payload["error_code"] == "command_failed"
    assert payload["error"] == "command failed"
    assert payload["result"]["cost"] == unknown_run_cost()
    assert status["error"] == (
        "workflow_step_execution_failed: workflow step execution failed"
    )
    encoded = captured.out + captured.err + json.dumps(status)
    assert "nested-secret" not in encoded
    assert "runner.invalid" not in encoded
    assert "Authorization" not in encoded
    assert "Traceback" not in encoded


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
