"""Provider adapters for dynamic Livepeer module discovery.

Provider profiles are gateway adapters, not hardcoded model catalogs. The
Livepeer Modules adapter discovers capabilities from Cloudspe/Open
Clearinghouse at runtime and returns workflow parameters for selected
capabilities.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Union

from .config import (
    DEFAULT_OPEN_CLEARINGHOUSE_URL,
    OPEN_CLEARINGHOUSE_API_KEY_ENV,
    OPEN_CLEARINGHOUSE_URL_ENV,
)


class ProviderConfigurationError(RuntimeError):
    """Raised when a provider cannot be used due to missing configuration."""


class ProviderDiscoveryError(RuntimeError):
    """Raised when provider discovery fails."""


@dataclass(frozen=True)
class CapabilityOffering:
    capability: str
    offering: str
    work_unit: str
    price_per_work_unit_wei: str
    extra: Mapping[str, Any]

    @property
    def interaction_mode(self) -> str:
        return str(self.extra.get("interaction_mode") or "")

    @property
    def accepts_image_input(self) -> bool:
        return is_image_understanding_offering(self)


class CapabilityCatalog:
    """Thin normalized view over provider-specific capability payloads."""

    def __init__(self, *, provider_name: str, raw: Mapping[str, Any]) -> None:
        self.provider_name = provider_name
        self.raw = raw
        self._offerings = self._parse_offerings(raw)

    @staticmethod
    def _parse_offerings(raw: Mapping[str, Any]) -> List[CapabilityOffering]:
        offerings: List[CapabilityOffering] = []
        for item in raw.get("items", []):
            capability = str(item.get("name") or "")
            for offering in item.get("offerings", []):
                offerings.append(
                    CapabilityOffering(
                        capability=capability,
                        offering=str(offering.get("id") or ""),
                        work_unit=str(offering.get("work_unit") or item.get("work_unit") or ""),
                        price_per_work_unit_wei=str(
                            offering.get("price_per_work_unit_wei") or ""
                        ),
                        extra=offering.get("extra") or {},
                    )
                )
        return offerings

    @property
    def offerings(self) -> List[CapabilityOffering]:
        return list(self._offerings)

    def image_understanding_offerings(
        self,
        *,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
    ) -> List[CapabilityOffering]:
        return [
            item
            for item in self._offerings
            if (capability is None or item.capability == capability)
            and (offering is None or item.offering == offering)
            and item.interaction_mode == "http-reqresp@v0"
            and is_image_understanding_offering(item)
        ]

    def find(
        self,
        *,
        capability: str,
        offering: Optional[str] = None,
        interaction_mode: Optional[str] = None,
        task: Optional[str] = None,
    ) -> CapabilityOffering:
        matches = [
            item
            for item in self._offerings
            if item.capability == capability
            and (offering is None or item.offering == offering)
            and (interaction_mode is None or item.interaction_mode == interaction_mode)
            and (task is None or _contains_task(item.extra, task))
        ]
        if not matches:
            available = ", ".join(
                f"{item.capability}/{item.offering}({item.interaction_mode})"
                for item in self._offerings
                if item.capability == capability
            )
            raise ProviderDiscoveryError(
                f"No provider offering matched capability={capability!r}, "
                f"offering={offering!r}, interaction_mode={interaction_mode!r}, "
                f"task={task!r}. Available for capability: {available or 'none'}"
            )
        return matches[0]


def _contains_task(extra: Mapping[str, Any], task: str) -> bool:
    wanted = task.lower()
    stack: List[Any] = [extra]
    while stack:
        value = stack.pop()
        if isinstance(value, Mapping):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str) and value.lower() == wanted:
            return True
    return False


def _contains_text(value: Any, text: str) -> bool:
    wanted = text.lower()
    stack: List[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
        elif isinstance(current, str) and wanted in current.lower():
            return True
    return False


def _normalized_value_strings(value: Any) -> set[str]:
    values: set[str] = set()
    stack: List[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple, set)):
            stack.extend(current)
        elif isinstance(current, str):
            normalized = current.strip().lower().replace("_", "-")
            if not normalized:
                continue
            values.add(normalized)
            values.update(
                token
                for token in re.split(r"[,;|\s]+", normalized)
                if token
            )
    return values


_IMAGE_MODALITY_KEYS = {
    "accepts",
    "accepts-input",
    "content-types",
    "input",
    "input-content-types",
    "input-modalities",
    "input-modality",
    "input-types",
    "modalities",
    "modality",
}
_IMAGE_BOOLEAN_KEYS = {
    "accepts-image",
    "image",
    "image-input",
    "multimodal",
    "vision",
}
_IMAGE_MODALITY_VALUES = {
    "image",
    "images",
    "image-base64",
    "image-url",
    "multimodal",
    "vision",
}


def _metadata_image_input_state(extra: Mapping[str, Any]) -> Optional[bool]:
    """Return True/False for explicit image-input metadata, else None."""

    affirmative = False
    declared_modalities = False
    declared_boolean = False
    stack: List[Mapping[str, Any]] = [extra]
    while stack:
        current = stack.pop()
        for raw_key, value in current.items():
            key = str(raw_key).strip().lower().replace("_", "-")
            if isinstance(value, Mapping):
                stack.append(value)
            elif isinstance(value, list):
                stack.extend(item for item in value if isinstance(item, Mapping))

            if key in _IMAGE_BOOLEAN_KEYS:
                # A structured namespace such as ``vision: {task: analyze}``
                # is not itself an input-modality assertion. Native vision
                # capabilities may still qualify from their capability/task,
                # while chat offerings still need an affirmative input value.
                if isinstance(value, Mapping):
                    continue
                declared_boolean = True
                normalized_values = _normalized_value_strings(value)
                if value is False or value == 0 or normalized_values.intersection(
                    {"false", "no", "none", "off", "text-only"}
                ):
                    return False
                if (
                    value is True
                    or value == 1
                    or normalized_values.intersection(
                        _IMAGE_MODALITY_VALUES | {"true", "yes", "on"}
                    )
                    or any(item.startswith("image/") for item in normalized_values)
                ):
                    affirmative = True
            if key in _IMAGE_MODALITY_KEYS:
                declared_modalities = True
                values = _normalized_value_strings(value)
                if values.intersection(_IMAGE_MODALITY_VALUES) or any(
                    item.startswith("image/") for item in values
                ):
                    affirmative = True
    if affirmative:
        return True
    if declared_modalities or declared_boolean:
        return False
    return None


def is_image_understanding_offering(offering: CapabilityOffering) -> bool:
    """Return whether an offering explicitly accepts images for understanding.

    Text-only chat models and text-to-image generation are deliberately not
    inferred as vision substitutes. A chat-completions offering qualifies only
    when its metadata explicitly advertises image/multimodal input.
    """

    capability = offering.capability.strip().lower().replace("_", "-")
    offering_id = offering.offering.strip().lower().replace("_", "-")
    strings = _normalized_value_strings(offering.extra)
    combined = " ".join((capability, offering_id, *sorted(strings)))

    generation = (
        "image-generation" in combined
        or "images-generation" in combined
        or "text-to-image" in combined
        or "flux" in combined
    )
    if generation:
        return False

    native_vision_capability = (
        capability == "openai:vision"
        or "image-understanding" in capability
        or "image-analysis" in capability
        or "image-to-text" in capability
        or capability.startswith("vision")
        or ":vision" in capability
    )
    image_input_state = _metadata_image_input_state(offering.extra)
    if image_input_state is False:
        return False
    explicit_image_input = image_input_state is True
    understanding_task = any(
        marker in strings
        for marker in (
            "analyze",
            "analyze-image",
            "caption",
            "detailed-caption",
            "image-understanding",
            "ocr",
            "screen-understanding",
            "vision",
        )
    )
    if capability in {"openai:chat-completions", "openai:responses"}:
        return explicit_image_input and understanding_task
    return native_vision_capability and (
        understanding_task
        or explicit_image_input
        or "image-understanding" in capability
        or "image-analysis" in capability
        or "image-to-text" in capability
    )


def image_understanding_selection_metadata(
    offering: CapabilityOffering,
) -> Dict[str, Any]:
    """Return secret-free provenance for an already selected catalog offering."""

    compatible = is_image_understanding_offering(offering)
    strings = _normalized_value_strings(offering.extra)
    combined = " ".join(
        (
            offering.capability.strip().lower().replace("_", "-"),
            offering.offering.strip().lower().replace("_", "-"),
            *sorted(strings),
        )
    )
    image_generation = (
        "image-generation" in combined
        or "images-generation" in combined
        or "text-to-image" in combined
        or "flux" in combined
    )
    image_state = _metadata_image_input_state(offering.extra)
    text_only = "text-only" in combined or (
        offering.capability.strip().lower()
        in {"openai:chat-completions", "openai:responses"}
        and image_state is not True
    )
    return {
        "catalog_compatibility_verified": compatible,
        "catalog_selection_method": (
            "livepeer_modules.choose_image_understanding"
        ),
        "interaction_mode": offering.interaction_mode,
        "accepts_image_input": compatible,
        "image_generation": image_generation,
        "text_only": text_only,
        "selected_capability": offering.capability,
        "selected_offering": offering.offering,
    }


class LivepeerModulesProvider:
    """Cloudspe-backed Livepeer Modules provider adapter."""

    name = "livepeer-modules"

    def __init__(self, *, base_url: str, api_key: str, timeout_seconds: float = 20.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout_seconds = timeout_seconds

    @classmethod
    def from_env(cls) -> "LivepeerModulesProvider":
        base_url = os.getenv(OPEN_CLEARINGHOUSE_URL_ENV, DEFAULT_OPEN_CLEARINGHOUSE_URL)
        api_key = os.getenv(OPEN_CLEARINGHOUSE_API_KEY_ENV)
        if not api_key:
            raise ProviderConfigurationError(
                f"Livepeer Modules provider requires {OPEN_CLEARINGHOUSE_API_KEY_ENV}. "
                "Set it to use Cloudspe/Livepeer, or explicitly choose a self-hosted/local "
                "provider mode for development."
            )
        return cls(base_url=base_url, api_key=api_key)

    def _get_json(self, path: str, query: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            headers={"X-API-Key": self.api_key, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise ProviderDiscoveryError(
                f"Livepeer Modules API request failed: GET {path} returned "
                f"HTTP {exc.code}: {body[:500]}"
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise ProviderDiscoveryError(
                f"Livepeer Modules API request failed: GET {path}: {exc}"
            ) from exc

    def discover(self) -> CapabilityCatalog:
        return CapabilityCatalog(provider_name=self.name, raw=self._get_json("/v1/capabilities"))

    def route(self, offering: CapabilityOffering) -> Dict[str, Any]:
        return self._get_json(
            "/v1/routes",
            {"capability": offering.capability, "offering": offering.offering},
        )

    def require_route(self, offering: CapabilityOffering) -> Dict[str, Any]:
        route = self.route(offering)
        if not route.get("worker_url"):
            raise ProviderDiscoveryError(
                f"Livepeer Modules route for {offering.capability}/{offering.offering} "
                "did not include a worker_url."
            )
        return route

    def choose_audio_transcription(self, *, streaming: bool = False) -> CapabilityOffering:
        catalog = self.discover()
        if streaming:
            return catalog.find(
                capability="openai:audio-transcriptions",
                interaction_mode="ws-realtime@v0",
                task="transcription",
            )
        return catalog.find(
            capability="openai:audio-transcriptions",
            interaction_mode="http-multipart@v0",
            task="transcription",
        )

    def choose_image_understanding(
        self,
        *,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
    ) -> CapabilityOffering:
        """Select an image-understanding offering without choosing a model.

        ``capability`` and ``offering`` are user-directed constraints. With no
        constraints, catalog order remains authoritative; there is no model
        name preference or cross-task fallback.
        """

        matches = self.discover().image_understanding_offerings(
            capability=capability,
            offering=offering,
        )
        if not matches:
            requested = (
                f"capability={capability!r}, offering={offering!r}"
                if capability or offering
                else "no capability/offering override"
            )
            raise ProviderDiscoveryError(
                "No compatible Livepeer image-understanding offering was found "
                f"({requested}). The offering must accept an image and return "
                "understanding text; text-only chat/Qwen and image-generation/"
                "FLUX offerings are not substitutes."
            )
        return matches[0]

    def choose_screen_vision(
        self,
        *,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
    ) -> CapabilityOffering:
        """Compatibility name for the model-agnostic image boundary."""

        return self.choose_image_understanding(
            capability=capability,
            offering=offering,
        )

    def choose_chat_completion(
        self,
        *,
        offering: Optional[str] = None,
        streaming: bool = False,
    ) -> CapabilityOffering:
        """Discover a Qwen chat offering without pinning a catalog model id."""

        interaction_mode = "http-stream@v0" if streaming else "http-reqresp@v0"
        matches = [
            item
            for item in self.discover().offerings
            if item.capability == "openai:chat-completions"
            and item.interaction_mode == interaction_mode
            and (offering is None or item.offering == offering)
            and (
                "qwen" in item.offering.lower()
                or _contains_text(item.extra, "qwen")
            )
        ]
        if not matches:
            raise ProviderDiscoveryError(
                "No dynamically discovered Qwen chat offering matched "
                f"offering={offering!r}, interaction_mode={interaction_mode!r}"
            )
        return matches[0]

    def capability_registry(
        self,
        *,
        runners_path: Optional[Union[str, Path]] = None,
        environ: Optional[Dict[str, str]] = None,
    ) -> Any:
        """Return the shared searchable manifest with LOC and local bindings.

        The import is intentionally lazy so the standalone Roboflow plugin can
        still load in minimal environments that only need block manifests.
        """

        from livepeer_roboflow.capabilities import (
            DEFAULT_RUNNERS_TOML,
            build_capability_registry,
        )

        return build_capability_registry(
            loc_catalog=self.discover().raw,
            runners_path=runners_path or DEFAULT_RUNNERS_TOML,
            environ=environ,
            endpoint_configured=bool(self.api_key),
        )

    def transcription_block_params(self, offering: CapabilityOffering) -> Dict[str, Any]:
        return {
            "transcription_backend": "livepeer_remote_http",
            "livepeer_capability": offering.capability,
            "livepeer_offering": offering.offering,
        }

    def vision_block_params(self, offering: CapabilityOffering) -> Dict[str, Any]:
        if not is_image_understanding_offering(offering):
            raise ProviderDiscoveryError(
                "No compatible Livepeer image-understanding offering was selected"
            )
        return {
            "vision_backend": "livepeer_remote",
            "florence2_runner_url": "",
            "livepeer_capability": offering.capability,
            "livepeer_offering": offering.offering,
            "model_id": offering.offering,
        }


def require_livepeer_modules_provider() -> LivepeerModulesProvider:
    """Return the default Livepeer provider or fail with an actionable message."""
    return LivepeerModulesProvider.from_env()


def run_capability_adapter(
    *,
    task: str,
    operation: str,
    capability: str,
    offering: str,
    payload: Mapping[str, Any],
    legacy_handler: Any,
    capability_adapter: Any = None,
    provider: str = "endpoint",
) -> Dict[str, Any]:
    """Execute a task block through the shared adapter while preserving output.

    Existing block implementations remain compatibility endpoint handlers.  The
    task-named wrappers call this bridge, so their public Roboflow output is
    unchanged while direct SDK calls and blocks share provider normalization.
    ``capability_adapter`` is injectable for isolated block delegation tests and
    custom product embeddings.
    """

    from livepeer_roboflow.capabilities import (
        CapabilityManifestEntry,
        CapabilityRegistry,
        ChatRankingCapabilityAdapter,
        DetectionCapabilityAdapter,
        EndpointProvider,
        GatewaySDKProvider,
        HandlerEndpointTransport,
        SessionCapabilityAdapter,
        StreamTranscriptionCapabilityAdapter,
        TranscriptionCapabilityAdapter,
        VisionCapabilityAdapter,
    )

    entry = CapabilityManifestEntry(
        capability=capability,
        offering=offering,
        tasks=(task,),
        providers=(provider,),
        sources=("roboflow-block-compat",),
        configured=True,
        provider_availability={provider: True},
    )
    if capability_adapter is None:
        adapter_types = {
            "transcribe": TranscriptionCapabilityAdapter,
            "stream-transcribe": StreamTranscriptionCapabilityAdapter,
            "vision": VisionCapabilityAdapter,
            "detect": DetectionCapabilityAdapter,
            "chat": ChatRankingCapabilityAdapter,
            "session": SessionCapabilityAdapter,
        }
        adapter_type = adapter_types.get(task)
        if adapter_type is None:
            raise ValueError(f"unsupported shared capability task {task!r}")
        if provider == "endpoint":
            transport = HandlerEndpointTransport(
                {
                    operation: (
                        lambda *, invocation, entry: legacy_handler(
                            **dict(invocation.input)
                        )
                    )
                }
            )
            provider_impl = EndpointProvider(transport)
        elif provider == "gateway_sdk":
            provider_impl = GatewaySDKProvider.from_env()
        else:
            raise ValueError(f"unsupported capability provider {provider!r}")
        capability_adapter = adapter_type(
            registry=CapabilityRegistry((entry,)),
            providers={provider: provider_impl},
        )
    if hasattr(capability_adapter, "call"):
        result = capability_adapter.call(
            dict(payload),
            provider=provider,
            capability=capability,
            offering=offering,
        )
    elif callable(capability_adapter):
        result = capability_adapter(
            dict(payload),
            provider=provider,
            capability=capability,
            offering=offering,
        )
    else:
        raise TypeError("capability_adapter must expose call(...) or be callable")
    if not isinstance(result, Mapping):
        raise RuntimeError("shared capability adapter returned a non-mapping result")
    if result.get("status") == "failed":
        data = result.get("data")
        message = data.get("error") if isinstance(data, Mapping) else "capability failed"
        raise RuntimeError(str(message))
    data = result.get("data")
    if not isinstance(data, Mapping):
        raise RuntimeError("shared capability adapter result is missing data")
    return dict(data)


__all__ = [
    "CapabilityCatalog",
    "CapabilityOffering",
    "LivepeerModulesProvider",
    "ProviderConfigurationError",
    "ProviderDiscoveryError",
    "image_understanding_selection_metadata",
    "is_image_understanding_offering",
    "require_livepeer_modules_provider",
    "run_capability_adapter",
]
