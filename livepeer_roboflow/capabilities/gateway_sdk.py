"""Safe configuration and diagnostics for the official Gateway SDK.

This module owns the M1 boundary only: dependency availability, credential
origin resolution, redaction inputs, and read-only diagnostics.  It does not
own runner calls, reservations, payment, or capability profiles.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.metadata
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit

SDK_DISTRIBUTION = "livepeer-gateway"
SDK_IMPORT = "livepeer_gateway"
SDK_SUPPORTED_RANGE = ">=1.0,<2"
KIT_MINIMUM_PYTHON = (3, 12)
SDK_MINIMUM_PYTHON = (3, 12)

GATEWAY_TOKEN_ENV = "LIVEPEER_GATEWAY_TOKEN"
GATEWAY_SIGNER_URL_ENV = "LIVEPEER_GATEWAY_SIGNER_URL"
GATEWAY_SIGNER_URL_COMPAT_ENV = "LIVEPEER_SIGNER"
GATEWAY_SIGNER_HEADERS_ENV = "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON"
GATEWAY_DISCOVERY_URL_ENV = "LIVEPEER_GATEWAY_DISCOVERY_URL"
GATEWAY_DISCOVERY_HEADERS_ENV = "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON"
GATEWAY_ORCHESTRATORS_ENV = "LIVEPEER_GATEWAY_ORCHESTRATORS"

GATEWAY_CONFIGURATION_ENVS = (
    GATEWAY_TOKEN_ENV,
    GATEWAY_SIGNER_URL_ENV,
    GATEWAY_SIGNER_URL_COMPAT_ENV,
    GATEWAY_SIGNER_HEADERS_ENV,
    GATEWAY_DISCOVERY_URL_ENV,
    GATEWAY_DISCOVERY_HEADERS_ENV,
    GATEWAY_ORCHESTRATORS_ENV,
)

DOCTOR_STATES = (
    "not_configured",
    "configured_unverified",
    "discovery_ready",
    "execution_ready",
    "externally_blocked",
)

READ_ONLY_ROUTE_SOURCE = "live_sdk_read_only_discovery"
READ_ONLY_ROUTE_KIND = "read_only_route_discovery"
GATEWAY_CANDIDATE_IDENTITY_SCHEMA = "livepeer.gateway_sdk.candidate_identity.v1"
GATEWAY_ELIGIBLE_CANDIDATE_SET_SCHEMA = (
    "livepeer.gateway_sdk.eligible_candidate_set.v1"
)
GATEWAY_MINIMUM_PRICE_SELECTION_POLICY = (
    "livepeer.gateway_sdk.minimum_price_identity_hash.v1"
)
GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER = (
    "url",
    "application",
    "execution_mode",
    "price.value",
    "price.currency",
    "price.unit",
    "runner_id",
    "orchestrator_url",
)
_MAX_PRICE_DIGITS = 78
_GATEWAY_PRICE_PADDING_NUMERATOR = 1012
_GATEWAY_PRICE_PADDING_DENOMINATOR = 1000


class GatewaySDKConfigurationError(ValueError):
    """Stable, secret-free configuration failure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def gateway_padded_wei_ceiling(price_wei: int, worst_case_units: int) -> int:
    """Return D019's exact padded-per-unit ceiling times bounded units."""

    if (
        type(price_wei) is not int
        or price_wei < 0
        or type(worst_case_units) is not int
        or worst_case_units <= 0
    ):
        raise GatewaySDKConfigurationError("native_budget_integer_invalid")
    padded_per_unit = (
        price_wei * _GATEWAY_PRICE_PADDING_NUMERATOR
        + _GATEWAY_PRICE_PADDING_DENOMINATOR
        - 1
    ) // _GATEWAY_PRICE_PADDING_DENOMINATOR
    return padded_per_unit * worst_case_units


@dataclass(frozen=True)
class GatewaySDKAvailability:
    available: bool
    python_supported: bool
    sdk_installed: bool
    sdk_version: Optional[str]
    sdk_version_supported: bool
    failure_code: Optional[str]

    def safe_summary(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "python_supported": self.python_supported,
            "kit_minimum_python": "3.12",
            "minimum_python": "3.12",
            "sdk_distribution": SDK_DISTRIBUTION,
            "sdk_supported_range": SDK_SUPPORTED_RANGE,
            "sdk_installed": self.sdk_installed,
            "sdk_version": self.sdk_version,
            "sdk_version_supported": self.sdk_version_supported,
            "failure_code": self.failure_code,
        }


