"""Typed media descriptors that flow between source/transform/capability blocks.

Mirrors the architecture spec "Media Descriptor", "PCM Descriptor", and
"Frame Batch Descriptor". Local file paths may appear in ``metadata`` for development,
but the primary inter-block contract uses portable URIs (``artifact://``, ``stream://``).
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .envelope import Timebase


class MediaAudioTrack(BaseModel):
    model_config = ConfigDict(extra="allow")

    uri: Optional[str] = None
    codec: str = "pcm16"
    sample_rate: int = 16000
    channels: int = 1


class MediaVideoTrack(BaseModel):
    model_config = ConfigDict(extra="allow")

    uri: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None


class MediaDescriptor(BaseModel):
    """``livepeer.media_descriptor.v1`` — a source-agnostic A/V descriptor."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.media_descriptor.v1"] = "livepeer.media_descriptor.v1"
    descriptor_id: str
    session_id: str
    source_type: str
    source_ref: Optional[str] = None
    audio: Optional[MediaAudioTrack] = None
    video: Optional[MediaVideoTrack] = None
    timebase: Timebase = Field(default_factory=Timebase)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class PCM16Descriptor(BaseModel):
    """``livepeer.pcm16_descriptor.v1`` — a normalized PCM16 audio stream descriptor."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.pcm16_descriptor.v1"] = "livepeer.pcm16_descriptor.v1"
    descriptor_id: str
    session_id: str
    uri: Optional[str] = None
    sample_rate: int = 16000
    channels: int = 1
    frame_duration_seconds: float = 0.08
    source_descriptor_id: Optional[str] = None


class FrameRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    frame_id: str
    uri: str
    timestamp_seconds: float
    width: Optional[int] = None
    height: Optional[int] = None
    checksum: Optional[str] = None


class FrameBatchDescriptor(BaseModel):
    """``livepeer.frame_batch_descriptor.v1`` — a batch of sampled frames."""

    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.frame_batch_descriptor.v1"] = (
        "livepeer.frame_batch_descriptor.v1"
    )
    descriptor_id: str
    session_id: str
    uri: Optional[str] = None
    frames: List[FrameRef] = Field(default_factory=list)


__all__ = [
    "MediaAudioTrack",
    "MediaVideoTrack",
    "MediaDescriptor",
    "PCM16Descriptor",
    "FrameRef",
    "FrameBatchDescriptor",
]
