"""Artifact store -> ``artifact-manifest.json`` + ``artifact://`` URI mapping.

Artifacts are described through a manifest, not passed around as raw local file paths (see
the spec "Artifact Manifest Contract"). :class:`ArtifactStore` copies/links produced files
under ``session_dir/artifacts`` and records each one as an
:class:`livepeer_roboflow.schemas.ArtifactEntry` with a portable
``artifact://<session_id>/<relpath>`` URI, a sha256 checksum, and a byte count. Runtime
execution treats declared artifact paths as required unless a caller explicitly opts into
best-effort registration.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from .. import ids
from ..schemas import ArtifactEntry, ArtifactManifest


def _sha256_and_size(path: Path) -> tuple[str, int]:
    """Return ``("sha256:<hex>", byte_count)`` for ``path``."""

    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return f"sha256:{digest.hexdigest()}", size


class ArtifactStore:
    """Builds an :class:`ArtifactManifest` for one session."""

    def __init__(self, session_id: str, session_dir: Any) -> None:
        self.session_id = session_id
        self.session_dir = Path(session_dir)
        self.artifacts_dir = self.session_dir / "artifacts"
        self.root_uri = f"artifact://{session_id}"
        self.manifest = ArtifactManifest(
            session_id=session_id,
            root_uri=self.root_uri,
            status_uri=f"artifact://{session_id}/status.json",
            events_uri=f"artifact://{session_id}/events.jsonl",
            workflow_result_uri=f"artifact://{session_id}/workflow-result.json",
        )

    # ----------------------------------------------------------- manifest wiring

    def set_uris(
        self,
        *,
        status_uri: Optional[str] = None,
        events_uri: Optional[str] = None,
        workflow_result_uri: Optional[str] = None,
        search_index_uri: Optional[str] = None,
    ) -> None:
        """Override the runtime-owned top-level URIs on the manifest."""

        if status_uri is not None:
            self.manifest.status_uri = status_uri
        if events_uri is not None:
            self.manifest.events_uri = events_uri
        if workflow_result_uri is not None:
            self.manifest.workflow_result_uri = workflow_result_uri
        if search_index_uri is not None:
            self.manifest.search_index_uri = search_index_uri

    def set_degraded(self, reasons: list[str]) -> None:
        """Record pack-approved degraded artifact outcomes."""

        self.manifest.degraded = bool(reasons)
        self.manifest.degradation_reasons = list(reasons)

    # ------------------------------------------------------------------- add

    def add(
        self,
        kind: str,
        local_path: Any,
        step_id: Optional[str] = None,
        *,
        mime_type: Optional[str] = None,
        retention: str = "default",
        required: bool = True,
    ) -> ArtifactEntry:
        """Register an artifact and copy it under ``session_dir/artifacts``.

        ``local_path`` is required by default. Passing ``required=False`` records a missing
        logical artifact with a ``missing`` note instead of raising.
        """

        source = Path(local_path) if local_path is not None else None
        art_id = ids.artifact_id()
        resolved_mime = mime_type
        if resolved_mime is None and source is not None:
            guessed, _ = mimetypes.guess_type(source.name)
            resolved_mime = guessed

        if source is not None and source.exists() and source.is_file():
            self.artifacts_dir.mkdir(parents=True, exist_ok=True)
            dest = self._unique_dest(self.artifacts_dir / source.name)
            shutil.copy2(source, dest)
            checksum, size = _sha256_and_size(dest)
            rel = dest.relative_to(self.session_dir).as_posix()
            uri = f"artifact://{self.session_id}/{rel}"
            entry = ArtifactEntry(
                artifact_id=art_id,
                kind=kind,
                uri=uri,
                mime_type=resolved_mime,
                checksum=checksum,
                created_by_step_id=step_id,
                retention_policy=retention,
                bytes=size,
                local_path=str(dest),
            )
        else:
            if required:
                if source is None:
                    raise FileNotFoundError(f"required artifact {kind!r} has no local_path")
                raise FileNotFoundError(
                    f"required artifact {kind!r} source file not found: {source}"
                )
            name = source.name if source is not None else f"{kind}-{art_id}"
            uri = f"artifact://{self.session_id}/artifacts/{name}"
            entry = ArtifactEntry(
                artifact_id=art_id,
                kind=kind,
                uri=uri,
                mime_type=resolved_mime,
                checksum=None,
                created_by_step_id=step_id,
                retention_policy=retention,
                bytes=None,
                local_path=(str(source) if source is not None else None),
                missing=True,
                note=(
                    f"source file not found: {source}"
                    if source is not None
                    else "no local_path provided"
                ),
            )

        self.manifest.artifacts.append(entry)
        return entry

    def _unique_dest(self, dest: Path) -> Path:
        """Avoid clobbering an existing artifact with the same filename."""

        if not dest.exists():
            return dest
        stem, suffix = dest.stem, dest.suffix
        counter = 1
        while True:
            candidate = dest.with_name(f"{stem}-{counter}{suffix}")
            if not candidate.exists():
                return candidate
            counter += 1

    # ---------------------------------------------------------------- output

    @property
    def count(self) -> int:
        return len(self.manifest.artifacts)

    def total_bytes(self) -> int:
        return sum(entry.bytes or 0 for entry in self.manifest.artifacts)

    def write_manifest(self, path: Any) -> Path:
        """Write ``artifact-manifest.json`` to ``path`` and return it."""

        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.manifest.model_dump(mode="json"), indent=2)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(payload + "\n", encoding="utf-8")
        tmp.replace(target)
        return target


__all__ = ["ArtifactStore"]
