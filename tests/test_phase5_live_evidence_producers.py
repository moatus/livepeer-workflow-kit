"""Local-only tests for the explicit Phase 5 live evidence producers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator, Mapping

import pytest

from scripts import run_phase5_foundation_live_evidence as foundation

ROOT = Path(__file__).resolve().parents[1]
DISCOVERY_ROOT = ROOT.parent / "discovery-service"


def test_foundation_producer_direct_help_from_uninstalled_checkout() -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/run_phase5_foundation_live_evidence.py",
            "--help",
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": ""},
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "Produce bounded Phase 5 evidence" in completed.stdout


@contextmanager
def _server(handler: type[BaseHTTPRequestHandler]) -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _foundation_handler() -> type[BaseHTTPRequestHandler]:
    fixture = json.loads(
        (
            ROOT / "gates/phase-5/fixtures/foundation-search-response.json"
        ).read_text(encoding="utf-8")
    )
    result = fixture["results"][0]
    endpoint = result["offering"]["accessPaths"][0]
    endpoint["availability"] = {
        "status": "recently_observed",
        "observedAt": "2026-07-19T22:00:00Z",
        "source": "open_clearinghouse",
        "stale": False,
        "routeCount": 1,
    }
    gateway = result["offering"]["accessPaths"][1]
    gateway["availability"] = {
        "status": "observed",
        "observedAt": "2026-07-19T22:00:00Z",
        "source": "store.registry_manifest",
        "stale": False,
        "routeCount": 1,
    }
    profile = result["interface"]
    profile_id = profile["apiProfileId"]
    resource_bodies: dict[str, bytes] = {}
    for resource in profile["resources"]:
        if resource["name"] == "guide.md":
            source = (
                DISCOVERY_ROOT
                / "internal/catalog/guides/streaming-transcription.md"
            )
        else:
            source = (
                DISCOVERY_ROOT
                / "internal/catalog/resources/streaming-transcription"
                / resource["name"]
            )
        resource_bodies[resource["url"]] = source.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: Any) -> None:
            return

        def _json(self, value: Mapping[str, Any]) -> None:
            body = json.dumps(value, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 - stdlib handler contract
            if self.path == "/healthz":
                self._json({"status": "ok"})
            elif self.path == "/v1/search":
                self._json(fixture)
            elif self.path == "/v1/discovery/freshness":
                self._json(
                    {
                        "populated": True,
                        "ageMs": 10,
                        "capabilityCount": 2,
                    }
                )
            elif self.path == f"/v1/interfaces/{profile_id}/resources":
                self._json(
                    {
                        "schemaVersion": "livepeer.discovery.profile_resources.v1",
                        "apiProfileId": profile_id,
                        "resources": profile["resources"],
                    }
                )
            elif self.path in resource_bodies:
                body = resource_bodies[self.path]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_error(404)

        def do_POST(self) -> None:  # noqa: N802 - stdlib handler contract
            if self.path != "/v1/resolve":
                self.send_error(404)
                return
            size = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(size))
            selected = next(
                path
                for path in result["offering"]["accessPaths"]
                if path["type"] == request["accessPath"]
            )
            self._json(
                {
                    "schemaVersion": "livepeer.discovery.resolve.v1",
                    "catalog": fixture["catalog"],
                    "interface": profile,
                    "offering": result["offering"],
                    "networkBinding": result["networkBinding"],
                    "access": selected,
                    "constraints": request.get("constraints", {}),
                    "routing": "delegated_to_provider",
                    "availabilityNote": "local fixture",
                }
            )
    return Handler


def test_foundation_producer_exercises_local_contract_and_all_resources() -> None:
    with _server(_foundation_handler()) as base_url:
        evidence = foundation.build_evidence(
            base_url=base_url,
            expected_base_url=base_url,
            deployment_approval_reference="deploy-approval-123",
            timeout_seconds=2,
            max_freshness_age_ms=1_000,
            allow_local=True,
        )

    assert evidence["operator"] == "Livepeer Foundation"
    assert evidence["expected_catalog_sha256"] == evidence["catalog_sha256"]
    assert evidence["resolved_access_paths"] == ["endpoint", "gateway_sdk"]
    assert evidence["declared_resource_count"] == 4
    assert evidence["all_declared_resources_verified"] is True
    assert evidence["dynamic_freshness"]["dynamic_overlay_observed"] is True
    assert evidence["dynamic_freshness"]["capability_count"] == 2
    assert all(
        item["declared_sha256"] == item["fetched_sha256"]
        for item in evidence["resources"]
    )


def test_foundation_producer_refuses_placeholder_or_unapproved_target() -> None:
    with pytest.raises(foundation.EvidenceError, match="placeholder"):
        foundation._validate_target(
            "https://discovery.example",
            "https://discovery.example",
        )
    with pytest.raises(foundation.EvidenceError, match="does not equal"):
        foundation._validate_target(
            "https://discovery.livepeer.org",
            "https://approved.livepeer.org",
        )


def test_foundation_producer_rejects_catalog_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stale = tmp_path / "foundation-search-response.json"
    stale.write_text(
        json.dumps({"catalog": {"sha256": "0" * 64}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(foundation, "CURRENT_CATALOG_FIXTURE", stale)
    with _server(_foundation_handler()) as base_url:
        with pytest.raises(foundation.EvidenceError, match="current pinned catalog"):
            foundation.build_evidence(
                base_url=base_url,
                expected_base_url=base_url,
                deployment_approval_reference="deploy-approval-123",
                timeout_seconds=2,
                max_freshness_age_ms=1_000,
                allow_local=True,
            )
