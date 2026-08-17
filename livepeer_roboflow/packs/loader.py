"""Workflow-pack loading.

A *pack* is a directory containing a ``pack.yaml`` manifest and a workflow graph file
(``workflow.json`` by default). This module resolves a pack id or path to a concrete
``Pack`` dataclass holding the parsed :class:`PackManifest` and the task-named workflow
graph dict.

The loader is filesystem-driven and side-effect free: importing this module never touches
disk, and no individual pack (such as ``meeting-memory``) is required to exist until it is
explicitly loaded or listed.

Typical use::

    from livepeer_roboflow.packs import load_pack, list_packs

    pack = load_pack("meeting-memory")          # workflow-packs/meeting-memory/
    pack = load_pack("/abs/path/to/some-pack")  # an explicit directory
    ids = list_packs()                          # ["meeting-memory", ...]
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

import yaml

from livepeer_roboflow.schemas import PackManifest
from livepeer_roboflow.resources import asset_path

DEFAULT_PACKS_ROOT = str(asset_path("workflow-packs"))
MANIFEST_FILENAME = "pack.yaml"
DEFAULT_WORKFLOW_FILENAME = "workflow.json"


class PackError(Exception):
    """Raised when a pack cannot be resolved, read, or parsed.

    The message is written to be agent-actionable: it names the path that was tried and,
    where possible, what to do about it.
    """


@dataclass
class Pack:
    """A loaded workflow pack.

    Attributes:
        pack_id: Stable identifier for the pack (manifest ``pack_id``, falling back to the
            directory name).
        root: Absolute path to the pack directory.
        manifest: Parsed and validated :class:`PackManifest`.
        workflow_path: Absolute path to the workflow graph file.
        workflow: The parsed Roboflow workflow definition (a JSON object).
    """

    pack_id: str
    root: Path
    manifest: PackManifest
    workflow_path: Path
    workflow: Dict[str, Any] = field(default_factory=dict)

    @property
    def manifest_path(self) -> Path:
        """Absolute path to the pack's ``pack.yaml``."""

        return self.root / MANIFEST_FILENAME

    def workflow_json_str(self, *, indent: Optional[int] = 2) -> str:
        """Return the workflow graph serialized as a JSON string.

        Useful for writing the workflow back out, hashing it, or passing it to tooling that
        expects raw JSON text. ``indent=None`` yields a compact single-line form.
        """

        return json.dumps(self.workflow, indent=indent, sort_keys=True)


def _packs_root_path(packs_root: Union[str, Path]) -> Path:
    """Normalize the packs-root argument to a ``Path`` (not required to exist)."""

    return Path(packs_root).expanduser()


def _is_pack_dir(path: Path) -> bool:
    """Return True when ``path`` is a directory containing a ``pack.yaml``."""

    return path.is_dir() and (path / MANIFEST_FILENAME).is_file()


def _resolve_pack_dir(
    pack_id_or_path: Union[str, Path],
    packs_root: Union[str, Path],
) -> Path:
    """Resolve a pack id or path to an existing pack directory.

    Resolution order:
      1. If ``pack_id_or_path`` is an existing directory, use it directly.
      2. Otherwise treat it as a pack id under ``packs_root`` (``<packs_root>/<pack_id>/``).

    Raises:
        PackError: if neither location resolves to a directory containing ``pack.yaml``.
    """

    candidate = Path(pack_id_or_path).expanduser()
    tried: List[Path] = []

    # 1. Explicit directory path (absolute or relative to cwd).
    if candidate.is_dir():
        if _is_pack_dir(candidate):
            return candidate.resolve()
        tried.append(candidate)
        raise PackError(
            f"directory '{candidate}' exists but has no {MANIFEST_FILENAME}; "
            f"expected a workflow pack manifest at '{candidate / MANIFEST_FILENAME}'"
        )

    # 2. Pack id under the packs root.
    root = _packs_root_path(packs_root)
    by_id = root / str(pack_id_or_path)
    tried.append(by_id)
    if _is_pack_dir(by_id):
        return by_id.resolve()

    # Also surface the raw path we tried first (helps when a typo'd path was passed).
    if candidate != by_id:
        tried.insert(0, candidate)

    tried_str = ", ".join(f"'{p}'" for p in tried)
    available = ""
    try:
        names = list_packs(packs_root)
        if names:
            available = f"; available packs under '{root}': {', '.join(names)}"
        else:
            available = f"; no packs found under '{root}'"
    except Exception:  # pragma: no cover - listing is best-effort for the error message
        available = ""
    raise PackError(
        f"could not resolve pack '{pack_id_or_path}'. Tried {tried_str}{available}. "
        f"Pass an existing pack directory or a pack id under '{root}'."
    )


