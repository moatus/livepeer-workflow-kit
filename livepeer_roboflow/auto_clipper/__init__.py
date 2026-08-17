"""Standalone finite-source Auto-Clipper core.

Public callers supply a materialized video, normalized word timestamps, and
either a ranking callable or an already-computed ranking result. The core
validates/selects moments, renders captioned 9:16 clips locally, and returns
checksummed clip and publishing manifests.
"""

from .budget import StageLedger
from .captions import CaptionCue, caption_cues, render_srt
from .manifests import (
    artifact_record,
    build_clip_manifest,
    build_publish_manifest,
    manifest_json_bytes,
    sha256_file,
)
from .media import extract_preview_frame, probe_media, render_clip
from .models import (
    ArtifactRecord,
    AutoClipperError,
    AutoClipperLimits,
    AutoClipperRun,
    ClipManifest,
    ClipPlan,
    InputValidationError,
    MediaProbe,
    MomentRanker,
    PublishItem,
    PublishManifest,
    RankedMoment,
    RankingInput,
    RankingRequest,
    RankingResult,
    RenderConfig,
    RenderedClip,
    RenderError,
    StageCaps,
    StageLimitExceeded,
    StageName,
    StageUsage,
    WordTiming,
)
from .runner import AutoClipperRunner, run_auto_clipper
from .recipe import (
    AUTO_CLIPPER_RECIPE_NAME,
    AUTO_CLIPPER_RECIPE_VERSION,
    AutoClipperRuntimeRecipe,
    default_runtime_recipe_registry,
    materialize_finite_source,
    transcript_candidates,
)
from .recorded import (
    RUNNER_PROVENANCE,
    RecordedRanker,
    RecordedTranscriber,
    recorded_transcription_offering,
    runner_vision_provenance,
)
from .selection import (
    select_moments,
    validate_ranked_moments,
    validate_word_transcript,
)

__all__ = [
    "ArtifactRecord",
    "AutoClipperError",
    "AutoClipperLimits",
    "AutoClipperRun",
    "AutoClipperRunner",
    "AutoClipperRuntimeRecipe",
    "AUTO_CLIPPER_RECIPE_NAME",
    "AUTO_CLIPPER_RECIPE_VERSION",
    "CaptionCue",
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
    "RecordedRanker",
    "RecordedTranscriber",
    "RenderConfig",
    "RenderedClip",
    "RenderError",
    "RUNNER_PROVENANCE",
    "StageCaps",
    "StageLedger",
    "StageLimitExceeded",
    "StageName",
    "StageUsage",
    "WordTiming",
    "artifact_record",
    "build_clip_manifest",
    "build_publish_manifest",
    "caption_cues",
    "extract_preview_frame",
    "manifest_json_bytes",
    "probe_media",
    "recorded_transcription_offering",
    "render_clip",
    "render_srt",
    "run_auto_clipper",
    "runner_vision_provenance",
    "default_runtime_recipe_registry",
    "materialize_finite_source",
    "transcript_candidates",
    "select_moments",
    "sha256_file",
    "validate_ranked_moments",
    "validate_word_transcript",
]
