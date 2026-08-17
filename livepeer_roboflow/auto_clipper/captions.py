"""Caption cue construction and SubRip serialization."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .models import ClipPlan, InputValidationError, RenderConfig, WordTiming


@dataclass(frozen=True)
class CaptionCue:
    start_seconds: float
    end_seconds: float
    text: str


def caption_cues(
    words: Sequence[WordTiming],
    plan: ClipPlan,
    config: RenderConfig,
) -> tuple[CaptionCue, ...]:
    """Group source-timestamped words into clip-relative caption cues."""

    included = [
        word
        for word in words
        if word.end_seconds > plan.start_seconds
        and word.start_seconds < plan.end_seconds
    ]
    if not included:
        raise InputValidationError(
            f"selected moment {plan.clip_id!r} contains no transcript words"
        )

    result: list[CaptionCue] = []
    group: list[WordTiming] = []
    for word in included:
        if group:
            proposed_seconds = word.end_seconds - group[0].start_seconds
            if (
                len(group) >= config.caption_max_words
                or proposed_seconds > config.caption_max_seconds
            ):
                result.append(_cue(group, plan))
                group = []
        group.append(word)
    if group:
        result.append(_cue(group, plan))
    return tuple(result)


def _cue(words: Sequence[WordTiming], plan: ClipPlan) -> CaptionCue:
    start = max(0.0, words[0].start_seconds - plan.start_seconds)
    end = min(plan.duration_seconds, words[-1].end_seconds - plan.start_seconds)
    # A cue must remain visible even when a boundary-clamped word barely
    # intersects the selected moment.
    end = max(end, min(plan.duration_seconds, start + 0.05))
    return CaptionCue(
        start_seconds=start,
        end_seconds=end,
        text=" ".join(word.text for word in words),
    )


def _srt_timestamp(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def render_srt(cues: Sequence[CaptionCue]) -> str:
    """Return normalized UTF-8 SubRip content."""

    blocks = [
        (
            f"{index}\n"
            f"{_srt_timestamp(cue.start_seconds)} --> "
            f"{_srt_timestamp(cue.end_seconds)}\n"
            f"{cue.text}"
        )
        for index, cue in enumerate(cues, start=1)
    ]
    return "\n\n".join(blocks) + "\n"


def write_srt(path: Path, cues: Sequence[CaptionCue]) -> None:
    """Write a caption sidecar atomically."""

    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(render_srt(cues), encoding="utf-8")
    temporary.replace(path)


__all__ = ["CaptionCue", "caption_cues", "render_srt", "write_srt"]
