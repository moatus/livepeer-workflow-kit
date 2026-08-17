from __future__ import annotations

import argparse
import asyncio
import base64
import copy
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts.evidence_trust import EvidenceTrustError, assert_secret_free
from scripts.import_gateway_sdk_canary_evidence import (
    CanaryEvidenceError,
    build_evidence,
    check_evidence,
    load_source,
)
from scripts.probe_gateway_sdk import (
    CANARY_APPLICATION,
    CANARY_CONFIRMATION,
    InspectorError,
    _validate_paid_canary_guard,
    local_inspection,
    read_only_discovery,
    resolve_config,
)

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "gates"
    / "gateway-sdk-primary"
    / "fixtures"
    / "prior-canary.sanitized.json"
)
EVIDENCE = (
    ROOT
    / "gates"
    / "gateway-sdk-primary"
    / "evidence"
    / "m0-sdk-canary.json"
)
INSPECTION_EVIDENCE = (
    ROOT
    / "gates"
    / "gateway-sdk-primary"
    / "evidence"
    / "m0-sdk-inspection.json"
)
SCHEMA = ROOT / "schemas" / "evidence" / "gateway_sdk_canary.v1.json"
INSPECTION_SCHEMA = (
    ROOT / "schemas" / "evidence" / "gateway_sdk_inspection.v1.json"
)
INSPECTOR = ROOT / "scripts" / "probe_gateway_sdk.py"


@dataclass(frozen=True)
class _Price:
    price: str
    currency: str
    unit: str


@dataclass(frozen=True)
class _Candidate:
    url: str
    orchestrator_url: str
    app: str
    mode: str
    price_info: _Price
    raw: dict[str, Any]


class _Cursor:
    def __init__(self, candidates: list[_Candidate]) -> None:
        self.candidates = tuple(candidates)
        self.next_called = False

    async def next(self) -> Any:  # pragma: no cover - a call is a test failure
        self.next_called = True
        raise AssertionError("read-only discovery called cursor.next()")


class _FakeSDK:
    LiveRunnerCallResult = type("LiveRunnerCallResult", (), {})
    LiveRunnerInstance = type("LiveRunnerInstance", (), {})
    LiveRunnerSession = type("LiveRunnerSession", (), {})

    def __init__(self) -> None:
        self.parse_calls: list[str] = []
        self.selector_calls: list[dict[str, Any]] = []
        self.cursor = _Cursor(
            [
                _Candidate(
                    url="https://runner.invalid/private-route",
                    orchestrator_url="https://orchestrator.invalid/private-route",
                    app=CANARY_APPLICATION,
                    mode="single-shot",
                    price_info=_Price(
                        price="50170360905", currency="wei", unit="seconds"
                    ),
                    raw={"Authorization": "Bearer raw-discovery-secret"},
                )
            ]
        )

    def parse_token(self, value: str) -> dict[str, Any]:
        self.parse_calls.append(value)
        return {
            "signer": "https://signer.invalid/private-route",
            "signer_headers": {"Authorization": "Bearer signer-secret-value"},
            "discovery": "https://discovery.invalid/private-route",
            "discovery_headers": {"X-Discovery": "discovery-secret-value"},
            "orchestrators": None,
        }

    async def discover_runners(self, **kwargs: Any) -> list[Any]:
        raise AssertionError("runner_selector is the expected public boundary")

    async def runner_selector(self, **kwargs: Any) -> _Cursor:
        self.selector_calls.append(kwargs)
        return self.cursor

    async def call_runner(self, **kwargs: Any) -> Any:
        raise AssertionError("read-only path called a runner")

    async def reserve_session(self, **kwargs: Any) -> Any:
        raise AssertionError("read-only path reserved a session")


def _composite_token() -> str:
    return base64.b64encode(b'{"fixture":"not-decoded-by-product"}').decode()