@dataclass(frozen=True, repr=False)
class ResolvedGatewaySDKConfig:
    """Credential expansion retained in memory for the process lifetime only.

    ``LIVEPEER_GATEWAY_ORCHESTRATORS`` is an operator routing overlay rather
    than a credential origin.  When it is present with a composite SDK token,
    the explicit environment route overrides any orchestrator list parsed from
    the token.
    """

    source_type: str
    signer_url: str
    signer_headers: Mapping[str, str]
    discovery_url: str = ""
    discovery_headers: Mapping[str, str] = field(default_factory=dict)
    orchestrators: tuple[str, ...] = ()
    fields_present: tuple[str, ...] = ()

    def safe_summary(self) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "configuration_fields_present": list(self.fields_present),
            "signer_endpoint_present": bool(self.signer_url),
            "signer_header_count": len(self.signer_headers),
            "discovery_endpoint_present": bool(self.discovery_url),
            "discovery_header_count": len(self.discovery_headers),
            "orchestrator_count": len(self.orchestrators),
            "values_emitted": False,
            "expansion_persisted": False,
        }

    def secret_values(self) -> tuple[str, ...]:
        values = [self.signer_url, self.discovery_url, *self.orchestrators]
        values.extend(self.signer_headers.values())
        values.extend(self.discovery_headers.values())
        for header_value in (*self.signer_headers.values(), *self.discovery_headers.values()):
            scheme, separator, credential = header_value.partition(" ")
            if separator and scheme.lower() == "bearer" and credential:
                values.append(credential)
        return tuple(dict.fromkeys(value for value in values if value))


def gateway_configuration_fields_present(
    environ: Mapping[str, str],
) -> tuple[str, ...]:
    return tuple(
        name for name in GATEWAY_CONFIGURATION_ENVS if str(environ.get(name) or "")
    )


def gateway_sdk_availability(
    *,
    python_version: Optional[Sequence[int]] = None,
    distribution_version: Optional[str] = None,
    sdk: Any = None,
) -> GatewaySDKAvailability:
    version_tuple = tuple(python_version or sys.version_info[:3])
    if version_tuple[:2] < SDK_MINIMUM_PYTHON:
        return GatewaySDKAvailability(
            available=False,
            python_supported=False,
            sdk_installed=False,
            sdk_version=None,
            sdk_version_supported=False,
            failure_code="unsupported_python",
        )

    version = distribution_version
    if version is None:
        try:
            version = importlib.metadata.version(SDK_DISTRIBUTION)
        except importlib.metadata.PackageNotFoundError:
            if sdk is None:
                return GatewaySDKAvailability(
                    available=False,
                    python_supported=True,
                    sdk_installed=False,
                    sdk_version=None,
                    sdk_version_supported=False,
                    failure_code="sdk_unavailable",
                )
            version = "1.0.0"
    supported = _major_version(version) == 1
    if not supported:
        return GatewaySDKAvailability(
            available=False,
            python_supported=True,
            sdk_installed=True,
            sdk_version=version,
            sdk_version_supported=False,
            failure_code="sdk_incompatible",
        )
    try:
        loaded = sdk if sdk is not None else importlib.import_module(SDK_IMPORT)
    except Exception:
        return GatewaySDKAvailability(
            available=False,
            python_supported=True,
            sdk_installed=True,
            sdk_version=version,
            sdk_version_supported=True,
            failure_code="sdk_unavailable",
        )
    required = ("parse_token", "runner_selector")
    if any(not callable(getattr(loaded, name, None)) for name in required):
        return GatewaySDKAvailability(
            available=False,
            python_supported=True,
            sdk_installed=True,
            sdk_version=version,
            sdk_version_supported=True,
            failure_code="sdk_public_api_incomplete",
        )
    return GatewaySDKAvailability(
        available=True,
        python_supported=True,
        sdk_installed=True,
        sdk_version=version,
        sdk_version_supported=True,
        failure_code=None,
    )


def load_gateway_sdk() -> Any:
    availability = gateway_sdk_availability()
    if not availability.available:
        raise GatewaySDKConfigurationError(availability.failure_code or "sdk_unavailable")
    return importlib.import_module(SDK_IMPORT)


