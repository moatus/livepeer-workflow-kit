"""Bounded provider-neutral ``text.completion`` canary profile.

M3 owns only this direct capability profile.  The eventual Roboflow block type
is reserved here as metadata; no block class or plugin registration belongs in
this module.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Mapping, Optional

from ..cli_contract import redact as redact_cli_credentials
from ..schemas.capability import CapabilityResult
from .gateway_call import GatewayCallProtocolError, validate_gateway_request_path
from .gateway_sdk import (
    GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER,
    GATEWAY_CANDIDATE_IDENTITY_SCHEMA,
    GATEWAY_ELIGIBLE_CANDIDATE_SET_SCHEMA,
    GATEWAY_MINIMUM_PRICE_SELECTION_POLICY,
    GatewaySDKConfigurationError,
    gateway_eligible_candidate_set_binding,
)

TEXT_COMPLETION_TASK = "text.completion"
TEXT_COMPLETION_OPERATION = "complete_text"
TEXT_COMPLETION_REQUEST_PROFILE = "openai.chat-completions@v1"
TEXT_COMPLETION_RESPONSE_PROFILE = "openai.chat-completion@v1"
TEXT_COMPLETION_BLOCK_DISCRIMINATOR = (
    "roboflow_livepeer_blocks/livepeer_text_completion@v1"
)

TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES = 256
TEXT_COMPLETION_MAX_TOKENS = 16
TEXT_COMPLETION_DEFAULT_MAX_TOKENS = 1
TEXT_COMPLETION_MIN_TEMPERATURE = 0.0
TEXT_COMPLETION_MAX_TEMPERATURE = 2.0
TEXT_COMPLETION_DEFAULT_TEMPERATURE = 0.0
TEXT_COMPLETION_DEFAULT_TIMEOUT_SECONDS = 5.0
TEXT_COMPLETION_MAX_TIMEOUT_SECONDS = 30.0
TEXT_COMPLETION_MAX_RESPONSE_UTF8_BYTES = 65536
TEXT_COMPLETION_MAX_TEXT_UTF8_BYTES = 4096
TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS = 300.0
TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS = 30.0

TEXT_COMPLETION_PROFILE_BOUNDS = {
    "prompt_utf8_bytes_max": TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES,
    "max_tokens_min": 1,
    "max_tokens_max": TEXT_COMPLETION_MAX_TOKENS,
    "max_tokens_default": TEXT_COMPLETION_DEFAULT_MAX_TOKENS,
    "temperature_min": TEXT_COMPLETION_MIN_TEMPERATURE,
    "temperature_max": TEXT_COMPLETION_MAX_TEMPERATURE,
    "temperature_default": TEXT_COMPLETION_DEFAULT_TEMPERATURE,
    "stream": False,
    "operation_count": 1,
    "timeout_seconds_default": TEXT_COMPLETION_DEFAULT_TIMEOUT_SECONDS,
    "timeout_seconds_max": TEXT_COMPLETION_MAX_TIMEOUT_SECONDS,
    "provider_fallback": False,
    "observation_max_age_seconds": TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS,
    "observation_future_skew_seconds": (
        TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS
    ),
}

_INPUT_FIELDS = frozenset(
    {"prompt", "max_tokens", "temperature", "stream", "operation_count"}
)
_OPTION_FIELDS = frozenset({"budget", "timeout_seconds"})
_CONTRACT_FIELDS = {
    "application",
    "method",
    "model_binding",
    "path_binding",
    "request_path",
    "request_media_type",
    "request_profile",
    "response_media_type",
    "response_profile",
    "served_model",
    "streaming",
    "task",
}
_CONTRACT_CONFLICT_FIELDS = {
    "metadata.gateway_sdk.application_contract.model_binding",
    "metadata.gateway_sdk.application_contract.served_model",
}
_CONTROL_KEYS = {
    "budgetpreflight",
    "cleanup",
    "decision013verified",
    "executionmode",
    "paidretrycount",
    "paymentevidenceclass",
    "paymentobserved",
    "price",
    "provider",
    "providerfallback",
    "providerlifecycle",
    "providermetadata",
    "receipt",
    "retry",
    "runnerapp",
    "session",
    "settlement",
}
_CONTROL_PREFIXES = (
    "billing",
    "candidate",
    "charge",
    "cleanup",
    "fallback",
    "manifest",
    "orchestrator",
    "payment",
    "provider",
    "receipt",
    "retry",
    "session",
    "settlement",
)
_UNSAFE_PROMPT_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class TextCompletionProfileError(ValueError):
    """Stable fail-closed profile validation error."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class TextCompletionInputs:
    prompt: str
    max_tokens: int = TEXT_COMPLETION_DEFAULT_MAX_TOKENS
    temperature: float = TEXT_COMPLETION_DEFAULT_TEMPERATURE
    stream: bool = False
    operation_count: int = 1
    timeout_seconds: float = TEXT_COMPLETION_DEFAULT_TIMEOUT_SECONDS

    @classmethod
    def validate(
        cls,
        value: Mapping[str, Any],
        *,
        options: Mapping[str, Any] | None = None,
        session: Mapping[str, Any] | None = None,
    ) -> "TextCompletionInputs":
        if not isinstance(value, Mapping):
            raise TextCompletionProfileError(
                "text_completion_input_invalid", "text completion input must be an object"
            )
        unknown = sorted(str(key) for key in value if str(key) not in _INPUT_FIELDS)
        if unknown:
            raise TextCompletionProfileError(
                "text_completion_input_field_unknown",
                "text completion input contains unsupported fields: " + ", ".join(unknown),
            )
        request_options = dict(options or {})
        unknown_options = sorted(
            str(key) for key in request_options if str(key) not in _OPTION_FIELDS
        )
        if unknown_options:
            raise TextCompletionProfileError(
                "text_completion_option_field_unknown",
                "text completion options contain unsupported fields: "
                + ", ".join(unknown_options),
            )
        if session:
            raise TextCompletionProfileError(
                "text_completion_session_forbidden",
                "text completion is one single-shot operation and accepts no session input",
            )

        prompt = value.get("prompt")
        if not isinstance(prompt, str):
            raise TextCompletionProfileError(
                "text_completion_prompt_invalid", "prompt must be a string"
            )
        if not prompt.strip():
            raise TextCompletionProfileError(
                "text_completion_prompt_empty",
                "prompt must contain at least one non-whitespace character",
            )
        if _UNSAFE_PROMPT_CONTROL.search(prompt):
            raise TextCompletionProfileError(
                "text_completion_prompt_control_character",
                "prompt contains an unsafe control character",
            )
        try:
            prompt_bytes = prompt.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise TextCompletionProfileError(
                "text_completion_prompt_invalid", "prompt must be valid UTF-8"
            ) from exc
        if len(prompt_bytes) > TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES:
            raise TextCompletionProfileError(
                "text_completion_prompt_oversized",
                f"prompt exceeds {TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES} UTF-8 bytes",
            )

        max_tokens = value.get("max_tokens", TEXT_COMPLETION_DEFAULT_MAX_TOKENS)
        if (
            isinstance(max_tokens, bool)
            or not isinstance(max_tokens, int)
            or not 1 <= max_tokens <= TEXT_COMPLETION_MAX_TOKENS
        ):
            raise TextCompletionProfileError(
                "text_completion_max_tokens_invalid",
                f"max_tokens must be an integer in [1, {TEXT_COMPLETION_MAX_TOKENS}]",
            )

        temperature = _finite_number(
            value.get("temperature", TEXT_COMPLETION_DEFAULT_TEMPERATURE),
            code="text_completion_temperature_invalid",
            field="temperature",
        )
        if not TEXT_COMPLETION_MIN_TEMPERATURE <= temperature <= TEXT_COMPLETION_MAX_TEMPERATURE:
            raise TextCompletionProfileError(
                "text_completion_temperature_invalid",
                "temperature must be finite and within [0, 2]",
            )
        if value.get("stream", False) is not False:
            raise TextCompletionProfileError(
                "text_completion_streaming_forbidden", "stream must be false"
            )
        operation_count = value.get("operation_count", 1)
        if type(operation_count) is not int or operation_count != 1:
            raise TextCompletionProfileError(
                "text_completion_operation_count_invalid",
                "text completion permits exactly one operation",
            )
        timeout = _finite_number(
            request_options.get(
                "timeout_seconds", TEXT_COMPLETION_DEFAULT_TIMEOUT_SECONDS
            ),
            code="text_completion_timeout_invalid",
            field="timeout_seconds",
        )
        if not 0 < timeout <= TEXT_COMPLETION_MAX_TIMEOUT_SECONDS:
            raise TextCompletionProfileError(
                "text_completion_timeout_invalid",
                f"timeout_seconds must be in (0, {TEXT_COMPLETION_MAX_TIMEOUT_SECONDS}]",
            )
        return cls(
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_seconds=timeout,
        )

    def application_payload(
        self, *, application: str, model: str | None = None
    ) -> dict[str, Any]:
        """Return the exact non-streaming OpenAI chat-completion JSON body."""

        return {
            "model": model or application,
            "messages": [{"role": "user", "content": self.prompt}],
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream": False,
        }

    def request_bounds(self) -> dict[str, Any]:
        encoded = self.prompt.encode("utf-8")
        return {
            "prompt_utf8_bytes": len(encoded),
            "prompt_sha256": hashlib.sha256(encoded).hexdigest(),
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "stream": False,
            "operation_count": 1,
            "timeout_seconds": self.timeout_seconds,
            "provider_fallback": False,
        }


