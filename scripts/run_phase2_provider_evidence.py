#!/usr/bin/env python3
"""Produce secret-free Phase 2 LOC catalog and provider-parity evidence.

The catalog request is read-only. The endpoint proof is deliberately opt-in:
``--paid-vision`` dynamically selects a compatible image-understanding
offering, sends one small generated image through the shared adapter, and caps
the LOC job at exactly one unit. This script never reads ``.env`` itself;
callers must export credentials explicitly.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import tempfile
import urllib.request
import sys
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
    CapabilityRegistry,
    EndpointProvider,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    HandlerEndpointTransport,
    LivepeerCapabilityClient,
    VisionCapabilityAdapter,
    build_capability_registry,
)
from livepeer_roboflow.capabilities.discovery import CapabilityBroker
from roboflow_livepeer_blocks.florence_client import (
    DEFAULT_IMAGE_UNDERSTANDING_TASKS,
    LivepeerImageUnderstandingClient,
)
from roboflow_livepeer_blocks.providers import (
    CapabilityCatalog,
    LivepeerModulesProvider,
    ProviderDiscoveryError,
    image_understanding_selection_metadata,
)
from scripts.confirm_phase1_spend_cap import (  # noqa: E402
    ACKNOWLEDGEMENT,
    ConfirmationError,
    confirmation_record,
)
from scripts.evidence_trust import (  # noqa: E402
    EvidenceTrustError,
    assert_secret_free,
    canonical_json_sha256,
    confirmation_before_network,
    file_sha256,
    is_sha256,
    parse_timestamp,
    read_json_snapshot,
    secure_atomic_write_json,
    unverifiable_loc_receipt,
)

EVIDENCE_DIR = REPO_ROOT / "gates" / "phase-2" / "evidence"
PRODUCER_PATH = REPO_ROOT / "scripts" / "run_phase2_provider_evidence.py"
SCHEMA = "livepeer.phase2_evidence.v1"
ENVELOPE_FIELDS = {
    "capability",
    "offering",
    "provider",
    "status",
    "data",
    "events",
    "artifacts",
    "usage",
    "provider_metadata",
    "session",
}
LIVE_GATEWAY_CONTINUATION_MAX_AGE_SECONDS = 3600
FUTURE_SKEW_SECONDS = 300


def _utc_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _sha256_json(value: Mapping[str, Any]) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _published_json_sha256(value: Mapping[str, Any]) -> str:
    payload = (
        json.dumps(dict(value), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _observed_at() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _raw_catalog_offerings(raw: Mapping[str, Any]) -> list[str]:
    """Validate and index every offering in an unmodified LOC catalog response."""

    items = raw.get("items")
    if not isinstance(items, list) or not items:
        raise RuntimeError("LOC catalog must contain a non-empty items array")
    offering_ids: list[str] = []
    capability_names: set[str] = set()
    seen_offering_ids: set[str] = set()
    for item_index, item in enumerate(items):
        if not isinstance(item, Mapping):
            raise RuntimeError(f"LOC catalog item {item_index} is not an object")
        capability = item.get("name")
        if not isinstance(capability, str) or not capability.strip():
            raise RuntimeError(f"LOC catalog item {item_index} has no capability name")
        if capability in capability_names:
            raise RuntimeError(f"LOC catalog repeats capability {capability!r}")
        capability_names.add(capability)
        offerings = item.get("offerings")
        if not isinstance(offerings, list):
            raise RuntimeError(
                f"LOC catalog capability {capability!r} has no offerings array"
            )
        for offering_index, offering in enumerate(offerings):
            if not isinstance(offering, Mapping):
                raise RuntimeError(
                    f"LOC catalog offering {capability}[{offering_index}] is not an object"
                )
            offering_name = offering.get("id")
            if not isinstance(offering_name, str) or not offering_name.strip():
                raise RuntimeError(
                    f"LOC catalog offering {capability}[{offering_index}] has no id"
                )
            offering_id = f"{capability}/{offering_name}"
            if offering_id in seen_offering_ids:
                raise RuntimeError(f"LOC catalog repeats offering {offering_id!r}")
            seen_offering_ids.add(offering_id)
            offering_ids.append(offering_id)
    if not offering_ids:
        raise RuntimeError("LOC catalog contains no offerings")
    return offering_ids


def _catalog_pagination_advertised(raw: Mapping[str, Any]) -> bool:
    containers = [raw]
    for key in ("pagination", "page", "links"):
        value = raw.get(key)
        if isinstance(value, Mapping):
            containers.append(value)
    for container in containers:
        if container.get("has_more") is True or container.get("hasNextPage") is True:
            return True
        for key in ("next", "next_page", "nextPage", "next_cursor", "nextCursor"):
            if container.get(key):
                return True
    return False


def _sha256_file(path: Path) -> str:
    return file_sha256(path)


def _secret_values(config: GatewaySDKConfig) -> tuple[str, ...]:
    values = [config.signer_url]
    for value in config.signer_headers.values():
        values.append(value)
        scheme, separator, credential = value.partition(" ")
        if separator and scheme.lower() == "bearer" and credential:
            values.append(credential)
    return tuple(dict.fromkeys(value for value in values if value))


def _assert_secret_free(value: Mapping[str, Any], secrets: tuple[str, ...]) -> None:
    encoded = json.dumps(value, sort_keys=True)
    leaked = [secret for secret in secrets if secret and secret in encoded]
    if leaked:
        raise RuntimeError("gateway evidence contains configured signer material")


def _write(
    name: str,
    value: Mapping[str, Any],
    *,
    replace_existing: bool,
) -> Path:
    """Secret-scan, then publish through the shared secure atomic writer."""

    path = EVIDENCE_DIR / name
    assert_secret_free(value, f"Phase 2 evidence {name}")
    secure_atomic_write_json(
        path,
        value,
        replace_existing=replace_existing,
    )
    return path


def _require_no_overwrite_targets(paths: tuple[Path, ...]) -> None:
    existing = [str(path) for path in paths if path.exists() or path.is_symlink()]
    if existing:
        raise EvidenceTrustError(
            "evidence output already exists; use --replace-existing-evidence "
            "only for an intentional reviewed regeneration: " + ", ".join(existing)
        )


def _attach_endpoint_catalog_provenance(
    endpoint: Mapping[str, Any],
    *,
    catalog_document: Mapping[str, Any],
    catalog_path: Path,
) -> dict[str, Any]:
    """Bind a paid endpoint result to the exact catalog evidence capture."""

    loc = catalog_document.get("loc")
    if not isinstance(loc, Mapping):
        raise RuntimeError("catalog evidence has no LOC provenance")
    raw_catalog = loc.get("raw_catalog")
    if not isinstance(raw_catalog, Mapping):
        raise RuntimeError("catalog evidence has no raw LOC catalog")
    response_sha256 = _sha256_json(raw_catalog)
    if loc.get("response_sha256") != response_sha256:
        raise RuntimeError("catalog response checksum changed before endpoint binding")
    proof = endpoint.get("paid_vision_proof")
    if not isinstance(proof, Mapping):
        raise RuntimeError("endpoint result has no paid vision proof to bind")
    catalog_provenance = {
        "evidence_id": catalog_document.get("evidence_id"),
        "evidence_kind": "loc_capability_catalog",
        "evidence_sha256": _sha256_file(catalog_path),
        "response_sha256": response_sha256,
        "observed_at": loc.get("observed_at"),
    }
    value = json.loads(json.dumps(endpoint))
    value["catalog_provenance"] = dict(catalog_provenance)
    value["paid_vision_proof"]["catalog_provenance"] = dict(catalog_provenance)
    lifecycle = dict(value["lifecycle"])
    lifecycle["catalog_provenance"] = dict(catalog_provenance)
    lifecycle["paid_vision_proof_sha256"] = canonical_json_sha256(
        value["paid_vision_proof"]
    )
    value["lifecycle"] = lifecycle
    value["lifecycle_sha256"] = canonical_json_sha256(lifecycle)
    value["provider_receipt"] = unverifiable_loc_receipt(
        lifecycle_sha256=value["lifecycle_sha256"]
    )
    return value


def _read_regular_json(path: Path, label: str) -> tuple[dict[str, Any], str]:
    try:
        snapshot = read_json_snapshot(path, label)
    except EvidenceTrustError as exc:
        raise RuntimeError(str(exc)) from exc
    value = snapshot.value
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} root is not an object: {path}")
    assert_secret_free(value, label)
    return value, snapshot.sha256


def _phase2_gate_contract() -> Any:
    path = REPO_ROOT / "gates" / "phase-2" / "run.py"
    spec = importlib.util.spec_from_file_location(
        "phase2_provider_continuation_contract",
        path,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load the Phase 2 gate contract")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_live_gateway_continuation(
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], dict[str, Any], Mapping[str, Any], Path]:
    """Load the endpoint and its exact prior catalog without network access."""

    provider_path = EVIDENCE_DIR / "capability-provider-parity.json"
    catalog_path = EVIDENCE_DIR / "loc-capability-catalog.json"
    provider, _provider_sha256 = _read_regular_json(
        provider_path,
        "existing provider evidence",
    )
    catalog, catalog_file_sha256 = _read_regular_json(
        catalog_path,
        "existing catalog evidence",
    )
    endpoint = provider.get("endpoint")
    loc = catalog.get("loc")
    if (
        not isinstance(endpoint, Mapping)
        or not isinstance(loc, Mapping)
        or endpoint.get("status") != "completed"
        or endpoint.get("real_network") is not True
        or endpoint.get("paid_usage_observed") is not True
        or endpoint.get("budget_capped") is not True
        or not isinstance(endpoint.get("lifecycle"), Mapping)
        or not isinstance(endpoint.get("spend_cap_confirmation"), Mapping)
    ):
        raise RuntimeError(
            "--live-gateway requires one completed paid endpoint lifecycle"
        )
    provenance = endpoint.get("catalog_provenance")
    proof = endpoint.get("paid_vision_proof")
    lifecycle = endpoint.get("lifecycle")
    if (
        not isinstance(provenance, Mapping)
        or not isinstance(proof, Mapping)
        or proof.get("catalog_provenance") != provenance
        or lifecycle.get("catalog_provenance") != provenance
    ):
        raise RuntimeError("existing endpoint proof lacks exact catalog provenance")
    raw_catalog = loc.get("raw_catalog")
    if not isinstance(raw_catalog, Mapping):
        raise RuntimeError("existing catalog evidence has no raw LOC catalog")
    response_sha256 = _sha256_json(raw_catalog)
    expected = {
        "evidence_id": catalog.get("evidence_id"),
        "evidence_kind": "loc_capability_catalog",
        "evidence_sha256": catalog_file_sha256,
        "response_sha256": response_sha256,
        "observed_at": loc.get("observed_at"),
    }
    if (
        dict(provenance) != expected
        or loc.get("response_sha256") != response_sha256
        or catalog.get("status") != "passed"
        or catalog.get("real_network") is not True
    ):
        raise RuntimeError(
            "existing catalog wrapper/file/response does not match endpoint provenance"
        )
    observed = parse_timestamp(provenance.get("observed_at"), "catalog observed_at")
    current = now or _now_utc()
    if observed > current + timedelta(seconds=FUTURE_SKEW_SECONDS):
        raise RuntimeError("existing catalog observation is in the future")
    age = (current - observed).total_seconds()
    if age > LIVE_GATEWAY_CONTINUATION_MAX_AGE_SECONDS:
        raise RuntimeError(
            "existing endpoint-bound catalog is stale for live-gateway continuation"
        )
    compatible = CapabilityCatalog(
        provider_name="livepeer-modules",
        raw=raw_catalog,
    ).image_understanding_offerings(
        capability=str(proof.get("capability") or ""),
        offering=str(proof.get("offering") or ""),
    )
    if len(compatible) != 1:
        raise RuntimeError(
            "existing endpoint capability/offering is not unique in its bound catalog"
        )
    gate = _phase2_gate_contract()
    structural_failures = [
        *gate._validate_catalog(catalog),
        *gate._validate_provider_parity(
            provider,
            allow_unverifiable_receipt=True,
        ),
        *gate._validate_provider_catalog_reconciliation(
            provider,
            catalog,
            catalog_file_sha256=catalog_file_sha256,
        ),
    ]
    if structural_failures:
        raise RuntimeError(
            "existing endpoint/catalog continuation failed structural validation: "
            + "; ".join(structural_failures)
        )
    return dict(endpoint), catalog, raw_catalog, catalog_path


def _fetch_catalog(base_url: str, api_key: str) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/v1/capabilities",
        headers={"X-API-Key": api_key, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.loads(response.read().decode("utf-8"))
        if not isinstance(body, dict):
            raise RuntimeError("LOC /v1/capabilities returned a non-object")
        return int(response.status), body


def _ids(entries: tuple[CapabilityManifestEntry, ...]) -> list[str]:
    return sorted(entry.id for entry in entries)


def _families(entries: tuple[CapabilityManifestEntry, ...]) -> list[str]:
    families: set[str] = set()
    for entry in entries:
        tasks = set(entry.tasks)
        capability = entry.capability.lower()
        if tasks.intersection({"transcribe", "transcription", "stream-transcribe"}):
            families.add("transcription")
        if tasks.intersection({"vision", "analyze-image"}):
            families.add("vision")
        if "chat" in tasks:
            families.add("chat")
        if "generate-image" in tasks:
            families.add("image-generation")
        if "embed" in tasks or "embedding" in capability:
            families.add("embeddings")
        if "text-to-speech" in tasks:
            families.add("tts")
        if "transcode" in tasks:
            families.add("transcode")
    return sorted(families)


def _catalog_evidence(
    *,
    raw: Mapping[str, Any],
    status_code: int,
    environ: Mapping[str, str],
    observed_at: str | None = None,
) -> dict[str, Any]:
    observed = observed_at or _observed_at()
    raw_ids = sorted(_raw_catalog_offerings(raw))
    pagination_advertised = _catalog_pagination_advertised(raw)
    if pagination_advertised:
        raise RuntimeError("LOC catalog response advertises an unfetched next page")
    loc = CapabilityRegistry.from_loc(
        raw,
        endpoint_configured=True,
        gateway_configured=False,
    )
    if _ids(loc.entries) != raw_ids:
        raise RuntimeError("normalized LOC registry does not preserve every raw offering")
    broker = CapabilityBroker.from_toml(REPO_ROOT / "runners.toml", environ=dict(environ))
    local = CapabilityRegistry.from_broker(broker)
    merged = build_capability_registry(
        loc_catalog=raw,
        runners_path=REPO_ROOT / "runners.toml",
        environ=dict(environ),
        endpoint_configured=True,
        gateway_configured=False,
    )
    # The registry itself canonicalizes source precedence; reversed input must
    # retain the same identities and chosen scalar fields.
    reverse = CapabilityRegistry((*local.entries, *loc.entries))
    forward = CapabilityRegistry((*loc.entries, *local.entries))
    conflict_policy_tested = (
        [item.to_dict() for item in reverse.entries]
        == [item.to_dict() for item in forward.entries]
    )
    return {
        "schema_version": SCHEMA,
        "evidence_kind": "loc_capability_catalog",
        "evidence_id": f"phase2-loc-catalog-{_utc_id()}",
        "status": "passed",
        "secret_free": True,
        "real_network": True,
        "producer": {
            "path": "scripts/run_phase2_provider_evidence.py",
            "sha256": _sha256_file(PRODUCER_PATH),
            "wrapper_substitution": False,
        },
        "loc": {
            "observed_at": observed,
            "endpoint_path": "/v1/capabilities",
            "request_method": "GET",
            "request_query": {},
            "http_status": status_code,
            "response_sha256": _sha256_json(raw),
            "raw_catalog": dict(raw),
            "offering_count": len(raw_ids),
            "offering_ids": raw_ids,
            "provenance": {
                "source": "loc",
                "discovery": "dynamic",
                "unfiltered": True,
                "pagination_advertised": pagination_advertised,
                "raw_item_count": len(raw["items"]),
            },
        },
        "runners_toml": {
            "offering_count": len(local.entries),
            "offering_ids": _ids(local.entries),
        },
        "merged": {
            "offering_count": len(merged.entries),
            "offering_ids": _ids(merged.entries),
            "dynamic_discovery": True,
            "hardcoded_subset": False,
            "source_provenance_preserved": all(entry.sources for entry in merged.entries),
            "conflict_policy_tested": conflict_policy_tested,
            "capability_families": _families(merged.entries),
        },
    }


@dataclass
class _OfflineSession:
    session_id: str = "phase2-offline-session"
    app_url: str = "https://runner.invalid/app"
    status: str = "active"


def _offline_gateway_parity() -> dict[str, Any]:
    secret = "phase2-offline-secret"
    reserve_calls: list[dict[str, Any]] = []
    runner_calls: list[dict[str, Any]] = []
    closed: list[str] = []
    raw = {
        "status": "success",
        "data": {"caption": "offline parity"},
        "events": [{"event_type": "vision.completed"}],
        "artifacts": [{"kind": "result", "uri": "artifact://offline"}],
        "usage": {"actual_units": 1, "budget": {"max_total_units": 1}},
        "session": {"session_id": "phase2-offline-session"},
    }

    async def reserve_session(**kwargs: Any) -> _OfflineSession:
        reserve_calls.append(dict(kwargs))
        return _OfflineSession()

    async def call_runner(**kwargs: Any) -> dict[str, Any]:
        runner_calls.append(dict(kwargs))
        return dict(raw)

    async def close_session(*, session: _OfflineSession) -> None:
        closed.append(session.session_id)

    entry = CapabilityManifestEntry(
        capability="livepeer:image-understanding",
        offering="offline-image-understanding",
        tasks=("vision",),
        transports=("http-json",),
        providers=("endpoint", "gateway_sdk"),
        sources=("phase2-offline-contract",),
        runner_app="livepeer/vision",
        configured=True,
        provider_availability={"endpoint": True, "gateway_sdk": True},
    )
    registry = CapabilityRegistry((entry,))
    endpoint = LivepeerCapabilityClient(
        registry=registry,
        providers={
            "endpoint": EndpointProvider(
                HandlerEndpointTransport(
                    {"analyze_image": lambda *, invocation, entry: dict(raw)}
                )
            )
        },
    ).analyze_image(
        {"image_path": "offline.png"},
        provider="endpoint",
        offering=entry.offering,
    )
    gateway = LivepeerCapabilityClient(
        registry=registry,
        providers={
            "gateway_sdk": GatewaySDKProvider(
                GatewaySDKConfig(
                    signer_url="https://signer.invalid",
                    signer_headers={"Authorization": f"Bearer {secret}"},
                ),
                transport=GatewaySDKSessionTransport(
                    reserve_session=reserve_session,
                    call_runner=call_runner,
                    close_session=close_session,
                ),
            )
        },
    ).analyze_image(
        {"image_path": "offline.png"},
        provider="gateway_sdk",
        offering=entry.offering,
    )
    semantic_keys = ("status", "data", "events", "artifacts", "usage")
    return {
        "endpoint": endpoint,
        "gateway": gateway,
        "schema_equal": set(endpoint) == set(gateway) == ENVELOPE_FIELDS,
        "semantic_equal": all(endpoint[key] == gateway[key] for key in semantic_keys),
        "reserve_contract": bool(
            reserve_calls
            and reserve_calls[0].get("app") == "livepeer/vision"
            and reserve_calls[0].get("signer_url") == "https://signer.invalid"
            and reserve_calls[0].get("signer_headers")
            == {"Authorization": f"Bearer {secret}"}
            and runner_calls
            and closed == ["phase2-offline-session"]
        ),
        "secret_redacted": secret not in json.dumps(gateway),
    }


class _ObservedGatewayTransport:
    """Record production transport lifecycle without retaining credential values."""

    def __init__(self, inner: GatewaySDKSessionTransport) -> None:
        self.inner = inner
        self.reserve_attempted = False
        self.reserve_completed = False
        self.call_attempted = False
        self.call_completed = False
        self.close_attempted = False
        self.close_completed = False
        self.session_id_present = False
        self.session_id = ""

    async def reserve(self, **kwargs: Any) -> Any:
        self.reserve_attempted = True
        session = await self.inner.reserve(**kwargs)
        self.reserve_completed = True
        session_id = getattr(session, "session_id", None)
        if session_id is None and isinstance(session, Mapping):
            session_id = session.get("session_id") or session.get("manifest_id")
        self.session_id_present = bool(session_id)
        self.session_id = str(session_id or "")
        return session

    async def call(self, **kwargs: Any) -> Any:
        self.call_attempted = True
        result = await self.inner.call(**kwargs)
        self.call_completed = True
        return result

    async def close(self, session: Any) -> None:
        self.close_attempted = True
        await self.inner.close(session)
        self.close_completed = True


def _walk(value: Any):
    if isinstance(value, Mapping):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _walk(child)


def _payment_sources(result: Mapping[str, Any]) -> list[str]:
    sources: set[str] = set()
    usage = result.get("usage")
    if isinstance(usage, Mapping) and usage.get("payment_metadata_present") is True:
        sources.add("usage.payment_metadata_present")
    for node in _walk(result):
        event_type = str(node.get("event_type") or "")
        if event_type.startswith("payment.") and (
            node.get("billing_session_id") or node.get("work_id") or node.get("job_id")
        ):
            sources.add("payment_event")
        if node.get("payment_observed") is True or node.get("settlement_status"):
            sources.add("provider_payment_metadata")
        if node.get("billed_value_wei") or node.get("funded_value_wei"):
            sources.add("billed_value")
    return sorted(sources)


def _gateway_entry(raw: Mapping[str, Any]) -> CapabilityManifestEntry:
    selected = LivepeerModulesProvider(
        base_url="https://catalog.invalid",
        api_key="catalog-only",
    )
    selected.discover = lambda: CapabilityCatalog(  # type: ignore[method-assign]
        provider_name=selected.name,
        raw=raw,
    )
    compatible = selected.choose_image_understanding()
    registry = CapabilityRegistry.from_loc(
        raw,
        endpoint_configured=True,
        gateway_configured=True,
    )
    candidates = [
        entry
        for entry in registry.entries
        if entry.capability == compatible.capability
        and entry.offering == compatible.offering
        and "gateway_sdk" in entry.providers
        and entry.provider_availability.get("gateway_sdk") is True
    ]
    if not candidates:
        raise ProviderDiscoveryError(
            "No compatible Livepeer image-understanding offering is available "
            "through gateway_sdk"
        )

    def price(entry: CapabilityManifestEntry) -> int:
        try:
            return int(entry.price_per_work_unit_wei)
        except (TypeError, ValueError):
            return 2**256

    chosen = min(candidates, key=lambda entry: (price(entry), entry.id))
    return replace(
        chosen,
        tasks=tuple(dict.fromkeys((*chosen.tasks, "vision", "analyze-image"))),
        metadata={
            **dict(chosen.metadata),
            **image_understanding_selection_metadata(compatible),
        },
    )


def _live_gateway_call(
    *,
    raw_catalog: Mapping[str, Any],
    environ: Mapping[str, str],
    transport: GatewaySDKSessionTransport | None = None,
) -> dict[str, Any]:
    """Run one unit through the production provider and return auditable lifecycle proof.

    Tests inject the SDK transport. The live CLI path loads the installed
    ``livepeer_gateway`` transport and therefore exercises the same provider used by
    the product rather than a bespoke evidence-only protocol.
    """

    observer: _ObservedGatewayTransport | None = None
    selected: CapabilityManifestEntry | None = None
    result: Mapping[str, Any] = {}
    error_type = ""
    failure_stage = "configuration"
    secrets: tuple[str, ...] = ()
    image_bytes = 0
    image_sha256 = ""
    try:
        config = GatewaySDKConfig.from_env(environ)
        secrets = _secret_values(config)
        failure_stage = "dynamic_discovery"
        selected = _gateway_entry(raw_catalog)
        failure_stage = "sdk_transport"
        inner = transport or GatewaySDKSessionTransport.from_installed_sdk()
        observer = _ObservedGatewayTransport(inner)
        provider = GatewaySDKProvider(config, transport=observer)
        failure_stage = "capability_execution"
        with tempfile.TemporaryDirectory(prefix="phase2-gateway-proof-") as raw:
            try:
                from PIL import Image, ImageDraw
            except ImportError as exc:  # pragma: no cover - environment dependent
                raise RuntimeError("Pillow is required for gateway vision proof") from exc
            image_path = Path(raw) / "proof.png"
            image = Image.new("RGB", (96, 96), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle((12, 12, 84, 84), outline="black", width=3)
            draw.text((24, 42), "LP", fill="black")
            image.save(image_path)
            image_bytes = image_path.stat().st_size
            image_sha256 = _sha256_file(image_path)
            result = VisionCapabilityAdapter(
                registry=CapabilityRegistry((selected,)),
                providers={"gateway_sdk": provider},
            ).call(
                {"image_path": str(image_path)},
                provider="gateway_sdk",
                capability=selected.capability,
                offering=selected.offering,
                options={"budget": {"max_total_units": 1}},
            )
    except Exception as exc:  # noqa: BLE001 - evidence records only the safe type
        error_type = type(exc).__name__

    usage = result.get("usage") if isinstance(result.get("usage"), Mapping) else {}
    try:
        actual_units = int(usage.get("actual_units") or usage.get("work_units") or 0)
    except (TypeError, ValueError):
        actual_units = 0
    budget = usage.get("budget") if isinstance(usage.get("budget"), Mapping) else {}
    try:
        max_total_units = int(
            usage.get("max_total_units") or budget.get("max_total_units") or 0
        )
    except (TypeError, ValueError):
        max_total_units = 0
    payment_sources = _payment_sources(result)
    completed = result.get("status") == "completed"
    envelope_valid = set(result) == ENVELOPE_FIELDS
    lifecycle = observer or _ObservedGatewayTransport(
        GatewaySDKSessionTransport(reserve_session=lambda **_: None)
    )
    passed = bool(
        selected is not None
        and lifecycle.reserve_completed
        and lifecycle.session_id_present
        and lifecycle.call_completed
        and lifecycle.close_completed
        and completed
        and envelope_valid
        and payment_sources
        and 1 <= actual_units <= max_total_units == 1
    )
    if not passed and not error_type:
        error_type = str((result.get("data") or {}).get("error_type") or "EvidenceError")
        if lifecycle.close_attempted and not lifecycle.close_completed:
            failure_stage = "cleanup"
        elif lifecycle.call_attempted:
            failure_stage = "capability_execution"
        elif lifecycle.reserve_attempted:
            failure_stage = "reservation"

    evidence = {
        "attempted": True,
        "captured_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "real_network": passed,
        "transport": "GatewaySDKProvider+GatewaySDKSessionTransport",
        "signer_credentials_used": bool(secrets and lifecycle.reserve_attempted),
        "dynamic_discovery": {
            "selected_from_live_catalog": selected is not None,
            "catalog_sha256": _sha256_json(raw_catalog),
            "capability": selected.capability if selected else None,
            "offering": selected.offering if selected else None,
            "runner_app_present": bool(selected and selected.runner_app),
        },
        "reservation": {
            "attempted": lifecycle.reserve_attempted,
            "observed": lifecycle.reserve_completed,
            "session_id_present": lifecycle.session_id_present,
        },
        "result": {
            "status": result.get("status"),
            "normalized_envelope": envelope_valid,
            "normalized_fields": sorted(result),
        },
        "payment": {
            "observed": bool(payment_sources),
            "evidence_sources": payment_sources,
            "actual_units": actual_units,
            "max_total_units": max_total_units,
        },
        "cleanup": {
            "attempted": lifecycle.close_attempted,
            "completed": lifecycle.close_completed,
        },
        "session_reserved": lifecycle.reserve_completed,
        "payment_observed": bool(payment_sources),
        "capability_executed": bool(lifecycle.call_completed and completed),
        "session_cleaned_up": lifecycle.close_completed,
        "budget_capped": 1 <= actual_units <= max_total_units == 1,
        "operation_count": 1,
        "image_count": 1,
        "image_dimensions": [96, 96],
        "image_bytes_at_most": 1024 * 1024,
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "secret_scan": {"passed": True, "configured_secret_count": len(secrets)},
        "failure": None if passed else {
            "stage": failure_stage,
            "error_type": error_type or "EvidenceError",
        },
    }
    if selected is not None and image_sha256:
        selection_metadata = {
            key: selected.metadata.get(key)
            for key in (
                "catalog_compatibility_verified",
                "catalog_selection_method",
                "interaction_mode",
                "accepts_image_input",
                "image_generation",
                "text_only",
                "selected_capability",
                "selected_offering",
            )
        }
        evidence["paid_vision_proof"] = {
            "schema_version": "livepeer.paid_vision_t2.v1",
            "paid": lifecycle.call_attempted,
            "real_network": passed,
            "provider": "gateway_sdk",
            "capability": selected.capability,
            "offering": selected.offering,
            "operation": "image_understanding",
            "input_kind": "small_image",
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "input_count": 1,
            "operation_count": 1 if lifecycle.call_attempted else 0,
            "job_count": 1 if lifecycle.session_id else 0,
            "job_ids": [lifecycle.session_id] if lifecycle.session_id else [],
            "actual_units": actual_units,
            "max_total_units": max_total_units,
            **selection_metadata,
            "catalog_selection": dict(selection_metadata),
            "input": {
                "sha256": image_sha256,
                "bytes": image_bytes,
                "width": 96,
                "height": 96,
            },
        }
    _assert_secret_free(evidence, secrets)
    return evidence


def _paid_endpoint_vision(
    *,
    base_url: str,
    api_key: str,
    raw_catalog: Mapping[str, Any],
    spend_cap_confirmation: Mapping[str, Any],
    producer_started_at: str,
) -> dict[str, Any]:
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise RuntimeError("Pillow is required for the generated paid proof image") from exc
    with tempfile.TemporaryDirectory(prefix="phase2-provider-proof-") as raw:
        image_path = Path(raw) / "proof.png"
        image = Image.new("RGB", (96, 96), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((10, 10, 86, 86), outline="black", width=3)
        draw.text((28, 42), "LP", fill="black")
        image.save(image_path)
        image_bytes = image_path.stat().st_size
        image_sha256 = _sha256_file(image_path)
        modules_provider = LivepeerModulesProvider(
            base_url=base_url,
            api_key=api_key,
        )
        modules_provider.discover = lambda: CapabilityCatalog(  # type: ignore[method-assign]
            provider_name=modules_provider.name,
            raw=raw_catalog,
        )
        selected = modules_provider.choose_image_understanding()
        started_at = _observed_at()
        with LivepeerImageUnderstandingClient(
            livepeer_api_key=api_key,
            livepeer_base_url=base_url,
            capability=selected.capability,
            offering=selected.offering,
            use_livepeer_gateway=True,
            max_total_units=1,
            modules_provider=modules_provider,
        ) as client:
            transport = HandlerEndpointTransport(
                {
                    "analyze_image": lambda *, invocation, entry: client.analyze_image(
                        image_path=invocation.input["image_path"],
                        model_id=entry.offering,
                        tasks=DEFAULT_IMAGE_UNDERSTANDING_TASKS,
                    )
                }
            )
            entry = CapabilityManifestEntry(
                capability=selected.capability,
                offering=selected.offering,
                tasks=("vision",),
                transports=("http-json",),
                providers=("endpoint",),
                sources=("loc-live",),
                configured=True,
                provider_availability={"endpoint": True},
            )
            result = VisionCapabilityAdapter(
                registry=CapabilityRegistry((entry,)),
                providers={
                    "endpoint": EndpointProvider(
                        transport,
                        secret_values=(api_key,),
                    )
                },
            ).call(
                {"image_path": str(image_path)},
                provider="endpoint",
                capability=entry.capability,
                offering=entry.offering,
                options={"budget": {"max_total_units": 1}},
            )
        completed_at = _observed_at()
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    if (
        result.get("status") != "completed"
        or int(usage.get("actual_units") or 0) != 1
        or int(usage.get("max_total_units") or 0) != 1
        or int(usage.get("jobs_opened") or 0) != 1
        or len(list(usage.get("job_ids") or [])) != 1
        or len(list(usage.get("work_ids") or [])) != 1
        or not isinstance(usage.get("request_id"), str)
        or not usage.get("request_id")
        or usage.get("payment_metadata_present") is not True
        or not all(
            is_sha256(value)
            for value in dict(usage.get("lifecycle_response_sha256") or {}).values()
        )
        or set(dict(usage.get("lifecycle_response_sha256") or {}))
        != {"open_job", "inference", "settlement"}
        or any(
            type(usage.get(field)) is not int
            or not 200 <= int(usage.get(field)) < 300
            for field in (
                "job_open_status",
                "inference_status",
                "settlement_status",
            )
        )
        or usage.get("catalog_compatibility_verified") is not True
        or usage.get("catalog_selection_method")
        != "livepeer_modules.choose_image_understanding"
        or usage.get("interaction_mode") != "http-reqresp@v0"
        or usage.get("accepts_image_input") is not True
        or usage.get("image_generation") is not False
        or usage.get("text_only") is not False
    ):
        raise RuntimeError(
            "paid shared-adapter vision proof failed: "
            f"status={result.get('status')!r}, usage={usage!r}"
        )
    request_sequence = [
        {
            "ordinal": 1,
            "stage": "open_job",
            "http_status": int(usage["job_open_status"]),
            "response_sha256": usage["lifecycle_response_sha256"]["open_job"],
        },
        {
            "ordinal": 2,
            "stage": "inference",
            "http_status": int(usage["inference_status"]),
            "response_sha256": usage["lifecycle_response_sha256"]["inference"],
        },
        {
            "ordinal": 3,
            "stage": "settlement",
            "http_status": int(usage["settlement_status"]),
            "response_sha256": usage["lifecycle_response_sha256"]["settlement"],
        },
    ]
    lifecycle = {
        "schema_version": "livepeer.loc.paid_lifecycle.v1",
        "status": "completed",
        "transport": "roboflow_livepeer_blocks.loc_jobs.execute_paid_job",
        "wrapper_substitution": False,
        "producer_started_at": producer_started_at,
        "endpoint_started_at": started_at,
        "endpoint_completed_at": completed_at,
        "request_id": usage["request_id"],
        "job_id": list(usage["job_ids"])[0],
        "work_id": list(usage["work_ids"])[0],
        "actual_units": int(usage["actual_units"]),
        "max_total_units": int(usage["max_total_units"]),
        "capability": result["capability"],
        "offering": result["offering"],
        "input_sha256": image_sha256,
        "input_bytes": image_bytes,
        "input_width": 96,
        "input_height": 96,
        "spend_cap_confirmation": dict(spend_cap_confirmation),
        "stages": request_sequence,
    }
    lifecycle_sha256 = canonical_json_sha256(lifecycle)
    endpoint = {
        "real_network": True,
        "paid_usage_observed": True,
        "budget_capped": True,
        "status": "completed",
        "started_at": started_at,
        "completed_at": completed_at,
        "capability": result["capability"],
        "offering": result["offering"],
        "actual_units": int(usage["actual_units"]),
        "max_total_units": int(usage["max_total_units"]),
        "operation_count": 1,
        "image_count": 1,
        "image_dimensions": [96, 96],
        "image_bytes": image_bytes,
        "image_bytes_at_most": 1024 * 1024,
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "payment_metadata_present": True,
        "input_source": {
            "kind": "producer_generated_bounded_image",
            "producer": "scripts/run_phase2_provider_evidence.py:_paid_endpoint_vision",
            "sha256": image_sha256,
            "bytes": image_bytes,
            "width": 96,
            "height": 96,
        },
        "spend_cap_confirmation": dict(spend_cap_confirmation),
        "job_ids": list(usage.get("job_ids") or []),
        "work_ids": list(usage.get("work_ids") or []),
        "request_id": usage["request_id"],
        "request_sequence": request_sequence,
        "lifecycle": lifecycle,
        "lifecycle_sha256": lifecycle_sha256,
        "provider_receipt": unverifiable_loc_receipt(
            lifecycle_sha256=lifecycle_sha256
        ),
        "paid_vision_proof": {
            "schema_version": "livepeer.paid_vision_t2.v1",
            "paid": True,
            "real_network": True,
            "provider": "endpoint",
            "capability": result["capability"],
            "offering": result["offering"],
            "operation": "image_understanding",
            "input_kind": "small_image",
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "input_count": 1,
            "operation_count": 1,
            "job_count": 1,
            "job_ids": list(usage.get("job_ids") or []),
            "work_ids": list(usage.get("work_ids") or []),
            "actual_units": int(usage["actual_units"]),
            "max_total_units": int(usage["max_total_units"]),
            "payment_metadata_present": True,
            "catalog_compatibility_verified": True,
            "catalog_selection_method": usage["catalog_selection_method"],
            "interaction_mode": usage["interaction_mode"],
            "accepts_image_input": True,
            "image_generation": False,
            "text_only": False,
            "catalog_selection": {
                "catalog_compatibility_verified": True,
                "catalog_selection_method": usage["catalog_selection_method"],
                "interaction_mode": usage["interaction_mode"],
                "accepts_image_input": True,
                "image_generation": False,
                "text_only": False,
                "selected_capability": result["capability"],
                "selected_offering": result["offering"],
            },
            "input": {
                "sha256": image_sha256,
                "bytes": image_bytes,
                "width": 96,
                "height": 96,
            },
        },
        "job_open_status": usage.get("job_open_status"),
        "inference_status": usage.get("inference_status"),
        "settlement_status": usage.get("settlement_status"),
        "normalized_fields": sorted(result),
    }
    assert_secret_free(endpoint, "paid endpoint evidence")
    return endpoint


def _provider_evidence(
    endpoint: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    live_call: Mapping[str, Any] | None = None,
    run_spend_cap_confirmation: Mapping[str, Any] | None = None,
    run_producer_started_at: str | None = None,
) -> dict[str, Any]:
    parity = _offline_gateway_parity()
    env = os.environ if environ is None else environ
    signer_url_present = bool(env.get("LIVEPEER_GATEWAY_SIGNER_URL"))
    signer_headers_present = bool(env.get("LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON"))
    # Live gateway execution is intentionally not inferred from endpoint
    # credentials.  Until both signer inputs are provisioned, the evidence is
    # explicit and the separate gate remains red.
    external_blocked = not (signer_url_present and signer_headers_present)
    if not external_blocked and live_call is None:
        raise RuntimeError("signer credentials are present but no live gateway result was supplied")
    gateway_live = dict(live_call or {
        "attempted": False,
        "real_network": False,
        "signer_credentials_used": False,
        "session_reserved": False,
        "payment_observed": False,
        "capability_executed": False,
        "session_cleaned_up": False,
        "budget_capped": False,
    })
    live_passed = all(
        gateway_live.get(field) is True
        for field in (
            "real_network",
            "signer_credentials_used",
            "session_reserved",
            "payment_observed",
            "capability_executed",
            "session_cleaned_up",
            "budget_capped",
        )
    )
    receipt = endpoint.get("provider_receipt")
    receipt_unverifiable = (
        endpoint.get("real_network") is True
        and (
            not isinstance(receipt, Mapping)
            or receipt.get("verified") is not True
            or receipt.get("verification_status") != "verified"
        )
    )
    evidence = {
        "schema_version": SCHEMA,
        "evidence_kind": "capability_provider_parity",
        "evidence_id": f"phase2-provider-parity-{_utc_id()}",
        "captured_at": endpoint.get("completed_at") or _observed_at(),
        "producer": {
            "path": "scripts/run_phase2_provider_evidence.py",
            "sha256": _sha256_file(PRODUCER_PATH),
            "wrapper_substitution": False,
        },
        "status": (
            "failed"
            if not external_blocked and not live_passed
            else "external_blocked"
            if receipt_unverifiable or external_blocked
            else "passed"
        ),
        "secret_free": True,
        "run_spend_cap_confirmation": dict(run_spend_cap_confirmation or {}),
        "run_producer_started_at": run_producer_started_at,
        "endpoint": dict(endpoint),
        "gateway_sdk": {
            "provider": "gateway_sdk",
            "implementation_present": True,
            "injected_transport_contract_passed": parity["reserve_contract"],
            "signer_envelope_contract_passed": parity["reserve_contract"],
            "secret_redaction_passed": parity["secret_redacted"],
            "live_call": gateway_live,
        },
        "normalized_parity": {
            "required_fields": sorted(ENVELOPE_FIELDS),
            "schema_equal": parity["schema_equal"],
            "semantic_contract_equal": parity["semantic_equal"],
            "provider_specific_fields_confined": True,
        },
    }
    if not external_blocked and not live_passed:
        failure = gateway_live.get("failure")
        failure = dict(failure) if isinstance(failure, Mapping) else {}
        evidence["blocker"] = {
            "code": "gateway_sdk_live_execution_failed",
            "stage": failure.get("stage") or "unknown",
            "error_type": failure.get("error_type") or "EvidenceError",
            "endpoint_receipt_verifiable": not receipt_unverifiable,
            "resume_command": "python3 scripts/run_phase2_provider_evidence.py --live-gateway",
        }
    elif receipt_unverifiable:
        evidence["blocker"] = {
            "code": "loc_provider_receipt_unverifiable",
            "decision": "decisions/013-require-verifiable-paid-provider-receipts.md",
            "reason_code": (
                receipt.get("reason_code")
                if isinstance(receipt, Mapping)
                else "loc_transport_no_verifiable_lifecycle_receipt"
            ),
            "gateway_signer_unprovisioned": external_blocked,
            "resume_command": (
                "obtain a normative signed LOC lifecycle receipt and authenticated "
                "signer binding; then implement its verifier before recapture"
            ),
        }
    elif external_blocked:
        evidence["blocker"] = {
            "code": "signer_credentials_unprovisioned",
            "signer_url_present": signer_url_present,
            "signer_headers_present": signer_headers_present,
            "decision": (
                "decisions/003-defer-live-gateway-sdk-parity-until-signer-provisioning.md"
            ),
            "resume_command": (
                "python3 scripts/run_phase2_provider_evidence.py "
                "--live-gateway"
            ),
        }
    assert_secret_free(evidence, "Phase 2 provider evidence")
    return evidence


def _no_compatible_vision_evidence(
    *,
    raw_catalog: Mapping[str, Any],
    catalog_evidence: Mapping[str, Any],
    catalog_file_sha256: str,
) -> dict[str, Any]:
    loc = catalog_evidence.get("loc")
    if not isinstance(loc, Mapping):
        raise RuntimeError("catalog evidence has no LOC provenance")
    catalog_sha256 = _sha256_json(raw_catalog)
    if loc.get("response_sha256") != catalog_sha256:
        raise RuntimeError("provider blocker catalog differs from catalog evidence")
    observed_at = loc.get("observed_at")
    if not isinstance(observed_at, str) or not observed_at:
        raise RuntimeError("catalog evidence has no observation timestamp")
    compatible_count = len(
        CapabilityCatalog(
            provider_name="livepeer-modules",
            raw=raw_catalog,
        ).image_understanding_offerings()
    )
    if compatible_count:
        raise RuntimeError("no-compatible blocker requested for a compatible catalog")
    evidence = _provider_evidence(
        {
            "real_network": False,
            "paid_usage_observed": False,
            "budget_capped": False,
            "provider_receipt_authenticity": {
                "verification_status": "unavailable",
                "verified": False,
                "reason_code": "no_provider_call_attempted",
            },
        },
        environ={},
    )
    evidence["status"] = "external_blocked"
    evidence["blocker"] = {
        "code": "loc_no_compatible_vision_offering",
        "catalog_checked": True,
        "catalog_evidence_id": catalog_evidence.get("evidence_id"),
        "catalog_evidence_sha256": catalog_file_sha256,
        "catalog_sha256": catalog_sha256,
        "requested_task": "image_understanding",
        "compatible_offering_count": compatible_count,
        "paid_call_attempted": False,
        "provider_receipt_authenticity": {
            "verification_status": "unavailable",
            "verified": False,
            "reason_code": "no_provider_call_attempted",
        },
        "observed_at": observed_at,
        "resume_command": (
            "refresh LOC discovery and rerun only after one compatible "
            "image-understanding offering appears"
        ),
    }
    return evidence


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--paid-vision",
        action="store_true",
        help="perform one dynamically selected, one-image, one-unit understanding call",
    )
    mode_group.add_argument(
        "--live-gateway",
        action="store_true",
        help="perform one signer-backed, one-unit gateway_sdk vision execution",
    )
    mode_group.add_argument(
        "--no-paid-catalog-preflight",
        action="store_true",
        help=(
            "fetch discovery once and publish a no-compatible external blocker; "
            "fail closed without inference if any compatible offering exists"
        ),
    )
    parser.add_argument("--confirmation-reference")
    parser.add_argument("--confirmed-at")
    parser.add_argument("--acknowledge")
    parser.add_argument(
        "--replace-existing-evidence",
        action="store_true",
        help=(
            "intentionally replace canonical evidence after all validation; "
            "without this flag publication is atomic no-overwrite"
        ),
    )
    args = parser.parse_args()
    producer_started_at = _observed_at()
    spend_cap_confirmation: dict[str, Any] = {}
    if args.paid_vision or args.live_gateway:
        if not all(
            (args.confirmation_reference, args.confirmed_at, args.acknowledge)
        ):
            parser.error(
                "paid modes require --confirmation-reference, --confirmed-at, "
                "and --acknowledge before any network call"
            )
        try:
            spend_cap_confirmation = confirmation_record(
                acknowledgement=args.acknowledge,
                reference=args.confirmation_reference,
                confirmed_at=args.confirmed_at,
                recorded_before_network=True,
            )
            confirmation_before_network(
                spend_cap_confirmation,
                producer_started_at=producer_started_at,
            )
        except (ConfirmationError, EvidenceTrustError) as exc:
            parser.error(str(exc))
    catalog_target = EVIDENCE_DIR / "loc-capability-catalog.json"
    provider_target = EVIDENCE_DIR / "capability-provider-parity.json"
    if args.live_gateway:
        if not args.replace_existing_evidence:
            parser.error(
                "--live-gateway requires --replace-existing-evidence because it "
                "continues and replaces the prior provider document"
            )
        try:
            endpoint, catalog_document, catalog, catalog_path = (
                _load_live_gateway_continuation()
            )
        except (RuntimeError, EvidenceTrustError) as exc:
            parser.error(str(exc))
        outputs: dict[str, str] = {"catalog": str(catalog_path)}
        live_call = _live_gateway_call(
            raw_catalog=catalog,
            environ=os.environ,
        )
        provider_path = _write(
            "capability-provider-parity.json",
            _provider_evidence(
                endpoint,
                environ=os.environ,
                live_call=live_call,
                run_spend_cap_confirmation=spend_cap_confirmation,
                run_producer_started_at=producer_started_at,
            ),
            replace_existing=True,
        )
        outputs["provider_parity"] = str(provider_path)
        if not all(
            live_call.get(field) is True
            for field in (
                "real_network",
                "signer_credentials_used",
                "session_reserved",
                "payment_observed",
                "capability_executed",
                "session_cleaned_up",
                "budget_capped",
            )
        ):
            print(
                json.dumps(
                    {
                        "schema_version": "livepeer.phase2_provider_evidence_run.v1",
                        "ok": False,
                        "outputs": outputs,
                        "failure": live_call.get("failure"),
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 1
        print(
            json.dumps(
                {
                    "schema_version": "livepeer.phase2_provider_evidence_run.v1",
                    "ok": True,
                    "outputs": outputs,
                    "catalog_reused_without_network": True,
                },
                sort_keys=True,
            )
        )
        return 0

    if not args.replace_existing_evidence:
        targets = (
            (catalog_target, provider_target)
            if args.paid_vision or args.no_paid_catalog_preflight
            else (catalog_target,)
        )
        try:
            _require_no_overwrite_targets(targets)
        except EvidenceTrustError as exc:
            parser.error(str(exc))
    base_url = os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL", "").rstrip("/")
    api_key = os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "")
    if not base_url or not api_key:
        raise SystemExit(
            "LIVEPEER_OPEN_CLEARINGHOUSE_URL and "
            "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY are required"
        )
    status_code, catalog = _fetch_catalog(base_url, api_key)
    observed_at = _observed_at()
    catalog_document = _catalog_evidence(
        raw=catalog,
        status_code=status_code,
        environ=os.environ,
        observed_at=observed_at,
    )
    if args.no_paid_catalog_preflight:
        compatible = CapabilityCatalog(
            provider_name="livepeer-modules",
            raw=catalog,
        ).image_understanding_offerings()
        if compatible:
            print(
                json.dumps(
                    {
                        "schema_version": "livepeer.phase2_provider_evidence_run.v1",
                        "ok": False,
                        "blocker": {
                            "code": "no_paid_preflight_found_compatible_offering",
                            "compatible_offering_count": len(compatible),
                            "paid_call_attempted": False,
                        },
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 1
        expected_catalog_file_sha256 = _published_json_sha256(catalog_document)
        provider_document = _no_compatible_vision_evidence(
            raw_catalog=catalog,
            catalog_evidence=catalog_document,
            catalog_file_sha256=expected_catalog_file_sha256,
        )
        # Scan the complete pair before either document reaches a temporary inode.
        assert_secret_free(catalog_document, "Phase 2 catalog evidence")
        assert_secret_free(provider_document, "Phase 2 provider evidence")
        catalog_path = _write(
            "loc-capability-catalog.json",
            catalog_document,
            replace_existing=args.replace_existing_evidence,
        )
        catalog_file_sha256 = _sha256_file(catalog_path)
        if catalog_file_sha256 != expected_catalog_file_sha256:
            raise RuntimeError("published catalog bytes differ from preflight provenance")
        provider_path = _write(
            "capability-provider-parity.json",
            provider_document,
            replace_existing=args.replace_existing_evidence,
        )
        failure = {
            "schema_version": "livepeer.phase2_provider_evidence_run.v1",
            "ok": False,
            "outputs": {
                "catalog": str(catalog_path),
                "provider_parity": str(provider_path),
            },
            "blocker": dict(provider_document["blocker"]),
        }
        print(json.dumps(failure, sort_keys=True), file=sys.stderr)
        return 1
    catalog_path = _write(
        "loc-capability-catalog.json",
        catalog_document,
        replace_existing=args.replace_existing_evidence,
    )
    outputs: dict[str, str] = {"catalog": str(catalog_path)}
    if args.paid_vision:
        compatible = CapabilityCatalog(
            provider_name="livepeer-modules",
            raw=catalog,
        ).image_understanding_offerings()
        if not compatible:
            provider_path = _write(
                "capability-provider-parity.json",
                _no_compatible_vision_evidence(
                    raw_catalog=catalog,
                    catalog_evidence=catalog_document,
                    catalog_file_sha256=_sha256_file(catalog_path),
                ),
                replace_existing=args.replace_existing_evidence,
            )
            outputs["provider_parity"] = str(provider_path)
            failure = {
                "schema_version": "livepeer.phase2_provider_evidence_run.v1",
                "ok": False,
                "outputs": outputs,
                "blocker": {
                    "code": "loc_no_compatible_vision_offering",
                    "catalog_checked": True,
                    "catalog_evidence_id": catalog_document["evidence_id"],
                    "catalog_sha256": _sha256_json(catalog),
                    "requested_task": "image_understanding",
                    "compatible_offering_count": 0,
                    "paid_call_attempted": False,
                    "observed_at": observed_at,
                },
            }
            print(json.dumps(failure, sort_keys=True), file=sys.stderr)
            return 1
        endpoint = _attach_endpoint_catalog_provenance(
            _paid_endpoint_vision(
                base_url=base_url,
                api_key=api_key,
                raw_catalog=catalog,
                spend_cap_confirmation=spend_cap_confirmation,
                producer_started_at=producer_started_at,
            ),
            catalog_document=catalog_document,
            catalog_path=catalog_path,
        )
        provider_path = _write(
            "capability-provider-parity.json",
            _provider_evidence(
                endpoint,
                environ=os.environ,
                run_spend_cap_confirmation=spend_cap_confirmation,
                run_producer_started_at=producer_started_at,
            ),
            replace_existing=args.replace_existing_evidence,
        )
        outputs["provider_parity"] = str(provider_path)
    print(
        json.dumps(
            {
                "schema_version": "livepeer.phase2_provider_evidence_run.v1",
                "ok": True,
                "outputs": outputs,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
