from __future__ import annotations

import ast
import importlib
import json
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from packaging.specifiers import SpecifierSet

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.adapters import GatewaySDKConfig
from livepeer_roboflow.capabilities.gateway_sdk import (
    DOCTOR_STATES,
    GatewaySDKConfigurationError,
    gateway_sdk_availability,
    gateway_sdk_doctor,
    resolve_gateway_sdk_config,
)
from livepeer_roboflow.cli_contract import redact
from scripts.evidence_trust import assert_secret_free

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class _Price:
    price: int
    unit: str
    currency: str = "wei"


@dataclass(frozen=True)
class _Candidate:
    app: str
    mode: str
    price_info: _Price | None = None
    url: str = "https://runner.invalid/private"
    runner_id: str = "runner-private"
    orchestrator_url: str = "https://orchestrator.invalid/private"


class _Cursor:
    def __init__(self, candidates: list[_Candidate]) -> None:
        self.candidates = tuple(candidates)
        self.next_called = False

    async def next(self) -> Any:  # pragma: no cover - any call is a test failure
        self.next_called = True
        raise AssertionError("doctor selected a runner")


class _SDK:
    def __init__(self, candidates: list[_Candidate] | None = None) -> None:
        self.parse_calls: list[str] = []
        self.selector_calls: list[dict[str, Any]] = []
        self.cursor = _Cursor(candidates or [])

    def parse_token(self, token: str) -> dict[str, Any]:
        self.parse_calls.append(token)
        return {
            "signer": "https://signer.invalid/private",
            "signer_headers": {"Authorization": "Bearer signer-secret"},
            "discovery": "https://discovery.invalid/private",
            "discovery_headers": {"X-Discovery": "discovery-secret"},
            "orchestrators": None,
        }

    async def runner_selector(self, **kwargs: Any) -> _Cursor:
        self.selector_calls.append(kwargs)
        return self.cursor


def _availability_kwargs(sdk: _SDK) -> dict[str, Any]:
    return {
        "sdk": sdk,
        "python_version": (3, 12, 0),
        "distribution_version": "1.0.0",
    }


def test_default_package_installs_stock_inference_gateway_and_dotenv() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    requirements = project["project"]["dependencies"]

    assert project["project"]["requires-python"] == ">=3.12,<3.13"
    assert "inference==1.2.11" in requirements
    assert "livepeer-gateway>=1.0,<2" in requirements
    assert "python-dotenv~=1.2.2" in requirements
    kit_versions = SpecifierSet(project["project"]["requires-python"])
    assert kit_versions.contains("3.12") is True
    assert kit_versions.contains("3.11") is False
    assert kit_versions.contains("3.10") is False
    assert "livepeer-gateway-client" not in json.dumps(project)


def test_python_311_gateway_sdk_is_explicitly_unavailable() -> None:
    availability = gateway_sdk_availability(python_version=(3, 11, 9))

    assert availability.available is False
    assert availability.python_supported is False
    assert availability.failure_code == "unsupported_python"
    assert availability.safe_summary()["kit_minimum_python"] == "3.12"
    assert availability.safe_summary()["minimum_python"] == "3.12"


def test_python_311_compatibility_evidence_is_metadata_and_syntax_simulation_only() -> None:
    """Parse product sources with the 3.11 grammar; this is not an import proof."""

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert not SpecifierSet(project["project"]["requires-python"]).contains("3.11")
    sources = sorted((ROOT / "livepeer_roboflow").rglob("*.py"))
    assert sources
    for source in sources:
        ast.parse(
            source.read_text(encoding="utf-8"),
            filename=source.relative_to(ROOT).as_posix(),
            feature_version=(3, 11),
        )


def test_composite_token_uses_only_sdk_public_parser_and_is_not_retained() -> None:
    sdk = _SDK()
    token = "opaque-token-only-the-sdk-understands"
    config = resolve_gateway_sdk_config(
        {"LIVEPEER_GATEWAY_TOKEN": token}, sdk=sdk
    )

    assert sdk.parse_calls == [token]
    assert config.source_type == "composite_sdk_token"
    assert config.signer_headers == {"Authorization": "Bearer signer-secret"}
    assert config.discovery_headers == {"X-Discovery": "discovery-secret"}
    assert token not in repr(config)
    assert token not in json.dumps(config.safe_summary())
    assert config.safe_summary()["expansion_persisted"] is False


