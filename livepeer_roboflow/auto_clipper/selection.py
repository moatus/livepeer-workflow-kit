"""Transcript and ranked-moment validation plus deterministic selection."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Mapping

from pydantic import ValidationError

from .models import (
    AutoClipperLimits,
    ClipPlan,
    InputValidationError,
    RankedMoment,
    WordTiming,
    coerce_moments,
    coerce_words,
)


_TIMESTAMP_TOLERANCE_SECONDS = 0.001


def validate_word_transcript(
    words: Sequence[WordTiming | Mapping[str, Any]],
    *,
    source_duration_seconds: float,
) -> tuple[WordTiming, ...]:
    """Validate normalized words against the finite source timebase."""

    try:
        normalized = coerce_words(words)
    except ValidationError as exc:
        raise InputValidationError(f"invalid normalized word transcript: {exc}") from exc
    if not normalized:
        raise InputValidationError("normalized word transcript cannot be empty")

    previous_start = -1.0
    for index, word in enumerate(normalized):
        if word.start_seconds + _TIMESTAMP_TOLERANCE_SECONDS < previous_start:
            raise InputValidationError(
                f"word {index} starts before the preceding word on the source timebase"
            )
        if word.end_seconds > source_duration_seconds + _TIMESTAMP_TOLERANCE_SECONDS:
            raise InputValidationError(
                f"word {index} ends after the finite source duration"
            )
        previous_start = word.start_seconds
    return normalized


def validate_ranked_moments(
    moments: Sequence[RankedMoment | Mapping[str, Any]],
    *,
    source_duration_seconds: float,
    limits: AutoClipperLimits,
) -> tuple[RankedMoment, ...]:
    """Validate every proposed moment before any local rendering starts."""

    try:
        normalized = coerce_moments(moments)
    except ValidationError as exc:
        raise InputValidationError(f"invalid ranked moments: {exc}") from exc
    if not normalized:
        raise InputValidationError("ranker returned no moments")

    seen_ids: set[str] = set()
    for index, moment in enumerate(normalized):
        duration = moment.end_seconds - moment.start_seconds
        if duration < limits.min_clip_seconds:
            raise InputValidationError(
                f"moment {index} is shorter than min_clip_seconds "
                f"({duration:.3f}<{limits.min_clip_seconds:.3f})"
            )
        if duration > limits.max_clip_seconds:
            raise InputValidationError(
                f"moment {index} is longer than max_clip_seconds "
                f"({duration:.3f}>{limits.max_clip_seconds:.3f})"
            )
        if moment.end_seconds > source_duration_seconds + _TIMESTAMP_TOLERANCE_SECONDS:
            raise InputValidationError(
                f"moment {index} ends after the finite source duration"
            )
        if moment.clip_id is not None:
            if moment.clip_id in seen_ids:
                raise InputValidationError(f"duplicate clip_id: {moment.clip_id}")
            seen_ids.add(moment.clip_id)
    return normalized


def _overlaps(candidate: RankedMoment, selected: ClipPlan) -> bool:
    return (
        candidate.start_seconds < selected.end_seconds
        and candidate.end_seconds > selected.start_seconds
    )


def select_moments(
    moments: Sequence[RankedMoment | Mapping[str, Any]],
    *,
    source_duration_seconds: float,
    limits: AutoClipperLimits,
) -> tuple[ClipPlan, ...]:
    """Choose the highest-ranked non-overlapping intervals within ``max_clips``.

    Ranker order never controls selection implicitly: score descending is the
    primary order and source start time makes ties deterministic.
    """

    validated = validate_ranked_moments(
        moments,
        source_duration_seconds=source_duration_seconds,
        limits=limits,
    )
    ordered = sorted(
        enumerate(validated),
        key=lambda item: (-item[1].score, item[1].start_seconds, item[0]),
    )
    selected: list[ClipPlan] = []
    used_ids: set[str] = set()
    generated_id = 1
    for _, moment in ordered:
        if any(_overlaps(moment, existing) for existing in selected):
            continue
        clip_id = moment.clip_id or f"clip-{generated_id:03d}"
        while clip_id in used_ids:
            generated_id += 1
            clip_id = f"clip-{generated_id:03d}"
        selected.append(
            ClipPlan(
                clip_id=clip_id,
                start_seconds=moment.start_seconds,
                end_seconds=min(moment.end_seconds, source_duration_seconds),
                score=moment.score,
                title=moment.title,
                reason=moment.reason,
            )
        )
        used_ids.add(clip_id)
        generated_id += 1
        if len(selected) == limits.max_clips:
            break
    if not selected:
        raise InputValidationError("no non-overlapping moments could be selected")
    return tuple(selected)


__all__ = [
    "select_moments",
    "validate_ranked_moments",
    "validate_word_transcript",
]
