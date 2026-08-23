"""Minimal stock-Inference environment for Livepeer workflow execution.

The published ``inference`` distribution includes many optional local model
families.  Livepeer Agent Media uses its stock Workflow engine and plugin
loading, but routes model work to Livepeer providers; importing CUDA,
Transformers, PEFT, or local model implementations is unnecessary.  These
defaults keep the installed distribution vanilla while selecting its supported
workflow-only mode.  Explicit operator environment values always win.
"""

from __future__ import annotations

import os
from typing import Optional

DEFAULT_WORKFLOWS_PLUGIN = "roboflow_livepeer_blocks"

OPTIONAL_MODEL_FLAGS = (
    "USE_INFERENCE_MODELS",
    "CORE_MODELS_ENABLED",
    "PALIGEMMA_ENABLED",
    "FLORENCE2_ENABLED",
    "QWEN_2_5_ENABLED",
    "QWEN_3_ENABLED",
    "QWEN_3_5_ENABLED",
    "SMOLVLM2_ENABLED",
    "DEPTH_ESTIMATION_ENABLED",
    "MOONDREAM2_ENABLED",
    "GLM_OCR_ENABLED",
    "CORE_MODEL_SAM_ENABLED",
    "CORE_MODEL_SAM2_ENABLED",
    "CORE_MODEL_SAM3_ENABLED",
    "CORE_MODEL_CLIP_ENABLED",
    "CORE_MODEL_PE_ENABLED",
    "CORE_MODEL_GAZE_ENABLED",
    "CORE_MODEL_DOCTR_ENABLED",
    "CORE_MODEL_EASYOCR_ENABLED",
    "CORE_MODEL_TROCR_ENABLED",
    "CORE_MODEL_PPOCR_ENABLED",
    "CORE_MODEL_GROUNDINGDINO_ENABLED",
    "CORE_MODEL_YOLO_WORLD_ENABLED",
    "SAM3_3D_OBJECTS_ENABLED",
)


def configure_workflow_only_inference(
    *,
    plugin: Optional[str] = DEFAULT_WORKFLOWS_PLUGIN,
) -> None:
    """Select stock Workflow/plugin execution before importing ``inference``.

    The stock distribution reads these values while its workflow modules are
    imported, so public CLI validation and execution must establish them at
    the boundary rather than requiring undocumented shell staging.
    """

    os.environ.setdefault("WORKFLOWS_PLUGIN_ONLY_CORE", "true")
    configured_plugins: list[str] = []
    for raw_item in os.environ.get("WORKFLOWS_PLUGINS", "").split(","):
        item = raw_item.strip()
        if item and item not in configured_plugins:
            configured_plugins.append(item)
    if plugin is None:
        configured_plugins = [
            item for item in configured_plugins if item != DEFAULT_WORKFLOWS_PLUGIN
        ]
    else:
        requested_plugin = plugin.strip()
        if requested_plugin and requested_plugin not in configured_plugins:
            configured_plugins.append(requested_plugin)
    if configured_plugins:
        os.environ["WORKFLOWS_PLUGINS"] = ",".join(configured_plugins)
    else:
        os.environ.pop("WORKFLOWS_PLUGINS", None)
    # Validation and graph compilation are local product prerequisites, not
    # an occasion for stock Inference to query release metadata.
    os.environ["DISABLE_VERSION_CHECK"] = "True"
    for name in OPTIONAL_MODEL_FLAGS:
        os.environ.setdefault(name, "False")


__all__ = [
    "DEFAULT_WORKFLOWS_PLUGIN",
    "OPTIONAL_MODEL_FLAGS",
    "configure_workflow_only_inference",
]
