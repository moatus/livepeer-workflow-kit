#!/usr/bin/env python3
"""Run one frame through installed stock Roboflow and a self-hosted vision runner.

Invoke this script with an environment that has the released ``inference``
distribution and the current kit wheel installed. ``PYTHONPATH`` must be unset.
The script never starts a model container and never claims paid/T2 coverage.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WORKFLOW = REPO_ROOT / "example-workflows" / "screen-understanding.json"
DEFAULT_EVIDENCE = (
    REPO_ROOT
    / "gates"
    / "development"
    / "evidence"
    / "self-hosted-vision-stock-workflow-e2e.json"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _module_path(module: Any) -> Path:
    value = getattr(module, "__file__", "")
    if not value:
        raise RuntimeError(f"{module!r} has no import path")
    return Path(value).resolve()


def _require_installed(module: Any, label: str) -> Path:
    path = _module_path(module)
    if "site-packages" not in path.parts:
        raise RuntimeError(f"{label} must import from installed site-packages: {path}")
    return path


def _make_one_frame_video(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=160x120:r=1",
            "-frames:v",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-y",
            str(path),
        ],
        check=True,
    )


def produce(
    *,
    workflow_path: Path,
    runner_url: str,
) -> dict[str, Any]:
    if os.environ.get("PYTHONPATH"):
        raise RuntimeError("PYTHONPATH must be unset for installed-stock proof")
    if not runner_url.startswith(("http://", "https://")):
        raise RuntimeError("FLORENCE2_RUNNER_URL must be an absolute HTTP(S) URL")

    os.environ["WORKFLOWS_PLUGINS"] = "roboflow_livepeer_blocks"
    os.environ["WORKFLOWS_PLUGIN_ONLY_CORE"] = "true"
    os.environ["FLORENCE2_RUNNER_URL"] = runner_url.rstrip("/")
    os.environ["LIVEPEER_VISION_BACKEND"] = "remote"
    os.environ.setdefault("LIVEPEER_VISION_CAPABILITY", "florence-2")
    os.environ.setdefault("LIVEPEER_VISION_OFFERING", "florence-2-large")

    from inference import InferencePipeline
    import inference
    import roboflow_livepeer_blocks

    inference_path = _require_installed(inference, "inference")
    plugin_path = _require_installed(
        roboflow_livepeer_blocks,
        "roboflow_livepeer_blocks",
    )
    workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    outputs: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="livepeer-stock-runner-") as directory:
        fixture = Path(directory) / "one-frame.mp4"
        _make_one_frame_video(fixture)

        def _on_prediction(result: Any, frame: Any) -> None:
            del frame
            outputs.append(dict(result))

        pipeline = InferencePipeline.init_with_workflow(
            video_reference=str(fixture),
            workflow_specification=workflow,
            workflows_parameters={
                "session_id": "self-hosted-stock-workflow",
                "provider": "runner",
            },
            on_prediction=_on_prediction,
            max_fps=1,
        )
        pipeline.start()
        pipeline.join()
        fixture_sha = _sha256(fixture)

    if len(outputs) != 1:
        raise RuntimeError(f"expected one stock-pipeline output, got {len(outputs)}")
    output = outputs[0]
    result = output.get("result")
    usage = output.get("usage")
    if not isinstance(result, dict) or not isinstance(usage, dict):
        raise RuntimeError("stock workflow returned malformed result/usage")
    data = result.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("stock workflow returned malformed capability data")
    caption = str(data.get("caption") or "").strip()
    if (
        output.get("status") != "completed"
        or result.get("provider") != "runner"
        or usage.get("work_units") != 1
        or data.get("model_input_kind") != "image"
        or data.get("video_uploaded_to_model") is not False
        or not caption
    ):
        raise RuntimeError("stock workflow did not satisfy bounded runner contract")

    return {
        "schema_version": "livepeer.self_hosted_stock_workflow_t1.v1",
        "evidence_kind": "self_hosted_vision_stock_workflow_e2e",
        "status": "passed",
        "producer": "scripts/run_self_hosted_stock_workflow_evidence.py",
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "scope": {
            "provider": "runner",
            "testing_tier": "T1",
            "paid": False,
            "t2_eligible": False,
            "authoritative_phase_gate": False,
            "external_livepeer_network": False,
        },
        "environment": {
            "python": sys.version.split()[0],
            "inference_distribution": importlib.metadata.version("inference"),
            "inference_module": str(inference_path),
            "plugin_distribution": importlib.metadata.version(
                "roboflow-livepeer-blocks"
            ),
            "plugin_module": str(plugin_path),
            "pythonpath_unset": True,
            "roboflow_checkout_on_sys_path": False,
        },
        "workflow": {
            "path": "example-workflows/screen-understanding.json",
            "sha256": _sha256(workflow_path),
            "portable_image_input": True,
            "source_blocks": 0,
            "audio_capture_blocks": 0,
        },
        "input": {
            "kind": "one_frame_video_fixture",
            "sha256": fixture_sha,
            "decoded_frames": 1,
            "width": 160,
            "height": 120,
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
        },
        "execution": {
            "interface": "inference.InferencePipeline",
            "outputs": 1,
            "provider": "runner",
            "status": "completed",
            "work_units": 1,
        },
        "result": {
            "nonempty": True,
            "text_sha256": hashlib.sha256(caption.encode("utf-8")).hexdigest(),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workflow", type=Path, default=DEFAULT_WORKFLOW)
    parser.add_argument(
        "--runner-url",
        default=os.environ.get("FLORENCE2_RUNNER_URL", ""),
    )
    parser.add_argument("--evidence-path", type=Path, default=DEFAULT_EVIDENCE)
    args = parser.parse_args()
    evidence = produce(
        workflow_path=args.workflow.resolve(),
        runner_url=args.runner_url,
    )
    args.evidence_path.parent.mkdir(parents=True, exist_ok=True)
    args.evidence_path.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(evidence, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
