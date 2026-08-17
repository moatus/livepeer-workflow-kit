#!/usr/bin/env python3
"""Inspect the official Livepeer Gateway SDK without creating paid work.

The default path is local-only: it inventories Python/the installed SDK and
parses configured credentials through the SDK public ``parse_token`` API.  A
read-only discovery request requires ``--discover``.  The historical one-token
canary can only be repeated through the separately guarded ``--paid-canary``
mode; no test or default invocation selects that mode.

This script never reads ``.env`` itself and never emits token contents, URLs,
headers, SDK objects, or exception messages.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib
import importlib.metadata
import json
import os
import platform
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from scripts.evidence_trust import assert_secret_free, canonical_json_sha256  # noqa: E402

SDK_DISTRIBUTION = "livepeer-gateway"
SDK_IMPORT = "livepeer_gateway"
SDK_SUPPORTED_RANGE = ">=1.0,<2"
TOKEN_ENV = "LIVEPEER_GATEWAY_TOKEN"
SIGNER_URL_ENV = "LIVEPEER_GATEWAY_SIGNER_URL"
SIGNER_URL_COMPAT_ENV = "LIVEPEER_SIGNER"
SIGNER_HEADERS_ENV = "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON"
DISCOVERY_URL_ENV = "LIVEPEER_GATEWAY_DISCOVERY_URL"
DISCOVERY_HEADERS_ENV = "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON"
ORCHESTRATORS_ENV = "LIVEPEER_GATEWAY_ORCHESTRATORS"
CANARY_APPLICATION = "vllm/qwen3-coder-30b"
CANARY_CONFIRMATION = "I_ACKNOWLEDGE_ONE_PAID_SDK_OPERATION"
CANARY_PROMPT = "Reply with OK."
CANARY_MAX_COST_USD = 0.01

PUBLIC_API = (
    "parse_token",
    "discover_runners",
    "runner_selector",
    "call_runner",
    "reserve_session",
    "LiveRunnerCallResult",
    "LiveRunnerInstance",
    "LiveRunnerSession",
)


class InspectorError(ValueError):
    """A safe, stable M0 inspection failure."""


@dataclass(frozen=True)
class ResolvedConfig:
    source_type: str
    signer_url: str | None
    signer_headers: Mapping[str, str] | None
    discovery_url: str | None
    discovery_headers: Mapping[str, str] | None
    orchestrators: tuple[str, ...]
    fields_present: tuple[str, ...]


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _captured_at() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _distribution_inventory() -> dict[str, Any]:
    try:
        metadata = importlib.metadata.metadata(SDK_DISTRIBUTION)
        version = importlib.metadata.version(SDK_DISTRIBUTION)
        installed = True
    except importlib.metadata.PackageNotFoundError:
        metadata = {}
        version = None
        installed = False
    return {
        "distribution": SDK_DISTRIBUTION,
        "version": version,
        "requires_python": metadata.get("Requires-Python") if metadata else None,
        "installed": installed,
        "supported_range": SDK_SUPPORTED_RANGE,
    }


def _load_sdk() -> Any:
    return importlib.import_module(SDK_IMPORT)


def _parse_header_mapping(raw: str, field: str) -> dict[str, str]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise InspectorError(f"{field}_invalid_json") from exc
    if not isinstance(value, dict) or not all(
        isinstance(key, str) and isinstance(item, str)
        for key, item in value.items()
    ):
        raise InspectorError(f"{field}_not_string_mapping")
    return dict(value)


def _present_fields(environ: Mapping[str, str]) -> tuple[str, ...]:
    names = (
        TOKEN_ENV,
        SIGNER_URL_ENV,
        SIGNER_URL_COMPAT_ENV,
        SIGNER_HEADERS_ENV,
        DISCOVERY_URL_ENV,
        DISCOVERY_HEADERS_ENV,
        ORCHESTRATORS_ENV,
    )
    return tuple(name for name in names if bool(str(environ.get(name) or "")))


def resolve_config(sdk: Any, environ: Mapping[str, str]) -> ResolvedConfig:
    """Resolve configuration in memory and return no serializable secret values."""

    token = str(environ.get(TOKEN_ENV) or "")
    decomposed_present = any(
        str(environ.get(name) or "")
        for name in (
            SIGNER_URL_ENV,
            SIGNER_URL_COMPAT_ENV,
            SIGNER_HEADERS_ENV,
            DISCOVERY_URL_ENV,
            DISCOVERY_HEADERS_ENV,
            ORCHESTRATORS_ENV,
        )
    )
    fields_present = _present_fields(environ)
    if token and decomposed_present:
        raise InspectorError("configuration_sources_conflict")
    if token:
        parsed = sdk.parse_token(token)
        if not isinstance(parsed, Mapping):
            raise InspectorError("sdk_token_parse_result_invalid")
        return ResolvedConfig(
            source_type="composite_sdk_token",
            signer_url=_optional_string(parsed.get("signer")),
            signer_headers=_optional_mapping(parsed.get("signer_headers")),
            discovery_url=_optional_string(parsed.get("discovery")),
            discovery_headers=_optional_mapping(parsed.get("discovery_headers")),
            orchestrators=_optional_string_sequence(parsed.get("orchestrators")),
            fields_present=fields_present,
        )
    if decomposed_present:
        signer_url = str(
            environ.get(SIGNER_URL_ENV)
            or environ.get(SIGNER_URL_COMPAT_ENV)
            or ""
        ).strip()
        return ResolvedConfig(
            source_type="decomposed",
            signer_url=signer_url or None,
            signer_headers=_parse_header_mapping(
                str(environ.get(SIGNER_HEADERS_ENV) or ""), SIGNER_HEADERS_ENV
            ),
            discovery_url=_optional_string(environ.get(DISCOVERY_URL_ENV)),
            discovery_headers=_parse_header_mapping(
                str(environ.get(DISCOVERY_HEADERS_ENV) or ""),
                DISCOVERY_HEADERS_ENV,
            ),
            orchestrators=tuple(
                item.strip()
                for item in str(environ.get(ORCHESTRATORS_ENV) or "").split(",")
                if item.strip()
            ),
            fields_present=fields_present,
        )
    raise InspectorError("configuration_not_present")


def _optional_string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _optional_mapping(value: Any) -> Mapping[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping) or not all(
        isinstance(key, str) and isinstance(item, str)
        for key, item in value.items()
    ):
        raise InspectorError("sdk_token_header_mapping_invalid")
    return dict(value)


def _optional_string_sequence(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise InspectorError("sdk_token_orchestrators_invalid")
    result = tuple(item.strip() for item in value if isinstance(item, str) and item.strip())
    if len(result) != len(value):
        raise InspectorError("sdk_token_orchestrators_invalid")
    return result


def _safe_config_summary(config: ResolvedConfig) -> dict[str, Any]:
    return {
        "source_type": config.source_type,
        "configuration_fields_present": list(config.fields_present),
        "signer_endpoint_present": bool(config.signer_url),
        "signer_header_count": len(config.signer_headers or {}),
        "discovery_endpoint_present": bool(config.discovery_url),
        "discovery_header_count": len(config.discovery_headers or {}),
        "orchestrator_count": len(config.orchestrators),
        "values_emitted": False,
    }


def local_inspection(
    *,
    environ: Mapping[str, str] | None = None,
    sdk: Any | None = None,
) -> tuple[dict[str, Any], Any | None, ResolvedConfig | None]:
    env = os.environ if environ is None else environ
    inventory = {
        "schema_version": "livepeer.gateway_sdk.inspect.v1",
        "captured_at": _captured_at(),
        "mode": "inspect",
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "executable_sha256": _sha256_text(str(Path(sys.executable).resolve())),
        },
        "sdk": _distribution_inventory(),
        "configuration": {
            "source_type": "unavailable",
            "configuration_fields_present": list(_present_fields(env)),
            "values_emitted": False,
        },
        "public_api_present": [],
        "network_performed": False,
        "application_request_performed": False,
        "paid_operation_performed": False,
        "ok": False,
    }
    loaded_sdk = sdk
    if loaded_sdk is None:
        try:
            loaded_sdk = _load_sdk()
        except Exception as exc:  # never serialize import exception text
            inventory["failure"] = {
                "code": "sdk_unavailable",
                "error_type": type(exc).__name__,
            }
            assert_secret_free(inventory, "gateway SDK local inspection")
            return inventory, None, None

    inventory["sdk"]["importable"] = True
    present_api = [name for name in PUBLIC_API if hasattr(loaded_sdk, name)]
    inventory["public_api_present"] = present_api
    missing_api = [name for name in PUBLIC_API if name not in present_api]
    if missing_api:
        inventory["failure"] = {
            "code": "sdk_public_api_incomplete",
            "missing": missing_api,
        }
        assert_secret_free(inventory, "gateway SDK local inspection")
        return inventory, loaded_sdk, None
    try:
        config = resolve_config(loaded_sdk, env)
    except Exception as exc:
        inventory["configuration"] = {
            "source_type": "invalid_or_missing",
            "configuration_fields_present": list(_present_fields(env)),
            "values_emitted": False,
        }
        inventory["failure"] = {
            "code": str(exc) if isinstance(exc, InspectorError) else "configuration_invalid",
            "error_type": type(exc).__name__,
        }
        assert_secret_free(inventory, "gateway SDK local inspection")
        return inventory, loaded_sdk, None

    inventory["configuration"] = _safe_config_summary(config)
    inventory["ok"] = True
    assert_secret_free(inventory, "gateway SDK local inspection")
    return inventory, loaded_sdk, config


def _price_summary(candidate: Any) -> dict[str, Any] | None:
    price = getattr(candidate, "price_info", None)
    if price is None:
        return None
    value = getattr(price, "price", None)
    currency = getattr(price, "currency", None)
    unit = getattr(price, "unit", None)
    if value is None:
        return None
    return {
        "value": str(value),
        "currency": str(currency or "").strip().lower(),
        "unit": str(unit or "").strip().lower(),
    }


def _safe_candidate(candidate: Any) -> dict[str, Any]:
    runner_url = str(getattr(candidate, "url", "") or "")
    orchestrator_url = str(getattr(candidate, "orchestrator_url", "") or "")
    application = str(getattr(candidate, "app", "") or "")
    mode = str(getattr(candidate, "mode", "") or "").replace("-", "_")
    return {
        "application": application,
        "execution_mode": mode,
        "price": _price_summary(candidate),
        "runner_identity_hash": _sha256_text(runner_url) if runner_url else None,
        "orchestrator_identity_hash": (
            _sha256_text(orchestrator_url) if orchestrator_url else None
        ),
        "raw_urls_emitted": False,
        "raw_discovery_emitted": False,
    }


async def read_only_discovery(
    sdk: Any,
    config: ResolvedConfig,
    *,
    application: str | None,
    timeout: float,
) -> dict[str, Any]:
    """Discover via the public selector without calling ``cursor.next()``."""

    kwargs: dict[str, Any] = {
        "signer_url": config.signer_url,
        "signer_headers": dict(config.signer_headers or {}),
        "discovery_url": config.discovery_url,
        "discovery_headers": dict(config.discovery_headers or {}),
        "app": application,
        "timeout": timeout,
    }
    if config.orchestrators:
        kwargs["orchestrators"] = list(config.orchestrators)
    cursor = await sdk.runner_selector(**kwargs)
    candidates = [_safe_candidate(item) for item in cursor.candidates]
    result = {
        "schema_version": "livepeer.gateway_sdk.inspect.v1",
        "captured_at": _captured_at(),
        "mode": "discover_read_only",
        "evidence_class": "read_only_sdk_discovery",
        "network_performed": True,
        "network_operation": "sdk_runner_discovery",
        "application_request_performed": False,
        "paid_operation_performed": False,
        "candidate_count": len(candidates),
        "expected_application": application,
        "expected_application_found": (
            any(item["application"] == application for item in candidates)
            if application
            else None
        ),
        "candidates": candidates,
        "ok": bool(candidates),
        "validation_facts": [
            {
                "id": "SDK-M0-READONLY-DISCOVERY-001",
                "validated": bool(candidates)
                and (application is None or any(
                    item["application"] == application for item in candidates
                )),
            },
            {
                "id": "SDK-M0-NO-EXECUTION-001",
                "validated": True,
            },
        ],
    }
    assert_secret_free(result, "gateway SDK read-only discovery")
    return result


def _validate_paid_canary_guard(args: argparse.Namespace) -> None:
    if args.confirm_paid_canary != CANARY_CONFIRMATION:
        raise InspectorError("paid_canary_confirmation_missing")
    if args.application != CANARY_APPLICATION:
        raise InspectorError("paid_canary_application_mismatch")
    if args.max_cost_usd is None or not (0 < args.max_cost_usd <= CANARY_MAX_COST_USD):
        raise InspectorError("paid_canary_budget_invalid")


async def run_paid_canary(
    sdk: Any,
    config: ResolvedConfig,
    *,
    application: str,
    timeout: float,
    max_cost_usd: float,
) -> dict[str, Any]:
    """Perform the explicitly authorized historical single-shot canary once.

    This mode is intentionally separate from local inspection and read-only
    discovery.  Budget enforcement in this M0 utility is a caller authorization
    guard, not the M2 provider's future price preflight.
    """

    body = {
        "model": application,
        "messages": [{"role": "user", "content": CANARY_PROMPT}],
        "max_tokens": 1,
        "temperature": 0,
        "stream": False,
    }
    kwargs: dict[str, Any] = {
        "body": body,
        "method": "POST",
        "signer_url": config.signer_url,
        "signer_headers": dict(config.signer_headers or {}),
        "discovery_url": config.discovery_url,
        "discovery_headers": dict(config.discovery_headers or {}),
        "app": application,
        "timeout": timeout,
    }
    if config.orchestrators:
        kwargs["orchestrators"] = list(config.orchestrators)
    cursor = await sdk.runner_selector(**kwargs)
    result = await cursor.next()
    safe = {
        "schema_version": "livepeer.gateway_sdk.inspect.v1",
        "captured_at": _captured_at(),
        "mode": "paid_canary",
        "network_performed": True,
        "application_request_performed": True,
        "paid_operation_performed": True,
        "application": application,
        "execution_mode": "single_shot",
        "request_bounds": {
            "prompt_utf8_bytes": len(CANARY_PROMPT.encode("utf-8")),
            "prompt_sha256": _sha256_text(CANARY_PROMPT),
            "max_tokens": 1,
            "temperature": 0,
            "expected_operation_count": 1,
        },
        "budget": {
            "authorization_ceiling_usd": str(max_cost_usd),
            "sdk_price_preflight": False,
        },
        "observed_operation_count": 1,
        "result_hash": canonical_json_sha256(getattr(result, "data", {})),
        "content_hash": (
            hashlib.sha256(result.content).hexdigest()
            if isinstance(getattr(result, "content", None), bytes)
            else None
        ),
        "content_type": str(getattr(result, "content_type", "") or ""),
        "runner_identity_hash": _sha256_text(str(getattr(result, "runner_url", "") or "")),
        "payment_evidence_class": "functional_sdk_payment",
        "decision_013_verified": False,
        "ok": True,
    }
    assert_secret_free(safe, "gateway SDK paid canary output")
    return safe


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--discover",
        action="store_true",
        help="perform one read-only SDK discovery request; never call a runner",
    )
    mode.add_argument(
        "--paid-canary",
        action="store_true",
        help="perform the separately guarded one-token application request",
    )
    parser.add_argument("--application", default=CANARY_APPLICATION)
    parser.add_argument("--timeout", type=float, default=5.0)
    parser.add_argument("--max-cost-usd", type=float)
    parser.add_argument("--confirm-paid-canary", default="")
    parser.add_argument("--json", action="store_true")
    return parser


def _emit(value: Mapping[str, Any], *, as_json: bool) -> None:
    assert_secret_free(value, "gateway SDK inspector output")
    if as_json:
        print(json.dumps(value, indent=2, sort_keys=True))
        return
    print(
        f"gateway SDK {value.get('mode')}: "
        f"{'OK' if value.get('ok') else 'NOT READY'}"
    )


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    local, sdk, config = local_inspection()
    if not args.discover and not args.paid_canary:
        _emit(local, as_json=args.json)
        return 0 if local.get("ok") else 1
    if not local.get("ok") or sdk is None or config is None:
        _emit(local, as_json=args.json)
        return 1
    network_started = False
    paid_execution_started = False
    try:
        if args.paid_canary:
            _validate_paid_canary_guard(args)
            network_started = True
            paid_execution_started = True
            result = asyncio.run(
                run_paid_canary(
                    sdk,
                    config,
                    application=args.application,
                    timeout=args.timeout,
                    max_cost_usd=args.max_cost_usd,
                )
            )
        else:
            network_started = True
            result = asyncio.run(
                read_only_discovery(
                    sdk,
                    config,
                    application=args.application,
                    timeout=args.timeout,
                )
            )
        result["inventory"] = {
            "python": local["python"],
            "sdk": local["sdk"],
            "configuration": local["configuration"],
            "public_api_present": local["public_api_present"],
        }
        if args.discover:
            result["validation_facts"].insert(
                0,
                {
                    "id": "SDK-M0-INSTALLED-001",
                    "validated": bool(local["sdk"].get("installed"))
                    and bool(local["sdk"].get("importable"))
                    and local["configuration"].get("source_type")
                    == "composite_sdk_token",
                },
            )
    except Exception as exc:
        result = {
            "schema_version": "livepeer.gateway_sdk.inspect.v1",
            "captured_at": _captured_at(),
            "mode": "paid_canary" if args.paid_canary else "discover_read_only",
            "network_performed": network_started,
            "application_request_performed": (
                None if paid_execution_started else False
            ),
            "paid_operation_performed": None if paid_execution_started else False,
            "may_have_been_charged": paid_execution_started,
            "ok": False,
            "failure": {
                "code": str(exc) if isinstance(exc, InspectorError) else "sdk_operation_failed",
                "error_type": type(exc).__name__,
            },
        }
    _emit(result, as_json=args.json)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
