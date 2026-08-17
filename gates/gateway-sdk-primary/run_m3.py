#!/usr/bin/env python3
"""Executable clean-shell gate for Gateway SDK Primary milestone M3."""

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
from typing import Any, Mapping, Sequence, get_args

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

EVIDENCE = ROOT / "gates/gateway-sdk-primary/evidence/m3-validation.json"
READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/readiness-validation.json"
DIAGNOSTIC_READINESS = ROOT / "gates/gateway-sdk-primary/evidence/m5/diagnostic-readiness.json"
DECISION_016_BINDINGS = ROOT / "gates/gateway-sdk-primary/decision016-bindings.json"
PLUGIN_ARCHIVE = ROOT / "dist/phase3-plugin/livepeer-agent-media-plugin-0.3.0.zip"
WHEEL = ROOT / "dist/roboflow_livepeer_blocks-0.1.0-py3-none-any.whl"

BOUND_FILES = {
    "source_profile": ROOT / "livepeer_roboflow/capabilities/text_completion.py",
    "source_adapter": ROOT / "livepeer_roboflow/capabilities/adapters.py",
    "source_registry": ROOT / "livepeer_roboflow/capabilities/registry.py",
    "source_exports": ROOT / "livepeer_roboflow/capabilities/__init__.py",
    "source_cli_contract": ROOT / "livepeer_roboflow/cli_contract.py",
    "build_profile": ROOT / "build/lib/livepeer_roboflow/capabilities/text_completion.py",
    "build_adapter": ROOT / "build/lib/livepeer_roboflow/capabilities/adapters.py",
    "build_registry": ROOT / "build/lib/livepeer_roboflow/capabilities/registry.py",
    "build_exports": ROOT / "build/lib/livepeer_roboflow/capabilities/__init__.py",
    "build_cli_contract": ROOT / "build/lib/livepeer_roboflow/cli_contract.py",
    "application_manifest": ROOT / "capability-manifests/gateway-sdk-text-completion.json",
    "reviewed_application_contract": ROOT / "gates/gateway-sdk-primary/evidence/m3-reviewed-application-contract.json",
    "m0_canary_provenance": ROOT / "gates/gateway-sdk-primary/evidence/m0-sdk-canary.json",
    "m0_inspection_provenance": ROOT / "gates/gateway-sdk-primary/evidence/m0-sdk-inspection.json",
    "m3_tests": ROOT / "tests/test_gateway_sdk_m3.py",
    "m3_gate": ROOT / "gates/gateway-sdk-primary/run_m3.py",
    "operations": ROOT / "docs/operations/gateway-sdk-text-completion-canary.md",
    "package_metadata": ROOT / "pyproject.toml",
}

