#!/usr/bin/env python3
"""Produce bounded Phase 5 evidence against an approved Foundation deployment.

The phase gate never invokes this producer. A human-approved deployment URL
must be supplied twice (target and expected value) so a typo cannot redirect
the proof to an arbitrary host.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urljoin, urlsplit

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from livepeer_roboflow.capabilities import (  # noqa: E402
    FoundationResolveResponse,
    FoundationSearchResponse,
)

DEFAULT_OUTPUT = (
    REPO_ROOT / "gates/phase-5/evidence/foundation-live-e2e.json"
)
CURRENT_CATALOG_FIXTURE = (
    REPO_ROOT / "gates/phase-5/fixtures/foundation-search-response.json"
)
SCHEMA_VERSION = "livepeer.phase5_foundation_live_e2e.v1"
OPERATOR = "Livepeer Foundation"
_PLACEHOLDER_SUFFIXES = (".example", ".invalid", ".test")


class EvidenceError(RuntimeError):
    """The approved deployment did not satisfy the evidence contract."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalized_base_url(value: str) -> str:
    parsed = urlsplit(str(value).strip().rstrip("/"))
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise EvidenceError("base URL must be an absolute credential-free URL")
    return parsed.geturl().rstrip("/")


def _validate_target(
    base_url: str,
    expected_base_url: str,
    *,
    allow_local: bool = False,
) -> str:
    target = _normalized_base_url(base_url)
    expected = _normalized_base_url(expected_base_url)
    if target != expected:
        raise EvidenceError("target does not equal the approved expected base URL")
    parsed = urlsplit(target)
    host = str(parsed.hostname or "").lower()
    if not allow_local:
        if parsed.scheme != "https":
            raise EvidenceError("live Foundation evidence requires HTTPS")
        if (
            host in {"localhost", "127.0.0.1", "::1"}
            or host.endswith(_PLACEHOLDER_SUFFIXES)
        ):
            raise EvidenceError("placeholder and local Foundation hosts are refused")
    return target


def _request(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    payload: Mapping[str, Any] | None = None,
) -> tuple[int, bytes, Mapping[str, Any]]:
    response = client.request(method, path, json=payload)
    raw = response.content
    try:
        decoded = response.json()
    except ValueError as exc:
        raise EvidenceError(f"{method} {path} returned invalid JSON") from exc
    if not isinstance(decoded, Mapping):
        raise EvidenceError(f"{method} {path} returned non-object JSON")
    if response.status_code != 200:
        raise EvidenceError(
            f"{method} {path} returned HTTP {response.status_code}"
        )
    return response.status_code, raw, decoded


