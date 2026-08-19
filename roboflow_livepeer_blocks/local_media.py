"""Local media utility blocks for portable Livepeer workflows."""

from __future__ import annotations

import hashlib
import math
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Type, Union

from pydantic import ConfigDict, Field

try:
    from inference.core.workflows.execution_engine.entities.base import OutputDefinition
    from inference.core.workflows.execution_engine.entities.types import (
        DICTIONARY_KIND,
        FLOAT_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        Selector,
    )
    from inference.core.workflows.prototypes.block import (
        AirGappedAvailability,
        BlockResult,
        WorkflowBlock,
        WorkflowBlockManifest,
    )
except ModuleNotFoundError:  # pragma: no cover - lightweight authoring path
    from .block import (
        DICTIONARY_KIND,
        FLOAT_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        AirGappedAvailability,
        BlockResult,
        OutputDefinition,
        Selector,
        WorkflowBlock,
        WorkflowBlockManifest,
    )


LOCAL_MEDIA_TRIM_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_local_media_trim@v1"
DEFAULT_TRIM_OUTPUT_DIR = "artifacts/local-media-trims"

LOCAL_MEDIA_TRIM_LONG_DESCRIPTION = """
Trim one local audio or video file to a transcript-backed highlight segment.
The block is local-only and does not use a Livepeer provider, runtime, token,
signer, or network path. It accepts transcript chunks from an upstream
transcription block, optionally honors a short selection/ranking string, then
uses the installed ffmpeg binary to write the clipped artifact.
"""


@dataclass(frozen=True)
class HighlightSegment:
    start_seconds: float
    end_seconds: float
    text: str
    source: Mapping[str, Any]
    reason: str


