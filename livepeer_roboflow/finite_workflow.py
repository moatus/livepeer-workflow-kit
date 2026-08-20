"""Shared workflow validation and safe error helpers.

The public ``run --workflow`` path is implemented in
``livepeer_roboflow.workflow_executor``.  This module intentionally contains
only the small helpers shared by the executor, CLI, and blocks; the retired
one-block finite executor and session recorder were removed in Phase 7.
"""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from roboflow_livepeer_blocks.authoring import (
    validate_with_roboflow,
    validate_workflow_dict,
)

from .capabilities.gateway_sdk import (
    GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER,
    GATEWAY_CANDIDATE_IDENTITY_SCHEMA,
)
from .cli_contract import redact
from .inference_environment import configure_workflow_only_inference

GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION = "livepeer.gateway_sdk.route_observation.v3"
GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION = (
    "livepeer.gateway_sdk_primary.route_discovery_failure.v2"
)
GATEWAY_ROUTE_DISCOVERY_PRODUCER = "livepeer.cli.v1 doctor gateway_sdk"
GATEWAY_M5_REVIEWED_APPLICATION = "vllm/qwen3-coder-30b"

_PROVIDER_INTERNAL_TERMS = frozenset(
    {
        "account",
        "apikey",
        "authorization",
        "cleanup",
        "credential",
        "credentials",
        "discovery",
        "fallback",
        "header",
        "headers",
        "manifest",
        "orchestrator",
        "passphrase",
        "password",
        "payment",
        "privatekey",
        "reservation",
        "retry",
        "runnerurl",
        "sdk",
        "secret",
        "session",
        "settlement",
        "signer",
        "token",
        "wallet",
    }
)
_URL_VALUE = re.compile(r"(?i)(?:^|[^a-z0-9])(?:https?|wss?|rtsp|rtmp)://")
_SECRET_VALUE = re.compile(
    r"(?i)(?:\bBearer\s+[A-Za-z0-9._~+/=-]+|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:sk|pk|pymth)[_-](?:live|test)?[_-]?[A-Za-z0-9]{8,})"
)
_PRODUCT_ERROR_ORIGIN = object()
_MAX_EXCEPTION_CHAIN_NODES = 32
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_FAILURE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,95}$")
_SAFE_PRICE_DIMENSION = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}$")
_ROUTE_FAILURE_REQUIRED_FIELDS = frozenset(
    {
        "schema_version",
        "producer",
        "failure_code",
        "failure_stage",
        "logical_discovery_invocations",
        "http_request_count",
        "candidate_count_total",
        "candidate_count_exact_application",
        "candidate_count_eligible",
        "candidate_count_projected",
        "rejected_reason_counts",
        "observed_application_sha256",
        "normalized_execution_modes",
        "tied_cheapest_count",
        "cheapest_unique",
        "candidate_identity_hashes",
        "selection_performed",
        "application_request_performed",
        "payment_operation_performed",
        "cursor_next_calls",
        "call_runner_calls",
    }
)
_ROUTE_FAILURE_OPTIONAL_FIELDS = frozenset(
    {"captured_at", "reviewed_application", "price_dimension_set"}
)
_ROUTE_FAILURE_STAGES = frozenset(
    {
        "configuration",
        "runner_selector",
        "candidate_filter",
        "candidate_projection",
        "price_comparison",
        "artifact_write",
    }
)


