"""Graph templates + eject tooling.

Templates are scaffolds that materialize into ordinary Roboflow workflow JSON with a source
map; eject turns a workflow pack into an editable, fully-expanded ``workflow.json`` plus a
``workflow.sourcemap.json``. See ``BUILD_PLAN`` §8 and the spec "Graph Templates".
"""

from __future__ import annotations

from .eject import (
    SOURCEMAP_SCHEMA_VERSION,
    annotate_workflow,
    eject_pack,
    eject_workflow,
    expand_pack_templates,
)
from .registry import (
    SCREEN_UNDERSTANDING_PATH,
    STREAM_TRANSCRIPTION_PATH,
    TEMPLATES,
    GraphTemplate,
    TemplateStep,
    expand_template,
    get_template,
)

__all__ = [
    "TEMPLATES",
    "GraphTemplate",
    "TemplateStep",
    "expand_template",
    "get_template",
    "STREAM_TRANSCRIPTION_PATH",
    "SCREEN_UNDERSTANDING_PATH",
    "eject_workflow",
    "eject_pack",
    "annotate_workflow",
    "expand_pack_templates",
    "SOURCEMAP_SCHEMA_VERSION",
]
