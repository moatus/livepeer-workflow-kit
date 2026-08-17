"""Golden workflow catalog and deterministic materialization.

The catalog contains ordinary, source-agnostic Roboflow workflow JSON.  Media
source resolution and audio transcription recipes are metadata consumed by
the session runtime and CLI; they are never expanded into source or audio
capture blocks inside portable workflow graphs.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from roboflow_livepeer_blocks.authoring import validate_workflow_dict

from .resources import asset_path

PathLike = Union[str, Path]

GOLDEN_INDEX_SCHEMA_VERSION = "livepeer.golden_workflow_index.v1"
GOLDEN_SOURCE_MAP_SCHEMA_VERSION = "livepeer.golden_workflow_sourcemap.v1"
DEFAULT_GOLDEN_INDEX = "example-workflows/index.json"

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_PORTABLE_BLOCK_MARKERS = (
    "audio",
    "media_source",
    "mediasource",
    "pcm16",
    "rtmp",
    "screen_slide",
    "screenslide",
    "transcript",
    "vdo_ninja",
    "vdoninja",
)


class GoldenWorkflowError(ValueError):
    """Raised when a golden catalog entry or workflow is invalid."""


@dataclass(frozen=True)
class GoldenWorkflowSpec:
    """Machine-readable description of a named golden workflow pattern."""

    pattern_id: str
    version: str
    title: str
    description: str
    workflow_path: str
    sha256: str
    canonical_source: Optional[str]
    production_path: Optional[str]
    audiences: tuple[str, ...]
    tags: tuple[str, ...]
    runtime_recipe: Mapping[str, Any]
    step_source_map: Mapping[str, Mapping[str, str]]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable public catalog record."""

        result: dict[str, Any] = {
            "id": self.pattern_id,
            "version": self.version,
            "title": self.title,
            "description": self.description,
            "workflow_path": self.workflow_path,
            "sha256": self.sha256,
            "audiences": list(self.audiences),
            "tags": list(self.tags),
            "runtime_recipe": deepcopy(dict(self.runtime_recipe)),
            "source_map": {"steps": deepcopy(dict(self.step_source_map))},
        }
        if self.canonical_source is not None:
            result["canonical_source"] = self.canonical_source
        if self.production_path is not None:
            result["production_path"] = self.production_path
        return result


@dataclass(frozen=True)
class GoldenWorkflowBuild:
    """A validated golden workflow plus its deterministic provenance."""

    spec: GoldenWorkflowSpec
    workflow: Mapping[str, Any]
    workflow_bytes: bytes
    sha256: str
    source_map: Mapping[str, Any]
    output_path: Optional[Path] = None
    source_map_path: Optional[Path] = None

    def to_dict(self, *, include_workflow: bool = True) -> dict[str, Any]:
        """Return stable JSON data suitable for an agent-facing CLI response."""

        result: dict[str, Any] = {
            "pattern": self.spec.to_dict(),
            "sha256": self.sha256,
            "source_map": deepcopy(dict(self.source_map)),
        }
        if include_workflow:
            result["workflow"] = deepcopy(dict(self.workflow))
        if self.output_path is not None:
            result["output_path"] = str(self.output_path)
        if self.source_map_path is not None:
            result["source_map_path"] = str(self.source_map_path)
        return result


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _required_string(value: Any, *, field: str, pattern_id: str = "<index>") -> str:
    if not isinstance(value, str) or not value.strip():
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} must include non-empty string field {field!r}"
        )
    return value


def _optional_asset(value: Any, *, field: str, pattern_id: str) -> Optional[str]:
    if value is None:
        return None
    path = _required_string(value, field=field, pattern_id=pattern_id)
    try:
        asset_path(path, required=True)
    except (FileNotFoundError, ValueError) as error:
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} has invalid {field}: {error}"
        ) from error
    return path


def validate_portable_workflow(workflow: Mapping[str, Any]) -> None:
    """Validate the stock-Roboflow graph and reject runtime-owned media work.

    Portable graphs consume ``WorkflowImage``/``WorkflowVideoMetadata`` plus
    ordinary parameters.  Source adapters and audio/transcription stay in the
    supervised runtime or direct CLI helpers.
    """

    validate_workflow_dict(workflow)

    forbidden_inputs: list[str] = []
    for workflow_input in workflow.get("inputs", []):
        name = str(workflow_input.get("name", "")).lower()
        if (
            name == "source"
            or name.startswith("source_")
            or name.endswith("_source")
            or "audio" in name
        ):
            forbidden_inputs.append(name)

    forbidden_steps: list[str] = []
    for step in workflow.get("steps", []):
        block_type = str(step.get("type", "")).lower()
        if any(marker in block_type for marker in _FORBIDDEN_PORTABLE_BLOCK_MARKERS):
            forbidden_steps.append(str(step.get("type", "")))

    if forbidden_inputs or forbidden_steps:
        detail: list[str] = []
        if forbidden_inputs:
            detail.append(f"runtime-owned inputs: {sorted(forbidden_inputs)}")
        if forbidden_steps:
            detail.append(f"runtime-owned block types: {sorted(forbidden_steps)}")
        raise GoldenWorkflowError(
            "portable workflow must not contain media-source/audio capture or "
            "transcription graph surfaces; " + "; ".join(detail)
        )