def _read_manifest(pack_dir: Path) -> PackManifest:
    """Read and validate ``pack.yaml`` from ``pack_dir``."""

    manifest_path = pack_dir / MANIFEST_FILENAME
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise PackError(
            f"missing pack manifest: expected '{manifest_path}' to exist"
        ) from exc
    except OSError as exc:
        raise PackError(f"could not read pack manifest '{manifest_path}': {exc}") from exc

    try:
        data = yaml.safe_load(raw_text)
    except yaml.YAMLError as exc:
        raise PackError(f"invalid YAML in pack manifest '{manifest_path}': {exc}") from exc

    if data is None:
        raise PackError(f"pack manifest '{manifest_path}' is empty")
    if not isinstance(data, dict):
        raise PackError(
            f"pack manifest '{manifest_path}' must be a mapping at the top level, "
            f"got {type(data).__name__}"
        )

    try:
        return PackManifest.model_validate(data)
    except Exception as exc:  # pydantic ValidationError (and anything it raises)
        raise PackError(
            f"pack manifest '{manifest_path}' failed schema validation: {exc}"
        ) from exc


def _read_workflow(pack_dir: Path, manifest: PackManifest) -> tuple[Path, Dict[str, Any]]:
    """Read the workflow graph referenced by the manifest from ``pack_dir``."""

    workflow_name = manifest.workflow or DEFAULT_WORKFLOW_FILENAME
    workflow_path = pack_dir / workflow_name
    try:
        raw_text = workflow_path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise PackError(
            f"missing workflow graph: manifest '{pack_dir / MANIFEST_FILENAME}' references "
            f"workflow '{workflow_name}' but '{workflow_path}' does not exist"
        ) from exc
    except OSError as exc:
        raise PackError(f"could not read workflow graph '{workflow_path}': {exc}") from exc

    try:
        workflow = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise PackError(f"invalid JSON in workflow graph '{workflow_path}': {exc}") from exc

    if not isinstance(workflow, dict):
        raise PackError(
            f"workflow graph '{workflow_path}' must be a JSON object at the top level, "
            f"got {type(workflow).__name__}"
        )
    return workflow_path.resolve(), workflow


def load_pack(
    pack_id_or_path: Union[str, Path],
    packs_root: Union[str, Path] = DEFAULT_PACKS_ROOT,
) -> Pack:
    """Load a workflow pack by id or directory path.

    Resolution:
      * If ``pack_id_or_path`` is an existing directory, it is used directly.
      * Otherwise it is treated as a pack id and resolved to ``<packs_root>/<pack_id>/``.

    The manifest (``pack.yaml``) is parsed with ``yaml.safe_load`` and validated via
    ``PackManifest.model_validate``; the workflow graph (``workflow.json`` by default, or
    whatever ``manifest.workflow`` names) is parsed with ``json.loads``.

    Args:
        pack_id_or_path: A pack id (e.g. ``"meeting-memory"``) or a directory path.
        packs_root: Root directory that holds packs by id. Defaults to ``workflow-packs``.

    Returns:
        A fully populated :class:`Pack`.

    Raises:
        PackError: if the pack directory, manifest, or workflow cannot be found or parsed,
            or if the manifest fails schema validation.
    """

    pack_dir = _resolve_pack_dir(pack_id_or_path, packs_root)
    manifest = _read_manifest(pack_dir)
    workflow_path, workflow = _read_workflow(pack_dir, manifest)
    pack_id = manifest.pack_id or pack_dir.name
    return Pack(
        pack_id=pack_id,
        root=pack_dir,
        manifest=manifest,
        workflow_path=workflow_path,
        workflow=workflow,
    )


def list_packs(packs_root: Union[str, Path] = DEFAULT_PACKS_ROOT) -> List[str]:
    """List pack ids (directory names) available under ``packs_root``.

    A directory qualifies as a pack when it directly contains a ``pack.yaml``. The packs
    root not existing is not an error; it simply yields an empty list. Results are sorted
    for deterministic output.

    Args:
        packs_root: Root directory that holds packs by id. Defaults to ``workflow-packs``.

    Returns:
        Sorted list of pack directory names.
    """

    root = _packs_root_path(packs_root)
    if not root.is_dir():
        return []
    names = [child.name for child in root.iterdir() if _is_pack_dir(child)]
    return sorted(names)


__all__ = [
    "Pack",
    "PackError",
    "load_pack",
    "list_packs",
    "DEFAULT_PACKS_ROOT",
    "MANIFEST_FILENAME",
    "DEFAULT_WORKFLOW_FILENAME",
]