def resolve_gateway_sdk_config(
    environ: Mapping[str, str],
    *,
    sdk: Any = None,
) -> ResolvedGatewaySDKConfig:
    """Resolve exactly one credential origin through public SDK APIs.

    Composite tokens are never decoded by product code and are not retained in
    the returned object.  Parser failures are reduced to stable codes so SDK
    exception text cannot leak token-decoded values.
    """

    fields_present = gateway_configuration_fields_present(environ)
    token = str(environ.get(GATEWAY_TOKEN_ENV) or "")
    env_orchestrators = _comma_separated_urls(
        str(environ.get(GATEWAY_ORCHESTRATORS_ENV) or "")
    )
    decomposed_fields = tuple(
        name
        for name in fields_present
        if name not in {GATEWAY_TOKEN_ENV, GATEWAY_ORCHESTRATORS_ENV}
    )
    if token and decomposed_fields:
        raise GatewaySDKConfigurationError("configuration_sources_conflict")
    if not fields_present:
        raise GatewaySDKConfigurationError("configuration_not_present")

    if token:
        loaded_sdk = sdk if sdk is not None else load_gateway_sdk()
        parser = getattr(loaded_sdk, "parse_token", None)
        if not callable(parser):
            raise GatewaySDKConfigurationError("sdk_public_api_incomplete")
        try:
            parsed = parser(token)
        except Exception:
            raise GatewaySDKConfigurationError("composite_token_invalid") from None
        if not isinstance(parsed, Mapping):
            raise GatewaySDKConfigurationError("sdk_token_parse_result_invalid")
        signer_url = _required_url(parsed.get("signer"), "token_signer_missing")
        signer_headers = _optional_string_mapping(
            parsed.get("signer_headers"), "token_signer_headers_invalid"
        )
        discovery_url = _optional_url(
            parsed.get("discovery"), "token_discovery_invalid"
        )
        discovery_headers = _optional_string_mapping(
            parsed.get("discovery_headers"), "token_discovery_headers_invalid"
        )
        orchestrators = _string_sequence(
            parsed.get("orchestrators"), "token_orchestrators_invalid"
        )
        if env_orchestrators:
            orchestrators = env_orchestrators
        source_type = "composite_sdk_token"
    else:
        primary_signer = str(environ.get(GATEWAY_SIGNER_URL_ENV) or "").strip()
        alias_signer = str(environ.get(GATEWAY_SIGNER_URL_COMPAT_ENV) or "").strip()
        if primary_signer and alias_signer:
            raise GatewaySDKConfigurationError("signer_url_alias_conflict")
        signer_url = _required_url(
            primary_signer or alias_signer,
            f"{GATEWAY_SIGNER_URL_ENV}_missing",
        )
        signer_headers = _parse_header_json(
            str(environ.get(GATEWAY_SIGNER_HEADERS_ENV) or ""),
            GATEWAY_SIGNER_HEADERS_ENV,
            required=True,
        )
        discovery_url = _optional_url(
            environ.get(GATEWAY_DISCOVERY_URL_ENV),
            f"{GATEWAY_DISCOVERY_URL_ENV}_invalid",
        )
        discovery_headers = _parse_header_json(
            str(environ.get(GATEWAY_DISCOVERY_HEADERS_ENV) or ""),
            GATEWAY_DISCOVERY_HEADERS_ENV,
            required=False,
        )
        orchestrators = env_orchestrators
        source_type = "decomposed"

    if discovery_headers and not discovery_url:
        raise GatewaySDKConfigurationError("discovery_headers_require_discovery_url")
    return ResolvedGatewaySDKConfig(
        source_type=source_type,
        signer_url=signer_url,
        signer_headers=dict(signer_headers),
        discovery_url=discovery_url,
        discovery_headers=dict(discovery_headers),
        orchestrators=orchestrators,
        fields_present=fields_present,
    )


def gateway_sdk_configured(
    environ: Mapping[str, str],
    *,
    sdk: Any = None,
    python_version: Optional[Sequence[int]] = None,
    distribution_version: Optional[str] = None,
) -> bool:
    availability = gateway_sdk_availability(
        python_version=python_version,
        distribution_version=distribution_version,
        sdk=sdk,
    )
    if not availability.available:
        return False
    try:
        resolve_gateway_sdk_config(environ, sdk=sdk)
    except GatewaySDKConfigurationError:
        return False
    return True


