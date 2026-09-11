"""Capability-bundle declarations exported by the external plugin."""

from __future__ import annotations

from typing import Any

from livepeer_roboflow.capabilities.bundles import (
    CapabilityBundle,
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    InterfaceProfileDeclaration,
)

from .blocks import (
    AUDIO_DIARIZED_BATCH_BLOCK_TYPE,
    AUDIO_DIARIZED_STREAM_BLOCK_TYPE,
)
from .drivers import (
    AUDIO_DIARIZED_BATCH_CAPABILITY,
    AUDIO_DIARIZED_BATCH_PROFILE,
    AUDIO_DIARIZED_STREAM_CAPABILITY,
    AUDIO_DIARIZED_STREAM_PROFILE,
    MOATUS_AUDIO_DIARIZED_BATCH_APP,
    MOATUS_AUDIO_DIARIZED_STREAM_APP,
    NEMO_AUDIO_DIARIZED_STREAM_APP,
    MoatusAudioDiarizedMultipartDriver,
    MoatusAudioDiarizedStreamingDriver,
)


def capability_bundles(*, websocket_connector: Any = None) -> tuple[CapabilityBundle, ...]:
    """Declare one executable protocol and one intentionally blocked protocol."""

    stream_profile = InterfaceProfileDeclaration(
        manifest="moatus-audio-diarized-transcription-stream.interface-profile.json",
        app=MOATUS_AUDIO_DIARIZED_STREAM_APP,
        api_profile_id=AUDIO_DIARIZED_STREAM_PROFILE,
        offering_id=MOATUS_AUDIO_DIARIZED_STREAM_APP,
        connection_type="persistent_websocket",
    )
    nemo_stream_profile = InterfaceProfileDeclaration(
        manifest="nemo-diarized-asr.interface-profile.json",
        app=NEMO_AUDIO_DIARIZED_STREAM_APP,
        api_profile_id=AUDIO_DIARIZED_STREAM_PROFILE,
        offering_id=NEMO_AUDIO_DIARIZED_STREAM_APP,
        connection_type="persistent_websocket",
    )
    batch_profile = InterfaceProfileDeclaration(
        manifest="moatus-audio-diarized-transcription.interface-profile.json",
        app=MOATUS_AUDIO_DIARIZED_BATCH_APP,
        api_profile_id=AUDIO_DIARIZED_BATCH_PROFILE,
        offering_id=MOATUS_AUDIO_DIARIZED_BATCH_APP,
        connection_type="multipart_http",
    )
    return (
        CapabilityBundle(
            capability_id=AUDIO_DIARIZED_STREAM_CAPABILITY,
            driver_id=MoatusAudioDiarizedStreamingDriver.driver_id,
            block_type=AUDIO_DIARIZED_STREAM_BLOCK_TYPE,
            providers=("endpoint", "gateway_sdk"),
            profiles=(stream_profile, nemo_stream_profile),
            default_profile_app=stream_profile.app,
            application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
            driver_factory=lambda profile: MoatusAudioDiarizedStreamingDriver(
                app=profile.app if profile else MOATUS_AUDIO_DIARIZED_STREAM_APP,
                profile=(
                    profile.api_profile_id
                    if profile
                    else AUDIO_DIARIZED_STREAM_PROFILE
                ),
                websocket_connector=websocket_connector,
            ),
        ),
        CapabilityBundle(
            capability_id=AUDIO_DIARIZED_BATCH_CAPABILITY,
            driver_id=MoatusAudioDiarizedMultipartDriver.driver_id,
            block_type=AUDIO_DIARIZED_BATCH_BLOCK_TYPE,
            providers=("gateway_sdk",),
            profiles=(batch_profile,),
            default_profile_app=batch_profile.app,
            application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
            driver_factory=lambda profile: MoatusAudioDiarizedMultipartDriver(
                app=profile.app if profile else MOATUS_AUDIO_DIARIZED_BATCH_APP,
                profile=(
                    profile.api_profile_id
                    if profile
                    else AUDIO_DIARIZED_BATCH_PROFILE
                ),
            ),
            executability={
                "gateway_sdk": {
                    "executable": False,
                    "reason": "gateway_sdk_multipart_unsupported",
                    "message": (
                        "installed Gateway SDK has no public paid multipart "
                        "runner-call contract"
                    ),
                }
            },
        ),
    )


__all__ = ["capability_bundles"]
