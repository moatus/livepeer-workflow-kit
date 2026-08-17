"""Shared descriptor envelope + timebase contracts (``livepeer.descriptor.v1``).

These are the portable, inter-block contracts described in the architecture spec under
"Typed Descriptor Contracts". Every descriptor that flows between blocks carries the
envelope so downstream blocks/runtime can reason about provenance, time, and location
without depending on local file paths.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class Timebase(BaseModel):
    """Canonical media timebase, optionally mapped to wallclock.

    The default timebase across inter-block contracts is ``media`` (seconds from media
    start). ``session_started_at`` / ``media_time_zero_wallclock`` let consumers align
    media time to wallclock when needed.
    """

    model_config = ConfigDict(extra="allow")

    kind: Literal["media", "wallclock"] = "media"
    start_seconds: Optional[float] = None
    end_seconds: Optional[float] = None
    session_started_at: Optional[str] = None
    media_time_zero_wallclock: Optional[str] = None


class Provenance(BaseModel):
    model_config = ConfigDict(extra="allow")

    source_descriptor_id: Optional[str] = None
    producer: Optional[str] = None


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    descriptor_id: Optional[str] = None
    uri: Optional[str] = None


class DescriptorEnvelope(BaseModel):
    """Shared envelope wrapping any typed descriptor."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.descriptor.v1"] = "livepeer.descriptor.v1"
    descriptor_id: str
    session_id: str
    step_id: str
    kind: str
    timebase: Timebase = Field(default_factory=Timebase)
    uri: Optional[str] = None
    mime_type: Optional[str] = None
    checksum: Optional[str] = None
    provenance: Provenance = Field(default_factory=Provenance)
    metadata: Dict[str, Any] = Field(default_factory=dict)


__all__ = ["Timebase", "Provenance", "SourceRef", "DescriptorEnvelope"]
