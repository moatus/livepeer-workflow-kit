"""Typed contracts for the Livepeer + Roboflow centric block architecture.

This package holds the pydantic v2 models for descriptors, events, artifacts, search,
capabilities, and pack manifests. They are the portable contracts referenced throughout
the spec. JSON Schema files are exported under the repo-level ``schemas/`` directory via
``export_jsonschema.write_all``.
"""

from __future__ import annotations

from .artifacts import ArtifactEntry, ArtifactManifest
from .capability import (
    CapabilityAuth,
    CapabilityFallback,
    CapabilityMetadata,
    CapabilityPricing,
    CapabilityRef,
    CapabilityResult,
)
from .descriptors import (
    FrameBatchDescriptor,
    FrameRef,
    MediaAudioTrack,
    MediaDescriptor,
    MediaVideoTrack,
    PCM16Descriptor,
)
from .envelope import DescriptorEnvelope, Provenance, SourceRef, Timebase
from .events import ArtifactRef, Event
from .pack import (
    PackArtifactRequirement,
    PackArtifacts,
    PackBudget,
    PackCapabilities,
    PackCompatibility,
    PackInput,
    PackManifest,
    PackOutput,
    PackRuntime,
    PackRuntimeRecipe,
    PackSearch,
    PackTests,
)
from .search import SearchDocument, SearchIndex

# name -> schema_version literal, for validation + docs.
SCHEMA_VERSIONS = {
    "descriptor": "livepeer.descriptor.v1",
    "media_descriptor": "livepeer.media_descriptor.v1",
    "pcm16_descriptor": "livepeer.pcm16_descriptor.v1",
    "frame_batch_descriptor": "livepeer.frame_batch_descriptor.v1",
    "event": "livepeer.event.v1",
    "artifact_manifest": "livepeer.artifact_manifest.v1",
    "auto_clipper_manifest": "livepeer.auto_clipper_manifest.v1",
    "publish_manifest": "livepeer.publish_manifest.v1",
    "search_index": "livepeer.search_index.v1",
    "search_document": "livepeer.search_document.v1",
}

__all__ = [
    "SCHEMA_VERSIONS",
    # envelope
    "Timebase",
    "Provenance",
    "SourceRef",
    "DescriptorEnvelope",
    # descriptors
    "MediaAudioTrack",
    "MediaVideoTrack",
    "MediaDescriptor",
    "PCM16Descriptor",
    "FrameRef",
    "FrameBatchDescriptor",
    # events
    "ArtifactRef",
    "Event",
    # artifacts
    "ArtifactEntry",
    "ArtifactManifest",
    # search
    "SearchDocument",
    "SearchIndex",
    # capability
    "CapabilityRef",
    "CapabilityAuth",
    "CapabilityPricing",
    "CapabilityFallback",
    "CapabilityMetadata",
    "CapabilityResult",
    # pack
    "PackInput",
    "PackOutput",
    "PackBudget",
    "PackRuntime",
    "PackRuntimeRecipe",
    "PackArtifactRequirement",
    "PackArtifacts",
    "PackSearch",
    "PackCapabilities",
    "PackCompatibility",
    "PackTests",
    "PackManifest",
]
