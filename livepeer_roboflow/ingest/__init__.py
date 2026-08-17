"""Library ingest: source adapters, normalized AV plans, and lifecycle ownership."""

from .adapters import (
    BrowserAdapter,
    CommandAdapter,
    DeviceAdapter,
    FileAdapter,
    FfmpegFanoutAdapter,
    HlsAdapter,
    HttpAdapter,
    MediaMtxAdapter,
    MicrophoneAdapter,
    ObsAdapter,
    RtmpPullAdapter,
    RtspAdapter,
    ScreenAdapter,
    SourceAdapter,
)
from .audio import RuntimeAudioTranscriptionRunner
from .models import (
    AdapterRequirements,
    AudioTap,
    DoctorResult,
    ListenerPlan,
    PreflightResult,
    SourceContext,
    SourcePlan,
    SourceResolutionError,
)
from .pipeline import (
    AVInferencePipelineRunner,
    InferencePipelineWorkflowRunner,
    workflow_uses_image_input,
)
from .pts import AudioPtsSpan, MediaPtsTracker, TimestampedPcmReader
from .registry import (
    ChainedResolvedSource,
    ResolvedSource,
    SourceAdapterRegistry,
    default_registry,
    resolve_source,
)
from .templates import (
    TemplateValidationError,
    YamlTemplateAdapter,
    load_template_adapter,
    validate_template_definition,
)

__all__ = [
    "AdapterRequirements",
    "AVInferencePipelineRunner",
    "AudioTap",
    "BrowserAdapter",
    "CommandAdapter",
    "ChainedResolvedSource",
    "DeviceAdapter",
    "DoctorResult",
    "FileAdapter",
    "FfmpegFanoutAdapter",
    "HlsAdapter",
    "HttpAdapter",
    "InferencePipelineWorkflowRunner",
    "ListenerPlan",
    "MediaMtxAdapter",
    "MicrophoneAdapter",
    "ObsAdapter",
    "PreflightResult",
    "ResolvedSource",
    "RtmpPullAdapter",
    "RuntimeAudioTranscriptionRunner",
    "RtspAdapter",
    "ScreenAdapter",
    "SourceAdapter",
    "SourceAdapterRegistry",
    "SourceContext",
    "SourcePlan",
    "SourceResolutionError",
    "TemplateValidationError",
    "YamlTemplateAdapter",
    "default_registry",
    "load_template_adapter",
    "resolve_source",
    "validate_template_definition",
    "workflow_uses_image_input",
    "AudioPtsSpan",
    "MediaPtsTracker",
    "TimestampedPcmReader",
]
