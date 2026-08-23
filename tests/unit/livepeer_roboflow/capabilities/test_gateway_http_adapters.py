from __future__ import annotations

import asyncio
from dataclasses import dataclass
from functools import wraps
from types import SimpleNamespace
from typing import Any

import pytest

from livepeer_roboflow.capabilities.gateway_http_adapters import (
    BufferedHTTPAdapter,
    GatewayHTTPAdapterError,
    HTTPResponseBounds,
    HTTPStreamAdapter,
    MultipartFile,
    MultipartHTTPAdapter,
    gateway_http_sdk_support,
)


def async_test(function):
    @wraps(function)
    def wrapped():
        return asyncio.run(function())

    return wrapped


@dataclass
class FakeLimits:
    remaining: float = 5.0
    active_checks: int = 0

    def raise_if_inactive(self) -> None:
        self.active_checks += 1

    def remaining_seconds(self) -> float:
        return self.remaining


class FakeStream:
    def __init__(
        self,
        *,
        content_type: str,
        lines: list[str] | None = None,
        chunks: list[bytes] | None = None,
    ) -> None:
        self.content_type = content_type
        self._lines = lines or []
        self._chunks = chunks or []
        self.closed = False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


class HangingStream(FakeStream):
    async def aiter_lines(self):
        await asyncio.sleep(1)
        yield "data: too late"


@async_test
async def test_buffered_json_uses_public_call_surface_and_preserves_policy_kwargs():
    calls: list[dict[str, Any]] = []
    authorizer = object()

    async def call_runner(
        *, payload, method, stream, runner, max_price, payment_authorizer
    ):
        calls.append(
            {
                "payload": payload,
                "method": method,
                "stream": stream,
                "runner": runner,
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        return SimpleNamespace(
            data={"answer": 42}, content=None, content_type="application/json"
        )

    limits = FakeLimits()
    result = await BufferedHTTPAdapter().execute(
        call_runner,
        payload={"prompt": "hello"},
        limits=limits,
        call_kwargs={
            "runner": "candidate",
            "max_price": 10,
            "payment_authorizer": authorizer,
        },
    )

    assert result["data"] == {"answer": 42}
    assert result["content_base64"] is None
    assert result["transport"] == "buffered_http"
    assert calls == [
        {
            "payload": {"prompt": "hello"},
            "method": "POST",
            "stream": False,
            "runner": "candidate",
            "max_price": 10,
            "payment_authorizer": authorizer,
        }
    ]
    assert limits.active_checks >= 2


@async_test
async def test_buffered_binary_is_serializable_and_bounded():
    async def call_runner(**_kwargs):
        return SimpleNamespace(
            data={}, content=b"\x00\xff", content_type="image/png"
        )

    result = await BufferedHTTPAdapter(
        bounds=HTTPResponseBounds(max_response_bytes=2)
    ).execute(call_runner, payload={}, limits=FakeLimits())
    assert result == {
        "transport": "buffered_http",
        "data": None,
        "content_base64": "AP8=",
        "content_type": "image/png",
        "response_bytes": 2,
    }

    with pytest.raises(GatewayHTTPAdapterError) as failure:
        await BufferedHTTPAdapter(
            bounds=HTTPResponseBounds(max_response_bytes=1)
        ).execute(call_runner, payload={}, limits=FakeLimits())
    assert failure.value.code == "gateway_http_response_too_large"


@async_test
async def test_sse_is_collected_to_finite_typed_events_and_always_closed():
    stream = FakeStream(
        content_type="text/event-stream",
        lines=[
            ": heartbeat",
            "event: message",
            "id: 7",
            'data: {"delta":"hello"}',
            "",
            "data: [DONE]",
            "",
            'data: {"ignored":true}',
            "",
        ],
    )

    async def call_runner(**kwargs):
        assert kwargs["stream"] is True
        return stream

    result = await HTTPStreamAdapter().execute(
        call_runner,
        payload={"stream": True},
        limits=FakeLimits(),
        framing="auto",
    )

    assert result["framing"] == "sse"
    assert result["events"] == [
        {"event": "message", "id": "7", "data": {"delta": "hello"}}
    ]
    assert result["terminated"] is True
    assert stream.closed is True


@async_test
async def test_ndjson_rejects_malformed_input_and_closes_stream():
    stream = FakeStream(
        content_type="application/x-ndjson",
        lines=['{"ok":true}', "not-json"],
    )

    async def call_runner(**_kwargs):
        return stream

    with pytest.raises(GatewayHTTPAdapterError) as failure:
        await HTTPStreamAdapter().execute(
            call_runner,
            payload={},
            limits=FakeLimits(),
        )
    assert failure.value.code == "gateway_ndjson_malformed"
    assert stream.closed is True


@async_test
async def test_byte_stream_is_bounded_and_closed_on_failure():
    stream = FakeStream(
        content_type="video/mp4",
        chunks=[b"123", b"456"],
    )

    async def call_runner(**_kwargs):
        return stream

    with pytest.raises(GatewayHTTPAdapterError) as failure:
        await HTTPStreamAdapter(
            bounds=HTTPResponseBounds(max_response_bytes=5)
        ).execute(
            call_runner,
            payload={},
            limits=FakeLimits(),
            framing="bytes",
        )
    assert failure.value.code == "gateway_http_response_too_large"
    assert stream.closed is True


@async_test
async def test_multipart_fails_before_calling_sdk_private_or_network_surfaces():
    calls = 0

    async def call_runner(*, payload=None, stream=False):
        nonlocal calls
        calls += 1

    file = MultipartFile(
        field_name="file",
        filename="sample.wav",
        content_type="audio/wav",
        content=b"RIFF",
    )
    with pytest.raises(GatewayHTTPAdapterError) as failure:
        await MultipartHTTPAdapter().execute(
            call_runner,
            fields={"model": "meeting-v0", "diarization": True},
            files=[file],
            limits=FakeLimits(),
        )
    assert failure.value.code == "gateway_sdk_multipart_unsupported"
    assert calls == 0


def test_sdk_support_probe_requires_explicit_public_parameters():
    async def current_call_runner(*, payload=None, stream=False, **_kwargs):
        pass

    async def future_call_runner(*, payload=None, stream=False, files=None):
        pass

    assert gateway_http_sdk_support(current_call_runner) == {
        "buffered_http": True,
        "http_stream": True,
        "multipart_http": False,
    }
    assert gateway_http_sdk_support(future_call_runner) == {
        "buffered_http": True,
        "http_stream": True,
        "multipart_http": True,
    }


@async_test
async def test_initial_sdk_call_obeys_runtime_deadline():
    async def call_runner(**_kwargs):
        await asyncio.sleep(1)

    with pytest.raises(GatewayHTTPAdapterError) as failure:
        await BufferedHTTPAdapter().execute(
            call_runner,
            payload={},
            limits=FakeLimits(remaining=0.001),
        )
    assert failure.value.code == "gateway_http_timeout"


@async_test
async def test_stream_iteration_obeys_runtime_deadline_and_closes():
    stream = HangingStream(content_type="text/event-stream")

    async def call_runner(**_kwargs):
        return stream

    with pytest.raises(GatewayHTTPAdapterError) as failure:
        await HTTPStreamAdapter().execute(
            call_runner,
            payload={},
            limits=FakeLimits(remaining=0.001),
        )
    assert failure.value.code == "gateway_http_timeout"
    assert stream.closed is True
