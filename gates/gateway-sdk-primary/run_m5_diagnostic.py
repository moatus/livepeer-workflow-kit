#!/usr/bin/env python3
"""Network-incapable validator for the M5 discovery diagnostic correction."""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_DIR = ROOT / "gates/gateway-sdk-primary/evidence/m5"
EVIDENCE = EVIDENCE_DIR / "diagnostic-readiness.json"
DECISION_016_BINDINGS = ROOT / "gates/gateway-sdk-primary/decision016-bindings.json"
IMMUTABLE = {
    "preflight-manifest.json": "d21d67ce7c2fa9761872cb99d6390314523a62b09318bdcc7464f3c010d28bbc",
    "preflight-blocked.json": "f81ca55f6cde3ea951495c0069c9e35213d34eee658c6c7bd678f3970fa40a88",
    "readiness-validation.json": "33abd9ce42600f75f166d19d98aab088f9ec8cb2715010903ec9ceedbc9d5b9d",
    "readiness-documentation-fixes.json": "fe45bdbff28e7f6aa26a0a834b61acd8c8c2ce8dfde295763fcb24a9a848b8d4",
    "discovery-only-blocked.json": "81670c4ae9d7cece98eac363c9cecf257bedf89cb018396eaf274dfe682358c6",
}
FACT_IDS = tuple(f"SDK-M5DP-F{index:03d}" for index in range(1, 15))
FORBIDDEN = re.compile(
    r"(?i)(?:https?://|wss?://|bearer\s+|-----BEGIN|"
    r"(?:sk|pk|pymth)[_-](?:live|test)?[_-]?[A-Za-z0-9]{8,})"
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
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load(path: Path) -> Mapping[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateFailure(f"invalid JSON: {path.relative_to(ROOT)}") from exc
    if not isinstance(value, Mapping):
        raise GateFailure(f"JSON object required: {path.relative_to(ROOT)}")
    return value


def _run(
    command: Sequence[str], environment: Mapping[str, str], timeout: int
) -> Mapping[str, Any]:
    completed = subprocess.run(
        list(command),
        cwd=ROOT,
        env=dict(environment),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise GateFailure(
            json.dumps(
                {
                    "command": " ".join(command),
                    "returncode": completed.returncode,
                    "stdout_tail": completed.stdout[-2000:],
                    "stderr_tail": completed.stderr[-2000:],
                },
                sort_keys=True,
            )
        )
    return {
        "command": " ".join(command),
        "returncode": completed.returncode,
        "stdout_tail": completed.stdout[-2000:],
        "stderr_tail": completed.stderr[-2000:],
    }


def _clean_env(guard: Path) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not any(marker in key.upper() for marker in SECRET_ENV_MARKERS)
        and key not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}
    }
    environment.update(
        {
            "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PIP_CONFIG_FILE": os.devnull,
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONHASHSEED": "0",
            "SOURCE_DATE_EPOCH": "315532800",
            "COMPOSE_DISABLE_ENV_FILE": "1",
            "PYTHONPATH": os.pathsep.join((str(guard), str(ROOT))),
        }
    )
    return environment


def _verify_plugin_embeds_wheel(plugin: Path, wheel: Path) -> None:
    with zipfile.ZipFile(plugin) as archive:
        names = [name for name in archive.namelist() if name.endswith(".whl")]
        if len(names) != 1:
            raise GateFailure("plugin wheel count")
        embedded = archive.read(names[0])
    if hashlib.sha256(embedded).hexdigest() != _sha256(wheel):
        raise GateFailure("plugin embedded wheel")


def validate() -> Mapping[str, Any]:
    evidence = _load(EVIDENCE)
    decision_016 = _load(DECISION_016_BINDINGS)
    if (
        decision_016.get("schema_version")
        != "livepeer.gateway_sdk_primary.decision_016_bindings.v1"
        or decision_016.get("network_performed") is not False
        or decision_016.get("paid_application_jobs") != 0
    ):
        raise GateFailure("Decision 016 binding supplement")
    decision_016_sources = decision_016.get("source_sha256") or {}
    for relative, expected in decision_016_sources.items():
        path = (ROOT / str(relative)).resolve()
        if not path.is_file() or _sha256(path) != expected:
            raise GateFailure(f"Decision 016 source binding: {relative}")
    if evidence.get("schema_version") != "livepeer.gateway_sdk_primary.m5_diagnostic_readiness.v1":
        raise GateFailure("diagnostic evidence schema")
    if evidence.get("fact_ids") != list(FACT_IDS):
        raise GateFailure("diagnostic fact IDs")
    if (
        evidence.get("paid_application_jobs") != 0
        or evidence.get("authorization_suspended") is not True
        or evidence.get("network_performed") is not False
        or evidence.get("live_retry_performed") is not False
        or evidence.get("user_ceiling_requestable") is not False
    ):
        raise GateFailure("diagnostic zero-live boundary")
    if evidence.get("recovered_stdout_sha256") != (
        "7ff23a0f99a52804f779679ca3796066ba56a300d2c70ba38af67b0d35313f4a"
    ):
        raise GateFailure("recovered stdout binding")
    for name, expected in IMMUTABLE.items():
        if _sha256(EVIDENCE_DIR / name) != expected:
            raise GateFailure(f"immutable evidence changed: {name}")
    for relative, expected in {
        **dict(evidence.get("current_source_sha256") or {}),
        **dict(evidence.get("added_source_sha256") or {}),
    }.items():
        path = (ROOT / str(relative)).resolve()
        if not path.is_file() or (
            _sha256(path) != expected
            and decision_016_sources.get(relative) != _sha256(path)
        ):
            raise GateFailure(f"diagnostic source binding: {relative}")
    artifacts = evidence.get("current_artifacts_sha256") or {}
    artifact_paths = {
        "sdist": ROOT / "dist/roboflow_livepeer_blocks-0.1.0.tar.gz",
        "source_wheel": ROOT / "dist/roboflow_livepeer_blocks-0.1.0-py3-none-any.whl",
        "plugin": ROOT / "dist/phase3-plugin/livepeer-agent-media-plugin-0.3.0.zip",
    }
    for name, path in artifact_paths.items():
        if (
            artifacts.get(name) != _sha256(path)
            and (decision_016.get("current_artifacts_sha256") or {}).get(name)
            != _sha256(path)
        ):
            raise GateFailure(f"diagnostic artifact binding: {name}")
    _verify_plugin_embeds_wheel(artifact_paths["plugin"], artifact_paths["source_wheel"])
    for path in sorted(EVIDENCE_DIR.glob("*.json")):
        raw = path.read_text(encoding="utf-8")
        if FORBIDDEN.search(raw):
            raise GateFailure(f"secret scan: {path.relative_to(ROOT)}")

    spec = importlib.util.spec_from_file_location(
        "gateway_sdk_m5_diagnostic_guard",
        ROOT / "gates/gateway-sdk-primary/run_m4.py",
    )
    if spec is None or spec.loader is None:
        raise GateFailure("M4 network guard unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with tempfile.TemporaryDirectory(prefix="livepeer-m5-diagnostic-") as raw:
        guard = module._network_guard(Path(raw))
        environment = _clean_env(guard)
        tests = _run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/test_gateway_sdk_m5_diagnostic.py",
                "tests/test_gateway_sdk_m5_readiness.py",
            ],
            environment,
            300,
        )
    return {
        "schema_version": "livepeer.gateway_sdk_primary.m5_diagnostic_gate.v1",
        "milestone": "M5",
        "status": "diagnostic_ready_authorization_suspended",
        "ok": True,
        "network_performed": False,
        "paid_application_jobs": 0,
        "authorization_suspended": True,
        "live_retry_performed": False,
        "user_ceiling_requestable": False,
        "tests": tests,
        "facts": list(FACT_IDS),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        payload = validate()
    except Exception as exc:
        payload = {
            "schema_version": "livepeer.gateway_sdk_primary.m5_diagnostic_gate.v1",
            "milestone": "M5",
            "status": "blocked_diagnostic_readiness",
            "ok": False,
            "network_performed": False,
            "paid_application_jobs": 0,
            "authorization_suspended": True,
            "error": f"{type(exc).__name__}: {exc}",
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1
    print(
        json.dumps(payload, indent=2, sort_keys=True)
        if args.json
        else "Gateway SDK M5 diagnostic readiness: PASSED (zero live jobs)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