def test_local_inspection_parses_composite_token_without_emitting_values() -> None:
    sdk = _FakeSDK()
    token = _composite_token()
    report, loaded, config = local_inspection(
        environ={"LIVEPEER_GATEWAY_TOKEN": token}, sdk=sdk
    )

    assert report["ok"] is True
    assert loaded is sdk
    assert config is not None
    assert sdk.parse_calls == [token]
    assert report["configuration"] == {
        "source_type": "composite_sdk_token",
        "configuration_fields_present": ["LIVEPEER_GATEWAY_TOKEN"],
        "signer_endpoint_present": True,
        "signer_header_count": 1,
        "discovery_endpoint_present": True,
        "discovery_header_count": 1,
        "orchestrator_count": 0,
        "values_emitted": False,
    }
    serialized = json.dumps(report, sort_keys=True)
    for forbidden in (
        token,
        "signer.invalid",
        "discovery.invalid",
        "signer-secret-value",
        "discovery-secret-value",
    ):
        assert forbidden not in serialized
    assert report["network_performed"] is False
    assert report["application_request_performed"] is False
    assert report["paid_operation_performed"] is False
    assert_secret_free(report, "test local inspection")


def test_read_only_discovery_never_selects_or_calls_candidate() -> None:
    sdk = _FakeSDK()
    config = resolve_config(sdk, {"LIVEPEER_GATEWAY_TOKEN": _composite_token()})

    report = asyncio.run(
        read_only_discovery(
            sdk,
            config,
            application=CANARY_APPLICATION,
            timeout=1.0,
        )
    )

    assert report["ok"] is True
    assert report["candidate_count"] == 1
    assert report["expected_application_found"] is True
    assert report["application_request_performed"] is False
    assert report["paid_operation_performed"] is False
    assert sdk.cursor.next_called is False
    assert len(sdk.selector_calls) == 1
    selector = sdk.selector_calls[0]
    assert selector["signer_headers"] == {
        "Authorization": "Bearer signer-secret-value"
    }
    assert selector["discovery_headers"] == {
        "X-Discovery": "discovery-secret-value"
    }
    serialized = json.dumps(report, sort_keys=True)
    for forbidden in (
        "runner.invalid",
        "orchestrator.invalid",
        "raw-discovery-secret",
        "signer-secret-value",
        "discovery-secret-value",
    ):
        assert forbidden not in serialized
    candidate = report["candidates"][0]
    assert len(candidate["runner_identity_hash"]) == 64
    assert len(candidate["orchestrator_identity_hash"]) == 64
    assert_secret_free(report, "test discovery report")


def test_decomposed_discovery_headers_remain_separate_from_signer_headers() -> None:
    sdk = _FakeSDK()
    config = resolve_config(
        sdk,
        {
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": json.dumps(
                {"Authorization": "Bearer signer-only-value"}
            ),
            "LIVEPEER_GATEWAY_DISCOVERY_URL": "https://discovery.invalid",
            "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON": json.dumps(
                {"X-Discovery": "discovery-only-value"}
            ),
        },
    )
    asyncio.run(
        read_only_discovery(
            sdk,
            config,
            application=CANARY_APPLICATION,
            timeout=1.0,
        )
    )
    selector = sdk.selector_calls[0]
    assert selector["signer_headers"] == {
        "Authorization": "Bearer signer-only-value"
    }
    assert selector["discovery_headers"] == {
        "X-Discovery": "discovery-only-value"
    }