@dataclass(frozen=True)
class TextCompletionApplicationContract:
    application: str
    request_profile: str = TEXT_COMPLETION_REQUEST_PROFILE
    response_profile: str = TEXT_COMPLETION_RESPONSE_PROFILE
    request_path: str = ""
    served_model: str = ""

    @property
    def request_model(self) -> str:
        return self.served_model or self.application

    @classmethod
    def from_entry(cls, entry: Any) -> "TextCompletionApplicationContract":
        for conflict in getattr(entry, "conflicts", ()) or ():
            field = str(conflict.get("field") or "")
            if field in _CONTRACT_CONFLICT_FIELDS:
                raise TextCompletionProfileError(
                    "sdk_application_contract_mismatch",
                    "duplicated SDK text-completion contract declarations diverge",
                )
        metadata = getattr(entry, "metadata", {})
        gateway = metadata.get("gateway_sdk") if isinstance(metadata, Mapping) else None
        contract = (
            gateway.get("application_contract")
            if isinstance(gateway, Mapping)
            else None
        )
        if not isinstance(contract, Mapping):
            raise TextCompletionProfileError(
                "sdk_application_contract_unknown",
                "SDK application has no reviewed text-completion request contract",
            )
        unknown = sorted(str(key) for key in contract if str(key) not in _CONTRACT_FIELDS)
        if unknown:
            raise TextCompletionProfileError(
                "sdk_application_contract_invalid",
                "SDK application contract contains unsupported fields: " + ", ".join(unknown),
            )
        application = str(contract.get("application") or "").strip()
        entry_application = str(getattr(entry, "runner_app", "") or "").strip()
        required = {
            "task": TEXT_COMPLETION_TASK,
            "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
            "response_profile": TEXT_COMPLETION_RESPONSE_PROFILE,
            "method": "POST",
            "path_binding": "discovery_runner_url",
            "request_media_type": "application/json",
            "response_media_type": "application/json",
            "streaming": False,
        }
        if not application or application != entry_application:
            raise TextCompletionProfileError(
                "sdk_application_contract_mismatch",
                "reviewed SDK application identity does not match the catalog binding",
            )
        for key, expected in required.items():
            if contract.get(key) != expected:
                raise TextCompletionProfileError(
                    "sdk_application_contract_incompatible",
                    f"SDK application contract field {key} is incompatible",
                )
        model_binding = contract.get("model_binding")
        if model_binding == "application":
            if str(contract.get("served_model") or "").strip():
                raise TextCompletionProfileError(
                    "sdk_application_contract_incompatible",
                    "SDK application contract field served_model is incompatible with application model_binding",
                )
            served_model = ""
        elif model_binding == "served_model":
            served_model = str(contract.get("served_model") or "").strip()
            if not served_model:
                raise TextCompletionProfileError(
                    "sdk_application_contract_incompatible",
                    "SDK application contract field served_model is required",
                )
        else:
            raise TextCompletionProfileError(
                "sdk_application_contract_incompatible",
                "SDK application contract field model_binding is incompatible",
            )
        if getattr(entry, "api_profile_id", "") != TEXT_COMPLETION_REQUEST_PROFILE:
            raise TextCompletionProfileError(
                "sdk_application_profile_mismatch",
                "catalog API profile is not the reviewed text-completion profile",
            )
        try:
            request_path = validate_gateway_request_path(
                contract.get("request_path")
            )
        except GatewayCallProtocolError as exc:
            raise TextCompletionProfileError(exc.code, exc.summary) from exc
        return cls(
            application=application,
            request_path=request_path,
            served_model=served_model,
        )


