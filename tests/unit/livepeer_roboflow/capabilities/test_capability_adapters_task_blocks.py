"""Task block wrapper tests for shared capability adapters."""


from __future__ import annotations

import json
from typing import Any, Dict, Mapping

import pytest

from livepeer_roboflow.capabilities import (
    CapabilityProviderError,
    CapabilityInvocation,
    CapabilityManifestEntry,
    CapabilityRegistry,
    EndpointProvider,
    ExistingClientEndpointTransport,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    HandlerEndpointTransport,
    LivepeerCapabilityClient,
    build_capability_registry,
    normalize_capability_result,
)
from livepeer_roboflow.schemas.capability import CapabilityResult
from roboflow_livepeer_blocks.providers import (
    CapabilityCatalog,
    LivepeerModulesProvider,
    run_capability_adapter,
)
from roboflow_livepeer_blocks.block import LivepeerAudioTranscribeV1
from tests.support.capability_adapters import (
    ENVELOPE_FIELDS,
    GATEWAY_BUDGET_OPTIONS,
    RECORDED_LOC_FIXTURE,
    REPO_ROOT,
    _FakeGateway,
    _configured_registry,
    _endpoint_client,
    _gateway_client,
    _loc_catalog,
)


def test_bounded_transcription_block_delegates_and_preserves_flat_outputs():
    adapter_data = {
        "text": "hello",
        "chunks": [{"text": "hello"}],
        "actual_units": 1,
        "job_ids": ["job-1"],
        "work_ids": ["work-1"],
        "raw_responses": [{"status_code": 200}],
    }
    class _Runtime:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def execute_capability(
            self, capability_id: str, inputs: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            self.calls.append({"capability_id": capability_id, "inputs": dict(inputs)})
            return {
                "status": "completed",
                "data": dict(adapter_data),
            }

    runtime = _Runtime()
    block = LivepeerAudioTranscribeV1(
        api_key="unused",
        livepeer_runtime=runtime,
    )

    result = block.run(
        "fixture.wav",
        capability="cap:audio",
        offering="batch-offering",
    )

    assert result == {
        "text": "hello",
        "chunks": [{"text": "hello"}],
        "result": {
            "status": "completed",
            "data": adapter_data,
        },
    }
    assert runtime.calls[0]["capability_id"] == "audio.transcription"
    assert runtime.calls[0]["inputs"]["capability"] == "cap:audio"
    assert runtime.calls[0]["inputs"]["offering"] == "batch-offering"


def test_compatibility_bridge_uses_injected_adapter_without_output_shape_change():
    class Adapter:
        calls: list[dict[str, Any]] = []

        def call(self, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            self.calls.append({"payload": dict(payload), **dict(kwargs)})
            return {
                "status": "completed",
                "data": {"transcription_session": {"text": "hello"}},
                "usage": {"work_units": 1},
            }

    adapter = Adapter()

    result = run_capability_adapter(
        task="stream-transcribe",
        operation="stream_transcription",
        capability="cap:audio",
        offering="meeting-stream",
        payload={"pcm_descriptor": {"kind": "pcm16_audio_stream"}},
        legacy_handler=lambda **_kwargs: None,
        capability_adapter=adapter,
        provider="endpoint",
    )

    assert result == {
        "transcription_session": {"text": "hello"},
    }
    assert adapter.calls == [
        {
            "payload": {"pcm_descriptor": {"kind": "pcm16_audio_stream"}},
            "provider": "endpoint",
            "capability": "cap:audio",
            "offering": "meeting-stream",
        }
    ]


def test_bridge_without_injected_adapter_never_falls_back_to_legacy_handler(monkeypatch):
    for name in (
        "LIVEPEER_GATEWAY_TOKEN",
        "LIVEPEER_GATEWAY_SIGNER_URL",
        "LIVEPEER_SIGNER",
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
    ):
        monkeypatch.delenv(name, raising=False)
    calls = []

    with pytest.raises(RuntimeError, match="explicit test capability_adapter"):
        run_capability_adapter(
            task="transcribe",
            operation="transcribe",
            capability="cap:audio",
            offering="batch",
            payload={"audio_path": "fixture.wav"},
            legacy_handler=lambda **kwargs: calls.append(kwargs),
            provider="gateway_sdk",
        )

    assert calls == []
