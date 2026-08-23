"""Foundation discovery CLI projection tests."""


from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
    FOUNDATION_RESOLVE_SCHEMA_VERSION,
    OPEN_CLEARINGHOUSE_API_KEY_ENV,
    OPEN_CLEARINGHOUSE_URL_ENV,
    FoundationDiscoveryFeeds,
    FoundationDiscoveryUnavailable,
    FoundationResolveResponse,
    FoundationSearchResponse,
)
from tests.support.foundation_discovery import (
    _foundation_feeds,
    _payload,
    _resolve_payload,
)


class _Foundation:
    base_url = "https://discover.livepeer.example"

    def __init__(self, *, failure: bool = False) -> None:
        self.failure = failure

    def discovery_feeds(self, **_kwargs: Any) -> FoundationDiscoveryFeeds:
        if self.failure:
            raise FoundationDiscoveryUnavailable("test outage")
        return _foundation_feeds()

    def search(self, **kwargs: Any) -> FoundationSearchResponse:
        if self.failure:
            raise FoundationDiscoveryUnavailable("test outage")
        return FoundationSearchResponse.model_validate(_payload())

    def resolve(self, **_kwargs: Any) -> FoundationResolveResponse:
        if self.failure:
            raise FoundationDiscoveryUnavailable("test outage")
        return FoundationResolveResponse.model_validate(_resolve_payload())


def _output(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def test_cli_capabilities_prefers_foundation_and_keeps_stable_envelope(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )
    rc = cli.main(["capabilities", "--json"])
    output = _output(capsys)

    assert rc == 0
    assert output["schema_version"] == "livepeer.cli.v1"
    assert output["command"] == "capabilities"
    assert output["manifest"]["discovery"]["source"] == "foundation"
    assert output["manifest"]["discovery"]["fallback_used"] is False
    assert output["manifest"]["source_counts"]["foundation"] >= 30
    assert output["manifest"]["source_counts"]["orchestrator_discovery"] == 10
    assert output["manifest"]["discovery"]["reviewed_search"] == {
        "attempted": True,
        "available": True,
        "result_count": 1,
    }
    assert any(
        item.get("interface_profile", {}).get("app") == "rembg-bg-remove"
        and item["capability"] == "image.background_removal"
        for item in output["manifest"]["items"]
    )
    assert not any(
        item["capability"] == "content.generate.storyboard"
        for item in output["manifest"]["items"]
    )


def test_cli_search_does_not_expose_quarantined_storyboard_metadata(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--task",
            "content.generate.storyboard",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] == 0
    assert output["items"] == []


def test_cli_search_lists_research_failed_advertised_apps_as_gaps(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--capability",
            "sam3",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] == 1
    assert output["gap_count"] == 1
    gap = output["advertised_gaps"][0]
    assert gap["catalog_access"] == {
        "status": "research_failed",
        "executable": False,
        "block_type": "",
        "profile_available": False,
        "verification_status": "unverified",
        "reason": "interface_profile_research_failed",
        "attempts": 3,
    }
    assert gap["coverage_status"] == "research_failed"
    assert gap["capability"] == "sam3"
    assert set(gap["sources"]) == {"foundation", "local_manifest"}
    assert gap["price_per_work_unit_wei"] == ""


def test_cli_search_retains_supplemental_promoted_profile_records(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--capability",
            "image.background_removal",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] == 1
    item = output["items"][0]
    assert item["coverage_status"] == "typed_block"
    assert item["interface_profile"]["app"] == "rembg-bg-remove"
    assert item["catalog_access"]["executable"] is False
    assert item["catalog_access"]["reason"] == "provider_transport_failed"
    assert set(item["sources"]) == {"local_manifest", "roboflow_blocks"}
    assert output["advertised_gaps"] == []


def test_catalog_access_uses_typed_bindings_and_respects_configuration() -> None:
    audio = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="audio.transcription",
            offering="livepeer-realtime-transcription",
            tasks=("transcribe",),
            transports=("websocket",),
            providers=("gateway_sdk",),
            sources=("local_manifest",),
            configured=False,
            provider_availability={"gateway_sdk": False},
            api_profile_id="livepeer.realtime-transcription.websocket.v1",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "persistent",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )
    image = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="image.analysis",
            offering="vision-general",
            tasks=("analyze-image",),
            providers=("gateway_sdk",),
            sources=("foundation",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="livepeer.image-analysis.http-json.v1",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "single_shot",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )

    assert audio["catalog_access"]["status"] == "typed_block"
    assert audio["catalog_access"]["block_type"] == (
        "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
    )
    assert audio["catalog_access"]["executable"] is False
    assert audio["catalog_access"]["reason"] == "provider_not_configured"
    assert image["catalog_access"]["status"] == "typed_block"
    assert image["catalog_access"]["block_type"] == (
        "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
    )
    assert image["catalog_access"]["executable"] is False
    assert image["catalog_access"]["reason"] == "gateway_image_payload_unsupported"


def test_catalog_access_preserves_real_image_payload_blocker(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["capabilities", "--offline", "--json"])
    output = json.loads(capsys.readouterr().out)
    by_offering = {
        item.get("offering"): item
        for item in output["result"]["manifest"]["items"]
        if item.get("offering") in {"florence-2", "moatus/florence-2-large"}
    }

    assert rc == 0
    assert set(by_offering) == {"florence-2", "moatus/florence-2-large"}
    for item in by_offering.values():
        assert item["catalog_access"]["status"] == "typed_block"
        assert item["catalog_access"]["executable"] is False
        assert (
            item["catalog_access"]["reason"]
            == "gateway_image_payload_unsupported"
        )