@dataclass(frozen=True)
class NormalizedTextCompletion:
    data: Mapping[str, Any]
    usage: Mapping[str, Any]
    response_sha256: str
    content_type: str


def normalize_text_completion_response(
    raw: Mapping[str, Any],
    *,
    inputs: TextCompletionInputs,
    application: str,
) -> NormalizedTextCompletion:
    """Normalize one non-streaming OpenAI chat-completion response fail closed."""

    if not isinstance(raw, Mapping):
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "text completion response must be JSON"
        )
    try:
        received_bytes = canonical_text_completion_json_bytes(raw)
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise TextCompletionProfileError(
            "text_completion_response_malformed",
            "text completion response is not bounded canonical JSON",
        ) from exc
    if len(received_bytes) > TEXT_COMPLETION_MAX_RESPONSE_UTF8_BYTES:
        raise TextCompletionProfileError(
            "text_completion_response_oversized",
            f"text completion response exceeds {TEXT_COMPLETION_MAX_RESPONSE_UTF8_BYTES} bytes",
        )
    # M2 owns provider/application identity.  A runner-supplied application
    # claim is quarantined, never compared as a trust check and never persisted
    # in ``data.raw``.  Any other quarantined provider claim remains hostile.
    persisted_raw = dict(raw)
    persisted_raw.pop("application", None)
    quarantined = persisted_raw.pop("non_authoritative_runner_claims", None)
    if quarantined is not None and not _only_quarantined_application_claim(quarantined):
        raise TextCompletionProfileError(
            "text_completion_response_control_claim",
            "text completion response contains provider-control-shaped fields",
        )
    content_type_value = persisted_raw.pop("content_type", None)
    if _contains_control_claim(persisted_raw):
        raise TextCompletionProfileError(
            "text_completion_response_control_claim",
            "text completion response contains provider-control-shaped fields",
        )
    content_type = str(content_type_value or "application/json").lower()
    if "event-stream" in content_type or "ndjson" in content_type:
        raise TextCompletionProfileError(
            "text_completion_streaming_response_forbidden",
            "streaming text-completion responses are not supported by this profile",
        )
    if not content_type.startswith("application/json"):
        raise TextCompletionProfileError(
            "text_completion_response_malformed",
            "text completion response content type must be application/json",
        )
    if raw.get("object") in {"chat.completion.chunk", "text_completion.chunk"}:
        raise TextCompletionProfileError(
            "text_completion_streaming_response_forbidden",
            "streaming text-completion responses are not supported by this profile",
        )
    response_operations = raw.get("operation_count", 1)
    if type(response_operations) is not int or response_operations != 1:
        raise TextCompletionProfileError(
            "text_completion_normalization_failed",
            "text completion response must represent exactly one operation",
        )
    choices = raw.get("choices")
    if not isinstance(choices, list) or not choices:
        raise TextCompletionProfileError(
            "text_completion_response_malformed",
            "text completion response must contain a chat-completion choice",
        )
    if len(choices) != 1:
        raise TextCompletionProfileError(
            "text_completion_normalization_failed",
            "text completion response represents more than one operation",
        )
    choice = choices[0]
    if not isinstance(choice, Mapping) or "delta" in choice:
        raise TextCompletionProfileError(
            "text_completion_streaming_response_forbidden",
            "text completion choice must be one non-streaming message",
        )
    if raw.get("object") != "chat.completion":
        raise TextCompletionProfileError(
            "text_completion_response_malformed",
            "text completion response is not a chat completion",
        )
    if type(choice.get("index")) is not int or choice.get("index") != 0:
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "completion choice index is invalid"
        )
    message = choice.get("message")
    if not isinstance(message, Mapping):
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "completion choice omits message"
        )
    text = message.get("content")
    if not isinstance(text, str):
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "completion text must be a string"
        )
    try:
        text_size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "completion text must be valid UTF-8"
        ) from exc
    if text_size > TEXT_COMPLETION_MAX_TEXT_UTF8_BYTES:
        raise TextCompletionProfileError(
            "text_completion_response_oversized",
            f"completion text exceeds {TEXT_COMPLETION_MAX_TEXT_UTF8_BYTES} UTF-8 bytes",
        )
    finish_reason = choice.get("finish_reason")
    if finish_reason is not None and (
        not isinstance(finish_reason, str) or len(finish_reason) > 64
    ):
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "finish_reason is invalid"
        )
    if message.get("role") != "assistant":
        raise TextCompletionProfileError(
            "text_completion_response_malformed",
            "completion message role must be assistant",
        )
    usage = _normalize_usage(raw.get("usage"), max_tokens=inputs.max_tokens)
    # Define the exact redacted raw document before hashing it. The document is
    # provider-shaped, so only its digest is exposed through provider metadata.
    persisted_raw = dict(redact_cli_credentials(persisted_raw))
    persisted_bytes = canonical_text_completion_json_bytes(persisted_raw)
    normalized_data: dict[str, Any] = {
        "text": text,
        "operation_count": 1,
        "content_type": "application/json",
    }
    if finish_reason is not None:
        normalized_data["finish_reason"] = finish_reason
    return NormalizedTextCompletion(
        data=normalized_data,
        usage={**usage, "operation_count": 1},
        response_sha256=hashlib.sha256(persisted_bytes).hexdigest(),
        content_type="application/json",
    )


