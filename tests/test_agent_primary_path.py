"""Agent primary path: discover, author, validate, run via the packaged skill."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any, Mapping

from livepeer_roboflow import cli
import livepeer_roboflow.runtime as runtime_module


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "skills" / "livepeer-workflow-construction"
PLUGIN_SKILL_ROOT = (
    ROOT
    / "plugins"
    / "livepeer-agent-media"
    / "skills"
    / "livepeer-workflow-construction"
)
PLUGIN_SKILLS_ROOT = ROOT / "plugins" / "livepeer-agent-media" / "skills"
PRIMARY_PATH_FORBIDDEN_COMMANDS = (
    "capabilities",
    "search",
    "doctor",
    "resolve-source",
    "status",
    "events",
    "artifacts",
)
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
STOCK_EXPRESSION = "roboflow_core/expression@v1"


class _Phase8TextClient:
    application = "test/phase8-openai-compatible"
    request_model = application

    def __init__(self) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self.close_count = 0

    async def complete_chat(
        self, payload: Mapping[str, Any], *, timeout_seconds: float
    ) -> Mapping[str, Any]:
        assert timeout_seconds > 0
        self.calls.append(dict(payload))
        prompt = payload["messages"][0]["content"]
        return {
            "id": "chatcmpl-phase8",
            "object": "chat.completion",
            "created": 1,
            "model": payload["model"],
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": f"OK:{prompt}"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    async def aclose(self) -> None:
        self.close_count += 1


def _skill_surface_files() -> list[Path]:
    return sorted(
        {
            path
            for root in (SKILL_ROOT, PLUGIN_SKILLS_ROOT)
            for path in root.rglob("*")
            if path.is_file() and path.suffix in {".md", ".yaml", ".yml"}
        }
    )


def _normal_loop(skill: str) -> str:
    _, _, after_heading = skill.partition("## Normal Loop")
    section, _, _ = after_heading.partition("## Authoring Notes")
    return section


def _product_command_names_from_examples() -> set[str]:
    names: set[str] = set()
    for path in _skill_surface_files():
        text = path.read_text(encoding="utf-8")
        for block in re.findall(r"```bash\n(.*?)\n```", text, flags=re.DOTALL):
            for raw_line in block.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                tokens = shlex.split(line)
                if not tokens:
                    continue
                if tokens[0] in {"livepeer-roboflow", "<resolved-cli>"} and len(tokens) > 1:
                    names.add(tokens[1])
                elif (
                    len(tokens) > 3
                    and tokens[1:3] == ["-m", "livepeer_roboflow"]
                ):
                    names.add(tokens[3])
    return names


def _parser_commands() -> set[str]:
    parser = cli.build_parser()
    for action in parser._subparsers._group_actions:  # noqa: SLF001
        choices = getattr(action, "choices", None)
        if choices:
            return set(choices)
    raise AssertionError("CLI parser exposes no subcommands")


def test_skill_primary_path_is_blocks_build_validate_run_then_outputs() -> None:
    skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
    normal_loop = _normal_loop(skill)

    assert "livepeer-roboflow blocks --json" in normal_loop
    assert "livepeer-roboflow build text-completion-single-block" in normal_loop
    assert "livepeer-roboflow validate workflow.json --json" in normal_loop
    assert "livepeer-roboflow run --workflow workflow.json" in normal_loop
    assert "Read `result.outputs`" in normal_loop
    assert not any(command in normal_loop for command in PRIMARY_PATH_FORBIDDEN_COMMANDS)


def test_product_commands_shown_by_skill_exist() -> None:
    assert _product_command_names_from_examples() <= _parser_commands()


def test_plugin_skill_copy_matches_canonical_sources() -> None:
    def files(root: Path) -> dict[str, str]:
        return {
            path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
            for path in root.rglob("*")
            if path.is_file()
        }

    assert files(PLUGIN_SKILL_ROOT) == files(SKILL_ROOT)


def test_clean_agent_discover_author_validate_run_path(
    tmp_path: Path,
    monkeypatch: Any,
    capsys: Any,
) -> None:
    workflow_path = tmp_path / "workflow.json"
    client = _Phase8TextClient()

    rc = cli.main(["blocks", "--json"])
    blocks_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert blocks_payload["ok"] is True
    assert any(
        block["discriminator"] == LIVEPEER_TEXT
        for block in blocks_payload["result"]["blocks"]
    )

    rc = cli.main(
        [
            "describe-block",
            LIVEPEER_TEXT,
            "--json",
        ]
    )
    describe_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert describe_payload["result"]["block"]["input_schema"]["required"] == ["prompt"]

    rc = cli.main(["describe-block", STOCK_EXPRESSION, "--json"])
    stock_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert stock_payload["result"]["block"]["discriminator"] == STOCK_EXPRESSION

    workflow_path.write_text(
        json.dumps(
            {
                "version": "1.0",
                "inputs": [
                    {
                        "type": "WorkflowParameter",
                        "name": "prompt",
                        "default_value": "Reply with OK.",
                    }
                ],
                "steps": [
                    {
                        "type": STOCK_EXPRESSION,
                        "name": "stock_prompt",
                        "data": {"value": "$inputs.prompt"},
                        "switch": {
                            "type": "CasesDefinition",
                            "cases": [],
                            "default": {
                                "type": "DynamicCaseResult",
                                "parameter_name": "value",
                            },
                        },
                    },
                    {
                        "type": LIVEPEER_TEXT,
                        "name": "completion",
                        "prompt": "$steps.stock_prompt.output",
                        "max_tokens": 1,
                        "temperature": 0.0,
                    },
                ],
                "outputs": [
                    {
                        "type": "JsonField",
                        "name": "text",
                        "selector": "$steps.completion.text",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    rc = cli.main(["validate", str(workflow_path), "--json"])
    validate_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert validate_payload["ok"] is True

    monkeypatch.setattr(
        runtime_module, "_endpoint_text_client_from_env", lambda: client
    )

    rc = cli.main(
        [
            "run",
            "--workflow",
            str(workflow_path),
            "--input",
            'prompt="Reply with OK."',
            "--provider",
            "endpoint",
            "--json",
        ]
    )
    run_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert run_payload["schema_version"] == "livepeer.cli.v1"
    assert run_payload["result"]["state"] == "completed"
    assert run_payload["result"]["outputs"] == [{"text": "OK:Reply with OK."}]
    assert run_payload["result"]["contains_livepeer_blocks"] is True
    assert [call["messages"][0]["content"] for call in client.calls] == [
        "Reply with OK."
    ]
    assert client.close_count == 1
