"""Canonical hand-rolled fakes shared by tiered tests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Mapping


class FakeHTTPResponse:
    def __init__(
        self,
        body: Any,
        status_code: int = 200,
        headers: Mapping[str, Any] | None = None,
        *,
        json_body_text: bool = True,
    ) -> None:
        self._body = body
        self.status_code = status_code
        self.headers = dict(headers or {})
        if json_body_text and isinstance(body, (dict, list)):
            self.text = json.dumps(body)
        else:
            self.text = str(body)

    def json(self) -> Any:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeGatewaySDK:
    def __init__(self, responses: Mapping[str, Any]) -> None:
        self.responses = dict(responses)
        self.selector_calls: list[Mapping[str, Any]] = []
        self.call_runner_calls: list[Mapping[str, Any]] = []

    async def runner_selector(
        self,
        *,
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        discovery_url: str | None = None,
        discovery_headers: Mapping[str, str] | None = None,
        orchestrators: list[str] | None = None,
        app: str | None = None,
        timeout: float = 5.0,
    ) -> Any:
        self.selector_calls.append(
            {
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "discovery_url": discovery_url,
                "discovery_headers": dict(discovery_headers or {}),
                "orchestrators": list(orchestrators or []),
                "app": app,
                "timeout": timeout,
            }
        )
        return SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    runner_id=f"fake-{app}",
                    url="https://runner.invalid",
                    app=app,
                    mode="single-shot",
                )
            ]
        )

    async def call_runner(
        self,
        *,
        runner: Any,
        runner_url: str = "",
        payload: Mapping[str, Any],
        method: str = "POST",
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
        stream: bool = False,
    ) -> Any:
        self.call_runner_calls.append(
            {
                "runner": runner,
                "payload": dict(payload),
                "method": method,
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "timeout": timeout,
                "stream": stream,
                **({"runner_url": runner_url} if runner_url else {}),
            }
        )
        response = self.responses[str(runner.app)]
        body = response(dict(payload), str(runner.app)) if callable(response) else response
        if isinstance(body, SimpleNamespace):
            return body
        return SimpleNamespace(data=body, content=None, content_type="application/json")

    async def reserve_session(self, **_kwargs: Any) -> Any:
        return SimpleNamespace()

    async def start_scope(self, _orch_url: Any, _req: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace()


class FakeRealtimeHttpClient:
    def __init__(
        self,
        *,
        close_billed_value_wei: int = 10,
        close_refund_wei: int = 10,
    ) -> None:
        self.calls: list[tuple[str, str, Mapping[str, Any]]] = []
        self.close_billed_value_wei = close_billed_value_wei
        self.close_refund_wei = close_refund_wei

    def get(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append(("get", url, kwargs))
        if url.endswith("/v1/capabilities"):
            return FakeHTTPResponse(
                {
                    "items": [
                        {
                            "name": "openai:audio-transcriptions",
                            "work_unit": "seconds",
                            "offerings": [
                                {
                                    "id": "nemo-meeting-stream",
                                    "work_unit": "seconds",
                                    "extra": {
                                        "interaction_mode": "ws-realtime@v0",
                                        "streaming": {"sample_rate": 16000},
                                    },
                                }
                            ],
                        }
                    ]
                }
            )
        raise RuntimeError(f"unexpected realtime GET URL: {url}")

    def post(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append(("post", url, kwargs))
        if url.endswith("/v1/sessions"):
            return FakeHTTPResponse(
                {
                    "session_id": "loc-session-1",
                    "work_id": "work-1",
                    "broker_url": "https://broker.example",
                    "mode": "ws-realtime@v0",
                    "payment_envelope": "pay",
                    "expected_value_wei": 10,
                    "funded_value_wei": 20,
                    "refill_endpoint": "/v1/sessions/loc-session-1/refill",
                    "close_endpoint": "/v1/sessions/loc-session-1/close",
                    "opened_at": "2026-06-11T17:00:00Z",
                }
            )
        if url.endswith("/close"):
            return FakeHTTPResponse(
                {
                    "session_id": "loc-session-1",
                    "work_id": "work-1",
                    "actual_units": kwargs["json"]["actual_units"],
                    "billed_value_wei": self.close_billed_value_wei,
                    "refund_wei": self.close_refund_wei,
                    "outcome": kwargs["json"].get("outcome", ""),
                    "closed_at": "2026-06-11T17:01:00Z",
                }
            )
        raise RuntimeError(f"unexpected realtime POST URL: {url}")