def text_completion_discovery_view(
    entry: Any, *, now_utc: datetime | None = None
) -> dict[str, Any]:
    """Project a safe authoring/execution view for completion-like catalog rows."""

    tasks = tuple(getattr(entry, "tasks", ()) or ())
    capability = str(getattr(entry, "capability", "") or "")
    if TEXT_COMPLETION_TASK not in tasks and capability not in {
        TEXT_COMPLETION_TASK,
        "openai:chat-completions",
    }:
        return {}
    try:
        contract = TextCompletionApplicationContract.from_entry(entry)
        compatible = True
        reason = "live_discovery_required"
        application = contract.application
    except TextCompletionProfileError as exc:
        compatible = False
        reason = exc.code
        application = str(getattr(entry, "runner_app", "") or "")
    availability = getattr(entry, "provider_availability", {})
    configured = bool(
        isinstance(availability, Mapping) and availability.get("gateway_sdk", False)
    )
    if compatible:
        observed, freshness_reason = _compatible_route_observation(
            entry,
            application=application,
            now_utc=now_utc,
        )
    else:
        observed, freshness_reason = None, "observation_not_evaluated_incompatible"
    executable = compatible and configured and observed is not None
    if compatible and not configured:
        reason = "gateway_sdk_not_configured"
    elif executable:
        reason = "compatible_observed"
    if observed is not None and not configured:
        freshness_reason = "observation_fresh_uncredentialed"
    metadata = getattr(entry, "metadata", {})
    gateway = metadata.get("gateway_sdk") if isinstance(metadata, Mapping) else {}
    expected_price_unit = (
        gateway.get("expected_price_unit") or gateway.get("price_unit")
        if isinstance(gateway, Mapping)
        else ""
    )
    result = {
        "task_identity": TEXT_COMPLETION_TASK,
        "reviewed_application": application,
        "expected_execution_mode": "single_shot",
        "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
        "block_type": TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
        "input_schema": {
            "prompt": "string",
            "max_tokens": f"integer:1..{TEXT_COMPLETION_MAX_TOKENS}",
            "temperature": "number:0..2",
            "stream": "false",
        },
        "output_schema": {
            "text": "string",
            "finish_reason": "string|null",
            "usage": "object",
            "operation_count": "const:1",
        },
        "expected_price_unit": str(
            expected_price_unit or getattr(entry, "work_unit", "") or ""
        ),
        "profile_bounds": dict(TEXT_COMPLETION_PROFILE_BOUNDS),
        "compatibility_status": (
            "compatible_observed"
            if executable
            else "compatible_unverified"
            if compatible
            else "incompatible"
        ),
        "configuration_status": (
            "configured_unverified" if configured else "not_configured"
        ),
        "live_refresh_required": not executable,
        "observation_max_age_seconds": TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS,
        "observation_future_skew_seconds": (
            TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS
        ),
        "observation_freshness_reason": freshness_reason,
        "executable": executable,
        "executable_reason": reason,
    }
    if executable and observed is not None:
        result.update(
            {
                "availability": True,
                "application": observed["application"],
                "execution_mode": observed["execution_mode"],
                "captured_at": observed["captured_at"],
                "price_unit": observed["price"]["unit"],
                "price_value": observed["price"]["value"],
                "price_currency": observed["price"]["currency"],
                "observation_source": observed["source"],
                "candidate_identity_hash": observed["candidate_identity_hash"],
                "candidate_identity_schema": observed[
                    "candidate_identity_schema"
                ],
                "candidate_identity_field_set": list(
                    observed["candidate_identity_field_set"]
                ),
                "cheapest_unique": observed["cheapest_unique"],
                "tied_minimum_count": observed["tied_minimum_count"],
                "selection_policy_version": observed["selection_policy_version"],
                "selected_candidate_identity_hash": observed[
                    "selected_candidate_identity_hash"
                ],
                "eligible_candidate_set_digest_sha256": observed[
                    "eligible_candidate_set_digest_sha256"
                ],
            }
        )
    return result