def _load_workflow(spec: GoldenWorkflowSpec) -> tuple[dict[str, Any], bytes]:
    workflow_path = asset_path(spec.workflow_path, required=True)
    raw = workflow_path.read_bytes()
    actual_sha256 = _sha256(raw)
    if actual_sha256 != spec.sha256:
        raise GoldenWorkflowError(
            f"golden pattern {spec.pattern_id!r} checksum mismatch for "
            f"{spec.workflow_path!r}: expected {spec.sha256}, got {actual_sha256}"
        )
    try:
        workflow = json.loads(raw)
    except json.JSONDecodeError as error:
        raise GoldenWorkflowError(
            f"golden pattern {spec.pattern_id!r} has invalid workflow JSON: {error}"
        ) from error
    if not isinstance(workflow, dict):
        raise GoldenWorkflowError(
            f"golden pattern {spec.pattern_id!r} workflow must contain a JSON object"
        )
    try:
        validate_portable_workflow(workflow)
    except (ValueError, TypeError) as error:
        raise GoldenWorkflowError(
            f"golden pattern {spec.pattern_id!r} is not a portable workflow: {error}"
        ) from error
    return workflow, raw


def _validate_linked_copy(spec: GoldenWorkflowSpec, linked_path: str, raw: bytes) -> None:
    linked = asset_path(linked_path, required=True).read_bytes()
    if linked != raw:
        raise GoldenWorkflowError(
            f"golden pattern {spec.pattern_id!r} is not byte-identical to linked "
            f"workflow {linked_path!r}"
        )


def _parse_spec(raw: Mapping[str, Any]) -> GoldenWorkflowSpec:
    pattern_id = _required_string(raw.get("id"), field="id")
    sha256 = _required_string(raw.get("sha256"), field="sha256", pattern_id=pattern_id)
    if not _SHA256.fullmatch(sha256):
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} sha256 must be 64 lowercase hex characters"
        )
    workflow_path = _required_string(
        raw.get("workflow_path"), field="workflow_path", pattern_id=pattern_id
    )
    try:
        asset_path(workflow_path, required=True)
    except (FileNotFoundError, ValueError) as error:
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} has invalid workflow_path: {error}"
        ) from error

    audiences = raw.get("audiences", [])
    tags = raw.get("tags", [])
    runtime_recipe = raw.get("runtime_recipe", {})
    source_map = raw.get("source_map", {})
    step_source_map = source_map.get("steps") if isinstance(source_map, Mapping) else None
    if not isinstance(audiences, list) or not all(
        isinstance(item, str) and item for item in audiences
    ):
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} audiences must be a list of strings"
        )
    if not isinstance(tags, list) or not all(isinstance(item, str) and item for item in tags):
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} tags must be a list of strings"
        )
    if not isinstance(runtime_recipe, Mapping):
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} runtime_recipe must be an object"
        )
    if not isinstance(step_source_map, Mapping):
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} source_map.steps must be an object"
        )

    spec = GoldenWorkflowSpec(
        pattern_id=pattern_id,
        version=_required_string(
            raw.get("version"), field="version", pattern_id=pattern_id
        ),
        title=_required_string(raw.get("title"), field="title", pattern_id=pattern_id),
        description=_required_string(
            raw.get("description"), field="description", pattern_id=pattern_id
        ),
        workflow_path=workflow_path,
        sha256=sha256,
        canonical_source=_optional_asset(
            raw.get("canonical_source"),
            field="canonical_source",
            pattern_id=pattern_id,
        ),
        production_path=_optional_asset(
            raw.get("production_path"),
            field="production_path",
            pattern_id=pattern_id,
        ),
        audiences=tuple(audiences),
        tags=tuple(tags),
        runtime_recipe=deepcopy(dict(runtime_recipe)),
        step_source_map=deepcopy(dict(step_source_map)),
    )

    workflow, workflow_bytes = _load_workflow(spec)
    steps_by_name = {str(step["name"]): step for step in workflow["steps"]}
    if set(spec.step_source_map) != set(steps_by_name):
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} source map must cover every workflow step; "
            f"expected {sorted(steps_by_name)}, got {sorted(spec.step_source_map)}"
        )
    for name, entry in spec.step_source_map.items():
        if not isinstance(entry, Mapping) or not entry.get("role") or not entry.get("source"):
            raise GoldenWorkflowError(
                f"golden pattern {pattern_id!r} source map entry {name!r} "
                "must include role and source"
            )
        if entry["source"] != steps_by_name[name]["type"]:
            raise GoldenWorkflowError(
                f"golden pattern {pattern_id!r} source map entry {name!r} "
                f"must identify block type {steps_by_name[name]['type']!r}"
            )

    audio_recipe = spec.runtime_recipe.get("audio")
    if isinstance(audio_recipe, Mapping) and audio_recipe.get("workflow_graph") is not False:
        raise GoldenWorkflowError(
            f"golden pattern {pattern_id!r} audio recipe must declare workflow_graph=false"
        )
    for linked_path in (spec.canonical_source, spec.production_path):
        if linked_path is not None:
            _validate_linked_copy(spec, linked_path, workflow_bytes)
    return spec