def gateway_sdk_doctor(
    environ: Mapping[str, str],
    *,
    network_discovery: bool = False,
    application: Optional[str] = None,
    timeout: float = 5.0,
    sdk: Any = None,
    python_version: Optional[Sequence[int]] = None,
    distribution_version: Optional[str] = None,
    clock: Any = None,
    target_execution_mode: str = "single_shot",
    reviewed_application: Optional[str] = None,
) -> dict[str, Any]:
    """Return a secret-free, non-paid gateway SDK diagnostic."""

    fields_present = gateway_configuration_fields_present(environ)
    availability = gateway_sdk_availability(
        python_version=python_version,
        distribution_version=distribution_version,
        sdk=sdk,
    )
    base: dict[str, Any] = {
        "provider": "gateway_sdk",
        "state": "not_configured",
        "ok": False,
        "availability": availability.safe_summary(),
        "configuration": {
            "source_type": "none",
            "configuration_fields_present": list(fields_present),
            "values_emitted": False,
            "expansion_persisted": False,
        },
        "network_discovery_requested": bool(network_discovery),
        "network_discovery_performed": False,
        "logical_discovery_invocations": 0,
        "http_request_count": None,
        "application_request_performed": False,
        "paid_side_effect": False,
        "execution_verified": False,
        "failure": None,
        "suggested_fix": "",
        "discovery": _empty_route_discovery_diagnostic(),
    }
    if not availability.available:
        base["state"] = "externally_blocked"
        base["failure"] = {
            "code": availability.failure_code,
            "retryable": False,
            "may_have_been_charged": False,
        }
        base["suggested_fix"] = _availability_fix(availability.failure_code)
        return base
    if not fields_present:
        base["suggested_fix"] = (
            f"Set {GATEWAY_TOKEN_ENV} (preferred) or the decomposed signer variables."
        )
        return base

    loaded_sdk = sdk if sdk is not None else importlib.import_module(SDK_IMPORT)
    try:
        config = resolve_gateway_sdk_config(environ, sdk=loaded_sdk)
    except GatewaySDKConfigurationError as exc:
        base["state"] = "externally_blocked"
        base["failure"] = {
            "code": exc.code,
            "retryable": False,
            "may_have_been_charged": False,
        }
        base["suggested_fix"] = "Correct the reported gateway SDK configuration conflict or field."
        return base

    base["configuration"] = config.safe_summary()
    base["state"] = "configured_unverified"
    base["ok"] = True
    base["suggested_fix"] = (
        "Use --network-discovery for an explicit read-only SDK discovery check."
        if not network_discovery
        else ""
    )
    if not network_discovery:
        return base

    kwargs: dict[str, Any] = {
        "signer_url": config.signer_url,
        "signer_headers": dict(config.signer_headers),
        "discovery_url": config.discovery_url or None,
        "discovery_headers": dict(config.discovery_headers) or None,
        "app": application or None,
        "timeout": timeout,
    }
    if config.orchestrators:
        kwargs["orchestrators"] = list(config.orchestrators)
    base["network_discovery_performed"] = True
    base["logical_discovery_invocations"] = 1
    candidates: tuple[Any, ...] = ()
    try:
        cursor = _run_async(
            asyncio.wait_for(loaded_sdk.runner_selector(**kwargs), timeout=timeout)
        )
        candidates = tuple(getattr(cursor, "candidates", ()) or ())
        captured_time = (clock or (lambda: datetime.now(timezone.utc)))()
        if not isinstance(captured_time, datetime):
            raise GatewaySDKConfigurationError("discovery_clock_invalid")
        if captured_time.tzinfo is None or captured_time.utcoffset() is None:
            raise GatewaySDKConfigurationError("discovery_clock_naive")
        captured_at = captured_time.astimezone(timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )
    except Exception as exc:
        base["state"] = "externally_blocked"
        base["ok"] = False
        base["failure"] = {
            "code": "discovery_unavailable",
            "error_type": type(exc).__name__,
            "retryable": True,
            "may_have_been_charged": False,
        }
        base["suggested_fix"] = "Check SDK discovery configuration and external service availability."
        base["discovery"] = {
            **_empty_route_discovery_diagnostic(),
            "candidate_count_total": len(candidates),
            "observed_application_sha256": _observed_application_hashes(candidates),
            "logical_discovery_invocations": 1,
        }
        return base

    projection = project_live_runner_candidates(
        candidates,
        application=application,
        captured_at=captured_at,
        target_execution_mode=target_execution_mode,
        reviewed_application=reviewed_application,
    )
    summaries = list(projection["candidates"])
    base["discovery"] = {
        **projection,
        "logical_discovery_invocations": 1,
        "http_request_count": None,
        "raw_urls_emitted": False,
        "raw_documents_emitted": False,
        "selection_performed": False,
    }
    if projection.get("failure_code") == "no_compatible_runner":
        base["state"] = "externally_blocked"
        base["ok"] = False
        base["failure"] = {
            "code": "no_compatible_runner",
            "retryable": True,
            "may_have_been_charged": False,
        }
        base["suggested_fix"] = "Retry discovery after a compatible runner is advertised."
    elif projection.get("route_observation") is not None:
        base["state"] = "execution_ready"
        base["suggested_fix"] = ""
    else:
        base["state"] = "externally_blocked"
        base["ok"] = False
        base["failure"] = {
            "code": str(projection.get("failure_code") or "route_observation_ambiguous"),
            "retryable": False,
            "may_have_been_charged": False,
        }
        base["suggested_fix"] = (
            "Require one strictly projected comparable exact minimum-price candidate set."
        )
    return base


def _empty_route_discovery_diagnostic() -> dict[str, Any]:
    return {
        "candidate_count_total": 0,
        "candidate_count_exact_application": 0,
        "candidate_count_eligible": 0,
        "candidate_count_projected": 0,
        "rejected_reason_counts": {},
        "observed_application_sha256": [],
        "normalized_execution_modes": [],
        "tied_cheapest_count": 0,
        "cheapest_unique": False,
        "candidate_identity_hashes": [],
        "logical_discovery_invocations": 0,
        "http_request_count": None,
        "selection_performed": False,
        "application_request_performed": False,
        "payment_operation_performed": False,
        "cursor_next_calls": 0,
        "call_runner_calls": 0,
    }


