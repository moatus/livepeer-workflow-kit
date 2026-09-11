"""Installed Livepeer capability bundle declarations.

Bundles are the package-owned extension point between Roboflow task blocks and
capability drivers. They name the semantic block, stable driver id, supported
providers, and reviewed interface profile manifests. Provider routing,
credentials, retries, and Gateway payment behavior stay in the runtime and
transports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .adapters import ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER
from .audio_promotions import (
    AUDIO_ASR_APPLICATION,
    AUDIO_ASR_CAPABILITY,
    AUDIO_ASR_PROFILE,
    AUDIO_STEM_SEPARATION_APPLICATION,
    AUDIO_STEM_SEPARATION_CAPABILITY,
    AUDIO_STEM_SEPARATION_PROFILE,
    AUDIO_TTS_APPLICATION,
    AUDIO_TTS_CAPABILITY,
    AUDIO_TTS_KOKORO_APPLICATION,
    AUDIO_TTS_KOKORO_PROFILE,
    AUDIO_TTS_PROFILE,
    SingleShotASRDriver,
    StemSeparationDriver,
    TextToSpeechDriver,
)
from .audio_transcription import (
    GATEWAY_AUDIO_APPLICATION,
    GATEWAY_AUDIO_PROFILE,
    VLLM_REALTIME_APPLICATION,
    VLLM_REALTIME_PROFILE,
    AudioTranscriptionDriver,
)
from .gateway_call import GATEWAY_CALL_CAPABILITY, GenericGatewayCallDriver
from .image_analysis import IMAGE_ANALYSIS_TASK, ImageAnalysisDriver
from .image_promotions import (
    IMAGE_BACKGROUND_REMOVAL_APPLICATION,
    IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
    IMAGE_BACKGROUND_REMOVAL_PROFILE,
    IMAGE_TEXT_TO_IMAGE_APPLICATION,
    IMAGE_TEXT_TO_IMAGE_CAPABILITY,
    IMAGE_TEXT_TO_IMAGE_PROFILE,
    IMAGE_UPSCALE_APPLICATION,
    IMAGE_UPSCALE_CAPABILITY,
    IMAGE_UPSCALE_PROFILE,
    BackgroundRemovalDriver,
    ImageUpscaleDriver,
    TextToImageDriver,
)
from .text_completion import TEXT_COMPLETION_TASK
from .registry import GATEWAY_CONNECTION_TYPES

GATEWAY_JSON_APPLICATION_CLIENT = "gateway_json"
GATEWAY_ADAPTER_APPLICATION_CLIENT = "gateway_connection_adapter"
ENDPOINT_PAID_JSON_APPLICATION_CLIENT = "endpoint_paid_json"
TEXT_APPLICATION_CLIENT = "text_completion"
AUDIO_TRANSCRIPTION_APPLICATION_CLIENT = "audio_transcription"
IMAGE_ANALYSIS_APPLICATION_CLIENT = "image_analysis"


@dataclass(frozen=True)
class InterfaceProfileDeclaration:
    """One reviewed interface profile owned by a capability bundle."""

    manifest: str
    app: str
    api_profile_id: str
    offering_id: str = ""
    connection_type: str = ""
    providers: tuple[str, ...] = ()
    workflow_offering_aliases: tuple[str, ...] = ()

    def to_catalog_metadata(self) -> dict[str, Any]:
        # Keep the installed block metadata shape stable. The normalized
        # connection lives in the interface-profile catalog and runtime
        # binding, not in Roboflow's block schema.
        metadata: dict[str, Any] = {
            "manifest": self.manifest,
            "app": self.app,
            "api_profile_id": self.api_profile_id,
            "offering_id": self.offering_id or self.app,
        }
        if self.providers:
            metadata["providers"] = list(self.providers)
        if self.workflow_offering_aliases:
            metadata["workflow_offering_aliases"] = list(
                self.workflow_offering_aliases
            )
        return metadata

    def supports_provider(self, provider: str) -> bool:
        return not self.providers or provider in self.providers


@dataclass(frozen=True)
class CapabilityApplicationBinding:
    """Provider-neutral bundle selection resolved to one Gateway application."""

    capability_id: str
    driver_id: str
    app: str
    api_profile_id: str
    offering_id: str
    connection_type: str


@dataclass(frozen=True)
class CapabilityBundle:
    """A semantic Roboflow block bound to one capability driver family."""

    capability_id: str
    driver_id: str
    block_type: str
    providers: tuple[str, ...]
    profiles: tuple[InterfaceProfileDeclaration, ...] = ()
    default_profile_app: str = ""
    application_client_binding: str = ""
    driver_factory: Callable[[InterfaceProfileDeclaration | None], Any] | None = None
    executability: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def default_profile(self) -> InterfaceProfileDeclaration | None:
        if not self.profiles:
            return None
        default_app = str(self.default_profile_app or "").strip()
        if not default_app:
            return self.profiles[0]
        for profile in self.profiles:
            if profile.app == default_app:
                return profile
        raise ValueError(
            f"capability {self.capability_id!r} default profile app "
            f"{default_app!r} is not declared"
        )

    def catalog_profiles(self) -> list[dict[str, Any]]:
        return [profile.to_catalog_metadata() for profile in self.profiles]

    def profile_for_provider(
        self,
        provider: str,
        *,
        application_or_offering: str = "",
    ) -> InterfaceProfileDeclaration | None:
        selected_provider = str(provider or "").strip()
        requested = str(application_or_offering or "").strip()
        if requested:
            matching = next(
                (
                    profile
                    for profile in self.profiles
                    if requested
                    in {
                        profile.app,
                        profile.offering_id,
                        *profile.workflow_offering_aliases,
                    }
                ),
                None,
            )
            if matching is None:
                return None
            if not matching.supports_provider(selected_provider):
                raise ValueError(
                    f"capability {self.capability_id!r} profile {matching.app!r} "
                    f"does not support provider {selected_provider!r}"
                )
            return matching
        candidates = tuple(
            profile
            for profile in self.profiles
            if profile.supports_provider(selected_provider)
        )
        if not candidates:
            return None
        default_app = str(self.default_profile_app or "").strip()
        return next(
            (profile for profile in candidates if profile.app == default_app),
            candidates[0],
        )

    def create_driver(
        self,
        profile: InterfaceProfileDeclaration | None = None,
    ) -> Any:
        if self.driver_factory is None:
            raise ValueError(f"capability {self.capability_id!r} has no driver factory")
        return self.driver_factory(profile or self.default_profile())


def _profile(
    manifest: str,
    *,
    app: str,
    api_profile_id: str,
    offering_id: str = "",
    connection_type: str = "buffered_http",
    providers: tuple[str, ...] = (),
    workflow_offering_aliases: tuple[str, ...] = (),
) -> InterfaceProfileDeclaration:
    return InterfaceProfileDeclaration(
        manifest=manifest,
        app=app,
        api_profile_id=api_profile_id,
        offering_id=offering_id or app,
        connection_type=connection_type,
        providers=providers,
        workflow_offering_aliases=workflow_offering_aliases,
    )


def _status(executable: bool, reason: str, **extra: Any) -> Mapping[str, Any]:
    return {"executable": executable, "reason": reason, **extra}


BUILTIN_CAPABILITY_BUNDLES: tuple[CapabilityBundle, ...] = (
    CapabilityBundle(
        capability_id=TEXT_COMPLETION_TASK,
        driver_id="text.completion.openai-chat@v1",
        block_type="roboflow_livepeer_blocks/livepeer_text_completion@v1",
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        application_client_binding=TEXT_APPLICATION_CLIENT,
        driver_factory=lambda _profile: __import__(
            "livepeer_roboflow.runtime", fromlist=("OpenAITextCompletionDriver",)
        ).OpenAITextCompletionDriver(),
    ),
    CapabilityBundle(
        capability_id="audio.transcription",
        driver_id=AudioTranscriptionDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_audio_transcribe@v1",
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        profiles=(
            _profile(
                "livepeer-example-realtime-transcription.interface-profile.json",
                app=GATEWAY_AUDIO_APPLICATION,
                api_profile_id=GATEWAY_AUDIO_PROFILE,
                connection_type="persistent_websocket",
                workflow_offering_aliases=(
                    "openai:audio-transcriptions",
                    "whisper-large-v3",
                ),
            ),
            _profile(
                "livepeer-sample-vllm-realtime.interface-profile.json",
                app=VLLM_REALTIME_APPLICATION,
                api_profile_id=VLLM_REALTIME_PROFILE,
                connection_type="trickle_session",
                providers=(GATEWAY_SDK_PROVIDER,),
            ),
        ),
        default_profile_app=GATEWAY_AUDIO_APPLICATION,
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=AudioTranscriptionDriver.from_declaration,
    ),
    CapabilityBundle(
        capability_id=GATEWAY_CALL_CAPABILITY,
        driver_id=GenericGatewayCallDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_gateway_call@v1",
        providers=(GATEWAY_SDK_PROVIDER,),
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
    ),
    CapabilityBundle(
        capability_id=AUDIO_ASR_CAPABILITY,
        driver_id=SingleShotASRDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_audio_asr@v1",
        providers=(GATEWAY_SDK_PROVIDER,),
        profiles=(
            _profile(
                "whisper-large-v3-asr.interface-profile.json",
                app=AUDIO_ASR_APPLICATION,
                api_profile_id=AUDIO_ASR_PROFILE,
            ),
        ),
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
        driver_factory=lambda profile: SingleShotASRDriver(
            app=profile.app if profile else AUDIO_ASR_APPLICATION,
            profile=profile.api_profile_id if profile else AUDIO_ASR_PROFILE,
        ),
    ),
    CapabilityBundle(
        capability_id=AUDIO_TTS_CAPABILITY,
        driver_id=TextToSpeechDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_text_to_speech@v1",
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        profiles=(
            _profile(
                "livepeer-parler-tts-mini.interface-profile.json",
                app=AUDIO_TTS_APPLICATION,
                api_profile_id=AUDIO_TTS_PROFILE,
                providers=(GATEWAY_SDK_PROVIDER,),
            ),
            _profile(
                "kokoro-openai-audio-speech.interface-profile.json",
                app=AUDIO_TTS_KOKORO_APPLICATION,
                api_profile_id=AUDIO_TTS_KOKORO_PROFILE,
                providers=(ENDPOINT_PROVIDER,),
            ),
        ),
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
        driver_factory=lambda profile: TextToSpeechDriver(
            app=profile.app if profile else AUDIO_TTS_APPLICATION,
            profile=profile.api_profile_id if profile else AUDIO_TTS_PROFILE,
        ),
    ),
    CapabilityBundle(
        capability_id=AUDIO_STEM_SEPARATION_CAPABILITY,
        driver_id=StemSeparationDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1",
        providers=(GATEWAY_SDK_PROVIDER,),
        profiles=(
            _profile(
                "demucs-stem-split.interface-profile.json",
                app=AUDIO_STEM_SEPARATION_APPLICATION,
                api_profile_id=AUDIO_STEM_SEPARATION_PROFILE,
            ),
        ),
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
        driver_factory=lambda profile: StemSeparationDriver(
            app=profile.app if profile else AUDIO_STEM_SEPARATION_APPLICATION,
            profile=profile.api_profile_id if profile else AUDIO_STEM_SEPARATION_PROFILE,
        ),
    ),
    CapabilityBundle(
        capability_id=IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
        driver_id=BackgroundRemovalDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_image_background_removal@v1",
        providers=(GATEWAY_SDK_PROVIDER,),
        profiles=(
            _profile(
                "rembg-bg-remove.interface-profile.json",
                app=IMAGE_BACKGROUND_REMOVAL_APPLICATION,
                api_profile_id=IMAGE_BACKGROUND_REMOVAL_PROFILE,
            ),
        ),
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
        driver_factory=lambda profile: BackgroundRemovalDriver(
            app=profile.app if profile else IMAGE_BACKGROUND_REMOVAL_APPLICATION,
            profile=(
                profile.api_profile_id
                if profile
                else IMAGE_BACKGROUND_REMOVAL_PROFILE
            ),
        ),
    ),
    CapabilityBundle(
        capability_id=IMAGE_UPSCALE_CAPABILITY,
        driver_id=ImageUpscaleDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_image_upscale@v1",
        providers=(GATEWAY_SDK_PROVIDER,),
        profiles=(
            _profile(
                "real-esrgan-upscale.interface-profile.json",
                app=IMAGE_UPSCALE_APPLICATION,
                api_profile_id=IMAGE_UPSCALE_PROFILE,
            ),
        ),
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
        driver_factory=lambda profile: ImageUpscaleDriver(
            app=profile.app if profile else IMAGE_UPSCALE_APPLICATION,
            profile=profile.api_profile_id if profile else IMAGE_UPSCALE_PROFILE,
        ),
    ),
    CapabilityBundle(
        capability_id=IMAGE_TEXT_TO_IMAGE_CAPABILITY,
        driver_id=TextToImageDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_text_to_image@v1",
        providers=(ENDPOINT_PROVIDER,),
        profiles=(
            _profile(
                "image-generation-black-forest-labs-flux.1-dev.interface-profile.json",
                app=IMAGE_TEXT_TO_IMAGE_APPLICATION,
                api_profile_id=IMAGE_TEXT_TO_IMAGE_PROFILE,
            ),
        ),
        application_client_binding=ENDPOINT_PAID_JSON_APPLICATION_CLIENT,
        driver_factory=lambda profile: TextToImageDriver(
            app=profile.app if profile else IMAGE_TEXT_TO_IMAGE_APPLICATION,
            profile=profile.api_profile_id if profile else IMAGE_TEXT_TO_IMAGE_PROFILE,
        ),
    ),
    CapabilityBundle(
        capability_id=IMAGE_ANALYSIS_TASK,
        driver_id=ImageAnalysisDriver.driver_id,
        block_type="roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1",
        providers=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        profiles=(
            _profile(
                "florence-2.interface-profile.json",
                app="florence-2",
                api_profile_id="livepeer.florence-2.vision-analyze-json@v1",
            ),
            _profile(
                "moatus-florence-2-large.interface-profile.json",
                app="moatus/florence-2-large",
                api_profile_id="livepeer.florence-2.vision-analyze-json@v1",
            ),
        ),
        default_profile_app="florence-2",
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=lambda profile: ImageAnalysisDriver(
            app=profile.app if profile else "florence-2",
            profile=(
                profile.api_profile_id
                if profile
                else "livepeer.florence-2.vision-analyze-json@v1"
            ),
        ),
        executability={
            ENDPOINT_PROVIDER: _status(True, "provider_binding_available"),
            GATEWAY_SDK_PROVIDER: _status(True, "provider_binding_available"),
        },
    ),
)


def capability_bundles(
    extra_bundles: Sequence[CapabilityBundle] = (),
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[CapabilityBundle, ...]:
    """Return deterministic built-in, installed-plugin, and caller bundles."""

    from ..extensions import load_installed_livepeer_capabilities

    installed = load_installed_livepeer_capabilities(environ=environ)
    return merge_capability_bundles(
        (
            *BUILTIN_CAPABILITY_BUNDLES,
            *installed.bundles,
            *tuple(extra_bundles),
        )
    )


def merge_capability_bundles(
    bundles: Sequence[CapabilityBundle],
) -> tuple[CapabilityBundle, ...]:
    """Validate and deterministically merge an explicit bundle sequence."""

    return _merge_capability_bundles(tuple(bundles))


def capability_bundle_index(
    extra_bundles: Sequence[CapabilityBundle] = (),
    *,
    environ: Mapping[str, str] | None = None,
) -> dict[str, CapabilityBundle]:
    return {
        bundle.capability_id: bundle
        for bundle in capability_bundles(extra_bundles, environ=environ)
    }


def capability_bundle_for_block(
    block_type: str,
    *,
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
) -> CapabilityBundle | None:
    requested = str(block_type or "").strip()
    for bundle in capability_bundles(extra_bundles, environ=environ):
        if bundle.block_type == requested:
            return bundle
    return None


def capability_application_binding(
    capability_id: str,
    *,
    app: str = "",
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
) -> CapabilityApplicationBinding:
    """Resolve a semantic capability to its selected application profile."""

    capability = str(capability_id or "").strip()
    bundle = capability_bundle_index(extra_bundles, environ=environ).get(capability)
    if bundle is None:
        raise ValueError(f"capability {capability!r} has no installed bundle")
    selected_app = str(app or "").strip()
    profile = None
    if selected_app:
        profile = next(
            (item for item in bundle.profiles if item.app == selected_app),
            None,
        )
        if profile is None:
            raise ValueError(
                f"capability {capability!r} has no profile for app {selected_app!r}"
            )
    else:
        profile = bundle.default_profile()
    if profile is None:
        raise ValueError(f"capability {capability!r} has no application profile")
    connection_type = str(profile.connection_type or "buffered_http").strip()
    if connection_type not in GATEWAY_CONNECTION_TYPES:
        raise ValueError(
            f"capability {capability!r} profile {profile.app!r} has unsupported "
            f"connection type {connection_type!r}"
        )
    return CapabilityApplicationBinding(
        capability_id=capability,
        driver_id=bundle.driver_id,
        app=profile.app,
        api_profile_id=profile.api_profile_id,
        offering_id=profile.offering_id or profile.app,
        connection_type=connection_type,
    )


def capability_bundle_for_application(
    app: str,
    *,
    extra_bundles: Sequence[CapabilityBundle] = (),
    environ: Mapping[str, str] | None = None,
) -> CapabilityBundle | None:
    """Find the unique installed bundle owning an application profile."""

    requested = str(app or "").strip()
    for bundle in capability_bundles(extra_bundles, environ=environ):
        if any(profile.app == requested for profile in bundle.profiles):
            return bundle
    return None


def gateway_json_driver_ids(
    extra_bundles: Sequence[CapabilityBundle] = (),
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    seen: set[str] = set()
    result: list[str] = []
    for bundle in capability_bundles(extra_bundles, environ=environ):
        if bundle.application_client_binding != GATEWAY_JSON_APPLICATION_CLIENT:
            continue
        if bundle.driver_id in seen:
            continue
        seen.add(bundle.driver_id)
        result.append(bundle.driver_id)
    return tuple(result)


def gateway_adapter_application_bindings(
    extra_bundles: Sequence[CapabilityBundle] = (),
    *,
    environ: Mapping[str, str] | None = None,
) -> tuple[CapabilityApplicationBinding, ...]:
    """Return every reviewed profile binding for connection-adapter bundles.

    A driver family may expose more than one application behind the same
    protocol.  Returning only the default profile would let profile selection
    create the right driver while the runtime still reserved the wrong app.
    """

    result: list[CapabilityApplicationBinding] = []
    for bundle in capability_bundles(extra_bundles, environ=environ):
        if bundle.application_client_binding != GATEWAY_ADAPTER_APPLICATION_CLIENT:
            continue
        for profile in bundle.profiles:
            result.append(
                capability_application_binding(
                    bundle.capability_id,
                    app=profile.app,
                    extra_bundles=extra_bundles,
                    environ=environ,
                )
            )
    return tuple(result)


def validate_bundle_profile_declarations(
    manifest_root: Any,
    *,
    bundles: Iterable[CapabilityBundle] = BUILTIN_CAPABILITY_BUNDLES,
) -> None:
    """Validate that bundle-owned profile references match packaged manifests."""

    from .registry import CapabilityRegistry

    root = (
        Path(manifest_root)
        if isinstance(manifest_root, (str, Path))
        else manifest_root
    )
    loaded = {
        Path(entry.metadata["interface_profile"]["manifest"]).name: entry
        for entry in CapabilityRegistry.from_local_manifests(
            root,
            gateway_configured=False,
        ).entries
        if isinstance(entry.metadata, Mapping)
        and isinstance(entry.metadata.get("interface_profile"), Mapping)
    }
    for bundle in bundles:
        for profile in bundle.profiles:
            entry = loaded.get(profile.manifest)
            if entry is None:
                raise ValueError(
                    f"bundle {bundle.capability_id!r} references missing "
                    f"profile manifest {profile.manifest!r}"
                )
            actual = entry.metadata["interface_profile"]
            expected = profile.to_catalog_metadata()
            mismatches = {
                key: (expected[key], actual.get(json_key))
                for key, json_key in {
                    "app": "app",
                    "api_profile_id": "apiProfileId",
                    "offering_id": "offeringId",
                }.items()
                if str(actual.get(json_key) or "") != expected[key]
            }
            if entry.capability != bundle.capability_id:
                mismatches["capability_id"] = (
                    bundle.capability_id,
                    entry.capability,
                )
            actual_connection = str(
                entry.metadata.get("operation", {}).get("connectionType")
                or entry.metadata.get("gateway_sdk", {}).get("connection_type")
                or ""
            )
            if profile.connection_type and actual_connection != profile.connection_type:
                mismatches["connection_type"] = (
                    profile.connection_type,
                    actual_connection,
                )
            if mismatches:
                raise ValueError(
                    f"bundle {bundle.capability_id!r} profile "
                    f"{profile.manifest!r} mismatch: {mismatches}"
                )


def _merge_capability_bundles(
    bundles: Sequence[CapabilityBundle],
) -> tuple[CapabilityBundle, ...]:
    by_capability: dict[str, CapabilityBundle] = {}
    order: list[str] = []
    for bundle in bundles:
        _validate_bundle_shape(bundle)
        existing = by_capability.get(bundle.capability_id)
        if existing is None:
            by_capability[bundle.capability_id] = bundle
            order.append(bundle.capability_id)
            continue
        by_capability[bundle.capability_id] = _merge_same_capability_bundle(
            existing,
            bundle,
        )
    effective = tuple(by_capability[capability_id] for capability_id in order)
    _validate_effective_bundle_uniqueness(effective)
    return effective


def _validate_bundle_shape(bundle: CapabilityBundle) -> None:
    required = {
        "capability_id": bundle.capability_id,
        "driver_id": bundle.driver_id,
        "block_type": bundle.block_type,
    }
    missing = [name for name, value in required.items() if not str(value or "").strip()]
    if missing:
        raise ValueError(
            f"capability bundle missing required field(s): {', '.join(missing)}"
        )
    if not bundle.providers:
        raise ValueError(
            f"capability bundle {bundle.capability_id!r} declares no providers"
        )
    for profile in bundle.profiles:
        invalid_providers = set(profile.providers).difference(bundle.providers)
        if invalid_providers:
            raise ValueError(
                f"capability bundle {bundle.capability_id!r} profile "
                f"{profile.app!r} declares providers outside its bundle: "
                f"{sorted(invalid_providers)}"
            )
        connection_type = str(profile.connection_type or "").strip()
        if connection_type and connection_type not in GATEWAY_CONNECTION_TYPES:
            raise ValueError(
                f"capability bundle {bundle.capability_id!r} profile "
                f"{profile.app!r} has unsupported connection type "
                f"{connection_type!r}"
            )


def _merge_same_capability_bundle(
    left: CapabilityBundle,
    right: CapabilityBundle,
) -> CapabilityBundle:
    mismatches = {
        field: (getattr(left, field), getattr(right, field))
        for field in ("block_type", "driver_id", "providers")
        if getattr(left, field) != getattr(right, field)
    }
    if (
        right.application_client_binding
        and right.application_client_binding != left.application_client_binding
    ):
        mismatches["application_client_binding"] = (
            left.application_client_binding,
            right.application_client_binding,
        )
    if mismatches:
        raise ValueError(
            f"duplicate capability bundle {left.capability_id!r} is incompatible: "
            f"{mismatches}"
        )
    if right.executability and dict(right.executability) != dict(left.executability):
        raise ValueError(
            f"duplicate capability bundle {left.capability_id!r} cannot override "
            "executability"
        )
    if right.driver_factory is not None and right.driver_factory is not left.driver_factory:
        if left.driver_factory is not None:
            raise ValueError(
                f"duplicate capability bundle {left.capability_id!r} cannot "
                "replace driver_factory"
            )
    merged = CapabilityBundle(
        capability_id=left.capability_id,
        driver_id=left.driver_id,
        block_type=left.block_type,
        providers=left.providers,
        profiles=(*left.profiles, *right.profiles),
        default_profile_app=right.default_profile_app or left.default_profile_app,
        application_client_binding=left.application_client_binding,
        driver_factory=left.driver_factory or right.driver_factory,
        executability=left.executability,
    )
    merged.default_profile()
    return merged


def _validate_effective_bundle_uniqueness(
    bundles: Sequence[CapabilityBundle],
) -> None:
    block_types: dict[str, str] = {}
    driver_ids: dict[str, str] = {}
    profile_apps: dict[str, str] = {}
    profile_manifests: dict[str, str] = {}
    for bundle in bundles:
        _record_unique(
            block_types,
            key=bundle.block_type,
            value=bundle.capability_id,
            label="block_type",
        )
        owner = driver_ids.get(bundle.driver_id)
        if owner is not None and owner != bundle.capability_id:
            raise ValueError(
                f"driver_id {bundle.driver_id!r} is declared by both "
                f"{owner!r} and {bundle.capability_id!r}"
            )
        driver_ids[bundle.driver_id] = bundle.capability_id
        bundle.default_profile()
        for profile in bundle.profiles:
            _record_unique(
                profile_apps,
                key=profile.app,
                value=bundle.capability_id,
                label="profile app",
            )
            _record_unique(
                profile_manifests,
                key=profile.manifest,
                value=bundle.capability_id,
                label="profile manifest",
            )


def _record_unique(
    seen: dict[str, str],
    *,
    key: str,
    value: str,
    label: str,
) -> None:
    normalized = str(key or "").strip()
    if not normalized:
        raise ValueError(f"capability bundle {value!r} has empty {label}")
    owner = seen.get(normalized)
    if owner is not None:
        raise ValueError(
            f"duplicate {label} {normalized!r} in capability bundles "
            f"{owner!r} and {value!r}"
        )
    seen[normalized] = value


__all__ = [
    "AUDIO_TRANSCRIPTION_APPLICATION_CLIENT",
    "BUILTIN_CAPABILITY_BUNDLES",
    "CapabilityBundle",
    "CapabilityApplicationBinding",
    "ENDPOINT_PAID_JSON_APPLICATION_CLIENT",
    "GATEWAY_ADAPTER_APPLICATION_CLIENT",
    "GATEWAY_JSON_APPLICATION_CLIENT",
    "IMAGE_ANALYSIS_APPLICATION_CLIENT",
    "InterfaceProfileDeclaration",
    "TEXT_APPLICATION_CLIENT",
    "capability_bundle_for_block",
    "capability_bundle_for_application",
    "capability_application_binding",
    "capability_bundle_index",
    "capability_bundles",
    "gateway_json_driver_ids",
    "gateway_adapter_application_bindings",
    "merge_capability_bundles",
    "validate_bundle_profile_declarations",
]
