from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

import pytest

from livepeer_roboflow.agent_step import AgentInputRequired, agent_run_context
from livepeer_roboflow.capabilities.text_completion import TEXT_COMPLETION_TASK
from livepeer_roboflow.runtime import (
    LivepeerRuntime,
    OpenAITextCompletionDriver,
    RunLimits,
    CancellationState,
    run_async_sync,
)
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
PLUGIN_SRC = ROOT / "extensions" / "agent-workflows-plugin" / "src"
AGENT_BLOCK = "agent_workflows_plugin/agent_step@v1"


def test_agent_workflows_plugin_discovers_block(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(PLUGIN_SRC))
    import agent_workflows_plugin

    blocks = agent_workflows_plugin.load_blocks()
    assert [block.__name__ for block in blocks] == ["AgentStepV1"]
    assert blocks[0].get_manifest().model_fields["type"].annotation


def test_harness_adapters_parse_stub_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(PLUGIN_SRC))
    bin_dir = _stub_harnesses(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    from agent_workflows_plugin.adapters import RunInput, adapter_for

    schema = {
        "type": "object",
        "required": ["ok"],
        "properties": {"ok": {"type": "boolean"}},
    }
    for name in ("claude", "codex"):
        result = adapter_for(name).run(
            RunInput(
                prompt="return ok",
                cwd=str(tmp_path),
                timeout_sec=5,
                permission_profile="deny-unlisted",
                output_schema=schema,
            )
        )
        assert result.exit_status == "success"
        assert result.structured == {"ok": True}
        assert result.session_id

    opencode = adapter_for("opencode").run(
        RunInput(
            prompt="return text",
            cwd=str(tmp_path),
            timeout_sec=5,
            permission_profile="workspace-write",
            output_schema=schema,
        )
    )
    assert opencode.exit_status == "success"
    assert opencode.text == "opencode text"
    assert opencode.structured is None


def test_harness_adapters_refuse_bypass_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(PLUGIN_SRC))
    from agent_workflows_plugin.adapters import RunInput, adapter_for

    with pytest.raises(ValueError, match="refused"):
        adapter_for("codex").run(
            RunInput(
                prompt="x",
                cwd=str(tmp_path),
                timeout_sec=1,
                permission_profile="danger-full-access",  # type: ignore[arg-type]
            )
        )


def test_cli_suspend_resume_and_checkpoint_cleanup(tmp_path: Path) -> None:
    workflow = _write_agent_workflow(tmp_path / "workflow.json")
    first = _cli(tmp_path, "run", "--workflow", str(workflow), "--json")
    assert first.returncode == 3
    doc = json.loads(first.stdout)
    assert doc["error_code"] == "agent_input_required"
    checkpoint = Path(doc["result"]["resume_token"])
    assert checkpoint.exists()

    second = _cli(
        tmp_path,
        "resume",
        str(checkpoint),
        "--input",
        '"answered"',
        "--json",
    )
    assert second.returncode == 0, second.stdout + second.stderr
    resumed = json.loads(second.stdout)
    assert resumed["result"]["outputs"][0]["answer"] == "answered"
    assert not checkpoint.exists()


def test_cli_multi_suspension_sequence(tmp_path: Path) -> None:
    workflow = _write_agent_workflow(tmp_path / "workflow.json", steps=2)
    first = json.loads(_cli(tmp_path, "run", "--workflow", str(workflow), "--json").stdout)
    checkpoint = Path(first["result"]["resume_token"])

    second = _cli(
        tmp_path,
        "resume",
        str(checkpoint),
        "--input",
        '"first"',
        "--json",
    )
    assert second.returncode == 3
    pending = json.loads(second.stdout)
    assert pending["result"]["request"]["request"] == "first"

    third = _cli(
        tmp_path,
        "resume",
        str(checkpoint),
        "--input",
        '"second"',
        "--json",
    )
    assert third.returncode == 0, third.stdout + third.stderr
    outputs = json.loads(third.stdout)["result"]["outputs"][0]
    assert outputs == {"answer_1": "first", "answer_2": "second"}


def test_require_session_forces_suspension_under_delegated_policy(tmp_path: Path) -> None:
    workflow = _write_agent_workflow(tmp_path / "workflow.json", require_session=True)
    env = {
        "LIVEPEER_AGENT_STEP_MODE": "delegated",
        "LIVEPEER_AGENT_STEP_HARNESS": "codex",
        "LIVEPEER_AGENT_STEP_TIMEOUT_SEC": "1",
    }
    result = _cli(tmp_path, "run", "--workflow", str(workflow), "--json", extra_env=env)
    assert result.returncode == 3
    assert json.loads(result.stdout)["error_code"] == "agent_input_required"


