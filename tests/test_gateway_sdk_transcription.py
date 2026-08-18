"""Decision-020 official-SDK persistent audio transcription probes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import livepeer_gateway
import pytest

import livepeer_gateway.http as sdk_http
import livepeer_gateway.live_runner as sdk_runner
import livepeer_gateway.remote_signer as sdk_signer
import livepeer_gateway.selection as sdk_selection
from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.adapters import (
    CapabilityInvocation,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
)
from livepeer_roboflow.capabilities.audio_transcription import (
    GATEWAY_AUDIO_APPLICATION,
    materialize_pcm16_mono_16khz,
    stream_transcription_protocol,
)
from livepeer_roboflow.capabilities.registry import CapabilityManifestEntry
from livepeer_roboflow.finite_workflow import cost_from_capability_result


ROOT = Path(__file__).resolve().parents[1]
CANONICAL_AUDIO = ROOT / "Why I Dont Make Fun Of Python.mp3"
CANONICAL_SHA256 = "34cea054497cc0c96fcf8535587c888751a72cb6054d055c3ccbc7845f72d1e5"
UNIT_PRICE_WEI = 72_807_474_942
PADDED_PRICE_WEI = (UNIT_PRICE_WEI * 1012 + 999) // 1000


def _entry() -> CapabilityManifestEntry:
    return CapabilityManifestEntry(
        capability="audio.transcription",
        offering="livepeer-realtime-transcription",
        tasks=("transcribe",),
        transports=("websocket",),
        providers=("gateway_sdk",),
        sources=("local_manifest",),
        runner_app=GATEWAY_AUDIO_APPLICATION,
        configured=True,
        provider_availability={"gateway_sdk": True},
        api_profile_id="livepeer.realtime-transcription.websocket.v1",
    )


def _candidate(name: str, price: Any = UNIT_PRICE_WEI) -> Any:
    return livepeer_gateway.LiveRunnerInstance(
        url=f"https://runner.invalid/{name}",
        app=GATEWAY_AUDIO_APPLICATION,
        runner_id=name,
        mode="persistent",
        orchestrator_url="https://orchestrator.invalid",
        raw={},
        price_info=livepeer_gateway.LiveRunnerPriceInfo(
            price=price, currency="wei", unit="seconds"
        ),
    )


class _SDKProxy:
    LiveRunnerCallResult = livepeer_gateway.LiveRunnerCallResult
    LiveRunnerInstance = livepeer_gateway.LiveRunnerInstance
    LiveRunnerSession = livepeer_gateway.LiveRunnerSession
    LivePaymentSession = livepeer_gateway.LivePaymentSession
    LivepeerHTTPError = livepeer_gateway.LivepeerHTTPError
    NoRunnerAvailableError = livepeer_gateway.NoRunnerAvailableError

    @staticmethod
    async def runner_selector(**kwargs: Any) -> Any:
        return await sdk_selection.runner_selector(**kwargs)

    @staticmethod
    async def call_runner(**kwargs: Any) -> Any:
        return await livepeer_gateway.call_runner(**kwargs)

    @staticmethod
    async def reserve_session(**kwargs: Any) -> Any:
        return await livepeer_gateway.reserve_session(**kwargs)


class _FakeWebSocket:
    def __init__(self, frames: list[Any], *, fail: BaseException | None = None) -> None:
        self.frames = frames
        self.fail = fail
        self.sent_binary: list[bytes] = []
        self.sent_text: list[str] = []
        self._queue: asyncio.Queue[Any] = asyncio.Queue()

    async def send_bytes(self, value: bytes) -> None:
        self.sent_binary.append(bytes(value))

    async def send_str(self, value: str) -> None:
        self.sent_text.append(value)
        if value == "eos":
            if self.fail is not None:
                await self._queue.put(self.fail)
            else:
                for frame in self.frames:
                    await self._queue.put(
                        SimpleNamespace(
                            type=aiohttp.WSMsgType.TEXT,
                            data=(frame if isinstance(frame, str) else json.dumps(frame)),
                        )
                    )
                await self._queue.put(
                    SimpleNamespace(type=aiohttp.WSMsgType.CLOSE, data="")
                )

    def __aiter__(self) -> "_FakeWebSocket":
        return self

    async def __anext__(self) -> Any:
        item = await self._queue.get()
        if isinstance(item, BaseException):
            raise item
        if item.type == aiohttp.WSMsgType.CLOSE:
            raise StopAsyncIteration
        return item


class _AsyncContext:
    def __init__(self, value: Any) -> None:
        self.value = value

    async def __aenter__(self) -> Any:
        return self.value

    async def __aexit__(self, *_args: Any) -> bool:
        return False


class _FakeHTTPSession:
    def __init__(self, websocket: _FakeWebSocket) -> None:
        self.websocket = websocket
        self.ws_urls: list[str] = []

    async def __aenter__(self) -> "_FakeHTTPSession":
        return self

    async def __aexit__(self, *_args: Any) -> bool:
        return False

    def ws_connect(self, url: str, **_kwargs: Any) -> _AsyncContext:
        self.ws_urls.append(url)
        return _AsyncContext(self.websocket)


def _invocation(budget: int, timeout: str = "90") -> CapabilityInvocation:
    return CapabilityInvocation(
        task="transcribe",
        operation="transcribe",
        capability="audio.transcription",
        offering="livepeer-realtime-transcription",
        input={"audio_path": str(CANONICAL_AUDIO)},
        options={
            "timeout_seconds": timeout,
            "budget": {"max_price_wei": str(budget)},
        },
    )


def _run_sdk_probe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    budget: int,
    candidates: list[Any] | None = None,
    paid_reject: set[str] | None = None,
    unsigned_reject: set[str] | None = None,
    payment_interval: float = 0.003,
    protocol_delay: float = 0.004,
    command_timeout: str = "90",
    protocol_hang: bool = False,
    frames: list[Any] | None = None,
    websocket_failure: BaseException | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str], _FakeWebSocket]:
    candidates = candidates or [_candidate("audio")]
    paid_reject = paid_reject or set()
    unsigned_reject = unsigned_reject or set()
    signer_payloads: list[dict[str, Any]] = []
    runner_requests: list[str] = []
    paid_seen: dict[str, bool] = {}

    async def selector(**kwargs: Any) -> Any:
        return sdk_selection.RunnerSelectionCursor(
            candidates,
            signer_url=kwargs.get("signer_url"),
            signer_headers=kwargs.get("signer_headers"),
            timeout=kwargs.get("timeout", 5),
        )

    async def signer_info(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(address="0xfixture")

    async def post_json(_url: str, payload: dict[str, Any], **_kwargs: Any) -> Any:
        signer_payloads.append(dict(payload))
        return {"payment": "fixture", "segCreds": "segment", "state": {}}

    async def post_empty(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def request_body(
        url: str, *, headers: dict[str, str], **_kwargs: Any
    ) -> tuple[bytes, str]:
        name = url.rsplit("/", 1)[-1]
        runner_requests.append(name)
        if "Livepeer-Payment" not in headers:
            if name in unsigned_reject:
                raise livepeer_gateway.LivepeerHTTPError(503, url)
            body = json.dumps(
                {
                    "payment_params": "params",
                    "manifest_id": f"manifest-{name}",
                    "payment_url": "https://payment.invalid/session",
                }
            )
            raise livepeer_gateway.LivepeerHTTPError(402, url, body=body)
        if name in paid_reject and not paid_seen.get(name):
            paid_seen[name] = True
            raise livepeer_gateway.LivepeerHTTPError(503, url)
        body = {
            "session_id": f"session-{name}",
            "app_url": f"https://orchestrator.invalid/session-{name}/app",
            "control_url": f"https://orchestrator.invalid/session-{name}/control",
        }
        return json.dumps(body).encode(), "application/json"

    websocket = _FakeWebSocket(
        frames
        or [
            {"text": "Python", "final": False, "start": 0, "end": 0.5},
            {
                "text": "Python is expressive.",
                "final": True,
                "start": 0,
                "end": 1.0,
            },
        ],
        fail=websocket_failure,
    )
    http = _FakeHTTPSession(websocket)

    async def protocol(session: Any, pcm: bytes, *, budget_exceeded: Any) -> Any:
        if protocol_hang:
            await asyncio.Event().wait()
        async def paced_sleep(_seconds: float) -> None:
            await asyncio.sleep(protocol_delay)

        return await stream_transcription_protocol(
            session,
            pcm,
            budget_exceeded=budget_exceeded,
            session_factory=lambda: http,
            sleep=paced_sleep,
        )

    monkeypatch.setattr(sdk_selection, "runner_selector", selector)
    monkeypatch.setattr(sdk_runner, "get_signer_info", signer_info)
    monkeypatch.setattr(sdk_runner, "_request_body", request_body)
    monkeypatch.setattr(sdk_runner, "_post_empty", post_empty)
    monkeypatch.setattr(sdk_http, "post_json", post_json)
    monkeypatch.setattr(sdk_http, "_post_empty", post_empty)
    monkeypatch.setattr(sdk_signer, "PAYMENT_INTERVAL_S", payment_interval)
    provider = GatewaySDKProvider(
        GatewaySDKConfig(
            signer_url="https://signer.invalid",
            signer_headers={"Authorization": "fixture"},
        ),
        transport=GatewaySDKSessionTransport(sdk=_SDKProxy()),
    )
    result = asyncio.run(
        provider.aexecute(_invocation(budget, timeout=command_timeout), _entry())
    )
    return result, signer_payloads, runner_requests, websocket


def test_canonical_audio_metadata_and_protocol_recording() -> None:
    assert hashlib.sha256(CANONICAL_AUDIO.read_bytes()).hexdigest() == CANONICAL_SHA256
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=sample_rate,channels",
            "-of",
            "json",
            str(CANONICAL_AUDIO),
        ],
        check=True,
        text=True,
        capture_output=True,
    )
    metadata = json.loads(probe.stdout)
    assert metadata["format"]["duration"] == "81.893878"
    assert metadata["streams"][0]["sample_rate"] == "44100"
    assert metadata["streams"][0]["channels"] == 2
    recording = json.loads(
        (ROOT / "fixtures/gateway-sdk-transcription/protocol-recording.json").read_text()
    )
    assert recording["application"] == GATEWAY_AUDIO_APPLICATION
    assert recording["canonical_audio"]["sha256"] == CANONICAL_SHA256
    assert recording["canonical_audio"]["duplicated"] is False


def test_real_materializer_converts_canonical_mp3_to_contract_pcm() -> None:
    pcm = materialize_pcm16_mono_16khz(CANONICAL_AUDIO)
    assert len(pcm) % 2 == 0
    duration = len(pcm) / 32_000
    assert duration == pytest.approx(81.893878, abs=0.1)


def test_official_sdk_persistent_multitick_exact_rate_and_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, requests, websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI * 20,
        protocol_delay=0.006,
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_persistent_spend_ceiling_unavailable"
    assert payments == []
    assert requests == []
    assert websocket.sent_text == []
    cost = cost_from_capability_result(result)
    assert cost["native"]["authorized_wei"] == {
        "status": "known",
        "value": 0,
    }
    assert cost["native"]["paid_wei"] == {"status": "known", "value": 0}
    assert cost["usd"] == {"status": "unknown", "actual": None, "source": None}


def test_exact_bound_succeeds_and_next_metered_tick_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, _requests, _websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI * 2,
        protocol_delay=0.02,
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_persistent_spend_ceiling_unavailable"
    assert payments == []
    assert result["provider_metadata"]["payment_observed"] is False


def test_one_wei_below_initial_tick_fails_before_signer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, _requests, _websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI - 1,
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "native_budget_exceeded"
    assert payments == []
    assert result["provider_metadata"]["payment_observed"] is False


def test_sdk_candidate_iteration_advances_and_shares_one_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, requests, _websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI * 10,
        candidates=[_candidate("first"), _candidate("second")],
        paid_reject={"first"},
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_persistent_spend_ceiling_unavailable"
    assert payments == []
    assert requests == []


def test_unsigned_rejection_advances_without_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, payments, requests, _websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI * 8,
        candidates=[_candidate("first"), _candidate("second")],
        unsigned_reject={"first"},
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_persistent_spend_ceiling_unavailable"
    assert requests == []
    assert payments == []


@pytest.mark.parametrize(
    "frames",
    [["not-json"], [{"text": "unsafe body text", "final": "yes"}]],
)
def test_malformed_or_arbitrary_result_is_sanitized(
    monkeypatch: pytest.MonkeyPatch,
    frames: list[Any],
) -> None:
    result, _payments, _requests, _websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI * 8,
        frames=frames,
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_persistent_spend_ceiling_unavailable"
    encoded = json.dumps(result)
    assert "unsafe body text" not in encoded
    assert "not-json" not in encoded
    assert "Traceback" not in encoded


def test_missing_gateway_credential_is_actionable_json_without_work(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in (
        "LIVEPEER_GATEWAY_TOKEN",
        "LIVEPEER_GATEWAY_SIGNER_URL",
        "LIVEPEER_SIGNER",
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        "LIVEPEER_GATEWAY_DISCOVERY_URL",
        "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON",
        "LIVEPEER_GATEWAY_ORCHESTRATORS",
    ):
        monkeypatch.delenv(name, raising=False)
    rc = cli.main(
        [
            "transcribe",
            str(CANONICAL_AUDIO),
            "--provider",
            "gateway_sdk",
            "--max-price-wei",
            "7000000000000",
            "--timeout-seconds",
            "90",
            "--json",
        ]
    )
    stdout = capsys.readouterr().out
    assert stdout.count("\n{") == 0
    payload = json.loads(stdout)
    assert rc == 1
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["error_code"] == "provider_credentials_missing"
    assert payload["provider"] == "gateway_sdk"
    assert payload["stage"] == "provider_configuration"
    assert "LIVEPEER_GATEWAY_TOKEN" in payload["remediation"]
    assert payload["cost"]["native"]["authorized_wei"] == {
        "status": "known",
        "value": 0,
    }
    assert "Traceback" not in stdout
    assert "https://" not in stdout


def test_timeout_cancels_protocol_and_closes_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result, _payments, _requests, _websocket = _run_sdk_probe(
        monkeypatch,
        budget=PADDED_PRICE_WEI * 8,
        command_timeout="0.03",
        protocol_hang=True,
    )
    assert result["status"] == "failed"
    assert result["data"]["code"] == "sdk_persistent_spend_ceiling_unavailable"
    assert result["provider_metadata"]["payment_observed"] is False


def test_protocol_fixture_uses_exact_application_frames() -> None:
    recording = json.loads(
        (ROOT / "fixtures/gateway-sdk-transcription/protocol-recording.json").read_text()
    )

    class Session:
        app_url = "https://orchestrator.invalid/session/app"

    websocket = _FakeWebSocket(recording["response_frames"])
    http = _FakeHTTPSession(websocket)

    async def no_wait(_seconds: float) -> None:
        return None

    transcript = asyncio.run(
        stream_transcription_protocol(
            Session(),
            b"\0\0" * 1600,
            session_factory=lambda: http,
            sleep=no_wait,
        )
    )
    assert transcript.text == "Python is expressive."
    assert websocket.sent_text == ["eos"]
    assert http.ws_urls == [
        "wss://orchestrator.invalid/session/app/transcribe"
    ]
    assert b"".join(websocket.sent_binary) == b"\0\0" * 1600
