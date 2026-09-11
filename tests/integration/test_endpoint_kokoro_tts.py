"""Offline end-to-end proof for the LOC Kokoro TTS endpoint profile."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli, runtime as runtime_module, workflow_executor
from livepeer_roboflow.capabilities.audio_promotions import (
    AUDIO_TTS_CAPABILITY,
    AUDIO_TTS_APPLICATION,
    AUDIO_TTS_KOKORO_APPLICATION,
    AUDIO_TTS_KOKORO_OUTPUT_FORMATS,
    AUDIO_TTS_KOKORO_PROFILE,
    AUDIO_TTS_KOKORO_VOICES,
    AUDIO_TTS_PROFILE,
    TextToSpeechDriver,
)
from livepeer_roboflow.capabilities.bundles import (
    capability_bundle_index,
    validate_bundle_profile_declarations,
)
from livepeer_roboflow.capabilities.loc_tts import (
    EndpointKokoroTTSApplicationClient,
    LOC_TTS_CAPABILITY,
    LOC_TTS_MAX_INPUT_UTF8_BYTES,
    LOC_TTS_OFFERING,
    LOC_TTS_OUTPUT_FORMATS,
    LOC_TTS_PRICE_PER_CHARACTER_WEI,
    LOC_TTS_VOICES,
)
from livepeer_roboflow.capabilities import loc_tts as loc_tts_module
from livepeer_roboflow.capabilities.registry import CapabilityRegistry
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from tests.support.fakes import FakeGatewaySDK
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
TTS_BLOCK = "roboflow_livepeer_blocks/livepeer_text_to_speech@v1"
API_KEY = "loc-test-key-must-never-escape"
AUDIO = b"RIFF\x10\x00offline-kokoro-wav"

TTS_WORKFLOW = {
    "version": "1.0",
    "inputs": [
        {
            "type": "WorkflowParameter",
            "name": "text",
            "default_value": "Hello Kokoro!",
        }
    ],
    "steps": [
        {
            "type": TTS_BLOCK,
            "name": "speech",
            "text": "$inputs.text",
            "output_format": "wav",
        }
    ],
    "outputs": [
        {
            "type": "JsonField",
            "name": "audio_base64",
            "selector": "$steps.speech.audio_base64",
        },
        {
            "type": "JsonField",
            "name": "content_type",
            "selector": "$steps.speech.content_type",
        },
        {
            "type": "JsonField",
            "name": "artifact",
            "selector": "$steps.speech.artifact",
        },
        {
            "type": "JsonField",
            "name": "provider_metadata",
            "selector": "$steps.speech.provider_metadata",
        },
    ],
}


class _Response:
    def __init__(
        self,
        body: Any,
        *,
        status_code: int = 200,
        headers: Mapping[str, Any] | None = None,
    ) -> None:
        self._body = body
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.content = body if isinstance(body, bytes) else None
        self.text = "" if isinstance(body, bytes) else json.dumps(body)

    def json(self) -> Any:
        if isinstance(self._body, bytes):
            raise ValueError("binary response")
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            error = RuntimeError(f"HTTP {self.status_code}")
            error.status_code = self.status_code  # type: ignore[attr-defined]
            raise error


class _LOCHTTP:
    def __init__(
        self,
        *,
        audio: bytes = AUDIO,
        actual_units: int | None = None,
        catalog_price: str = LOC_TTS_PRICE_PER_CHARACTER_WEI,
        broker_status: int = 200,
        include_work_units: bool = True,
    ) -> None:
        self.audio = audio
        self.actual_units = actual_units
        self.catalog_price = catalog_price
        self.broker_status = broker_status
        self.include_work_units = include_work_units
        self.calls: list[tuple[str, str, Mapping[str, Any]]] = []
        self.close_count = 0

    def get(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append(("get", url, kwargs))
        if url.endswith("/v1/capabilities"):
            return _Response(_catalog(price=self.catalog_price))
        raise AssertionError(url)

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append(("post", url, kwargs))
        if url.endswith("/v1/jobs"):
            return _Response(
                {
                    "job_id": "00000000-0000-0000-0000-000000000001",
                    "work_id": "work-1",
                    "broker_url": "https://broker.invalid",
                    "mode": "http-reqresp@v0",
                    "payment_envelope": "opaque-payment-envelope",
                    "expected_value_wei": 1,
                    "funded_value_wei": 1,
                    "settle_endpoint": "/v1/jobs/00000000-0000-0000-0000-000000000001/settle",
                    "opened_at": "2026-09-01T12:00:00Z",
                },
                status_code=201,
            )
        if url == "https://broker.invalid/v1/cap":
            units = self.actual_units
            if units is None:
                units = len(str(kwargs["json"]["input"]))
            headers = {
                "Content-Type": "audio/wav",
                "Livepeer-Settlement": "must-not-escape",
            }
            if self.include_work_units:
                headers["Livepeer-Work-Units"] = str(units)
            body: Any = self.audio
            if self.broker_status >= 400:
                body = {"detail": f"broker failed with {API_KEY}"}
            return _Response(body, status_code=self.broker_status, headers=headers)
        if url.endswith("/settle"):
            return _Response(
                {
                    "job_id": "00000000-0000-0000-0000-000000000001",
                    "work_id": "work-1",
                    "actual_units": kwargs["json"]["actual_units"],
                    "billed_value_wei": 1,
                    "refund_wei": 0,
                    "outcome": "completed",
                    "closed_at": "2026-09-01T12:00:01Z",
                    "cap_status": {},
                }
            )
        raise AssertionError(url)

    def close(self) -> None:
        self.close_count += 1


def _catalog(*, price: str = LOC_TTS_PRICE_PER_CHARACTER_WEI) -> Mapping[str, Any]:
    return {
        "items": [
            {
                "name": LOC_TTS_CAPABILITY,
                "work_unit": "characters",
                "offerings": [
                    {
                        "id": LOC_TTS_OFFERING,
                        "price_per_work_unit_wei": price,
                        "work_unit": "characters",
                        "extra": {
                            "interaction_mode": "http-reqresp@v0",
                            "provider": "openai-tts-runner",
                            "backend_model": "hexgrad/Kokoro-82M",
                            "served_model_name": "kokoro",
                            "openai": {"model": "kokoro"},
                            "voice": {"default": "af_bella"},
                        },
                    }
                ],
            }
        ]
    }


def _endpoint_runtime(http: _LOCHTTP) -> Any:
    client = EndpointKokoroTTSApplicationClient(
        api_key=API_KEY,
        base_url="https://loc.invalid",
        http_client=http,
    )
    return runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        # Stock block discovery can take several seconds on a cold test process;
        # the runtime is constructed before ExecutionEngine performs that work.
        timeout_seconds=60,
        application_clients={TextToSpeechDriver.driver_id: client},
        environ={},
    )


def test_stock_execution_engine_runs_kokoro_loc_lifecycle_and_selectors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = _LOCHTTP()
    runtime = _endpoint_runtime(http)
    monkeypatch.setattr(
        workflow_executor.runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    result = workflow_executor.run_workflow(
        TTS_WORKFLOW,
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds="10",
    )

    assert result.outputs[0]["audio_base64"] == base64.b64encode(AUDIO).decode()
    assert result.outputs[0]["content_type"] == "audio/wav"
    artifact = result.outputs[0]["artifact"]
    assert artifact["kind"] == "inline_base64"
    assert artifact["bytes"] == len(AUDIO)
    metadata = result.outputs[0]["provider_metadata"]
    assert metadata["provider"] == "endpoint"
    assert metadata["application"] == AUDIO_TTS_KOKORO_APPLICATION
    assert metadata["protocol"] == AUDIO_TTS_KOKORO_PROFILE
    assert metadata["actual_units"] == len("Hello Kokoro!")
    assert metadata["job_ids"] == ["00000000-0000-0000-0000-000000000001"]
    assert metadata["work_ids"] == ["work-1"]
    assert result.outputs[0]["provider_metadata"].get("price_per_work_unit_wei") is None
    assert runtime.close_count == 1

    calls = http.calls
    assert [call[0:2] for call in calls] == [
        ("get", "https://loc.invalid/v1/capabilities"),
        ("post", "https://loc.invalid/v1/jobs"),
        ("post", "https://broker.invalid/v1/cap"),
        (
            "post",
            "https://loc.invalid/v1/jobs/00000000-0000-0000-0000-000000000001/settle",
        ),
    ]
    job = calls[1][2]["json"]
    assert job == {
        "capability": LOC_TTS_CAPABILITY,
        "offering": LOC_TTS_OFFERING,
        "estimated_units": len("Hello Kokoro!"),
        "max_total_units": len("Hello Kokoro!"),
    }
    assert calls[2][2]["json"] == {
        "model": "kokoro",
        "input": "Hello Kokoro!",
        "voice": "af_bella",
        "response_format": "wav",
    }
    assert calls[3][2]["json"] == {"actual_units": len("Hello Kokoro!")}
    assert all(0 < float(call[2]["timeout"]) <= 60 for call in calls)
    serialized = json.dumps(result.outputs)
    assert API_KEY not in serialized
    assert "opaque-payment-envelope" not in serialized
    assert "worker.invalid" not in serialized
    assert "broker.invalid" not in serialized
    assert "must-not-escape" not in serialized


@pytest.mark.parametrize(
    ("http", "expected_code"),
    [(_LOCHTTP(catalog_price="252000000001"), "endpoint_tts_catalog_mismatch")],
)
def test_price_drift_fails_before_opening_a_paid_job(
    http: _LOCHTTP,
    expected_code: str,
) -> None:
    runtime = _endpoint_runtime(http)
    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(
                runtime.execute_capability(
                    AUDIO_TTS_CAPABILITY,
                    {"text": "price preflight", "output_format": "wav"},
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == expected_code
    assert not any(method == "post" for method, _url, _kwargs in http.calls)


@pytest.mark.parametrize(
    ("broker_status", "include_work_units"),
    [(503, False), (200, False)],
)
def test_broker_failures_settle_zero_and_redact_credentials(
    broker_status: int,
    include_work_units: bool,
) -> None:
    http = _LOCHTTP(
        broker_status=broker_status,
        include_work_units=include_work_units,
    )
    runtime = _endpoint_runtime(http)
    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(
                runtime.execute_capability(
                    AUDIO_TTS_CAPABILITY,
                    {"text": "broker failure proof", "output_format": "wav"},
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == "provider_transport_failed"
    assert API_KEY not in str(exc_info.value)
    settle = [call for call in http.calls if call[1].endswith("/settle")]
    assert settle[-1][2]["json"] == {"actual_units": 0}


def test_provider_profile_isolation_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # This test is about TTS profile isolation, not discovery of unrelated
    # persistent-session adapter profiles from the shared manifest directory.
    monkeypatch.setattr(
        runtime_module,
        "gateway_adapter_application_bindings",
        lambda *_args, **_kwargs: (),
    )
    endpoint_http = _LOCHTTP()
    endpoint_runtime = _endpoint_runtime(endpoint_http)
    try:
        with pytest.raises(FiniteWorkflowError) as endpoint_error:
            runtime_module.run_async_sync(
                endpoint_runtime.execute(
                    TextToSpeechDriver(profile=AUDIO_TTS_PROFILE),
                    {"text": "wrong endpoint profile"},
                )
            )
    finally:
        runtime_module.close_runtime_sync(endpoint_runtime)
    assert endpoint_error.value.code == "driver_unsupported"
    assert endpoint_http.calls == []

    sdk = FakeGatewaySDK({AUDIO_TTS_KOKORO_APPLICATION: {}})
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)
    gateway_runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=None,
        timeout_seconds=10,
        environ={
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                '{"Authorization":"Bearer fixture"}'
            ),
        },
    )
    try:
        with pytest.raises(FiniteWorkflowError) as gateway_error:
            runtime_module.run_async_sync(
                gateway_runtime.execute(
                    TextToSpeechDriver(
                        app=AUDIO_TTS_KOKORO_APPLICATION,
                        profile=AUDIO_TTS_KOKORO_PROFILE,
                    ),
                    {"text": "wrong gateway profile"},
                )
            )
    finally:
        runtime_module.close_runtime_sync(gateway_runtime)
    assert gateway_error.value.code == "driver_unsupported"
    assert sdk.selector_calls == []


def test_gateway_capability_execution_still_selects_parler_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        runtime_module,
        "gateway_adapter_application_bindings",
        lambda *_args, **_kwargs: (),
    )
    sdk = FakeGatewaySDK(
        {
            AUDIO_TTS_APPLICATION: {
                "audio_url": "https://example.invalid/parler.wav",
                "content_type": "audio/wav",
            }
        }
    )
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)
    runtime = runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=None,
        timeout_seconds=10,
        environ={
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": (
                '{"Authorization":"Bearer fixture"}'
            ),
        },
    )
    try:
        result = runtime_module.run_async_sync(
            runtime.execute_capability(
                AUDIO_TTS_CAPABILITY,
                {"text": "gateway regression", "output_format": "wav"},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["provider_metadata"]["application"] == AUDIO_TTS_APPLICATION
    assert sdk.selector_calls[0]["app"] == AUDIO_TTS_APPLICATION
    assert sdk.call_runner_calls[0]["payload"] == {
        "text": "gateway regression",
        "format": "wav",
    }


def test_endpoint_without_loc_key_reports_credential_blocker_before_network() -> None:
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=10,
        environ={},
    )
    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(
                runtime.execute_capability(
                    AUDIO_TTS_CAPABILITY,
                    {"text": "credential blocker", "output_format": "wav"},
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)
    assert exc_info.value.code == "provider_credentials_missing"


def test_kokoro_bundle_profile_and_catalog_metadata(
    capsys: pytest.CaptureFixture[str],
) -> None:
    validate_bundle_profile_declarations(ROOT / "capability-manifests")
    bundle = capability_bundle_index(environ={})[AUDIO_TTS_CAPABILITY]
    assert bundle.profile_for_provider("endpoint").app == "kokoro"
    assert bundle.profile_for_provider("gateway_sdk").app == "livepeer/parler-tts-mini"

    rc = cli.main(["describe-block", TTS_BLOCK, "--json"])
    described = json.loads(capsys.readouterr().out)["result"]["block"]
    assert rc == 0
    assert described["livepeer"]["providers"] == ["endpoint", "gateway_sdk"]
    profiles = {
        item["app"]: item for item in described["livepeer"]["interface_profiles"]
    }
    assert profiles["kokoro"] == {
        "manifest": "kokoro-openai-audio-speech.interface-profile.json",
        "app": "kokoro",
        "api_profile_id": AUDIO_TTS_KOKORO_PROFILE,
        "offering_id": "kokoro",
        "providers": ["endpoint"],
    }
    catalog_profiles = {
        item["app"]: item for item in described["interface_profile_catalog"]["items"]
    }
    assert catalog_profiles["kokoro"]["request_path"] == "/v1/audio/speech"
    assert catalog_profiles["kokoro"]["response_content_type"] == (
        "application/octet-stream"
    )
    assert catalog_profiles["kokoro"]["verification_status"] == "verified"

    registry = CapabilityRegistry.from_local_manifests(
        ROOT / "capability-manifests",
        environ={},
        gateway_configured=False,
    )
    kokoro = next(entry for entry in registry.entries if entry.offering == "kokoro")
    assert kokoro.providers == ("endpoint",)
    assert kokoro.provider_availability == {"endpoint": False}
    assert kokoro.transports == ("http-json",)
    assert kokoro.work_unit == "characters"
    assert kokoro.price_per_work_unit_wei == LOC_TTS_PRICE_PER_CHARACTER_WEI
    assert AUDIO_TTS_KOKORO_OUTPUT_FORMATS == LOC_TTS_OUTPUT_FORMATS
    assert AUDIO_TTS_KOKORO_VOICES == LOC_TTS_VOICES


def test_profile_rejects_unsupported_kokoro_sample_rate_without_provider_call() -> None:
    http = _LOCHTTP()
    runtime = _endpoint_runtime(http)
    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(
                runtime.execute_capability(
                    AUDIO_TTS_CAPABILITY,
                    {
                        "text": "sample rate is not in the reviewed contract",
                        "output_format": "wav",
                        "sample_rate": 24000,
                    },
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)
    assert exc_info.value.code == "audio_tts_sample_rate_unsupported"
    assert http.calls == []


def test_manifest_records_execution_proof_and_upstream_metering_defect() -> None:
    record = json.loads(
        (
            ROOT
            / "capability-manifests/kokoro-openai-audio-speech.interface-profile.json"
        ).read_text()
    )
    assert record["networkBinding"]["pricePerUnitWei"] == LOC_TTS_PRICE_PER_CHARACTER_WEI
    assert record["networkBinding"]["workUnit"]["name"] == "characters"
    assert record["networkBinding"]["extra"]["routeCapacityVerified"] is True
    assert record["networkBinding"]["extra"]["paidExecutionVerified"] is True
    assert record["networkBinding"]["extra"]["probeInputCharacters"] == 3
    assert record["networkBinding"]["extra"]["probeReportedCharacters"] == 0
    assert record["verification"] == {
        "status": "verified",
        "verified": "2026-09-01",
    }


def test_static_describe_and_validate_do_not_construct_endpoint_client(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden_provider(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("static commands must not construct endpoint clients")

    monkeypatch.setattr(
        runtime_module,
        "_endpoint_kokoro_tts_client_from_env",
        forbidden_provider,
    )
    assert cli.main(["describe-block", TTS_BLOCK, "--json"]) == 0
    capsys.readouterr()
    assert cli.main(
        [
            "validate",
            str(ROOT / "example-workflows/kokoro-tts-endpoint.json"),
            "--json",
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_owned_endpoint_client_cleanup_and_transport_input_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = _LOCHTTP()
    monkeypatch.setattr(loc_tts_module, "_httpx_client", lambda: http)
    client = EndpointKokoroTTSApplicationClient(
        api_key=API_KEY,
        base_url="https://loc.invalid",
    )
    with pytest.raises(loc_tts_module.LOCTTSApplicationError) as exc_info:
        asyncio.run(
            client.call_json(
                app="kokoro",
                payload={
                    "model": "kokoro",
                    "input": "x" * (LOC_TTS_MAX_INPUT_UTF8_BYTES + 1),
                    "voice": "af_bella",
                    "response_format": "wav",
                },
                content_type="application/json",
                timeout_seconds=1,
            )
        )
    assert exc_info.value.code == "endpoint_tts_request_too_large"
    assert http.calls == []
    asyncio.run(client.aclose())
    assert http.close_count == 1
