"""Export pydantic models to JSON Schema files under the repo ``schemas/`` tree.

Run via ``python3 -m livepeer_roboflow.schemas.export_jsonschema`` or through the
``livepeer-roboflow`` build path. The generated files are the portable, language-neutral
contracts referenced by ``validate``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Tuple, Type

from pydantic import BaseModel

from .artifacts import ArtifactManifest
from .capability import CapabilityMetadata, CapabilityRef, CapabilityResult
from .descriptors import FrameBatchDescriptor, MediaDescriptor, PCM16Descriptor
from .envelope import DescriptorEnvelope
from .events import Event
from .pack import PackManifest
from .search import SearchDocument, SearchIndex
from ..auto_clipper import ClipManifest, PublishManifest

# (subdir, filename) -> model
_MODELS: Dict[Tuple[str, str], Type[BaseModel]] = {
    ("descriptors", "descriptor.envelope.v1"): DescriptorEnvelope,
    ("descriptors", "media_descriptor.v1"): MediaDescriptor,
    ("descriptors", "pcm16_descriptor.v1"): PCM16Descriptor,
    ("descriptors", "frame_batch_descriptor.v1"): FrameBatchDescriptor,
    ("events", "event.v1"): Event,
    ("artifacts", "artifact_manifest.v1"): ArtifactManifest,
    ("artifacts", "auto_clipper_manifest.v1"): ClipManifest,
    ("artifacts", "publish_manifest.v1"): PublishManifest,
    ("search", "search_index.v1"): SearchIndex,
    ("search", "search_document.v1"): SearchDocument,
    ("capabilities", "capability_ref.v1"): CapabilityRef,
    ("capabilities", "capability_metadata.v1"): CapabilityMetadata,
    ("capabilities", "capability_result.v1"): CapabilityResult,
    ("packs", "pack_manifest.v1"): PackManifest,
}


def write_all(out_dir: str | Path = "schemas") -> list[str]:
    """Write every model's JSON Schema; return the list of written paths."""

    root = Path(out_dir)
    written: list[str] = []
    for (subdir, name), model in _MODELS.items():
        target_dir = root / subdir
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / f"{name}.json"
        schema = model.model_json_schema(by_alias=True)
        target.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        written.append(str(target))
    return written


if __name__ == "__main__":  # pragma: no cover
    for path in write_all():
        print(path)
