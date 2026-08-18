"""Legacy bounded text-completion helpers.

The public ``run --workflow`` command uses the generic Roboflow executor. This
module remains for historical direct helpers while convergence removes the
old one-block execution path.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import math
import os
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Mapping, MutableMapping, Sequence

from roboflow_livepeer_blocks.authoring import (
    TEXT_COMPLETION_BLOCK_TYPE,
    validate_with_roboflow,
    validate_workflow_dict,
)

from . import ids
from .capabilities import (
    ENDPOINT_PROVIDER,
    GATEWAY_SDK_PROVIDER,
    GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER,
    GATEWAY_CANDIDATE_IDENTITY_SCHEMA,
    RUNNER_PROVIDER,
    CapabilityRegistry,
    CapabilityManifestEntry,
    GatewaySDKProvider,
    HandlerEndpointTransport,
    RunnerProvider,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionCapabilityAdapter,
    TextCompletionInputs,
    TextCompletionProfileError,
    build_capability_registry,
)
from .cli_contract import redact
from .inference_environment import configure_workflow_only_inference
from .resources import asset_path
from .session_runtime import ArtifactStore, EventLog, SearchIndexWriter
from .session_runtime.session import Session, SessionState

FINITE_RUN_SCHEMA_VERSION = "livepeer.finite_workflow_run.v1"
GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION = "livepeer.gateway_sdk.route_observation.v3"
GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION = (
    "livepeer.gateway_sdk_primary.route_discovery_failure.v2"
)
GATEWAY_ROUTE_DISCOVERY_PRODUCER = "livepeer.cli.v1 doctor gateway_sdk"
GATEWAY_M5_REVIEWED_APPLICATION = "vllm/qwen3-coder-30b"
PRODUCTION_PROVIDERS = frozenset({ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER})
SUPPORTED_PROVIDERS = frozenset((*PRODUCTION_PROVIDERS, RUNNER_PROVIDER))

_TEXT_STEP_FIELDS = frozenset(
    {
        "type",
        "name",
        "prompt",
        "provider",
        "offering",
        "max_tokens",
        "temperature",
    }
)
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
_MAX_EXCEPTION_CHAIN_DEPTH = 8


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
    {"configuration", "runner_selector", "candidate_filter", "candidate_projection", "price_comparison", "artifact_write"}
)


def validate_gateway_route_discovery_failure(
    value: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate the only structured payload admitted through CLI workflow errors."""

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
    captured_at = document.get("captured_at")
    if captured_at is not None:
        if not isinstance(captured_at, str) or not captured_at.endswith("Z"):
            raise ValueError("route discovery capture time is invalid")
        try:
            parsed = datetime.fromisoformat(captured_at[:-1] + "+00:00")
        except ValueError as exc:
            raise ValueError("route discovery capture time is invalid") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("route discovery capture time is invalid")
    if "reviewed_application" in document and (
        document["reviewed_application"] != GATEWAY_M5_REVIEWED_APPLICATION
    ):
        raise ValueError("route discovery reviewed application is invalid")
    logical = document.get("logical_discovery_invocations")
    http_count = document.get("http_request_count")
    if type(logical) is not int or logical not in {0, 1}:
        raise ValueError("route discovery logical invocation count is invalid")
    if http_count is not None and (type(http_count) is not int or http_count < 0):
        raise ValueError("route discovery HTTP count is invalid")
    count_fields = (
        "candidate_count_total",
        "candidate_count_exact_application",
        "candidate_count_eligible",
        "candidate_count_projected",
    )
    counts = []
    for field in count_fields:
        item = document.get(field)
        if type(item) is not int or item < 0:
            raise ValueError("route discovery candidate counters are invalid")
        counts.append(item)
    if not counts[3] <= counts[2] <= counts[1] <= counts[0]:
        raise ValueError("route discovery candidate counter ordering is invalid")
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
    if dimensions is not None:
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
    tied = document.get("tied_cheapest_count")
    if type(tied) is not int or tied < 0 or type(document.get("cheapest_unique")) is not bool:
        raise ValueError("route discovery cheapest status is invalid")
    if document["cheapest_unique"] is not (tied == 1):
        raise ValueError("route discovery cheapest status is inconsistent")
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




class FiniteWorkflowError(ValueError):
    """Stable fail-closed finite workflow error."""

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
            raise ValueError("finite workflow error accepts only one safe diagnostic")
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


@dataclass(frozen=True)
class ValidatedFiniteWorkflow:
    workflow: Mapping[str, Any]
    inputs: Mapping[str, Any]
    provider: str
    resolved_step_input: Mapping[str, Any]
    workflow_sha256: str
    input_hashes: Mapping[str, str]
    inputs_sha256: str