def _resource_url(base_url: str, raw_url: str) -> str:
    absolute = urljoin(base_url + "/", raw_url)
    base = urlsplit(base_url)
    parsed = urlsplit(absolute)
    if (
        parsed.scheme != base.scheme
        or parsed.netloc != base.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise EvidenceError(f"resource URL escapes approved deployment: {raw_url}")
    return absolute


def _assert_secret_free(value: Mapping[str, Any]) -> None:
    encoded = json.dumps(value, sort_keys=True).lower()
    if re.search(r'"(?:api_key|authorization|token|secret)"\s*:', encoded):
        raise EvidenceError("evidence contains a secret-shaped field")
    if "bearer " in encoded or "-----begin " in encoded:
        raise EvidenceError("evidence contains credential-shaped content")


def _current_catalog_sha256() -> str:
    try:
        fixture = json.loads(CURRENT_CATALOG_FIXTURE.read_text(encoding="utf-8"))
        digest = fixture["catalog"]["sha256"]
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise EvidenceError("current pinned Foundation catalog is unreadable") from exc
    if re.fullmatch(r"[0-9a-f]{64}", str(digest)) is None:
        raise EvidenceError("current pinned Foundation catalog hash is invalid")
    return str(digest)


def build_evidence(
    *,
    base_url: str,
    expected_base_url: str,
    deployment_approval_reference: str,
    timeout_seconds: float = 10.0,
    max_freshness_age_ms: int = 3_600_000,
    allow_local: bool = False,
) -> dict[str, Any]:
    """Run all approved requests and return secret-free evidence."""

    target = _validate_target(
        base_url,
        expected_base_url,
        allow_local=allow_local,
    )
    approval = str(deployment_approval_reference).strip()
    if (
        len(approval) < 8
        or "placeholder" in approval.lower()
        or "example" in approval.lower()
        or "replace" in approval.lower()
    ):
        raise EvidenceError("a non-placeholder deployment approval reference is required")
    if not 0 < timeout_seconds <= 30:
        raise EvidenceError("timeout_seconds must be in (0, 30]")
    if max_freshness_age_ms <= 0:
        raise EvidenceError("max_freshness_age_ms must be positive")
    expected_catalog_sha256 = _current_catalog_sha256()

    request_evidence: dict[str, Any] = {}
    with httpx.Client(
        base_url=target,
        timeout=timeout_seconds,
        follow_redirects=False,
        headers={"Accept": "application/json"},
    ) as client:
        status, raw, _health = _request(client, "GET", "/healthz")
        request_evidence["health"] = {
            "path": "/healthz",
            "status_code": status,
            "response_sha256": _sha256(raw),
        }

        status, search_raw, search_json = _request(client, "GET", "/v1/search")
        try:
            search = FoundationSearchResponse.model_validate(search_json)
        except Exception as exc:  # noqa: BLE001 - preserve strict producer failure
            raise EvidenceError("search response failed the kit contract") from exc
        request_evidence["search"] = {
            "path": "/v1/search",
            "status_code": status,
            "schema_version": search.schema_version,
            "response_sha256": _sha256(search_raw),
        }
        if not search.results:
            raise EvidenceError("Foundation search returned no profiles")
        if search.catalog.sha256 != expected_catalog_sha256:
            raise EvidenceError(
                "deployed Foundation catalog does not match the current pinned catalog"
            )

        profiles: dict[str, Any] = {}
        for result in search.results:
            profiles[result.interface.api_profile_id] = result.interface

        resources: list[dict[str, Any]] = []
        for profile_id, profile in sorted(profiles.items()):
            list_path = f"/v1/interfaces/{profile_id}/resources"
            _status, _list_raw, listed = _request(client, "GET", list_path)
            listed_resources = listed.get("resources")
            if not isinstance(listed_resources, list):
                raise EvidenceError(f"{list_path} omitted resources")
            listed_by_name = {
                str(item.get("name") or ""): item
                for item in listed_resources
                if isinstance(item, Mapping)
            }
            if set(listed_by_name) != {item.name for item in profile.resources}:
                raise EvidenceError(
                    f"{list_path} differs from search resource declarations"
                )
            for declared in profile.resources:
                listed_item = listed_by_name[declared.name]
                if (
                    listed_item.get("sha256") != declared.sha256
                    or listed_item.get("url") != declared.url
                    or listed_item.get("kind") != declared.kind
                ):
                    raise EvidenceError(
                        f"{profile_id}/{declared.name} declaration drifted"
                    )
                absolute = _resource_url(target, declared.url)
                response = client.get(absolute)
                if response.status_code != 200:
                    raise EvidenceError(
                        f"resource {profile_id}/{declared.name} returned "
                        f"HTTP {response.status_code}"
                    )
                fetched_hash = _sha256(response.content)
                if fetched_hash != declared.sha256:
                    raise EvidenceError(
                        f"resource hash mismatch for {profile_id}/{declared.name}"
                    )
                resources.append(
                    {
                        "api_profile_id": profile_id,
                        "name": declared.name,
                        "kind": declared.kind,
                        "url": absolute,
                        "status_code": response.status_code,
                        "declared_sha256": declared.sha256,
                        "fetched_sha256": fetched_hash,
                    }
                )

        resolve_result = next(
            (
                result
                for result in search.results
                if {"endpoint", "gateway_sdk"}
                <= {path.type for path in result.offering.access_paths}
            ),
            None,
        )
        if resolve_result is None:
            raise EvidenceError("no reviewed offering supports both access paths")
        resolve_bodies: list[bytes] = []
        resolve_calls: list[dict[str, Any]] = []
        for access_path in ("endpoint", "gateway_sdk"):
            payload = {
                "apiProfileId": resolve_result.interface.api_profile_id,
                "offeringId": resolve_result.offering.offering_id,
                "accessPath": access_path,
                "constraints": {},
            }
            status, raw, decoded = _request(
                client,
                "POST",
                "/v1/resolve",
                payload=payload,
            )
            try:
                resolved = FoundationResolveResponse.model_validate(decoded)
            except Exception as exc:  # noqa: BLE001
                raise EvidenceError("resolve response failed the kit contract") from exc
            if (
                resolved.api_profile.api_profile_id != payload["apiProfileId"]
                or resolved.offering.offering_id != payload["offeringId"]
                or resolved.access.type != access_path
            ):
                raise EvidenceError("resolve response changed the requested selection")
            resolve_bodies.append(raw)
            resolve_calls.append(
                {
                    "access_path": access_path,
                    "status_code": status,
                    "response_sha256": _sha256(raw),
                }
            )
        request_evidence["resolve"] = {
            "path": "/v1/resolve",
            "status_code": 200,
            "schema_version": "livepeer.discovery.resolve.v1",
            "response_sha256": _sha256(b"\n".join(resolve_bodies)),
            "calls": resolve_calls,
        }

        status, freshness_raw, freshness = _request(
            client,
            "GET",
            "/v1/discovery/freshness",
        )
        request_evidence["freshness"] = {
            "path": "/v1/discovery/freshness",
            "status_code": status,
            "response_sha256": _sha256(freshness_raw),
        }

    populated = freshness.get("populated") is True
    age_ms = freshness.get("ageMs")
    capability_count = freshness.get("capabilityCount")
    if not isinstance(age_ms, int) or not isinstance(capability_count, int):
        raise EvidenceError(
            "freshness response lacks integer age/capability counts"
        )
    target_paths = {
        path.type: path
        for path in resolve_result.offering.access_paths
        if path.type in {"endpoint", "gateway_sdk"}
    }
    path_specific = all(
        path.availability.source and path.availability.route_count >= 0
        for path in target_paths.values()
    ) and len(target_paths) == 2
    dynamic_overlay = populated and any(
        path.type == "gateway_sdk"
        and path.availability.source == "store.registry_manifest"
        and path.availability.observed_at is not None
        and path.availability.status in {"observed", "not_observed", "stale"}
        for result in search.results
        for path in result.offering.access_paths
    )
    if (
        not populated
        or age_ms < 0
        or age_ms > max_freshness_age_ms
        or capability_count < 1
        or not path_specific
        or not dynamic_overlay
    ):
        raise EvidenceError("deployed dynamic freshness evidence is incomplete or stale")

    evidence = {
        "schema_version": SCHEMA_VERSION,
        "status": "passed",
        "observed_at": _utc_now(),
        "base_url": target,
        "operator": OPERATOR,
        "deployment_approval_reference": approval,
        "expected_catalog_sha256": expected_catalog_sha256,
        "catalog_sha256": search.catalog.sha256,
        "requests": request_evidence,
        "resolved_access_paths": ["endpoint", "gateway_sdk"],
        "catalog_profile_ids": sorted(profiles),
        "declared_resource_count": len(resources),
        "all_declared_resources_verified": True,
        "resources": resources,
        "dynamic_freshness": {
            "populated": True,
            "capability_count": capability_count,
            "age_ms": age_ms,
            "max_age_ms": max_freshness_age_ms,
            "dynamic_overlay_observed": True,
            "path_specific_availability_verified": True,
        },
        "secret_free": True,
    }
    _assert_secret_free(evidence)
    return evidence


def _write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        delete=False,
    ) as handle:
        temporary = Path(handle.name)
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--expected-base-url", required=True)
    parser.add_argument("--deployment-approval-reference", required=True)
    parser.add_argument("--timeout-seconds", type=float, default=10.0)
    parser.add_argument("--max-freshness-age-ms", type=int, default=3_600_000)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    try:
        evidence = build_evidence(
            base_url=args.base_url,
            expected_base_url=args.expected_base_url,
            deployment_approval_reference=args.deployment_approval_reference,
            timeout_seconds=args.timeout_seconds,
            max_freshness_age_ms=args.max_freshness_age_ms,
        )
        _write_json_atomic(args.output.resolve(), evidence)
    except (EvidenceError, httpx.HTTPError, OSError) as exc:
        sys.stderr.write(f"Phase 5 Foundation evidence failed: {exc}\n")
        return 1
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "output": str(args.output.resolve()),
                "catalog_sha256": evidence["catalog_sha256"],
                "resource_count": evidence["declared_resource_count"],
            },
            sort_keys=True,
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
