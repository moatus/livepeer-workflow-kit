"""Bounded text.completion recorded-adapter contracts."""


from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping

import pytest

from scripts.evidence_trust import assert_secret_free
from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    CapabilityRegistry,
    TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
    TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES,
    TEXT_COMPLETION_MAX_TOKENS,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    build_capability_registry,
)
from livepeer_roboflow.cli_contract import envelope, redact
from tests.support.gateway_sdk_text_completion import (
    APPLICATION,
    OBSERVATION_NOW,
    _TextCompletionProtocol,
    _entry,
    _recorded_adapter,
    _response,
    _route_observation,
    _run_protocol,
    _sdk_adapter,
    livepeer_gateway,
)


def test_t0_recorded_direct_adapter_is_bounded_normalized_and_single_call() -> None:
    calls: list[Any] = []

    def handler(*, invocation: Any, entry: Any) -> Mapping[str, Any]:
        calls.append((invocation, entry))
        return _response()

    result = _recorded_adapter(handler).call(
        {"prompt": "Reply with OK."},
        provider="endpoint",
        options={"timeout_seconds": 5},
    )

    assert len(calls) == 1
    invocation, _ = calls[0]
    assert invocation.task == TEXT_COMPLETION_TASK
    assert invocation.input == {
        "prompt": "Reply with OK.",
        "max_tokens": 1,
        "temperature": 0.0,
        "stream": False,
        "operation_count": 1,
    }
    assert result["status"] == "completed"
    assert result["data"]["text"] == "OK"
    assert result["data"]["finish_reason"] == "stop"
    assert result["data"]["operation_count"] == 1
    assert result["data"]["content_type"] == "application/json"
    assert "raw" not in result["data"]
    assert "model" not in result["data"]
    assert "raw_sha256" not in result["data"]
    assert len(result["provider_metadata"]["response_sha256"]) == 64
    assert result["usage"] == {
        "prompt_tokens": 4,
        "completion_tokens": 1,
        "total_tokens": 5,
        "operation_count": 1,
    }
    metadata = result["provider_metadata"]
    assert metadata["task_identity"] == TEXT_COMPLETION_TASK
    assert metadata["reserved_block_discriminator"] == (
        TEXT_COMPLETION_BLOCK_DISCRIMINATOR
    )
    assert metadata["request_bounds"]["max_tokens"] == 1
    assert "product_retry_count" not in metadata["request_bounds"]
    assert "sdk_max_payment_challenge_retries" not in metadata["request_bounds"]
    assert metadata["request_bounds"]["provider_fallback"] is False


@pytest.mark.parametrize(
    ("input_value", "options", "code"),
    [
        ({"prompt": "x" * (TEXT_COMPLETION_MAX_PROMPT_UTF8_BYTES + 1)}, {}, "text_completion_prompt_oversized"),
        ({"prompt": "ok", "max_tokens": 0}, {}, "text_completion_max_tokens_invalid"),
        ({"prompt": "ok", "max_tokens": TEXT_COMPLETION_MAX_TOKENS + 1}, {}, "text_completion_max_tokens_invalid"),
        ({"prompt": "ok", "temperature": math.inf}, {}, "text_completion_temperature_invalid"),
        ({"prompt": "ok", "temperature": -0.1}, {}, "text_completion_temperature_invalid"),
        ({"prompt": "ok", "stream": True}, {}, "text_completion_streaming_forbidden"),
        ({"prompt": "ok", "operation_count": 2}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": True}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": 1.0}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": Decimal("1")}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": "ok", "operation_count": "1"}, {}, "text_completion_operation_count_invalid"),
        ({"prompt": ""}, {}, "text_completion_prompt_empty"),
        ({"prompt": " \t\r\n"}, {}, "text_completion_prompt_empty"),
        ({"prompt": "unsafe\x00prompt"}, {}, "text_completion_prompt_control_character"),
        ({"prompt": "unsafe\x1fprompt"}, {}, "text_completion_prompt_control_character"),
        ({"prompt": "ok", "model": APPLICATION}, {}, "text_completion_input_field_unknown"),
        ({"prompt": "ok"}, {"timeout_seconds": 31}, "text_completion_timeout_invalid"),
        ({"prompt": "ok"}, {"provider_fallback": "endpoint"}, "text_completion_option_field_unknown"),
        ({"prompt": "ok"}, {"product_retry_count": 1}, "text_completion_option_field_unknown"),
        ({"prompt": "ok"}, {"max_payment_challenge_retries": 1}, "text_completion_option_field_unknown"),
    ],
)
def test_t0_invalid_bounds_fail_before_recorded_operation(
    input_value: Mapping[str, Any], options: Mapping[str, Any], code: str
) -> None:
    calls = 0

    def handler(**_: Any) -> Mapping[str, Any]:
        nonlocal calls
        calls += 1
        return _response()

    result = _recorded_adapter(handler).call(
        input_value, provider="endpoint", options=options
    )
    assert calls == 0
    assert result["status"] == "failed"
    assert result["data"]["code"] == code
    assert result["provider_metadata"]["provider_fallback"] is False
    assert "paid_retry_count" not in result["provider_metadata"]