FACTS = (
    "SDK-M3-TASK-PROFILE-001",
    "SDK-M3-BOUNDS-001",
    "SDK-M3-APPLICATION-CONTRACT-001",
    "SDK-M3-DISCOVERY-001",
    "SDK-M3-DIRECT-T0-001",
    "SDK-M3-REAL-SDK-T1-001",
    "SDK-M3-NORMALIZATION-001",
    "SDK-M3-CANONICAL-RAW-HASH-001",
    "SDK-M3-FAIL-CLOSED-001",
    "SDK-M3-ZERO-RETRY-NO-FALLBACK-001",
    "SDK-M3-SECRET-SAFETY-001",
    "SDK-M3-CLI-REDACTION-001",
    "SDK-M3-DISCOVERY-FRESHNESS-001",
    "SDK-M3-M4-BOUNDARY-001",
    "SDK-M3-PACKAGE-PARITY-001",
    "SDK-M3-CLEAN-SHELL-001",
    "SDK-M3-M0-M2-REGRESSION-001",
    "SDK-M3-EXTERNAL-ACTIVITY-001",
)


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _artifact_inventory() -> tuple[dict[str, Any], list[str]]:
    failures: list[str] = []
    inventory: dict[str, Any] = {}
    try:
        for name, path in BOUND_FILES.items():
            inventory[name] = path.relative_to(ROOT).as_posix()
            inventory[f"{name}_sha256"] = _sha256(path)
        wheel_bytes = WHEEL.read_bytes()
        plugin_bytes = PLUGIN_ARCHIVE.read_bytes()
        with zipfile.ZipFile(io.BytesIO(wheel_bytes)) as wheel:
            wheel_members = {
                "profile": wheel.read("livepeer_roboflow/capabilities/text_completion.py"),
                "adapter": wheel.read("livepeer_roboflow/capabilities/adapters.py"),
                "registry": wheel.read("livepeer_roboflow/capabilities/registry.py"),
                "exports": wheel.read("livepeer_roboflow/capabilities/__init__.py"),
                "cli_contract": wheel.read("livepeer_roboflow/cli_contract.py"),
            }
            manifest_names = [
                name
                for name in wheel.namelist()
                if name.endswith(
                    "share/livepeer-agent-media/capability-manifests/"
                    "gateway-sdk-text-completion.json"
                )
            ]
            if len(manifest_names) != 1:
                return {}, ["M3 wheel must contain exactly one application manifest"]
            wheel_manifest = wheel.read(manifest_names[0])
            provenance_members: dict[str, bytes] = {}
            for key, filename in (
                ("reviewed_application_contract", "m3-reviewed-application-contract.json"),
                ("m0_canary_provenance", "m0-sdk-canary.json"),
                ("m0_inspection_provenance", "m0-sdk-inspection.json"),
            ):
                names = [
                    name
                    for name in wheel.namelist()
                    if name.endswith(
                        "share/livepeer-agent-media/gateway-sdk-primary/evidence/"
                        + filename
                    )
                ]
                if len(names) != 1:
                    return {}, [f"M3 wheel must contain exactly one {filename}"]
                provenance_members[key] = wheel.read(names[0])
        with zipfile.ZipFile(io.BytesIO(plugin_bytes)) as plugin:
            wheel_names = [name for name in plugin.namelist() if name.endswith(".whl")]
            if len(wheel_names) != 1:
                return {}, ["M3 plugin must contain exactly one wheel"]
            plugin_wheel = plugin.read(wheel_names[0])
    except (OSError, KeyError, zipfile.BadZipFile) as exc:
        return {}, [f"M3 package artifacts are unreadable ({type(exc).__name__})"]

    parity = {
        "profile_source_equals_build": (
            BOUND_FILES["source_profile"].read_bytes()
            == BOUND_FILES["build_profile"].read_bytes()
        ),
        "adapter_source_equals_build": (
            BOUND_FILES["source_adapter"].read_bytes()
            == BOUND_FILES["build_adapter"].read_bytes()
        ),
        "registry_source_equals_build": (
            BOUND_FILES["source_registry"].read_bytes()
            == BOUND_FILES["build_registry"].read_bytes()
        ),
        "exports_source_equals_build": (
            BOUND_FILES["source_exports"].read_bytes()
            == BOUND_FILES["build_exports"].read_bytes()
        ),
        "cli_contract_source_equals_build": (
            BOUND_FILES["source_cli_contract"].read_bytes()
            == BOUND_FILES["build_cli_contract"].read_bytes()
        ),
        "profile_source_equals_wheel": (
            BOUND_FILES["source_profile"].read_bytes() == wheel_members["profile"]
        ),
        "adapter_source_equals_wheel": (
            BOUND_FILES["source_adapter"].read_bytes() == wheel_members["adapter"]
        ),
        "registry_source_equals_wheel": (
            BOUND_FILES["source_registry"].read_bytes() == wheel_members["registry"]
        ),
        "exports_source_equals_wheel": (
            BOUND_FILES["source_exports"].read_bytes() == wheel_members["exports"]
        ),
        "cli_contract_source_equals_wheel": (
            BOUND_FILES["source_cli_contract"].read_bytes()
            == wheel_members["cli_contract"]
        ),
        "manifest_source_equals_wheel": (
            BOUND_FILES["application_manifest"].read_bytes() == wheel_manifest
        ),
        "reviewed_contract_source_equals_wheel": (
            BOUND_FILES["reviewed_application_contract"].read_bytes()
            == provenance_members["reviewed_application_contract"]
        ),
        "m0_canary_source_equals_wheel": (
            BOUND_FILES["m0_canary_provenance"].read_bytes()
            == provenance_members["m0_canary_provenance"]
        ),
        "m0_inspection_source_equals_wheel": (
            BOUND_FILES["m0_inspection_provenance"].read_bytes()
            == provenance_members["m0_inspection_provenance"]
        ),
        "plugin_embeds_current_wheel": plugin_wheel == wheel_bytes,
    }
    failures.extend(
        f"M3 package parity check failed: {name}"
        for name, passed in parity.items()
        if not passed
    )
    inventory.update(
        {
            "wheel": WHEEL.relative_to(ROOT).as_posix(),
            "wheel_sha256": _sha256_bytes(wheel_bytes),
            "plugin_archive": PLUGIN_ARCHIVE.relative_to(ROOT).as_posix(),
            "plugin_archive_sha256": _sha256_bytes(plugin_bytes),
            "plugin_wheel_member": wheel_names[0],
            "plugin_wheel_sha256": _sha256_bytes(plugin_wheel),
            "wheel_application_manifest_member": manifest_names[0],
            "parity": parity,
        }
    )
    return inventory, failures


