"""Deterministic clip/publish manifests and checksummed artifact records."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping, Sequence

from .models import (
    ArtifactRecord,
    ClipManifest,
    MediaProbe,
    PublishItem,
    PublishManifest,
    RenderedClip,
    StageName,
    StageUsage,
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def artifact_record(
    path: Path,
    *,
    root: Path | None = None,
    media_type: str,
) -> ArtifactRecord:
    """Build a record from a materialized file, using a relative output path."""

    materialized = path.resolve()
    if not materialized.is_file():
        raise FileNotFoundError(materialized)
    record_path = (
        materialized.relative_to(root.resolve()).as_posix()
        if root is not None
        else str(materialized)
    )
    return ArtifactRecord(
        name=materialized.name,
        path=record_path,
        media_type=media_type,
        bytes=materialized.stat().st_size,
        sha256=sha256_file(materialized),
    )


def build_clip_manifest(
    *,
    source_path: Path,
    probe: MediaProbe,
    clips: Sequence[RenderedClip],
    stage_usage: Mapping[StageName, StageUsage],
) -> ClipManifest:
    return ClipManifest(
        source=artifact_record(
            source_path,
            media_type="application/octet-stream",
        ),
        source_duration_seconds=probe.duration_seconds,
        clips=tuple(clips),
        stage_usage=dict(stage_usage),
    )


def build_publish_manifest(clips: Sequence[RenderedClip]) -> PublishManifest:
    """Prepare an external-publishing handoff without performing publication."""

    return PublishManifest(
        items=tuple(
            PublishItem(
                clip_id=clip.plan.clip_id,
                title=clip.plan.title,
                description=clip.plan.reason,
                video=clip.video,
                captions=clip.captions,
            )
            for clip in clips
        )
    )


def manifest_json_bytes(value: ClipManifest | PublishManifest) -> bytes:
    """Serialize a manifest deterministically."""

    return (
        json.dumps(
            value.model_dump(mode="json"),
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")


def write_json_manifest(
    path: Path,
    value: ClipManifest | PublishManifest | bytes,
) -> None:
    """Serialize a manifest deterministically and atomically."""

    data = value if isinstance(value, bytes) else manifest_json_bytes(value)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


__all__ = [
    "artifact_record",
    "build_clip_manifest",
    "build_publish_manifest",
    "manifest_json_bytes",
    "sha256_file",
    "write_json_manifest",
]
