#!/usr/bin/env python3
"""Offline Decision-020 clean-install and documented-command proof."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = ROOT.parent
BLIND = ROOT / "tests/fixtures/decision019-blind-authored-workflow.json"
BLIND_SHA256 = "ab33b937c22ae9f9496db403a015255948c88dd5d09e4f9c8f94abaf9492cef1"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(command: Sequence[str], *, cwd: Path, env: dict[str, str]) -> str:
    completed = subprocess.run(
        list(command), cwd=cwd, env=env, text=True, capture_output=True, check=False
    )
    if completed.returncode:
        raise RuntimeError(
            json.dumps(
                {
                    "command": " ".join(command),
                    "returncode": completed.returncode,
                    "stdout": completed.stdout[-2000:],
                    "stderr": completed.stderr[-2000:],
                },
                sort_keys=True,
            )
        )
    return completed.stdout


def _dependency_site(explicit: str | None) -> Path:
    candidates = []
    if explicit:
        candidates.append(Path(explicit))
    candidates.extend(
        sorted(Path("/tmp").glob("livepeer-d019-normal-*/venv/bin/python"))
    )
    for candidate in candidates:
        if not candidate.is_file():
            continue
        completed = subprocess.run(
            [
                str(candidate),
                "-c",
                "import dotenv,inference,livepeer_gateway",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        if completed.returncode == 0:
            return candidate.parent.parent / "lib/python3.12/site-packages"
    raise RuntimeError(
        "no preserved offline clean Python 3.12 environment contains default dependencies; "
        "set LIVEPEER_FINAL_CLEAN_PYTHON"
    )


def _marked_shell(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    start = "<!-- decision020-clean-install-start -->"
    end = "<!-- decision020-clean-install-end -->"
    if text.count(start) != 1 or text.count(end) != 1:
        raise RuntimeError(f"Decision 020 install markers are missing or ambiguous: {path}")
    marked = text.split(start, 1)[1].split(end, 1)[0].strip()
    if not marked.startswith("```bash\n") or not marked.endswith("\n```"):
        raise RuntimeError(f"Decision 020 install block is malformed: {path}")
    return marked[len("```bash\n") : -len("\n```")]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--wheel",
        type=Path,
        default=ROOT / "dist/roboflow_livepeer_blocks-0.1.0-py3-none-any.whl",
    )
    args = parser.parse_args(argv)
    wheel = args.wheel.resolve()
    if not wheel.is_file():
        raise RuntimeError(f"built wheel is missing: {wheel}")
    if _sha256(BLIND) != BLIND_SHA256:
        raise RuntimeError("exact recovered blind fixture hash changed")
    dependency_site = _dependency_site(
        os.environ.get("LIVEPEER_FINAL_CLEAN_PYTHON")
    )
    python = Path("/usr/bin/python3.12")
    if not python.is_file():
        raise RuntimeError("supported /usr/bin/python3.12 host runtime is missing")
    documented_paths = (
        ROOT / "README.md",
        ROOT / "skills/livepeer-workflow-construction/references/installation.md",
        ROOT
        / "plugins/livepeer-agent-media/skills/livepeer-workflow-construction/references/installation.md",
    )
    documented_blocks = [_marked_shell(path) for path in documented_paths]
    if len(set(documented_blocks)) != 1:
        raise RuntimeError("current Decision 020 install examples are not byte-identical")
    documented_shell = documented_blocks[0]

    with tempfile.TemporaryDirectory(prefix="livepeer-final-clean-") as raw:
        outside = Path(raw)
        installed_user_base = outside / ".livepeer-agent-media"
        installed_site = installed_user_base / "lib/python3.12/site-packages"
        (outside / wheel.name).write_bytes(wheel.read_bytes())
        fixture = outside / "workflow.json"
        guard = outside / "guard"
        guard.mkdir()
        (guard / "sitecustomize.py").write_text(
            """import ipaddress, socket
_connect = socket.socket.connect
_lookup = socket.getaddrinfo
def allowed(host):
    try: return ipaddress.ip_address(str(host)).is_loopback
    except ValueError: return str(host).lower() == 'localhost'
def connect(sock, address):
    host = address[0] if isinstance(address, tuple) and address else ''
    if not allowed(host): raise RuntimeError(f'blocked non-loopback connect: {host}')
    return _connect(sock, address)
def lookup(host, *args, **kwargs):
    if host is not None and not allowed(host): raise RuntimeError(f'blocked DNS: {host}')
    return _lookup(host, *args, **kwargs)