def test_composite_token_allows_operator_orchestrator_overlay() -> None:
    class _TokenOrchestratorsSDK(_SDK):
        def parse_token(self, token: str) -> dict[str, Any]:
            parsed = super().parse_token(token)
            parsed["orchestrators"] = ["https://token-orch.invalid/private"]
            return parsed

    sdk = _TokenOrchestratorsSDK()
    token = "opaque-composite-secret"
    config = resolve_gateway_sdk_config(
        {
            "LIVEPEER_GATEWAY_TOKEN": token,
            "LIVEPEER_GATEWAY_ORCHESTRATORS": (
                "https://operator-a.invalid/private,"
                "https://operator-b.invalid/private"
            ),
        },
        sdk=sdk,
    )

    assert sdk.parse_calls == [token]
    assert config.source_type == "composite_sdk_token"
    assert config.orchestrators == (
        "https://operator-a.invalid/private",
        "https://operator-b.invalid/private",
    )
    assert config.safe_summary()["orchestrator_count"] == 2
    serialized = json.dumps(config.safe_summary())
    assert token not in serialized
    assert "token-orch.invalid" not in serialized
    assert "operator-a.invalid" not in serialized


def test_official_composite_token_may_return_no_signer_headers() -> None:
    class _NoSignerHeadersSDK(_SDK):
        def parse_token(self, token: str) -> dict[str, Any]:
            parsed = super().parse_token(token)
            parsed["signer_headers"] = None
            return parsed

    sdk = _NoSignerHeadersSDK()
    resolved = resolve_gateway_sdk_config(
        {"LIVEPEER_GATEWAY_TOKEN": "opaque"}, sdk=sdk
    )
    config = GatewaySDKConfig.from_env(
        {"LIVEPEER_GATEWAY_TOKEN": "opaque"}, sdk=sdk
    )

    assert resolved.signer_headers == {}
    assert resolved.safe_summary()["signer_header_count"] == 0
    assert config.signer_headers == {}
    assert config.source_type == "composite_sdk_token"
    assert "opaque" not in repr(config)


def test_decomposed_headers_remain_in_separate_trust_domains() -> None:
    config = resolve_gateway_sdk_config(
        {
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": json.dumps(
                {"Authorization": "Bearer signer-only"}
            ),
            "LIVEPEER_GATEWAY_DISCOVERY_URL": "https://discovery.invalid",
            "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON": json.dumps(
                {"X-Discovery": "discovery-only"}
            ),
            "LIVEPEER_GATEWAY_ORCHESTRATORS": "https://orch.invalid",
        }
    )

    assert config.source_type == "decomposed"
    assert config.signer_headers == {"Authorization": "Bearer signer-only"}
    assert config.discovery_headers == {"X-Discovery": "discovery-only"}
    assert config.orchestrators == ("https://orch.invalid",)


@pytest.mark.parametrize(
    ("environ", "code"),
    [
        (
            {
                "LIVEPEER_GATEWAY_TOKEN": "opaque",
                "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            },
            "configuration_sources_conflict",
        ),
        (
            {
                "LIVEPEER_GATEWAY_TOKEN": "opaque",
                "LIVEPEER_SIGNER": "https://signer.invalid",
            },
            "configuration_sources_conflict",
        ),
        (
            {
                "LIVEPEER_GATEWAY_TOKEN": "opaque",
                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                    '{"Authorization":"Bearer signer-secret"}'
                ),
            },
            "configuration_sources_conflict",
        ),
        (
            {
                "LIVEPEER_GATEWAY_TOKEN": "opaque",
                "LIVEPEER_GATEWAY_DISCOVERY_URL": "https://discovery.invalid",
            },
            "configuration_sources_conflict",
        ),
        (
            {
                "LIVEPEER_GATEWAY_TOKEN": "opaque",
                "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON": (
                    '{"X-Discovery":"discovery-secret"}'
                ),
            },
            "configuration_sources_conflict",
        ),
        (
            {
                "LIVEPEER_GATEWAY_SIGNER_URL": "https://one.invalid",
                "LIVEPEER_SIGNER": "https://two.invalid",
                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": "{}",
            },
            "signer_url_alias_conflict",
        ),
        (
            {
                "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{"Authorization": 7}',
            },
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON_not_string_mapping",
        ),
        (
            {
                "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{"Authorization":"x"}',
                "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON": '{"X-Test":"y"}',
            },
            "discovery_headers_require_discovery_url",
        ),
    ],
)
def test_configuration_conflicts_and_invalid_trust_boundaries_fail_closed(
    environ: dict[str, str], code: str
) -> None:
    sdk = _SDK()
    with pytest.raises(GatewaySDKConfigurationError, match=code):
        resolve_gateway_sdk_config(environ, sdk=sdk)
    if code == "configuration_sources_conflict":
        assert sdk.parse_calls == []


