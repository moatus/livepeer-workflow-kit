from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from livepeer_roboflow.inference_environment import (
    OPTIONAL_MODEL_FLAGS,
    configure_workflow_only_inference,
)
from tests.support.paths import repo_root


ROOT = repo_root(__file__)


def test_workflow_only_defaults_disable_unused_local_models(monkeypatch) -> None:
    for name in (
        *OPTIONAL_MODEL_FLAGS,
        "WORKFLOWS_PLUGIN_ONLY_CORE",
        "WORKFLOWS_PLUGINS",
        "DISABLE_VERSION_CHECK",
    ):
        monkeypatch.delenv(name, raising=False)

    configure_workflow_only_inference()

    assert os.environ["WORKFLOWS_PLUGIN_ONLY_CORE"] == "true"
    assert os.environ["WORKFLOWS_PLUGINS"] == "roboflow_livepeer_blocks"
    assert os.environ["DISABLE_VERSION_CHECK"] == "True"
    assert {os.environ[name] for name in OPTIONAL_MODEL_FLAGS} == {"False"}


def test_explicit_operator_model_flags_are_not_overridden(monkeypatch) -> None:
    monkeypatch.setenv("QWEN_3_5_ENABLED", "True")
    monkeypatch.setenv("WORKFLOWS_PLUGIN_ONLY_CORE", "false")
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "custom_plugin,custom.nested")
    monkeypatch.setenv("DISABLE_VERSION_CHECK", "False")

    configure_workflow_only_inference()
    configure_workflow_only_inference()

    assert os.environ["QWEN_3_5_ENABLED"] == "True"
    assert os.environ["WORKFLOWS_PLUGIN_ONLY_CORE"] == "false"
    assert os.environ["WORKFLOWS_PLUGINS"] == (
        "custom_plugin,custom.nested,roboflow_livepeer_blocks"
    )
    assert os.environ["DISABLE_VERSION_CHECK"] == "True"


def test_plugin_none_removes_default_livepeer_plugin_and_preserves_customs(
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "WORKFLOWS_PLUGINS",
        " custom_plugin,roboflow_livepeer_blocks,,custom_plugin,custom.nested ",
    )

    configure_workflow_only_inference(plugin=None)

    assert os.environ["WORKFLOWS_PLUGINS"] == "custom_plugin,custom.nested"


def test_empty_plugin_configuration_does_not_leave_blank_environment_value(
    monkeypatch,
) -> None:
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "roboflow_livepeer_blocks,,")

    configure_workflow_only_inference(plugin=None)

    assert "WORKFLOWS_PLUGINS" not in os.environ


def test_module_and_generated_console_bootstrap_before_cli_import(tmp_path) -> None:
    guard = tmp_path / "guard"
    guard.mkdir()
    state = tmp_path / "state.json"
    (guard / "sitecustomize.py").write_text(
        """
import atexit
import json
import os
from pathlib import Path
import socket
import sys

assert "WORKFLOWS_PLUGIN_ONLY_CORE" not in os.environ
assert "WORKFLOWS_PLUGINS" not in os.environ
assert "DISABLE_VERSION_CHECK" not in os.environ
state = {"cli_boundary_checks": 0, "dns_attempts": 0, "socket_attempts": 0}

class BoundaryGuard:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {
            "livepeer_roboflow.cli",
            "livepeer_roboflow.finite_workflow",
            "livepeer_roboflow.capabilities",
        } or fullname == "inference" or fullname.startswith("inference."):
            assert os.environ.get("WORKFLOWS_PLUGIN_ONLY_CORE") == "true"
            plugins = [
                item.strip()
                for item in os.environ.get("WORKFLOWS_PLUGINS", "").split(",")
                if item.strip()
            ]
            assert plugins.count("roboflow_livepeer_blocks") == 1
            assert os.environ.get("DISABLE_VERSION_CHECK") == "True"
            state["cli_boundary_checks"] += 1
        return None

def blocked_connect(*args, **kwargs):
    state["socket_attempts"] += 1
    raise AssertionError("entrypoint bootstrap test forbids sockets")

def blocked_dns(*args, **kwargs):
    state["dns_attempts"] += 1
    raise AssertionError("entrypoint bootstrap test forbids DNS")

sys.meta_path.insert(0, BoundaryGuard())
socket.socket.connect = blocked_connect
socket.getaddrinfo = blocked_dns
atexit.register(
    lambda: Path(os.environ["ENTRYPOINT_STATE"]).write_text(
        json.dumps(state, sort_keys=True), encoding="utf-8"
    )
)
""",
        encoding="utf-8",
    )
    console = tmp_path / "livepeer-roboflow"
    console.write_text(
        """#!/usr/bin/env python3
from livepeer_roboflow.cli import main
raise SystemExit(main())
""",
        encoding="utf-8",
    )
    console.chmod(0o755)

    commands = (
        [sys.executable, "-m", "livepeer_roboflow", "version", "--json"],
        [str(console), "version", "--json"],
    )
    for index, command in enumerate(commands):
        current_state = state.with_name(f"state-{index}.json")
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": os.pathsep.join((str(guard), str(ROOT))),
            "ENTRYPOINT_STATE": str(current_state),
            "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        }
        completed = subprocess.run(
            command,
            cwd=tmp_path,
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is True
        observed = json.loads(current_state.read_text(encoding="utf-8"))
        assert observed["cli_boundary_checks"] > 0
        assert observed["dns_attempts"] == 0
        assert observed["socket_attempts"] == 0