def load_golden_index(index_path: Optional[PathLike] = None) -> tuple[GoldenWorkflowSpec, ...]:
    """Load and validate the bundled golden workflow index."""

    path = Path(index_path) if index_path is not None else asset_path(
        DEFAULT_GOLDEN_INDEX, required=True
    )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise GoldenWorkflowError(
            f"could not load golden workflow index {path}: {error}"
        ) from error
    if not isinstance(raw, Mapping):
        raise GoldenWorkflowError("golden workflow index must contain a JSON object")
    if raw.get("schema_version") != GOLDEN_INDEX_SCHEMA_VERSION:
        raise GoldenWorkflowError(
            "golden workflow index schema_version must be "
            f"{GOLDEN_INDEX_SCHEMA_VERSION!r}"
        )
    patterns = raw.get("patterns")
    if not isinstance(patterns, list) or not patterns:
        raise GoldenWorkflowError("golden workflow index must contain non-empty patterns")
    if not all(isinstance(item, Mapping) for item in patterns):
        raise GoldenWorkflowError("every golden workflow pattern must be an object")

    specs = tuple(_parse_spec(item) for item in patterns)
    ids = [spec.pattern_id for spec in specs]
    if len(ids) != len(set(ids)):
        raise GoldenWorkflowError("golden workflow pattern ids must be unique")
    return tuple(sorted(specs, key=lambda item: item.pattern_id))


def list_golden_workflows(
    *,
    audience: Optional[str] = None,
    tags: Sequence[str] = (),
) -> tuple[GoldenWorkflowSpec, ...]:
    """List golden patterns, optionally filtering by audience and all tags."""

    requested_tags = set(tags)
    return tuple(
        spec
        for spec in load_golden_index()
        if (audience is None or audience in spec.audiences)
        and requested_tags.issubset(spec.tags)
    )


def get_golden_workflow(pattern_id: str) -> GoldenWorkflowSpec:
    """Return one named golden pattern or raise an actionable error."""

    for spec in load_golden_index():
        if spec.pattern_id == pattern_id:
            return spec
    available = ", ".join(spec.pattern_id for spec in load_golden_index())
    raise GoldenWorkflowError(
        f"unknown golden workflow {pattern_id!r}; available patterns: {available}"
    )


def build_golden_workflow(pattern_id: str) -> GoldenWorkflowBuild:
    """Build one named pattern in memory with checksum and source map."""

    spec = get_golden_workflow(pattern_id)
    workflow, workflow_bytes = _load_workflow(spec)
    source_map: dict[str, Any] = {
        "schema_version": GOLDEN_SOURCE_MAP_SCHEMA_VERSION,
        "index_schema_version": GOLDEN_INDEX_SCHEMA_VERSION,
        "pattern_id": spec.pattern_id,
        "pattern_version": spec.version,
        "workflow_sha256": spec.sha256,
        "workflow_source": spec.workflow_path,
        "steps": deepcopy(dict(spec.step_source_map)),
        "runtime_recipe": deepcopy(dict(spec.runtime_recipe)),
    }
    if spec.canonical_source is not None:
        source_map["canonical_source"] = spec.canonical_source
    if spec.production_path is not None:
        source_map["production_path"] = spec.production_path
    return GoldenWorkflowBuild(
        spec=spec,
        workflow=deepcopy(workflow),
        workflow_bytes=workflow_bytes,
        sha256=spec.sha256,
        source_map=source_map,
    )


def materialize_golden_workflow(
    pattern_id: str,
    output_path: PathLike,
    *,
    source_map_path: Optional[PathLike] = None,
) -> GoldenWorkflowBuild:
    """Write a named golden and deterministic source map to caller paths."""

    build = build_golden_workflow(pattern_id)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(build.workflow_bytes)

    source_output = (
        Path(source_map_path)
        if source_map_path is not None
        else output.with_name(f"{output.stem}.sourcemap.json")
    )
    source_output.parent.mkdir(parents=True, exist_ok=True)
    source_output.write_text(
        json.dumps(build.source_map, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return replace(
        build,
        output_path=output.resolve(),
        source_map_path=source_output.resolve(),
    )


__all__ = [
    "DEFAULT_GOLDEN_INDEX",
    "GOLDEN_INDEX_SCHEMA_VERSION",
    "GOLDEN_SOURCE_MAP_SCHEMA_VERSION",
    "GoldenWorkflowBuild",
    "GoldenWorkflowError",
    "GoldenWorkflowSpec",
    "build_golden_workflow",
    "get_golden_workflow",
    "list_golden_workflows",
    "load_golden_index",
    "materialize_golden_workflow",
    "validate_portable_workflow",
]
