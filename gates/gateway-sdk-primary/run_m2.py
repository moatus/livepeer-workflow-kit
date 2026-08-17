#!/usr/bin/env python3
"""Executable local/loopback gate for Gateway SDK Primary milestone M2."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SDK_ROOT = ROOT.parent / "livepeer-python-gateway"
EVIDENCE = ROOT / "gates/gateway-sdk-primary/evidence/m2-validation.json"
READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/readiness-validation.json"
DIAGNOSTIC_READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/diagnostic-readiness.json"
DECISION_016_BINDINGS = ROOT / "gates/gateway-sdk-primary/decision016-bindings.json"
SOURCE_ADAPTER = ROOT / "livepeer_roboflow/capabilities/adapters.py"
BUILD_ADAPTER = ROOT / "build/lib/livepeer_roboflow/capabilities/adapters.py"
SOURCE_EXPORTS = ROOT / "livepeer_roboflow/capabilities/__init__.py"
BUILD_EXPORTS = ROOT / "build/lib/livepeer_roboflow/capabilities/__init__.py"
SOURCE_OFFLINE_COMPAT = (
    ROOT / "livepeer_roboflow/capabilities/gateway_sdk_offline.py"
)
BUILD_OFFLINE_COMPAT = (
    ROOT / "build/lib/livepeer_roboflow/capabilities/gateway_sdk_offline.py"
)
PHASE2_PRODUCER = ROOT / "scripts/run_phase2_provider_evidence.py"
ACCEPTED_PHASE2_PRODUCER_SHA256 = (
    "f09b00e780bd8b701c94dfad8db36931705df5ee8b28700b81ef46b933694179"
)
PLUGIN_ARCHIVE = (
    ROOT / "dist/phase3-plugin/livepeer-agent-media-plugin-0.3.0.zip"
)

FACTS = (
    "SDK-M2-PUBLIC-API-001",
    "SDK-M2-MODE-RESOLUTION-001",
    "SDK-M2-SINGLE-SHOT-001",
    "SDK-M2-RESERVED-CLEANUP-001",
    "SDK-M2-RESULT-NORMALIZATION-001",
    "SDK-M2-SAFE-METADATA-001",
    "SDK-M2-CLEAN-SHELL-GATE-001",
    "SDK-M2-BUDGET-PREFLIGHT-001",
    "SDK-M2-ZERO-RETRY-NO-FALLBACK-001",
    "SDK-M2-M1-TRUST-REGRESSION-001",
    "SDK-M2-LOCAL-PROTOCOL-T1-001",
    "SDK-M2-FIXED-402-PAYMENT-001",
    "SDK-M2-PAYMENT-OBSERVATION-002",
    "SDK-M2-PADDED-AUTHORIZATION-001",
    "SDK-M2-CANDIDATE-APPLICATION-001",
    "SDK-M2-PACKAGE-PARITY-001",
    "SDK-M2-PHASE2-PROVENANCE-001",
    "SDK-M2-PHASE2-OFFLINE-COMPAT-001",
    "SDK-M2-METERED-RESERVATION-BLOCKER-001",
    "SDK-M2-UPSTREAM-PROPOSAL-001",
)


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _packaging_inventory() -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    try:
        source = SOURCE_ADAPTER.read_bytes()
        build = BUILD_ADAPTER.read_bytes()
        exports = SOURCE_EXPORTS.read_bytes()
        build_exports = BUILD_EXPORTS.read_bytes()
        offline_compat = SOURCE_OFFLINE_COMPAT.read_bytes()
        build_offline_compat = BUILD_OFFLINE_COMPAT.read_bytes()
        producer_sha = _sha256(PHASE2_PRODUCER)
        archive_bytes = PLUGIN_ARCHIVE.read_bytes()
        with zipfile.ZipFile(io.BytesIO(archive_bytes)) as plugin:
            wheel_names = [
                name for name in plugin.namelist() if name.endswith(".whl")
            ]
            if len(wheel_names) != 1:
                return {}, ["M2 plugin must contain exactly one wheel"]
            wheel_name = wheel_names[0]
            wheel_bytes = plugin.read(wheel_name)
        with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as wheel:
            adapter_names = [
                name
                for name in wheel.namelist()
                if name == "livepeer_roboflow/capabilities/adapters.py"
            ]
            if len(adapter_names) != 1:
                return {}, ["M2 wheel adapter source is missing or ambiguous"]
            wheel_adapter = wheel.read(adapter_names[0])
            wheel_exports = wheel.read(
                "livepeer_roboflow/capabilities/__init__.py"
            )
            wheel_offline_compat = wheel.read(
                "livepeer_roboflow/capabilities/gateway_sdk_offline.py"
            )
    except (OSError, zipfile.BadZipFile) as exc:
        return {}, [f"M2 package artifacts are unreadable ({type(exc).__name__})"]

    transport = source.decode("utf-8").split(
        "class GatewaySDKSessionTransport:", 1
    )[1].split("class GatewaySDKProvider:", 1)[0]
    forbidden = ("call_session", "close_session", "disconnect", "getattr(session")
    checks = {
        "source_equals_build_lib": source == build,
        "source_equals_wheel": source == wheel_adapter,
        "exports_source_equals_build_lib": exports == build_exports,
        "exports_source_equals_wheel": exports == wheel_exports,
        "offline_compat_source_equals_build_lib": (
            offline_compat == build_offline_compat
        ),
        "offline_compat_source_equals_wheel": (
            offline_compat == wheel_offline_compat
        ),
        "accepted_phase2_producer_unchanged": (
            producer_sha == ACCEPTED_PHASE2_PRODUCER_SHA256
        ),
        "sdk_default_payment_challenge_behavior": (
            '"sdk_payment_challenge_behavior": "sdk_default"' in transport
            and "max_payment_challenge_retries" not in transport
        ),
        "call_session_shim_absent": "self._call_session" not in transport,
        "close_session_shim_absent": "self._close_session" not in transport,
        "session_method_reflection_absent": (
            "getattr(session, method_name" not in transport
        ),
        "legacy_method_reflection_shim_absent": all(
            value not in transport for value in forbidden
        ),
    }
    for name, passed in checks.items():
        if not passed:
            failures.append(f"M2 package content check failed: {name}")
    return {
        "source_adapter": SOURCE_ADAPTER.relative_to(ROOT).as_posix(),
        "source_adapter_sha256": _sha256_bytes(source),
        "build_adapter": BUILD_ADAPTER.relative_to(ROOT).as_posix(),
        "build_adapter_sha256": _sha256_bytes(build),
        "source_exports": SOURCE_EXPORTS.relative_to(ROOT).as_posix(),
        "source_exports_sha256": _sha256_bytes(exports),
        "build_exports": BUILD_EXPORTS.relative_to(ROOT).as_posix(),
        "build_exports_sha256": _sha256_bytes(build_exports),
        "source_offline_compat": SOURCE_OFFLINE_COMPAT.relative_to(ROOT).as_posix(),
        "source_offline_compat_sha256": _sha256_bytes(offline_compat),
        "build_offline_compat": BUILD_OFFLINE_COMPAT.relative_to(ROOT).as_posix(),
        "build_offline_compat_sha256": _sha256_bytes(build_offline_compat),
        "phase2_producer": PHASE2_PRODUCER.relative_to(ROOT).as_posix(),
        "phase2_producer_sha256": producer_sha,
        "plugin_archive": PLUGIN_ARCHIVE.relative_to(ROOT).as_posix(),
        "plugin_archive_sha256": _sha256_bytes(archive_bytes),
        "wheel_member": wheel_name,
        "wheel_sha256": _sha256_bytes(wheel_bytes),
        "wheel_adapter_sha256": _sha256_bytes(wheel_adapter),
        "wheel_exports_sha256": _sha256_bytes(wheel_exports),
        "wheel_offline_compat_sha256": _sha256_bytes(wheel_offline_compat),
        "content_checks": checks,
    }, failures


def _check_evidence(packaging: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    try:
        document = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"M2 validation evidence is unreadable: {type(exc).__name__}"]
    if document.get("schema_version") != "livepeer.gateway_sdk.m2_validation.v1":
        failures.append("M2 validation schema is invalid")
    ids = tuple(row.get("id") for row in document.get("validation_facts", []))
    if ids != FACTS:
        failures.append("M2 validation fact IDs do not match the executable gate")
    for field in (
        "external_network_performed",
        "live_discovery_performed",
        "application_request_performed",
        "paid_operation_performed",
    ):
        if document.get(field) is not False:
            failures.append(f"M2 evidence must record {field}=false")
    if document.get("loopback_protocol_performed") is not True:
        failures.append("M2 evidence must record loopback_protocol_performed=true")
    blocker_codes = {
        row.get("code") for row in document.get("residual_blockers", [])
    }
    if "sdk_reserved_metered_primitive_unavailable" not in blocker_codes:
        failures.append("M2 metered-reservation public-SDK blocker is missing")
    if document.get("artifact_bindings") != packaging and not _readiness_binding_accepts(
        packaging
    ):
        failures.append("M2 source/producer/package hash bindings are stale")
    proposal = ROOT / "docs/proposals/livepeer-gateway-metered-reservation-ergonomics.md"
    if not proposal.is_file():
        failures.append("M2 non-published upstream proposal artifact is missing")
    return failures


def _readiness_binding_accepts(packaging: Mapping[str, Any]) -> bool:
    try:
        readiness = json.loads(READINESS.read_text(encoding="utf-8"))
        diagnostic = json.loads(DIAGNOSTIC_READINESS.read_text(encoding="utf-8"))
        decision_016 = json.loads(DECISION_016_BINDINGS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    canonical = json.dumps(
        packaging, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    historical_accepts = (
        readiness.get("schema_version")
        == "livepeer.gateway_sdk_primary.m5_readiness.v1"
        and readiness.get("paid_application_jobs") == 0
        and readiness.get("historical_evidence_sha256", {}).get("m2")
        == _sha256_bytes(EVIDENCE.read_bytes())
        and diagnostic.get("paid_application_jobs") == 0
        and (
            diagnostic.get("refreshed_bindings_sha256", {}).get("m2_artifact_bindings")
            or readiness.get("refreshed_bindings_sha256", {}).get("m2_artifact_bindings")
        )
        == _sha256_bytes(canonical)
    )
    return historical_accepts or (
        decision_016.get("schema_version")
        == "livepeer.gateway_sdk_primary.decision_016_bindings.v1"
        and decision_016.get("network_performed") is False
        and decision_016.get("paid_application_jobs") == 0
        and decision_016.get("refreshed_bindings_sha256", {}).get(
            "m2_artifact_bindings"
        )
        == _sha256_bytes(canonical)
    )


def _check_static_contracts() -> list[str]:
    failures: list[str] = []
    source = (ROOT / "livepeer_roboflow/capabilities/adapters.py").read_text(
        encoding="utf-8"
    )
    required = (
        "runner_selector",
        "call_runner",
        "LiveRunnerInstance",
        "LiveRunnerCallResult",
        "LiveRunnerSession",
        "await session.aclose()",
        '"sdk_payment_challenge_behavior": "sdk_default"',
        "sdk_reserved_metered_primitive_unavailable",
        '_SDK_PRICE_AUTHORIZATION_PADDING = Decimal("1.012")',
        '"decision_013_verified": False',
        '"provider_lifecycle": {',
        '"provider_fallback": False',
        "live_runner_call_result.session_id_differs_from_data_session_id",
        "authoritative_provider_boundary=True",
        "non_authoritative_runner_claims",
    )
    for value in required:
        if value not in source:
            failures.append(f"M2 provider source is missing {value}")
    transport = source.split("class GatewaySDKSessionTransport:", 1)[1].split(
        "class GatewaySDKProvider:", 1
    )[0]
    for forbidden in ("call_session", "close_session", "disconnect", '"release"'):
        if forbidden in transport:
            failures.append(f"pre-1.0 cleanup/call probing remains: {forbidden}")

    offline_source = SOURCE_OFFLINE_COMPAT.read_text(encoding="utf-8")
    for required_value in (
        "InjectedOfflineGatewaySessionTransport",
        "return SDKNativeGatewaySDKSessionTransport.from_installed_sdk()",
        "return SDKNativeGatewaySDKSessionTransport(sdk=sdk)",
        "Decision 003",
    ):
        if required_value not in offline_source:
            failures.append(
                f"M2 injected-offline compatibility boundary is missing {required_value}"
            )
    for forbidden_value in (
        "getattr(sdk,",
        "getattr(self.sdk,",
        "method_name",
    ):
        if forbidden_value in offline_source:
            failures.append(
                "M2 injected-offline boundary contains SDK method reflection: "
                f"{forbidden_value}"
            )

    sdk_project = (SDK_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if 'version = "1.0.0"' not in sdk_project:
        failures.append("official SDK checkout is not the 1.0.0 baseline")
    sdk_exports = (SDK_ROOT / "src/livepeer_gateway/__init__.py").read_text(
        encoding="utf-8"
    )
    for value in (
        "LiveRunnerCallResult",
        "LiveRunnerInstance",
        "LiveRunnerSession",
        "LivePaymentSession",
        "call_runner",
        "runner_selector",
    ):
        if f'"{value}"' not in sdk_exports:
            failures.append(f"official SDK does not publicly export {value}")
    return failures


def _sdk_inventory() -> tuple[dict[str, Any], list[str]]:
    try:
        import livepeer_gateway

        version = importlib.metadata.version("livepeer-gateway")
    except Exception as exc:
        return {}, [
            "livepeer-gateway 1.0 with declared dependencies is required for M2 "
            f"local protocol tests ({type(exc).__name__})"
        ]
    required = (
        "runner_selector",
        "call_runner",
        "LiveRunnerInstance",
        "LiveRunnerCallResult",
        "LiveRunnerSession",
    )
    missing = [name for name in required if not hasattr(livepeer_gateway, name)]
    failures = [f"installed SDK is missing public {name}" for name in missing]
    if version != "1.0.0":
        failures.append(f"M2 gate requires SDK 1.0.0, found {version}")
    return {
        "distribution": "livepeer-gateway",
        "version": version,
        "public_api": list(required),
    }, failures


def _run_tests() -> tuple[bool, str]:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_gateway_sdk_m2.py",
            "tests/test_gateway_sdk_m1.py",
            "tests/test_capability_adapters.py",
            "tests/test_phase2_provider_evidence.py",
            "tests/test_phase1_loc_paid_import.py",
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=240,
        check=False,
    )
    detail = (completed.stdout + completed.stderr).strip().splitlines()
    summary = detail[-1] if detail else "no test output"
    skipped = any(" skipped" in line for line in detail[-3:])
    return completed.returncode == 0 and not skipped, summary


def _check_direct_offline_gateway_parity() -> list[str]:
    """Execute the accepted producer path without pytest fixture substitution."""

    try:
        from scripts.run_phase2_provider_evidence import _offline_gateway_parity

        parity = _offline_gateway_parity()
    except Exception as exc:
        return [
            "Phase 2 producer direct offline gateway parity failed "
            f"({type(exc).__name__})"
        ]
    required_true = (
        "schema_equal",
        "semantic_equal",
        "reserve_contract",
        "secret_redacted",
    )
    failures = [
        f"Phase 2 producer direct offline gateway parity is false: {field}"
        for field in required_true
        if parity.get(field) is not True
    ]
    if "phase2-offline-secret" in json.dumps(parity, sort_keys=True):
        failures.append("Phase 2 producer direct offline parity leaked its fixture secret")
    return failures


def _check_clean_shell_gate() -> list[str]:
    """Run the documented command without import-path or editable-install help."""

    if os.environ.get("LIVEPEER_M2_CLEAN_SHELL_CHILD") == "1":
        return []
    python = shutil.which("python3")
    if not python:
        return ["clean-shell M2 regression could not resolve python3"]
    environment = {
        key: os.environ[key]
        for key in ("HOME", "LANG", "LC_ALL", "PATH", "TZ")
        if key in os.environ
    }
    environment["LIVEPEER_M2_CLEAN_SHELL_CHILD"] = "1"
    completed = subprocess.run(
        [python, "gates/gateway-sdk-primary/run_m2.py", "--json"],
        cwd=ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return ["clean-shell M2 regression did not emit one JSON document"]
    failures: list[str] = []
    if completed.returncode != 0 or document.get("ok") is not True:
        failures.append("documented clean-shell M2 command failed")
    if document.get("direct_offline_parity_performed") is not True:
        failures.append(
            "clean-shell M2 command did not run direct Phase 2 offline parity"
        )
    if document.get("clean_shell_environment") is not True:
        failures.append("clean-shell M2 child did not attest its scrubbed environment")
    return failures


def run() -> dict[str, Any]:
    sdk, sdk_failures = _sdk_inventory()
    packaging, packaging_failures = _packaging_inventory()
    direct_parity_failures = _check_direct_offline_gateway_parity()
    failures = [
        *_check_evidence(packaging),
        *_check_static_contracts(),
        *direct_parity_failures,
        *packaging_failures,
        *sdk_failures,
    ]
    tests_ok, test_summary = _run_tests() if not sdk_failures else (False, "SDK unavailable")
    if not tests_ok:
        failures.append(f"M2 contract/local-protocol tests failed: {test_summary}")
    clean_shell_failures = _check_clean_shell_gate() if not failures else []
    failures.extend(clean_shell_failures)
    scrubbed_environment = all(
        key not in os.environ for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")
    )
    clean_shell_child = (
        os.environ.get("LIVEPEER_M2_CLEAN_SHELL_CHILD") == "1"
    )
    return {
        "schema_version": "livepeer.gateway_sdk.m2_gate.v1",
        "milestone": "M2",
        "ok": not failures,
        "external_network_performed": False,
        "loopback_protocol_performed": tests_ok,
        "direct_offline_parity_performed": not direct_parity_failures,
        "clean_shell_environment": scrubbed_environment,
        "clean_shell_regression_performed": (
            clean_shell_child or (not clean_shell_failures and not failures)
        ),
        "live_discovery_performed": False,
        "application_request_performed": False,
        "paid_operation_performed": False,
        "account_or_browser_state_mutated": False,
        "sdk": sdk,
        "artifact_bindings": packaging,
        "test_summary": test_summary,
        "validation_fact_ids": list(FACTS) if not failures else [],
        "evidence": EVIDENCE.relative_to(ROOT).as_posix(),
        "residual_blocker_codes": ["sdk_reserved_metered_primitive_unavailable"],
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
        print(f"gateway-sdk-primary M2: {'PASS' if result['ok'] else 'FAIL'}")
        for failure in result["failures"]:
            print(f"- {failure}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