def test_catalog_access_does_not_override_item_executable_false() -> None:
    access = cli._catalog_access(
        {
            "capability": "text.completion",
            "tasks": ["text.completion"],
            "providers": ["gateway_sdk"],
            "configured": True,
            "provider_availability": {"gateway_sdk": True},
            "api_profile_id": "openai.chat-completions@v1",
            "block_type": "roboflow_livepeer_blocks/livepeer_text_completion@v1",
            "executable": False,
            "executable_reason": "live_discovery_required",
            "sources": ["local_manifest"],
        }
    )

    assert access["status"] == "typed_block"
    assert access["executable"] is False
    assert access["reason"] == "live_discovery_required"


def test_persistent_profiles_are_not_generic_gateway_executable() -> None:
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability="untyped.realtime",
            offering="untyped-realtime",
            tasks=("stream-transcribe",),
            transports=("websocket",),
            providers=("gateway_sdk",),
            sources=("foundation",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="livepeer.realtime.websocket.v1",
            session_type="streaming",
            metadata={
                "gateway_sdk": {
                    "expected_execution_mode": "persistent",
                    "application_contract": {"request_media_type": "application/json"},
                }
            },
        )
    )

    assert item["catalog_access"] == {
        "status": "api_profile_only",
        "executable": False,
        "block_type": "",
        "profile_available": False,
        "verification_status": "",
        "reason": "api_profile_record_not_packaged",
        "api_profile_id": "livepeer.realtime.websocket.v1",
    }
    assert item["coverage_status"] == "api_profile_only"


def test_validate_remains_static_when_foundation_source_is_configured(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    workflow = tmp_path / "workflow.json"
    workflow.write_text(
        json.dumps(
            {
                "version": "1.0",
                "inputs": [],
                "steps": [],
                "outputs": [],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "LIVEPEER_FOUNDATION_DISCOVERY_URL",
        "https://discover.livepeer.example",
    )
    monkeypatch.setattr(
        cli,
        "validate_public_workflow",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: pytest.fail("validate must not construct discovery"),
    )

    rc = cli.main(["validate", str(workflow), "--json"])
    output = _output(capsys)

    assert rc == 0
    assert output["command"] == "validate"
    assert output["ok"] is True


def test_cli_search_can_resolve_exact_foundation_access_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(),
    )

    rc = cli.main(
        [
            "search",
            "--provider",
            "endpoint",
            "--offering",
            "whisper-large-v3",
            "--resolve-access",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["resolution"] == {
        "schema_version": FOUNDATION_RESOLVE_SCHEMA_VERSION,
        "api_profile_id": "openai.audio-transcriptions.multipart@1",
        "offering_id": "whisper-large-v3",
        "access_path": "endpoint",
        "routing": "delegated_to_provider",
        "availability_note": "availability is evidence, not capacity",
            "execution_configuration": {
                "base_url": "https://loc.cloudspe.com",
                "base_url_env": OPEN_CLEARINGHOUSE_URL_ENV,
                "required_envs": [OPEN_CLEARINGHOUSE_API_KEY_ENV],
            },
    }
    assert "secret" not in json.dumps(output).lower()


def test_cli_search_falls_back_safely_when_foundation_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", raising=False)
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: _Foundation(failure=True),
    )

    rc = cli.main(["search", "--task", "transcribe", "--json"])
    output = _output(capsys)

    assert rc == 0
    assert output["schema_version"] == "livepeer.cli.v1"
    assert output["discovery"] == {
        "source": "local",
        "requested_source": "foundation",
        "fallback_used": True,
        "fallback_reason": "foundation_unavailable",
        "network_used": False,
    }
    assert output["count"] > 0


@pytest.mark.parametrize("foundation_configured", [False, True])
def test_cli_uses_loc_catalog_fallback_without_changing_provider(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    foundation_configured: bool,
) -> None:
    client = _Foundation(failure=True) if foundation_configured else None
    monkeypatch.setattr(
        cli.FoundationDiscoveryClient,
        "from_config",
        lambda **_kwargs: client,
    )
    monkeypatch.setattr(
        cli,
        "_load_catalog",
        lambda *_args, **_kwargs: {
            "items": [
                {
                    "name": "openai:vision",
                    "offerings": [
                        {
                            "id": "florence-2-large",
                            "extra": {
                                "interaction_mode": "http-reqresp@v0"
                            },
                        }
                    ],
                }
            ]
        },
    )

    rc = cli.main(
        [
            "search",
            "--provider",
            "endpoint",
            "--offering",
            "florence-2-large",
            "--json",
        ]
    )
    output = _output(capsys)

    assert rc == 0
    assert output["count"] >= 1
    loc_item = next(
        item
        for item in output["items"]
        if item["capability"] == "openai:vision"
    )
    assert loc_item["providers"] == ["endpoint"]
    assert output["discovery"]["source"] == "loc"
    assert output["discovery"]["requested_source"] == "foundation"
    assert output["discovery"]["fallback_used"] is True
    assert output["discovery"]["fallback_reason"] == (
        "foundation_unavailable"
        if foundation_configured
        else "foundation_not_configured"
    )
