#!/usr/bin/env python3
"""Non-networked executable gate for Gateway SDK Primary milestone M1."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / "gates" / "gateway-sdk-primary" / "evidence" / "m1-validation.json"
CLEAN_INSTALL_EVIDENCE = (
    ROOT / "gates" / "gateway-sdk-primary" / "evidence" / "m1-clean-install.json"
)
READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/readiness-validation.json"
DIAGNOSTIC_READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/diagnostic-readiness.json"
DECISION_016_BINDINGS = ROOT / "gates/gateway-sdk-primary/decision016-bindings.json"

FACTS = (
    "SDK-M1-PYTHON-POLICY-001",
    "SDK-M1-DEPENDENCY-METADATA-001",
    "SDK-M1-COMPOSITE-TOKEN-001",
    "SDK-M1-COMPOSITE-OPTIONAL-HEADERS-002",
    "SDK-M1-TRUST-BOUNDARIES-001",
    "SDK-M1-PROTECTED-OPTIONS-002",
    "SDK-M1-SIGNER-ORIGIN-DISCOVERY-001",
    "SDK-M1-CONFLICTS-REDACTION-001",
    "SDK-M1-DOCTOR-STATES-001",
    "SDK-M1-AVAILABILITY-PROMINENCE-002",
    "SDK-M1-NO-DIAGNOSTIC-SIDE-EFFECT-001",
    "SDK-M1-PLUGIN-POLICY-001",
)


def _check_static_contracts() -> list[str]:
    failures: list[str] = []
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = project["project"].get("dependencies", [])
    if project["project"].get("requires-python") != ">=3.12,<3.13":
        failures.append("default public workflow install is not bounded to Python 3.12")
    for requirement in (
        "inference==1.2.11",
        "livepeer-gateway>=1.0,<2",
        "python-dotenv~=1.2.2",
    ):
        if requirement not in dependencies:
            failures.append(f"default install lacks {requirement}")
    if "livepeer-gateway-client" in json.dumps(project):
        failures.append("unneeded livepeer-gateway-client remains in package metadata")

    source = (ROOT / "livepeer_roboflow" / "capabilities" / "gateway_sdk.py").read_text(
        encoding="utf-8"
    )
    for required in (
        "LIVEPEER_GATEWAY_TOKEN",
        "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON",
        "parse_token",
        "configured_unverified",
        "discovery_ready",
        "execution_ready",
        "externally_blocked",
    ):
        if required not in source:
            failures.append(f"gateway M1 implementation is missing {required}")

    launcher = (ROOT / "plugins" / "livepeer-agent-media" / "scripts" / "livepeer-cli").read_text(
        encoding="utf-8"
    )
    if 'command.append(str(artifact))' not in launcher:
        failures.append("plugin bootstrap does not install the default product wheel")
    if not (ROOT / "plugins" / "livepeer-agent-media" / ".codex-plugin" / "plugin.json").is_file():
        failures.append("plugin manifest is missing")

    for relative in (
        "installation.md",
        "provider-capabilities.md",
        "cli-contract.md",
    ):
        canonical = ROOT / "skills" / "livepeer-workflow-construction" / "references" / relative
        packaged = ROOT / "plugins" / "livepeer-agent-media" / "skills" / "livepeer-workflow-construction" / "references" / relative
        if canonical.read_bytes() != packaged.read_bytes():
            failures.append(f"packaged skill is stale: {relative}")

    claim_paths = (
        ROOT / "pyproject.toml",
        ROOT / "AGENTS.md",
        ROOT / "CLAUDE.md",
        ROOT / "gates" / "gateway-sdk-primary" / "README.md",
        ROOT / "gates" / "gateway-sdk-primary" / "evidence" / "m1-validation.json",
        ROOT / "gates" / "gateway-sdk-primary" / "evidence" / "m1-clean-install.json",
        ROOT / "gates" / "phase-3" / "README.md",
        ROOT / "release" / "phase-5" / "pypi.md",
        ROOT / "workflow-packs" / "meeting-memory" / "README.md",
        ROOT / "skills" / "livepeer-workflow-construction" / "references" / "installation.md",
        ROOT.parent / "proposal" / "livepeer-agent-media-gateway-sdk-integration-spec.md",
    )
    forbidden_claims = (
        'requires-python = ">=3.10"',
        '"kit_minimum": "3.10"',
        "Python 3.10+ baseline",
        "kit retains Python 3.10+",
        "kit remains usable on\nPython 3.10",
    )
    for path in claim_paths:
        content = path.read_text(encoding="utf-8")
        if any(claim in content for claim in forbidden_claims):
            failures.append(f"stale Python 3.10 kit-support claim remains in {path.relative_to(ROOT.parent)}")
    return failures


def _check_evidence_contract() -> list[str]:
    try:
        document = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"M1 evidence manifest is unreadable: {type(exc).__name__}"]
    if document.get("schema_version") != "livepeer.gateway_sdk.m1_validation.v1":
        return ["M1 evidence schema is invalid"]
    ids = tuple(row.get("id") for row in document.get("validation_facts", []))
    if ids != FACTS:
        return ["M1 evidence fact IDs do not match the executable gate"]
    if document.get("network_performed") is not False:
        return ["M1 evidence must record network_performed=false"]
    if document.get("paid_operation_performed") is not False:
        return ["M1 evidence must record paid_operation_performed=false"]
    try:
        clean = json.loads(CLEAN_INSTALL_EVIDENCE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"M1 clean-install evidence is unreadable: {type(exc).__name__}"]
    if clean.get("schema_version") != "livepeer.gateway_sdk.m1_clean_install.v1":
        return ["M1 clean-install evidence schema is invalid"]
    plugin = ROOT / clean["build_inputs"]["kit_plugin_archive"]
    if not plugin.is_file():
        return ["M1 clean-install plugin archive is missing"]
    actual_hash = hashlib.sha256(plugin.read_bytes()).hexdigest()
    if (
        actual_hash != clean["build_inputs"].get("kit_plugin_archive_sha256")
        and not _readiness_plugin_binding_accepts(actual_hash)
    ):
        return ["M1 clean-install plugin archive hash is stale"]
    if clean.get("paid_operation_performed") is not False:
        return ["M1 clean install must record paid_operation_performed=false"]
    # The M1 clean-install document is immutable historical evidence of the
    # earlier optional-dependency policy. Current wheel metadata below governs
    # the final-exception default installation.
    try:
        with zipfile.ZipFile(plugin) as bundle:
            wheel_members = [
                name for name in bundle.namelist() if name.endswith(".whl")
            ]
            if len(wheel_members) != 1:
                return ["M1 plugin does not contain exactly one kit wheel"]
            with zipfile.ZipFile(io.BytesIO(bundle.read(wheel_members[0]))) as wheel:
                metadata_members = [
                    name
                    for name in wheel.namelist()
                    if name.endswith(".dist-info/METADATA")
                ]
                if len(metadata_members) != 1:
                    return ["M1 wheel metadata is missing or ambiguous"]
                metadata = wheel.read(metadata_members[0]).decode("utf-8")
    except (OSError, UnicodeDecodeError, zipfile.BadZipFile):
        return ["M1 plugin or embedded wheel is unreadable"]
    if "Requires-Python: <3.13,>=3.12" not in metadata:
        return ["current embedded wheel is not bounded to Python 3.12"]
    for requirement in (
        "Requires-Dist: inference==1.2.11",
        "Requires-Dist: livepeer-gateway<2,>=1.0",
        "Requires-Dist: python-dotenv~=1.2.2",
    ):
        if requirement not in metadata:
            return [f"current embedded wheel lacks default dependency: {requirement}"]
    return []


def _readiness_plugin_binding_accepts(actual_hash: str) -> bool:
    try:
        readiness = json.loads(READINESS.read_text(encoding="utf-8"))
        diagnostic = json.loads(DIAGNOSTIC_READINESS.read_text(encoding="utf-8"))
        decision_016 = json.loads(DECISION_016_BINDINGS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    expected_plugin = (
        diagnostic.get("current_artifacts_sha256", {}).get("plugin")
        or readiness.get("offline_artifacts_sha256", {}).get("plugin")
    )
    return (
        readiness.get("schema_version")
        == "livepeer.gateway_sdk_primary.m5_readiness.v1"
        and readiness.get("paid_application_jobs") == 0
        and readiness.get("historical_evidence_sha256", {}).get("m1")
        == hashlib.sha256(EVIDENCE.read_bytes()).hexdigest()
        and readiness.get("historical_evidence_sha256", {}).get("m1_clean_install")
        == hashlib.sha256(CLEAN_INSTALL_EVIDENCE.read_bytes()).hexdigest()
        and diagnostic.get("paid_application_jobs") == 0
        and expected_plugin == actual_hash
    ) or (
        decision_016.get("schema_version")
        == "livepeer.gateway_sdk_primary.decision_016_bindings.v1"
        and decision_016.get("network_performed") is False
        and decision_016.get("paid_application_jobs") == 0
        and (decision_016.get("current_artifacts_sha256") or {}).get("plugin")
        == actual_hash
    )


def _run_tests() -> tuple[bool, str]:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_gateway_sdk_m1.py",
            "tests/test_capability_adapters.py",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=180,
        check=False,
    )
    detail = (completed.stdout + completed.stderr).strip().splitlines()
    return completed.returncode == 0, detail[-1] if detail else "no test output"


def run() -> dict[str, Any]:
    failures = [*_check_static_contracts(), *_check_evidence_contract()]
    tests_ok, test_summary = _run_tests()
    if not tests_ok:
        failures.append(f"M1 contract tests failed: {test_summary}")
    return {
        "schema_version": "livepeer.gateway_sdk.m1_gate.v1",
        "milestone": "M1",
        "ok": not failures,
        "network_performed": False,
        "application_request_performed": False,
        "paid_operation_performed": False,
        "python_3_11_interpreter_available": shutil.which("python3.11") is not None,
        "python_3_11_evidence_class": (
            "actual_import"
            if shutil.which("python3.11") is not None
            else "metadata_and_ast_syntax_simulation"
        ),
        "test_summary": test_summary,
        "validation_fact_ids": list(FACTS) if not failures else [],
        "evidence": EVIDENCE.relative_to(ROOT).as_posix(),
        "clean_install_evidence": CLEAN_INSTALL_EVIDENCE.relative_to(ROOT).as_posix(),
        "failures": failures,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = run()
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"gateway-sdk-primary M1: {'PASS' if result['ok'] else 'FAIL'}")
        for failure in result["failures"]:
            print(f"- {failure}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
