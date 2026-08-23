"""Stock ``InferencePipeline`` stream CLI coverage."""


from __future__ import annotations

import json
from pathlib import Path
import signal
import threading
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_pipeline as workflow_pipeline_module
from tests.support.stock_pipeline import (
    CloseCountingRuntime,
    _json_lines,
    _mixed_pipeline_workflow,
    _native_pipeline_workflow,
)


def test_stream_cli_jsonl_success_after_validate(
    finite_video_source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    assert cli.main(["validate", str(workflow_path), "--json"]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["schema_version"] == "livepeer.cli.v1"
    assert validated["command"] == "validate"
    assert validated["ok"] is True

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(finite_video_source),
            "--input",
            'label="phase-4"',
            "--max-fps",
            "30",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)

    assert rc == 0
    assert captured.out.lstrip().startswith("{")
    assert {record["schema_version"] for record in records} == {
        "livepeer.cli.event.v1"
    }
    assert [record["record_type"] for record in records] == [
        "prediction",
        "prediction",
        "prediction",
        "summary",
    ]
    assert [record["prediction"] for record in records[:-1]] == [
        {"label": "phase-4", "frame_number": 1, "history_len": 1},
        {"label": "phase-4", "frame_number": 2, "history_len": 2},
        {"label": "phase-4", "frame_number": 3, "history_len": 3},
    ]
    for index, record in enumerate(records[:-1], start=1):
        assert record["command"] == "stream"
        assert record["ok"] is True
        assert record["source"]["reference"] == str(finite_video_source)
        assert record["frame"]["callback_sequence"] == index
        assert record["frame"]["frame_id"] == index
        assert record["frame"]["source_id"] == 0
    summary = records[-1]
    assert summary["command"] == "stream"
    assert summary["ok"] is True
    assert summary["state"] == "completed"
    assert summary["prediction_count"] == 3
    assert summary["contains_livepeer_blocks"] is False
    assert "stream status:" in captured.err
    assert "livepeer.cli.v1" not in captured.out


def test_stream_cli_source_identity_does_not_leak_url_credentials_or_query(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    signed_source = (
        "rtsp://camera-user:camera-pass@example.invalid/live/"
        "stream?X-Amz-Signature=secret&token=hidden"
    )

    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"]({"ok": True}, {"frame_id": 1, "source_id": 0})
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            signed_source,
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)
    encoded = captured.out + captured.err

    assert rc == 0
    assert records[0]["source"]["reference"] == "rtsp://example.invalid/live/stream"
    assert records[-1]["source"]["reference"] == "rtsp://example.invalid/live/stream"
    assert "camera-user" not in encoded
    assert "camera-pass" not in encoded
    assert "X-Amz-Signature" not in encoded
    assert "secret" not in encoded
    assert "token=hidden" not in encoded


def test_stream_cli_prediction_redacts_configured_secrets(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    configured_secret = "pipeline-output-must-not-leak"
    monkeypatch.setenv("LIVEPEER_GATEWAY_TOKEN", configured_secret)
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"](
            {
                "access_token": configured_secret,
                "message": f"provider echoed {configured_secret}",
                "ordinary": "preserved",
            },
            {"frame_id": 1, "source_id": 0},
        )
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)

    assert rc == 0
    assert records[0]["prediction"] == {
        "access_token": "[REDACTED]",
        "message": "provider echoed [REDACTED]",
        "ordinary": "preserved",
    }
    assert configured_secret not in captured.out + captured.err


def test_stream_cli_prediction_non_finite_numbers_are_json_null(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"](
            {
                "ordinary": 1.25,
                "bad": float("nan"),
                "nested": [float("inf"), float("-inf"), {"ok": 2.0}],
            },
            {"frame_id": 1, "fps": float("nan")},
        )
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert records[0]["prediction"] == {
        "ordinary": 1.25,
        "bad": None,
        "nested": [None, None, {"ok": 2.0}],
    }
    assert "fps" not in records[0]["frame"]


def test_stream_cli_fatal_source_failure_emits_one_safe_error_record(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pytest.importorskip("cv2", reason="stream CLI invalid-video path uses OpenCV")
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    bad_video = tmp_path / "bad.avi"
    bad_video.write_bytes(b"not a valid video")

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(bad_video),
            "--max-fps",
            "30",
            "--json",
        ]
    )
    captured = capsys.readouterr()
    records = _json_lines(captured.out)

    assert rc == 1
    assert len(records) == 1
    error = records[0]
    assert error["schema_version"] == "livepeer.cli.event.v1"
    assert error["command"] == "stream"
    assert error["record_type"] == "error"
    assert error["ok"] is False
    assert error["error_code"] == "workflow_pipeline_failed"
    assert error["error"] == "stock Roboflow pipeline reported INFERENCE_ERROR"
    assert "Traceback" not in captured.out + captured.err
    assert "livepeer.cli.v1" not in captured.out


