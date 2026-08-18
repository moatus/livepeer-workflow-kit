#!/usr/bin/env python3
"""Cumulative, JSON-assertable Phase 5 ecosystem-preparation gate.

The gate is read-only. It reruns Phase 4, validates the Foundation discovery
contract, Storyboard quarantine, release drafts, orientation freshness, and
authoritative Phase 5 live evidence produced by a separate bounded harness. It
never deploys, publishes, performs paid inference, chooses the final product
name, or starts an MCP server.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit

GATE_DIR = Path(__file__).resolve().parent
REPO_ROOT = GATE_DIR.parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
PROPOSAL_ROOT = WORKSPACE_ROOT / "proposal"
DISCOVERY_ROOT = WORKSPACE_ROOT / "discovery-service"
DECISION_006 = (
    REPO_ROOT
    / "decisions/006-defer-faceless-channel-engine-until-recurring-runtime-proof.md"
)
DECISION_007 = (
    REPO_ROOT / "decisions/007-require-phase5-real-network-ecosystem-proof.md"
)
DECISION_008 = (
    REPO_ROOT / "decisions/008-fail-closed-on-unverifiable-registry-signatures.md"
)
ROADMAP = PROPOSAL_ROOT / "livepeer-agent-media-roadmap.md"
PRODUCT_SPEC = PROPOSAL_ROOT / "livepeer-agent-media-product-spec.md"
FIXTURE = GATE_DIR / "fixtures" / "foundation-search-response.json"
GUIDE_FIXTURE = GATE_DIR / "fixtures" / "streaming-transcription.md"
DISCOVERY_FIXTURE = (
    DISCOVERY_ROOT / "internal/httpapi/testdata/foundation-search-response.json"
)
DISCOVERY_GUIDE = (
    DISCOVERY_ROOT / "internal/catalog/guides/streaming-transcription.md"
)
EVIDENCE = GATE_DIR / "evidence" / "ecosystem-preparation.json"
FOUNDATION_LIVE_EVIDENCE = (
    GATE_DIR / "evidence" / "foundation-live-e2e.json"
)
RELEASE_ROOT = REPO_ROOT / "release" / "phase-5"
STORYBOARD_TYPE = (
    "roboflow_livepeer_blocks/livepeer_storyboard_content_generation@v1"
)
FOUNDATION_FIXTURE_SHA256 = (
    "a62391def919ed9771eea4d15dbebf9325d1979702a26116a443d50096db01aa"
)
FOUNDATION_CATALOG_SHA256 = (
    "f3c596a3545713806cfec176be2dd724b79a972b707ecadb38a5fdda1398023a"
)
PUBLICATION_CHANNELS = {
    "pypi",
    "plugin_registry",
    "roboflow_community",
    "upstream_audio_kind",
    "opencode_models_dev",
}
SECRET_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bAuthorization\s*[:=]\s*[\"']?Bearer\s+\S+"),
    re.compile(
        r"(?i)\b(?:api[_-]?key|password|signer_headers)\s*[:=]\s*"
        r"[\"'](?!REDACTED|LIVEPEER_)"
    ),
)

sys.path.insert(0, str(REPO_ROOT))


def _check(name: str, ok: bool, detail: Any) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _sequence(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _phase4_regression() -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "gates/phase-4/run.py", "--json"],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=1800,
        check=False,
    )
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        return _check(
            "phase_4_regression",
            False,
            {
                "returncode": completed.returncode,
                "error": f"invalid Phase 4 gate JSON: {exc}",
                "stdout_tail": completed.stdout[-2000:],
                "stderr_tail": completed.stderr[-2000:],
            },
        )
    failed = [
        str(_mapping(row).get("name") or "")
        for row in _sequence(document.get("checks"))
        if _mapping(row).get("ok") is not True
    ]
    return _check(
        "phase_4_regression",
        completed.returncode == 0 and document.get("ok") is True,
        {
            "returncode": completed.returncode,
            "phase": document.get("phase"),
            "phase_specific_ok": document.get("phase_specific_ok"),
            "failed": failed,
            "note": (
                "Inherited credential-gated failures remain cumulative failures; "
                "they never change Phase 5 phase_specific_ok."
            ),
        },
    )


def _foundation_contract() -> dict[str, Any]:
    failures: list[str] = []
    detail: dict[str, Any] = {"fixture": str(FIXTURE.relative_to(REPO_ROOT))}
    if not FIXTURE.is_file():
        return _check(
            "foundation_discovery_contract",
            False,
            {"failures": ["vendored Foundation fixture missing"]},
        )
    fixture_hash = _sha256(FIXTURE)
    detail["fixture_sha256"] = fixture_hash
    if fixture_hash != FOUNDATION_FIXTURE_SHA256:
        failures.append("Foundation fixture checksum is not pinned to the golden")
    try:
        from livepeer_roboflow.capabilities import (
            FoundationSearchResponse,
            registry_from_foundation,
        )

        response = FoundationSearchResponse.model_validate_json(
            FIXTURE.read_text(encoding="utf-8")
        )
        registry = registry_from_foundation(
            response,
            base_url="https://discover.livepeer.example",
            environ={},
        )
    except Exception as exc:  # noqa: BLE001 - gate records schema defects
        failures.append(f"strict Foundation validation failed: {type(exc).__name__}")
        response = None
        registry = None
    if response is not None:
        if response.schema_version != "livepeer.discovery.search.v1":
            failures.append("Foundation search schema version mismatch")
        if response.catalog.sha256 != FOUNDATION_CATALOG_SHA256:
            failures.append("Foundation catalog content hash mismatch")
        if not response.results:
            failures.append("Foundation fixture has no reviewed result")
        elif (
            not GUIDE_FIXTURE.is_file()
            or _sha256(GUIDE_FIXTURE)
            != response.results[0].interface.guide.sha256
        ):
            failures.append("Foundation guide content does not match its pinned hash")
    if registry is not None:
        entry = registry.entries[0] if registry.entries else None
        if entry is None:
            failures.append("Foundation fixture normalized to no entries")
        else:
            if entry.providers != ("endpoint", "gateway_sdk"):
                failures.append("Foundation access paths were not preserved")
            if not entry.api_profile_id or not entry.guide or not entry.provenance:
                failures.append("API profile/guide/provenance was lost")
            if not entry.availability.get("observed_at"):
                failures.append("availability freshness was lost")
            detail["api_profile_id"] = entry.api_profile_id
            detail["access_paths"] = list(entry.providers)
            detail["guide_sha256"] = entry.guide.get("sha256")

    canonical = (
        REPO_ROOT
        / "skills/livepeer-workflow-construction/references/provider-capabilities.md"
    )
    plugin = (
        REPO_ROOT
        / "plugins/livepeer-agent-media/skills/livepeer-workflow-construction"
        / "references/provider-capabilities.md"
    )
    if not canonical.is_file() or not plugin.is_file():
        failures.append("Foundation provider guide is missing")
    elif canonical.read_bytes() != plugin.read_bytes():
        failures.append("packaged Foundation provider guide is stale")
    else:
        guide_text = canonical.read_text(encoding="utf-8").lower()
        for marker in (
            "livepeer_foundation_discovery_url",
            "--foundation-url",
            "provenance",
            "gateway_sdk",
            "execution never switches",
        ):
            if marker not in guide_text:
                failures.append(f"Foundation provider guide missing {marker}")
    detail["failures"] = failures
    return _check("foundation_discovery_contract", not failures, detail)


def _foundation_source_contract() -> dict[str, Any]:
    """Verify the vendored consumer contract against its producer repo."""

    failures: list[str] = []
    detail: dict[str, Any] = {}
    pairs = (
        ("search fixture", FIXTURE, DISCOVERY_FIXTURE),
        ("streaming guide", GUIDE_FIXTURE, DISCOVERY_GUIDE),
    )
    for label, consumer, producer in pairs:
        if not consumer.is_file() or not producer.is_file():
            failures.append(f"{label} source or consumer copy is missing")
            continue
        consumer_hash = _sha256(consumer)
        producer_hash = _sha256(producer)
        detail[label] = {
            "consumer": _display_path(consumer),
            "producer": str(producer),
            "consumer_sha256": consumer_hash,
            "producer_sha256": producer_hash,
        }
        if consumer_hash != producer_hash or consumer.read_bytes() != producer.read_bytes():
            failures.append(f"{label} differs from discovery-service")

    if DISCOVERY_FIXTURE.is_file():
        try:
            from livepeer_roboflow.capabilities import FoundationSearchResponse

            producer_response = FoundationSearchResponse.model_validate_json(
                DISCOVERY_FIXTURE.read_text(encoding="utf-8")
            )
        except Exception as exc:  # noqa: BLE001 - gate records schema defects
            failures.append(
                "discovery-service search fixture fails kit strict validation: "
                f"{type(exc).__name__}"
            )
        else:
            resource_hashes: dict[str, str] = {}
            for result in producer_response.results:
                profile = result.interface
                slug = profile.guide.url.removeprefix("/v1/guides/").removesuffix(
                    ".md"
                )
                expected_prefix = (
                    f"/v1/interfaces/{profile.api_profile_id}/resources/"
                )
                for resource in profile.resources:
                    if not resource.url.startswith(expected_prefix):
                        failures.append(
                            f"resource URL escapes profile route: {resource.url}"
                        )
                    if resource.name == "guide.md":
                        source = (
                            DISCOVERY_ROOT
                            / "internal/catalog/guides"
                            / f"{slug}.md"
                        )
                    else:
                        source = (
                            DISCOVERY_ROOT
                            / "internal/catalog/resources"
                            / slug
                            / resource.name
                        )
                    if not source.is_file():
                        failures.append(f"missing discovery resource {source}")
                        continue
                    actual_hash = _sha256(source)
                    resource_hashes[
                        f"{profile.api_profile_id}/{resource.name}"
                    ] = actual_hash
                    if actual_hash != resource.sha256:
                        failures.append(
                            "discovery resource hash differs from search fixture: "
                            f"{profile.api_profile_id}/{resource.name}"
                        )
            detail["resource_hashes"] = resource_hashes

    catalog_source = DISCOVERY_ROOT / "internal/catalog/data/catalog.json"
    if not catalog_source.is_file():
        failures.append("discovery curated catalog source is missing")
    else:
        try:
            catalog_source_value = _mapping(
                json.loads(catalog_source.read_text(encoding="utf-8"))
            )
        except json.JSONDecodeError as exc:
            failures.append(f"discovery curated catalog JSON invalid: {exc}")
        else:
            interfaces = {
                str(item.get("apiProfileId") or ""): _mapping(item)
                for item in _sequence(catalog_source_value.get("interfaces"))
                if isinstance(item, Mapping)
            }
            gateway_profile_id = (
                "livepeer.video.live-transcode.gateway-ingest@1"
            )
            if gateway_profile_id not in interfaces:
                failures.append("gateway-ingest API profile is missing")
            all_profile_resource_hashes: dict[str, str] = {}
            for profile_id, profile in interfaces.items():
                guide_url = str(_mapping(profile.get("guide")).get("url") or "")
                slug = guide_url.removeprefix("/v1/guides/").removesuffix(
                    ".md"
                )
                guide = (
                    DISCOVERY_ROOT / "internal/catalog/guides" / f"{slug}.md"
                )
                resource_root = (
                    DISCOVERY_ROOT / "internal/catalog/resources" / slug
                )
                specs = [
                    path
                    for name in ("openapi.json", "asyncapi.json")
                    if (path := resource_root / name).is_file()
                ]
                expected = [
                    guide,
                    *specs,
                    resource_root / "SKILL.md",
                    resource_root / "mcp-resource.json",
                ]
                if len(specs) != 1 or any(not path.is_file() for path in expected):
                    failures.append(
                        f"profile resources incomplete for {profile_id}"
                    )
                    continue
                for path in expected:
                    all_profile_resource_hashes[
                        f"{profile_id}/{path.name}"
                    ] = _sha256(path)
            detail["all_profile_resource_hashes"] = (
                all_profile_resource_hashes
            )

            offerings = [
                _mapping(item)
                for item in _sequence(catalog_source_value.get("offerings"))
            ]
            gateway_offering = next(
                (
                    item
                    for item in offerings
                    if item.get("offeringId") == "gateway-ingest"
                ),
                None,
            )
            if gateway_offering is None:
                failures.append("gateway-ingest offering is missing")
            else:
                access_types = {
                    str(_mapping(item).get("type") or "")
                    for item in _sequence(gateway_offering.get("accessPaths"))
                }
                if access_types != {"gateway_sdk"}:
                    failures.append(
                        "gateway-ingest offering must reject endpoint access"
                    )
                expected_tuple = (
                    gateway_profile_id,
                    "video:transcode.live",
                    "gateway-ingest",
                    "live-session-gateway-ingest@v0",
                    "output_seconds",
                )
                bindings = [
                    _mapping(item)
                    for item in _sequence(
                        gateway_offering.get("networkBindings")
                    )
                ]
                tuples = {
                    (
                        str(item.get("apiProfileId") or ""),
                        str(item.get("capabilityId") or ""),
                        str(item.get("offeringId") or ""),
                        str(item.get("interactionMode") or ""),
                        str(_mapping(item.get("workUnit")).get("name") or ""),
                    )
                    for item in bindings
                }
                if tuples != {expected_tuple}:
                    failures.append(
                        "gateway-ingest execution tuple differs from roadmap"
                    )
                detail["gateway_ingest_tuple"] = list(expected_tuple)

    root_openapi = DISCOVERY_ROOT / "openapi/openapi.yaml"
    embedded_openapi = (
        DISCOVERY_ROOT / "internal/httpapi/openapi/openapi.yaml"
    )
    openapi_json = DISCOVERY_ROOT / "internal/httpapi/openapi/openapi.json"
    for path in (root_openapi, embedded_openapi, openapi_json):
        if not path.is_file():
            failures.append(f"missing discovery-service API contract {path}")
    if root_openapi.is_file() and embedded_openapi.is_file():
        if root_openapi.read_bytes() != embedded_openapi.read_bytes():
            failures.append("root and embedded discovery OpenAPI YAML differ")
        text = root_openapi.read_text(encoding="utf-8")
        for route in (
            "/v1/search:",
            "/v1/resolve:",
            "/v1/guides/{slug}:",
            "/v1/interfaces/{apiProfileId}/resources:",
            "/v1/interfaces/{apiProfileId}/resources/{resourceName}:",
        ):
            if route not in text:
                failures.append(f"discovery OpenAPI lacks {route.removesuffix(':')}")
    if openapi_json.is_file():
        try:
            document = _mapping(json.loads(openapi_json.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            failures.append(f"discovery OpenAPI JSON invalid: {exc}")
        else:
            paths = _mapping(document.get("paths"))
            for route in (
                "/v1/search",
                "/v1/resolve",
                "/v1/guides/{slug}",
                "/v1/interfaces/{apiProfileId}/resources",
                "/v1/interfaces/{apiProfileId}/resources/{resourceName}",
            ):
                if route not in paths:
                    failures.append(f"discovery OpenAPI JSON lacks {route}")

    if DISCOVERY_ROOT.is_dir():
        completed = subprocess.run(
            ["go", "test", "./..."],
            cwd=DISCOVERY_ROOT,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
        detail["go_test"] = {
            "returncode": completed.returncode,
            "stdout_tail": completed.stdout[-1500:],
            "stderr_tail": completed.stderr[-1500:],
        }
        if completed.returncode != 0:
            failures.append("discovery-service Go tests failed")
    else:
        failures.append("discovery-service repo is missing")
    detail["failures"] = failures
    return _check("foundation_producer_contract", not failures, detail)


def _decision006_contract() -> dict[str, Any]:
    """Enforce the deviation record and both same-change amendments."""

    failures: list[str] = []
    if not DECISION_006.is_file():
        failures.append("Decision 006 is missing")
        decision = ""
    else:
        decision = DECISION_006.read_text(encoding="utf-8").lower()
        for marker in (
            "context",
            "choice",
            "scheduling",
            "idempotency",
            "per-episode budgets",
            "t2",
            "t3",
            "governing text amended",
            "livepeer-agent-media-roadmap.md",
            "livepeer-agent-media-product-spec.md",
        ):
            if marker not in decision:
                failures.append(f"Decision 006 lacks {marker}")
    governing = (
        (
            ROADMAP,
            (
                "faceless channel engine",
                "recurring-production recipe",
                "scheduling",
                "idempotency",
                "per-episode budgets",
                "t2",
                "t3",
            ),
        ),
        (
            PRODUCT_SPEC,
            (
                "faceless channel engine remains unshipped",
                "typed recurring",
                "scheduling",
                "idempotency",
                "per-episode budgets",
                "repository-isolated evaluator",
            ),
        ),
    )
    for path, markers in governing:
        if not path.is_file():
            failures.append(f"missing governing document {path}")
            continue
        text = " ".join(path.read_text(encoding="utf-8").lower().split())
        for marker in markers:
            if marker not in text:
                failures.append(f"{path.name} lacks Decision 006 amendment {marker}")
    return _check(
        "decision_006_and_governing_amendments",
        not failures,
        {
            "decision": str(DECISION_006),
            "roadmap": str(ROADMAP),
            "product_spec": str(PRODUCT_SPEC),
            "failures": failures,
        },
    )


def _decision007_contract() -> dict[str, Any]:
    """Enforce the Phase 5 live-T2 decision and same-change amendments."""

    failures: list[str] = []
    if not DECISION_007.is_file():
        failures.append("Decision 007 is missing")
        decision = ""
    else:
        decision = DECISION_007.read_text(encoding="utf-8").lower()
        for marker in (
            "real-network ecosystem proof",
            "deployed service",
            "health",
            "search",
            "resolve",
            "every declared per-profile resource",
            "access-path-specific availability",
            "storyboard",
            "cost-confirmation boundary",
            "no external",
            "governing text amended",
            "livepeer-agent-media-roadmap.md",
            "livepeer-agent-media-product-spec.md",
        ):
            if marker not in decision:
                failures.append(f"Decision 007 lacks {marker}")

    governing = (
        (
            ROADMAP,
            "roadmap",
            (
                "phase 5 gate preserves all earlier gates and adds two fresh",
                "deployed foundation-operated discovery service",
                "every declared per-profile",
                "packaged storyboard block",
                "cost-confirmation boundary",
                "decision 007",
                "phase 5 gate (deployed",
            ),
        ),
        (
            PRODUCT_SPEC,
            "product spec",
            (
                "deployed foundation-operated service",
                "checksum-pinned per-profile",
                "access-path-specific",
                "bounded real-service storyboard block execution",
                "cost confirmation is never automated",
                "decision 007",
            ),
        ),
    )
    for path, label, markers in governing:
        if not path.is_file():
            failures.append(f"Decision 007 {label} amendment is missing")
            continue
        text = " ".join(path.read_text(encoding="utf-8").lower().split())
        for marker in markers:
            if marker not in text:
                failures.append(
                    f"Decision 007 {label} amendment lacks {marker}"
                )

    return _check(
        "decision_007_and_governing_amendments",
        not failures,
        {
            "decision": str(DECISION_007),
            "roadmap": str(ROADMAP),
            "product_spec": str(PRODUCT_SPEC),
            "failures": failures,
        },
    )


def _decision008_contract() -> dict[str, Any]:
    """Enforce fail-closed registry trust and last-known-good semantics."""

    failures: list[str] = []
    if not DECISION_008.is_file():
        failures.append("Decision 008 is missing")
        decision = ""
    else:
        decision = DECISION_008.read_text(encoding="utf-8").lower()
        for marker in (
            "fail closed on unverifiable registry signatures",
            "canonical signed bytes",
            "signer-binding",
            "last-known-good dataset",
            "unsupported, malformed, or",
            "injected verifier",
            "invalid-signature",
            "replay fixtures",
            "governing text amended",
            "livepeer-agent-media-roadmap.md",
            "livepeer-agent-media-product-spec.md",
        ):
            if marker not in decision:
                failures.append(f"Decision 008 lacks {marker}")

    governing = (
        (
            ROADMAP,
            "roadmap",
            (
                "signed registry sources fail closed",
                "preserve last-known-good data",
                "canonical signed bytes",
                "signer/key binding",
                "unverifiable gateway availability",
                "decision 008",
            ),
        ),
        (
            PRODUCT_SPEC,
            "product spec",
            (
                "normative canonical signed bytes",
                "ethereum signer",
                "authenticated ed25519 key",
                "unverifiable signatures fail closed",
                "preserves the last-known-good dataset",
                "unknown or stale",
                "decision 008",
            ),
        ),
    )
    for path, label, markers in governing:
        if not path.is_file():
            failures.append(f"Decision 008 {label} amendment is missing")
            continue
        text = " ".join(path.read_text(encoding="utf-8").lower().split())
        for marker in markers:
            if marker not in text:
                failures.append(
                    f"Decision 008 {label} amendment lacks {marker}"
                )
    return _check(
        "decision_008_and_governing_amendments",
        not failures,
        {
            "decision": str(DECISION_008),
            "roadmap": str(ROADMAP),
            "product_spec": str(PRODUCT_SPEC),
            "failures": failures,
        },
    )


def _walk_types(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        if isinstance(value.get("type"), str):
            yield value["type"]
        for child in value.values():
            yield from _walk_types(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_types(child)


def _storyboard_surface() -> dict[str, Any]:
    failures: list[str] = []
    module = REPO_ROOT / "roboflow_livepeer_blocks/storyboard.py"
    golden = REPO_ROOT / "example-workflows/storyboard-approved-recipe.json"
    index_path = REPO_ROOT / "example-workflows/index.json"
    manifest_path = (
        REPO_ROOT / "capability-manifests/storyboard-content-generation.json"
    )
    if not module.is_file():
        failures.append(f"missing {module.relative_to(REPO_ROOT)}")
    elif STORYBOARD_TYPE not in module.read_text(encoding="utf-8"):
        failures.append("Storyboard block no longer declares its block type")

    try:
        from roboflow_livepeer_blocks import load_blocks

        loaded_modules = {block.__module__ for block in load_blocks()}
        if "roboflow_livepeer_blocks.storyboard" in loaded_modules:
            failures.append("Storyboard block is still registered by load_blocks")
    except Exception as exc:  # noqa: BLE001
        failures.append(f"block registry loading failed: {type(exc).__name__}")
        loaded_modules = set()

    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        failures.append(f"golden index JSON invalid: {exc}")
        index = {}
    patterns = _sequence(_mapping(index).get("patterns"))
    if any(
        _mapping(item).get("id") == "storyboard-approved-recipe"
        for item in patterns
    ):
        failures.append("golden index still advertises storyboard-approved-recipe")
    if golden.exists():
        failures.append("Storyboard golden recipe is still shipped")
    if manifest_path.exists():
        failures.append("Storyboard capability manifest is still shipped")

    return _check(
        "storyboard_quarantined_surface",
        not failures,
        {
            "block_type": STORYBOARD_TYPE,
            "registered_modules": sorted(loaded_modules),
            "golden_present": golden.exists(),
            "manifest_present": manifest_path.exists(),
            "failures": failures,
        },
    )


def _installed_storyboard_surface() -> dict[str, Any]:
    """Phase 9 quarantines Storyboard from shipped plugin artifacts."""

    result = _storyboard_surface()
    return {
        **result,
        "name": "installed_storyboard_artifact_quarantined",
    }


def _release_preparation() -> dict[str, Any]:
    failures: list[str] = []
    plan_path = RELEASE_ROOT / "publication-plan.json"
    if not plan_path.is_file():
        return _check(
            "release_preparation",
            False,
            {"failures": ["publication-plan.json missing"]},
        )
    try:
        plan = _mapping(json.loads(plan_path.read_text(encoding="utf-8")))
    except json.JSONDecodeError as exc:
        return _check("release_preparation", False, {"failures": [str(exc)]})
    if plan.get("schema_version") != "livepeer.publication_plan.v1":
        failures.append("publication plan schema_version invalid")
    if plan.get("external_actions_performed") is not False:
        failures.append("publication plan claims an external action")
    if plan.get("approval_required") is not True:
        failures.append("publication plan removed approval boundary")
    if plan.get("final_product_name_selected") is not False:
        failures.append("publication plan selected the final product name")
    channels = [_mapping(row) for row in _sequence(plan.get("channels"))]
    ids = {str(row.get("id") or "") for row in channels}
    if ids != PUBLICATION_CHANNELS:
        failures.append(f"publication channels differ: {sorted(ids)}")
    for row in channels:
        channel = str(row.get("id") or "unknown")
        if (
            row.get("status") != "prepared"
            or row.get("published") is not False
            or row.get("approval_required") is not True
        ):
            failures.append(f"{channel}: unsafe publication state")
        draft = REPO_ROOT / str(row.get("draft") or "")
        if not draft.is_file() or draft.stat().st_size < 100:
            failures.append(f"{channel}: publication draft missing or empty")

    opencode = RELEASE_ROOT / "opencode-provider.json"
    if opencode.is_file():
        value = _mapping(json.loads(opencode.read_text(encoding="utf-8")))
        routes = [_mapping(row) for row in _sequence(value.get("route_candidates"))]
        paths = {str(row.get("path") or "") for row in routes}
        if {
            "/v1/audio/transcriptions",
            "/v1/chat/completions",
            "/v1/embeddings",
            "/v1/images/generations",
            "/v1/audio/speech",
        } - paths:
            failures.append("OpenCode draft lacks required concrete route candidates")
        if value.get("published") is not False:
            failures.append("OpenCode draft claims publication")
        if value.get("submission_ready") is not False:
            failures.append("OpenCode draft claims submission readiness")
        endpoint = _mapping(value.get("endpoint"))
        if endpoint.get("base_url_environment") != "LIVEPEER_OPEN_CLEARINGHOUSE_URL":
            failures.append("OpenCode endpoint base URL env differs from kit execution")
        if (
            endpoint.get("api_key_environment")
            != "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
        ):
            failures.append("OpenCode API key env differs from kit execution")
        for route in routes:
            status = route.get("verification_status")
            if status not in {
                "foundation_profile_present",
                "requires_foundation_profile_verification",
            }:
                failures.append(
                    f"OpenCode route {route.get('path')}: invalid verification status"
                )
            if (
                status == "foundation_profile_present"
                and not str(route.get("api_profile_id") or "")
            ):
                failures.append(
                    f"OpenCode route {route.get('path')}: verified without API profile"
                )

    return _check(
        "release_preparation",
        not failures,
        {"channels": sorted(ids), "failures": failures},
    )


def _ecosystem_deferrals() -> dict[str, Any]:
    failures: list[str] = []
    assessment_path = RELEASE_ROOT / "mcp-trigger-assessment.json"
    deferral_path = RELEASE_ROOT / "faceless-channel-engine-deferral.md"
    if not assessment_path.is_file():
        failures.append("MCP trigger assessment missing")
        assessment: Mapping[str, Any] = {}
    else:
        assessment = _mapping(
            json.loads(assessment_path.read_text(encoding="utf-8"))
        )
    if (
        assessment.get("trigger_met") is not False
        or assessment.get("implementation_added") is not False
    ):
        failures.append("MCP remains deferred only when no trigger is evidenced")
    forbidden_mcp = [
        path
        for path in (
            REPO_ROOT / "livepeer_media_mcp",
            REPO_ROOT / "livepeer-media-mcp",
            REPO_ROOT / "plugins/livepeer-media-mcp",
        )
        if path.exists()
    ]
    if forbidden_mcp:
        failures.append("MCP implementation exists without trigger evidence")
    if not deferral_path.is_file():
        failures.append("Faceless Channel Engine conditional deferral missing")
    else:
        text = deferral_path.read_text(encoding="utf-8").lower()
        for marker in ("t2", "t3", "scheduling", "storyboard", "approval"):
            if marker not in text:
                failures.append(f"Faceless deferral missing trigger {marker}")
    forbidden_skills = [
        path
        for path in (
            REPO_ROOT / "skills/faceless-channel-engine",
            REPO_ROOT
            / "plugins/livepeer-agent-media/skills/faceless-channel-engine",
        )
        if path.exists()
    ]
    if forbidden_skills:
        failures.append("Faceless Channel Engine skill exists before its triggers")
    return _check(
        "ecosystem_trigger_boundaries",
        not failures,
        {
            "mcp_trigger_met": assessment.get("trigger_met"),
            "forbidden_mcp": [str(path) for path in forbidden_mcp],
            "forbidden_skills": [str(path) for path in forbidden_skills],
            "failures": failures,
        },
    )


def _validate_evidence(value: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if value.get("schema_version") != "livepeer.phase5_evidence.v1":
        failures.append("invalid schema_version")
    if value.get("evidence_kind") != "ecosystem_preparation":
        failures.append("invalid evidence_kind")
    if value.get("status") != "passed" or value.get("secret_free") is not True:
        failures.append("evidence must be passed and secret_free")
    foundation = _mapping(value.get("foundation"))
    if (
        foundation.get("fixture_sha256") != FOUNDATION_FIXTURE_SHA256
        or foundation.get("catalog_sha256") != FOUNDATION_CATALOG_SHA256
        or foundation.get("strict_validation_passed") is not True
        or set(_sequence(foundation.get("access_paths")))
        != {"endpoint", "gateway_sdk"}
        or foundation.get("provenance_and_freshness_present") is not True
    ):
        failures.append("Foundation evidence contract failed")
    storyboard = _mapping(value.get("storyboard"))
    if (
        storyboard.get("status") != "quarantined"
        or storyboard.get("default_registered") is not False
        or storyboard.get("catalog_advertised") is not False
        or storyboard.get("golden_pattern_shipped") is not False
        or storyboard.get("capability_manifest_shipped") is not False
    ):
        failures.append("Storyboard quarantine evidence contract failed")
    release = _mapping(value.get("release"))
    if (
        set(_sequence(release.get("channels"))) != PUBLICATION_CHANNELS
        or release.get("all_drafts_prepared") is not True
        or release.get("external_actions_performed") is not False
        or release.get("approval_required") is not True
        or release.get("final_product_name_selected") is not False
    ):
        failures.append("release preparation evidence contract failed")
    mcp = _mapping(value.get("mcp"))
    if (
        mcp.get("trigger_met") is not False
        or mcp.get("implementation_added") is not False
    ):
        failures.append("MCP deferral evidence contract failed")
    faceless = _mapping(value.get("faceless_channel_engine"))
    if (
        faceless.get("status") != "conditionally_deferred"
        or faceless.get("skill_added") is not False
        or not isinstance(faceless.get("trigger_count"), int)
        or faceless.get("trigger_count") < 1
    ):
        failures.append("Faceless deferral evidence contract failed")
    return failures


def _evidence_contract() -> dict[str, Any]:
    if not EVIDENCE.is_file():
        return _check(
            "phase_5_evidence",
            False,
            {"failures": ["ecosystem-preparation.json missing"]},
        )
    try:
        value = _mapping(json.loads(EVIDENCE.read_text(encoding="utf-8")))
    except json.JSONDecodeError as exc:
        return _check("phase_5_evidence", False, {"failures": [str(exc)]})
    failures = _validate_evidence(value)
    if value.get("example") is True:
        failures.append("example evidence cannot satisfy the gate")
    return _check(
        "phase_5_evidence",
        not failures,
        {"path": _display_path(EVIDENCE), "failures": failures},
    )


def _valid_sha256(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _public_evidence_url(value: Any) -> bool:
    parsed = urlsplit(str(value or ""))
    host = str(parsed.hostname or "").lower()
    return (
        parsed.scheme == "https"
        and bool(host)
        and host not in {"localhost", "127.0.0.1", "::1"}
        and not host.endswith(".example")
        and not host.endswith(".invalid")
        and not host.endswith(".test")
    )


def _validate_foundation_live_evidence(value: Mapping[str, Any]) -> list[str]:
    failures: list[str] = []
    if value.get("schema_version") != "livepeer.phase5_foundation_live_e2e.v1":
        failures.append("invalid Foundation live schema_version")
    if value.get("status") != "passed" or value.get("secret_free") is not True:
        failures.append("Foundation live evidence must be passed and secret_free")
    if value.get("operator") != "Livepeer Foundation":
        failures.append("Foundation live evidence operator is not Livepeer Foundation")
    approval_reference = str(
        value.get("deployment_approval_reference") or ""
    ).strip()
    if (
        len(approval_reference) < 8
        or "example" in approval_reference.lower()
        or "placeholder" in approval_reference.lower()
        or "replace" in approval_reference.lower()
    ):
        failures.append("Foundation deployment approval reference is missing")
    if not _public_evidence_url(value.get("base_url")):
        failures.append("Foundation live evidence requires a deployed public HTTPS URL")
    requests = _mapping(value.get("requests"))
    required_requests = {
        "health": ("/healthz", None),
        "search": ("/v1/search", "livepeer.discovery.search.v1"),
        "resolve": ("/v1/resolve", "livepeer.discovery.resolve.v1"),
        "freshness": ("/v1/discovery/freshness", None),
    }
    for name, (path, schema_version) in required_requests.items():
        item = _mapping(requests.get(name))
        if item.get("path") != path or item.get("status_code") != 200:
            failures.append(f"Foundation live {name} request did not pass")
        if schema_version and item.get("schema_version") != schema_version:
            failures.append(f"Foundation live {name} schema version mismatch")
        if not _valid_sha256(item.get("response_sha256")):
            failures.append(f"Foundation live {name} response hash missing")
    if set(_sequence(value.get("resolved_access_paths"))) != {
        "endpoint",
        "gateway_sdk",
    }:
        failures.append("Foundation live resolve did not cover both access paths")
    if (
        value.get("expected_catalog_sha256") != FOUNDATION_CATALOG_SHA256
        or value.get("catalog_sha256") != FOUNDATION_CATALOG_SHA256
    ):
        failures.append("Foundation live catalog is not the current pinned catalog")

    profiles = {
        str(item)
        for item in _sequence(value.get("catalog_profile_ids"))
        if str(item)
    }
    resources = [_mapping(item) for item in _sequence(value.get("resources"))]
    declared_count = value.get("declared_resource_count")
    if not profiles or not resources:
        failures.append("Foundation live evidence has no profiles/resources")
    if declared_count != len(resources):
        failures.append("Foundation live resource count is incomplete")
    if value.get("all_declared_resources_verified") is not True:
        failures.append("Foundation live resources are not all verified")
    seen_resources: set[tuple[str, str, str]] = set()
    covered_profiles: set[str] = set()
    for resource in resources:
        profile = str(resource.get("api_profile_id") or "")
        kind = str(resource.get("kind") or "")
        url = str(resource.get("url") or "")
        key = (profile, kind, url)
        if not profile or not kind or not _public_evidence_url(url):
            failures.append("Foundation live resource identity/URL invalid")
            continue
        if key in seen_resources:
            failures.append(f"Foundation live resource duplicated: {key}")
        seen_resources.add(key)
        covered_profiles.add(profile)
        declared = resource.get("declared_sha256")
        fetched = resource.get("fetched_sha256")
        if not _valid_sha256(declared) or declared != fetched:
            failures.append(f"Foundation live resource hash mismatch: {key}")
        if resource.get("status_code") != 200:
            failures.append(f"Foundation live resource fetch failed: {key}")
    if profiles != covered_profiles:
        failures.append("Foundation live resources do not cover every catalog profile")

    freshness = _mapping(value.get("dynamic_freshness"))
    age_ms = freshness.get("age_ms")
    max_age_ms = freshness.get("max_age_ms")
    if (
        freshness.get("populated") is not True
        or freshness.get("dynamic_overlay_observed") is not True
        or freshness.get("path_specific_availability_verified") is not True
        or not isinstance(freshness.get("capability_count"), int)
        or freshness.get("capability_count") < 1
        or not isinstance(age_ms, int)
        or not isinstance(max_age_ms, int)
        or age_ms < 0
        or max_age_ms <= 0
        or age_ms > max_age_ms
    ):
        failures.append("Foundation dynamic freshness/path availability proof failed")
    return failures


def _phase5_live_t2_evidence() -> dict[str, Any]:
    failures: list[str] = []
    detail: dict[str, Any] = {}
    contracts = (
        (
            "foundation",
            FOUNDATION_LIVE_EVIDENCE,
            _validate_foundation_live_evidence,
        ),
    )
    for name, path, validator in contracts:
        if not path.is_file():
            failures.append(f"missing authoritative Phase 5 T2 evidence: {path.name}")
            continue
        try:
            value = _mapping(json.loads(path.read_text(encoding="utf-8")))
        except json.JSONDecodeError as exc:
            failures.append(f"{path.name}: invalid JSON: {exc}")
            continue
        item_failures = validator(value)
        if value.get("example") is True:
            item_failures.append("example evidence cannot satisfy Phase 5 T2")
        failures.extend(f"{name}: {failure}" for failure in item_failures)
        detail[name] = {
            "path": _display_path(path),
            "failures": item_failures,
        }
    detail["failures"] = failures
    return _check("phase_5_live_t2", not failures, detail)


def _orientation_freshness() -> dict[str, Any]:
    required = {
        WORKSPACE_ROOT / "AGENTS.md": (
            "phase 5",
            "foundation discovery",
            "storyboard",
        ),
        WORKSPACE_ROOT / "CLAUDE.md": (
            "phase 5",
            "foundation discovery",
            "storyboard",
        ),
        REPO_ROOT / "AGENTS.md": (
            "phase 5",
            "foundation discovery",
            "storyboard",
        ),
        REPO_ROOT / "CLAUDE.md": (
            "phase 5",
            "foundation discovery",
            "storyboard",
        ),
    }
    failures: list[str] = []
    for path, markers in required.items():
        if not path.is_file():
            failures.append(f"missing orientation file {path}")
            continue
        text = path.read_text(encoding="utf-8", errors="replace").lower()
        for marker in markers:
            if marker not in text:
                failures.append(f"{path}: missing {marker}")
        if "mcp" not in text or "defer" not in text:
            failures.append(f"{path}: MCP trigger status is stale")
    return _check(
        "phase_5_orientation_freshness",
        not failures,
        {"files": [str(path) for path in required], "failures": failures},
    )


def _secret_scan() -> dict[str, Any]:
    findings: list[str] = []
    paths = [
        *sorted(RELEASE_ROOT.rglob("*")),
        *sorted((GATE_DIR / "evidence").glob("*.json")),
    ]
    for path in paths:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(f"{path.relative_to(REPO_ROOT)}:{pattern.pattern}")
    return _check("phase_5_secret_scan", not findings, {"findings": findings})


def _run_focused_tests() -> dict[str, Any]:
    targets = [
        "tests/test_foundation_discovery.py",
        "tests/test_phase5_gate.py",
        "tests/test_phase5_live_evidence_producers.py",
    ]
    if (REPO_ROOT / "tests/test_storyboard_block.py").is_file():
        targets.append("tests/test_storyboard_block.py")
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *targets],
        cwd=REPO_ROOT,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    return _check(
        "phase_5_focused_tests",
        completed.returncode == 0,
        {
            "command": [sys.executable, "-m", "pytest", "-q", *targets],
            "returncode": completed.returncode,
            "stdout_tail": completed.stdout[-2000:],
            "stderr_tail": completed.stderr[-2000:],
        },
    )


def _run_gate() -> dict[str, Any]:
    inherited = [_phase4_regression()]
    phase_specific = [
        _run_focused_tests(),
        _foundation_contract(),
        _foundation_source_contract(),
        _decision006_contract(),
        _decision007_contract(),
        _decision008_contract(),
        _storyboard_surface(),
        _installed_storyboard_surface(),
        _release_preparation(),
        _ecosystem_deferrals(),
        _evidence_contract(),
        _phase5_live_t2_evidence(),
        _orientation_freshness(),
        _secret_scan(),
    ]
    inherited_ok = all(check.get("ok") is True for check in inherited)
    phase_specific_ok = all(
        check.get("ok") is True for check in phase_specific
    )
    return {
        "schema_version": "livepeer.phase_gate.v1",
        "phase": 5,
        "ok": inherited_ok and phase_specific_ok,
        "cumulative_ok": inherited_ok and phase_specific_ok,
        "inherited_ok": inherited_ok,
        "phase_specific_ok": phase_specific_ok,
        "checks": inherited + phase_specific,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.parse_args()
    try:
        result = _run_gate()
    except Exception as exc:  # noqa: BLE001 - gate must remain JSON-assertable
        result = {
            "schema_version": "livepeer.phase_gate.v1",
            "phase": 5,
            "ok": False,
            "cumulative_ok": False,
            "inherited_ok": False,
            "phase_specific_ok": False,
            "checks": [
                _check(
                    "gate_internal_error",
                    False,
                    {"type": type(exc).__name__, "message": str(exc)},
                )
            ],
        }
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
