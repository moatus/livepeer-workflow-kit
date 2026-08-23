"""Run a Livepeer workflow with stock Roboflow InferencePipeline.

This is a host-side example. Keep provider credentials and runtime limits in
Python or the CLI environment, never in workflow JSON.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from inference import InferencePipeline

from livepeer_roboflow.block_catalog import livepeer_runtime_init_parameters
from livepeer_roboflow.inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from livepeer_roboflow.runtime import close_runtime_sync, create_livepeer_runtime


def stream_with_livepeer_runtime(
    *,
    workflow_path: str | Path,
    source: str,
    provider: str,
    max_price_wei: int | None = None,
    operation_timeout_seconds: float = 5.0,
) -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    workflow = json.loads(Path(workflow_path).read_text(encoding="utf-8"))
    runtime = create_livepeer_runtime(
        provider=provider,
        max_price_wei=max_price_wei,
        timeout_seconds=None,
        operation_timeout_seconds=operation_timeout_seconds,
        execution_mode="pipeline",
    )

    def on_prediction(prediction: Any, video_frame: Any) -> None:
        print(json.dumps({"prediction": prediction}, default=str))

    try:
        pipeline = InferencePipeline.init_with_workflow(
            video_reference=source,
            workflow_specification=workflow,
            image_input_name="image",
            video_metadata_input_name="video_metadata",
            workflow_init_parameters=livepeer_runtime_init_parameters(runtime),
            on_prediction=on_prediction,
            serialize_results=True,
        )
        pipeline.start()
        pipeline.join()
    finally:
        close_runtime_sync(runtime)
