"""Native-only parity governed by SPEC 006 section 2.2 and the AGENTS.md native-workflow boundary."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor
from tests.support.paths import repo_root


ROOT = repo_root(__file__)


def _native_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {
                "type": "WorkflowParameter",
                "name": "session_id",
                "default_value": "unused",
            }
        ],
        "steps": [
            {
                "type": "roboflow_core/expression@v1",
                "name": "first",
                "data": {},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {
                        "type": "StaticCaseResult",
                        "value": "native-ok",
                    },
                },
            },
            {
                "type": "roboflow_core/expression@v1",
                "name": "second",
                "data": {"value": "$steps.first.output"},
                "switch": {
                    "type": "CasesDefinition",
                    "cases": [],
                    "default": {
                        "type": "DynamicCaseResult",
                        "parameter_name": "value",
                    },
                },
            },
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "message",
                "selector": "$steps.second.output",
            }
        ],
    }


@pytest.fixture()
def native_workflow_path(tmp_path: Path) -> Path:
    path = tmp_path / "native-workflow.json"
    path.write_text(json.dumps(_native_workflow()), encoding="utf-8")
    return path


def test_native_only_workflow_runs_through_cli_without_livepeer_flags(
    native_workflow_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["run", "--workflow", str(native_workflow_path), "--json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)

    assert rc == 0
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["command"] == "run"
    assert payload["ok"] is True
    assert payload["outputs"] == [{"message": "native-ok"}]
    assert payload["result"]["outputs"] == [{"message": "native-ok"}]
    assert payload["contains_livepeer_blocks"] is False
    assert captured.err == ""
    assert captured.out.count('"schema_version": "livepeer.cli.v1"') == 1


def test_native_only_workflow_never_invokes_livepeer_runtime_factory(
    native_workflow_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = {"factory": 0}

    def factory(**_kwargs: Any) -> Any:
        calls["factory"] += 1
        raise AssertionError("native-only workflow must not create Livepeer runtime")

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", factory)
    rc = cli.main(["run", "--workflow", str(native_workflow_path), "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["outputs"] == [{"message": "native-ok"}]
    assert calls == {"factory": 0}


def test_native_only_workflow_ignores_stale_livepeer_provider_flags(
    native_workflow_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = {"factory": 0}

    def factory(**_kwargs: Any) -> Any:
        calls["factory"] += 1
        raise AssertionError("native-only workflow must not create Livepeer runtime")

    monkeypatch.setattr(runtime_module, "create_livepeer_runtime", factory)
    rc = cli.main(
        [
            "run",
            "--workflow",
            str(native_workflow_path),
            "--provider",
            "gateway_sdk",
            "--max-price-wei",
            "1000",
            "--timeout-seconds",
            "5",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["outputs"] == [{"message": "native-ok"}]
    assert payload["contains_livepeer_blocks"] is False
    assert calls == {"factory": 0}


def test_native_outputs_are_equivalent_with_livepeer_plugin_loaded_and_absent(
    native_workflow_path: Path,
) -> None:
    loaded = _run_executor_subprocess(native_workflow_path, load_plugin=True)
    absent = _run_executor_subprocess(native_workflow_path, load_plugin=False)

    assert loaded == absent == [{"message": "native-ok"}]


class _RuntimeForPhase1:
    async def execute_capability(
        self, capability_id: str, inputs: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        assert capability_id == "text.completion"
        return {
            "status": "completed",
            "data": {"text": f"livepeer:{inputs['prompt']}"},
            "usage": {},
            "events": [],
            "provider_metadata": {"provider": "endpoint"},
        }

    async def aclose(self) -> None:
        return None


def test_multiblock_graph_containing_livepeer_block_executes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow = _native_workflow()
    workflow["steps"].append(
        {
            "type": "roboflow_livepeer_blocks/livepeer_text_completion@v1",
            "name": "livepeer_completion",
            "prompt": "$steps.second.output",
            "max_tokens": 1,
            "temperature": 0.0,
        }
    )
    workflow["outputs"] = [
        {
            "type": "JsonField",
            "name": "message",
            "selector": "$steps.livepeer_completion.text",
        }
    ]
    monkeypatch.setattr(
        runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: _RuntimeForPhase1(),
    )

    result = workflow_executor.run_workflow(workflow, provider="endpoint")

    assert list(result.outputs) == [{"message": "livepeer:native-ok"}]
    assert result.contains_livepeer_blocks is True


def _run_executor_subprocess(path: Path, *, load_plugin: bool) -> list[dict[str, Any]]:
    code = """
import json
import logging
import sys
from livepeer_roboflow.workflow_executor import load_workflow_json, run_workflow
logging.disable(logging.CRITICAL)
workflow = load_workflow_json(sys.argv[1])
load_plugin = sys.argv[2] == "1"
result = run_workflow(workflow, load_livepeer_plugin=load_plugin)
print(json.dumps(list(result.outputs), sort_keys=True))
"""
    env = os.environ.copy()
    env.pop("WORKFLOWS_PLUGINS", None)
    completed = subprocess.run(
        [sys.executable, "-c", code, str(path), "1" if load_plugin else "0"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])