def canonical_text_completion_json_bytes(document: Mapping[str, Any]) -> bytes:
    """Return the deterministic bytes used for persisted raw response hashes."""

    return json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def _only_quarantined_application_claim(value: Any) -> bool:
    if not isinstance(value, Mapping) or set(value) != {"data"}:
        return False
    data = value.get("data")
    return isinstance(data, Mapping) and set(data) == {"application"}


def _compatible_route_observation(
    entry: Any,
    *,
    application: str,
    now_utc: datetime | None,
) -> tuple[Mapping[str, Any] | None, str]:
    metadata = getattr(entry, "metadata", {})
    gateway = metadata.get("gateway_sdk") if isinstance(metadata, Mapping) else None
    observation = (
        gateway.get("route_observation") if isinstance(gateway, Mapping) else None
    )
    if not isinstance(observation, Mapping):
        return None, "observation_missing"
    required = {
        "application",
        "available",
        "captured_at",
        "execution_mode",
        "fresh",
        "kind",
        "network_read_only",
        "price",
        "source",
        "candidate_identity_hash",
        "candidate_identity_schema",
        "candidate_identity_field_set",
        "eligible_candidate_set_schema",
        "eligible_candidate_set_contract",
        "eligible_candidate_set_digest_sha256",
        "tied_minimum_candidate_identity_hashes",
        "tied_minimum_count",
        "selection_policy_version",
        "selected_candidate_identity_hash",
        "compatible_candidate_count",
        "cheapest_index",
        "cheapest_unique",
        "selection_performed",
    }
    if not required.issubset(observation):
        return None, "observation_incomplete"
    price = observation.get("price")
    if not isinstance(price, Mapping) or not {
        "currency",
        "unit",
        "value",
    }.issubset(price):
        return None, "observation_incomplete"
    expected_unit = str(
        gateway.get("expected_price_unit") or gateway.get("price_unit") or ""
    )
    captured_at = observation.get("captured_at")
    source = observation.get("source")
    if not isinstance(captured_at, str) or not captured_at.strip():
        return None, "observation_timestamp_invalid"
    try:
        captured_time = datetime.fromisoformat(
            captured_at.replace("Z", "+00:00")
        )
    except ValueError:
        return None, "observation_timestamp_invalid"
    if captured_time.tzinfo is None or captured_time.utcoffset() is None:
        return None, "observation_timestamp_naive"
    clock = now_utc or datetime.now(timezone.utc)
    if clock.tzinfo is None or clock.utcoffset() is None:
        return None, "observation_clock_naive"
    if observation.get("fresh") is not True:
        return None, "observation_supplier_not_fresh"
    if (
        observation.get("kind") != "read_only_route_discovery"
        or observation.get("network_read_only") is not True
        or source
        not in {
            "live_sdk_read_only_discovery",
            "recorded_sdk_read_only_discovery",
        }
    ):
        return None, "observation_source_untrusted"
    if (
        observation.get("application") != application
        or observation.get("execution_mode") != "single_shot"
        or price.get("unit") != expected_unit
        or price.get("currency") != "wei"
    ):
        return None, "observation_route_mismatch"
    if observation.get("available") is not True:
        return None, "observation_route_unavailable"
    if isinstance(price.get("value"), bool) or isinstance(price.get("value"), float):
        return None, "observation_incomplete"
    if not isinstance(price.get("value"), (str, int)):
        return None, "observation_incomplete"
    price_text = str(price.get("value"))
    if (
        not price_text
        or price_text != price_text.strip()
        or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", price_text)
    ):
        return None, "observation_incomplete"
    try:
        price_decimal = Decimal(price_text)
    except InvalidOperation:
        return None, "observation_incomplete"
    if (
        not price_decimal.is_finite()
        or price_decimal < 0
        or price_decimal != price_decimal.to_integral_value()
    ):
        return None, "observation_incomplete"
    identity_hash = observation.get("candidate_identity_hash")
    identity_schema = observation.get("candidate_identity_schema")
    identity_field_set = observation.get("candidate_identity_field_set")
    required_identity_fields = {
        "application",
        "execution_mode",
        "price.value",
        "price.currency",
        "price.unit",
    }
    if (
        not isinstance(identity_hash, str)
        or not re.fullmatch(r"[0-9a-f]{64}", identity_hash)
        or identity_schema != GATEWAY_CANDIDATE_IDENTITY_SCHEMA
        or not isinstance(identity_field_set, list)
        or identity_field_set
        != [
            field
            for field in GATEWAY_CANDIDATE_IDENTITY_FIELD_ORDER
            if field in identity_field_set
        ]
        or len(identity_field_set) != len(set(identity_field_set))
        or not required_identity_fields.issubset(identity_field_set)
    ):
        return None, "observation_candidate_binding_invalid"
    candidate_set_contract = observation.get("eligible_candidate_set_contract")
    if not isinstance(candidate_set_contract, list):
        return None, "observation_candidate_set_binding_invalid"
    try:
        recomputed_set = gateway_eligible_candidate_set_binding(
            candidate_set_contract
        )
    except GatewaySDKConfigurationError:
        return None, "observation_candidate_set_binding_invalid"
    if (
        observation.get("eligible_candidate_set_schema")
        != GATEWAY_ELIGIBLE_CANDIDATE_SET_SCHEMA
        or observation.get("selection_policy_version")
        != GATEWAY_MINIMUM_PRICE_SELECTION_POLICY
        or any(
            observation.get(field) != recomputed_set.get(field)
            for field in (
                "eligible_candidate_set_schema",
                "eligible_candidate_set_contract",
                "eligible_candidate_set_digest_sha256",
                "tied_minimum_candidate_identity_hashes",
                "tied_minimum_count",
                "selection_policy_version",
                "selected_candidate_identity_hash",
            )
        )
        or observation.get("compatible_candidate_count")
        != len(candidate_set_contract)
        or observation.get("candidate_identity_hash")
        != recomputed_set.get("selected_candidate_identity_hash")
        or observation.get("selected_candidate_identity_hash")
        not in observation.get("tied_minimum_candidate_identity_hashes", [])
        or observation.get("cheapest_unique")
        is not (observation.get("tied_minimum_count") == 1)
    ):
        return None, "observation_candidate_set_binding_invalid"
    selected_contract = next(
        (
            item
            for item in candidate_set_contract
            if item.get("candidate_identity_hash")
            == observation.get("selected_candidate_identity_hash")
        ),
        None,
    )
    if (
        not isinstance(selected_contract, Mapping)
        or selected_contract.get("candidate_identity_schema") != identity_schema
        or selected_contract.get("candidate_identity_field_set") != identity_field_set
        or selected_contract.get("price") != price
    ):
        return None, "observation_candidate_set_binding_invalid"
    if (
        observation.get("selection_performed") is not False
        or observation.get("cheapest_index") != 0
        or type(observation.get("compatible_candidate_count")) is not int
        or observation.get("compatible_candidate_count", 0) < 1
    ):
        return None, "observation_cheapest_binding_invalid"
    age_seconds = (
        clock.astimezone(timezone.utc) - captured_time.astimezone(timezone.utc)
    ).total_seconds()
    if age_seconds < -TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS:
        return None, "observation_timestamp_future"
    if age_seconds > TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS:
        return None, "observation_stale"
    return observation, "observation_fresh"