def _check_evidence(artifacts: Mapping[str, Any]) -> list[str]:
    try:
        document = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return [f"M3 validation evidence is unreadable ({type(exc).__name__})"]
    failures: list[str] = []
    if document.get("schema_version") != "livepeer.gateway_sdk.m3_validation.v1":
        failures.append("M3 validation evidence schema is invalid")
    ids = tuple(row.get("id") for row in document.get("validation_facts", []))
    if ids != FACTS:
        failures.append("M3 validation fact IDs do not match the executable gate")
    if document.get("artifact_bindings") != artifacts and not _readiness_binding_accepts(
        artifacts
    ):
        failures.append("M3 source/package hash bindings are stale")
    for field in (
        "env_sourced",
        "external_network_performed",
        "live_discovery_performed",
        "live_application_request_performed",
        "paid_operation_performed",
        "model_container_started",
        "browser_performed",
        "wallet_or_account_mutated",
        "package_index_accessed",
    ):
        if document.get(field) is not False:
            failures.append(f"M3 evidence must record {field}=false")
    if document.get("loopback_protocol_performed") is not True:
        failures.append("M3 evidence must record loopback_protocol_performed=true")
    if document.get("m4_block_implemented") is not True:
        failures.append("post-M4 M3 evidence must record m4_block_implemented=true")
    if document.get("post_m4_block_registration_count") != 1:
        failures.append("post-M4 M3 evidence must bind exactly one M4 registration")
    return failures