class FiniteWorkflowError(ValueError):
    """Stable fail-closed workflow error with a safe public payload."""

    def __init__(
        self,
        code: str,
        summary: str,
        *,
        route_discovery_failure: Mapping[str, Any] | None = None,
        gateway_execution_failure: Mapping[str, Any] | None = None,
        cost: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary
        self._product_origin = _PRODUCT_ERROR_ORIGIN
        self.safe_result: Mapping[str, Any] = {}
        if route_discovery_failure is not None and gateway_execution_failure is not None:
            raise ValueError("workflow error accepts only one safe diagnostic")
        if route_discovery_failure is not None:
            self.safe_result = {
                "gateway_route_discovery_failure": dict(
                    validate_gateway_route_discovery_failure(route_discovery_failure)
                )
            }
        if gateway_execution_failure is not None:
            self.safe_result = {
                "gateway_execution_failure": dict(redact(gateway_execution_failure))
            }
        if cost is not None:
            self.safe_result = {**dict(self.safe_result), "cost": dict(cost)}


class EnvironmentTextCompletionAdapter:
    """Fail-closed sentinel for raw stock-engine users."""

    def call(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        raise FiniteWorkflowError(
            "livepeer_runtime_missing",
            "Livepeer text completion requires an injected LivepeerRuntime",
        )


class _StockValidationRuntime:
    """Non-provider sentinel used only while stock Roboflow compiles a graph."""

    async def execute(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        raise FiniteWorkflowError(
            "stock_validation_executed",
            "stock graph validation must not execute a workflow operation",
        )


def _cost_value(status: str, value: int | None = None) -> Mapping[str, Any]:
    return {"status": status, "value": value}


def _no_payment_cost() -> Mapping[str, Any]:
    return {
        "native": {
            "authorized_wei": _cost_value("known", 0),
            "paid_wei": _cost_value("known", 0),
            "padded_per_unit_wei": None,
            "preflight_worst_case_wei": None,
            "per_unit_enforcement": "not_applicable",
            "total_bound_enforcement": "not_applicable",
        },
        "usd": {"status": "unknown", "actual": None, "source": None},
    }


def prepayment_run_cost() -> Mapping[str, Any]:
    return deepcopy(dict(_no_payment_cost()))


def unknown_run_cost() -> Mapping[str, Any]:
    return {
        "native": {
            "authorized_wei": _cost_value("unknown"),
            "paid_wei": _cost_value("unknown"),
            "padded_per_unit_wei": None,
            "preflight_worst_case_wei": None,
            "per_unit_enforcement": "unknown",
            "total_bound_enforcement": "unknown",
        },
        "usd": {"status": "unknown", "actual": None, "source": None},
    }


def cost_from_capability_result(result: Mapping[str, Any]) -> Mapping[str, Any]:
    metadata = result.get("provider_metadata")
    metadata = dict(metadata) if isinstance(metadata, Mapping) else {}
    existing = metadata.get("cost")
    if isinstance(existing, Mapping):
        return deepcopy(dict(existing))
    budget = metadata.get("budget_preflight")
    budget = dict(budget) if isinstance(budget, Mapping) else {}
    data = result.get("data")
    data = dict(data) if isinstance(data, Mapping) else {}
    payment_observed_value = metadata.get(
        "payment_observed", data.get("payment_observed")
    )
    may_have_been_charged = data.get("may_have_been_charged")
    if payment_observed_value is False and may_have_been_charged is False:
        cost = deepcopy(dict(_no_payment_cost()))
    else:
        cost = deepcopy(dict(unknown_run_cost()))
    default_per_unit_enforcement = (
        "per_unit"
        if payment_observed_value is True
        else "not_applicable"
        if payment_observed_value is False and may_have_been_charged is False
        else "unknown"
    )
    default_total_enforcement = (
        "cumulative_signer_ledger_and_timeout"
        if payment_observed_value is True
        else "not_applicable"
        if payment_observed_value is False and may_have_been_charged is False
        else "unknown"
    )
    cumulative = budget.get(
        "cumulative_authorized_wei",
        metadata.get("cumulative_authorized_wei"),
    )
    if isinstance(cumulative, (str, int)) and str(cumulative).isdigit():
        cost["native"]["authorized_wei"] = _cost_value("known", int(cumulative))
    cost["native"].update(
        {
            "padded_per_unit_wei": budget.get("padded_per_unit_wei"),
            "command_native_budget_wei": budget.get(
                "command_native_budget_wei",
                metadata.get("command_native_budget_wei"),
            ),
            "per_unit_enforcement": budget.get(
                "signer_bound_enforcement",
                default_per_unit_enforcement,
            ),
            "total_bound_enforcement": budget.get(
                "total_bound_enforcement",
                default_total_enforcement,
            ),
        }
    )
    cost["usd"] = {"status": "unknown", "actual": None, "source": None}
    return cost


def load_finite_workflow(path: str | Path) -> Mapping[str, Any]:
    workflow_path = Path(path)
    try:
        raw = json.loads(workflow_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FiniteWorkflowError(
            "workflow_invalid", f"could not read workflow JSON ({type(exc).__name__})"
        ) from exc
    if not isinstance(raw, Mapping):
        raise FiniteWorkflowError("workflow_invalid", "workflow JSON must be an object")
    return dict(raw)


def validate_gateway_route_discovery_failure(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError("route discovery failure document must be an object")
    document = dict(value)
    keys = set(document)
    if not _ROUTE_FAILURE_REQUIRED_FIELDS.issubset(keys) or not keys.issubset(
        _ROUTE_FAILURE_REQUIRED_FIELDS | _ROUTE_FAILURE_OPTIONAL_FIELDS
    ):
        raise ValueError("route discovery failure document fields are invalid")
    if (
        document.get("schema_version")
        != GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION
        or document.get("producer") != GATEWAY_ROUTE_DISCOVERY_PRODUCER
        or not isinstance(document.get("failure_code"), str)
        or not _SAFE_FAILURE_CODE.fullmatch(str(document["failure_code"]))
        or document.get("failure_stage") not in _ROUTE_FAILURE_STAGES
    ):
        raise ValueError("route discovery failure identity is invalid")
    _validate_route_failure_time(document.get("captured_at"))
    if "reviewed_application" in document and (
        document["reviewed_application"] != GATEWAY_M5_REVIEWED_APPLICATION
    ):
        raise ValueError("route discovery reviewed application is invalid")
    _validate_route_failure_counts(document)
    _validate_route_failure_sets(document)
    _validate_route_failure_identity_hashes(document)
    for field in (
        "selection_performed",
        "application_request_performed",
        "payment_operation_performed",
    ):
        if document.get(field) is not False:
            raise ValueError("route discovery side-effect attestation is invalid")
    if document.get("cursor_next_calls") != 0 or document.get("call_runner_calls") != 0:
        raise ValueError("route discovery call attestation is invalid")
    encoded = json.dumps(document, sort_keys=True, allow_nan=False)
    if _URL_VALUE.search(encoded) or _SECRET_VALUE.search(encoded):
        raise ValueError("route discovery failure contains a forbidden value")
    return document


def _validate_route_failure_time(captured_at: Any) -> None:
    if captured_at is None:
        return
    if not isinstance(captured_at, str) or not captured_at.endswith("Z"):
        raise ValueError("route discovery capture time is invalid")
    try:
        parsed = datetime.fromisoformat(captured_at[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError("route discovery capture time is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("route discovery capture time is invalid")


def _validate_route_failure_counts(document: Mapping[str, Any]) -> None:
    logical = document.get("logical_discovery_invocations")
    http_count = document.get("http_request_count")
    if type(logical) is not int or logical not in {0, 1}:
        raise ValueError("route discovery logical invocation count is invalid")
    if http_count is not None and (type(http_count) is not int or http_count < 0):
        raise ValueError("route discovery HTTP count is invalid")
    counts = []
    for field in (
        "candidate_count_total",
        "candidate_count_exact_application",
        "candidate_count_eligible",
        "candidate_count_projected",
    ):
        item = document.get(field)
        if type(item) is not int or item < 0:
            raise ValueError("route discovery candidate counters are invalid")
        counts.append(item)
    if not counts[3] <= counts[2] <= counts[1] <= counts[0]:
        raise ValueError("route discovery candidate counter ordering is invalid")
    tied = document.get("tied_cheapest_count")
    if type(tied) is not int or tied < 0 or type(document.get("cheapest_unique")) is not bool:
        raise ValueError("route discovery cheapest status is invalid")
    if document["cheapest_unique"] is not (tied == 1):
        raise ValueError("route discovery cheapest status is inconsistent")


def _validate_route_failure_sets(document: Mapping[str, Any]) -> None:
    reasons = document.get("rejected_reason_counts")
    if not isinstance(reasons, Mapping) or list(reasons) != sorted(reasons):
        raise ValueError("route discovery rejected reasons are invalid")
    for key, item in reasons.items():
        if (
            not isinstance(key, str)
            or not _SAFE_FAILURE_CODE.fullmatch(key)
            or type(item) is not int
            or item <= 0
        ):
            raise ValueError("route discovery rejected reasons are invalid")
    applications = document.get("observed_application_sha256")
    if (
        not isinstance(applications, list)
        or applications != sorted(set(applications))
        or any(not isinstance(item, str) or not _HEX64.fullmatch(item) for item in applications)
    ):
        raise ValueError("route discovery application hashes are invalid")
    modes = document.get("normalized_execution_modes")
    if (
        not isinstance(modes, list)
        or modes != sorted(set(modes))
        or any(item not in {"single_shot", "reserved_session"} for item in modes)
    ):
        raise ValueError("route discovery modes are invalid")
    dimensions = document.get("price_dimension_set")
    if dimensions is None:
        return
    if not isinstance(dimensions, list):
        raise ValueError("route discovery price dimensions are invalid")
    normalized_dimensions: list[tuple[str, str]] = []
    for item in dimensions:
        if not isinstance(item, Mapping) or set(item) != {"currency", "unit"}:
            raise ValueError("route discovery price dimensions are invalid")
        currency = item.get("currency")
        unit = item.get("unit")
        if (
            not isinstance(currency, str)
            or not _SAFE_PRICE_DIMENSION.fullmatch(currency)
            or not isinstance(unit, str)
            or not _SAFE_PRICE_DIMENSION.fullmatch(unit)
        ):
            raise ValueError("route discovery price dimensions are invalid")
        normalized_dimensions.append((currency, unit))
    if normalized_dimensions != sorted(set(normalized_dimensions)):
        raise ValueError("route discovery price dimensions are invalid")


def _validate_route_failure_identity_hashes(document: Mapping[str, Any]) -> None:
    identities = document.get("candidate_identity_hashes")
    identity_fields = {
        "candidate_identity_hash",
        "candidate_identity_schema",
        "candidate_identity_field_set",
    }
    if not isinstance(identities, list):
        raise ValueError("route discovery candidate hashes are invalid")
    identity_tuples: list[tuple[str, str, tuple[str, ...]]] = []
    required_identity_fields = {
        "application",
        "execution_mode",
        "price.value",
        "price.currency",
        "price.unit",
    }
    for item in identities:
        if not isinstance(item, Mapping) or set(item) != identity_fields:
            raise ValueError("route discovery candidate hashes are invalid")
        identity_hash = item.get("candidate_identity_hash")
        identity_schema = item.get("candidate_identity_schema")
        field_set = item.get("candidate_identity_field_set")
        if (
            not isinstance(identity_hash, str)
            or not _HEX64.fullmatch(identity_hash)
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
        ):
            raise ValueError("route discovery candidate hashes are invalid")
        identity_tuples.append(
            (identity_hash, str(identity_schema), tuple(str(field) for field in field_set))
        )
    if identity_tuples != sorted(set(identity_tuples)):
        raise ValueError("route discovery candidate hashes are invalid")


def load_gateway_route_observation(path: str | Path) -> Mapping[str, Any]:
    observation_path = Path(path)
    try:
        document = json.loads(observation_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FiniteWorkflowError(
            "route_observation_invalid",
            f"could not read route observation JSON ({type(exc).__name__})",
        ) from exc
    required_document = {
        "schema_version",
        "producer",
        "route_observation",
        "logical_discovery_invocations",
        "http_request_count",
        "application_request_performed",
        "paid_side_effect",
    }
    if not isinstance(document, Mapping) or set(document) != required_document:
        raise FiniteWorkflowError(
            "route_observation_invalid",
            "route observation must be the exact shipped doctor artifact schema",
        )
    if (
        document.get("schema_version") != GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION
        or document.get("producer") != GATEWAY_ROUTE_DISCOVERY_PRODUCER
        or document.get("logical_discovery_invocations") != 1
        or document.get("http_request_count") is not None
        or document.get("application_request_performed") is not False
        or document.get("paid_side_effect") is not False
        or not isinstance(document.get("route_observation"), Mapping)
    ):
        raise FiniteWorkflowError(
            "route_observation_invalid",
            "route observation provenance or no-application attestation is invalid",
        )
    observation = dict(document["route_observation"])
    if observation.get("source") != "live_sdk_read_only_discovery":
        raise FiniteWorkflowError(
            "route_observation_untrusted",
            "production execution requires a live SDK read-only discovery observation",
        )
    forbidden = {
        "url",
        "candidate_url",
        "orchestrator_url",
        "headers",
        "token",
        "raw",
        "receipt",
        "payment_identity",
        "session_id",
    }
    if _contains_forbidden_observation_key(observation, forbidden):
        raise FiniteWorkflowError(
            "route_observation_secret_unsafe",
            "route observation contains a forbidden raw identity or secret field",
        )
    return observation


def parse_max_price_wei(value: Any) -> str:
    if isinstance(value, bool) or isinstance(value, float) or not isinstance(value, (str, int)):
        raise FiniteWorkflowError(
            "native_budget_invalid", "--max-price-wei must be a positive integer"
        )
    raw = str(value)
    if not re.fullmatch(r"[1-9][0-9]*", raw) or len(raw) > 78:
        raise FiniteWorkflowError(
            "native_budget_invalid",
            "--max-price-wei must be an exact positive uint256 integer",
        )
    if int(raw) > (1 << 256) - 1:
        raise FiniteWorkflowError(
            "native_budget_invalid", "--max-price-wei exceeds uint256"
        )
    return raw


def parse_gateway_timeout_seconds(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            "--timeout-seconds must be an exact decimal in (0, 5]",
        )
    raw = str(value)
    if not re.fullmatch(r"(?:[1-9][0-9]*|0\.[0-9]*[1-9]|[1-9][0-9]*\.[0-9]+)", raw):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            "--timeout-seconds must be an exact decimal in (0, 5]",
        )
    fractional = raw.partition(".")[2]
    if len(fractional) > 9:
        raise FiniteWorkflowError(
            "gateway_timeout_invalid", "--timeout-seconds has excess precision"
        )
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        raise FiniteWorkflowError(
            "gateway_timeout_invalid", "--timeout-seconds is malformed"
        ) from None
    if not parsed.is_finite() or not Decimal(0) < parsed <= Decimal(5):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid", "--timeout-seconds must be in (0, 5]"
        )
    return raw


def validate_public_workflow(
    workflow: Mapping[str, Any], *, require_stock_parser: bool
) -> None:
    """Static workflow validation used by public ``validate`` and ``run``."""

    _validate_portable_workflow(workflow)
    try:
        validate_workflow_dict(workflow)
    except Exception as exc:
        if require_stock_parser and _is_unregistered_block_error(exc):
            _validate_stock_graph(workflow)
            return
        raise _stable_workflow_error(exc) from exc
    if require_stock_parser:
        _validate_stock_graph(workflow)


def validate_installed_stock_graph(workflow: Mapping[str, Any]) -> None:
    _validate_stock_graph(workflow)


def _validate_portable_workflow(value: Any) -> None:
    if not isinstance(value, Mapping):
        raise FiniteWorkflowError("workflow_invalid", "workflow JSON must be an object")
    livepeer_graph = _workflow_has_livepeer_step(value)
    _validate_workflow_input_defaults(value, check_secret_names=livepeer_graph)
    _validate_livepeer_step_portability(value)


def _validate_workflow_input_defaults(
    workflow: Mapping[str, Any], *, check_secret_names: bool = False
) -> None:
    inputs = workflow.get("inputs", [])
    if not isinstance(inputs, Sequence) or isinstance(inputs, (str, bytes)):
        return
    for declaration in inputs:
        if not isinstance(declaration, Mapping):
            continue
        input_name = declaration.get("name")
        if check_secret_names and _workflow_input_name_is_secret_shaped(input_name):
            raise FiniteWorkflowError(
                "workflow_input_name_forbidden",
                "portable Livepeer workflow input name is credential/secret-shaped",
            )
        if (
            check_secret_names
            and "default_value" in declaration
            and _workflow_default_is_secret_shaped(input_name, declaration["default_value"])
        ):
            raise FiniteWorkflowError(
                "workflow_input_default_forbidden",
                "portable Livepeer workflow input default is credential/secret-shaped",
            )


def _workflow_has_livepeer_step(workflow: Mapping[str, Any]) -> bool:
    from .block_catalog import is_livepeer_discriminator

    steps = workflow.get("steps", [])
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        return False
    return any(
        isinstance(step, Mapping)
        and is_livepeer_discriminator(str(step.get("type") or ""))
        for step in steps
    )


def _validate_livepeer_step_portability(workflow: Mapping[str, Any]) -> None:
    from .block_catalog import is_livepeer_discriminator

    steps = workflow.get("steps", [])
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        return
    for index, step in enumerate(steps):
        if not isinstance(step, Mapping):
            continue
        if is_livepeer_discriminator(str(step.get("type") or "")):
            _validate_livepeer_portable_value(step, path=f"workflow.steps[{index}]")


def _validate_livepeer_portable_value(value: Any, *, path: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = _semantic_compact(key)
            if _provider_internal_key(normalized):
                raise FiniteWorkflowError(
                    "workflow_provider_internal_forbidden",
                    f"portable workflow contains provider-internal field at {path}.{key}",
                )
            _validate_livepeer_portable_value(item, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_livepeer_portable_value(item, path=f"{path}[{index}]")
    elif isinstance(value, str) and not value.startswith("$"):
        if _URL_VALUE.search(value):
            raise FiniteWorkflowError(
                "workflow_embedded_url_forbidden",
                f"portable workflow contains an embedded URL at {path}",
            )
        if _SECRET_VALUE.search(value):
            raise FiniteWorkflowError(
                "workflow_secret_value_forbidden",
                f"portable workflow contains credential-shaped content at {path}",
            )


def _workflow_default_is_secret_shaped(name: Any, value: Any) -> bool:
    field = {str(name or ""): value}
    redacted_field = redact(field)
    if redacted_field != field or redact(value) != value:
        return True
    try:
        encoded = json.dumps(value, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return bool(_SECRET_VALUE.search(encoded))


def _workflow_input_name_is_secret_shaped(name: Any) -> bool:
    field = {str(name or ""): ""}
    return redact(field) != field


def _semantic_compact(value: Any) -> str:
    return "".join(character for character in str(value).casefold() if character.isalnum())


def _provider_internal_key(compact: str) -> bool:
    if not compact:
        return False
    if compact in {
        "defaultvalue",
        "inputs",
        "maxtokens",
        "name",
        "offering",
        "outputs",
        "prompt",
        "provider",
        "selector",
        "steps",
        "temperature",
        "type",
        "version",
    }:
        return False
    return any(term in compact for term in _PROVIDER_INTERNAL_TERMS)


def _stable_workflow_error(exc: Exception) -> FiniteWorkflowError:
    text = str(exc).casefold()
    if "unregistered block type" in text:
        return FiniteWorkflowError(
            "workflow_block_unregistered", "workflow uses an unregistered block type"
        )
    if "cycle" in text or "cyclic" in text:
        return FiniteWorkflowError(
            "workflow_cycle_detected", "workflow graph contains a cycle"
        )
    if "selector" in text or "references" in text:
        return FiniteWorkflowError(
            "workflow_selector_invalid", "workflow contains an invalid selector"
        )
    return FiniteWorkflowError("workflow_invalid", "workflow graph is malformed")


def _is_unregistered_block_error(exc: Exception) -> bool:
    return "unregistered block type" in str(exc).casefold()


def _validate_stock_graph(workflow: Mapping[str, Any]) -> None:
    try:
        from .block_catalog import livepeer_runtime_init_parameters

        configure_workflow_only_inference()
        validate_with_roboflow(workflow, require_available=True)
        from inference.core.workflows.execution_engine.core import ExecutionEngine

        ExecutionEngine.init(
            workflow_definition=deepcopy(dict(workflow)),
            init_parameters=livepeer_runtime_init_parameters(_StockValidationRuntime()),
            max_concurrent_steps=1,
        )
    except FiniteWorkflowError:
        raise
    except Exception as exc:
        raise _stable_stock_graph_error(exc) from exc


def _stable_stock_graph_error(exc: Exception) -> FiniteWorkflowError:
    nested_product_error = _nested_safe_product_error(exc)
    if nested_product_error is not None:
        return nested_product_error
    texts = tuple(_exception_texts(exc))
    compact_text = "\n".join(text.casefold() for text in texts)
    if (
        "could not resolve init parameter" in compact_text
        or ("init parameter" in compact_text and "not provided" in compact_text)
    ):
        return FiniteWorkflowError(
            "workflow_block_init_parameter_missing",
            "workflow block requires an unavailable init parameter",
        )
    if "parameter required to be set" in compact_text or "field required" in compact_text:
        return FiniteWorkflowError(
            "workflow_block_parameter_missing",
            "workflow block is missing a required parameter",
        )
    text = str(exc).casefold()
    if "cycle" in text or "cyclic" in text:
        return FiniteWorkflowError(
            "workflow_cycle_detected", "workflow graph contains a cycle"
        )
    if "selector" in text or "reference" in text:
        return FiniteWorkflowError(
            "workflow_selector_invalid", "workflow contains an invalid selector"
        )
    return FiniteWorkflowError(
        "workflow_graph_invalid", "workflow failed installed Roboflow graph validation"
    )


def _nested_safe_product_error(exc: BaseException) -> FiniteWorkflowError | None:
    stack: list[BaseException] = [exc]
    visited: set[int] = set()
    while stack and len(visited) < _MAX_EXCEPTION_CHAIN_NODES:
        current = stack.pop(0)
        if id(current) in visited:
            continue
        visited.add(id(current))
        if type(current) is FiniteWorkflowError and _is_safe_product_error(current):
            return current
        for nested in (
            current.__cause__,
            current.__context__,
            _safe_exception_attr(current, "inner_error"),
        ):
            if isinstance(nested, BaseException) and id(nested) not in visited:
                stack.append(nested)
    return None


def _safe_exception_attr(exc: BaseException, name: str) -> BaseException | None:
    try:
        value = getattr(exc, name, None)
    except Exception:
        return None
    return value if isinstance(value, BaseException) else None


def _is_safe_product_error(exc: FiniteWorkflowError) -> bool:
    if getattr(exc, "_product_origin", None) is not _PRODUCT_ERROR_ORIGIN:
        return False
    if not isinstance(exc.code, str) or not _SAFE_FAILURE_CODE.fullmatch(exc.code):
        return False
    if (
        not isinstance(exc.summary, str)
        or not exc.summary
        or len(exc.summary) > 256
        or any(character in exc.summary for character in "\r\n\x00")
        or _URL_VALUE.search(exc.summary)
        or _SECRET_VALUE.search(exc.summary)
    ):
        return False
    if not isinstance(exc.safe_result, Mapping):
        return False
    if not set(exc.safe_result).issubset(
        {"gateway_route_discovery_failure", "gateway_execution_failure", "cost"}
    ):
        return False
    try:
        encoded = json.dumps(exc.safe_result, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError):
        return False
    return (
        redact(exc.safe_result) == dict(exc.safe_result)
        and _URL_VALUE.search(encoded) is None
        and _SECRET_VALUE.search(encoded) is None
    )


def _exception_texts(exc: BaseException) -> list[str]:
    texts: list[str] = []
    seen: set[int] = set()
    pending: list[Any] = [exc]
    while pending:
        current = pending.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        texts.append(str(current))
        inner = getattr(current, "inner_error", None)
        if inner is not None:
            texts.append(str(inner))
            pending.append(inner)
        pending.append(getattr(current, "__cause__", None))
        pending.append(getattr(current, "__context__", None))
    return texts


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _contains_forbidden_observation_key(value: Any, forbidden: set[str]) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).casefold()
            if normalized in forbidden or normalized.endswith("_url"):
                return True
            if _contains_forbidden_observation_key(item, forbidden):
                return True
    elif isinstance(value, list):
        return any(_contains_forbidden_observation_key(item, forbidden) for item in value)
    return False


def _ensure_finite(value: float, *, option_name: str) -> float:
    if not math.isfinite(value):
        raise FiniteWorkflowError(
            "budget_invalid", f"{option_name} must be finite"
        )
    return value


__all__ = [
    "EnvironmentTextCompletionAdapter",
    "FiniteWorkflowError",
    "GATEWAY_M5_REVIEWED_APPLICATION",
    "GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION",
    "GATEWAY_ROUTE_DISCOVERY_PRODUCER",
    "GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION",
    "cost_from_capability_result",
    "load_gateway_route_observation",
    "load_finite_workflow",
    "parse_gateway_timeout_seconds",
    "parse_max_price_wei",
    "prepayment_run_cost",
    "unknown_run_cost",
    "validate_gateway_route_discovery_failure",
    "validate_installed_stock_graph",
    "validate_public_workflow",
]