class LocalMediaTrimError(ValueError):
    """Stable local media trim failure."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


class LocalMediaTrimDriver:
    """Small local driver that selects and trims a media highlight."""

    def trim(
        self,
        *,
        media_path: str,
        transcript_chunks: List[Any],
        selection_text: str = "",
        output_dir: str = DEFAULT_TRIM_OUTPUT_DIR,
        start_padding_seconds: float = 0.25,
        end_padding_seconds: float = 0.75,
        max_duration_seconds: float = 12.0,
        output_extension: str = "",
    ) -> Dict[str, Any]:
        source = Path(media_path)
        if not source.is_file():
            raise LocalMediaTrimError(
                "local_media_input_invalid",
                "media_path must point to a readable local file",
            )
        max_duration = _positive_float(
            max_duration_seconds,
            field="max_duration_seconds",
            code="local_media_max_duration_invalid",
        )
        start_padding = _non_negative_float(
            start_padding_seconds,
            field="start_padding_seconds",
            code="local_media_padding_invalid",
        )
        end_padding = _non_negative_float(
            end_padding_seconds,
            field="end_padding_seconds",
            code="local_media_padding_invalid",
        )
        segments = _coerce_segments(transcript_chunks)
        selected = _select_segment(segments, str(selection_text or ""))
        start = max(0.0, selected.start_seconds - start_padding)
        end = max(start + 0.001, selected.end_seconds + end_padding)
        if end - start > max_duration:
            center = (start + end) / 2.0
            half = max_duration / 2.0
            start = max(0.0, center - half)
            end = start + max_duration
        media_duration = _probe_duration_seconds(source)
        if media_duration is not None:
            start = min(start, max(0.0, media_duration - 0.001))
            end = min(end, media_duration)
            if end <= start:
                end = min(media_duration, start + min(max_duration, 1.0))
        duration = max(0.001, end - start)
        destination = _destination_path(
            source=source,
            output_dir=Path(output_dir or DEFAULT_TRIM_OUTPUT_DIR),
            start_seconds=start,
            end_seconds=end,
            output_extension=output_extension,
        )
        destination.parent.mkdir(parents=True, exist_ok=True)
        _run_ffmpeg_trim(source, destination, start_seconds=start, duration_seconds=duration)
        if not destination.is_file() or destination.stat().st_size <= 0:
            raise LocalMediaTrimError(
                "local_media_trim_failed",
                "ffmpeg did not create a non-empty clipped artifact",
            )
        return {
            "clip_path": str(destination),
            "start_seconds": round(start, 6),
            "end_seconds": round(end, 6),
            "duration_seconds": round(duration, 6),
            "caption": _caption(selected.text),
            "segment": {
                "start": selected.start_seconds,
                "end": selected.end_seconds,
                "text": selected.text,
                "source": dict(selected.source),
            },
            "selection_reason": selected.reason,
            "artifacts": {
                "clip_path": str(destination),
                "bytes": destination.stat().st_size,
            },
        }


class LivepeerLocalMediaTrimManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Local Media Trim",
            "version": "v1",
            "short_description": "Trim local media to a transcript-backed highlight segment.",
            "long_description": LOCAL_MEDIA_TRIM_LONG_DESCRIPTION,
            "license": "Apache-2.0",
            "block_type": "transform",
            "search_keywords": [
                "livepeer",
                "local",
                "media",
                "trim",
                "clip",
                "highlight",
                "transcript",
            ],
            "ui_manifest": {
                "section": "transform",
                "icon": "fal fa-scissors",
                "blockPriority": 12,
            },
            "local_execution": {
                "provider_required": False,
                "driver_id": "local.media.trim.ffmpeg@v1",
            },
        }
    )

    type: Literal[LOCAL_MEDIA_TRIM_BLOCK_TYPE, "LivepeerLocalMediaTrim"]
    media_path: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Local source media path to trim.",
        examples=["$inputs.audio_path", "/tmp/source.mp3"],
    )
    transcript_chunks: Union[Selector(kind=[LIST_OF_VALUES_KIND]), List[Any]] = Field(
        description="Transcript chunks or segments with start/end/text fields.",
        examples=["$steps.transcribe.chunks"],
    )
    selection_text: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Optional short ranking output, phrase, or timestamp range.",
        examples=["$steps.select_highlight.text", "12.5-18.0"],
    )
    output_dir: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default=DEFAULT_TRIM_OUTPUT_DIR,
        description="Directory where the clipped artifact is written.",
        examples=[DEFAULT_TRIM_OUTPUT_DIR],
    )
    start_padding_seconds: Union[Selector(kind=[FLOAT_KIND]), float] = Field(
        default=0.25,
        ge=0.0,
        description="Seconds to include before the selected segment.",
    )
    end_padding_seconds: Union[Selector(kind=[FLOAT_KIND]), float] = Field(
        default=0.75,
        ge=0.0,
        description="Seconds to include after the selected segment.",
    )
    max_duration_seconds: Union[Selector(kind=[FLOAT_KIND]), float] = Field(
        default=12.0,
        gt=0.0,
        description="Maximum duration of the clipped artifact.",
    )
    output_extension: Union[Selector(kind=[STRING_KIND]), str] = Field(
        default="",
        description="Optional output extension; defaults to the source extension.",
        examples=["mp3", "mp4", "wav"],
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="clip_path", kind=[STRING_KIND]),
            OutputDefinition(name="start_seconds", kind=[FLOAT_KIND]),
            OutputDefinition(name="end_seconds", kind=[FLOAT_KIND]),
            OutputDefinition(name="duration_seconds", kind=[FLOAT_KIND]),
            OutputDefinition(name="caption", kind=[STRING_KIND]),
            OutputDefinition(name="segment", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="selection_reason", kind=[STRING_KIND]),
            OutputDefinition(name="artifacts", kind=[DICTIONARY_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(available=True, reason="local_ffmpeg")

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerLocalMediaTrimV1(WorkflowBlock):
    def __init__(self, driver: LocalMediaTrimDriver | None = None) -> None:
        self._driver = driver or LocalMediaTrimDriver()

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return []

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerLocalMediaTrimManifest

    def run(
        self,
        media_path: str,
        transcript_chunks: List[Any],
        selection_text: str = "",
        output_dir: str = DEFAULT_TRIM_OUTPUT_DIR,
        start_padding_seconds: float = 0.25,
        end_padding_seconds: float = 0.75,
        max_duration_seconds: float = 12.0,
        output_extension: str = "",
    ) -> BlockResult:
        try:
            return self._driver.trim(
                media_path=media_path,
                transcript_chunks=transcript_chunks,
                selection_text=selection_text,
                output_dir=output_dir,
                start_padding_seconds=start_padding_seconds,
                end_padding_seconds=end_padding_seconds,
                max_duration_seconds=max_duration_seconds,
                output_extension=output_extension,
            )
        except LocalMediaTrimError:
            raise
        except Exception as exc:
            raise LocalMediaTrimError(
                "local_media_trim_failed",
                "local media trim failed",
            ) from exc


def _coerce_segments(chunks: List[Any]) -> List[HighlightSegment]:
    segments: List[HighlightSegment] = []
    for index, item in enumerate(chunks or []):
        if not isinstance(item, Mapping):
            continue
        start = _first_number(
            item,
            ("start", "start_seconds", "start_time", "timestamp_start"),
        )
        if start is None or start < 0:
            continue
        end = _first_number(item, ("end", "end_seconds", "end_time", "timestamp_end"))
        if end is None or end <= start:
            duration = _first_number(item, ("duration", "duration_seconds"))
            if duration is None or duration <= 0:
                continue
            end = start + duration
        text = str(item.get("text") or item.get("transcript") or "").strip()
        if not text:
            continue
        segments.append(
            HighlightSegment(
                start_seconds=float(start),
                end_seconds=float(end),
                text=text,
                source=item,
                reason=f"transcript_chunk_{index}",
            )
        )
    if not segments:
        raise LocalMediaTrimError(
            "local_media_transcript_chunks_invalid",
            "transcript_chunks must include at least one chunk with text and timing",
        )
    return segments


def _select_segment(
    segments: List[HighlightSegment],
    selection_text: str,
) -> HighlightSegment:
    requested_range = _parse_requested_range(selection_text)
    if requested_range is not None:
        start, end = requested_range
        best = max(
            segments,
            key=lambda segment: _overlap_seconds(
                start,
                end,
                segment.start_seconds,
                segment.end_seconds,
            ),
        )
        if _overlap_seconds(start, end, best.start_seconds, best.end_seconds) > 0:
            return HighlightSegment(
                start_seconds=min(start, best.start_seconds),
                end_seconds=max(end, best.end_seconds),
                text=best.text,
                source=best.source,
                reason="selection_timestamp_range",
            )
    selection_tokens = _tokens(selection_text)
    if selection_tokens:
        best = max(
            segments,
            key=lambda segment: len(selection_tokens & _tokens(segment.text)),
        )
        if selection_tokens & _tokens(best.text):
            return HighlightSegment(
                start_seconds=best.start_seconds,
                end_seconds=best.end_seconds,
                text=best.text,
                source=best.source,
                reason="selection_text_overlap",
            )
    best = max(segments, key=lambda segment: len(segment.text.strip()))
    return HighlightSegment(
        start_seconds=best.start_seconds,
        end_seconds=best.end_seconds,
        text=best.text,
        source=best.source,
        reason="longest_transcript_chunk",
    )


def _first_number(item: Mapping[str, Any], keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = item.get(key)
        if isinstance(value, bool) or value is None:
            continue
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(parsed):
            return parsed
    return None


def _parse_requested_range(value: str) -> tuple[float, float] | None:
    pattern = re.compile(
        r"(?P<start>(?:\d+:)?\d+(?:\.\d+)?)\s*(?:-|to|until|through)\s*"
        r"(?P<end>(?:\d+:)?\d+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    match = pattern.search(value or "")
    if not match:
        return None
    start = _parse_timestamp(match.group("start"))
    end = _parse_timestamp(match.group("end"))
    if start is None or end is None or end <= start:
        return None
    return start, end


def _parse_timestamp(value: str) -> float | None:
    parts = value.split(":")
    try:
        if len(parts) == 1:
            parsed = float(parts[0])
        elif len(parts) == 2:
            parsed = int(parts[0]) * 60 + float(parts[1])
        else:
            return None
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def _overlap_seconds(left_start: float, left_end: float, right_start: float, right_end: float) -> float:
    return max(0.0, min(left_end, right_end) - max(left_start, right_start))


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", value.lower())
        if len(token) > 2
    }


def _caption(value: str) -> str:
    normalized = " ".join(str(value or "").split())
    if len(normalized) <= 180:
        return normalized
    return normalized[:177].rstrip() + "..."


def _positive_float(value: Any, *, field: str, code: str) -> float:
    parsed = _float(value, field=field, code=code)
    if parsed <= 0:
        raise LocalMediaTrimError(code, f"{field} must be positive")
    return parsed


def _non_negative_float(value: Any, *, field: str, code: str) -> float:
    parsed = _float(value, field=field, code=code)
    if parsed < 0:
        raise LocalMediaTrimError(code, f"{field} must be non-negative")
    return parsed


def _float(value: Any, *, field: str, code: str) -> float:
    if isinstance(value, bool):
        raise LocalMediaTrimError(code, f"{field} must be a finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise LocalMediaTrimError(code, f"{field} must be a finite number") from exc
    if not math.isfinite(parsed):
        raise LocalMediaTrimError(code, f"{field} must be a finite number")
    return parsed


def _probe_duration_seconds(path: Path) -> float | None:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    try:
        completed = subprocess.run(
            command,
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    try:
        parsed = float(completed.stdout.strip())
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def _destination_path(
    *,
    source: Path,
    output_dir: Path,
    start_seconds: float,
    end_seconds: float,
    output_extension: str,
) -> Path:
    extension = output_extension.strip() or source.suffix or ".mp4"
    if not extension.startswith("."):
        extension = "." + extension
    if not re.fullmatch(r"\.[A-Za-z0-9]+", extension):
        raise LocalMediaTrimError(
            "local_media_output_extension_invalid",
            "output_extension must be a simple file extension",
        )
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", source.stem).strip("._") or "media"
    digest = hashlib.sha256(
        f"{source.resolve()}:{start_seconds:.6f}:{end_seconds:.6f}".encode("utf-8")
    ).hexdigest()[:12]
    return output_dir / f"{stem}_{int(start_seconds * 1000)}_{int(end_seconds * 1000)}_{digest}{extension.lower()}"


def _run_ffmpeg_trim(
    source: Path,
    destination: Path,
    *,
    start_seconds: float,
    duration_seconds: float,
) -> None:
    copy_command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        f"{start_seconds:.6f}",
        "-i",
        str(source),
        "-t",
        f"{duration_seconds:.6f}",
        "-map",
        "0",
        "-c",
        "copy",
        "-avoid_negative_ts",
        "make_zero",
        str(destination),
    ]
    transcode_command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-ss",
        f"{start_seconds:.6f}",
        "-i",
        str(source),
        "-t",
        f"{duration_seconds:.6f}",
        str(destination),
    ]
    for command in (copy_command, transcode_command):
        try:
            completed = subprocess.run(
                command,
                check=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LocalMediaTrimError(
                "local_media_ffmpeg_unavailable",
                "ffmpeg is required for local media trimming",
            ) from exc
        if completed.returncode == 0:
            return
    raise LocalMediaTrimError(
        "local_media_trim_failed",
        "ffmpeg could not trim the requested media segment",
    )


__all__ = [
    "DEFAULT_TRIM_OUTPUT_DIR",
    "LOCAL_MEDIA_TRIM_BLOCK_TYPE",
    "LivepeerLocalMediaTrimManifest",
    "LivepeerLocalMediaTrimV1",
    "LocalMediaTrimDriver",
    "LocalMediaTrimError",
]
