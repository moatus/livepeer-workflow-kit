"""Eject tooling — turn a workflow pack into an editable Roboflow ``workflow.json``.

``eject_workflow(pack)`` returns ``(workflow_dict, sourcemap_dict)``:

* If the pack already ships an expanded ``workflow.json`` (the common case for
  ``meeting-memory``), eject returns that workflow verbatim, annotated with a source map.
  Every step is tagged with the template it came from *if known* — inferred by matching
  contiguous runs of step ``type`` values against the ordered step types of each registered
  :class:`~livepeer_roboflow.templates.registry.GraphTemplate`.
* Otherwise eject expands the pack's declared templates into ordinary Roboflow JSON
  (``inputs[]``, ``steps[]``, ``outputs[]``) and emits the materialization source map.

The pack argument is duck-typed so this module does not hard-depend on
``livepeer_roboflow.packs.loader`` (built independently). It accepts:

* a ``Pack``-like object with ``.workflow`` (dict) and/or ``.manifest`` / ``.path`` /
  ``.directory`` attributes,
* a :class:`~livepeer_roboflow.schemas.pack.PackManifest`,
* a ``pathlib.Path`` / ``str`` pointing at a pack directory or a ``pack.yaml`` / a
  ``workflow.json``,
* or a plain ``dict`` (treated as an already-expanded workflow).

Expansion and annotation are fully **deterministic**: stable ordering, no time/randomness.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .registry import TEMPLATES, GraphTemplate

SourceMapDict = Dict[str, Any]
EjectResult = Tuple[Dict[str, Any], SourceMapDict]

# Source-map schema version emitted alongside the workflow.
SOURCEMAP_SCHEMA_VERSION = "livepeer.workflow_sourcemap.v1"


# ---------------------------------------------------------------------------------------
# Pack resolution (duck-typed)
# ---------------------------------------------------------------------------------------


def _read_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} does not contain a JSON object")
    return data


def _pack_directory(pack: Any) -> Optional[Path]:
    """Best-effort directory of the pack, for locating a shipped ``workflow.json``."""

    for attr in ("path", "directory", "dir", "root", "base_dir"):
        value = getattr(pack, attr, None)
        if value:
            candidate = Path(value)
            return candidate.parent if candidate.is_file() else candidate
    return None


def _workflow_filename(pack: Any) -> str:
    """Return the workflow filename declared by the pack (defaults to ``workflow.json``)."""

    manifest = getattr(pack, "manifest", pack)
    workflow = getattr(manifest, "workflow", None)
    if isinstance(workflow, str) and workflow:
        return workflow
    if isinstance(pack, Mapping):
        wf = pack.get("workflow")
        if isinstance(wf, str) and wf:
            return wf
    return "workflow.json"


def _load_shipped_workflow(pack: Any) -> Optional[Dict[str, Any]]:
    """Return the pack's already-expanded ``workflow.json`` dict if available.

    Checks, in order: a ``.workflow`` dict attribute; a workflow file inside the pack
    directory; or — when ``pack`` is itself a path/dict — that path/dict directly.
    """

    # 1) A pre-parsed workflow dict carried on the pack object.
    workflow_attr = getattr(pack, "workflow", None)
    if isinstance(workflow_attr, Mapping) and "steps" in workflow_attr:
        return dict(workflow_attr)
    workflow_attr = getattr(pack, "workflow_json", None)
    if isinstance(workflow_attr, Mapping) and "steps" in workflow_attr:
        return dict(workflow_attr)

    # 2) pack is itself a path.
    if isinstance(pack, (str, Path)):
        path = Path(pack)
        if path.is_file():
            if path.suffix == ".json":
                return _read_json(path)
            # pack.yaml -> sibling workflow file
            return _load_from_dir(path.parent, _workflow_filename(pack))
        if path.is_dir():
            return _load_from_dir(path, _workflow_filename(pack))

    # 3) pack is itself an already-expanded workflow dict.
    if isinstance(pack, Mapping) and "steps" in pack:
        return dict(pack)

    # 4) Locate via the pack directory + declared filename.
    directory = _pack_directory(pack)
    if directory is not None:
        return _load_from_dir(directory, _workflow_filename(pack))

    return None


def _load_from_dir(directory: Path, filename: str) -> Optional[Dict[str, Any]]:
    candidate = directory / filename
    if candidate.is_file():
        return _read_json(candidate)
    fallback = directory / "workflow.json"
    if fallback.is_file():
        return _read_json(fallback)
    return None


def _declared_templates(pack: Any) -> List[Dict[str, Any]]:
    """Return the pack's declared templates, if any, normalized to dicts.

    Each entry has keys ``template``, ``prefix``, ``inputs``, ``params``. The pack may carry
    these on a ``.templates`` attribute, in the manifest (``manifest.templates``), or under a
    ``templates`` mapping key. Absent -> empty list (caller falls back to defaults).
    """

    sources = [
        getattr(pack, "templates", None),
        getattr(getattr(pack, "manifest", None), "templates", None),
    ]
    if isinstance(pack, Mapping):
        sources.append(pack.get("templates"))

    for raw in sources:
        if not raw:
            continue
        normalized: List[Dict[str, Any]] = []
        if isinstance(raw, Mapping):
            items = list(raw.items())
            for key, value in items:
                entry = dict(value) if isinstance(value, Mapping) else {}
                entry.setdefault("template", key)
                entry.setdefault("prefix", str(key))
                normalized.append(entry)
        elif isinstance(raw, (list, tuple)):
            for value in raw:
                if isinstance(value, Mapping):
                    entry = dict(value)
                elif isinstance(value, str):
                    entry = {"template": value, "prefix": value}
                else:
                    continue
                entry.setdefault("prefix", str(entry.get("template", "tpl")))
                normalized.append(entry)
        if normalized:
            return normalized
    return []


def _pack_id(pack: Any) -> str:
    manifest = getattr(pack, "manifest", pack)
    pid = getattr(manifest, "pack_id", None)
    if isinstance(pid, str) and pid:
        return pid
    if isinstance(pack, Mapping):
        pid = pack.get("pack_id")
        if isinstance(pid, str) and pid:
            return pid
    return "pack"


# ---------------------------------------------------------------------------------------
# Source-map annotation for an already-expanded workflow
# ---------------------------------------------------------------------------------------


def _template_signatures() -> List[Tuple[GraphTemplate, List[str]]]:
    """Return ``(template, ordered_step_types)`` for every registered template.

    Sorted by descending length then name so longer/more-specific templates match first and
    ties resolve deterministically.
    """

    sigs = [(tpl, tpl.step_types()) for tpl in TEMPLATES.values()]
    sigs.sort(key=lambda item: (-len(item[1]), item[0].name))
    return sigs


def annotate_workflow(workflow: Mapping[str, Any]) -> SourceMapDict:
    """Build a source map for an already-expanded ``workflow`` by template inference.

    Scans the ``steps`` list for contiguous runs whose ``type`` values match a registered
    template's ordered step types. Matched steps are tagged with that template + role; all
    other steps get a ``null`` template entry (still recorded, so the map is total).
    """

    steps = list(workflow.get("steps", []) or [])
    types: List[str] = [str(step.get("type", "")) for step in steps]
    names: List[str] = [str(step.get("name", f"step_{i}")) for i, step in enumerate(steps)]

    # Per-index assignment, defaulting to "no known template".
    assigned: List[Optional[Tuple[GraphTemplate, int]]] = [None] * len(steps)

    signatures = _template_signatures()
    i = 0
    while i < len(steps):
        if assigned[i] is not None:
            i += 1
            continue
        matched = False
        for tpl, sig in signatures:
            n = len(sig)
            if n == 0 or i + n > len(steps):
                continue
            if all(assigned[i + k] is None for k in range(n)) and types[i : i + n] == sig:
                for k in range(n):
                    assigned[i + k] = (tpl, k)
                i += n
                matched = True
                break
        if not matched:
            i += 1

    source_map_steps: Dict[str, Dict[str, Optional[str]]] = {}
    for idx, name in enumerate(names):
        entry = assigned[idx]
        if entry is None:
            source_map_steps[name] = {
                "template": None,
                "template_version": None,
                "role": None,
                "type": types[idx],
            }
        else:
            tpl, role_index = entry
            source_map_steps[name] = {
                "template": tpl.name,
                "template_version": tpl.version,
                "role": tpl.steps[role_index].role,
                "type": types[idx],
            }

    return {
        "schema_version": SOURCEMAP_SCHEMA_VERSION,
        "source": "shipped_workflow",
        "steps": source_map_steps,
    }


# ---------------------------------------------------------------------------------------
# Template expansion -> a brand-new workflow
# ---------------------------------------------------------------------------------------

# Portable fallback used when a pack ships no workflow.json and declares no
# explicit templates. Video frames arrive through stock InferencePipeline;
# source resolution and audio remain owned by SessionRuntime.
_DEFAULT_INPUTS: List[Dict[str, Any]] = [
    {"type": "WorkflowImage", "name": "image"},
    {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
    {"type": "WorkflowParameter", "name": "session_id", "default_value": ""},
    {"type": "WorkflowParameter", "name": "output_dir", "default_value": ""},
    {"type": "WorkflowParameter", "name": "provider", "default_value": "endpoint"},
]

_DEFAULT_TEMPLATES: List[Dict[str, Any]] = [
    {
        "template": "screen_understanding_path",
        "prefix": "screen",
        "inputs": {
            "image": "$inputs.image",
            "provider": "$inputs.provider",
            "session_id": "$inputs.session_id",
            "output_dir": "$inputs.output_dir",
        },
        "params": {
            "analysis_mode": "image_understanding",
            "max_total_units": 1,
        },
    },
]


def expand_pack_templates(pack: Any) -> EjectResult:
    """Expand a pack's declared templates (or the meeting defaults) into a workflow.

    Returns ``(workflow_dict, sourcemap_dict)``. The workflow is valid Roboflow JSON with
    ``version``, ``inputs``, ``steps`` and ``outputs`` arrays. Each template's
    materialization source map is merged.
    """

    declared = _declared_templates(pack)
    template_specs = declared if declared else _DEFAULT_TEMPLATES

    steps: List[Dict[str, Any]] = []
    source_map_steps: Dict[str, Dict[str, Optional[str]]] = {}

    outputs: List[Dict[str, Any]] = []

    for spec in template_specs:
        name = spec["template"]
        if name not in TEMPLATES:
            raise KeyError(f"unknown graph template {name!r} declared by pack")
        prefix = str(spec.get("prefix", name))
        inputs = dict(spec.get("inputs", {}) or {})
        params = dict(spec.get("params", {}) or {})

        tpl = TEMPLATES[name]
        tpl_steps, tpl_map = tpl.materialize(prefix, inputs=inputs, params=params)
        steps.extend(tpl_steps)
        for sid, meta in tpl_map.items():
            source_map_steps[sid] = dict(meta)

        # Surface the template's terminal step output as a workflow output.
        if tpl_steps:
            last = tpl_steps[-1]
            terminal_field = tpl.steps[-1].primary_output
            outputs.append(
                {
                    "type": "JsonField",
                    "name": f"{prefix}_{terminal_field}",
                    "selector": f"$steps.{last['name']}.{terminal_field}",
                }
            )

    workflow: Dict[str, Any] = {
        "version": "1.3",
        "inputs": list(_DEFAULT_INPUTS),
        "steps": steps,
        "outputs": outputs,
    }
    source_map: SourceMapDict = {
        "schema_version": SOURCEMAP_SCHEMA_VERSION,
        "source": "expanded_templates",
        "steps": source_map_steps,
    }
    return workflow, source_map


# ---------------------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------------------


def eject_workflow(pack: Any) -> EjectResult:
    """Eject ``pack`` into an editable Roboflow ``workflow.json`` + source map.

    If the pack ships an expanded ``workflow.json`` it is returned verbatim with an inferred
    source map; otherwise the pack's templates (or the meeting defaults) are expanded. The
    result is always valid Roboflow JSON (``inputs[]``, ``steps[]``, ``outputs[]``) and is
    deterministic.
    """

    shipped = _load_shipped_workflow(pack)
    if shipped is not None and shipped.get("steps"):
        source_map = annotate_workflow(shipped)
        source_map["pack_id"] = _pack_id(pack)
        return dict(shipped), source_map

    workflow, source_map = expand_pack_templates(pack)
    source_map["pack_id"] = _pack_id(pack)
    return workflow, source_map


# Backwards-compatible alias referenced by some BUILD_PLAN call sites.
eject_pack = eject_workflow


__all__ = [
    "SOURCEMAP_SCHEMA_VERSION",
    "annotate_workflow",
    "expand_pack_templates",
    "eject_workflow",
    "eject_pack",
]
