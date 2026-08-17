#!/usr/bin/env python3
"""Network-incapable offline validator for M5 zero-job readiness.

There is deliberately no execution mode, SDK import, credential loader, route
producer, application call, or payment primitive in this gate. Subprocesses are
fixed to cumulative offline gates/tests and run under the M4 egress guard.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence


ROOT = Path(__file__).resolve().parents[2]
READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/readiness-validation.json"
READINESS_SUPPLEMENT = (
    ROOT / "gates/gateway-sdk-primary/evidence/m5/readiness-documentation-fixes.json"
)
DIAGNOSTIC_READINESS = (
    ROOT / "gates/gateway-sdk-primary/evidence/m5/diagnostic-readiness.json"
)
DECISION_016_BINDINGS = ROOT / "gates/gateway-sdk-primary/decision016-bindings.json"
HISTORICAL_PREFLIGHT = ROOT / "gates/gateway-sdk-primary/evidence/m5/preflight-manifest.json"
HISTORICAL_BLOCKED = ROOT / "gates/gateway-sdk-primary/evidence/m5/preflight-blocked.json"
FACT_IDS = tuple(f"SDK-M5R-F{index:03d}" for index in range(1, 11))
SUPPLEMENTAL_SOURCE_PATHS = frozenset(
    {
        "../proposal/livepeer-agent-media-gateway-sdk-integration-spec.md",
        "gates/gateway-sdk-primary/run_m5_readiness.py",
    }
)
NON_BINDING_ORIENTATION_PATHS = frozenset(
    {"../AGENTS.md", "../CLAUDE.md", "AGENTS.md", "CLAUDE.md"}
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
FORBIDDEN_VALUE = re.compile(
    r"(?i)(?:https?://|wss?://|bearer\s+|-----BEGIN|"
    r"(?:sk|pk|pymth)[_-](?:live|test)?[_-]?[A-Za-z0-9]{8,})"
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


def _run(command: Sequence[str], environment: Mapping[str, str], timeout: int) -> Mapping[str, Any]:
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
                    "stdout_tail": completed.stdout[-3000:],
                    "stderr_tail": completed.stderr[-3000:],
                },
                sort_keys=True,
            )
        )
    return {
        "command": " ".join(command),
        "returncode": completed.returncode,
        "stdout_tail": completed.stdout[-3000:],
        "stderr_tail": completed.stderr[-3000:],
        "_stdout_full": completed.stdout,
    }


def _json_from_output(result: Mapping[str, Any]) -> Mapping[str, Any]:
    try:
        value = json.loads(str(result["_stdout_full"]))
    except json.JSONDecodeError as exc:
        raise GateFailure(f"gate output was not JSON: {result['command']}") from exc
    if not isinstance(value, Mapping):
        raise GateFailure(f"gate output was not an object: {result['command']}")
    return value


def _secret_scan() -> None:
    for path in sorted((READINESS.parent).glob("*.json")):
        raw = path.read_text(encoding="utf-8")
        if FORBIDDEN_VALUE.search(raw):
            raise GateFailure(f"secret/raw URL scan failed: {path.relative_to(ROOT)}")


def validate() -> Mapping[str, Any]:
    readiness = _load(READINESS)
    supplement = _load(READINESS_SUPPLEMENT)
    diagnostic = _load(DIAGNOSTIC_READINESS)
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
    if readiness.get("schema_version") != "livepeer.gateway_sdk_primary.m5_readiness.v1":
        raise GateFailure("readiness schema")
    if (
        supplement.get("schema_version")
        != "livepeer.gateway_sdk_primary.m5_readiness_documentation_fixes.v1"
        or supplement.get("base_readiness_sha256") != _sha256(READINESS)
        or supplement.get("historical_evidence_immutable") is not True
        or supplement.get("network_performed") is not False
        or supplement.get("paid_application_jobs") != 0
    ):
        raise GateFailure("readiness documentation supplement")
    supplemental_sources = supplement.get("current_source_sha256") or {}
    superseded_sources = supplement.get("superseded_source_sha256") or {}
    if (
        set(supplemental_sources) != SUPPLEMENTAL_SOURCE_PATHS
        or set(superseded_sources) != SUPPLEMENTAL_SOURCE_PATHS
    ):
        raise GateFailure("readiness documentation supplement scope")
    if (
        diagnostic.get("schema_version")
        != "livepeer.gateway_sdk_primary.m5_diagnostic_readiness.v1"
        or diagnostic.get("base_readiness_sha256") != _sha256(READINESS)
        or diagnostic.get("documentation_supplement_sha256")
        != _sha256(READINESS_SUPPLEMENT)
        or diagnostic.get("paid_application_jobs") != 0
        or diagnostic.get("authorization_suspended") is not True
        or diagnostic.get("network_performed") is not False
        or diagnostic.get("live_retry_performed") is not False
    ):
        raise GateFailure("diagnostic readiness supplement")
    diagnostic_current = diagnostic.get("current_source_sha256") or {}
    diagnostic_superseded = diagnostic.get("superseded_source_sha256") or {}
    if set(diagnostic_current) != set(diagnostic_superseded):
        raise GateFailure("diagnostic readiness source scope")
    if tuple(item.get("id") for item in readiness.get("facts", [])) != FACT_IDS:
        raise GateFailure("readiness fact IDs")
    if readiness.get("paid_application_jobs") != 0:
        raise GateFailure("paid_application_jobs must remain zero")
    if readiness.get("authorization_suspended") is not True:
        raise GateFailure("authorization must remain suspended")
    if readiness.get("user_supplied_native_ceiling_status") != "required_not_supplied":
        raise GateFailure("native ceiling must remain an explicit user input")
    historical = readiness.get("historical_evidence_sha256") or {}
    if historical.get("preflight_manifest") != _sha256(HISTORICAL_PREFLIGHT):
        raise GateFailure("historical preflight hash")
    if historical.get("preflight_blocked") != _sha256(HISTORICAL_BLOCKED):
        raise GateFailure("historical blocked hash")
    for relative, expected in (readiness.get("current_source_sha256") or {}).items():
        path = (ROOT / str(relative)).resolve()
        if not path.is_file():
            raise GateFailure(f"current source hash: {relative}")
        if relative in NON_BINDING_ORIENTATION_PATHS:
            continue
        actual = _sha256(path)
        effective = expected
        if relative in SUPPLEMENTAL_SOURCE_PATHS:
            if superseded_sources.get(relative) != effective:
                raise GateFailure(f"documentation source chain: {relative}")
            effective = supplemental_sources.get(relative)
        if relative in diagnostic_current:
            if diagnostic_superseded.get(relative) != effective:
                raise GateFailure(f"diagnostic source chain: {relative}")
            effective = diagnostic_current.get(relative)
        if actual != effective and decision_016_sources.get(relative) != actual:
            raise GateFailure(f"current source hash: {relative}")
    for relative in ("../AGENTS.md", "../CLAUDE.md"):
        orientation = (ROOT / relative).resolve().read_text(encoding="utf-8")
        if "Decision 015" not in orientation or not any(
            marker in orientation
            for marker in ("Evidence economy", "Evidence artifacts cover")
        ):
            raise GateFailure(f"Decision 015 orientation contract: {relative}")
    for relative, expected in (diagnostic.get("added_source_sha256") or {}).items():
        path = (ROOT / str(relative)).resolve()
        if not path.is_file() or (
            _sha256(path) != expected
            and decision_016_sources.get(relative) != _sha256(path)
        ):
            raise GateFailure(f"added diagnostic source hash: {relative}")
    activity = readiness.get("external_activity") or {}
    if any(value != 0 for value in activity.values() if isinstance(value, int)):
        raise GateFailure("readiness external activity must be all zero")
    policy = readiness.get("native_budget_policy") or {}
    if (
        policy.get("usd_ceiling") != "0.01"
        or policy.get("usd_enforcement_against_wei") != "reporting_only"
        or policy.get("exchange_rate_assumed") is not False
        or policy.get("authorization_padding") != "1.012"
    ):
        raise GateFailure("native budget policy")
    _secret_scan()

    # Reuse the offline M4 guard implementation. It blocks non-loopback DNS and
    # connects; the clean-installed recorded proof inside M4 blocks every socket.
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gateway_sdk_m4_readiness_guard",
        ROOT / "gates/gateway-sdk-primary/run_m4.py",
    )
    if spec is None or spec.loader is None:
        raise GateFailure("M4 guard module unavailable")
    m4_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m4_module)
    with tempfile.TemporaryDirectory(prefix="livepeer-m5-readiness-") as raw:
        guard = m4_module._network_guard(Path(raw))
        environment = _clean_env(guard)
        tests = _run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "tests/test_gateway_sdk_m5.py",
                "tests/test_gateway_sdk_m5_readiness.py",
            ],
            environment,
            300,
        )
        historical_gate = _run(
            [sys.executable, "gates/gateway-sdk-primary/run_m5.py", "--json"],
            environment,
            60,
        )
        cumulative_m4 = _run(
            [sys.executable, "gates/gateway-sdk-primary/run_m4.py", "--json"],
            environment,
            1200,
        )
    historical_payload = _json_from_output(historical_gate)
    m4_payload = _json_from_output(cumulative_m4)
    if historical_payload.get("paid_application_jobs") != 0:
        raise GateFailure("historical gate job count")
    if m4_payload.get("status") != "passed":
        raise GateFailure("cumulative M4 gate")
    if m4_payload.get("m5_status") != "offline_readiness_zero_job":
        raise GateFailure("M4 readiness status")
    installed = m4_payload.get("installed_stock_t1") or {}
    if (
        installed.get("public_cli_recorded_local") is not True
        or installed.get("network_connects") != 0
        or installed.get("checkout_on_sys_path") is not False
        or installed.get("stock_cycle_before_adapter") is not True
    ):
        raise GateFailure("clean installed stock evaluator proof")
    current_artifacts = diagnostic.get("current_artifacts_sha256") or {}
    decision_016_artifacts = decision_016.get("current_artifacts_sha256") or {}
    for name, historical_expected in (readiness.get("offline_artifacts_sha256") or {}).items():
        expected = decision_016_artifacts.get(
            name,
            current_artifacts.get(name, historical_expected),
        )
        actual = (m4_payload.get("offline_artifacts") or {}).get(name, {}).get("sha256")
        if actual != expected:
            raise GateFailure(f"rebuilt artifact hash: {name}")
    return {
        "schema_version": "livepeer.gateway_sdk_primary.m5_readiness_gate.v1",
        "milestone": "M5",
        "status": "ready_offline_authorization_suspended",
        "ok": True,
        "paid_application_jobs": 0,
        "authorization_suspended": True,
        "network_performed": False,
        "external_dns_or_network_performed": False,
        "model_or_payment_operation_performed": False,
        "decision_013_verified": False,
        "historical_evidence_preserved": True,
        "tests": {key: value for key, value in tests.items() if not key.startswith("_")},
        "historical_gate": historical_payload,
        "m4_gate_status": m4_payload.get("status"),
        "installed_stock_t1": installed,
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
            "schema_version": "livepeer.gateway_sdk_primary.m5_readiness_gate.v1",
            "milestone": "M5",
            "status": "blocked_offline_readiness",
            "ok": False,
            "paid_application_jobs": 0,
            "authorization_suspended": True,
            "network_performed": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 1
    print(
        json.dumps(payload, indent=2, sort_keys=True)
        if args.json
        else "Gateway SDK Primary M5 readiness: PASSED (zero paid jobs)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
