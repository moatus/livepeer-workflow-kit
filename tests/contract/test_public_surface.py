"""Public surface contracts governed by SPEC 006 section 2.2 and AGENTS.md runtime boundaries."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, get_args

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.cli_contract import CLI_SCHEMA_VERSION
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.workflow_executor import WorkflowRunResult
from roboflow_livepeer_blocks import load_blocks
from roboflow_livepeer_blocks.audio_promotions import (
    LivepeerAudioASRV1,
    LivepeerAudioStemSeparationV1,
    LivepeerTextToSpeechV1,
)
from roboflow_livepeer_blocks.image_blocks import LivepeerImageScreenUnderstandingV1
from roboflow_livepeer_blocks.image_promotions import (
    LivepeerImageBackgroundRemovalV1,
    LivepeerImageUpscaleV1,
    LivepeerTextToImageV1,
)
from roboflow_livepeer_blocks.block import LivepeerAudioTranscribeV1
from roboflow_livepeer_blocks.gateway_call import LivepeerGatewayCallV1
from roboflow_livepeer_blocks.local_media import LivepeerLocalMediaTrimV1
from roboflow_livepeer_blocks.storyboard import (
    STORYBOARD_BLOCK_TYPE,
    LivepeerStoryboardContentGenerationManifest,
)
from roboflow_livepeer_blocks.text_completion import LivepeerTextCompletionV1
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
PUBLIC_FORBIDDEN_KEYS = {"testing_tier", "t2_eligible", "phase", "gate", "evidence"}
_BATCH_CLI_JSON_SCRIPT = """
import contextlib
import io
import json
import sys

from livepeer_roboflow import cli


results = []
for args in json.loads(sys.argv[1]):
    stdout = io.StringIO()
    stderr = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        returncode = cli.main(args) or 0
    if returncode != 0:
        sys.stderr.write(stderr.getvalue())
        sys.stderr.write(stdout.getvalue())
        raise SystemExit(returncode)
    results.append({"args": args, "stdout": stdout.getvalue()})