def _normalize_usage(value: Any, *, max_tokens: int) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "token usage must be an object"
        )
    allowed = (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "duration_seconds",
        "provider_billed_seconds",
    )
    result: dict[str, Any] = {}
    for key in allowed:
        if key not in value:
            continue
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise TextCompletionProfileError(
                "text_completion_response_malformed", f"usage.{key} must be numeric"
            )
        number = float(item)
        if not math.isfinite(number) or number < 0:
            raise TextCompletionProfileError(
                "text_completion_response_malformed", f"usage.{key} must be finite"
            )
        if key.endswith("tokens") and number != int(number):
            raise TextCompletionProfileError(
                "text_completion_response_malformed", f"usage.{key} must be an integer"
            )
        result[key] = int(number) if key.endswith("tokens") else item
    if result.get("completion_tokens", 0) > max_tokens:
        raise TextCompletionProfileError(
            "text_completion_response_oversized",
            "reported completion tokens exceed the request bound",
        )
    if (
        "total_tokens" in result
        and "prompt_tokens" in result
        and "completion_tokens" in result
        and result["total_tokens"] != result["prompt_tokens"] + result["completion_tokens"]
    ):
        raise TextCompletionProfileError(
            "text_completion_response_malformed", "reported token usage is inconsistent"
        )
    return result