def test_stream_cli_native_ignores_provider_options_and_runtime_factory(
    finite_video_source: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    def fail_factory(**_kwargs: Any) -> Any:
        raise AssertionError("native stream must not create a Livepeer runtime")

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", fail_factory)

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            str(finite_video_source),
            "--provider",
            "runner",
            "--max-price-wei",
            "0",
            "--allow-unpriced-gateway-spend",
            "--operation-timeout-seconds",
            "not-a-decimal",
            "--max-fps",
            "30",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert records[-1]["record_type"] == "summary"
    assert records[-1]["contains_livepeer_blocks"] is False


def test_stream_cli_mixed_missing_or_invalid_provider_uses_safe_code(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_mixed_pipeline_workflow()), encoding="utf-8")

    base = [
        "stream",
        "--workflow",
        str(workflow_path),
        "--source",
        "camera-0",
        "--json",
    ]
    for extra in ([], ["--provider", "runner"]):
        rc = cli.main([*base, *extra])
        records = _json_lines(capsys.readouterr().out)

        assert rc == 1
        assert len(records) == 1
        assert records[0]["record_type"] == "error"
        assert records[0]["error_code"] == "provider_required"
        assert (
            records[0]["error"]
            == "Livepeer workflows require --provider endpoint or --provider gateway_sdk"
        )


@pytest.mark.parametrize(
    ("signum", "expected_reason"),
    [
        (signal.SIGINT, "SIGINT requested stock pipeline termination"),
        (signal.SIGTERM, "SIGTERM requested stock pipeline termination"),
    ],
)
def test_stream_cli_signal_terminates_joins_cancels_and_closes_once(
    signum: signal.Signals,
    expected_reason: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_mixed_pipeline_workflow()), encoding="utf-8")
    runtime = CloseCountingRuntime()
    calls: list[str] = []
    workers: list[threading.Thread] = []
    stop_worker = threading.Event()

    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )
    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    class FakePipeline:
        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            worker = threading.Thread(
                target=stop_worker.wait,
                args=(5.0,),
                name="fake-stock-worker",
            )
            workers.append(worker)
            worker.start()
            signal.raise_signal(signum)

        def terminate(self) -> None:
            calls.append("terminate")
            stop_worker.set()

        def join(self) -> None:
            calls.append("join")
            for worker in workers:
                worker.join(timeout=1.0)

    monkeypatch.setattr(
        workflow_pipeline_module,
        "_stock_pipeline",
        lambda **_kwargs: FakePipeline(),
    )

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--provider",
            "endpoint",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert len(records) == 1
    summary = records[0]
    assert summary["schema_version"] == "livepeer.cli.event.v1"
    assert summary["command"] == "stream"
    assert summary["ok"] is True
    assert summary["record_type"] == "summary"
    assert summary["state"] == "terminated"
    assert summary["termination_reason"] == expected_reason
    assert summary["prediction_count"] == 0
    assert summary["contains_livepeer_blocks"] is True
    assert calls == ["start:True", "terminate", "join"]
    assert runtime.cancel_count == 1
    assert runtime.close_count == 1
    assert workers and all(not worker.is_alive() for worker in workers)


def test_stream_cli_signal_during_prediction_emit_remains_orderly_summary(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")
    calls: list[str] = []
    original_json_safe = cli._json_safe_value

    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def signal_during_prediction(value: Any) -> Any:
        if isinstance(value, Mapping) and value.get("record_type") == "prediction":
            signal.raise_signal(signal.SIGINT)
        return original_json_safe(value)

    monkeypatch.setattr(cli, "_json_safe_value", signal_during_prediction)

    class FakePipeline:
        def __init__(self, on_prediction: Any) -> None:
            self._on_prediction = on_prediction

        def start(self, use_main_thread: bool = True) -> None:
            calls.append(f"start:{use_main_thread}")
            try:
                self._on_prediction({"trigger_signal": True}, {"frame_id": 1})
            except Exception:
                calls.append("swallowed-exception")

        def terminate(self) -> None:
            calls.append("terminate")

        def join(self) -> None:
            calls.append("join")

    monkeypatch.setattr(
        workflow_pipeline_module,
        "_stock_pipeline",
        lambda **kwargs: FakePipeline(kwargs["on_prediction"]),
    )

    rc = cli.main(
        [
            "stream",
            "--workflow",
            str(workflow_path),
            "--source",
            "camera-0",
            "--json",
        ]
    )
    records = _json_lines(capsys.readouterr().out)

    assert rc == 0
    assert records[-1]["record_type"] == "summary"
    assert records[-1]["state"] == "terminated"
    assert records[-1]["prediction_count"] == 1
    assert calls == ["start:True", "terminate", "join"]


def test_stream_cli_broken_stdout_pipe_exits_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    workflow_path.write_text(json.dumps(_native_pipeline_workflow()), encoding="utf-8")

    class BrokenStdout:
        def write(self, _value: str) -> int:
            raise BrokenPipeError()

        def flush(self) -> None:
            raise BrokenPipeError()

    monkeypatch.setattr(cli.sys, "stdout", BrokenStdout())
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda _workflow, *, require_stock_parser: None,
    )

    def fake_run(*_args: Any, **kwargs: Any) -> Any:
        kwargs["on_prediction"]({"ok": True}, {"frame_id": 1})
        return SimpleNamespace(
            prediction_count=1,
            contains_livepeer_blocks=False,
            workflow_sha256="0" * 64,
            inputs_sha256="1" * 64,
            state="completed",
            termination_reason=None,
        )

    monkeypatch.setattr(cli, "run_workflow_pipeline", fake_run)

    assert (
        cli.main(
            [
                "stream",
                "--workflow",
                str(workflow_path),
                "--source",
                "camera-0",
                "--json",
            ]
        )
        == 0
    )
