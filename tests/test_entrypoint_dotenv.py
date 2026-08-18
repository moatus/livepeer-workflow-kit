from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from livepeer_roboflow import entrypoint


def test_dotenv_loads_from_cwd_without_overriding_explicit_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(
        "FINAL_EXCEPTION_DOTENV=from-file\n"
        "FINAL_EXCEPTION_PRECEDENCE=from-file\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.setenv("FINAL_EXCEPTION_DOTENV", "__test_restore__")
    os.environ.pop("FINAL_EXCEPTION_DOTENV")
    monkeypatch.setenv("FINAL_EXCEPTION_PRECEDENCE", "explicit")

    assert entrypoint.load_project_dotenv() == tmp_path / ".env"
    assert os.environ["FINAL_EXCEPTION_DOTENV"] == "from-file"
    assert os.environ["FINAL_EXCEPTION_PRECEDENCE"] == "explicit"


def test_absent_dotenv_is_a_noop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FINAL_EXCEPTION_ABSENT", raising=False)

    assert entrypoint.load_project_dotenv() is None
    assert "FINAL_EXCEPTION_ABSENT" not in os.environ


def test_entrypoint_never_leaks_loaded_secret_on_local_validation_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    from livepeer_roboflow import cli
    import livepeer_roboflow.finite_workflow as finite

    secret = "Bearer final-exception-dotenv-secret"
    (tmp_path / ".env").write_text(
        "LIVEPEER_GATEWAY_SIGNER_URL=https://signer.invalid\n"
        f"LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON='{{\"Authorization\":\"{secret}\"}}'\n",
        encoding="utf-8",
    )
    workflow = {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "prompt", "default_value": "OK"},
            {
                "type": "WorkflowParameter",
                "name": "provider",
                "default_value": "gateway_sdk",
            },
        ],
        "steps": [{"type": "not-installed@v1", "name": "bad"}],
        "outputs": [],
    }
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(workflow), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PYTHON_DOTENV_DISABLED", raising=False)
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_URL", "__test_restore__")
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON", "__test_restore__")
    os.environ.pop("LIVEPEER_GATEWAY_SIGNER_URL")
    os.environ.pop("LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON")
    monkeypatch.setattr(finite, "_validate_stock_graph", lambda _workflow: None)
    constructions = 0

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal constructions
        constructions += 1
        raise AssertionError("provider construction must follow local validation")

    monkeypatch.setattr(cli, "create_gateway_text_completion_adapter", forbidden, raising=False)
    rc = entrypoint.main(
        [
            "run",
            "--workflow",
            str(path),
                "--provider",
                "gateway_sdk",
                "--max-price-wei",
                "1000",
            "--json",
        ]
    )
    output = capsys.readouterr().out

    assert rc == 1
    assert constructions == 0
    assert secret not in output
    assert "final-exception-dotenv-secret" not in output
    payload = json.loads(output)
    assert payload["result"]["cost"]["native"]["authorized_wei"] == {
        "status": "known",
        "value": 0,
    }