def _observed_application_hashes(candidates: Sequence[Any]) -> list[str]:
    return sorted(
        {
            hashlib.sha256(raw.encode("utf-8")).hexdigest()
            for candidate in candidates
            if isinstance((raw := getattr(candidate, "app", None)), str) and raw
        }
    )


def _major_version(version: str) -> Optional[int]:
    match = re.match(r"\s*(\d+)", str(version))
    return int(match.group(1)) if match else None


def _required_url(value: Any, code: str) -> str:
    result = _optional_url(value, code)
    if not result:
        raise GatewaySDKConfigurationError(code)
    return result


def _optional_url(value: Any, code: str) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str):
        raise GatewaySDKConfigurationError(code)
    result = value.strip()
    parsed = urlsplit(result)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise GatewaySDKConfigurationError(code)
    return result


def _optional_string_mapping(value: Any, code: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping) or not all(
        isinstance(key, str) and isinstance(item, str)
        for key, item in value.items()
    ):
        raise GatewaySDKConfigurationError(code)
    return dict(value)


def _parse_header_json(raw: str, field: str, *, required: bool) -> dict[str, str]:
    if not raw:
        if required:
            raise GatewaySDKConfigurationError(f"{field}_missing")
        return {}
    import json

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        raise GatewaySDKConfigurationError(f"{field}_invalid_json") from None
    result = _optional_string_mapping(parsed, f"{field}_not_string_mapping")
    if required and not result:
        raise GatewaySDKConfigurationError(f"{field}_missing")
    return result