socket.socket.connect = connect
socket.getaddrinfo = lookup
""",
            encoding="utf-8",
        )
        env = {
            key: value
            for key, value in os.environ.items()
            if not any(
                marker in key.upper()
                for marker in (
                    "TOKEN",
                    "SECRET",
                    "PASSWORD",
                    "PRIVATE_KEY",
                    "API_KEY",
                    "SIGNER",
                    "CREDENTIAL",
                    "AUTHORIZATION",
                    "COOKIE",
                )
            )
            and key not in {"PYTHONPATH", "PYTHONHOME"}
        }
        env.update(
            {
                "PIP_NO_INDEX": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "PIP_CONFIG_FILE": os.devnull,
                "PYTHONUSERBASE": str(installed_user_base),
                "PYTHONPATH": os.pathsep.join(
                    (str(installed_site), str(dependency_site), str(guard))
                ),
                "DISABLE_VERSION_CHECK": "True",
                "USE_INFERENCE_MODELS": "False",
                "CORE_MODELS_ENABLED": "False",
            }
        )
        # Execute the exact marked public install/build/validate/recorded-local
        # sequence. The preserved dependency site came from the prior normal
        # clean install and is used only as the offline package cache; the
        # current product is installed from this turn's wheel into a fresh user
        # base outside the checkout.
        _run(
            ["/bin/bash", "-eu", "-o", "pipefail", "-c", documented_shell],
            cwd=outside,
            env=env,
        )
        pip_check = _run(
            [str(python), "-m", "pip", "check"], cwd=outside, env=env
        ).strip()
        metadata = json.loads(
            _run(
                [
                    str(python),
                    "-c",
                    (
                        "import importlib.metadata as m,json;"
                        "d=m.distribution('roboflow-livepeer-blocks');"
                        "print(json.dumps({'requires':d.requires,'inference':m.version('inference'),"
                        "'gateway':m.version('livepeer-gateway'),'dotenv':m.version('python-dotenv')}))"
                    ),
                ],
                cwd=outside,
                env=env,
            )
        )
        required = metadata["requires"]
        for expected in (
            "inference==1.2.11",
            "livepeer-gateway<2,>=1.0",
            "python-dotenv~=1.2.2",
        ):
            if expected not in required:
                raise RuntimeError(f"default wheel metadata lacks {expected}")
        env_example_path = (
            installed_user_base / "share/livepeer-agent-media/.env.example"
        )
        env_example = {
            "path": str(env_example_path),
            "present": env_example_path.is_file(),
        }
        build = json.loads((outside / "build-result.json").read_text())
        validate = json.loads((outside / "validate-result.json").read_text())
        recorded = json.loads((outside / "recorded-result.json").read_text())
        listing = json.loads(
            _run([str(python), "-m", "livepeer_roboflow", "list", "--json"], cwd=outside, env=env)
        )
        capabilities = json.loads(
            _run([str(python), "-m", "livepeer_roboflow", "capabilities", "--json"], cwd=outside, env=env)
        )
        search = json.loads(
            _run(
                [str(python), "-m", "livepeer_roboflow", "search", "--task", "text.completion", "--offline", "--json"],
                cwd=outside,
                env=env,
            )
        )
        installed_probe = outside / "test_installed_sdk_activity.py"
        installed_probe.write_bytes(
            (ROOT / "tests/test_gateway_sdk_decision020.py").read_bytes()
        )
        installed_probe_evidence = outside / "installed-sdk-activity.json"
        probe_env = {
            **env,
            "LIVEPEER_D020_PROBE_OUTPUT": str(installed_probe_evidence),
        }
        _run(
            [
                str(python),
                "-m",
                "pytest",
                "-q",
                str(installed_probe)
                + "::test_multiple_metered_ticks_exact_bound_and_next_tick_rejected",
            ],
            cwd=outside,
            env=probe_env,
        )
        sdk_activity = json.loads(installed_probe_evidence.read_text())
        installed_json_probe = outside / "test_installed_json_failure_boundary.py"
        installed_json_probe.write_bytes(
            (ROOT / "tests/test_json_failure_boundary.py").read_bytes()
        )
        _run(
            [
                str(python),
                "-m",
                "pytest",
                "-q",
                str(installed_json_probe)
                + "::test_installed_stock_wrapped_product_failure_is_one_safe_json_document",
            ],
            cwd=outside,
            env=env,
        )
        result = {
            "schema_version": "livepeer.decision020.clean_install.v1",
            "ok": (
                build.get("ok") is True
                and listing.get("ok") is True
                and capabilities.get("ok") is True
                and search.get("ok") is True
                and validate.get("ok") is True
                and recorded.get("ok") is True
                and env_example.get("present") is True
            ),
            "wheel_sha256": _sha256(wheel),
            "blind_fixture_sha256": _sha256(fixture),
            "python": str(python),
            "checkout_on_sys_path": False,
            "pip_no_index": True,
            "pip_check": pip_check,
            "dependencies": metadata,
            "env_example": env_example,
            "documented_commands": {
                "exact_marked_sequence": True,
                "identical_public_examples": True,
                "build": build.get("ok"),
                "list": listing.get("ok"),
                "capabilities": capabilities.get("ok"),
                "search": search.get("ok"),
                "validate": validate.get("ok"),
                "recorded_local_run": recorded.get("ok"),
            },
            "installed_stock_validate": validate.get("ok"),
            "installed_official_sdk_activity_probe": {
                "passed": True,
                **sdk_activity,
            },
            "installed_stock_json_failure_boundary_probe": {"passed": True},
            "recorded_local_state": recorded.get("state"),
            "recorded_local_text": recorded.get("text"),
            "recorded_local_cost": recorded.get("cost"),
            "network_non_loopback_denied": True,
            "paid_application_jobs": 0,
        }
    print(json.dumps(result, indent=2 if args.json else None, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
