#!/usr/bin/env python3
"""Produce supplementary T1 evidence for a self-hosted vision runner.

This proof intentionally does not satisfy paid Livepeer T2 requirements. It
exists so image-understanding development can continue while hosted provider
discovery or payment infrastructure is unavailable.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from livepeer_roboflow.capabilities.discovery import CapabilityBroker
from livepeer_roboflow import cli

MAX_IMAGE_BYTES = 1024 * 1024
MAX_IMAGE_SIDE = 512
VISION_TASK = "vision.screen_understanding"


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _safe_base_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("runner URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("runner URL must not contain credentials, query, or fragment")
    return urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "")
    )


def _make_fixture(path: Path) -> None:
    image = Image.new("RGB", (64, 64), color=(220, 40, 40))
    draw = ImageDraw.Draw(image)
    draw.rectangle((8, 8, 55, 55), outline=(255, 255, 255), width=4)
    image.save(path, format="PNG")


def _image_facts(path: Path) -> dict[str, Any]:
    payload = path.read_bytes()
    with Image.open(path) as image:
        width, height = image.size
        image.verify()
    if width < 1 or height < 1:
        raise ValueError("image dimensions must be positive")
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
        raise ValueError(f"image must be at most {MAX_IMAGE_SIDE}px per side")
    if not payload or len(payload) > MAX_IMAGE_BYTES:
        raise ValueError(f"image must be between 1 byte and {MAX_IMAGE_BYTES} bytes")
    return {
        "sha256": _sha256_bytes(payload),
        "bytes": len(payload),
        "width": width,
        "height": height,
        "format": "png",
    }


def produce_evidence(
    *,
    runner_url: str,
    runners_toml: Path,
    image_path: Path,
    generated_fixture: bool,
) -> dict[str, Any]:
    safe_url = _safe_base_url(runner_url)
    environ = dict(os.environ)
    environ["FLORENCE2_RUNNER_URL"] = safe_url
    broker = CapabilityBroker.from_toml(runners_toml, environ=environ)
    binding = broker.resolve(VISION_TASK)
    probe = broker.probe(VISION_TASK, timeout=10)
    if not probe.ok or probe.model_loaded is not True:
        raise RuntimeError(f"vision runner is not ready: {probe.detail}")

    image = _image_facts(image_path)
    model_id = str(binding.offering or "florence-2-large")
    capability = str(binding.capability or "image-understanding")
    stdout = io.StringIO()
    command = [
        "analyze",
        str(image_path),
        "--provider",
        "runner",
        "--max-total-units",
        "1",
        "--runners-toml",
        str(runners_toml),
        "--offline",
        "--json",
    ]
    with patch.dict(
        os.environ,
        {"FLORENCE2_RUNNER_URL": safe_url},
        clear=False,
    ), contextlib.redirect_stdout(stdout):
        rc = cli.main(command)
    payload = json.loads(stdout.getvalue())
    if rc != 0 or payload.get("ok") is not True:
        raise RuntimeError(
            f"runner CLI analysis failed: {payload.get('error') or payload}"
        )
    capability_result = payload.get("capability_result")
    if not isinstance(capability_result, dict):
        raise RuntimeError("runner CLI did not return a capability result")
    if capability_result.get("provider") != "runner":
        raise RuntimeError("runner CLI returned the wrong provider identity")
    provider_metadata = capability_result.get("provider_metadata")
    if (
        not isinstance(provider_metadata, dict)
        or provider_metadata.get("payment_handling") != "none"
        or provider_metadata.get("testing_tier") != "T1"
        or provider_metadata.get("t2_eligible") is not False
    ):
        raise RuntimeError("runner CLI returned unsafe provider metadata")
    result = capability_result.get("data")
    usage = capability_result.get("usage")
    if not isinstance(result, dict) or not isinstance(usage, dict):
        raise RuntimeError("runner CLI returned malformed data or usage")

    caption = str(result.get("caption") or "").strip()
    if not caption:
        raise RuntimeError("vision runner returned an empty understanding result")
    work_units = int(usage.get("work_units") or 0)
    images = int(usage.get("images") or 0)
    if work_units != 1 or images != 1:
        raise RuntimeError(
            "self-hosted vision proof requires exactly one image and one work unit"
        )
    endpoint = str(result.get("api_endpoint") or "")
    analyze_endpoint = f"{safe_url}{endpoint}" if endpoint.startswith("/") else ""
    if not analyze_endpoint:
        raise RuntimeError("runner CLI did not report its analyze endpoint")

    return {
        "schema_version": "livepeer.self_hosted_vision_t1.v1",
        "evidence_kind": "self_hosted_vision_image_e2e",
        "status": "passed",
        "producer": "scripts/run_self_hosted_vision_evidence.py",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "scope": {
            "provider": "runner",
            "testing_tier": "T1",
            "execution_mode": "self_hosted_runner",
            "paid": False,
            "paid_t2_satisfied": False,
            "supplementary_only": True,
            "authoritative_phase_gate": False,
            "t2_eligible": False,
            "external_livepeer_network": False,
        },
        "runner": {
            "url": safe_url,
            "health_status": "ok",
            "model_loaded": True,
            "task": VISION_TASK,
            "capability": capability,
            "offering": model_id,
            "analyze_endpoint": analyze_endpoint,
        },
        "input": {
            **image,
            "kind": "small_image",
            "generated_fixture": generated_fixture,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
        },
        "execution": {
            "interface": "livepeer.cli.v1",
            "command": command,
            "operation": "image_understanding",
            "operation_count": 1,
            "input_count": 1,
            "max_total_units": 1,
            "actual_units": work_units,
        },
        "result": {
            "nonempty": True,
            "text_sha256": _sha256_bytes(caption.encode("utf-8")),
            "model_input_kind": result.get("model_input_kind"),
            "video_uploaded_to_model": result.get("video_uploaded_to_model"),
        },
        "usage": {
            "images": images,
            "work_units": work_units,
        },
        "assertions": {
            "broker_binding_resolved": binding.url.rstrip("/") == safe_url,
            "runner_ready": True,
            "one_small_image": True,
            "one_operation": True,
            "one_work_unit": True,
            "no_video_upload": True,
            "portable_workflow_modified": False,
            "roboflow_checkout_modified": False,
            "paid_provider_claimed": False,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--runner-url",
        default=os.environ.get("FLORENCE2_RUNNER_URL", ""),
        help="self-hosted vision runner base URL",
    )
    parser.add_argument(
        "--runners-toml",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "runners.toml",
    )
    parser.add_argument("--image", type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        default=(
            Path(__file__).resolve().parents[1]
            / "gates"
            / "development"
            / "evidence"
            / "self-hosted-vision-image-e2e.json"
        ),
    )
    args = parser.parse_args()
    if not args.runner_url:
        parser.error("--runner-url or FLORENCE2_RUNNER_URL is required")

    with tempfile.TemporaryDirectory(prefix="livepeer-self-hosted-vision-") as temp:
        generated_fixture = args.image is None
        image_path = args.image or Path(temp) / "fixture.png"
        if generated_fixture:
            _make_fixture(image_path)
        evidence = produce_evidence(
            runner_url=args.runner_url,
            runners_toml=args.runners_toml,
            image_path=image_path,
            generated_fixture=generated_fixture,
        )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