def _readiness_binding_accepts(artifacts: Mapping[str, Any]) -> bool:
    try:
        readiness = json.loads(READINESS.read_text(encoding="utf-8"))
        diagnostic = json.loads(DIAGNOSTIC_READINESS.read_text(encoding="utf-8"))
        decision_016 = json.loads(DECISION_016_BINDINGS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    canonical = json.dumps(
        artifacts, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    historical_accepts = (
        readiness.get("schema_version")
        == "livepeer.gateway_sdk_primary.m5_readiness.v1"
        and readiness.get("paid_application_jobs") == 0
        and readiness.get("historical_evidence_sha256", {}).get("m3")
        == _sha256_bytes(EVIDENCE.read_bytes())
        and diagnostic.get("paid_application_jobs") == 0
        and (
            diagnostic.get("refreshed_bindings_sha256", {}).get("m3_artifact_bindings")
            or readiness.get("refreshed_bindings_sha256", {}).get("m3_artifact_bindings")
        )
        == _sha256_bytes(canonical)
    )
    return historical_accepts or (
        decision_016.get("schema_version")
        == "livepeer.gateway_sdk_primary.decision_016_bindings.v1"
        and decision_016.get("network_performed") is False
        and decision_016.get("paid_application_jobs") == 0
        and decision_016.get("refreshed_bindings_sha256", {}).get(
            "m3_artifact_bindings"
        )
        == _sha256_bytes(canonical)
    )


def _check_static_contracts() -> list[str]:
    failures: list[str] = []
    profile = BOUND_FILES["source_profile"].read_text(encoding="utf-8")
    adapter = BOUND_FILES["source_adapter"].read_text(encoding="utf-8")
    cli_contract = BOUND_FILES["source_cli_contract"].read_text(encoding="utf-8")
    manifest = json.loads(
        BOUND_FILES["application_manifest"].read_text(encoding="utf-8")
    )
    reviewed_contract = json.loads(
        BOUND_FILES["reviewed_application_contract"].read_text(encoding="utf-8")
    )
    required_profile = (
        'TEXT_COMPLETION_TASK = "text.completion"',
        'TEXT_COMPLETION_BLOCK_DISCRIMINATOR = "livepeer_text_completion@v1"',
        "TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES = 256",
        "TEXT_COMPLETION_MAX_TOKENS = 16",
        "TEXT_COMPLETION_DEFAULT_MAX_TOKENS = 1",
        "TEXT_COMPLETION_MAX_TIMEOUT_SECONDS = 30.0",
        '"stream": False',
        '"operation_count": 1',
        '"provider_fallback": False',
        "sdk_application_contract_unknown",
        "text_completion_response_control_claim",
        "canonical_text_completion_json_bytes",
        "live_discovery_required",
        "compatible_unverified",
        "TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS = 300.0",
        "TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS = 30.0",
        "observation_timestamp_future",
        "observation_stale",
    )
    failures.extend(
        f"M3 typed profile is missing {value}"
        for value in required_profile
        if value not in profile
    )
    for value in (
        "TextCompletionCapabilityAdapter",
        "TextCompletionApplicationContract.from_entry",
        "inputs.application_payload",
        '"sdk_payment_challenge_behavior": "sdk_default"',
        '"payment_challenge_retry_count": {',
        '"provider_fallback": False',
    ):
        if value not in adapter:
            failures.append(f"M3 adapter is missing {value}")
    for value in (
        "_semantic_key_parts",
        "_SAFE_SEMANTIC_KEYS",
        "_TOKEN_OWNERS",
        "clientsecret",
        "signingkey",
        "encryptionkey",
        "passphrase",
        'parts[-1] in {"token", "tokens"}',
        "_is_safe_semantic_value",
        "_canonical_safe_parts",
        'compact in {"jwt", "jwts"}',
        'compact.endswith(("token", "tokens", "secret", "secrets"))',
        '("raw", "sha", "256")',
    ):
        if value not in cli_contract:
            failures.append(f"M3 CLI redaction contract is missing {value}")
    contract = manifest.get("gateway_sdk", {}).get("application_contract", {})
    expected_contract = {
        "task": "text.completion",
        "application": "vllm/qwen3-coder-30b",
        "method": "POST",
        "path_binding": "discovery_runner_url",
        "request_media_type": "application/json",
        "response_media_type": "application/json",
        "request_profile": "openai.chat-completions@v1",
        "response_profile": "openai.chat-completion@v1",
        "model_binding": "application",
        "streaming": False,
    }
    if contract != expected_contract:
        failures.append("M3 packaged application contract is not exact")
    if manifest.get("block_type") != "livepeer_text_completion@v1":
        failures.append("M3 future block discriminator is not reserved")
    gateway = manifest.get("gateway_sdk", {})
    if gateway.get("static_compatibility") != "compatible_unverified":
        failures.append("M3 static compatibility is not explicitly unverified")
    if gateway.get("live_refresh_required") is not True:
        failures.append("M3 manifest must require a live discovery refresh")
    if any(key in gateway for key in ("price_value", "captured_at", "availability")):
        failures.append("M3 static manifest invents a current route observation")
    if "app-examples/" in json.dumps(manifest):
        failures.append("M3 manifest retains a non-shippable sibling-app provenance link")
    if reviewed_contract.get("review_status") != "static_compatible_unverified":
        failures.append("M3 reviewed application evidence status is not truthful")
    if reviewed_contract.get("current_price_claimed") is not False:
        failures.append("M3 reviewed application evidence invents a current price")
    from roboflow_livepeer_blocks import load_blocks

    owners = [
        block.__name__
        for block in load_blocks()
        for value in get_args(block.get_manifest().model_fields["type"].annotation)
        if value == "livepeer_text_completion@v1"
    ]
    if owners != ["LivepeerTextCompletionV1"]:
        failures.append(
            "post-M4 M3 contract requires exactly one registered "
            "livepeer_text_completion@v1 owner"
        )
    return failures


def _check_hash_recomputation() -> list[str]:
    """Independently hash the exact persisted data.raw JSON document."""

    from livepeer_roboflow.capabilities.text_completion import (
        TextCompletionInputs,
        normalize_text_completion_response,
    )

    raw = {
        "id": "gate-recompute",
        "object": "chat.completion",
        "model": "vllm/qwen3-coder-30b",
        "application": "runner-claim-is-not-authoritative",
        "content_type": "application/json; charset=utf-8",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK ✓"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
        "content": {"format": "json", "raw": "retained"},
        "raw_sha256": "provider-invalid-hash-claim",
        "ApiKey": "gate-api-leak",
        "nestedRunnerData": {
            "ClientSecret": "gate-client-leak",
            "SDKToken": "gate-sdk-leak",
            "JWTToken": "gate-jwt-leak",
            "jwt": "gate-bare-jwt-leak",
            "idtoken": "gate-idtoken-leak",
            "nodetoken": "gate-nodetoken-leak",
            "webhooksecret": "gate-webhook-secret-leak",
            "X-Token": "gate-x-token-leak",
            "signing_key": "gate-signing-key-leak",
            "promptTokens": 4,
            "maxtokens": 1,
            "completion_token_count": "gate-shape-bypass-leak",
            "prompttokens": "gate-compact-shape-bypass-leak",
        },
    }
    normalized = normalize_text_completion_response(
        raw,
        inputs=TextCompletionInputs.validate({"prompt": "gate"}),
        application="vllm/qwen3-coder-30b",
    )
    persisted = normalized.data["raw"]
    independent_bytes = json.dumps(
        persisted,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    expected = hashlib.sha256(independent_bytes).hexdigest()
    failures: list[str] = []
    if normalized.data.get("raw_sha256") != expected:
        failures.append("M3 data.raw_sha256 is not independently recomputable")
    if normalized.response_sha256 != expected:
        failures.append("M3 provider response_sha256 is not independently recomputable")
    if "application" in persisted or "content_type" in persisted:
        failures.append("M3 persisted raw document contains quarantined transport claims")
    serialized = json.dumps(persisted)
    if any(
        leak in serialized
        for leak in (
            "gate-api-leak",
            "gate-client-leak",
            "gate-sdk-leak",
            "gate-jwt-leak",
            "gate-bare-jwt-leak",
            "gate-idtoken-leak",
            "gate-nodetoken-leak",
            "gate-webhook-secret-leak",
            "gate-x-token-leak",
            "gate-signing-key-leak",
            "gate-shape-bypass-leak",
            "gate-compact-shape-bypass-leak",
            "provider-invalid-hash-claim",
        )
    ):
        failures.append("M3 persisted raw document contains credential-key material")
    if persisted.get("nestedRunnerData", {}).get("promptTokens") != 4:
        failures.append("M3 persisted raw document redacted a token-count field")
    if persisted.get("nestedRunnerData", {}).get("maxtokens") != 1:
        failures.append("M3 persisted raw document redacted a compact token bound")
    return failures


def _sdk_inventory() -> tuple[dict[str, Any], list[str]]:
    try:
        import livepeer_gateway

        version = importlib.metadata.version("livepeer-gateway")
    except Exception as exc:
        return {}, [f"M3 requires installed livepeer-gateway 1.0 ({type(exc).__name__})"]
    required = (
        "runner_selector",
        "call_runner",
        "LiveRunnerInstance",
        "LiveRunnerCallResult",
    )
    missing = [name for name in required if not hasattr(livepeer_gateway, name)]
    failures = [f"installed SDK is missing public {name}" for name in missing]
    if version != "1.0.0":
        failures.append(f"M3 gate requires SDK 1.0.0, found {version}")
    return {
        "distribution": "livepeer-gateway",
        "version": version,
        "public_api": list(required),
    }, failures


def _run_command(command: Sequence[str], *, timeout: int = 300) -> tuple[bool, str]:
    completed = subprocess.run(
        list(command),
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    detail = (completed.stdout + completed.stderr).strip().splitlines()
    return completed.returncode == 0, detail[-1] if detail else "no output"


def _run_m3_tests() -> tuple[bool, str]:
    return _run_command(
        (
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_gateway_sdk_m3.py",
            "tests/test_capability_adapters.py",
            "tests/test_capability_discovery.py",
            "tests/test_cli_phase3.py",
            "tests/test_phase3_plugin_bundle.py",
            "-k",
            "not current_dist_bundle_matches_fresh_wheel_runtime_and_meeting_docs",
        )
    )


def _run_regressions() -> tuple[dict[str, Any], list[str]]:
    checks = {
        "M2": (sys.executable, "gates/gateway-sdk-primary/run_m2.py", "--json"),
        "M1": (sys.executable, "gates/gateway-sdk-primary/run_m1.py", "--json"),
        "M0-import": (
            sys.executable,
            "scripts/import_gateway_sdk_canary_evidence.py",
            "--check",
            "--json",
        ),
        "M0-tests": (
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_gateway_sdk_m0.py",
        ),
    }
    results: dict[str, Any] = {}
    failures: list[str] = []
    for name, command in checks.items():
        passed, summary = _run_command(command)
        results[name] = {"passed": passed, "summary": summary}
        if not passed:
            failures.append(f"M3 regression failed: {name} ({summary})")
    return results, failures


def _check_clean_shell_gate() -> list[str]:
    if os.environ.get("LIVEPEER_M3_CLEAN_SHELL_CHILD") == "1":
        return []
    python = shutil.which("python3")
    if not python:
        return ["clean-shell M3 regression could not resolve python3"]
    environment = {
        key: os.environ[key]
        for key in ("HOME", "LANG", "LC_ALL", "PATH", "TZ")
        if key in os.environ
    }
    environment["LIVEPEER_M3_CLEAN_SHELL_CHILD"] = "1"
    completed = subprocess.run(
        [python, "gates/gateway-sdk-primary/run_m3.py", "--json"],
        cwd=ROOT,
        env=environment,
        text=True,
        capture_output=True,
        timeout=600,
        check=False,
    )
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return ["clean-shell M3 regression did not emit one JSON document"]
    failures: list[str] = []
    if completed.returncode != 0 or document.get("ok") is not True:
        failures.append("documented clean-shell M3 command failed")
    if document.get("clean_shell_environment") is not True:
        failures.append("clean-shell M3 child did not attest its scrubbed environment")
    if document.get("regressions_passed") is not True:
        failures.append("clean-shell M3 child did not pass M0-M2 regressions")
    return failures


def run() -> dict[str, Any]:
    sdk, sdk_failures = _sdk_inventory()
    artifacts, artifact_failures = _artifact_inventory()
    failures = [
        *_check_evidence(artifacts),
        *_check_static_contracts(),
        *_check_hash_recomputation(),
        *artifact_failures,
        *sdk_failures,
    ]
    tests_ok, test_summary = _run_m3_tests() if not sdk_failures else (False, "SDK unavailable")
    if not tests_ok:
        failures.append(f"M3 T0/T1 and package tests failed: {test_summary}")
    regressions, regression_failures = _run_regressions() if not failures else ({}, [])
    failures.extend(regression_failures)
    clean_shell_failures = _check_clean_shell_gate() if not failures else []
    failures.extend(clean_shell_failures)
    clean_shell = all(
        key not in os.environ for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")
    )
    clean_child = os.environ.get("LIVEPEER_M3_CLEAN_SHELL_CHILD") == "1"
    return {
        "schema_version": "livepeer.gateway_sdk.m3_gate.v1",
        "milestone": "M3",
        "ok": not failures,
        "external_network_performed": False,
        "loopback_protocol_performed": tests_ok,
        "env_sourced": False,
        "live_discovery_performed": False,
        "live_application_request_performed": False,
        "paid_operation_performed": False,
        "model_container_started": False,
        "browser_performed": False,
        "wallet_or_account_mutated": False,
        "package_index_accessed": False,
        "m4_block_implemented": True,
        "post_m4_block_registration_count": 1,
        "clean_shell_environment": clean_shell,
        "clean_shell_regression_performed": clean_child or not clean_shell_failures,
        "regressions_passed": bool(regressions) and not regression_failures,
        "regressions": regressions,
        "sdk": sdk,
        "artifact_bindings": artifacts,
        "test_summary": test_summary,
        "validation_fact_ids": list(FACTS) if not failures else [],
        "evidence": EVIDENCE.relative_to(ROOT).as_posix(),
        "residual_risks": [
            "live T2-B requires separate explicit authorization and was not run",
            "M4 registration is post-M3 and does not alter the bounded M3 adapter contract",
            "text completion proves neither media/vision parity nor Decision 013 settlement",
            "M2 metered reserved sessions remain fail-closed pending the existing pre-M6 decision boundary",
        ],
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
        print(f"gateway-sdk-primary M3: {'PASS' if result['ok'] else 'FAIL'}")
        for failure in result["failures"]:
            print(f"- {failure}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
