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


def test_livepeer_env_file_loads_from_outside_project_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_dir = tmp_path / "app"
    kit_dir = tmp_path / "kit"
    app_dir.mkdir()
    kit_dir.mkdir()
    env_file = kit_dir / ".env"
    env_file.write_text("FINAL_EXCEPTION_EXTERNAL=loaded\n", encoding="utf-8")
    monkeypatch.chdir(app_dir)
    monkeypatch.delenv("FINAL_EXCEPTION_EXTERNAL", raising=False)
    monkeypatch.setenv("LIVEPEER_ENV_FILE", str(env_file))

    assert entrypoint.load_project_dotenv() == env_file
    assert os.environ["FINAL_EXCEPTION_EXTERNAL"] == "loaded"


def test_explicit_env_file_does_not_override_process_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / "explicit.env"
    env_file.write_text("FINAL_EXCEPTION_PRECEDENCE=from-file\n", encoding="utf-8")
    monkeypatch.setenv("FINAL_EXCEPTION_PRECEDENCE", "explicit")
    monkeypatch.delenv("LIVEPEER_ENV_FILE", raising=False)

    assert entrypoint.load_project_dotenv(env_file) == env_file
    assert os.environ["FINAL_EXCEPTION_PRECEDENCE"] == "explicit"


def test_cli_env_file_option_loads_from_outside_project_dir(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    env_file = tmp_path / "kit.env"
    env_file.write_text("FINAL_EXCEPTION_CLI_ENV_FILE=loaded\n", encoding="utf-8")
    monkeypatch.chdir(app_dir)
    monkeypatch.delenv("LIVEPEER_ENV_FILE", raising=False)
    monkeypatch.delenv("FINAL_EXCEPTION_CLI_ENV_FILE", raising=False)

    rc = entrypoint.main(["--env-file", str(env_file), "version", "--json"])

    assert rc == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert os.environ["FINAL_EXCEPTION_CLI_ENV_FILE"] == "loaded"


def test_missing_explicit_env_file_is_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    missing = tmp_path / "missing.env"
    monkeypatch.delenv("LIVEPEER_ENV_FILE", raising=False)

    with pytest.raises(entrypoint.DotenvLoadError, match=f"env file not found: {missing}"):
        entrypoint.load_project_dotenv(missing)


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