def test_nested_redaction_covers_decoded_values_and_headers() -> None:
    sdk = _SDK()
    token = "opaque-composite-secret"
    config = resolve_gateway_sdk_config(
        {"LIVEPEER_GATEWAY_TOKEN": token}, sdk=sdk
    )
    unsafe = {
        "exception": {
            "trace": [
                config.signer_url,
                {"detail": "Bearer signer-secret at discovery-secret"},
            ],
            "payment_headers": {"X-Payment": "payment-secret"},
        }
    }
    safe = redact(
        unsafe,
        secret_values=(token, "payment-secret", *config.secret_values()),
    )
    serialized = json.dumps(safe)
    for secret in (
        token,
        "signer.invalid",
        "signer-secret",
        "discovery-secret",
        "payment-secret",
    ):
        assert secret not in serialized


def test_doctor_state_contract_is_complete_and_default_is_local_only() -> None:
    assert DOCTOR_STATES == (
        "not_configured",
        "configured_unverified",
        "discovery_ready",
        "execution_ready",
        "externally_blocked",
    )
    sdk = _SDK()
    not_configured = gateway_sdk_doctor({}, **_availability_kwargs(sdk))
    configured = gateway_sdk_doctor(
        {"LIVEPEER_GATEWAY_TOKEN": "opaque"},
        **_availability_kwargs(sdk),
    )

    assert not_configured["state"] == "not_configured"
    assert configured["state"] == "configured_unverified"
    assert configured["ok"] is True
    assert configured["network_discovery_performed"] is False
    assert configured["application_request_performed"] is False
    assert configured["paid_side_effect"] is False
    assert sdk.selector_calls == []


@pytest.mark.parametrize(
    ("candidate", "state"),
    [
        (_Candidate(app="echo", mode="single-shot"), "externally_blocked"),
        (
            _Candidate(
                app="echo", mode="single-shot", price_info=_Price(1, "seconds")
            ),
            "execution_ready",
        ),
    ],
)
def test_doctor_network_discovery_is_read_only_and_reports_readiness(
    candidate: _Candidate, state: str
) -> None:
    sdk = _SDK([candidate])
    result = gateway_sdk_doctor(
        {"LIVEPEER_GATEWAY_TOKEN": "opaque"},
        network_discovery=True,
        application="echo",
        timeout=1.0,
        **_availability_kwargs(sdk),
    )

    assert result["state"] == state
    assert result["network_discovery_performed"] is True
    assert result["application_request_performed"] is False
    assert result["paid_side_effect"] is False
    assert result["execution_verified"] is False
    assert sdk.cursor.next_called is False
    assert sdk.selector_calls[0]["signer_headers"] == {
        "Authorization": "Bearer signer-secret"
    }
    assert sdk.selector_calls[0]["discovery_headers"] == {
        "X-Discovery": "discovery-secret"
    }


def test_doctor_composite_token_with_operator_route_is_read_only_and_sanitized() -> None:
    class _TokenOrchestratorsSDK(_SDK):
        def parse_token(self, token: str) -> dict[str, Any]:
            parsed = super().parse_token(token)
            parsed["orchestrators"] = ["https://token-orch.invalid/private"]
            return parsed

    sdk = _TokenOrchestratorsSDK(
        [
            _Candidate(
                app="rembg-bg-remove",
                mode="single-shot",
                price_info=_Price(6, "seconds"),
            )
        ]
    )
    token = "opaque-composite-secret"
    result = gateway_sdk_doctor(
        {
            "LIVEPEER_GATEWAY_TOKEN": token,
            "LIVEPEER_GATEWAY_ORCHESTRATORS": "https://operator-orch.invalid/private",
        },
        network_discovery=True,
        application="rembg-bg-remove",
        timeout=1.0,
        **_availability_kwargs(sdk),
    )

    assert result["state"] == "execution_ready"
    assert result["network_discovery_performed"] is True
    assert result["application_request_performed"] is False
    assert result["paid_side_effect"] is False
    assert result["execution_verified"] is False
    assert sdk.cursor.next_called is False
    assert sdk.selector_calls[0]["orchestrators"] == [
        "https://operator-orch.invalid/private"
    ]
    serialized = json.dumps(result)
    for secret in (
        token,
        "signer.invalid",
        "signer-secret",
        "discovery.invalid",
        "discovery-secret",
        "token-orch.invalid",
        "operator-orch.invalid",
    ):
        assert secret not in serialized


