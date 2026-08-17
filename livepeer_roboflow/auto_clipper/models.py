"""Typed contracts for the finite-source Auto-Clipper core.

The core deliberately starts after source materialization and transcription.
That makes it usable from a supervised session recipe without coupling clip
rendering to a provider, source adapter, or Roboflow graph implementation.
"""

from __future__ import annotations

import math
import re
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, Union

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


_CLIP_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class AutoClipperError(RuntimeError):
    """Base error for an Auto-Clipper run."""


class InputValidationError(AutoClipperError, ValueError):
    """The finite source, transcript, or ranked moments are invalid."""


class StageLimitExceeded(AutoClipperError):
    """A stage exceeded an explicitly configured artifact or cost cap."""


class RenderError(AutoClipperError):
    """ffprobe or ffmpeg could not inspect/render the finite source."""


class StageName(str, Enum):
    TRANSCRIBE = "transcribe"
    RANK = "rank"
    RENDER = "render"
    PUBLISH = "publish"


class WordTiming(BaseModel):
    """One normalized transcript word on the source-media timebase."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    text: str = Field(
        min_length=1,
        max_length=256,
        validation_alias=AliasChoices("text", "word"),
    )
    start_seconds: float = Field(
        ge=0,
        validation_alias=AliasChoices("start_seconds", "start"),
    )
    end_seconds: float = Field(
        gt=0,
        validation_alias=AliasChoices("end_seconds", "end"),
    )
    confidence: float | None = Field(default=None, ge=0, le=1)
    speaker: str | None = Field(default=None, max_length=128)

    @field_validator("text")
    @classmethod
    def _normalize_text(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("word text cannot be blank")
        return normalized

    @model_validator(mode="after")
    def _validate_interval(self) -> "WordTiming":
        if not math.isfinite(self.start_seconds) or not math.isfinite(self.end_seconds):
            raise ValueError("word timestamps must be finite")
        if self.end_seconds <= self.start_seconds:
            raise ValueError("word end_seconds must be greater than start_seconds")
        return self


class RankedMoment(BaseModel):
    """A ranker's proposed source-media interval."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    start_seconds: float = Field(
        ge=0,
        validation_alias=AliasChoices("start_seconds", "start"),
    )
    end_seconds: float = Field(
        gt=0,
        validation_alias=AliasChoices("end_seconds", "end"),
    )
    score: float
    title: str = Field(min_length=1, max_length=160)
    reason: str = Field(default="", max_length=1000)
    clip_id: str | None = None

    @field_validator("title")
    @classmethod
    def _normalize_title(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if not normalized:
            raise ValueError("moment title cannot be blank")
        return normalized

    @field_validator("clip_id")
    @classmethod
    def _validate_clip_id(cls, value: str | None) -> str | None:
        if value is not None and not _CLIP_ID.fullmatch(value):
            raise ValueError(
                "clip_id must contain only lowercase letters, digits, '_' or '-'"
            )
        return value

    @model_validator(mode="after")
    def _validate_numbers(self) -> "RankedMoment":
        values = (self.start_seconds, self.end_seconds, self.score)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("moment timestamps and score must be finite")
        if self.end_seconds <= self.start_seconds:
            raise ValueError("moment end_seconds must be greater than start_seconds")
        return self


class RankingRequest(BaseModel):
    """Provider-neutral input to an agent or model-backed ranking callable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_path: str
    source_duration_seconds: float = Field(gt=0)
    words: tuple[WordTiming, ...]
    max_clips: int = Field(gt=0)
    min_clip_seconds: float = Field(gt=0)
    max_clip_seconds: float = Field(gt=0)


class RankingResult(BaseModel):
    """Ranked candidates plus the rank stage's externally reported cost."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    moments: tuple[RankedMoment, ...]
    cost_usd: float = Field(default=0, ge=0)

    @field_validator("cost_usd")
    @classmethod
    def _finite_cost(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("ranking cost_usd must be finite")
        return value


class MomentRanker(Protocol):
    """Callable boundary for agent-side or model-backed moment ranking."""

    def __call__(
        self, request: RankingRequest
    ) -> RankingResult | Sequence[RankedMoment | Mapping[str, Any]]:
        ...


RankingInput = Union[
    RankingResult,
    Sequence[RankedMoment | Mapping[str, Any]],
    Callable[
        [RankingRequest],
        RankingResult | Sequence[RankedMoment | Mapping[str, Any]],
    ],
]


class ClipPlan(BaseModel):
    """A validated, selected, non-overlapping render interval."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    clip_id: str
    start_seconds: float
    end_seconds: float
    score: float
    title: str
    reason: str = ""

    @property
    def duration_seconds(self) -> float:
        return self.end_seconds - self.start_seconds


class MediaProbe(BaseModel):
    """Minimal ffprobe result needed by the renderer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    path: str
    duration_seconds: float = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    has_audio: bool = False


class RenderConfig(BaseModel):
    """Local ffmpeg settings for deterministic portrait clip rendering."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    width: int = Field(default=1080, gt=0, le=4320)
    height: int = Field(default=1920, gt=0, le=7680)
    fps: int = Field(default=30, gt=0, le=120)
    video_codec: str = Field(default="libx264", pattern=r"^[A-Za-z0-9_]+$")
    audio_codec: str = Field(default="aac", pattern=r"^[A-Za-z0-9_]+$")
    preset: str = Field(default="veryfast", pattern=r"^[A-Za-z0-9_-]+$")
    crf: int = Field(default=23, ge=0, le=51)
    caption_font_size: int = Field(default=52, gt=0, le=200)
    caption_max_words: int = Field(default=7, gt=0, le=20)
    caption_max_seconds: float = Field(default=2.5, gt=0, le=10)

    @model_validator(mode="after")
    def _portrait(self) -> "RenderConfig":
        if self.height * 9 != self.width * 16:
            raise ValueError("render dimensions must have an exact 9:16 aspect ratio")
        return self


class StageCaps(BaseModel):
    """Hard cumulative limits for one recipe stage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_artifacts: int = Field(ge=0)
    max_artifact_bytes: int = Field(ge=0)
    max_cost_usd: float = Field(ge=0)

    @field_validator("max_cost_usd")
    @classmethod
    def _finite_cost(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("max_cost_usd must be finite")
        return value


def _default_stage_caps() -> dict[StageName, StageCaps]:
    return {
        StageName.TRANSCRIBE: StageCaps(
            max_artifacts=2,
            max_artifact_bytes=32 * 1024 * 1024,
            max_cost_usd=5.0,
        ),
        StageName.RANK: StageCaps(
            max_artifacts=1,
            max_artifact_bytes=2 * 1024 * 1024,
            max_cost_usd=2.0,
        ),
        StageName.RENDER: StageCaps(
            max_artifacts=10,
            max_artifact_bytes=1024 * 1024 * 1024,
            max_cost_usd=0,
        ),
        StageName.PUBLISH: StageCaps(
            max_artifacts=2,
            max_artifact_bytes=16 * 1024 * 1024,
            max_cost_usd=0,
        ),
    }


class AutoClipperLimits(BaseModel):
    """Run-level selection bounds and per-stage hard caps."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_source_duration_seconds: float = Field(default=6 * 60 * 60, gt=0)
    min_clip_seconds: float = Field(default=8, gt=0)
    max_clip_seconds: float = Field(default=90, gt=0)
    max_clips: int = Field(default=3, gt=0, le=100)
    stages: dict[StageName, StageCaps] = Field(default_factory=_default_stage_caps)

    @model_validator(mode="after")
    def _validate_limits(self) -> "AutoClipperLimits":
        if self.min_clip_seconds > self.max_clip_seconds:
            raise ValueError("min_clip_seconds cannot exceed max_clip_seconds")
        missing = set(StageName) - set(self.stages)
        if missing:
            names = ", ".join(sorted(stage.value for stage in missing))
            raise ValueError(f"missing stage caps: {names}")
        render = self.stages[StageName.RENDER]
        if render.max_artifacts < self.max_clips * 2:
            raise ValueError("render max_artifacts must allow video + captions per clip")
        return self


class StageUsage(BaseModel):
    """Observed cumulative usage for a stage."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    artifacts: int = Field(default=0, ge=0)
    artifact_bytes: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0, ge=0)


class ArtifactRecord(BaseModel):
    """A materialized output with a portable path and content checksum."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    path: str
    media_type: str
    bytes: int = Field(ge=0)
    sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class RenderedClip(BaseModel):
    """Rendered video and its matching caption sidecar."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    plan: ClipPlan
    width: int
    height: int
    video: ArtifactRecord
    captions: ArtifactRecord
    captions_burned: bool


class ClipManifest(BaseModel):
    """Content manifest for all generated clips."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "livepeer.auto_clipper_manifest.v1"
    source: ArtifactRecord
    source_duration_seconds: float
    clips: tuple[RenderedClip, ...]
    stage_usage: dict[StageName, StageUsage]


class PublishItem(BaseModel):
    """Agent-side publishing handoff; no external publishing is performed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    clip_id: str
    title: str
    description: str = ""
    video: ArtifactRecord
    captions: ArtifactRecord
    state: str = Field(default="prepared", pattern=r"^prepared$")


class PublishManifest(BaseModel):
    """Prepared artifact set suitable for an agent-side publisher."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = "livepeer.publish_manifest.v1"
    items: tuple[PublishItem, ...]


class AutoClipperRun(BaseModel):
    """Complete finite Auto-Clipper result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: MediaProbe
    selected_moments: tuple[ClipPlan, ...]
    rendered_clips: tuple[RenderedClip, ...]
    clip_manifest: ArtifactRecord
    publish_manifest: ArtifactRecord
    stage_usage: dict[StageName, StageUsage]
    output_dir: str


def coerce_words(
    values: Sequence[WordTiming | Mapping[str, Any]],
) -> tuple[WordTiming, ...]:
    """Parse word mappings at the public boundary without weakening validation."""

    return tuple(
        value if isinstance(value, WordTiming) else WordTiming.model_validate(value)
        for value in values
    )


def coerce_moments(
    values: Sequence[RankedMoment | Mapping[str, Any]],
) -> tuple[RankedMoment, ...]:
    """Parse ranker mappings at the public boundary."""

    return tuple(
        value if isinstance(value, RankedMoment) else RankedMoment.model_validate(value)
        for value in values
    )


def ensure_materialized_file(path: str | Path) -> Path:
    """Return an absolute regular-file path or raise a product-level error."""

    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise InputValidationError(f"source must be a materialized regular file: {source}")
    return source


__all__ = [
    "ArtifactRecord",
    "AutoClipperError",
    "AutoClipperLimits",
    "AutoClipperRun",
    "ClipManifest",
    "ClipPlan",
    "InputValidationError",
    "MediaProbe",
    "MomentRanker",
    "PublishItem",
    "PublishManifest",
    "RankedMoment",
    "RankingInput",
    "RankingRequest",
    "RankingResult",
    "RenderConfig",
    "RenderedClip",
    "RenderError",
    "StageCaps",
    "StageLimitExceeded",
    "StageName",
    "StageUsage",
    "WordTiming",
]
