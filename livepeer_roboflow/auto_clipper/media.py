"""Local ffprobe inspection and ffmpeg portrait rendering."""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

from .captions import caption_cues, write_srt
from .manifests import artifact_record
from .models import (
    ClipPlan,
    InputValidationError,
    MediaProbe,
    RenderConfig,
    RenderedClip,
    RenderError,
    WordTiming,
    ensure_materialized_file,
)

# Bounded single-frame visual-input contract shared with the direct ``runner``
# image-understanding path (Decision 010): at most 512 pixels per side and 1 MiB.
VISION_FRAME_MAX_SIDE = 512
VISION_FRAME_MAX_BYTES = 1024 * 1024


def _binary(name: str) -> str:
    value = shutil.which(name)
    if value is None:
        raise RenderError(f"required local binary is unavailable: {name}")
    return value


def probe_media(
    source_path: str | Path,
    *,
    ffprobe_binary: str | None = None,
    timeout_seconds: float = 30,
) -> MediaProbe:
    """Inspect a materialized finite video without opening a network source."""

    source = ensure_materialized_file(source_path)
    command = [
        ffprobe_binary or _binary("ffprobe"),
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,width,height",
        "-of",
        "json",
        str(source),
    ]
    try:
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        payload = json.loads(completed.stdout)
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
    ) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise RenderError(f"ffprobe failed for {source}: {detail.strip()}") from exc

    video = next(
        (
            stream
            for stream in payload.get("streams", [])
            if stream.get("codec_type") == "video"
        ),
        None,
    )
    if video is None:
        raise InputValidationError(f"source has no video stream: {source}")
    try:
        duration = float(payload["format"]["duration"])
        width = int(video["width"])
        height = int(video["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise RenderError(f"ffprobe returned incomplete media metadata: {source}") from exc
    if not math.isfinite(duration) or duration <= 0:
        raise InputValidationError(f"source duration must be finite and positive: {source}")
    return MediaProbe(
        path=str(source),
        duration_seconds=duration,
        width=width,
        height=height,
        has_audio=any(
            stream.get("codec_type") == "audio"
            for stream in payload.get("streams", [])
        ),
    )


def render_clip(
    *,
    source_path: str | Path,
    words: Sequence[WordTiming],
    plan: ClipPlan,
    output_dir: Path,
    config: RenderConfig,
    ffmpeg_binary: str | None = None,
    timeout_seconds: float = 300,
) -> RenderedClip:
    """Render one cropped 9:16 MP4 with burned captions and an SRT sidecar."""

    source = ensure_materialized_file(source_path)
    output_dir = output_dir.resolve()
    if not output_dir.is_dir():
        raise InputValidationError(f"output directory does not exist: {output_dir}")

    captions_path = output_dir / f"{plan.clip_id}.srt"
    video_path = output_dir / f"{plan.clip_id}.mp4"
    if captions_path.exists() or video_path.exists():
        raise InputValidationError(
            f"refusing to overwrite existing clip artifacts for {plan.clip_id!r}"
        )
    cues = caption_cues(words, plan, config)
    write_srt(captions_path, cues)

    # clip_id validation guarantees a filter-safe relative sidecar filename.
    subtitle_filter = (
        f"subtitles=filename={captions_path.name}:"
        "force_style='Alignment=2,"
        f"FontSize={config.caption_font_size},"
        "MarginV=48,Outline=3,Shadow=1'"
    )
    video_filter = (
        f"scale={config.width}:{config.height}:"
        "force_original_aspect_ratio=increase,"
        f"crop={config.width}:{config.height},"
        f"{subtitle_filter}"
    )
    command = [
        ffmpeg_binary or _binary("ffmpeg"),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{plan.start_seconds:.6f}",
        "-t",
        f"{plan.duration_seconds:.6f}",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-map",
        "0:a?",
        "-vf",
        video_filter,
        "-r",
        str(config.fps),
        "-c:v",
        config.video_codec,
        "-preset",
        config.preset,
        "-crf",
        str(config.crf),
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        config.audio_codec,
        "-movflags",
        "+faststart",
        str(video_path),
    ]
    try:
        subprocess.run(
            command,
            cwd=output_dir,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        video_path.unlink(missing_ok=True)
        captions_path.unlink(missing_ok=True)
        detail = getattr(exc, "stderr", "") or str(exc)
        raise RenderError(
            f"ffmpeg failed for moment {plan.clip_id!r}: {detail.strip()}"
        ) from exc

    if not video_path.is_file() or video_path.stat().st_size == 0:
        captions_path.unlink(missing_ok=True)
        video_path.unlink(missing_ok=True)
        raise RenderError(f"ffmpeg produced no video for moment {plan.clip_id!r}")
    return RenderedClip(
        plan=plan,
        width=config.width,
        height=config.height,
        video=artifact_record(video_path, root=output_dir, media_type="video/mp4"),
        captions=artifact_record(
            captions_path,
            root=output_dir,
            media_type="application/x-subrip",
        ),
        captions_burned=True,
    )


def _image_dimensions(
    path: Path,
    *,
    ffprobe_binary: str | None = None,
    timeout_seconds: float = 15,
) -> tuple[int, int]:
    """Return the ``(width, height)`` of a decoded still image."""

    command = [
        ffprobe_binary or _binary("ffprobe"),
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height",
        "-of",
        "json",
        str(path),
    ]
    try:
        completed = subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
        stream = json.loads(completed.stdout).get("streams", [{}])[0]
        return int(stream["width"]), int(stream["height"])
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
        KeyError,
        IndexError,
        TypeError,
        ValueError,
    ) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise RenderError(f"ffprobe could not read frame dimensions for {path}: {detail}") from exc


def extract_preview_frame(
    source_path: str | Path,
    destination_stem: str | Path,
    *,
    max_side: int = VISION_FRAME_MAX_SIDE,
    max_bytes: int = VISION_FRAME_MAX_BYTES,
    ffmpeg_binary: str | None = None,
    ffprobe_binary: str | None = None,
    timeout_seconds: float = 30,
) -> tuple[Path, dict[str, Any]]:
    """Extract one bounded still frame from an already-materialized finite source.

    The frame is decoded locally from the single materialized file (no second
    upstream open), scaled to at most ``max_side`` pixels per side, and encoded
    as a JPEG no larger than ``max_bytes``. It is the single, bounded visual
    input handed to the portable vision graph on the T1 ``runner`` path so the
    stock pipeline samples exactly one frame instead of the whole recording.
    Returns the frame path plus provenance (``input_kind=extracted_frame`` and a
    ``sha256:`` checksum).
    """

    source = ensure_materialized_file(source_path)
    probe = probe_media(
        source,
        ffprobe_binary=ffprobe_binary,
        timeout_seconds=min(timeout_seconds, 30),
    )
    # Deterministic representative timestamp: the midpoint of the finite source.
    frame_timestamp = round(max(0.0, probe.duration_seconds / 2.0), 3)

    destination = Path(destination_stem).with_suffix(".jpg")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise InputValidationError(
            f"refusing to overwrite existing extracted frame: {destination}"
        )

    scale_filter = (
        f"scale='min({max_side},iw)':'min({max_side},ih)'"
        ":force_original_aspect_ratio=decrease"
    )
    command = [
        ffmpeg_binary or _binary("ffmpeg"),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{frame_timestamp:.6f}",
        "-i",
        str(source),
        "-map",
        "0:v:0",
        "-frames:v",
        "1",
        "-vf",
        scale_filter,
        "-q:v",
        "5",
        str(destination),
    ]
    try:
        subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        destination.unlink(missing_ok=True)
        detail = getattr(exc, "stderr", "") or str(exc)
        raise RenderError(f"ffmpeg could not extract a preview frame: {detail.strip()}") from exc

    if not destination.is_file() or destination.stat().st_size == 0:
        destination.unlink(missing_ok=True)
        raise RenderError("ffmpeg produced no extracted preview frame")

    frame_bytes = destination.stat().st_size
    if frame_bytes > max_bytes:
        destination.unlink(missing_ok=True)
        raise RenderError(
            f"extracted preview frame exceeds the {max_bytes}-byte visual-input cap"
        )
    width, height = _image_dimensions(destination, ffprobe_binary=ffprobe_binary)
    if width > max_side or height > max_side:
        destination.unlink(missing_ok=True)
        raise RenderError(
            f"extracted preview frame exceeds the {max_side}px visual-input cap"
        )

    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    return destination, {
        "input_kind": "extracted_frame",
        "sha256": f"sha256:{digest}",
        "bytes": frame_bytes,
        "width": width,
        "height": height,
        "max_side_pixels": max_side,
        "source_frame_timestamp_seconds": frame_timestamp,
    }


__all__ = [
    "VISION_FRAME_MAX_BYTES",
    "VISION_FRAME_MAX_SIDE",
    "extract_preview_frame",
    "probe_media",
    "render_clip",
]