def test_inspector_rejects_mixed_composite_and_decomposed_sources() -> None:
    with pytest.raises(InspectorError, match="configuration_sources_conflict"):
        resolve_config(
            _FakeSDK(),
            {
                "LIVEPEER_GATEWAY_TOKEN": _composite_token(),
                "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            },
        )


@pytest.mark.parametrize(
    ("confirmation", "application", "ceiling", "code"),
    [
        ("", CANARY_APPLICATION, 0.01, "paid_canary_confirmation_missing"),
        (
            CANARY_CONFIRMATION,
            "some/other-app",
            0.01,
            "paid_canary_application_mismatch",
        ),
        (
            CANARY_CONFIRMATION,
            CANARY_APPLICATION,
            0.02,
            "paid_canary_budget_invalid",
        ),
    ],
)
def test_paid_canary_mode_fails_closed_before_sdk_call(
    confirmation: str,
    application: str,
    ceiling: float,
    code: str,
) -> None:
    args = argparse.Namespace(
        confirm_paid_canary=confirmation,
        application=application,
        max_cost_usd=ceiling,
    )
    with pytest.raises(InspectorError, match=code):
        _validate_paid_canary_guard(args)


def test_default_script_is_local_only_and_secret_free() -> None:
    env = dict(os.environ)
    for name in tuple(env):
        if name.startswith("LIVEPEER_GATEWAY_") or name == "LIVEPEER_SIGNER":
            env.pop(name)
    completed = subprocess.run(
        [sys.executable, str(INSPECTOR), "--json"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode in {0, 1}
    report = json.loads(completed.stdout)
    assert report["mode"] == "inspect"
    assert report["network_performed"] is False
    assert report["application_request_performed"] is False
    assert report["paid_operation_performed"] is False
    assert_secret_free(report, "default inspector subprocess")


def test_prior_canary_evidence_is_deterministic_and_scope_limited() -> None:
    source = load_source(SOURCE)
    expected = build_evidence(source)
    actual = json.loads(EVIDENCE.read_text(encoding="utf-8"))

    assert actual == expected
    assert actual["payment_evidence_class"] == "functional_sdk_payment"
    assert actual["decision_013_verified"] is False
    assert actual["scope"] == {
        "classification": "functional_sdk_transport_evidence",
        "workflow_kit_provider_proven": False,
        "media_capability_proven": False,
        "image_first_vision_proven": False,
        "decision_013_receipt_proven": False,
        "persistent_session_cleanup_proven": False,
    }
    assert actual["captured_at"] is None
    assert actual["runner_identity_hash"] is None
    assert actual["orchestrator_identity_hash"] is None
    assert "Reply with OK." not in json.dumps(actual)
    assert '"OK"' not in json.dumps(actual)
    assert_secret_free(actual, "checked-in gateway SDK evidence")


def test_prior_canary_evidence_check_returns_resolvable_fact_ids() -> None:
    result = check_evidence(SOURCE, EVIDENCE)
    assert result["ok"] is True
    assert result["network_performed"] is False
    assert result["paid_operation_performed"] is False
    assert result["validation_fact_ids"] == [
        "SDK-M0-ENV-001",
        "SDK-M0-DISCOVERY-001",
        "SDK-M0-BOUNDS-001",
        "SDK-M0-LIFECYCLE-001",
        "SDK-M0-SANITIZATION-001",
        "SDK-M0-SCOPE-001",
    ]


def test_evidence_schema_validates_checked_in_document() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(evidence)

    inspection_schema = json.loads(INSPECTION_SCHEMA.read_text(encoding="utf-8"))
    inspection = json.loads(INSPECTION_EVIDENCE.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(inspection_schema).validate(inspection)


def test_read_only_inspection_evidence_proves_no_execution_or_payment() -> None:
    evidence = json.loads(INSPECTION_EVIDENCE.read_text(encoding="utf-8"))
    assert evidence["evidence_class"] == "read_only_sdk_discovery"
    assert evidence["expected_application_found"] is True
    assert evidence["candidate_count"] == len(evidence["candidates"]) == 2
    assert evidence["application_request_performed"] is False
    assert evidence["paid_operation_performed"] is False
    assert evidence["inventory"]["sdk"] == {
        "distribution": "livepeer-gateway",
        "importable": True,
        "installed": True,
        "requires_python": ">=3.12",
        "supported_range": ">=1.0,<2",
        "version": "1.0.0",
    }
    assert [row["id"] for row in evidence["validation_facts"]] == [
        "SDK-M0-INSTALLED-001",
        "SDK-M0-READONLY-DISCOVERY-001",
        "SDK-M0-NO-EXECUTION-001",
    ]
    serialized = json.dumps(evidence, sort_keys=True)
    assert "https://" not in serialized
    assert "Authorization" not in serialized
    assert_secret_free(evidence, "checked-in read-only SDK inspection")


def test_importer_rejects_recursive_secret_and_unknown_fields() -> None:
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    secret_source = copy.deepcopy(source)
    secret_source["request"]["prompt"] = "Authorization: Bearer abcdefghijklmnop"
    with pytest.raises(CanaryEvidenceError, match="credential-shaped material"):
        build_evidence(secret_source)

    unknown_source = copy.deepcopy(source)
    unknown_source["provider_lifecycle"]["runner_url"] = "https://runner.invalid"
    with pytest.raises(CanaryEvidenceError, match="fields_mismatch"):
        build_evidence(unknown_source)


def test_recursive_secret_scan_covers_all_m0_json_artifacts() -> None:
    for path in (
        SOURCE,
        EVIDENCE,
        INSPECTION_EVIDENCE,
        SCHEMA,
        INSPECTION_SCHEMA,
    ):
        value = json.loads(path.read_text(encoding="utf-8"))
        try:
            assert_secret_free(value, str(path.relative_to(ROOT)))
        except EvidenceTrustError as exc:  # pragma: no cover - clearer failure
            pytest.fail(str(exc))