def _finite_number(value: Any, *, code: str, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TextCompletionProfileError(code, f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise TextCompletionProfileError(code, f"{field} must be a finite number")
    return result


def _normalized_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _contains_control_claim(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = _normalized_key(key)
            if normalized in _CONTROL_KEYS or normalized.startswith(_CONTROL_PREFIXES):
                return True
            if _contains_control_claim(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_control_claim(item) for item in value)
    return False


class TextCompletionCapabilityAdapter:
    """Legacy direct adapter whose domain behavior lives with text completion."""

    task = TEXT_COMPLETION_TASK
    operation = TEXT_COMPLETION_OPERATION

    def __init__(
        self,
        *,
        registry: Any,
        providers: Mapping[str, Any],
    ) -> None:
        self.registry = registry
        self.providers = dict(providers)

    async def acall(
        self,
        input: Optional[Mapping[str, Any]] = None,
        *,
        provider: Optional[str] = None,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
        transport: Optional[str] = None,
        options: Optional[Mapping[str, Any]] = None,
        session: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if provider is None:
            from .adapters import CapabilityProviderError

            raise CapabilityProviderError(
                "text completion requires an explicit provider; no fallback is allowed"
            )
        provider_impl = self.providers.get(provider)
        if provider_impl is None:
            from .adapters import CapabilityProviderError

            raise CapabilityProviderError(f"provider {provider!r} is not configured")
        entry = self.registry.require(
            task=self.task,
            provider=provider,
            capability=capability,
            offering=offering,
            transport=transport,
        )
        try:
            inputs = TextCompletionInputs.validate(
                dict(input or {}), options=options, session=session
            )
            application = ""
            invocation_input: Mapping[str, Any] = {
                "prompt": inputs.prompt,
                "max_tokens": inputs.max_tokens,
                "temperature": inputs.temperature,
                "stream": False,
                "operation_count": 1,
            }
            if provider == "gateway_sdk":
                contract = TextCompletionApplicationContract.from_entry(entry)
                application = contract.application
                if application != str(entry.runner_app or "").strip():
                    raise TextCompletionProfileError(
                        "sdk_application_contract_mismatch",
                        "selected application differs from the reviewed request contract",
                    )
                invocation_input = inputs.application_payload(
                    application=application,
                    model=contract.request_model,
                )
            from .adapters import CapabilityInvocation

            invocation = CapabilityInvocation(
                task=self.task,
                operation=self.operation,
                capability=entry.capability,
                offering=entry.offering,
                input=dict(invocation_input),
                options=dict(options or {}),
                session={},
            )
        except TextCompletionProfileError as exc:
            return _text_completion_profile_failure(
                provider=str(provider),
                entry=entry,
                error=exc,
            )
        result = await provider_impl.aexecute(invocation, entry)
        if result.get("status") != "completed":
            return result
        try:
            normalized = normalize_text_completion_response(
                result.get("data", {}),
                inputs=inputs,
                application=application or entry.runner_app or entry.offering,
            )
        except TextCompletionProfileError as exc:
            return _text_completion_profile_failure(
                provider=str(provider),
                entry=entry,
                error=exc,
                base_result=result,
            )
        metadata = dict(result.get("provider_metadata") or {})
        metadata.update(
            {
                "task_identity": TEXT_COMPLETION_TASK,
                "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
                "reserved_block_discriminator": TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
                "request_bounds": inputs.request_bounds(),
                "response_sha256": normalized.response_sha256,
                "response_content_type": normalized.content_type,
                "operation_count": 1,
                "provider_fallback": False,
            }
        )
        return {
            **result,
            "data": dict(normalized.data),
            "usage": dict(normalized.usage),
            "provider_metadata": metadata,
        }

    def call(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        from .adapters import _run_sync

        return _run_sync(self.acall(*args, **kwargs))


def _text_completion_profile_failure(
    *,
    provider: str,
    entry: Any,
    error: TextCompletionProfileError,
    base_result: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Return no hostile/raw response material on a profile validation failure."""

    prior = dict(base_result or {})
    prior_metadata = prior.get("provider_metadata")
    metadata = (
        dict(prior_metadata)
        if provider == "gateway_sdk" and isinstance(prior_metadata, Mapping)
        else {
            "sources": list(entry.sources),
            "transports": list(entry.transports),
            "runner_app": entry.runner_app,
        }
    )
    metadata.update(
        {
            "task_identity": TEXT_COMPLETION_TASK,
            "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
            "provider_fallback": False,
            "response_rejected": bool(base_result),
        }
    )
    may_have_been_charged = bool(base_result) and provider == "gateway_sdk"
    return CapabilityResult(
        capability=entry.capability,
        offering=entry.offering,
        provider=provider,
        status="failed",
        data={
            "code": error.code,
            "error": error.summary,
            "retryable": False,
            "may_have_been_charged": may_have_been_charged,
        },
        events=[
            {
                "event_type": "capability.failed",
                "capability": entry.capability,
                "offering": entry.offering,
                "provider": provider,
                "code": error.code,
            }
        ],
        artifacts=[],
        usage={},
        provider_metadata=metadata,
        session=(
            dict(prior["session"])
            if provider == "gateway_sdk" and isinstance(prior.get("session"), Mapping)
            else {}
        ),
    ).model_dump(mode="json")


__all__ = [
    "NormalizedTextCompletion",
    "TEXT_COMPLETION_BLOCK_DISCRIMINATOR",
    "TEXT_COMPLETION_DEFAULT_MAX_TOKENS",
    "TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES",
    "TEXT_COMPLETION_MAX_TIMEOUT_SECONDS",
    "TEXT_COMPLETION_MAX_TOKENS",
    "TEXT_COMPLETION_OPERATION",
    "TEXT_COMPLETION_PROFILE_BOUNDS",
    "TEXT_COMPLETION_REQUEST_PROFILE",
    "TEXT_COMPLETION_RESPONSE_PROFILE",
    "TEXT_COMPLETION_TASK",
    "TextCompletionApplicationContract",
    "TextCompletionCapabilityAdapter",
    "TextCompletionInputs",
    "TextCompletionProfileError",
    "normalize_text_completion_response",
    "text_completion_discovery_view",
]