@dataclass(frozen=True)
class FiniteWorkflowRunResult:
    session_id: str
    state: str
    session_dir: str
    workflow_path: str
    result_path: str
    events_path: str
    event_count: int
    artifact_manifest_path: str
    artifact_manifest_alias_path: str
    search_index_path: str
    search_doc_count: int
    status_path: str
    run_metadata_path: str
    workflow_sha256: str
    inputs_sha256: str
    result_sha256: str
    provider: str
    text: str
    cost: Mapping[str, Any]
    usage: Mapping[str, Any]
    provider_metadata: Mapping[str, Any]


class EnvironmentTextCompletionAdapter:
    """Safe stock-plugin default that requires runtime budget injection.

    Raw ``ExecutionEngine`` users can validate and discover the block. Actual
    execution must go through the finite runtime (or explicitly inject a test
    adapter), ensuring provider and budget checks happen before block init.
    """

    def call(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        raise FiniteWorkflowError(
            "finite_runtime_required",
            "text completion execution requires livepeer-roboflow run --workflow "
            "or an explicitly injected local fixture adapter",
        )


class _StockValidationAdapter:
    """Non-provider sentinel used only while stock Roboflow compiles the graph."""

    def call(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        raise FiniteWorkflowError(
            "stock_validation_executed",
            "stock graph validation must not execute a workflow operation",
        )


def _cost_value(status: str, value: int | None = None) -> Mapping[str, Any]:
    return {"status": status, "value": value}


def _no_payment_cost() -> Mapping[str, Any]:
    """A truthful zero-native result for work proven to stay before payment."""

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
    """Public copy of the cost shape for a proven local/pre-payment outcome."""

    return deepcopy(dict(_no_payment_cost()))


def unknown_run_cost() -> Mapping[str, Any]:
    """Safe public cost shape when execution/payment state is unavailable."""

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
    # No authenticated PymtHouse usage surface is consumed by this executor.
    # Authorization is never promoted to settlement or a USD actual.
    cost["usd"] = {"status": "unknown", "actual": None, "source": None}
    return cost


class _RecordedLocalAdapter:
    """Explicit, shipped, non-network T0/T1 fixture behind the M3 adapter."""

    def __init__(self, adapter: TextCompletionCapabilityAdapter) -> None:
        self._adapter = adapter

    def call(self, *args: Any, **kwargs: Any) -> Mapping[str, Any]:
        result = deepcopy(dict(self._adapter.call(*args, **kwargs)))
        metadata = dict(result.get("provider_metadata") or {})
        metadata.update(
            {
                "execution_mode": "recorded_local",
                "payment_handling": "none",
                "recorded": True,
                "testing_tier": "T1",
                "t2_eligible": False,
                "cost": _no_payment_cost(),
            }
        )
        result["provider_metadata"] = metadata
        return result


class _BudgetedAdapter:
    def __init__(
        self,
        adapter: Any,
        *,
        provider: str,
        options: Mapping[str, Any],
    ) -> None:
        self._adapter = adapter
        self._provider = provider
        self._options = dict(options)

    def call(self, input: Mapping[str, Any], **kwargs: Any) -> Mapping[str, Any]:
        selected = str(kwargs.get("provider") or "")
        if selected != self._provider:
            raise FiniteWorkflowError(
                "provider_mismatch",
                "workflow provider differs from the runtime-selected provider",
            )
        supplied_options = kwargs.pop("options", {})
        merged_options = {
            **(dict(supplied_options) if isinstance(supplied_options, Mapping) else {}),
            **self._options,
        }
        result = self._adapter.call(input, options=merged_options, **kwargs)
        if (
            self._provider == GATEWAY_SDK_PROVIDER
            and isinstance(result, Mapping)
            and result.get("status") == "failed"
        ):
            failure = _gateway_execution_failure_from_result(result)
            raise FiniteWorkflowError(
                str(failure["failure_code"]),
                "gateway SDK operation failed",
                gateway_execution_failure=failure,
                cost=cost_from_capability_result(result),
            )
        return result


def _gateway_execution_failure_from_result(
    result: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Project the SDK failure and cumulative ledger without identity ceremony."""

    data = result.get("data")
    metadata = result.get("provider_metadata")
    if not isinstance(data, Mapping) or not isinstance(metadata, Mapping):
        raise FiniteWorkflowError(
            "gateway_execution_failure_invalid",
            "gateway SDK failure omitted its sanitized diagnostic contract",
        )
    lifecycle = metadata.get("provider_lifecycle")
    lifecycle = dict(lifecycle) if isinstance(lifecycle, Mapping) else {}
    return {
        "schema_version": "livepeer.gateway_sdk.execution_failure.v3",
        "failure_code": data.get("code"),
        "failure_category": data.get("failure_category"),
        "failure_stage": data.get("failure_stage"),
        "exception_class": data.get("exception_class"),
        "http_status": data.get("http_status"),
        "retryable": data.get("retryable"),
        "may_have_been_charged": data.get("may_have_been_charged"),
        "payment_observed": data.get("payment_observed"),
        "completed_operation_count": data.get("completed_operation_count"),
        "command_native_budget_wei": metadata.get("command_native_budget_wei"),
        "cumulative_authorized_wei": metadata.get("cumulative_authorized_wei"),
        "authorization_ticks": metadata.get(
            "authorization_ticks",
            {"status": "unknown", "value": None, "source": "not_observable"},
        ),
        "candidate_attempts": metadata.get(
            "candidate_attempts",
            {"status": "unknown", "value": None, "source": "not_observable"},
        ),
        "runner_request_count": lifecycle.get(
            "runner_request_count",
            {"status": "unknown", "value": None, "source": "sdk_not_exposed"},
        ),
        "signer_authorization_attempt_count": lifecycle.get(
            "signer_authorization_attempt_count",
            {"status": "unknown", "value": None, "source": "not_observable"},
        ),
        "sdk_payment_challenge_behavior": "sdk_default",
    }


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


def load_gateway_route_observation(path: str | Path) -> Mapping[str, Any]:
    """Load only the sanitized doctor-produced read-only route artifact."""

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
    """Validate an exact positive uint256 user ceiling without float coercion."""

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
    """Validate the explicit reviewed-operation timeout without binary floats."""

    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            "--timeout-seconds must be an exact decimal in (0, 5] for the M5 proof",
        )
    raw = str(value)
    if not re.fullmatch(r"(?:[1-9][0-9]*|0\.[0-9]*[1-9]|[1-9][0-9]*\.[0-9]+)", raw):
        raise FiniteWorkflowError(
            "gateway_timeout_invalid",
            "--timeout-seconds must be an exact decimal in (0, 5] for the M5 proof",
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
            "gateway_timeout_invalid", "--timeout-seconds must be in (0, 5] for the M5 proof"
        )
    return raw


def parse_typed_workflow_inputs(
    workflow: Mapping[str, Any], entries: Sequence[str]
) -> Mapping[str, Any]:
    """Parse declared inputs, using ordinary authored defaults when not overridden."""

    _validate_portable_workflow(workflow)
    declarations = {
        str(item.get("name")): item
        for item in workflow.get("inputs", [])
        if isinstance(item, Mapping) and item.get("name")
    }
    for name in declarations:
        if _workflow_input_name_is_secret_shaped(name):
            raise FiniteWorkflowError(
                "workflow_input_name_forbidden",
                "finite workflow input name is credential/secret-shaped",
            )
    values: dict[str, Any] = {}
    for entry in entries:
        key, separator, raw = str(entry).partition("=")
        key = key.strip()
        if not separator or not key or not raw.strip():
            raise FiniteWorkflowError(
                "workflow_input_invalid", "--input must use KEY=JSON_VALUE"
            )
        if key not in declarations:
            raise FiniteWorkflowError(
                "workflow_input_undeclared", f"workflow does not declare input {key!r}"
            )
        if key in values:
            raise FiniteWorkflowError(
                "workflow_input_duplicate", f"workflow input {key!r} was provided twice"
            )
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FiniteWorkflowError(
                "workflow_input_invalid",
                f"workflow input {key!r} requires valid JSON",
            ) from exc
        values[key] = _validate_typed_workflow_input(key, declarations[key], value)

    for name, declaration in declarations.items():
        if name in values:
            continue
        if "default_value" in declaration:
            values[name] = _validate_typed_workflow_input(
                name, declaration, deepcopy(declaration["default_value"])
            )
            continue
        raise FiniteWorkflowError(
            "workflow_input_missing", f"required workflow input {name!r} is missing"
        )
    return values


def _validate_typed_workflow_input(
    name: str, declaration: Mapping[str, Any], value: Any
) -> Any:
    declaration_type = str(declaration.get("type") or "")
    if declaration_type in {"WorkflowParameter", "InferenceParameter"}:
        if value is None or isinstance(value, (dict, list)):
            raise FiniteWorkflowError(
                "workflow_input_type_invalid",
                f"workflow parameter {name!r} must be a non-null JSON scalar",
            )
    elif declaration_type in {"WorkflowImage", "InferenceImage"}:
        if not isinstance(value, (str, Mapping)):
            raise FiniteWorkflowError(
                "workflow_input_type_invalid",
                f"workflow image {name!r} must be a JSON string or image object",
            )
    else:
        raise FiniteWorkflowError(
            "workflow_input_type_invalid",
            f"finite workflow input type {declaration_type!r} is not admitted in M4",
        )
    return value


def validate_public_workflow(
    workflow: Mapping[str, Any], *, require_stock_parser: bool
) -> None:
    """The one structural/installed-stock path used by public validate and run."""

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


def validate_finite_workflow(
    workflow: Mapping[str, Any],
    *,
    inputs: Mapping[str, Any],
    provider: str,
    max_cost_usd: float | None = None,
    max_price_wei: str | int | None = None,
    require_stock_parser: bool = False,
) -> ValidatedFiniteWorkflow:
    """Fail closed before adapter/provider construction or any operation."""

    if provider not in SUPPORTED_PROVIDERS:
        raise FiniteWorkflowError(
            "provider_invalid", "provider must be endpoint, gateway_sdk, or runner"
        )
    if provider == GATEWAY_SDK_PROVIDER:
        if max_cost_usd is not None:
            raise FiniteWorkflowError(
                "gateway_usd_ceiling_unsupported",
                "gateway_sdk requires the enforceable --max-price-wei native budget",
            )
        parse_max_price_wei(max_price_wei)
        selected_cost = None
        option_name = "--max-price-wei"
    else:
        selected_cost = max_cost_usd
        option_name = "--max-cost-usd"
    if provider != GATEWAY_SDK_PROVIDER and (
        isinstance(selected_cost, bool) or not isinstance(selected_cost, (int, float))
    ):
        raise FiniteWorkflowError(
            "budget_invalid", f"{option_name} must be a finite number"
        )
    cost = 0.0 if selected_cost is None else float(selected_cost)
    if provider != GATEWAY_SDK_PROVIDER and (not math.isfinite(cost) or cost < 0):
        raise FiniteWorkflowError(
            "budget_invalid", f"{option_name} must be finite and non-negative"
        )
    if provider == ENDPOINT_PROVIDER and cost <= 0:
        raise FiniteWorkflowError(
            "budget_invalid", "production providers require --max-cost-usd greater than zero"
        )
    if provider == RUNNER_PROVIDER and cost != 0:
        raise FiniteWorkflowError(
            "budget_invalid", "the non-paid runner provider requires --max-cost-usd 0"
        )
    validate_public_workflow(
        workflow, require_stock_parser=require_stock_parser
    )

    steps = workflow.get("steps", [])
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)) or not steps:
        raise FiniteWorkflowError(
            "workflow_step_invalid",
            "finite text execution requires at least one workflow step",
        )
    step = steps[0]
    if not isinstance(step, Mapping):
        raise FiniteWorkflowError("workflow_step_invalid", "workflow step must be an object")
    unknown = sorted(str(key) for key in step if key not in _TEXT_STEP_FIELDS)
    if unknown:
        raise FiniteWorkflowError(
            "workflow_step_field_unknown",
            "text completion step contains unsupported fields: " + ", ".join(unknown),
        )
    if "prompt" not in step or "provider" not in step:
        raise FiniteWorkflowError(
            "workflow_step_invalid", "text completion step requires prompt and provider"
        )
    resolved = {
        key: _resolve_value(value, inputs)
        for key, value in step.items()
        if key not in {"type", "name"}
    }
    graph_provider = resolved.get("provider")
    if graph_provider != provider:
        raise FiniteWorkflowError(
            "provider_mismatch",
            f"workflow provider {graph_provider!r} does not match --provider {provider!r}",
        )
    offering = resolved.get("offering", "")
    if not isinstance(offering, str):
        raise FiniteWorkflowError(
            "workflow_input_type_invalid", "offering must resolve to a string"
        )
    request = {
        "prompt": resolved.get("prompt"),
        "max_tokens": resolved.get("max_tokens", 1),
        "temperature": resolved.get("temperature", 0.0),
        "stream": False,
        "operation_count": 1,
    }
    try:
        TextCompletionInputs.validate(request, options={"timeout_seconds": 5.0})
    except TextCompletionProfileError as exc:
        raise FiniteWorkflowError(exc.code, exc.summary) from exc
    if not _is_input_selector(step["prompt"]) or not _is_input_selector(step["provider"]):
        raise FiniteWorkflowError(
            "workflow_selector_invalid",
            "text completion prompt and provider must use declared input selectors",
        )
    canonical_workflow = _canonical_json_bytes(workflow)
    hashes = {
        key: hashlib.sha256(_canonical_json_bytes(value)).hexdigest()
        for key, value in sorted(inputs.items())
    }
    return ValidatedFiniteWorkflow(
        workflow=deepcopy(dict(workflow)),
        inputs=deepcopy(dict(inputs)),
        provider=provider,
        resolved_step_input={**request, "offering": offering},
        workflow_sha256=hashlib.sha256(canonical_workflow).hexdigest(),
        input_hashes=hashes,
        inputs_sha256=hashlib.sha256(_canonical_json_bytes(inputs)).hexdigest(),
    )


def create_recorded_local_text_completion_adapter() -> Any:
    """Load the shipped deterministic fixture for an explicit non-paid T0/T1 run."""

    fixture_path = asset_path("fixtures/m4/text-completion-recorded.json", required=True)
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FiniteWorkflowError(
            "recorded_fixture_invalid", "bundled M4 recorded fixture is invalid"
        ) from exc
    if not isinstance(fixture, Mapping):
        raise FiniteWorkflowError(
            "recorded_fixture_invalid", "bundled M4 recorded fixture must be an object"
        )
    entry = CapabilityManifestEntry(
        capability=TEXT_COMPLETION_TASK,
        offering="m4-recorded-local",
        tasks=(TEXT_COMPLETION_TASK,),
        transports=("injected-recorded",),
        providers=(RUNNER_PROVIDER,),
        sources=("bundled-m4-fixture",),
        runner_app="recorded/m4",
        work_unit="seconds",
        configured=True,
        provider_availability={RUNNER_PROVIDER: True},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={"execution_mode": "recorded_local", "recorded": True},
    )

    def recorded(*, invocation: Any, entry: Any) -> Mapping[str, Any]:
        del invocation, entry
        return deepcopy(dict(fixture))

    adapter = TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([entry]),
        providers={
            RUNNER_PROVIDER: RunnerProvider(
                HandlerEndpointTransport({"complete_text": recorded})
            )
        },
    )
    return _RecordedLocalAdapter(adapter)


def create_gateway_text_completion_adapter(
    *,
    max_price_wei: str | int,
    timeout_seconds: str | int | Decimal = "5",
    environ: Mapping[str, str] | None = None,
) -> _BudgetedAdapter:
    """Create the Decision-020 M5 canary with an enforceable native budget."""

    native_budget = parse_max_price_wei(max_price_wei)
    explicit_timeout = parse_gateway_timeout_seconds(timeout_seconds)
    registry = build_capability_registry(
        environ=dict(os.environ if environ is None else environ),
        endpoint_configured=False,
        gateway_configured=True,
    )
    matches = registry.search(
        task=TEXT_COMPLETION_TASK,
        provider=GATEWAY_SDK_PROVIDER,
        capability=TEXT_COMPLETION_TASK,
        offering="vllm-qwen3-coder-30b-sdk-canary",
    )
    if len(matches) != 1:
        raise FiniteWorkflowError(
            "provider_incompatible", "no gateway_sdk text profile exists"
        )
    entry = matches[0]
    base = TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([entry]),
        providers={GATEWAY_SDK_PROVIDER: GatewaySDKProvider.from_env(environ=environ)},
    )
    return _BudgetedAdapter(
        base,
        provider=GATEWAY_SDK_PROVIDER,
        options={
            "timeout_seconds": float(Decimal(explicit_timeout)),
            "budget": {"max_price_wei": native_budget},
        },
    )


def run_finite_workflow(
    validated: ValidatedFiniteWorkflow,
    *,
    max_cost_usd: float | None = None,
    max_price_wei: str | int | None = None,
    session_dir: str | Path,
    adapter: Any,
    engine_factory: Callable[[Mapping[str, Any], Mapping[str, Any]], Any] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> FiniteWorkflowRunResult:
    """Execute once through stock Roboflow and persist the complete safe run."""

    run_dir = Path(session_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    session = Session(
        session_id=ids.session_id(),
        pack_id=None,
        state=SessionState.CREATED,
        created_at=_now(clock),
    )
    session.transition(SessionState.STARTING)
    session.budget = (
        {"max_price_wei": parse_max_price_wei(max_price_wei)}
        if validated.provider == GATEWAY_SDK_PROVIDER
        else {"max_cost_usd": float(max_cost_usd)}
    )
    workflow_path = run_dir / "workflow.json"
    result_path = run_dir / "workflow-result.json"
    events_path = run_dir / "events.jsonl"
    status_path = run_dir / "status.json"
    metadata_path = run_dir / "run-metadata.json"
    manifest_path = run_dir / "artifact-manifest.json"
    manifest_alias_path = run_dir / "artifacts" / "manifest.json"
    search_dir = run_dir / "search-index"
    _write_json(workflow_path, validated.workflow)

    event_log = EventLog(events_path)
    event_log.append(
        _event(
            session.session_id,
            "workflow.run.started",
            {"workflow_sha256": validated.workflow_sha256, "provider": validated.provider},
            clock=clock,
        )
    )
    session.transition(SessionState.RUNNING)
    budgeted = _BudgetedAdapter(
        adapter,
        provider=validated.provider,
        options={
            "timeout_seconds": 5.0,
            "budget": (
                {"max_price_wei": parse_max_price_wei(max_price_wei)}
                if validated.provider == GATEWAY_SDK_PROVIDER
                else {
                    "max_cost_usd": float(max_cost_usd),
                    "expected_units": 1,
                    "max_total_units": 1,
                }
            ),
        },
    )
    factory = engine_factory or _stock_engine
    try:
        engine = factory(
            validated.workflow,
            {"roboflow_livepeer_blocks.text_completion_adapter": budgeted},
        )
        raw_result = engine.run(runtime_parameters=dict(validated.inputs))
        safe_result = redact(raw_result)
        projected = _require_completed_result(
            safe_result,
            provider=validated.provider,
            max_tokens=int(validated.resolved_step_input["max_tokens"]),
        )
        _write_json(result_path, safe_result)
        result_sha256 = hashlib.sha256(_canonical_json_bytes(safe_result)).hexdigest()
        capability_result = projected["result"]
        usage = dict(capability_result["usage"])
        provider_metadata = dict(capability_result["provider_metadata"])
        cost = cost_from_capability_result(capability_result)
        provider_metadata["cost"] = cost
        for capability_event in capability_result.get("events", []):
            event_log.append(
                _event(
                    session.session_id,
                    str(capability_event.get("event_type") or "capability.completed"),
                    dict(capability_event),
                    clock=clock,
                )
            )
        event_log.append(
            _event(
                session.session_id,
                "workflow.run.completed",
                {
                    "result_sha256": result_sha256,
                    "operation_count": 1,
                    "provider": validated.provider,
                    "cost": cost,
                },
                clock=clock,
            )
        )
        search = SearchIndexWriter(session.session_id, search_dir)
        search.add_document(
            {
                "kind": "summary",
                "text": str(projected.get("text") or ""),
                "metadata": {
                    "task": TEXT_COMPLETION_TASK,
                    "provider": validated.provider,
                    "result_sha256": result_sha256,
                },
            }
        )
        search.write()
        store = ArtifactStore(session.session_id, run_dir)
        store.set_uris(search_index_uri=f"memory://{session.session_id}/search/default")
        store.add("workflow", workflow_path, step_id="finite-runtime")
        store.add("workflow-result", result_path, step_id="finite-runtime")
        store.write_manifest(manifest_path)
        manifest_alias_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_alias_path.write_bytes(manifest_path.read_bytes())

        metadata = {
            "schema_version": FINITE_RUN_SCHEMA_VERSION,
            "session_id": session.session_id,
            "status": "completed",
            "task": TEXT_COMPLETION_TASK,
            "block_type": TEXT_COMPLETION_BLOCK_TYPE,
            "provider": validated.provider,
            "offering": capability_result.get("offering"),
            "execution_mode": provider_metadata.get("execution_mode", "recorded_local"),
            "evidence_class": (
                "recorded_local_t1"
                if validated.provider == RUNNER_PROVIDER
                else "provider_operation"
            ),
            "workflow_sha256": validated.workflow_sha256,
            "input_hashes": dict(validated.input_hashes),
            "inputs_sha256": validated.inputs_sha256,
            "result_sha256": result_sha256,
            "request_bounds": dict(provider_metadata.get("request_bounds") or {}),
            "budget": dict(session.budget),
            "usage": usage,
            "provider_metadata": provider_metadata,
            "cost": cost,
            "sdk": _sdk_metadata(validated.provider),
            "operation_count": 1,
            "provider_fallback": False,
            "recorded": validated.provider == RUNNER_PROVIDER,
            "testing_tier": "T1" if validated.provider == RUNNER_PROVIDER else None,
            "t2_eligible": validated.provider != RUNNER_PROVIDER,
        }
        _write_json(metadata_path, redact(metadata))
        session.transition(SessionState.COMPLETED)
        session.counts = {
            "events": event_log.count,
            "artifacts": store.count,
            "search_documents": search.count,
            "operations": 1,
        }
        status = {
            **session.to_status_dict(),
            "schema_version": FINITE_RUN_SCHEMA_VERSION,
            "workflow_sha256": validated.workflow_sha256,
            "inputs_sha256": validated.inputs_sha256,
            "result_sha256": result_sha256,
            "provider": validated.provider,
            "operation_count": 1,
            "usage": usage,
            "provider_metadata": provider_metadata,
            "cost": cost,
        }
        _write_json(status_path, redact(status))
        return FiniteWorkflowRunResult(
            session_id=session.session_id,
            state="completed",
            session_dir=str(run_dir),
            workflow_path=str(workflow_path),
            result_path=str(result_path),
            events_path=str(events_path),
            event_count=event_log.count,
            artifact_manifest_path=str(manifest_path),
            artifact_manifest_alias_path=str(manifest_alias_path),
            search_index_path=str(search_dir / "index.json"),
            search_doc_count=search.count,
            status_path=str(status_path),
            run_metadata_path=str(metadata_path),
            workflow_sha256=validated.workflow_sha256,
            inputs_sha256=validated.inputs_sha256,
            result_sha256=result_sha256,
            provider=validated.provider,
            text=str(projected.get("text") or ""),
            cost=cost,
            usage=usage,
            provider_metadata=provider_metadata,
        )
    except BaseException as exc:
        nested_product_error = _nested_safe_product_error(exc)
        public_error = nested_product_error or FiniteWorkflowError(
            "workflow_step_execution_failed",
            "workflow step execution failed",
            cost=unknown_run_cost(),
        )
        session.set_error(f"{public_error.code}: {public_error.summary}")
        session.transition(SessionState.FAILED)
        safe_failure = dict(public_error.safe_result)
        _write_json(
            status_path,
            redact(
                {
                    **session.to_status_dict(),
                    "schema_version": FINITE_RUN_SCHEMA_VERSION,
                    "workflow_sha256": validated.workflow_sha256,
                    "inputs_sha256": validated.inputs_sha256,
                    "provider": validated.provider,
                    "operation_count": 0,
                    "provider_fallback": False,
                    **safe_failure,
                }
            ),
        )
        if nested_product_error is not None:
            if nested_product_error is exc:
                raise
            raise nested_product_error from exc
        if isinstance(exc, FiniteWorkflowError):
            raise public_error from exc
        raise


def _nested_safe_product_error(exc: BaseException) -> FiniteWorkflowError | None:
    """Return only a bounded, product-origin error with a safe public payload.

    Stock Roboflow wraps block exceptions in ``StepExecutionError``.  Its
    public message, traceback object, and ``inner_error`` attribute are not a
    trusted serialization boundary, so this traversal reads only bounded
    exception links plus the stock wrapper's ``inner_error`` object and accepts
    only the exact product error type.
    """

    stack: list[BaseException] = [exc]
    visited: set[int] = set()
    for _ in range(_MAX_EXCEPTION_CHAIN_DEPTH):
        if not stack:
            break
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


def _stock_engine(workflow: Mapping[str, Any], init_parameters: Mapping[str, Any]) -> Any:
    configure_workflow_only_inference()
    from inference.core.workflows.execution_engine.core import ExecutionEngine

    return ExecutionEngine.init(
        workflow_definition=deepcopy(dict(workflow)),
        init_parameters=dict(init_parameters),
        max_concurrent_steps=1,
    )


def _require_completed_result(
    raw_result: Any, *, provider: str, max_tokens: int
) -> Mapping[str, Any]:
    if not isinstance(raw_result, list) or len(raw_result) != 1:
        raise FiniteWorkflowError(
            "workflow_result_invalid", "finite workflow must return exactly one output set"
        )
    projected = raw_result[0]
    if not isinstance(projected, Mapping):
        raise FiniteWorkflowError(
            "workflow_result_invalid", "finite workflow output must be an object"
        )
    result = projected.get("result")
    if not isinstance(result, Mapping) or result.get("status") != "completed":
        raise FiniteWorkflowError(
            "workflow_result_invalid", "workflow omitted a completed capability result"
        )
    if result.get("provider") != provider:
        raise FiniteWorkflowError(
            "provider_mismatch", "result provider differs from the selected provider"
        )
    metadata = result.get("provider_metadata")
    usage = result.get("usage")
    if not isinstance(metadata, Mapping) or not isinstance(usage, Mapping):
        raise FiniteWorkflowError(
            "workflow_result_invalid", "result omitted provider metadata or usage"
        )
    if metadata.get("provider_fallback") is not False:
        raise FiniteWorkflowError(
            "workflow_result_invalid", "result does not prove provider_fallback=false"
        )
    if usage.get("operation_count") != 1 or metadata.get("operation_count") != 1:
        raise FiniteWorkflowError(
            "workflow_result_invalid", "result does not prove exactly one operation"
        )
    completion_tokens = usage.get("completion_tokens")
    if completion_tokens is not None and (
        isinstance(completion_tokens, bool)
        or not isinstance(completion_tokens, int)
        or completion_tokens > max_tokens
    ):
        raise FiniteWorkflowError(
            "workflow_result_invalid", "completion usage exceeds the workflow bound"
        )
    return projected


def _resolve_value(value: Any, inputs: Mapping[str, Any]) -> Any:
    if isinstance(value, str) and value.startswith("$inputs."):
        name = value[len("$inputs.") :]
        if name not in inputs:
            raise FiniteWorkflowError(
                "workflow_input_missing", f"workflow references missing input {name!r}"
            )
        return inputs[name]
    return value


def _validate_portable_workflow(value: Any, *, path: str = "workflow") -> None:
    if path == "workflow" and isinstance(value, Mapping):
        livepeer_graph = _workflow_has_livepeer_step(value)
        _validate_workflow_input_defaults(value, check_secret_names=livepeer_graph)
        _validate_livepeer_step_portability(value)
        return


def _validate_workflow_input_defaults(
    workflow: Mapping[str, Any], *, check_secret_names: bool = False
) -> None:
    inputs = workflow.get("inputs", [])
    if not isinstance(inputs, Sequence) or isinstance(inputs, (str, bytes)):
        return
    for index, declaration in enumerate(inputs):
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
                "portable finite workflow input default is credential/secret-shaped",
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


def _is_input_selector(value: Any) -> bool:
    return isinstance(value, str) and value.startswith("$inputs.") and value.count(".") == 1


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
    """Compile/cycle-check with stock Roboflow before provider construction."""

    try:
        # Stock Inference snapshots its plugin-only and version-check settings
        # during import.  Configure the public CLI runtime before the parser is
        # imported; callers must not need hidden shell environment variables.
        configure_workflow_only_inference()
        validate_with_roboflow(workflow, require_available=True)
        from inference.core.workflows.execution_engine.core import ExecutionEngine

        ExecutionEngine.init(
            workflow_definition=deepcopy(dict(workflow)),
            init_parameters={
                "roboflow_livepeer_blocks.text_completion_adapter": _StockValidationAdapter()
            },
            max_concurrent_steps=1,
        )
    except FiniteWorkflowError:
        raise
    except Exception as exc:
        raise _stable_stock_graph_error(exc) from exc


def validate_installed_stock_graph(workflow: Mapping[str, Any]) -> None:
    """Apply the same installed-stock graph check used before finite execution."""

    _validate_stock_graph(workflow)


def _stable_stock_graph_error(exc: Exception) -> FiniteWorkflowError:
    nested_product_error = _nested_safe_product_error(exc)
    if nested_product_error is not None:
        return nested_product_error
    texts = tuple(_exception_texts(exc))
    compact_text = "\n".join(text.casefold() for text in texts)
    if (
        "could not resolve init parameter" in compact_text
        or (
            "init parameter" in compact_text
            and "not provided" in compact_text
        )
    ):
        return FiniteWorkflowError(
            "workflow_block_init_parameter_missing",
            "workflow block requires an unavailable init parameter",
        )
    if (
        "parameter required to be set" in compact_text
        or "field required" in compact_text
    ):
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


def _contains_forbidden_observation_key(
    value: Any, forbidden: set[str]
) -> bool:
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


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _event(
    session_id: str,
    event_type: str,
    payload: Mapping[str, Any],
    *,
    clock: Callable[[], datetime] | None,
) -> Mapping[str, Any]:
    return {
        "schema_version": "livepeer.event.v1",
        "event_id": ids.event_id(),
        "session_id": session_id,
        "event_type": event_type,
        "producer_step_id": "finite-runtime",
        "created_at": _now(clock),
        "media_start_seconds": None,
        "media_end_seconds": None,
        "confidence": None,
        "dedupe_key": None,
        "source_refs": [],
        "artifact_refs": [],
        "causal_event_ids": [],
        "payload": redact(dict(payload)),
    }


def _now(clock: Callable[[], datetime] | None) -> str:
    value = clock() if clock is not None else datetime.now(timezone.utc)
    if value.tzinfo is None or value.utcoffset() is None:
        raise FiniteWorkflowError("clock_invalid", "finite runtime clock must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _sdk_metadata(provider: str) -> Mapping[str, Any]:
    if provider != GATEWAY_SDK_PROVIDER:
        return {"used": False}
    try:
        version = importlib.metadata.version("livepeer-gateway")
    except importlib.metadata.PackageNotFoundError:
        version = "unavailable"
    return {"used": True, "distribution": "livepeer-gateway", "version": version}


__all__ = [
    "FINITE_RUN_SCHEMA_VERSION",
    "GATEWAY_M5_REVIEWED_APPLICATION",
    "GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION",
    "GATEWAY_ROUTE_DISCOVERY_PRODUCER",
    "GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION",
    "EnvironmentTextCompletionAdapter",
    "FiniteWorkflowError",
    "FiniteWorkflowRunResult",
    "ValidatedFiniteWorkflow",
    "create_gateway_text_completion_adapter",
    "cost_from_capability_result",
    "load_gateway_route_observation",
    "load_finite_workflow",
    "parse_typed_workflow_inputs",
    "parse_gateway_timeout_seconds",
    "parse_max_price_wei",
    "run_finite_workflow",
    "validate_gateway_route_discovery_failure",
    "validate_finite_workflow",
    "validate_installed_stock_graph",
    "validate_public_workflow",
]
