#!/usr/bin/env python3
"""Offline, source-bound M4 Roboflow single-block execution gate."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import zipfile
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = ROOT.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
EVIDENCE = ROOT / "gates/gateway-sdk-primary/evidence/m4-validation.json"
READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/readiness-validation.json"
DIAGNOSTIC_READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/diagnostic-readiness.json"
DECISION_016_BINDINGS = ROOT / "gates/gateway-sdk-primary/decision016-bindings.json"
STOCK_SOURCE = WORKSPACE / "livepeer-roboflow/references/roboflow-inference"
FACT_IDS = tuple(f"M4-F{index:03d}" for index in range(1, 11))
SOURCE_FILES = (
    "roboflow_livepeer_blocks/text_completion.py",
    "roboflow_livepeer_blocks/__init__.py",
    "roboflow_livepeer_blocks/authoring.py",
    "livepeer_roboflow/finite_workflow.py",
    "livepeer_roboflow/cli.py",
    "livepeer_roboflow/cli_contract.py",
    "livepeer_roboflow/capabilities/registry.py",
    "livepeer_roboflow/capabilities/adapters.py",
    "livepeer_roboflow/capabilities/text_completion.py",
    "example-workflows/text-completion-single-block.json",
    "example-workflows/index.json",
    "fixtures/m4/text-completion-recorded.json",
    "tests/test_gateway_sdk_m4.py",
    "gates/gateway-sdk-primary/run_m4.py",
    "gates/gateway-sdk-primary/run_m3.py",
    "pyproject.toml",
    "scripts/build_phase3_plugin.py",
    "skills/livepeer-workflow-construction/SKILL.md",
    "skills/livepeer-workflow-construction/references/cli-contract.md",
    "skills/livepeer-workflow-construction/references/authoring-cookbook.md",
    "docs/operations/finite-text-completion-workflow.md",
    "AGENTS.md",
    "CLAUDE.md",
)
SECRET_ENV_MARKERS = (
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


class GateFailure(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_sha256(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        data = path.read_bytes()
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _clean_env() -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not any(marker in key.upper() for marker in SECRET_ENV_MARKERS)
        and key not in {"PYTHONPATH", "PYTHONHOME"}
    }
    environment.update(
        {
            "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_CONFIG_FILE": os.devnull,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "SOURCE_DATE_EPOCH": "315532800",
            "DISABLE_VERSION_CHECK": "True",
            "WORKFLOWS_PLUGINS": "roboflow_livepeer_blocks",
            "WORKFLOWS_PLUGIN_ONLY_CORE": "true",
            "USE_INFERENCE_MODELS": "False",
            "CORE_MODELS_ENABLED": "False",
            "CORE_MODEL_GAZE_ENABLED": "False",
            "COMPOSE_DISABLE_ENV_FILE": "1",
        }
    )
    return environment


def _run(
    command: Sequence[str],
    *,
    cwd: Path,
    environment: Mapping[str, str],
    timeout: int = 360,
) -> dict[str, Any]:
    completed = subprocess.run(
        list(command),
        cwd=cwd,
        env=dict(environment),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    detail = {
        "command": " ".join(command),
        "returncode": completed.returncode,
        "stdout_tail": completed.stdout[-4000:],
        "stderr_tail": completed.stderr[-4000:],
    }
    if completed.returncode != 0:
        raise GateFailure(json.dumps(detail, sort_keys=True))
    return detail


def _builder_python(environment: Mapping[str, str]) -> str:
    candidates = (
        os.environ.get("LIVEPEER_BUILD_PYTHON", ""),
        sys.executable,
        shutil.which("python3.12") or "",
        shutil.which("python3") or "",
    )
    for candidate in dict.fromkeys(item for item in candidates if item):
        completed = subprocess.run(
            [candidate, "-c", "import setuptools.build_meta"],
            cwd=ROOT,
            env=dict(environment),
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if completed.returncode == 0:
            return candidate
    raise GateFailure("no local Python exposes setuptools.build_meta")


def _network_guard(root: Path) -> Path:
    guard = root / "network-guard"
    guard.mkdir()
    (guard / "sitecustomize.py").write_text(
        textwrap.dedent(
            """
            import ipaddress
            import socket

            _real_connect = socket.socket.connect
            _real_getaddrinfo = socket.getaddrinfo

            def _loopback(host):
                if str(host).lower() == "localhost":
                    return True
                try:
                    return ipaddress.ip_address(str(host)).is_loopback
                except ValueError:
                    return False

            def _connect(sock, address):
                host = address[0] if isinstance(address, tuple) and address else ""
                if not _loopback(host):
                    raise RuntimeError(f"M4 gate blocked non-loopback connect: {host}")
                return _real_connect(sock, address)

            def _getaddrinfo(host, *args, **kwargs):
                if host is not None and not _loopback(host):
                    raise RuntimeError(f"M4 gate blocked DNS/non-loopback lookup: {host}")
                return _real_getaddrinfo(host, *args, **kwargs)

            socket.socket.connect = _connect
            socket.getaddrinfo = _getaddrinfo
            """
        ).lstrip(),
        encoding="utf-8",
    )
    return guard


def _wheel_payload(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as archive:
        return {
            name: hashlib.sha256(archive.read(name)).hexdigest()
            for name in sorted(archive.namelist())
            if ".dist-info/" not in name and not name.endswith("/")
        }


def _build_artifacts(temp: Path, environment: Mapping[str, str]) -> dict[str, Any]:
    builder = _builder_python(environment)
    sdist_dir = temp / "sdist"
    source_wheel_dir = temp / "source-wheel"
    sdist_wheel_dir = temp / "sdist-wheel"
    plugin_dir = temp / "plugin"
    for path in (sdist_dir, source_wheel_dir, sdist_wheel_dir, plugin_dir):
        path.mkdir()

    sdist = _run(
        [
            builder,
            "-c",
            (
                "import setuptools.build_meta as backend,sys;"
                "print(backend.build_sdist(sys.argv[1]))"
            ),
            str(sdist_dir),
        ],
        cwd=ROOT,
        environment=environment,
    )
    archives = sorted(sdist_dir.glob("*.tar.gz"))
    if len(archives) != 1:
        raise GateFailure("offline source build did not produce exactly one sdist")
    source_archive = archives[0]
    extracted = temp / "sdist-extracted"
    extracted.mkdir()
    with tarfile.open(source_archive, "r:gz") as archive:
        archive.extractall(extracted, filter="data")
    roots = [path for path in extracted.iterdir() if path.is_dir()]
    if len(roots) != 1:
        raise GateFailure("sdist did not contain exactly one source root")

    wheel_command = lambda destination, source: [
        builder,
        "-m",
        "pip",
        "wheel",
        "--no-index",
        "--no-cache-dir",
        "--no-deps",
        "--no-build-isolation",
        "--wheel-dir",
        str(destination),
        str(source),
    ]
    source_wheel = _run(
        wheel_command(source_wheel_dir, ROOT),
        cwd=temp,
        environment=environment,
    )
    sdist_wheel = _run(
        wheel_command(sdist_wheel_dir, roots[0]),
        cwd=temp,
        environment=environment,
    )
    [source_wheel_path] = sorted(source_wheel_dir.glob("*.whl"))
    [sdist_wheel_path] = sorted(sdist_wheel_dir.glob("*.whl"))
    if _wheel_payload(source_wheel_path) != _wheel_payload(sdist_wheel_path):
        raise GateFailure("source and sdist wheel payloads differ")

    from scripts.build_phase3_plugin import (
        assemble_plugin_bundle,
        extract_plugin_bundle,
        validate_packaged_skill_sources,
    )

    validate_packaged_skill_sources(ROOT / "plugins/livepeer-agent-media")
    bundle = assemble_plugin_bundle(
        plugin=ROOT / "plugins/livepeer-agent-media",
        wheel=source_wheel_path,
        output_dir=plugin_dir,
    )
    unpacked = extract_plugin_bundle(bundle.archive, temp / "plugin-extracted")
    if _sha256(unpacked.wheel) != _sha256(source_wheel_path):
        raise GateFailure("plugin does not embed the freshly built wheel")
    return {
        "builder_python": builder,
        "sdist": {"path": source_archive.name, "sha256": _sha256(source_archive)},
        "source_wheel": {
            "path": source_wheel_path.name,
            "sha256": _sha256(source_wheel_path),
        },
        "sdist_wheel": {
            "path": sdist_wheel_path.name,
            "sha256": _sha256(sdist_wheel_path),
        },
        "payload_file_count": len(_wheel_payload(source_wheel_path)),
        "plugin": {"path": bundle.archive.name, "sha256": _sha256(bundle.archive)},
        "commands": [sdist, source_wheel, sdist_wheel],
        "wheel_path": str(source_wheel_path),
    }


def _installed_stock_proof(
    temp: Path,
    environment: Mapping[str, str],
    *,
    kit_wheel: Path,
) -> dict[str, Any]:
    if not (STOCK_SOURCE / "pyproject.toml").is_file():
        raise GateFailure(f"stock Roboflow source snapshot is missing: {STOCK_SOURCE}")
    stock_copy = temp / "stock-source"
    shutil.copytree(
        STOCK_SOURCE,
        stock_copy,
        ignore=shutil.ignore_patterns(".git", "build", "dist", "__pycache__", "*.pyc"),
    )
    stock_wheels = temp / "stock-wheel"
    stock_wheels.mkdir()
    builder = _builder_python(environment)
    stock_build = _run(
        [
            builder,
            "-m",
            "pip",
            "wheel",
            "--no-index",
            "--no-cache-dir",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(stock_wheels),
            str(stock_copy),
        ],
        cwd=temp,
        environment=environment,
    )
    [stock_wheel] = sorted(stock_wheels.glob("*.whl"))
    target = temp / "installed-site"
    install = _run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-compile",
            "--no-deps",
            "--target",
            str(target),
            str(stock_wheel),
            str(kit_wheel),
        ],
        cwd=temp,
        environment=environment,
    )
    script = temp / "installed-proof.py"
    script.write_text(_INSTALLED_PROOF_SCRIPT, encoding="utf-8")
    installed_env = dict(environment)
    installed_env["PYTHONPATH"] = str(target)
    proof = _run(
        [sys.executable, str(script), str(target), str(temp / "installed-run")],
        cwd=temp,
        environment=installed_env,
        timeout=180,
    )
    marker = next(
        (
            line[len("M4_RESULT=") :]
            for line in proof["stdout_tail"].splitlines()
            if line.startswith("M4_RESULT=")
        ),
        "",
    )
    if not marker:
        raise GateFailure("installed proof emitted no M4_RESULT")
    result = json.loads(marker)
    if result.get("operation_count") != 1 or result.get("state") != "completed":
        raise GateFailure("installed proof did not complete exactly one operation")
    return {
        **result,
        "stock_wheel_sha256": _sha256(stock_wheel),
        "stock_provenance": {
            "distribution": "inference",
            "version": result.get("inference_version"),
            "source_snapshot": STOCK_SOURCE.relative_to(WORKSPACE).as_posix(),
            "source_snapshot_sha256": _tree_sha256(stock_copy),
            "source_pyproject_sha256": _sha256(STOCK_SOURCE / "pyproject.toml"),
            "build_input": "temporary copy excluding .git/build/dist/cache files",
            "installed_module_outside_checkout": True,
            "reference_checkout_on_pythonpath": False,
        },
        "kit_wheel_sha256": _sha256(kit_wheel),
        "commands": [stock_build, install, proof],
    }


_INSTALLED_PROOF_SCRIPT = r'''
import contextlib
import copy
import hashlib
import io
import json
import socket
import sys
from pathlib import Path
from typing import get_args

target = Path(sys.argv[1]).resolve()
run_dir = Path(sys.argv[2]).resolve()

def blocked_connect(_sock, address):
    host = address[0] if isinstance(address, tuple) and address else ""
    raise RuntimeError(f"installed M4 proof forbids every socket connect: {host}")

def blocked_lookup(host, *_args, **_kwargs):
    raise RuntimeError(f"installed M4 proof forbids every DNS lookup: {host}")

socket.socket.connect = blocked_connect
socket.getaddrinfo = blocked_lookup

import inference
import roboflow_livepeer_blocks
from inference.core.version import __version__ as inference_version
from livepeer_roboflow import cli
from roboflow_livepeer_blocks import load_blocks

inference_path = Path(inference.__file__).resolve()
plugin_path = Path(roboflow_livepeer_blocks.__file__).resolve()
if target not in inference_path.parents or target not in plugin_path.parents:
    raise RuntimeError("modules were not imported from the temporary installation")
if any("/repos/livepeer/" in str(Path(item).resolve()) for item in sys.path if item):
    raise RuntimeError("a repository checkout is present on installed-proof sys.path")

owners = []
for block in load_blocks():
    annotation = block.get_manifest().model_fields["type"].annotation
    owners.extend(
        block.__name__
        for value in get_args(annotation)
        if value == "livepeer_text_completion@v1"
    )
if owners != ["LivepeerTextCompletionV1"]:
    raise RuntimeError(f"unexpected discriminator owners: {owners}")

golden = target / "share/livepeer-agent-media/example-workflows/text-completion-single-block.json"

# Compile a real stock self-cycle while replacing the adapter factory with a
# counter. The graph must fail before the factory is called or a run directory
# is created.
cycle = copy.deepcopy(json.loads(golden.read_text(encoding="utf-8")))
cycle["steps"][0]["prompt"] = "$steps.completion.text"
cycle_path = run_dir.parent / "cycle.json"
cycle_path.write_text(json.dumps(cycle), encoding="utf-8")
adapter_constructions = 0
real_recorded_factory = cli.create_recorded_local_text_completion_adapter
def forbidden_adapter_factory():
    global adapter_constructions
    adapter_constructions += 1
    raise RuntimeError("adapter construction must follow graph compilation")
cli.create_recorded_local_text_completion_adapter = forbidden_adapter_factory
cycle_stdout = io.StringIO()
with contextlib.redirect_stdout(cycle_stdout):
    cycle_rc = cli.main([
        "run", "--workflow", str(cycle_path), "--recorded-local",
        "--input", 'prompt="Reply with OK."', "--input", 'provider="runner"',
        "--provider", "runner", "--max-cost-usd", "0",
        "--session-dir", str(run_dir.parent / "cycle-run"), "--json",
    ])
cli.create_recorded_local_text_completion_adapter = real_recorded_factory
cycle_payload = json.loads(cycle_stdout.getvalue())
if cycle_rc == 0 or adapter_constructions != 0:
    raise RuntimeError("stock cycle validation did not precede adapter construction")
if "cycle" not in str(cycle_payload.get("error", "")).lower():
    raise RuntimeError("stock cycle failure did not use a stable cycle summary")
if cycle_payload.get("error_code") != "workflow_cycle_detected":
    raise RuntimeError("stock cycle failure did not expose the stable typed code")
if "Details provided in inner error" in json.dumps(cycle_payload):
    raise RuntimeError("stock cycle failure leaked a parser inner-error summary")
if (run_dir.parent / "cycle-run").exists():
    raise RuntimeError("cycle failure created persisted run state")

# Execute the documented public CLI path. No adapter or engine is injected.
stdout = io.StringIO()
with contextlib.redirect_stdout(stdout):
    rc = cli.main([
        "run", "--workflow", str(golden), "--recorded-local",
        "--input", 'prompt="Reply with OK."', "--input", 'provider="runner"',
        "--provider", "runner", "--max-cost-usd", "0",
        "--session-dir", str(run_dir), "--json",
    ])
payload = json.loads(stdout.getvalue())
if rc != 0 or payload.get("schema_version") != "livepeer.cli.v1":
    raise RuntimeError("documented public recorded-local CLI command failed")
persisted = json.loads((run_dir / "workflow-result.json").read_text(encoding="utf-8"))
metadata = json.loads((run_dir / "run-metadata.json").read_text(encoding="utf-8"))
status = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
if persisted[0]["text"] != "OK" or metadata["operation_count"] != 1:
    raise RuntimeError("recorded installed workflow did not delegate exactly once")
if metadata["recorded"] is not True or metadata["t2_eligible"] is not False:
    raise RuntimeError("installed proof evidence class is not truthful T1")
if metadata["execution_mode"] != "recorded_local":
    raise RuntimeError("installed proof did not identify recorded-local execution")
if status["provider_metadata"]["provider_fallback"] is not False:
    raise RuntimeError("installed proof did not preserve no-fallback metadata")
for path in run_dir.rglob("*"):
    if path.is_file():
        text = path.read_text(encoding="utf-8")
        if "LIVEPEER_GATEWAY_TOKEN" in text or "Bearer " in text or "Reply with OK." in text:
            raise RuntimeError(f"unsafe value persisted in {path.name}")

manifest = run_dir / "artifacts/manifest.json"
print("M4_RESULT=" + json.dumps({
    "state": payload["state"],
    "operation_count": metadata["operation_count"],
    "provider": payload["provider"],
    "testing_tier": metadata["testing_tier"],
    "t2_eligible": metadata["t2_eligible"],
    "provider_fallback": metadata["provider_fallback"],
    "inference_version": inference_version,
    "inference_module": str(inference_path),
    "plugin_module": str(plugin_path),
    "checkout_on_sys_path": False,
    "pythonpath_is_installed_target_only": True,
    "registered_block_count": len(load_blocks()),
    "text_discriminator_owner": owners[0],
    "workflow_sha256": payload["workflow_sha256"],
    "inputs_sha256": payload["inputs_sha256"],
    "result_sha256": payload["result_sha256"],
    "artifact_manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
    "event_count": payload["events"]["count"],
    "search_doc_count": payload["search"]["doc_count"],
    "public_cli_recorded_local": True,
    "stock_cycle_before_adapter": True,
    "secret_scan": "passed",
    "network_connects": 0,
}, sort_keys=True))
'''


def _validate_evidence() -> dict[str, Any]:
    document = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    if document.get("schema_version") != "livepeer.gateway_sdk_primary.m4_evidence.v1":
        raise GateFailure("M4 evidence schema is invalid")
    if document.get("status") != "satisfied":
        raise GateFailure("M4 evidence is not satisfied")
    facts = document.get("facts") or []
    if tuple(item.get("id") for item in facts) != FACT_IDS:
        raise GateFailure("M4 evidence fact IDs are incomplete or out of order")
    expected = document.get("source_sha256") or {}
    if set(expected) != set(SOURCE_FILES):
        raise GateFailure("M4 evidence source file set differs from the gate")
    actual = {relative: _sha256(ROOT / relative) for relative in SOURCE_FILES}
    if expected != actual and not _readiness_source_binding_accepts(actual):
        stale = sorted(key for key in actual if expected.get(key) != actual[key])
        raise GateFailure("M4 evidence source hashes are stale: " + ", ".join(stale))
    golden = ROOT / "example-workflows/text-completion-single-block.json"
    if document.get("golden_sha256") != _sha256(golden):
        raise GateFailure("M4 golden evidence hash is stale")
    activity = document.get("external_activity") or {}
    if not activity or any(value != 0 for value in activity.values() if isinstance(value, int)):
        raise GateFailure("M4 external activity attestation is missing or non-zero")
    # The immutable M4 document truthfully records that M5 was absent when M4
    # was captured. Current M5 product state is governed by Decision 019 and is
    # not inferred from or rewritten into that historical evidence.
    return document


def _load_readiness() -> Mapping[str, Any]:
    try:
        document = json.loads(READINESS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateFailure("M5 readiness binding is unavailable") from exc
    if (
        document.get("schema_version")
        != "livepeer.gateway_sdk_primary.m5_readiness.v1"
        or document.get("paid_application_jobs") != 0
        or document.get("historical_evidence_sha256", {}).get("m4")
        != _sha256(EVIDENCE)
    ):
        raise GateFailure("M5 readiness does not preserve the historical M4 binding")
    return document


def _readiness_source_binding_accepts(actual: Mapping[str, str]) -> bool:
    try:
        readiness = _load_readiness()
        diagnostic = json.loads(DIAGNOSTIC_READINESS.read_text(encoding="utf-8"))
        decision_016 = json.loads(DECISION_016_BINDINGS.read_text(encoding="utf-8"))
    except (GateFailure, OSError, json.JSONDecodeError):
        return False
    canonical = json.dumps(
        actual, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    expected = (
        diagnostic.get("refreshed_bindings_sha256", {}).get("m4_source_manifest")
        or readiness.get("refreshed_bindings_sha256", {}).get("m4_source_manifest")
    )
    actual_hash = hashlib.sha256(canonical).hexdigest()
    return (
        diagnostic.get("paid_application_jobs") == 0 and expected == actual_hash
    ) or (
        decision_016.get("schema_version")
        == "livepeer.gateway_sdk_primary.decision_016_bindings.v1"
        and decision_016.get("network_performed") is False
        and decision_016.get("paid_application_jobs") == 0
        and decision_016.get("refreshed_bindings_sha256", {}).get(
            "m4_source_manifest"
        )
        == actual_hash
    )


def _static_contract() -> dict[str, Any]:
    from livepeer_roboflow.finite_workflow import M4_ADMITTED_BLOCK_TYPES
    from roboflow_livepeer_blocks import load_blocks
    from typing import get_args

    owners = []
    all_types = []
    for block in load_blocks():
        annotation = block.get_manifest().model_fields["type"].annotation
        for value in get_args(annotation):
            if isinstance(value, str):
                all_types.append(value)
                if value == "livepeer_text_completion@v1":
                    owners.append(block.__name__)
    if owners != ["LivepeerTextCompletionV1"]:
        raise GateFailure(f"M4 discriminator ownership failed: {owners}")
    if M4_ADMITTED_BLOCK_TYPES != frozenset({"livepeer_text_completion@v1"}):
        raise GateFailure("M4 admitted execution set is not exactly one block")
    if any("image_generation" in value for value in all_types):
        raise GateFailure("Gateway SDK composed-media discriminator entered before M6")
    source_owners: dict[str, list[str]] = {}
    for path in sorted((ROOT / "roboflow_livepeer_blocks").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.AnnAssign):
                continue
            if not isinstance(node.target, ast.Name) or node.target.id != "type":
                continue
            for literal in ast.walk(node.annotation):
                if isinstance(literal, ast.Constant) and isinstance(literal.value, str):
                    if "@v" in literal.value:
                        source_owners.setdefault(literal.value, []).append(
                            f"{path.name}:{node.lineno}"
                        )
    duplicates = {key: value for key, value in source_owners.items() if len(value) != 1}
    if duplicates:
        raise GateFailure(f"deterministic source discriminator duplicates: {duplicates}")
    text_source_owners = source_owners.get("livepeer_text_completion@v1") or []
    if len(text_source_owners) != 1 or not text_source_owners[0].startswith(
        "text_completion.py:"
    ):
        raise GateFailure("deterministic source discriminator owner is not exact")
    return {
        "registered_block_count": len(load_blocks()),
        "discriminator": "livepeer_text_completion@v1",
        "owner": owners[0],
        "m4_admitted_block_types": sorted(M4_ADMITTED_BLOCK_TYPES),
        "m5_status": "offline_readiness_zero_job",
        "source_discriminator_owners": source_owners,
    }


def run_gate() -> dict[str, Any]:
    environment = _clean_env()
    clean_shell_environment = all(
        name not in os.environ for name in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")
    )
    evidence = _validate_evidence()
    static = _static_contract()
    with tempfile.TemporaryDirectory(prefix="livepeer-gateway-m4-") as raw:
        temp = Path(raw)
        guard = _network_guard(temp)
        test_env = dict(environment)
        test_env["PYTHONPATH"] = os.pathsep.join((str(guard), str(ROOT)))
        historical_gates = {
            "M0-import": _run(
                [sys.executable, "scripts/import_gateway_sdk_canary_evidence.py", "--check", "--json"],
                cwd=ROOT,
                environment=test_env,
            ),
            "M0-tests": _run(
                [sys.executable, "-m", "pytest", "-q", "tests/test_gateway_sdk_m0.py"],
                cwd=ROOT,
                environment=test_env,
            ),
            "M1": _run(
                [sys.executable, "gates/gateway-sdk-primary/run_m1.py", "--json"],
                cwd=ROOT,
                environment=test_env,
                timeout=600,
            ),
            "M2": _run(
                [sys.executable, "gates/gateway-sdk-primary/run_m2.py", "--json"],
                cwd=ROOT,
                environment=test_env,
                timeout=600,
            ),
            "M3": _run(
                [sys.executable, "gates/gateway-sdk-primary/run_m3.py", "--json"],
                cwd=ROOT,
                environment=test_env,
                timeout=900,
            ),
        }
        regressions = _run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/test_gateway_sdk_m0.py",
                "tests/test_gateway_sdk_m1.py",
                "tests/test_gateway_sdk_m2.py",
                "tests/test_gateway_sdk_m3.py",
                "tests/test_gateway_sdk_m4.py",
            ],
            cwd=ROOT,
            environment=test_env,
            timeout=300,
        )
        canonical = _run(
            [sys.executable, "-m", "pytest", "-q", "tests", "workflow-packs"],
            cwd=ROOT,
            environment=test_env,
            timeout=600,
        )
        canonical_checks = [
            _run(
                [
                    sys.executable,
                    "-m",
                    "compileall",
                    "-q",
                    "livepeer_roboflow",
                    "roboflow_livepeer_blocks",
                    "scripts",
                    "tests",
                ],
                cwd=ROOT,
                environment=environment,
            ),
            _run(
                ["bash", "-n", "docker/entrypoint.sh"],
                cwd=ROOT,
                environment=environment,
            ),
            _run(
                [
                    "docker",
                    "compose",
                    "--env-file",
                    os.devnull,
                    "config",
                    "--quiet",
                ],
                cwd=ROOT,
                environment=environment,
            ),
        ]
        artifacts = _build_artifacts(temp, environment)
        wheel_path = Path(artifacts.pop("wheel_path"))
        installed = _installed_stock_proof(
            temp,
            environment,
            kit_wheel=wheel_path,
        )
        readiness = _load_readiness()
        try:
            diagnostic_readiness = json.loads(
                DIAGNOSTIC_READINESS.read_text(encoding="utf-8")
            )
            decision_016_bindings = json.loads(
                DECISION_016_BINDINGS.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise GateFailure("M5 diagnostic artifact binding is unavailable") from exc
        expected_artifacts = {
            **dict(readiness.get("offline_artifacts_sha256") or {}),
            **dict(diagnostic_readiness.get("current_artifacts_sha256") or {}),
            **dict(decision_016_bindings.get("current_artifacts_sha256") or {}),
        }
        # The gzip wrapper timestamp makes the raw sdist archive non-canonical;
        # bind its rebuilt wheel instead, after payload parity is proven above.
        for name in ("source_wheel", "sdist_wheel", "plugin"):
            if expected_artifacts.get(name) != artifacts[name]["sha256"]:
                raise GateFailure(f"M5 readiness {name} hash is stale")
        expected_installed = {
            **dict(readiness.get("installed_stock_t1") or {}),
            **dict(decision_016_bindings.get("installed_stock_t1") or {}),
        }
        for name in (
            "inference_version",
            "operation_count",
            "workflow_sha256",
            "inputs_sha256",
            "result_sha256",
            "stock_wheel_sha256",
            "stock_provenance",
        ):
            if expected_installed.get(name) != installed.get(name):
                raise GateFailure(f"M5 readiness installed {name} is stale")
    return {
        "schema_version": "livepeer.gateway_sdk_primary.m4_gate.v1",
        "status": "passed",
        "milestone": "M4",
        "clean_shell_environment": clean_shell_environment,
        "pip_no_index": environment.get("PIP_NO_INDEX") == "1",
        "egress_policy": "non-loopback connections and DNS blocked during test suites",
        "facts": [item["id"] for item in evidence["facts"]],
        "static_contract": static,
        "historical_gates": historical_gates,
        "regressions": regressions,
        "canonical_suite": canonical,
        "canonical_checks": canonical_checks,
        "offline_artifacts": artifacts,
        "installed_stock_t1": installed,
        "baseline_failures": [],
        "external_activity": evidence["external_activity"],
        "m5_status": "offline_readiness_zero_job",
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run_gate()
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print("Gateway SDK Primary M4: PASSED")
        return 0
    except Exception as exc:
        result = {
            "schema_version": "livepeer.gateway_sdk_primary.m4_gate.v1",
            "status": "failed",
            "milestone": "M4",
            "error": f"{type(exc).__name__}: {exc}",
        }
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(f"Gateway SDK Primary M4: FAILED: {result['error']}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