def test_t0_prompt_utf8_boundary_fuzz_matrix() -> None:
    calls = 0

    def handler(**_: Any) -> Mapping[str, Any]:
        nonlocal calls
        calls += 1
        return _response()

    adapter = _recorded_adapter(handler)
    valid_prompts = [
        "x" * 256,
        "é" * 128,
        "🙂" * 64,
        "line one\nline two\t✓",
    ]
    for prompt in valid_prompts:
        result = adapter.call({"prompt": prompt}, provider="endpoint")
        assert result["status"] == "completed"
        assert result["provider_metadata"]["request_bounds"]["prompt_utf8_bytes"] <= 256
    invalid_prompts = [
        ("é" * 128 + "x", "text_completion_prompt_oversized"),
        ("🙂" * 64 + "x", "text_completion_prompt_oversized"),
        ("safe\u0085unsafe", "text_completion_prompt_control_character"),
    ]
    for prompt, code in invalid_prompts:
        result = adapter.call({"prompt": prompt}, provider="endpoint")
        assert result["status"] == "failed"
        assert result["data"]["code"] == code
    assert calls == len(valid_prompts)


@pytest.mark.parametrize(
    ("hostile", "code"),
    [
        ({"choices": []}, "text_completion_response_malformed"),
        ({**_response(), "choices": [*_response()["choices"], *_response()["choices"]]}, "text_completion_normalization_failed"),
        ({**_response(), "object": "chat.completion.chunk"}, "text_completion_streaming_response_forbidden"),
        ({**_response(), "object": "text_completion"}, "text_completion_response_malformed"),
        ({**_response(), "operation_count": 1.0}, "text_completion_normalization_failed"),
        ({**_response(), "provider_metadata": {"payment_observed": True}}, "text_completion_response_control_claim"),
        ({**_response(), "usage": {"completion_tokens": 2}}, "text_completion_response_oversized"),
        ({**_response("x" * 4097)}, "text_completion_response_oversized"),
    ],
)
def test_t0_hostile_or_malformed_responses_are_contained(
    hostile: Mapping[str, Any], code: str
) -> None:
    result = _recorded_adapter(lambda **_: hostile).call(
        {"prompt": "ok"}, provider="endpoint"
    )
    serialized = json.dumps(result)
    assert result["status"] == "failed"
    assert result["data"]["code"] == code
    assert "payment_observed" not in serialized
    assert "x" * 512 not in serialized


def test_runner_application_claim_is_non_authoritative_and_not_hashed_unpersisted() -> None:
    response = {
        **_response("café"),
        "application": "forged/different-app",
        "content_type": "application/json; charset=utf-8",
        "content": {"format": "json", "value": "café"},
        "raw_sha256": "provider-only-hash-claim",
    }
    result = _recorded_adapter(lambda **_: response).call(
        {"prompt": "valid\nUTF-8 ✓"}, provider="endpoint"
    )
    assert result["status"] == "completed"
    assert "raw" not in result["data"]
    assert "model" not in result["data"]
    assert "raw_sha256" not in result["data"]
    assert len(result["provider_metadata"]["response_sha256"]) == 64
    assert "forged/different-app" not in json.dumps(result)


def test_text_completion_discriminator_is_registered_exactly_once() -> None:
    """The text-completion discriminator is registered by exactly one block."""

    from typing import get_args

    from roboflow_livepeer_blocks import load_blocks

    block_types = []
    for block in load_blocks():
        annotation = block.get_manifest().model_fields["type"].annotation
        block_types.extend(value for value in get_args(annotation) if isinstance(value, str))
    assert (
        TEXT_COMPLETION_BLOCK_DISCRIMINATOR
        == "roboflow_livepeer_blocks/livepeer_text_completion@v1"
    )
    assert block_types.count(TEXT_COMPLETION_BLOCK_DISCRIMINATOR) == 1