def test_doctor_python_blocker_is_prominent_without_configuration() -> None:
    result = gateway_sdk_doctor(
        {},
        python_version=(3, 11, 9),
    )

    assert result["state"] == "externally_blocked"
    assert result["configuration"]["source_type"] == "none"
    assert result["failure"]["code"] == "unsupported_python"
    assert result["failure"]["may_have_been_charged"] is False
    assert "Python 3.12" in result["suggested_fix"]


def test_doctor_missing_sdk_is_prominent_without_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway_module = importlib.import_module(
        "livepeer_roboflow.capabilities.gateway_sdk"
    )

    def missing_distribution(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(
        gateway_module.importlib.metadata,
        "version",
        missing_distribution,
    )
    result = gateway_sdk_doctor({}, python_version=(3, 12, 3))

    assert result["state"] == "externally_blocked"
    assert result["configuration"]["source_type"] == "none"
    assert result["failure"]["code"] == "sdk_unavailable"
    assert "Install the gateway extra" in result["suggested_fix"]


def test_doctor_signer_origin_discovery_uses_only_signer_headers() -> None:
    sdk = _SDK([_Candidate(app="echo", mode="single-shot")])
    result = gateway_sdk_doctor(
        {
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid/private",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                '{"Authorization":"Bearer signer-only"}'
            ),
        },
        network_discovery=True,
        application="echo",
        timeout=1.0,
        **_availability_kwargs(sdk),
    )

    # With no explicit discovery URL, the official SDK alone derives the
    # signer-origin /discover-orchestrators route. Product code supplies no
    # independent discovery origin or discovery headers.
    assert result["state"] == "externally_blocked"
    assert sdk.selector_calls == [
        {
            "signer_url": "https://signer.invalid/private",
            "signer_headers": {"Authorization": "Bearer signer-only"},
            "discovery_url": None,
            "discovery_headers": None,
            "app": "echo",
            "timeout": 1.0,
        }
    ]
    assert result["application_request_performed"] is False
    assert sdk.cursor.next_called is False


def test_cli_gateway_doctor_requires_explicit_network_option(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[bool] = []

    def fake_doctor(environ: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(bool(kwargs["network_discovery"]))
        return {
            "provider": "gateway_sdk",
            "state": "configured_unverified",
            "ok": True,
            "configuration": {
                "source_type": "composite_sdk_token",
                "signer_endpoint_present": True,
                "signer_header_count": 1,
                "values_emitted": False,
            },
            "network_discovery_performed": bool(kwargs["network_discovery"]),
            "application_request_performed": False,
            "paid_side_effect": False,
        }

    monkeypatch.setattr(cli, "gateway_sdk_doctor", fake_doctor)
    rc = cli.main(["doctor", "--provider", "gateway_sdk", "--json"])
    payload = json.loads(capsys.readouterr().out)
    rc_network = cli.main(
        [
            "doctor",
            "--provider",
            "gateway_sdk",
            "--network-discovery",
            "--json",
        ]
    )
    payload_network = json.loads(capsys.readouterr().out)

    assert rc == rc_network == 0
    assert calls == [False, True]
    assert payload["result"]["state"] == "configured_unverified"
    assert payload["result"]["gateway_sdk"]["configuration"][
        "signer_endpoint_present"
    ] is True
    assert payload_network["result"]["gateway_sdk"][
        "network_discovery_performed"
    ] is True
    assert payload_network["result"]["gateway_sdk"]["paid_side_effect"] is False


def test_m1_evidence_is_recursive_secret_free_and_repo_relative() -> None:
    evidence_root = ROOT / "gates" / "gateway-sdk-primary" / "evidence"
    for name in ("m1-validation.json", "m1-clean-install.json"):
        value = json.loads((evidence_root / name).read_text(encoding="utf-8"))
        assert_secret_free(value, name)
        serialized = json.dumps(value)
        assert "/tmp/" not in serialized
        assert "/home/" not in serialized
