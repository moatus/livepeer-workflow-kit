"""Phase 9 acceptance-integrity and drift-cleanup coverage."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.cli_contract import CLI_SCHEMA_VERSION
from roboflow_livepeer_blocks import load_blocks
from roboflow_livepeer_blocks.storyboard import (
    STORYBOARD_BLOCK_TYPE,
    LivepeerStoryboardContentGenerationManifest,
)


ROOT = Path(__file__).resolve().parents[1]
PUBLIC_FORBIDDEN_KEYS = {"testing_tier", "t2_eligible", "phase", "gate", "evidence"}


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


def _payload(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == CLI_SCHEMA_VERSION
    return payload


def test_phase9_named_debris_is_deleted() -> None:
    deleted = (
        "scripts/run_phase2_live_evidence.py",
        "scripts/run_phase3_cli_evidence.py",
        "scripts/run_phase4_blind_evaluator.py",
        "scripts/run_phase4_auto_clipper_evidence.py",
        "scripts/run_meeting_memory_live_runner_e2e.py",
        "gates/gateway-sdk-primary/run_m4.py",
        "livepeer_roboflow/auto_clipper",
        "skills/livepeer-auto-clipper",
    )
    for relative in deleted:
        assert not (ROOT / relative).exists(), relative
    cli_tree = ast.parse(
        (ROOT / "livepeer_roboflow" / "cli.py").read_text(encoding="utf-8")
    )
    assert not any(
        isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_run_contract"
        for node in ast.walk(cli_tree)
    )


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


def test_phase9_public_command_scan_covers_current_agent_surface(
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
        payload = _payload(capsys)
        assert rc in {0, 1}
        assert _json_keys(payload).isdisjoint(PUBLIC_FORBIDDEN_KEYS)
        assert args[0] in payload.values()
        if args[0] == "doctor":
            assert "runner_url" not in json.dumps(payload)
        if args[0] in {"capabilities", "search", "blocks"}:
            assert STORYBOARD_BLOCK_TYPE not in json.dumps(payload)
