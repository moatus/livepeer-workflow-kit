"""Searchable capability manifest assembled from endpoint and local discovery.

The registry is deliberately provider-neutral.  Cloudspe/LOC capability
responses and local ``runners.toml`` bindings are normalized into the same
records, preserving provider-specific metadata under ``metadata`` instead of
discarding offerings the product does not yet have a convenience helper for.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, Mapping, Optional, Sequence, Tuple, Union

try:  # pragma: no cover - exercised when dependency packaging is broken
    import jsonschema
except ModuleNotFoundError:  # pragma: no cover
    jsonschema = None  # type: ignore[assignment]

from ..resources import asset_path
from .discovery import DEFAULT_RUNNERS_TOML, CapabilityBroker
from .gateway_call import GatewayCallProtocolError, validate_gateway_request_path
from .text_completion import (
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_RESPONSE_PROFILE,
    TEXT_COMPLETION_TASK,
    text_completion_discovery_view,
)

CAPABILITY_MANIFEST_SCHEMA_VERSION = "livepeer.capability_manifest.v1"
INTERFACE_PROFILE_SCHEMA_VERSION = "livepeer.interface_profile.v1"
GATEWAY_CONNECTION_TYPES = (
    "buffered_http",
    "multipart_http",
    "http_stream",
    "persistent_websocket",
    "trickle_session",
    "live_media_session",
    "byoc_request",
    "async_job",
)
CAPABILITY_MERGE_POLICY = {
    "identity": [
        "gateway_sdk.application/offering for local interface profiles, local Gateway metadata, installed block metadata, and advertised feed rows",
        "capability/offering/api_profile_id otherwise",
    ],
    "sets": [
        "tasks",
        "features",
        "transports",
        "providers",
        "sources",
    ],
    "scalar_precedence": "first_non_empty",
    "configured": "logical_or",
    "metadata_conflicts": "later_source_wins",
    "conflict_audit": "field_path_sources_policy_redacted_values",
    "source_order": [
        "foundation",
        "orchestrator_discovery",
        "loc",
        "runners.toml",
        "local_manifest",
        "roboflow_blocks",
    ],
}

_SECRET_FIELD_NAMES = {
    "authorization",
    "credential",
    "credentials",
    "password",
    "payment_envelope",
    "secret",
    "secrets",
    "private_key",
    "api_key",
    "access_token",
    "refresh_token",
    "session_token",
    "bearer_token",
    "gateway_token",
    "composite_token",
    "livepeer_gateway_token",
    "signer_header",
    "signer_headers",
    "signer_headers_json",
    "discovery_header",
    "discovery_headers",
    "discovery_headers_json",
    "payment_header",
    "payment_headers",
}
_RUNNER_APP_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}")
_SOURCE_PRIORITY = {
    source: index
    for index, source in enumerate(CAPABILITY_MERGE_POLICY["source_order"])
}
FOUNDATION_FEED_SOURCE = "foundation"
ORCHESTRATOR_DISCOVERY_SOURCE = "orchestrator_discovery"
LOCAL_MANIFEST_SOURCE = "local_manifest"


def _unique(values: Iterable[str]) -> Tuple[str, ...]:
    seen: set[str] = set()
    result = []
    for raw in values:
        value = str(raw or "").strip()
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return tuple(result)


def _search_token(value: str) -> str:
    return str(value or "").strip().lower().replace("_", "-").replace(".", "-")


def _collect_strings(value: Any) -> Tuple[str, ...]:
    strings: list[str] = []
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple, set)):
            stack.extend(current)
        elif isinstance(current, str):
            strings.append(current)
    return _unique(strings)


def _present_string(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _first_present_mapping_value(
    mapping: Mapping[str, Any],
    keys: Sequence[str],
) -> str:
    for key in keys:
        if key not in mapping:
            continue
        value = _present_string(mapping.get(key))
        if value:
            return value
    return ""


def _transport_for_mode(mode: str) -> str:
    normalized = str(mode or "").lower()
    if normalized in {"single-shot", "single_shot", "persistent"}:
        return ""
    if normalized.startswith("ws-") or "websocket" in normalized:
        return "websocket"
    if "multipart" in normalized:
        return "http-multipart"
    if "sse" in normalized:
        return "sse"
    if "trickle" in normalized:
        return "trickle"
    if normalized.startswith("http"):
        return "http-json"
    return normalized


def _derive_tasks(
    *,
    capability: str,
    offering: str,
    interaction_mode: str,
    extra: Mapping[str, Any],
    declared_task: str = "",
) -> Tuple[str, ...]:
    """Derive broad product task tags without filtering unknown offerings."""

    haystack = " ".join(
        (
            capability,
            offering,
            interaction_mode,
            declared_task,
            " ".join(_collect_strings(extra)),
        )
    ).lower()
    tasks: list[str] = []
    if declared_task:
        tasks.append(declared_task)
    if "audio-transcription" in haystack or "transcrib" in haystack or "whisper" in haystack:
        tasks.extend(("transcribe", "transcription"))
        if "ws-" in interaction_mode.lower() or "stream" in haystack or "realtime" in haystack:
            tasks.append("stream-transcribe")
    image_generation = (
        "image-generation" in haystack
        or "images-generation" in haystack
        or "text-to-image" in haystack
        or "flux" in haystack
    )
    image_understanding = (
        "vision" in haystack
        or "florence" in haystack
        or "screen-understanding" in haystack
        or "image-understanding" in haystack
        or "image-analysis" in haystack
        or "image-to-text" in haystack
        or (
            ("image" in haystack or "multimodal" in haystack)
            and any(
                marker in haystack
                for marker in ("analyze", "caption", "ocr", "understanding")
            )
        )
    )
    if image_understanding and not image_generation:
        tasks.extend(("vision", "analyze-image"))
    if "detect" in haystack or "object" in haystack or "rf-detr" in haystack:
        tasks.append("detect")
    if "session" in haystack or "live-runner" in haystack:
        tasks.append("session")
    if "text-to-speech" in haystack or "tts" in haystack or "kokoro" in haystack:
        tasks.append("text-to-speech")
    if image_generation:
        tasks.append("generate-image")
    if "chat-completion" in haystack:
        tasks.extend(("chat", TEXT_COMPLETION_TASK))
    if "embedding" in haystack:
        tasks.append("embed")
    if "transcode" in haystack:
        tasks.append("transcode")
    return _unique(tasks)


def _runner_app_from_loc(
    *,
    extra: Mapping[str, Any],
    offering: Mapping[str, Any],
) -> tuple[str, str]:
    candidates = (
        ("extra.runner_app", extra.get("runner_app")),
        ("extra.app", extra.get("app")),
        ("offering.runner_app", offering.get("runner_app")),
        ("extra.provider", extra.get("provider")),
    )
    for source, raw in candidates:
        value = str(raw or "").strip()
        if value and _RUNNER_APP_PATTERN.fullmatch(value):
            return value, source
    return "", ""


@dataclass(frozen=True)
class CapabilityManifestEntry:
    """One normalized capability/offering record in the shared manifest."""

    capability: str
    offering: str
    tasks: Tuple[str, ...] = ()
    features: Tuple[str, ...] = ()
    transports: Tuple[str, ...] = ()
    providers: Tuple[str, ...] = ()
    sources: Tuple[str, ...] = ()
    endpoint: str = ""
    runner_app: str = ""
    work_unit: str = ""
    price_per_work_unit_wei: str = ""
    version: str = ""
    configured: bool = True
    provider_availability: Mapping[str, bool] = field(default_factory=dict)
    api_profile_id: str = ""
    session_type: str = ""
    access_paths: Tuple[Mapping[str, Any], ...] = ()
    availability: Mapping[str, Any] = field(default_factory=dict)
    guide: Mapping[str, Any] = field(default_factory=dict)
    provenance: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)
    conflicts: Tuple[Mapping[str, Any], ...] = ()

    @property
    def id(self) -> str:
        return f"{self.capability}/{self.offering}"

    def to_dict(
        self, *, observation_now_utc: Any = None
    ) -> Dict[str, Any]:
        result = {
            "capability": self.capability,
            "offering": self.offering,
            "tasks": list(self.tasks),
            "features": list(self.features),
            "transports": list(self.transports),
            "providers": list(self.providers),
            "sources": list(self.sources),
            "endpoint": self.endpoint,
            "runner_app": self.runner_app,
            "work_unit": self.work_unit,
            "price_per_work_unit_wei": self.price_per_work_unit_wei,
            "version": self.version,
            "configured": self.configured,
            "provider_availability": dict(self.provider_availability),
            "api_profile_id": self.api_profile_id,
            "session_type": self.session_type,
            "access_paths": _redact_secrets(
                [dict(item) for item in self.access_paths]
            ),
            "availability": dict(self.availability),
            "guide": dict(self.guide),
            "provenance": _redact_secrets(self.provenance),
            "metadata": _redact_secrets(self.metadata),
            "conflicts": [dict(conflict) for conflict in self.conflicts],
        }
        result.update(
            text_completion_discovery_view(self, now_utc=observation_now_utc)
        )
        return result


class CapabilityRegistry:
    """Merged, deterministic, searchable capability manifest."""

    def __init__(
        self,
        entries: Iterable[CapabilityManifestEntry] = (),
        *,
        discovery: Optional[Mapping[str, Any]] = None,
    ) -> None:
        indexed_entries = list(enumerate(entries))
        indexed_entries.sort(
            key=lambda item: (
                min(
                    (
                        _SOURCE_PRIORITY.get(source, len(_SOURCE_PRIORITY))
                        for source in item[1].sources
                    ),
                    default=len(_SOURCE_PRIORITY),
                ),
                item[0],
            )
        )
        merged: Dict[tuple[str, str, str], CapabilityManifestEntry] = {}
        order: list[tuple[str, str, str]] = []
        for _, entry in indexed_entries:
            key = _registry_identity_key(entry)
            if key not in merged:
                merged[key] = entry
                order.append(key)
            else:
                merged[key] = self._merge_entry(merged[key], entry)
        self._entries = tuple(merged[key] for key in order)
        self._discovery = dict(discovery or {})

    @staticmethod
    def _merge_entry(
        left: CapabilityManifestEntry,
        right: CapabilityManifestEntry,
    ) -> CapabilityManifestEntry:
        conflicts: list[Mapping[str, Any]] = [*left.conflicts, *right.conflicts]
        prefer_left_metadata_paths = (
            frozenset({"metadata.price", "metadata.price_info"})
            if ORCHESTRATOR_DISCOVERY_SOURCE in left.sources
            and ORCHESTRATOR_DISCOVERY_SOURCE in right.sources
            else frozenset()
        )
        metadata = _merge_metadata(
            left.metadata,
            right.metadata,
            path="metadata",
            left_sources=left.sources,
            right_sources=right.sources,
            conflicts=conflicts,
            prefer_left_paths=prefer_left_metadata_paths,
        )
        provider_availability = dict(left.provider_availability)
        for provider, available in right.provider_availability.items():
            provider_availability[provider] = (
                provider_availability.get(provider, False) or bool(available)
            )
        scalar_fields = (
            "endpoint",
            "runner_app",
            "work_unit",
            "price_per_work_unit_wei",
            "version",
            "api_profile_id",
            "session_type",
        )
        for name in scalar_fields:
            left_value = getattr(left, name)
            right_value = getattr(right, name)
            if left_value and right_value and left_value != right_value:
                conflicts.append(
                    _conflict_record(
                        path=name,
                        left_value=left_value,
                        right_value=right_value,
                        left_sources=left.sources,
                        right_sources=right.sources,
                        policy="first_non_empty",
                        chosen_sources=left.sources,
                    )
                )
        return replace(
            left,
            tasks=_unique((*left.tasks, *right.tasks)),
            features=_unique((*left.features, *right.features)),
            transports=_unique((*left.transports, *right.transports)),
            providers=_unique((*left.providers, *right.providers)),
            sources=_unique((*left.sources, *right.sources)),
            endpoint=left.endpoint or right.endpoint,
            runner_app=left.runner_app or right.runner_app,
            work_unit=left.work_unit or right.work_unit,
            price_per_work_unit_wei=(
                left.price_per_work_unit_wei or right.price_per_work_unit_wei
            ),
            version=left.version or right.version,
            api_profile_id=left.api_profile_id or right.api_profile_id,
            session_type=left.session_type or right.session_type,
            access_paths=tuple((*left.access_paths, *right.access_paths)),
            availability=left.availability or right.availability,
            guide=left.guide or right.guide,
            provenance=_merge_metadata(
                left.provenance,
                right.provenance,
                path="provenance",
                left_sources=left.sources,
                right_sources=right.sources,
                conflicts=conflicts,
            ),
            configured=left.configured or right.configured,
            provider_availability=provider_availability,
            metadata=metadata,
            conflicts=tuple(conflicts),
        )

    @property
    def entries(self) -> Tuple[CapabilityManifestEntry, ...]:
        return self._entries

    @property
    def discovery(self) -> Mapping[str, Any]:
        return dict(self._discovery)

    def to_manifest(self) -> Dict[str, Any]:
        source_counts: Dict[str, int] = {}
        for entry in self._entries:
            for source in entry.sources:
                source_counts[source] = source_counts.get(source, 0) + 1
        return {
            "schema_version": CAPABILITY_MANIFEST_SCHEMA_VERSION,
            "merge_policy": dict(CAPABILITY_MERGE_POLICY),
            "source_counts": source_counts,
            "discovery": _redact_secrets(self._discovery),
            "items": [entry.to_dict() for entry in self._entries],
        }

    def search(
        self,
        *,
        task: Optional[str] = None,
        feature: Optional[str] = None,
        transport: Optional[str] = None,
        provider: Optional[str] = None,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
        configured_only: bool = False,
    ) -> list[CapabilityManifestEntry]:
        def contains(values: Sequence[str], wanted: Optional[str]) -> bool:
            if not wanted:
                return True
            needle = _search_token(wanted)
            return any(
                needle == _search_token(value) or needle in _search_token(value)
                for value in values
            )

        matches = []
        for entry in self._entries:
            if configured_only:
                if provider:
                    if not entry.provider_availability.get(provider, False):
                        continue
                elif not entry.configured:
                    continue
            if capability and entry.capability != capability:
                continue
            if offering and entry.offering != offering:
                continue
            if not contains(entry.tasks, task):
                continue
            if not contains((*entry.features, *entry.tasks), feature):
                continue
            if not contains(entry.transports, transport):
                continue
            if not contains(entry.providers, provider):
                continue
            matches.append(entry)
        return matches

    def require(
        self,
        *,
        task: Optional[str] = None,
        provider: Optional[str] = None,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
        transport: Optional[str] = None,
    ) -> CapabilityManifestEntry:
        matches = self.search(
            task=task,
            provider=provider,
            capability=capability,
            offering=offering,
            transport=transport,
            configured_only=True,
        )
        if not matches:
            requested = {
                "task": task,
                "provider": provider,
                "capability": capability,
                "offering": offering,
                "transport": transport,
            }
            raise LookupError(f"no configured capability matches {requested}")
        return matches[0]

    @classmethod
    def from_loc(
        cls,
        raw: Mapping[str, Any],
        *,
        endpoint_configured: bool = False,
        gateway_configured: bool = False,
    ) -> "CapabilityRegistry":
        entries: list[CapabilityManifestEntry] = []
        items = raw.get("items", [])
        if not isinstance(items, list):
            items = []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            capability = str(item.get("name") or item.get("capability") or "")
            offerings = item.get("offerings", [])
            if not capability or not isinstance(offerings, list):
                continue
            for offering_raw in offerings:
                if not isinstance(offering_raw, Mapping):
                    continue
                offering = str(offering_raw.get("id") or offering_raw.get("offering") or "")
                if not offering:
                    continue
                extra = offering_raw.get("extra")
                extra = dict(extra) if isinstance(extra, Mapping) else {}
                interaction_mode = str(
                    extra.get("interaction_mode")
                    or offering_raw.get("interaction_mode")
                    or ""
                )
                tasks = _derive_tasks(
                    capability=capability,
                    offering=offering,
                    interaction_mode=interaction_mode,
                    extra=extra,
                )
                features = _unique(
                    (
                        capability,
                        offering,
                        interaction_mode,
                        *_collect_strings(extra),
                    )
                )
                runner_app, runner_app_source = _runner_app_from_loc(
                    extra=extra,
                    offering=offering_raw,
                )
                entries.append(
                    CapabilityManifestEntry(
                        capability=capability,
                        offering=offering,
                        tasks=tasks,
                        features=features,
                        transports=_unique((_transport_for_mode(interaction_mode),)),
                        providers=(
                            ("endpoint", "gateway_sdk")
                            if runner_app
                            else ("endpoint",)
                        ),
                        sources=("loc",),
                        runner_app=runner_app,
                        work_unit=str(
                            offering_raw.get("work_unit")
                            or item.get("work_unit")
                            or ""
                        ),
                        price_per_work_unit_wei=_present_string(
                            offering_raw.get("price_per_work_unit_wei")
                        ),
                        configured=bool(
                            endpoint_configured
                            or (runner_app and gateway_configured)
                        ),
                        provider_availability={
                            "endpoint": bool(endpoint_configured),
                            **(
                                {"gateway_sdk": bool(gateway_configured)}
                                if runner_app
                                else {}
                            ),
                        },
                        metadata={
                            "interaction_mode": interaction_mode,
                            "auth": {"type": "x-api-key"},
                            "runner_app_source": runner_app_source,
                            "extra": extra,
                        },
                    )
                )
        return cls(entries)

    @classmethod
    def from_broker(cls, broker: CapabilityBroker) -> "CapabilityRegistry":
        entries: list[CapabilityManifestEntry] = []
        for task in broker.tasks():
            binding = broker.resolve(task)
            raw = broker.capabilities.get(task)
            raw = dict(raw) if isinstance(raw, Mapping) else {}
            capability = str(binding.capability or task)
            offering = str(binding.offering or raw.get("model") or task)
            extra = {
                key: value
                for key, value in raw.items()
                if key
                not in {
                    "url",
                    "health_url",
                    "readiness_url",
                    "ws_path",
                    "analyze_path",
                }
            }
            tasks = _derive_tasks(
                capability=capability,
                offering=offering,
                interaction_mode=binding.transport,
                extra=extra,
                declared_task=task,
            )
            entries.append(
                CapabilityManifestEntry(
                    capability=capability,
                    offering=offering,
                    tasks=tasks,
                    features=_unique((task, capability, offering, *_collect_strings(extra))),
                    transports=_unique((binding.transport,)),
                    providers=(),
                    sources=("runners.toml",),
                    endpoint=binding.url,
                    runner_app=str(raw.get("runner_app") or raw.get("app") or ""),
                    work_unit=str(raw.get("work_unit") or ""),
                    price_per_work_unit_wei=str(
                        raw.get("price_per_work_unit_wei") or ""
                    ),
                    version=binding.version,
                    configured=binding.configured,
                    provider_availability={},
                    metadata={
                        "task": task,
                        "binding_kind": "legacy_local_runner",
                        "public_provider": False,
                        "health_url": binding.health_url,
                        "readiness_url": binding.readiness_url,
                        "ws_path": binding.ws_path,
                        "analyze_path": binding.analyze_path,
                        "optional": binding.optional,
                    },
                )
            )
        return cls(entries)

    @classmethod
    def from_local_manifests(
        cls,
        root: Any,
        *,
        environ: Optional[Mapping[str, str]] = None,
        gateway_configured: Optional[bool] = None,
    ) -> "CapabilityRegistry":
        """Load packaged, reviewed capability metadata without secret values."""

        env = os.environ if environ is None else environ
        entries: list[CapabilityManifestEntry] = []
        manifest_root = (
            Path(root) if isinstance(root, (str, os.PathLike)) else root
        )
        if not manifest_root.is_dir():
            return cls()
        manifest_paths = sorted(
            (
                path
                for path in manifest_root.iterdir()
                if str(getattr(path, "name", "")).endswith(".json")
                and path.is_file()
            ),
            key=lambda path: str(path.name),
        )
        for path in manifest_paths:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"invalid local capability manifest {path}") from exc
            if not isinstance(raw, Mapping):
                raise ValueError(f"local capability manifest {path} must be an object")
            schema_version = str(
                raw.get("schema_version") or raw.get("schemaVersion") or ""
            )
            if schema_version == INTERFACE_PROFILE_SCHEMA_VERSION:
                _validate_interface_profile_document(raw, path=path)
                entries.append(
                    _interface_profile_entry(
                        raw,
                        path=path,
                        endpoint_configured=bool(
                            env.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
                        ),
                        gateway_configured=bool(gateway_configured),
                    )
                )
                continue
            if schema_version != "livepeer.capability_metadata.v1":
                raise ValueError(
                    f"local capability manifest {path} has unsupported schema_version"
                )
            task = str(raw.get("task") or "").strip()
            profile = str(raw.get("api_profile_id") or "").strip()
            if not task or not profile:
                raise ValueError(
                    f"local capability manifest {path} requires task and api_profile_id"
                )
            capability = str(raw.get("capability_id") or task).strip()
            offering = str(raw.get("offering_id") or task).strip()
            readiness = raw.get("readiness")
            readiness = readiness if isinstance(readiness, Mapping) else {}
            auth = raw.get("auth")
            auth = auth if isinstance(auth, Mapping) else {}
            endpoint = raw.get("endpoint")
            endpoint = endpoint if isinstance(endpoint, Mapping) else {}
            provider = str(readiness.get("mode") or "").strip()
            providers = (provider,) if provider in {"endpoint", "gateway_sdk"} else ()
            credential_env = str(auth.get("credential_env") or "").strip()
            provider_ready = bool(credential_env and env.get(credential_env))
            if provider == "gateway_sdk":
                if gateway_configured is None:
                    from .gateway_sdk import gateway_sdk_configured as configured

                    provider_ready = configured(env)
                else:
                    provider_ready = bool(gateway_configured)
            dry_run_ready = readiness.get("dry_run_without_credentials") is True
            provider_availability = (
                {provider: provider_ready} if providers else {}
            )
            access_paths: tuple[Mapping[str, Any], ...] = ()
            endpoint_url = ""
            if provider == "endpoint":
                endpoint_url = str(endpoint.get("default_base_url") or "").strip()
                access_paths = (
                    {
                        "type": "endpoint",
                        "authentication": str(auth.get("type") or "none"),
                        "paymentHandling": "external_service",
                        "configuration": {
                            "base_url": endpoint_url,
                            "base_url_env": str(
                                endpoint.get("base_url_env") or ""
                            ),
                            "required_envs": (
                                [credential_env] if credential_env else []
                            ),
                        },
                    },
                )
            elif provider == "gateway_sdk":
                access_paths = (
                    {
                        "type": "gateway_sdk",
                        "authentication": "sdk_composite_or_decomposed",
                        "paymentHandling": "livepeer_gateway_sdk",
                        "configuration": {
                            "required_envs": [
                                "LIVEPEER_GATEWAY_TOKEN",
                                "LIVEPEER_GATEWAY_SIGNER_URL",
                                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
                            ]
                        },
                    },
                )
            gateway_metadata = raw.get("gateway_sdk")
            gateway_metadata = (
                dict(gateway_metadata)
                if isinstance(gateway_metadata, Mapping)
                else {}
            )
            entries.append(
                CapabilityManifestEntry(
                    capability=capability,
                    offering=offering,
                    tasks=(task,),
                    features=_unique(raw.get("features") or ()),
                    transports=_unique(raw.get("transports") or ()),
                    providers=providers,
                    sources=(LOCAL_MANIFEST_SOURCE,),
                    endpoint=endpoint_url,
                    runner_app=str(gateway_metadata.get("application") or ""),
                    work_unit=str(
                        gateway_metadata.get("expected_price_unit")
                        or gateway_metadata.get("price_unit")
                        or ""
                    ),
                    version=str(raw.get("version") or ""),
                    configured=dry_run_ready or provider_ready or not providers,
                    provider_availability=provider_availability,
                    api_profile_id=profile,
                    access_paths=access_paths,
                    provenance={
                        "manifest": path.name,
                        "sources": list(raw.get("sources") or ()),
                        "curation": dict(raw.get("provenance") or {}),
                    },
                    metadata={
                        "title": str(raw.get("title") or ""),
                        "description": str(raw.get("description") or ""),
                        "block_type": str(raw.get("block_type") or ""),
                        "provider_neutral": raw.get("provider_neutral"),
                        "dry_run_without_credentials": dry_run_ready,
                        "endpoint_authority": str(
                            readiness.get("endpoint_authority") or ""
                        ),
                        "required_envs": (
                            [credential_env] if credential_env else []
                        ),
                        "approval_policy": dict(raw.get("approval_policy") or {}),
                        "authentication_type": str(auth.get("type") or ""),
                        **(
                            {"gateway_sdk": gateway_metadata}
                            if gateway_metadata
                            else {}
                        ),
                    },
                )
            )
        return cls(entries)

    @classmethod
    def from_registered_blocks(cls) -> "CapabilityRegistry":
        """Normalize capability metadata declared by installed Roboflow blocks."""

        try:
            from roboflow_livepeer_blocks import load_blocks
        except ModuleNotFoundError:
            return cls()
        entries: list[CapabilityManifestEntry] = []
        for block in load_blocks():
            manifest = block.get_manifest()
            extra = dict(manifest.model_config.get("json_schema_extra") or {})
            capability_meta = extra.get("capability")
            if not isinstance(capability_meta, Mapping):
                continue
            task = str(capability_meta.get("task") or "").strip()
            profile = str(
                capability_meta.get("api_profile")
                or capability_meta.get("api_profile_id")
                or ""
            ).strip()
            if not task or not profile:
                continue
            type_schema = manifest.model_json_schema().get("properties", {}).get(
                "type", {}
            )
            literals = [
                str(value)
                for value in (
                    *type_schema.get("enum", ()),
                    *(
                        (type_schema["const"],)
                        if isinstance(type_schema.get("const"), str)
                        else ()
                    ),
                )
                if isinstance(value, str)
            ]
            block_type = next(
                (value for value in literals if "@v" in value),
                literals[0] if literals else block.__name__,
            )
            offering = str(capability_meta.get("offering") or task).strip()
            entries.append(
                CapabilityManifestEntry(
                    capability=task,
                    offering=offering,
                    tasks=(task,),
                    features=_unique(extra.get("search_keywords") or ()),
                    transports=_unique((capability_meta.get("transport"),)),
                    sources=("roboflow_blocks",),
                    runner_app=str(capability_meta.get("application") or ""),
                    version=str(extra.get("version") or ""),
                    configured=not bool(capability_meta.get("catalog_only")),
                    api_profile_id=profile,
                    metadata={
                        "block_type": block_type,
                        "block_class": block.__name__,
                        "name": str(extra.get("name") or ""),
                        "capability": dict(capability_meta),
                    },
                )
            )
        return cls(entries)

    @classmethod
    def from_foundation_discovery_feeds(
        cls,
        *,
        capabilities_payload: Mapping[str, Any],
        raw_payload: Sequence[Mapping[str, Any]] = (),
        orchestrator_documents: Sequence[Mapping[str, Any]] = (),
        environ: Optional[Mapping[str, str]] = None,
    ) -> "CapabilityRegistry":
        """Normalize deployed ``/v1/discovery/*`` feed shapes.

        The Foundation materialized discovery endpoints advertise availability,
        not executable kit bindings. They become discoverable catalog entries
        backed by the caller-selected provider only when the caller has that
        provider configured.
        """

        env = os.environ if environ is None else environ
        gateway_ready = _gateway_ready(env)
        entries: list[CapabilityManifestEntry] = []
        raw_index = _foundation_raw_index(raw_payload)
        feed_entries = capabilities_payload.get("entries")
        if not isinstance(feed_entries, list):
            feed_entries = []
        capabilities = capabilities_payload.get("capabilities")
        if not isinstance(capabilities, list):
            capabilities = []

        seen_capabilities: set[str] = set()
        capability_offering_ids: dict[str, Tuple[str, ...]] = {}
        for raw_entry in feed_entries:
            if not isinstance(raw_entry, Mapping):
                continue
            capability = str(raw_entry.get("capability") or "").strip()
            if not capability:
                continue
            seen_capabilities.add(capability)
            service_type = str(raw_entry.get("serviceType") or "").strip()
            offering_ids = _unique(raw_entry.get("offeringIds") or ())
            capability_offering_ids[capability] = _unique(
                (*capability_offering_ids.get(capability, ()), *offering_ids)
            )
            offerings = offering_ids or (capability,)
            for offering in offerings:
                entries.append(
                    _foundation_feed_entry(
                        capability=capability,
                        offering=offering,
                        original_offering_ids=offering_ids,
                        service_type=service_type,
                        raw_rows=raw_index.get(capability, ()),
                        gateway_ready=gateway_ready,
                    )
                )

        for capability in _unique(capabilities):
            if capability in seen_capabilities:
                continue
            entries.append(
                _foundation_feed_entry(
                    capability=capability,
                    offering=capability,
                    original_offering_ids=(),
                    service_type="",
                    raw_rows=raw_index.get(capability, ()),
                    gateway_ready=gateway_ready,
                )
            )

        entries.extend(
            _orchestrator_discovery_entries(
                orchestrator_documents,
                gateway_ready=gateway_ready,
                capability_offering_ids=capability_offering_ids,
            )
        )
        return cls(entries)


def _registry_identity_key(
    entry: CapabilityManifestEntry,
) -> tuple[str, str, str]:
    application = _entry_gateway_application(entry)
    if application and _merges_by_advertised_application(entry):
        return (f"gateway_sdk.application:{application}", entry.offering, "")
    return (entry.capability, entry.offering, entry.api_profile_id)


def _merges_by_advertised_application(entry: CapabilityManifestEntry) -> bool:
    sources = {str(source) for source in entry.sources}
    if LOCAL_MANIFEST_SOURCE in sources or "roboflow_blocks" in sources:
        return bool(_entry_gateway_application(entry))
    if not entry.api_profile_id and sources.intersection(
        {FOUNDATION_FEED_SOURCE, ORCHESTRATOR_DISCOVERY_SOURCE}
    ):
        return bool(_entry_gateway_application(entry))
    return False


def _entry_gateway_application(entry: CapabilityManifestEntry) -> str:
    if entry.runner_app:
        return entry.runner_app
    metadata = entry.metadata if isinstance(entry.metadata, Mapping) else {}
    gateway = metadata.get("gateway_sdk")
    if isinstance(gateway, Mapping):
        application = str(gateway.get("application") or "").strip()
        if application:
            return application
    capability = metadata.get("capability")
    if isinstance(capability, Mapping):
        application = str(capability.get("application") or "").strip()
        if application:
            return application
    profile = metadata.get("interface_profile")
    if isinstance(profile, Mapping):
        app = str(profile.get("app") or "").strip()
        if app:
            return app
    failure = metadata.get("research_failed")
    if isinstance(failure, Mapping):
        app = str(failure.get("app") or "").strip()
        if app:
            return app
    advertised = metadata.get("advertised_app")
    return str(advertised or "").strip()


@lru_cache(maxsize=1)
def _interface_profile_schema() -> Mapping[str, Any]:
    path = asset_path(
        "schemas/capabilities/interface_profile.v1.json",
        required=True,
    )
    return json.loads(path.read_text(encoding="utf-8"))


def _validate_interface_profile_document(
    raw: Mapping[str, Any],
    *,
    path: Path,
) -> None:
    if jsonschema is None:
        raise ValueError(
            "jsonschema is required to validate interface profile manifests"
        )
    try:
        schema = _interface_profile_schema()
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.Draft202012Validator(schema).validate(raw)
        if raw.get("recordType") == "profile":
            _check_embedded_json_schema(raw, path=path, field="request")
            _check_embedded_json_schema(raw, path=path, field="response")
    except jsonschema.SchemaError as exc:
        raise ValueError(
            "packaged interface profile schema failed meta-validation"
        ) from exc
    except jsonschema.ValidationError as exc:
        raise ValueError(
            f"interface profile {path} failed schema validation: {exc.message}"
        ) from exc


def _check_embedded_json_schema(
    raw: Mapping[str, Any],
    *,
    path: Path,
    field: str,
) -> None:
    body = raw.get(field)
    body = body if isinstance(body, Mapping) else {}
    schema = body.get("schema")
    if not isinstance(schema, Mapping):
        return
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as exc:
        raise ValueError(
            f"interface profile {path} {field}.schema failed JSON Schema meta-validation"
        ) from exc


def _interface_profile_entry(
    raw: Mapping[str, Any],
    *,
    path: Path,
    endpoint_configured: bool,
    gateway_configured: bool,
) -> CapabilityManifestEntry:
    record_type = str(raw.get("recordType") or "").strip()
    app = str(raw.get("app") or "").strip()
    mode = _profile_mode(raw.get("mode"))
    offering = str(raw.get("offeringId") or app).strip()
    if not app or not offering:
        raise ValueError(f"interface profile {path} requires app and offeringId")
    if record_type == "profile":
        return _profile_manifest_entry(
            raw,
            path=path,
            app=app,
            mode=mode,
            offering=offering,
            endpoint_configured=endpoint_configured,
            gateway_configured=gateway_configured,
        )
    if record_type == "research_failed":
        return _research_failed_manifest_entry(
            raw,
            path=path,
            app=app,
            mode=mode,
            offering=offering,
            gateway_configured=gateway_configured,
        )
    raise ValueError(f"interface profile {path} has unsupported recordType")


def _profile_manifest_entry(
    raw: Mapping[str, Any],
    *,
    path: Path,
    app: str,
    mode: str,
    offering: str,
    endpoint_configured: bool,
    gateway_configured: bool,
) -> CapabilityManifestEntry:
    api_profile_id = str(raw.get("apiProfileId") or "").strip()
    if not api_profile_id:
        raise ValueError(f"interface profile {path} requires apiProfileId")
    network_binding = raw.get("networkBinding")
    network_binding = (
        dict(network_binding) if isinstance(network_binding, Mapping) else {}
    )
    if network_binding.get("apiProfileId") != api_profile_id:
        raise ValueError(
            f"interface profile {path} networkBinding.apiProfileId mismatch"
        )
    capability = str(network_binding.get("capabilityId") or app).strip()
    request = _profile_body(raw.get("request"), path=path, field="request")
    response = _profile_body(raw.get("response"), path=path, field="response")
    work_unit = network_binding.get("workUnit")
    work_unit = dict(work_unit) if isinstance(work_unit, Mapping) else {}
    network_extra = network_binding.get("extra")
    network_extra = dict(network_extra) if isinstance(network_extra, Mapping) else {}
    declared_providers = network_extra.get("publicProviders")
    if declared_providers is None:
        providers = ("gateway_sdk",)
    elif isinstance(declared_providers, list):
        providers = _unique(declared_providers)
        invalid_providers = set(providers).difference({"endpoint", "gateway_sdk"})
        if not providers or invalid_providers:
            raise ValueError(
                f"interface profile {path} networkBinding.extra.publicProviders invalid"
            )
    else:
        raise ValueError(
            f"interface profile {path} networkBinding.extra.publicProviders must be a list"
        )
    provider_availability = {
        provider: (
            endpoint_configured if provider == "endpoint" else gateway_configured
        )
        for provider in providers
    }
    tasks = _unique(raw.get("tasks") or ())
    if not tasks:
        tasks = _derive_tasks(
            capability=capability,
            offering=offering,
            interaction_mode=mode,
            extra={"apiProfileId": api_profile_id, "app": app},
        )
    profile = {
        "record_type": "profile",
        "manifest": path.name,
        "app": app,
        "mode": mode,
        "apiProfileId": api_profile_id,
        "offeringId": offering,
        "request": request,
        "response": response,
        "workedExample": _mapping_or_empty(raw.get("workedExample")),
        "networkBinding": network_binding,
        "provenance": _list_of_mappings(raw.get("provenance")),
        "verification": _verification(raw.get("verification")),
        "sweep": _mapping_or_empty(raw.get("sweep")),
    }
    request_content_type = str(request.get("contentType") or "").strip()
    response_content_type = str(response.get("contentType") or "").strip()
    connection_type = resolve_gateway_connection_type(
        network_binding.get("connectionType"),
        mode=mode,
        request_content_type=request_content_type,
        response_content_type=response_content_type,
    )
    try:
        request_path = validate_gateway_request_path(request.get("path"))
    except GatewayCallProtocolError as exc:
        raise ValueError(
            f"interface profile {path} request.path invalid: {exc.summary}"
        ) from exc
    application_contract = _gateway_application_contract_for_profile(
        app=app,
        api_profile_id=api_profile_id,
        tasks=tasks,
        mode=mode,
        request_content_type=request_content_type,
        response_content_type=response_content_type,
        request_path=request_path,
        served_model=_profile_served_model(
            request=request,
            network_binding=network_binding,
        ),
    )
    endpoint_transport = _transport_for_mode(
        str(network_binding.get("interactionMode") or "")
    )
    profile_transports = _unique(
        (
            endpoint_transport if "endpoint" in providers else "",
            (
                _transport_for_profile(mode, request_content_type)
                if "gateway_sdk" in providers
                else ""
            ),
        )
    )
    return CapabilityManifestEntry(
        capability=capability,
        offering=offering,
        tasks=tasks,
        features=_unique(raw.get("features") or ()),
        transports=profile_transports,
        providers=providers,
        sources=(LOCAL_MANIFEST_SOURCE,),
        runner_app=app,
        work_unit=str(work_unit.get("name") or ""),
        price_per_work_unit_wei=str(network_binding.get("pricePerUnitWei") or ""),
        configured=any(provider_availability.values()),
        provider_availability=provider_availability,
        api_profile_id=api_profile_id,
        session_type=_session_type_for_mode(mode),
        metadata={
            "interface_profile": profile,
            "operation": {
                "contentType": request_content_type,
                "responseContentType": response_content_type,
                "connectionType": connection_type,
                **({"requestPath": request_path} if request_path else {}),
            },
            **(
                {
                    "gateway_sdk": {
                        "application": app,
                        "connection_type": connection_type,
                        "expected_execution_mode": _gateway_execution_mode(mode),
                        "expected_price_unit": str(work_unit.get("name") or ""),
                        "application_contract": application_contract,
                    }
                }
                if "gateway_sdk" in providers
                else {}
            ),
        },
    )


def _gateway_application_contract_for_profile(
    *,
    app: str,
    api_profile_id: str,
    tasks: Sequence[str],
    mode: str,
    request_content_type: str,
    response_content_type: str,
    request_path: str = "",
    served_model: str = "",
) -> Mapping[str, Any]:
    contract: Dict[str, Any] = {
        "request_media_type": request_content_type,
        "response_media_type": response_content_type,
        "request_profile": api_profile_id,
        "streaming": mode == "persistent",
    }
    if request_path:
        contract["request_path"] = request_path
    if (
        api_profile_id == TEXT_COMPLETION_REQUEST_PROFILE
        and TEXT_COMPLETION_TASK in set(tasks)
        and mode == "single-shot"
    ):
        contract.update(
            {
                "task": TEXT_COMPLETION_TASK,
                "application": app,
                "method": "POST",
                "path_binding": "discovery_runner_url",
                "response_profile": TEXT_COMPLETION_RESPONSE_PROFILE,
                "model_binding": "served_model" if served_model else "application",
                **({"served_model": served_model} if served_model else {}),
            }
        )
    return contract


def _profile_served_model(
    *,
    request: Mapping[str, Any],
    network_binding: Mapping[str, Any],
) -> str:
    constraints = network_binding.get("constraints")
    constraints = constraints if isinstance(constraints, Mapping) else {}
    explicit = _first_present_mapping_value(
        constraints,
        ("servedModel", "served_model", "openaiModel", "openai_model"),
    )
    if explicit:
        return explicit
    schema = request.get("schema")
    if not isinstance(schema, Mapping):
        return ""
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return ""
    model_property = properties.get("model")
    if not isinstance(model_property, Mapping):
        return ""
    default = _present_string(model_property.get("default"))
    const = _present_string(model_property.get("const"))
    return default or const


def _research_failed_manifest_entry(
    raw: Mapping[str, Any],
    *,
    path: Path,
    app: str,
    mode: str,
    offering: str,
    gateway_configured: bool,
) -> CapabilityManifestEntry:
    del gateway_configured
    attempts = _list_of_mappings(raw.get("attempts"))
    if not attempts:
        raise ValueError(f"research_failed profile {path} requires attempts")
    failure = {
        "record_type": "research_failed",
        "manifest": path.name,
        "app": app,
        "mode": mode,
        "offeringId": offering,
        "attempts": attempts,
        "provenance": _list_of_mappings(raw.get("provenance")),
        "verification": _verification(raw.get("verification")),
        "sweep": _mapping_or_empty(raw.get("sweep")),
    }
    return CapabilityManifestEntry(
        capability=app,
        offering=offering,
        tasks=(),
        features=(),
        transports=(),
        providers=(),
        sources=(LOCAL_MANIFEST_SOURCE,),
        runner_app=app,
        configured=False,
        provider_availability={},
        metadata={"research_failed": failure},
    )


def _profile_mode(value: Any) -> str:
    mode = str(value or "").strip().replace("_", "-")
    if mode not in {"single-shot", "persistent"}:
        raise ValueError("interface profile mode must be single-shot or persistent")
    return mode


def _profile_body(value: Any, *, path: Path, field: str) -> Mapping[str, Any]:
    body = dict(value) if isinstance(value, Mapping) else {}
    if not str(body.get("contentType") or "").strip():
        raise ValueError(f"interface profile {path} {field}.contentType is required")
    schema = body.get("schema")
    if not isinstance(schema, Mapping):
        raise ValueError(f"interface profile {path} {field}.schema is required")
    return body


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _list_of_mappings(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _verification(value: Any) -> Mapping[str, Any]:
    verification = dict(value) if isinstance(value, Mapping) else {}
    status = str(verification.get("status") or "").strip()
    if status == "verified":
        verified = str(verification.get("verified") or "").strip()
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", verified):
            raise ValueError("verified interface profiles require an ISO date")
        return {"status": "verified", "verified": verified}
    return {"status": "unverified"}


def _session_type_for_mode(mode: str) -> str:
    return "request_response" if mode == "single-shot" else "streaming"


def _gateway_execution_mode(mode: str) -> str:
    return "single_shot" if mode == "single-shot" else "persistent"


def _transport_for_profile(mode: str, content_type: str) -> str:
    if mode == "persistent":
        return "websocket"
    if "json" in content_type.lower():
        return "gateway-sdk-json"
    return "single-shot"


def resolve_gateway_connection_type(
    value: Any,
    *,
    mode: str,
    request_content_type: str,
    response_content_type: str = "",
) -> str:
    """Resolve an explicit profile connection or conservatively infer legacy data."""

    explicit = str(value or "").strip()
    if explicit:
        if explicit not in GATEWAY_CONNECTION_TYPES:
            raise ValueError(
                "interface profile networkBinding.connectionType is unsupported"
            )
        return explicit
    request_media_type = str(request_content_type or "").strip().lower()
    response_media_type = str(response_content_type or "").strip().lower()
    if "multipart/form-data" in request_media_type:
        return "multipart_http"
    if mode == "persistent":
        return "persistent_websocket"
    if any(token in response_media_type for token in ("event-stream", "ndjson", "jsonl")):
        return "http_stream"
    return "buffered_http"


def gateway_connection_type_for_entry(entry: CapabilityManifestEntry) -> str:
    """Return the normalized SDK connection selected by a manifest entry."""

    gateway = entry.metadata.get("gateway_sdk")
    if isinstance(gateway, Mapping):
        value = str(gateway.get("connection_type") or "").strip()
        if value in GATEWAY_CONNECTION_TYPES:
            return value
    profile = entry.metadata.get("interface_profile")
    profile = profile if isinstance(profile, Mapping) else {}
    request = profile.get("request")
    response = profile.get("response")
    network = profile.get("networkBinding")
    request = request if isinstance(request, Mapping) else {}
    response = response if isinstance(response, Mapping) else {}
    network = network if isinstance(network, Mapping) else {}
    return resolve_gateway_connection_type(
        network.get("connectionType"),
        mode=str(profile.get("mode") or "single-shot"),
        request_content_type=str(request.get("contentType") or "application/json"),
        response_content_type=str(response.get("contentType") or ""),
    )


def build_capability_registry(
    *,
    loc_catalog: Optional[Mapping[str, Any]] = None,
    runners_path: Union[str, Path, None] = None,
    environ: Optional[Dict[str, str]] = None,
    endpoint_configured: Optional[bool] = None,
    gateway_configured: Optional[bool] = None,
    capability_manifests_path: Optional[Union[str, Path]] = None,
    include_block_metadata: bool = True,
) -> CapabilityRegistry:
    """Merge network discovery, optional local bindings, manifests, and block metadata."""

    env = dict(os.environ if environ is None else environ)
    if endpoint_configured is None:
        endpoint_configured = bool(
            env.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
        )
    if gateway_configured is None:
        from .gateway_sdk import gateway_sdk_configured

        gateway_configured = gateway_sdk_configured(env)
    entries: list[CapabilityManifestEntry] = []
    if loc_catalog is not None:
        entries.extend(
            CapabilityRegistry.from_loc(
                loc_catalog,
                endpoint_configured=endpoint_configured,
                gateway_configured=gateway_configured,
            ).entries
        )
    if runners_path is not None:
        broker = CapabilityBroker.from_toml(runners_path, environ=env)
        entries.extend(CapabilityRegistry.from_broker(broker).entries)
    manifests_root = (
        Path(capability_manifests_path)
        if capability_manifests_path is not None
        else asset_path("capability-manifests")
    )
    from ..extensions import load_installed_livepeer_capabilities

    installed = load_installed_livepeer_capabilities(environ=env)
    for manifest_root in (manifests_root, *installed.manifest_roots):
        entries.extend(
            CapabilityRegistry.from_local_manifests(
                manifest_root,
                environ=env,
                gateway_configured=gateway_configured,
            ).entries
        )
    if include_block_metadata:
        entries.extend(CapabilityRegistry.from_registered_blocks().entries)
    return CapabilityRegistry(entries)


def _gateway_ready(env: Mapping[str, str]) -> bool:
    from .gateway_sdk import gateway_sdk_configured

    return gateway_sdk_configured(env)


def _foundation_raw_index(
    raw_payload: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[Mapping[str, Any], ...]]:
    index: dict[str, list[Mapping[str, Any]]] = {}
    for row in raw_payload:
        if not isinstance(row, Mapping):
            continue
        capabilities = row.get("capabilities")
        if not isinstance(capabilities, list):
            continue
        public_row = {
            "address": str(row.get("address") or "").strip(),
            "score": row.get("score"),
        }
        for capability in _unique(capabilities):
            index.setdefault(capability, []).append(public_row)
    return {key: tuple(value) for key, value in index.items()}


def _foundation_feed_entry(
    *,
    capability: str,
    offering: str,
    original_offering_ids: Sequence[str],
    service_type: str,
    raw_rows: Sequence[Mapping[str, Any]],
    gateway_ready: bool,
) -> CapabilityManifestEntry:
    raw_addresses = _unique(row.get("address") for row in raw_rows)
    features = _unique(
        (
            capability,
            offering,
            service_type,
            *_collect_strings(raw_rows),
        )
    )
    return CapabilityManifestEntry(
        capability=capability,
        offering=offering,
        tasks=_derive_tasks(
            capability=capability,
            offering=offering,
            interaction_mode="",
            extra={"service_type": service_type},
        ),
        features=features,
        providers=("gateway_sdk",),
        sources=(FOUNDATION_FEED_SOURCE,),
        runner_app=capability,
        configured=gateway_ready,
        provider_availability={"gateway_sdk": gateway_ready},
        availability={
            "status": "advertised" if raw_rows else "unknown",
            "source": "foundation_discovery_raw"
            if raw_rows
            else "foundation_discovery_capabilities",
            "route_count": len(raw_addresses),
        },
        metadata={
            "service_type": service_type,
            "advertised_app": capability,
            "offering_ids": list(_unique(original_offering_ids)),
            "selected_offering_id": offering,
            "raw_route_count": len(raw_addresses),
            "raw_addresses": list(raw_addresses),
            "coverage_hint": "advertised_only",
        },
    )


def _orchestrator_discovery_entries(
    documents: Sequence[Mapping[str, Any]],
    *,
    gateway_ready: bool,
    capability_offering_ids: Optional[Mapping[str, Sequence[str]]] = None,
) -> list[CapabilityManifestEntry]:
    entries: list[CapabilityManifestEntry] = []
    offering_index = {
        str(capability): _unique(offerings)
        for capability, offerings in (capability_offering_ids or {}).items()
    }
    for document in documents:
        for address, runner in _iter_orchestrator_runners(document):
            app = str(runner.get("app") or "").strip()
            url = str(runner.get("url") or "").strip()
            if not app:
                continue
            mode = str(runner.get("mode") or "").strip()
            capacity = runner.get("capacity")
            price_info = runner.get("price_info")
            price = (
                dict(price_info)
                if isinstance(price_info, Mapping)
                else {}
            )
            price_value, price_currency, price_unit = _price_parts(price)
            price_per_work_unit_wei = (
                price_value if price_currency == "wei" else ""
            )
            original_offering_ids = offering_index.get(app, ())
            offerings = original_offering_ids or (app,)
            for offering in offerings:
                entries.append(
                    CapabilityManifestEntry(
                        capability=app,
                        offering=offering,
                        tasks=_derive_tasks(
                            capability=app,
                            offering=offering,
                            interaction_mode=mode,
                            extra={
                                "mode": mode,
                                "capacity": capacity,
                                "price_info": price,
                            },
                        ),
                        features=_unique(
                            (
                                app,
                                offering,
                                mode,
                                *_collect_strings(capacity),
                                *_collect_strings(price),
                            )
                        ),
                        transports=_unique((_transport_for_mode(mode),)),
                        providers=("gateway_sdk",),
                        sources=(ORCHESTRATOR_DISCOVERY_SOURCE,),
                        endpoint=url,
                        runner_app=app,
                        work_unit=price_unit,
                        price_per_work_unit_wei=price_per_work_unit_wei,
                        configured=gateway_ready,
                        provider_availability={"gateway_sdk": gateway_ready},
                        availability={
                            "status": "observed",
                            "source": ORCHESTRATOR_DISCOVERY_SOURCE,
                            "route_count": 1,
                        },
                        metadata={
                            "advertised_app": app,
                            "offering_ids": list(original_offering_ids),
                            "selected_offering_id": offering,
                            "interaction_mode": mode,
                            "execution_mode": mode,
                            "capacity": capacity,
                            "price_info": price,
                            "price": {
                                "value": price_value,
                                "currency": price_currency,
                                "unit": price_unit,
                            },
                            "runner_url": url,
                            "orchestrator_url": address,
                        },
                    )
                )
    return entries


def _iter_orchestrator_runners(
    document: Mapping[str, Any],
) -> Iterable[tuple[str, Mapping[str, Any]]]:
    containers: list[Mapping[str, Any]]
    if isinstance(document.get("runners"), list):
        containers = [document]
    else:
        raw_items = document.get("items") or document.get("data") or document.get("entries")
        if isinstance(raw_items, list):
            containers = [
                item for item in raw_items if isinstance(item, Mapping)
            ]
        else:
            containers = []
    for container in containers:
        address = str(container.get("address") or "").strip()
        runners = container.get("runners")
        if not isinstance(runners, list):
            continue
        for runner in runners:
            if isinstance(runner, Mapping):
                yield address, runner


def _price_parts(price_info: Mapping[str, Any]) -> tuple[str, str, str]:
    value = _first_present_mapping_value(
        price_info,
        ("price", "value", "price_per_unit_wei", "pricePerUnitWei"),
    )
    currency = _first_present_mapping_value(price_info, ("currency",))
    unit = _first_present_mapping_value(price_info, ("unit", "work_unit"))
    if not currency and (
        "price_per_unit_wei" in price_info
        or "pricePerUnitWei" in price_info
    ):
        currency = "wei"
    return value, currency, unit


def _is_secret_path(path: str) -> bool:
    normalized = path.lower().replace("-", "_")
    leaf = normalized.rsplit(".", 1)[-1].removesuffix("[]")
    if leaf == "dry_run_without_credentials":
        return False
    parent_parts = normalized.split(".")[:-1]
    if leaf in {"header", "headers"} and any(
        part in {"auth", "authorization", "signer", "discovery", "payment"}
        for part in parent_parts
    ):
        return True
    if leaf in _SECRET_FIELD_NAMES:
        return True
    return leaf.endswith(
        (
            "_api_key",
            "_private_key",
            "_password",
            "_secret",
            "_credential",
            "_credentials",
            "_access_token",
            "_api_token",
            "_refresh_token",
            "_session_token",
            "_bearer_token",
            "_gateway_token",
            "_composite_token",
            "_orchestrator_token",
            "_payment_token",
            "_signer_token",
            "_discovery_token",
            "_payment_envelope",
        )
    )


def _redact_secrets(value: Any, path: str = "metadata") -> Any:
    if _is_secret_path(path):
        return "[REDACTED]"
    if isinstance(value, Mapping):
        return {
            str(key): _redact_secrets(item, f"{path}.{key}")
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _redact_secrets(item, f"{path}[]")
            for item in value
        ]
    return value


def _conflict_record(
    *,
    path: str,
    left_value: Any,
    right_value: Any,
    left_sources: Sequence[str],
    right_sources: Sequence[str],
    policy: str,
    chosen_sources: Sequence[str],
) -> Mapping[str, Any]:
    redacted = _is_secret_path(path)
    record: Dict[str, Any] = {
        "field": path,
        "sources": {
            "existing": list(left_sources),
            "incoming": list(right_sources),
        },
        "policy": policy,
        "chosen_sources": list(chosen_sources),
        "redacted": redacted,
    }
    if not redacted:
        record["existing_value"] = left_value
        record["incoming_value"] = right_value
    return record


def _merge_metadata(
    left: Mapping[str, Any],
    right: Mapping[str, Any],
    *,
    path: str,
    left_sources: Sequence[str],
    right_sources: Sequence[str],
    conflicts: list[Mapping[str, Any]],
    prefer_left_paths: frozenset[str] = frozenset(),
) -> Dict[str, Any]:
    result = dict(left)
    for key in sorted(right):
        right_value = right[key]
        field_path = f"{path}.{key}"
        if key not in result:
            result[key] = right_value
            continue
        left_value = result[key]
        prefer_left = field_path in prefer_left_paths
        if (
            isinstance(left_value, Mapping)
            and isinstance(right_value, Mapping)
            and not prefer_left
        ):
            result[key] = _merge_metadata(
                left_value,
                right_value,
                path=field_path,
                left_sources=left_sources,
                right_sources=right_sources,
                conflicts=conflicts,
                prefer_left_paths=prefer_left_paths,
            )
        elif left_value != right_value:
            conflicts.append(
                _conflict_record(
                    path=field_path,
                    left_value=left_value,
                    right_value=right_value,
                    left_sources=left_sources,
                    right_sources=right_sources,
                    policy=(
                        "primary_source_wins"
                        if prefer_left
                        else "later_source_wins"
                    ),
                    chosen_sources=left_sources if prefer_left else right_sources,
                )
            )
            if not prefer_left:
                result[key] = right_value
    return result


__all__ = [
    "CAPABILITY_MANIFEST_SCHEMA_VERSION",
    "CAPABILITY_MERGE_POLICY",
    "INTERFACE_PROFILE_SCHEMA_VERSION",
    "GATEWAY_CONNECTION_TYPES",
    "CapabilityManifestEntry",
    "CapabilityRegistry",
    "build_capability_registry",
    "gateway_connection_type_for_entry",
    "resolve_gateway_connection_type",
]
