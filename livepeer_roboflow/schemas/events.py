"""Durable domain event contract (``livepeer.event.v1``).

Events are optional observed product output, not block execution state. When a
caller records them, they are appended to ``events.jsonl``. See the spec
"Durable Event Contract".
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .envelope import SourceRef


class ArtifactRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    artifact_id: Optional[str] = None
    uri: Optional[str] = None
    kind: Optional[str] = None


class Event(BaseModel):
    """A durable, queryable product event."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.event.v1"] = "livepeer.event.v1"
    event_id: str
    session_id: str
    event_type: str
    producer_step_id: Optional[str] = None
    created_at: str
    media_start_seconds: Optional[float] = None
    media_end_seconds: Optional[float] = None
    confidence: Optional[float] = None
    dedupe_key: Optional[str] = None
    source_refs: List[SourceRef] = Field(default_factory=list)
    artifact_refs: List[ArtifactRef] = Field(default_factory=list)
    causal_event_ids: List[str] = Field(default_factory=list)
    payload: Dict[str, Any] = Field(default_factory=dict)


__all__ = ["ArtifactRef", "Event"]