def test_schema_validation_failure_on_resume(tmp_path: Path) -> None:
    schema = {
        "type": "object",
        "required": ["ok"],
        "properties": {"ok": {"type": "boolean"}},
    }
    workflow = _write_agent_workflow(tmp_path / "workflow.json", schema=schema)
    first = json.loads(_cli(tmp_path, "run", "--workflow", str(workflow), "--json").stdout)
    checkpoint = Path(first["result"]["resume_token"])
    failed = _cli(
        tmp_path,
        "resume",
        str(checkpoint),
        "--input",
        '{"response_structured":{"ok":"no"}}',
        "--json",
    )
    assert failed.returncode == 1
    assert json.loads(failed.stdout)["ok"] is False


def test_fake_paid_runtime_call_replays_once_across_suspend_resume() -> None:
    client = _CountingTextClient()
    runtime = LivepeerRuntime(
        provider="gateway_sdk",
        limits=RunLimits(
            deadline=9999999999.0,
            cancellation=CancellationState(),
        ),
        application_clients={OpenAITextCompletionDriver.driver_id: client},
    )
    driver = OpenAITextCompletionDriver()
    with agent_run_context() as state:
        result = run_async_sync(
            runtime.execute(
                driver,
                {"prompt": "hello", "max_tokens": 1, "temperature": 0.0},
            )
        )
        assert result["data"]["text"] == "paid once"
        with pytest.raises(AgentInputRequired):
            from livepeer_roboflow.extensions import response_or_suspend

            response_or_suspend({"request": "continue"})
        memo = dict(state.paid_call_memo)

    with agent_run_context(
        responses={"agent_step:1:9e0907a423018771": "ok"},
        paid_call_memo=memo,
    ):
        replayed = run_async_sync(
            runtime.execute(
                driver,
                {"prompt": "hello", "max_tokens": 1, "temperature": 0.0},
            )
        )
    assert replayed["data"]["text"] == "paid once"
    assert client.calls == 1


class _CountingTextClient:
    application = "fake-sdk/text"
    request_model = "fake-sdk/text"

    def __init__(self) -> None:
        self.calls = 0

    async def complete_chat(
        self,
        payload: Mapping[str, Any],
        *,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        del timeout_seconds
        self.calls += 1
        return {
            "id": "fake",
            "object": "chat.completion",
            "created": 1,
            "model": payload["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "paid once"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }


def _cli(
    cwd: Path,
    *args: str,
    extra_env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.update(
        {
            "PYTHONPATH": f"{ROOT}{os.pathsep}{PLUGIN_SRC}",
            "WORKFLOWS_PLUGINS": "agent_workflows_plugin",
        }
    )
    if extra_env:
        env.update(dict(extra_env))
    return subprocess.run(
        [sys.executable, "-m", "livepeer_roboflow", *args],
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _write_agent_workflow(
    path: Path,
    *,
    steps: int = 1,
    schema: Mapping[str, Any] | None = None,
    require_session: bool = False,
) -> Path:
    workflow_steps = []
    outputs = []
    for index in range(1, steps + 1):
        name = f"ask_{index}"
        step: dict[str, Any] = {
            "type": AGENT_BLOCK,
            "name": name,
            "request": (
                f"$steps.ask_{index - 1}.response_text"
                if steps > 1 and index > 1
                else f"request {index}"
            ),
        }
        if schema is not None:
            step["response_schema"] = dict(schema)
        if require_session:
            step["require_session"] = True
        workflow_steps.append(step)
        outputs.append(
            {
                "type": "JsonField",
                "name": "answer" if steps == 1 else f"answer_{index}",
                "selector": f"$steps.{name}.response_text",
            }
        )
    path.write_text(
        json.dumps({"version": "1.0", "inputs": [], "steps": workflow_steps, "outputs": outputs}),
        encoding="utf-8",
    )
    return path


def _stub_harnesses(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_executable(
        bin_dir / "claude",
        """
import json
print(json.dumps({
  "type": "result",
  "subtype": "success",
  "result": "claude text",
  "structured_output": {"ok": True},
  "session_id": "claude-session",
  "total_cost_usd": 0.01,
  "usage": {"input_tokens": 1, "output_tokens": 1}
}))
""",
    )
    _write_executable(
        bin_dir / "codex",
        """
import json, sys
schema = "--output-schema" in sys.argv
print(json.dumps({"type": "thread.started", "thread_id": "codex-thread"}))
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps({"ok": True}) if schema else "codex text"}}))
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
""",
    )
    _write_executable(
        bin_dir / "opencode",
        """
import json
print(json.dumps({"type": "text", "sessionID": "open-session", "part": {"type": "text", "text": "opencode text", "time": {"end": 1}}}))
""",
    )
    return bin_dir


def _write_executable(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env python3\n" + body.lstrip(), encoding="utf-8")
    path.chmod(0o755)
