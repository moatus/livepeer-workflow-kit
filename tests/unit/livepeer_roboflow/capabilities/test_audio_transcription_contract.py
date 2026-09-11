"""Fail-closed profile binding for the built-in finite transcription driver."""

from __future__ import annotations

import pytest

from livepeer_roboflow.capabilities.audio_transcription import AudioTranscriptionDriver
from livepeer_roboflow.capabilities.audio_transcription_contract import (
    FLAT_TRANSCRIPT_EVENTS,
    TranscriptionContractError,
    contract_for_manifest,
    contract_from_profile_constraints,
)
from livepeer_roboflow.capabilities.bundles import BUILTIN_CAPABILITY_BUNDLES


LEGACY_MANIFEST = "livepeer-example-realtime-transcription.interface-profile.json"


def _audio_bundle():
    return next(
        bundle
        for bundle in BUILTIN_CAPABILITY_BUNDLES
        if bundle.capability_id == "audio.transcription"
    )


def test_builtin_bundle_binds_one_consistent_legacy_application_contract() -> None:
    bundle = _audio_bundle()
    driver = bundle.create_driver()

    assert isinstance(driver, AudioTranscriptionDriver)
    assert [profile.app for profile in bundle.profiles] == [
        "livepeer-example/realtime-transcription",
        "livepeer-sample/vllm-realtime",
    ]
    assert driver.app == bundle.default_profile().app
    assert driver.profile == bundle.default_profile().api_profile_id
    assert driver.contract == contract_for_manifest(LEGACY_MANIFEST)
    assert driver.contract.path == "/transcribe"
    assert driver.contract.terminal_message() == ("text", "eos")
    assert driver.contract.event_schema == FLAT_TRANSCRIPT_EVENTS


def test_missing_selected_manifest_fails_closed() -> None:
    with pytest.raises(TranscriptionContractError) as failure:
        contract_for_manifest("not-installed.interface-profile.json")

    assert failure.value.code == "profile_manifest_missing"


@pytest.mark.parametrize(
    "constraints,code",
    [
        (None, "profile_contract_missing"),
        ({}, "profile_contract_missing"),
        (
            {"applicationContract": {"path": "/transcribe"}},
            "profile_event_schema_missing",
        ),
        (
            {
                "applicationContract": {
                    "path": "/transcribe",
                    "serverEventSchema": "flat_transcript_v1",
                }
            },
            "profile_terminal_invalid",
        ),
    ],
)
def test_incomplete_selected_contract_fails_closed(constraints, code: str) -> None:
    with pytest.raises(TranscriptionContractError) as failure:
        contract_from_profile_constraints(constraints)

    assert failure.value.code == code