def _string_sequence(value: Any, code: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise GatewaySDKConfigurationError(code)
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise GatewaySDKConfigurationError(code)
        result.append(_required_url(item.strip(), code))
    return tuple(result)


def _comma_separated_urls(raw: str) -> tuple[str, ...]:
    values = tuple(item.strip() for item in raw.split(",") if item.strip())
    return tuple(
        _required_url(value, f"{GATEWAY_ORCHESTRATORS_ENV}_invalid")
        for value in values
    )


def _availability_fix(code: Optional[str]) -> str:
    if code == "unsupported_python":
        return (
            "The default kit requires Python 3.12 because its public workflow "
            "path includes the official Gateway SDK."
        )
    if code == "sdk_incompatible":
        return "Install livepeer-gateway>=1.0,<2 on Python 3.12+."
    return "Install the gateway extra on Python 3.12+: pip install 'roboflow-livepeer-blocks[gateway]'."


def gateway_candidate_identity_hashes(candidate: Any) -> dict[str, Any]:
    """Derive one domain-separated identity from available stable public fields.

    Values remain in memory only.  The returned field-set contract is safe to
    persist and lets execution recompute exactly the same identity without
    requiring optional SDK fields that discovery did not provide.
    """

    application = getattr(candidate, "app", None)
    if (
        not isinstance(application, str)
        or not application
        or application != application.strip()
    ):
        raise GatewaySDKConfigurationError("candidate_application_incomplete")
    execution_mode = _normalize_execution_mode(getattr(candidate, "mode", None))
    if not execution_mode:
        raise GatewaySDKConfigurationError("candidate_execution_mode_invalid")
    price_info = getattr(candidate, "price_info", None)
    if price_info is None:
        raise GatewaySDKConfigurationError("candidate_price_incomplete")
    price_value = getattr(price_info, "price", None)
    currency = getattr(price_info, "currency", None)
    unit = getattr(price_info, "unit", None)
    decimal_price = _exact_public_price(price_value)
    if not isinstance(currency, str) or not currency or currency != currency.strip():
        raise GatewaySDKConfigurationError("candidate_price_currency_invalid")
    if not isinstance(unit, str) or not unit or unit != unit.strip():
        raise GatewaySDKConfigurationError("candidate_price_unit_invalid")
    if currency == "wei" and decimal_price != decimal_price.to_integral_value():
        raise GatewaySDKConfigurationError("candidate_price_value_excess_precision")

    values: dict[str, str | int] = {
        "application": application,
        "execution_mode": execution_mode,
        "price.value": price_value,
        "price.currency": currency,
        "price.unit": unit,
    }
    for field_name, attribute in (
        ("url", "url"),
        ("runner_id", "runner_id"),
        ("orchestrator_url", "orchestrator_url"),
    ):
        raw = getattr(candidate, attribute, None)
        if isinstance(raw, str) and raw:
            values[field_name] = raw

    field_set = [
        field_name
        for field_name in GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER
        if field_name in values
    ]
    encoded_fields = []
    for field_name in field_set:
        value = values[field_name]
        encoded_fields.append(
            [field_name, "integer" if type(value) is int else "string", value]
        )
    canonical = json.dumps(
        [GATEWAY_CANDIDATE_IDENTITY_SCHEMA, encoded_fields],
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return {
        "candidate_identity_schema": GATEWAY_CANDIDATE_IDENTITY_SCHEMA,
        "candidate_identity_field_set": field_set,
        "candidate_identity_hash": hashlib.sha256(canonical).hexdigest(),
    }


def gateway_eligible_candidate_set_binding(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Bind and deterministically select from one fully projected route set."""

    if not rows:
        raise GatewaySDKConfigurationError("no_compatible_runner")
    required_identity_fields = {
        "application",
        "execution_mode",
        "price.value",
        "price.currency",
        "price.unit",
    }
    contract: list[dict[str, Any]] = []
    identity_hashes: set[str] = set()
    dimensions: set[tuple[str, str]] = set()
    numeric_prices: dict[str, Decimal] = {}
    for row in rows:
        identity_hash = row.get("candidate_identity_hash")
        identity_schema = row.get("candidate_identity_schema")
        field_set = row.get("candidate_identity_field_set")
        price = row.get("price")
        if (
            not isinstance(identity_hash, str)
            or not re.fullmatch(r"[0-9a-f]{64}", identity_hash)
            or identity_schema != GATEWAY_CANDIDATE_IDENTITY_SCHEMA
            or not isinstance(field_set, list)
            or field_set
            != [
                field
                for field in GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER
                if field in field_set
            ]
            or len(field_set) != len(set(field_set))
            or not required_identity_fields.issubset(field_set)
            or not isinstance(price, Mapping)
            or set(price) != {"value", "currency", "unit"}
        ):
            raise GatewaySDKConfigurationError("candidate_set_contract_invalid")
        if identity_hash in identity_hashes:
            raise GatewaySDKConfigurationError("ambiguous_candidate_identity")
        identity_hashes.add(identity_hash)
        price_value = price.get("value")
        currency = price.get("currency")
        unit = price.get("unit")
        numeric_price = _exact_public_price(price_value)
        if (
            not isinstance(currency, str)
            or not currency
            or currency != currency.strip()
            or not isinstance(unit, str)
            or not unit
            or unit != unit.strip()
        ):
            raise GatewaySDKConfigurationError("candidate_set_contract_invalid")
        if currency == "wei" and numeric_price != numeric_price.to_integral_value():
            raise GatewaySDKConfigurationError("candidate_price_value_excess_precision")
        dimensions.add((currency, unit))
        numeric_prices[identity_hash] = numeric_price
        contract.append(
            {
                "candidate_identity_hash": identity_hash,
                "candidate_identity_schema": identity_schema,
                "candidate_identity_field_set": list(field_set),
                "price": {
                    "value": price_value,
                    "currency": currency,
                    "unit": unit,
                },
            }
        )
    if len(dimensions) != 1:
        raise GatewaySDKConfigurationError("mixed_candidate_price_contract")
    contract.sort(key=lambda item: str(item["candidate_identity_hash"]))
    minimum = min(numeric_prices.values())
    tied_minimum = sorted(
        identity_hash
        for identity_hash, price in numeric_prices.items()
        if price == minimum
    )
    selected = tied_minimum[0]
    canonical = json.dumps(
        [GATEWAY_ELIGIBLE_CANDIDATE_SET_SCHEMA, contract],
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return {
        "eligible_candidate_set_schema": GATEWAY_ELIGIBLE_CANDIDATE_SET_SCHEMA,
        "eligible_candidate_set_contract": contract,
        "eligible_candidate_set_digest_sha256": hashlib.sha256(canonical).hexdigest(),
        "tied_minimum_candidate_identity_hashes": tied_minimum,
        "tied_minimum_count": len(tied_minimum),
        "selection_policy_version": GATEWAY_MINIMUM_PRICE_SELECTION_POLICY,
        "selected_candidate_identity_hash": selected,
    }


def project_live_runner_candidate(
    candidate: Any,
    *,
    captured_at: str,
) -> dict[str, Any]:
    """Project one public ``LiveRunnerInstance`` into a secret-safe route row."""

    application = getattr(candidate, "app", None)
    if (
        not isinstance(application, str)
        or not application
        or application != application.strip()
    ):
        raise GatewaySDKConfigurationError("candidate_application_incomplete")
    mode = _normalize_execution_mode(getattr(candidate, "mode", None))
    if not mode:
        raise GatewaySDKConfigurationError("candidate_execution_mode_invalid")
    price_info = getattr(candidate, "price_info", None)
    if price_info is None:
        raise GatewaySDKConfigurationError("candidate_price_incomplete")
    price_value = getattr(price_info, "price", None)
    currency = getattr(price_info, "currency", None)
    unit = getattr(price_info, "unit", None)
    decimal_price = _exact_public_price(price_value)
    if not isinstance(currency, str) or not currency or currency != currency.strip():
        raise GatewaySDKConfigurationError("candidate_price_currency_invalid")
    if not isinstance(unit, str) or not unit or unit != unit.strip():
        raise GatewaySDKConfigurationError("candidate_price_unit_invalid")
    if currency == "wei" and decimal_price != decimal_price.to_integral_value():
        raise GatewaySDKConfigurationError("candidate_price_value_excess_precision")
    identities = gateway_candidate_identity_hashes(candidate)
    return {
        "kind": READ_ONLY_ROUTE_KIND,
        "source": READ_ONLY_ROUTE_SOURCE,
        "network_read_only": True,
        "fresh": True,
        "captured_at": captured_at,
        "application": application,
        "execution_mode": mode,
        "price": {
            "value": price_value,
            "currency": currency,
            "unit": unit,
        },
        "available": True,
        "selection_performed": False,
        **identities,
    }


def project_live_runner_candidates(
    candidates: Sequence[Any],
    *,
    application: Optional[str],
    captured_at: str,
    target_execution_mode: str = "single_shot",
    reviewed_application: Optional[str] = None,
) -> dict[str, Any]:
    """Return deterministic projections and one bindable minimum-price row."""

    target_mode = _normalize_execution_mode(target_execution_mode)
    if not target_mode:
        raise GatewaySDKConfigurationError("target_execution_mode_invalid")
    total = len(candidates)
    exact_candidates = [
        candidate
        for candidate in candidates
        if application is None or getattr(candidate, "app", None) == application
    ]
    rejected: dict[str, int] = {}
    foreign_count = total - len(exact_candidates)
    if foreign_count:
        rejected["application_not_target"] = foreign_count
    modes: set[str] = set()
    eligible: list[Any] = []
    for candidate in exact_candidates:
        mode = _normalize_execution_mode(getattr(candidate, "mode", None))
        if mode:
            modes.add(mode)
        if mode != target_mode:
            rejected["execution_mode_not_target"] = (
                rejected.get("execution_mode_not_target", 0) + 1
            )
            continue
        eligible.append(candidate)
    rows: list[dict[str, Any]] = []
    strict_failures: dict[str, int] = {}
    for candidate in eligible:
        try:
            row = project_live_runner_candidate(candidate, captured_at=captured_at)
        except GatewaySDKConfigurationError as exc:
            strict_failures[exc.code] = strict_failures.get(exc.code, 0) + 1
            continue
        if reviewed_application is not None and application != reviewed_application:
            row.pop("application", None)
        rows.append(row)
    for code, count in strict_failures.items():
        rejected[code] = rejected.get(code, 0) + count
    rows.sort(
        key=lambda row: (
            _exact_public_price(row["price"]["value"]),
            str(row["candidate_identity_hash"]),
        )
    )
    result: dict[str, Any] = {
        "captured_at": captured_at,
        "source": READ_ONLY_ROUTE_SOURCE,
        "kind": READ_ONLY_ROUTE_KIND,
        "network_read_only": True,
        "fresh": True,
        "candidates": rows,
        "candidate_count_total": total,
        "candidate_count_exact_application": len(exact_candidates),
        "candidate_count_eligible": len(eligible),
        "candidate_count_projected": len(rows),
        "rejected_reason_counts": dict(sorted(rejected.items())),
        "observed_application_sha256": _observed_application_hashes(candidates),
        "normalized_execution_modes": sorted(modes),
        "candidate_identity_hashes": _safe_candidate_identity_contracts(rows),
        "cheapest_index": 0 if rows else None,
        "cheapest_unique": False,
        "tied_cheapest_count": 0,
        "selection_performed": False,
        "application_request_performed": False,
        "payment_operation_performed": False,
        "cursor_next_calls": 0,
        "call_runner_calls": 0,
        "projection_complete": bool(rows) and not strict_failures,
        "route_observation": None,
    }
    if reviewed_application is not None and application != reviewed_application:
        result["failure_code"] = "application_not_reviewed"
        result["failure_stage"] = "candidate_filter"
        return result
    if strict_failures:
        result["failure_code"] = sorted(strict_failures)[0]
        result["failure_stage"] = "candidate_projection"
        return result
    identity_counts: dict[tuple[str, str, tuple[str, ...]], int] = {}
    for row in rows:
        key = (
            str(row["candidate_identity_hash"]),
            str(row["candidate_identity_schema"]),
            tuple(str(item) for item in row["candidate_identity_field_set"]),
        )
        identity_counts[key] = identity_counts.get(key, 0) + 1
    ambiguous_identity_count = sum(
        count for count in identity_counts.values() if count > 1
    )
    if ambiguous_identity_count:
        result["candidate_identity_hashes"] = [
            {
                "candidate_identity_hash": identity_hash,
                "candidate_identity_schema": identity_schema,
                "candidate_identity_field_set": list(field_set),
            }
            for identity_hash, identity_schema, field_set in sorted(identity_counts)
        ]
        result["rejected_reason_counts"] = {
            **result["rejected_reason_counts"],
            "ambiguous_candidate_identity": ambiguous_identity_count,
        }
        result["projection_complete"] = False
        result["failure_code"] = "ambiguous_candidate_identity"
        result["failure_stage"] = "candidate_projection"
        return result
    if not eligible:
        result["failure_code"] = "no_compatible_runner"
        result["failure_stage"] = "candidate_filter"
        return result
    dimensions = {
        (str(row["price"]["currency"]), str(row["price"]["unit"]))
        for row in rows
    }
    result["price_dimension_set"] = [
        {"currency": currency, "unit": unit}
        for currency, unit in sorted(dimensions)
    ]
    if len(dimensions) != 1:
        result["failure_code"] = "mixed_candidate_price_contract"
        result["failure_stage"] = "price_comparison"
        return result
    binding = gateway_eligible_candidate_set_binding(rows)
    tied_count = int(binding["tied_minimum_count"])
    selected_hash = str(binding["selected_candidate_identity_hash"])
    result["tied_cheapest_count"] = tied_count
    result["cheapest_unique"] = tied_count == 1
    result.update(binding)
    selected_row = next(
        row for row in rows if row["candidate_identity_hash"] == selected_hash
    )
    observation = dict(selected_row)
    observation.update(
        {
            "compatible_candidate_count": len(rows),
            "cheapest_index": 0,
            "cheapest_unique": tied_count == 1,
            **binding,
        }
    )
    result["route_observation"] = observation
    return result


def _safe_candidate_identity_contracts(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    contracts = {
        (
            str(row["candidate_identity_hash"]),
            str(row["candidate_identity_schema"]),
            tuple(str(item) for item in row["candidate_identity_field_set"]),
        )
        for row in rows
    }
    return [
        {
            "candidate_identity_hash": identity_hash,
            "candidate_identity_schema": identity_schema,
            "candidate_identity_field_set": list(field_set),
        }
        for identity_hash, identity_schema, field_set in sorted(contracts)
    ]


def _normalize_execution_mode(value: Any) -> str:
    normalized = str(value or "").strip().lower().replace("-", "_")
    if normalized == "persistent":
        return "reserved_session"
    return normalized if normalized in {"single_shot", "reserved_session"} else ""


def _exact_public_price(value: Any) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (str, int)):
        raise GatewaySDKConfigurationError("candidate_price_value_invalid")
    raw = str(value)
    if not raw or raw != raw.strip() or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", raw):
        raise GatewaySDKConfigurationError("candidate_price_value_invalid")
    digits = raw.replace(".", "").lstrip("0") or "0"
    if len(digits) > _MAX_PRICE_DIGITS:
        raise GatewaySDKConfigurationError("candidate_price_value_excess_precision")
    try:
        result = Decimal(raw)
    except InvalidOperation:
        raise GatewaySDKConfigurationError("candidate_price_value_invalid") from None
    if not result.is_finite() or result < 0:
        raise GatewaySDKConfigurationError("candidate_price_value_invalid")
    return result


def _run_async(awaitable: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    if hasattr(awaitable, "close"):
        awaitable.close()
    raise GatewaySDKConfigurationError("doctor_async_context_unsupported")


__all__ = [
    "DOCTOR_STATES",
    "GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER",
    "GATEWAY_CANDIDATE_IDENTITY_SCHEMA",
    "GATEWAY_ELIGIBLE_CANDIDATE_SET_SCHEMA",
    "GATEWAY_MINIMUM_PRICE_SELECTION_POLICY",
    "GATEWAY_CONFIGURATION_ENVS",
    "GATEWAY_DISCOVERY_HEADERS_ENV",
    "GATEWAY_DISCOVERY_URL_ENV",
    "GATEWAY_ORCHESTRATORS_ENV",
    "GATEWAY_SIGNER_HEADERS_ENV",
    "GATEWAY_SIGNER_URL_COMPAT_ENV",
    "GATEWAY_SIGNER_URL_ENV",
    "GATEWAY_TOKEN_ENV",
    "GatewaySDKAvailability",
    "GatewaySDKConfigurationError",
    "ResolvedGatewaySDKConfig",
    "gateway_configuration_fields_present",
    "gateway_sdk_availability",
    "gateway_sdk_configured",
    "gateway_sdk_doctor",
    "gateway_candidate_identity_hashes",
    "gateway_eligible_candidate_set_binding",
    "gateway_padded_wei_ceiling",
    "project_live_runner_candidate",
    "project_live_runner_candidates",
    "load_gateway_sdk",
    "resolve_gateway_sdk_config",
]
