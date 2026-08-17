"""Artifact manifest contract (``livepeer.artifact_manifest.v1``).

Artifacts are described through a manifest, not passed around as raw local file paths.
The runtime maps the logical ``artifact://session_id/...`` URI namespace onto a concrete
sink (local disk by default). See the spec "Artifact Manifest Contract".
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class ArtifactEntry(BaseModel):
    model_config = ConfigDict(extra="allow")

    artifact_id: str
    kind: str
    uri: str
    mime_type: Optional[str] = None
    checksum: Optional[str] = None
    created_by_step_id: Optional[str] = None
    retention_policy: str = "default"
    bytes: Optional[int] = None
    local_path: Optional[str] = None
    missing: bool = False
    note: Optional[str] = None


class ArtifactManifest(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.artifact_manifest.v1"] = (
        "livepeer.artifact_manifest.v1"
    )
    session_id: str
    root_uri: str
    status_uri: Optional[str] = None
    events_uri: Optional[str] = None
    workflow_result_uri: Optional[str] = None
    search_index_uri: Optional[str] = None
    degraded: bool = False
    degradation_reasons: List[str] = Field(default_factory=list)
    artifacts: List[ArtifactEntry] = Field(default_factory=list)


__all__ = ["ArtifactEntry", "ArtifactManifest"]
