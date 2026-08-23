"""Typed audio promotion drivers over the Gateway SDK."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.audio_promotions import (
    AUDIO_ASR_APPLICATION,
    AUDIO_ASR_CAPABILITY,
    AUDIO_ASR_PROFILE,
    AUDIO_STEM_SEPARATION_APPLICATION,
    AUDIO_STEM_SEPARATION_CAPABILITY,
    AUDIO_STEM_SEPARATION_PROFILE,
    AUDIO_TTS_APPLICATION,
    AUDIO_TTS_CAPABILITY,
    AUDIO_TTS_PROFILE,
    PreparedAudioJSONCall,
    SingleShotASRDriver,
    StemSeparationDriver,
    TextToSpeechDriver,
)
from livepeer_roboflow.capabilities.gateway_call import GenericGatewayCallDriver
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
import livepeer_roboflow.runtime as runtime_module
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
AUDIO_ASR_BLOCK = "roboflow_livepeer_blocks/livepeer_audio_asr@v1"
AUDIO_TTS_BLOCK = "roboflow_livepeer_blocks/livepeer_text_to_speech@v1"
AUDIO_STEM_BLOCK = "roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1"
GENERIC_GATEWAY_CALL_BLOCK = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
GATEWAY_ENV = {
    "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
    "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{"Authorization":"Bearer fixture"}',
}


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
                    app=app,
                    mode="single-shot",
                )
            ]
        )

    async def call_runner(
        self,
        *,
        runner: Any,
        payload: Mapping[str, Any],
        method: str = "POST",
        signer_url: str | None = None,
        signer_headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Any:
        self.call_runner_calls.append(
            {
                "runner": runner,
                "payload": dict(payload),
                "method": method,
                "signer_url": signer_url,
                "signer_headers": dict(signer_headers or {}),
                "timeout": timeout,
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


def _runtime_with_sdk(monkeypatch: pytest.MonkeyPatch, sdk: FakeGatewaySDK) -> Any:
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)
    return runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=None,
        timeout_seconds=30,
        environ=GATEWAY_ENV,
    )


def _audio_file(tmp_path: Path) -> Path:
    path = tmp_path / "input.wav"
    path.write_bytes(b"offline-audio-fixture")
    return path


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _success_case(name: str, tmp_path: Path) -> tuple[Any, dict[str, Any], str, str]:
    audio = _audio_file(tmp_path)
    if name == "asr":
        return (
            SingleShotASRDriver(),
            {
                "audio_path": str(audio),
                "language": "en",
                "response_format": "verbose_json",
            },
            AUDIO_ASR_APPLICATION,
            AUDIO_ASR_PROFILE,
        )
    if name == "tts":
        return (
            TextToSpeechDriver(),
            {"text": "hello audio", "output_format": "wav"},
            AUDIO_TTS_APPLICATION,
            AUDIO_TTS_PROFILE,
        )
    if name == "stem":
        return (
            StemSeparationDriver(),
            {
                "audio_path": str(audio),
                "stems": ["vocals", "drums"],
                "output_format": "wav",
            },
            AUDIO_STEM_SEPARATION_APPLICATION,
            AUDIO_STEM_SEPARATION_PROFILE,
        )
    raise AssertionError(name)


def _success_response(app: str) -> Mapping[str, Any]:
    if app == AUDIO_ASR_APPLICATION:
        return {
            "text": "hello world",
            "segments": [{"text": "hello world", "start": 0.0, "end": 1.25}],
            "language": "en",
            "duration_seconds": 1.25,
        }
    if app == AUDIO_TTS_APPLICATION:
        return {
            "audio_url": "https://example.invalid/tts.wav",
            "content_type": "audio/wav",
            "duration_seconds": 1.5,
        }
    if app == AUDIO_STEM_SEPARATION_APPLICATION:
        return {
            "stems": {
                "vocals": {"url": "https://example.invalid/vocals.wav"},
                "drums": {"url": "https://example.invalid/drums.wav"},
            },
            "content_type": "audio/wav",
        }
    raise AssertionError(app)


@pytest.mark.parametrize("name", ["asr", "tts", "stem"])
def test_audio_promotion_drivers_succeed_through_fake_gateway_sdk(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, profile = _success_case(name, tmp_path)
    sdk = FakeGatewaySDK({app: _success_response(app)})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    metadata = result["provider_metadata"]
    assert result["status"] == "completed"
    assert metadata["provider"] == "gateway_sdk"
    assert metadata["driver_id"] == driver.driver_id
    assert metadata["application"] == app
    assert metadata["protocol"] == profile
    assert metadata["cost"]["native"]["authorized_wei"] == "0"
    assert len(metadata["response_sha256"]) == 64
    assert sdk.selector_calls[0]["app"] == app
    assert sdk.call_runner_calls[0]["payload"] != {}
    assert json.dumps(sdk.call_runner_calls[0]["payload"]).find(str(tmp_path)) == -1

    data = result["data"]
    if name == "asr":
        assert data["text"] == "hello world"
        assert data["chunks"] == [
            {"text": "hello world", "start": 0.0, "end": 1.25}
        ]
    elif name == "tts":
        assert data["audio_url"] == "https://example.invalid/tts.wav"
        assert data["content_type"] == "audio/wav"
    else:
        assert data["stem_urls"] == {
            "drums": "https://example.invalid/drums.wav",
            "vocals": "https://example.invalid/vocals.wav",
        }


def test_audio_tts_accepts_byte_audio_response_and_hashes_raw_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audio = b"RIFF\x00\x00offline-wav-bytes"
    sdk = FakeGatewaySDK(
        {
            AUDIO_TTS_APPLICATION: SimpleNamespace(
                data={},
                content=audio,
                content_type="audio/wav",
            )
        }
    )
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute(
                TextToSpeechDriver(),
                {"text": "hello audio", "output_format": "wav"},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["audio_base64"] == _b64(audio)
    assert result["data"]["content_type"] == "audio/wav"
    assert result["provider_metadata"]["response_sha256"] == (
        hashlib.sha256(audio).hexdigest()
    )
    assert result["provider_metadata"]["content_encoding"] == "base64"


def test_audio_tts_media_type_uses_audio_default_not_json_transport_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeGatewaySDK(
        {
            AUDIO_TTS_APPLICATION: SimpleNamespace(
                data={"audio_base64": _b64(b"wav")},
                content=None,
                content_type=" application/json ; charset=utf-8 ",
            )
        }
    )
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute(
                TextToSpeechDriver(),
                {"text": "hello audio", "output_format": "wav"},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["content_type"] == "audio/wav"
    assert result["provider_metadata"]["response_content_type"] == "audio/wav"


def test_audio_tts_prefers_response_data_hash_over_empty_content() -> None:
    body = {"audio_base64": _b64(b"wav")}
    result = TextToSpeechDriver().normalize(
        {
            "raw": {
                "data": body,
                "content": "",
                "content_type": "application/json",
            },
            "request": PreparedAudioJSONCall(
                app=AUDIO_TTS_APPLICATION,
                payload={"text": "hello audio", "format": "wav"},
                timeout_seconds=1.0,
                request_bounds={},
            ),
        }
    )

    expected = json.dumps(
        body,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    metadata = result["provider_metadata"]
    assert metadata["response_sha256"] == hashlib.sha256(expected).hexdigest()
    assert "content_encoding" not in metadata


@pytest.mark.parametrize(
    "bad_response",
    [
        {"audio_url": "not a url"},
        {"audio_url": "/tmp/tts.wav"},
        {"audio_url": "file:///tmp/tts.wav"},
        {"audio_url": "ipfs://bafybeifake"},
        {"audio_url": "http://[::1"},
        {"audio_url": "https://example.invalid/tts.wav\x00"},
        SimpleNamespace(data={}, content="http://[::1", content_type="text/plain"),
    ],
)
def test_audio_tts_rejects_non_http_audio_urls(
    bad_response: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeGatewaySDK({AUDIO_TTS_APPLICATION: bad_response})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(
                runtime.execute(
                    TextToSpeechDriver(),
                    {"text": "hello audio", "output_format": "wav"},
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == "audio_tts_response_malformed"


@pytest.mark.parametrize(
    ("name", "bad_response", "expected_code"),
    [
        (
            "asr",
            {"text": "hello", "duration_seconds": math.inf},
            "audio_asr_response_malformed",
        ),
        (
            "tts",
            {
                "audio_url": "https://example.invalid/tts.wav",
                "duration_seconds": math.nan,
            },
            "audio_tts_response_malformed",
        ),
        (
            "stem",
            {
                "stems": {"vocals": {"url": "https://example.invalid/vocals.wav"}},
                "duration_seconds": -math.inf,
            },
            "audio_stem_response_malformed",
        ),
    ],
)
def test_audio_promotion_drivers_fail_closed_on_non_finite_response_numbers(
    name: str,
    bad_response: Mapping[str, Any],
    expected_code: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, _profile = _success_case(name, tmp_path)
    sdk = FakeGatewaySDK({app: bad_response})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == expected_code


def test_audio_stem_rejects_junk_string_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, _profile = _success_case("stem", tmp_path)
    sdk = FakeGatewaySDK({app: {"stems": {"vocals": "not base64 and not a URL"}}})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == "audio_stem_response_malformed"


def test_audio_asr_accepts_line_wrapped_inline_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoded = _b64(b"offline-audio-fixture")
    wrapped = f"{encoded[:8]}\n{encoded[8:]}"
    sdk = FakeGatewaySDK({AUDIO_ASR_APPLICATION: _success_response(AUDIO_ASR_APPLICATION)})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute(
                SingleShotASRDriver(),
                {"audio_base64": wrapped, "media_type": "audio/wav"},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["text"] == "hello world"
    assert sdk.call_runner_calls[0]["payload"]["audio"]["base64"] == encoded


def test_audio_asr_duration_only_response_keeps_empty_segments(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, _profile = _success_case("asr", tmp_path)
    sdk = FakeGatewaySDK(
        {
            app: {
                "text": "duration only transcript",
                "duration_seconds": 2.5,
            }
        }
    )
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["text"] == "duration only transcript"
    assert result["data"]["duration_seconds"] == 2.5
    assert result["data"]["segments"] == []
    assert result["data"]["chunks"] == []


@pytest.mark.parametrize(
    ("name", "bad_response", "expected_code"),
    [
        ("asr", {"segments": []}, "audio_asr_response_malformed"),
        ("tts", {}, "audio_tts_response_malformed"),
        ("stem", {"stems": {}}, "audio_stem_response_malformed"),
    ],
)
def test_audio_promotion_drivers_fail_closed_on_malformed_response(
    name: str,
    bad_response: Mapping[str, Any],
    expected_code: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, _profile = _success_case(name, tmp_path)
    sdk = FakeGatewaySDK({app: bad_response})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == expected_code
    assert sdk.call_runner_calls, "driver reached only the fake SDK"


@pytest.mark.parametrize(
    "app",
    [
        AUDIO_ASR_APPLICATION,
        AUDIO_TTS_APPLICATION,
        AUDIO_STEM_SEPARATION_APPLICATION,
    ],
)
def test_generic_gateway_call_remains_usable_for_promoted_audio_apps(
    app: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeGatewaySDK({app: lambda payload, runner_app: {"ok": True, "app": runner_app, "echo": payload}})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute(
                GenericGatewayCallDriver(),
                {"app": app, "payload": {"ping": True}},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["data"] == {"ok": True, "app": app, "echo": {"ping": True}}
    assert result["provider_metadata"]["driver_id"] == "gateway.call.single-shot-json@v1"
    assert sdk.selector_calls[0]["app"] == app


@pytest.mark.parametrize(
    ("block_type", "capability", "driver_id", "app", "profile"),
    [
        (AUDIO_ASR_BLOCK, AUDIO_ASR_CAPABILITY, SingleShotASRDriver.driver_id, AUDIO_ASR_APPLICATION, AUDIO_ASR_PROFILE),
        (AUDIO_TTS_BLOCK, AUDIO_TTS_CAPABILITY, TextToSpeechDriver.driver_id, AUDIO_TTS_APPLICATION, AUDIO_TTS_PROFILE),
        (AUDIO_STEM_BLOCK, AUDIO_STEM_SEPARATION_CAPABILITY, StemSeparationDriver.driver_id, AUDIO_STEM_SEPARATION_APPLICATION, AUDIO_STEM_SEPARATION_PROFILE),
    ],
)
def test_audio_typed_blocks_have_catalog_manifests_and_profile_cross_links(
    block_type: str,
    capability: str,
    driver_id: str,
    app: str,
    profile: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", block_type, "--json"])
    output = json.loads(capsys.readouterr().out)
    block = output["result"]["block"]

    assert rc == 0
    assert block["discriminator"] == block_type
    assert block["livepeer"]["capability_id"] == capability
    assert block["livepeer"]["driver_id"] == driver_id
    assert block["livepeer"]["providers"] == ["gateway_sdk"]
    assert block["livepeer"]["executability"]["gateway_sdk"] == {
        "executable": True,
        "reason": "provider_binding_available",
    }
    assert "provider_metadata" in block["output_schema"]["properties"]
    profile_catalog = block["interface_profile_catalog"]
    assert profile_catalog["verified_count"] == 0
    assert profile_catalog["unverified_count"] == 1
    assert len(profile_catalog["items"]) == 1
    item = profile_catalog["items"][0]
    assert item["record_type"] == "profile"
    assert item["app"] == app
    assert item["mode"] == "single-shot"
    assert item["apiProfileId"] == profile
    assert item["offeringId"] == app
    assert item["verification_status"] == "unverified"
    assert item["request_content_type"] == "application/json"
    assert item["response_content_type"] == "application/json"
    assert item["manifest"] == (
        "livepeer-parler-tts-mini.interface-profile.json"
        if app == AUDIO_TTS_APPLICATION
        else f"{app}.interface-profile.json"
    )
    if app == AUDIO_TTS_APPLICATION:
        assert item["request_path"] == "/v1/tts"
    else:
        assert "request_path" not in item


def test_generic_gateway_describe_cross_links_audio_profiles(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", GENERIC_GATEWAY_CALL_BLOCK, "--json"])
    output = json.loads(capsys.readouterr().out)
    profile_items = output["result"]["block"]["interface_profile_catalog"]["items"]
    profiles = {item["app"]: item for item in profile_items}

    assert rc == 0
    for app in (
        AUDIO_ASR_APPLICATION,
        AUDIO_TTS_APPLICATION,
        AUDIO_STEM_SEPARATION_APPLICATION,
    ):
        assert profiles[app]["verification_status"] == "unverified"
        assert profiles[app]["request_content_type"] == "application/json"
    assert profiles[AUDIO_TTS_APPLICATION]["request_path"] == "/v1/tts"


def test_audio_catalog_access_is_false_until_profiles_verify(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["capabilities", "--offline", "--json"])
    output = json.loads(capsys.readouterr().out)
    by_app = {
        item["interface_profile"]["app"]: item
        for item in output["result"]["manifest"]["items"]
        if item.get("interface_profile", {}).get("app")
        in {
            AUDIO_ASR_APPLICATION,
            AUDIO_TTS_APPLICATION,
            AUDIO_STEM_SEPARATION_APPLICATION,
        }
    }

    assert rc == 0
    assert set(by_app) == {
        AUDIO_ASR_APPLICATION,
        AUDIO_TTS_APPLICATION,
        AUDIO_STEM_SEPARATION_APPLICATION,
    }
    assert by_app[AUDIO_ASR_APPLICATION]["catalog_access"]["executable"] is False
    assert by_app[AUDIO_ASR_APPLICATION]["catalog_access"]["reason"] == (
        "discovery_unroutable"
    )
    assert by_app[AUDIO_STEM_SEPARATION_APPLICATION]["catalog_access"][
        "executable"
    ] is False
    assert by_app[AUDIO_STEM_SEPARATION_APPLICATION]["catalog_access"]["reason"] == (
        "discovery_unroutable"
    )
    assert by_app[AUDIO_TTS_APPLICATION]["catalog_access"]["executable"] is False
    assert by_app[AUDIO_TTS_APPLICATION]["catalog_access"]["reason"] == (
        "missing_price_info"
    )
    assert all(
        item["catalog_access"]["verification_status"] == "unverified"
        for item in by_app.values()
    )


def test_audio_profile_records_keep_live_smoke_unverified_until_success() -> None:
    paths = (
        ROOT / "capability-manifests/whisper-large-v3-asr.interface-profile.json",
        ROOT / "capability-manifests/livepeer-parler-tts-mini.interface-profile.json",
        ROOT / "capability-manifests/demucs-stem-split.interface-profile.json",
    )
    allowed_probe_statuses = {
        "route_contract_unresolved",
        "price_metadata_missing",
        "not_routable_by_sdk",
        "failed_provider_transport",
    }
    for path in paths:
        record = json.loads(path.read_text(encoding="utf-8"))
        assert record["verification"] == {"status": "unverified"}
        assert record["sweep"]["networkUsed"] is True
        assert "live sweep 2026-08-19T18:15Z" in record["sweep"]["source"]
        assert record["networkBinding"]["pricingStatus"]
        extra = record["networkBinding"]["extra"]
        assert extra["probeStatus"] in allowed_probe_statuses
        latest_probe = extra["latestProbe"]
        assert latest_probe["date"] == "2026-08-20"
        assert latest_probe["probeType"] == "unpaid_route_discovery"
        assert latest_probe["configuredDiscoveryStatus"] == "not_routable_by_sdk"
        assert latest_probe["authorizedWei"] == "0"
        assert latest_probe["paidWei"] == "0"
        assert any(
            item["method"] == "probe" and "Phase 4 branch-SDK" in item["summary"]
            for item in record["provenance"]
        )


def test_audio_profiles_split_paid_attempts_from_unpaid_route_refresh() -> None:
    whisper = json.loads(
        (
            ROOT / "capability-manifests/whisper-large-v3-asr.interface-profile.json"
        ).read_text(encoding="utf-8")
    )
    demucs = json.loads(
        (
            ROOT / "capability-manifests/demucs-stem-split.interface-profile.json"
        ).read_text(encoding="utf-8")
    )
    for record in (whisper, demucs):
        extra = record["networkBinding"]["extra"]
        paid = extra["priorPaidAttempt"]
        capped = extra["latestCappedWorkloadProbe"]
        latest = extra["latestProbe"]
        assert paid["probeType"] == "capped_provider_workload"
        assert paid["requestPath"] == "/"
        assert paid["maxPriceWei"]
        assert paid["maxPriceSemantics"].endswith("not a strict total-spend cap")
        assert paid["advertisedPricePerUnitWei"]
        assert paid["timeoutSeconds"] > 0
        assert latest["probeType"] == "unpaid_route_discovery"
        assert latest["authorizedWei"] == "0"
        assert latest["paidWei"] == "0"
        assert "maxPriceWei" not in latest
        assert capped["probeType"] == "capped_provider_workload"
        assert capped["maxPriceWei"] == "10000000000"
        assert capped["httpStatus"] == 404
        assert capped["responseBodyExcerpt"] == "404: Not Found"
        assert capped["authorizedWei"] == "0"
        assert capped["paidWei"] == "0"
        assert capped["usd"] == "0"


def test_parler_profile_records_unverified_openapi_route_mismatch() -> None:
    record = json.loads(
        (
            ROOT / "capability-manifests/livepeer-parler-tts-mini.interface-profile.json"
        ).read_text(encoding="utf-8")
    )
    extra = record["networkBinding"]["extra"]

    assert record["verification"] == {"status": "unverified"}
    assert record["request"]["path"] == "/v1/tts"
    assert record["workedExample"]["request"]["path"] == "/v1/tts"
    assert set(extra["latestProbe"]["requestPaths"]) >= {"/v1/audio/speech", "/v1/tts"}
    assert extra["latestProbe"]["likelyRequestPath"] == "/v1/tts"
    assert "do not match" in extra["latestProbe"]["routeContractCaveat"]
    assert any(
        item["method"] == "probe"
        and "/v1/audio/speech" in item["summary"]
        and "/v1/tts" in item["summary"]
        and "do not match" in item["summary"]
        for item in record["provenance"]
    )


def test_audio_block_descriptions_state_remote_input_url_schemes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    for block_type in (AUDIO_ASR_BLOCK, AUDIO_STEM_BLOCK):
        rc = cli.main(["describe-block", block_type, "--json"])
        output = json.loads(capsys.readouterr().out)
        description = output["result"]["block"]["input_schema"]["properties"][
            "audio_url"
        ]["description"]

        assert rc == 0
        assert "http(s)" in description


def test_audio_promotion_does_not_add_app_specific_runtime_transport_or_cli_branches() -> None:
    app_ids = {
        AUDIO_ASR_APPLICATION,
        AUDIO_TTS_APPLICATION,
        AUDIO_STEM_SEPARATION_APPLICATION,
    }
    scanned = (
        ROOT / "livepeer_roboflow/runtime.py",
        ROOT / "livepeer_roboflow/capabilities/gateway_sdk.py",
        ROOT / "livepeer_roboflow/capabilities/gateway_sdk_offline.py",
        ROOT / "livepeer_roboflow/capabilities/adapters.py",
        ROOT / "livepeer_roboflow/cli.py",
    )
    for path in scanned:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.If, ast.IfExp, ast.Match)):
                source = ast.unparse(node)
                assert not any(app_id in source for app_id in app_ids), path
            if isinstance(node, ast.Dict):
                for key in node.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        assert key.value not in app_ids, path


def test_audio_asr_block_outputs_trim_compatible_chunks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from roboflow_livepeer_blocks.audio_promotions import LivepeerAudioASRV1
    from roboflow_livepeer_blocks.local_media import LivepeerLocalMediaTrimV1

    audio = _audio_file(tmp_path)
    sdk = FakeGatewaySDK({AUDIO_ASR_APPLICATION: _success_response(AUDIO_ASR_APPLICATION)})
    runtime = _runtime_with_sdk(monkeypatch, sdk)
    try:
        transcript = LivepeerAudioASRV1(livepeer_runtime=runtime).run(
            audio_path=str(audio)
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    def fake_trim(_source: Path, destination: Path, **_kwargs: Any) -> None:
        destination.write_bytes(b"clip")

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.local_media._run_ffmpeg_trim",
        fake_trim,
    )
    trimmed = LivepeerLocalMediaTrimV1().run(
        media_path=str(audio),
        transcript_chunks=transcript["chunks"],
        output_dir=str(tmp_path / "clips"),
        start_padding_seconds=0.0,
        end_padding_seconds=0.0,
    )

    assert trimmed["segment"]["text"] == "hello world"
    assert trimmed["segment"]["start"] == 0.0
    assert trimmed["segment"]["end"] == 1.25