print(json.dumps(results))
"""


def _json_keys(document: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(document, Mapping):
        keys.update(str(key) for key in document)
        for value in document.values():
            keys.update(_json_keys(value))
    elif isinstance(document, list):
        for value in document:
            keys.update(_json_keys(value))
    return keys


def _contains_structured_runner_provider(document: Any) -> bool:
    """Detect retired provider values without rejecting ordinary prose."""
    if isinstance(document, Mapping):
        for key, value in document.items():
            key_text = str(key)
            if key_text in {"provider", "execution_provider"} and str(value) == "runner":
                return True
            if key_text in {"providers", "provider_availability", "executability"}:
                if _provider_surface_contains_runner(value):
                    return True
            if _contains_structured_runner_provider(value):
                return True
    elif isinstance(document, list):
        return any(_contains_structured_runner_provider(value) for value in document)
    return False


def _provider_surface_contains_runner(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(str(key) == "runner" for key in value)
    if isinstance(value, list):
        return any(str(item) == "runner" for item in value)
    return str(value) == "runner"


def test_default_load_blocks_registers_task_capability_and_local_blocks() -> None:
    assert tuple(load_blocks()) == (
        LivepeerAudioASRV1,
        LivepeerAudioStemSeparationV1,
        LivepeerAudioTranscribeV1,
        LivepeerGatewayCallV1,
        LivepeerImageBackgroundRemovalV1,
        LivepeerImageScreenUnderstandingV1,
        LivepeerImageUpscaleV1,
        LivepeerLocalMediaTrimV1,
        LivepeerTextToImageV1,
        LivepeerTextToSpeechV1,
        LivepeerTextCompletionV1,
    )


def test_runner_absent_from_public_provider_surface_and_help() -> None:
    from livepeer_roboflow.capabilities import __all__ as capability_exports
    from livepeer_roboflow.schemas.capability import CapabilityResult

    assert "RUNNER_PROVIDER" not in capability_exports
    assert "RunnerProvider" not in capability_exports
    assert "runner" not in get_args(CapabilityResult.model_fields["provider"].annotation)
    for schema in (ROOT / "schemas" / "capabilities").glob("*.json"):
        assert '"runner"' not in schema.read_text(encoding="utf-8")

    for args in (
        (),
        ("run", "--help"),
        ("validate", "--help"),
        ("doctor", "--help"),
        ("capabilities", "--help"),
        ("search", "--help"),
        ("analyze", "--help"),
        ("transcribe", "--help"),
    ):
        completed = subprocess.run(
            [sys.executable, "-m", "livepeer_roboflow", *args],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        assert "runner" not in completed.stdout.lower()
        assert "run-session" not in completed.stdout.lower()
        assert "recorded-local" not in completed.stdout.lower()


def test_core_run_modules_have_no_session_runtime_imports_or_pack_branches() -> None:
    for relative in (
        "livepeer_roboflow/cli.py",
        "livepeer_roboflow/finite_workflow.py",
        "livepeer_roboflow/runtime.py",
        "livepeer_roboflow/workflow_executor.py",
        "roboflow_livepeer_blocks/providers.py",
        "roboflow_livepeer_blocks/client.py",
        *tuple(
            str(path.relative_to(ROOT))
            for path in sorted((ROOT / "livepeer_roboflow" / "capabilities").glob("*.py"))
        ),
    ):
        source = (ROOT / relative).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=relative)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert "session_runtime" not in module
                assert "auto_clipper" not in module
                assert not module.endswith(".recipes")
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "session_runtime" not in alias.name
                    assert "auto_clipper" not in alias.name
                    assert not alias.name.endswith(".recipes")
            if isinstance(node, ast.Compare):
                assert "pack_id" not in ast.unparse(node)
                assert "recipe" not in ast.unparse(node)


def test_auto_clipper_skill_is_not_shipped() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "skills/livepeer-auto-clipper" not in pyproject
    assert not (ROOT / "skills" / "livepeer-auto-clipper" / "SKILL.md").exists()
    assert not (
        ROOT
        / "plugins"
        / "livepeer-agent-media"
        / "skills"
        / "livepeer-auto-clipper"
        / "SKILL.md"
    ).exists()


def test_pack_run_resolves_pack_to_workflow_executor(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, Any]] = []

    def fake_run_workflow(
        workflow: Mapping[str, Any],
        *,
        input_entries: tuple[str, ...],
        provider: str | None,
        max_price_wei: str | int | None,
        timeout_seconds: str | int | None,
    ) -> WorkflowRunResult:
        calls.append(
            {
                "workflow": workflow,
                "input_entries": input_entries,
                "provider": provider,
                "max_price_wei": max_price_wei,
                "timeout_seconds": timeout_seconds,
            }
        )
        return WorkflowRunResult(
            workflow=workflow,
            inputs={},
            outputs=[{"visual_result": {"ok": True}}],
            workflow_sha256="w" * 64,
            inputs_sha256="i" * 64,
            contains_livepeer_blocks=True,
        )

    monkeypatch.setattr(cli, "run_workflow", fake_run_workflow)
    exit_code = cli.main(
        [
            "run",
            "meeting-memory",
            "--provider",
            "endpoint",
            "--input",
            'image="/tmp/frame.png"',
            "--input",
            'video_metadata={"source":"fixture"}',
            "--json",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["result"]["pack"] == "meeting-memory"
    assert calls[0]["provider"] == "endpoint"
    assert calls[0]["input_entries"] == (
        'output_dir=""',
        'image="/tmp/frame.png"',
        'video_metadata={"source":"fixture"}',
    )


def test_public_cli_outputs_do_not_expose_retired_test_fields(tmp_path: Path) -> None:
    native_workflow = tmp_path / "native.json"
    native_workflow.write_text(
        json.dumps(
            {
                "version": "1.0",
                "inputs": [
                    {
                        "type": "WorkflowParameter",
                        "name": "seed",
                        "default_value": "ok",
                    }
                ],
                "steps": [
                    {
                        "type": "roboflow_core/expression@v1",
                        "name": "native",
                        "data": {},
                        "switch": {
                            "type": "CasesDefinition",
                            "cases": [],
                            "default": {
                                "type": "StaticCaseResult",
                                "value": "native-ok",
                            },
                        },
                    }
                ],
                "outputs": [
                    {
                        "type": "JsonField",
                        "name": "message",
                        "selector": "$steps.native.output",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    commands = (
        ("capabilities", "--offline", "--json"),
        ("blocks", "--json"),
        ("describe-block", "roboflow_livepeer_blocks/livepeer_text_completion@v1", "--json"),
        ("list", "--json"),
        ("version", "--json"),
        ("validate", str(native_workflow), "--json"),
        ("run", "--workflow", str(native_workflow), "--json"),
    )
    completed = subprocess.run(
        [sys.executable, "-c", _BATCH_CLI_JSON_SCRIPT, json.dumps(commands)],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    for result in json.loads(completed.stdout):
        payload = json.loads(result["stdout"])
        assert _json_keys(payload).isdisjoint(PUBLIC_FORBIDDEN_KEYS)
        assert not _contains_structured_runner_provider(payload)


def test_image_runtime_rejects_legacy_source_session_fields() -> None:
    class Runtime:
        async def execute_capability(
            self, *_args: Any, **_kwargs: Any
        ) -> Mapping[str, Any]:
            raise AssertionError("runtime provider work attempted")

    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=Runtime())
    for field, value in (
        ("session_id", "sess_legacy"),
        ("model_id", "legacy-model"),
        ("vision_backend", "livepeer_remote"),
        ("florence2_runner_url", "http://example.invalid"),
    ):
        with pytest.raises(FiniteWorkflowError) as exc_info:
            block.run(image=object(), **{field: value})
        assert exc_info.value.code == "workflow_legacy_image_field_forbidden"


def test_storyboard_is_quarantined_from_default_blocks_with_single_discriminator() -> None:
    assert STORYBOARD_BLOCK_TYPE not in {
        literal
        for block in load_blocks()
        for literal in getattr(
            block.get_manifest().model_fields["type"].annotation,
            "__args__",
            (),
        )
    }
    schema = LivepeerStoryboardContentGenerationManifest.model_json_schema()
    assert schema["properties"]["type"] == {
        "const": STORYBOARD_BLOCK_TYPE,
        "title": "Type",
        "type": "string",
    }


def test_public_command_scan_covers_current_agent_surface(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    media = tmp_path / "media.bin"
    media.write_bytes(b"fixture")
    workflow_path = tmp_path / "screen.json"

    def fake_execute(_driver: Any, _input: Mapping[str, Any], **_kwargs: Any) -> dict[str, Any]:
        return {
            "status": "completed",
            "data": {"text": "ok", "caption": "ok"},
            "usage": {},
            "events": [],
            "provider_metadata": {"provider": "endpoint"},
        }

    monkeypatch.setattr(cli, "execute_livepeer_capability", fake_execute)

    commands = (
        ["doctor", "--json"],
        ["capabilities", "--offline", "--json"],
        ["transcribe", str(media), "--provider", "endpoint", "--json"],
        ["analyze", str(media), "--provider", "endpoint", "--json"],
        ["search", "--task", "text.completion", "--offline", "--json"],
        ["blocks", "--json"],
        ["build", "screen-understanding", "--output", str(workflow_path), "--json"],
        ["eject", "meeting-memory", "--output", str(tmp_path / "ejected.json"), "--json"],
    )
    for args in commands:
        rc = cli.main(args)
        payload = json.loads(capsys.readouterr().out)
        assert payload["schema_version"] == CLI_SCHEMA_VERSION
        assert rc in {0, 1}
        assert _json_keys(payload).isdisjoint(PUBLIC_FORBIDDEN_KEYS)
        assert args[0] in payload.values()
        if args[0] == "doctor":
            assert "runner_url" not in json.dumps(payload)
        if args[0] in {"capabilities", "search", "blocks"}:
            assert STORYBOARD_BLOCK_TYPE not in json.dumps(payload)
