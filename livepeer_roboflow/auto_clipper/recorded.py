"""Deterministic, clearly-synthetic recorded providers plus real-vision proof
helpers for the explicit T1 ``runner`` Auto-Clipper development path
(Decision 011).

Transcription and moment ranking are **recorded** stand-ins: deterministic,
obviously synthetic, no network and no paid calls. Their word timestamps are
model-shaped synthetic timestamps (evenly spaced, strictly monotonic, bounded
inside the finite source) — they are NOT model-returned. Every recorded result
is stamped ``recorded=True`` / ``provider="runner"`` / ``payment_handling="none"``
/ ``testing_tier="T1"`` / ``t2_eligible=False`` with zero cost and no paid
identifiers.

Vision is different: it runs for real against the explicit already-running
self-hosted binding over one locally extracted frame. ``runner_vision_provenance``
validates that real result fail-closed and stamps it ``recorded=False`` (see its
docstring). The recorded providers never prove model quality, catalog
compatibility, routing, payment, or settlement, and are never T2-eligible.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .media import probe_media
from .models import InputValidationError

# Shared Decision-010/011 T1 identity: explicit, non-paid, T2-ineligible. It is
# attached to every ``runner`` result so an auditor can never mistake a T1 run
# for a paid T2 one.
RUNNER_T1_PROVENANCE: dict[str, Any] = {
    "execution_mode": "self_hosted",
    "payment_handling": "none",
    "testing_tier": "T1",
    "t2_eligible": False,
}

# Recorded capabilities (transcription, ranking) are deterministic synthetic
# stand-ins: ``recorded=True``.
RUNNER_RECORDED_PROVENANCE: dict[str, Any] = {**RUNNER_T1_PROVENANCE, "recorded": True}

# Real self-hosted vision is a genuine model call over one bounded frame; it is
# T1/non-paid but NOT recorded: ``recorded=False``.
RUNNER_VISION_PROVENANCE: dict[str, Any] = {**RUNNER_T1_PROVENANCE, "recorded": False}

# Back-compat alias: the recorded-capability stamp.
RUNNER_PROVENANCE = RUNNER_RECORDED_PROVENANCE

RECORDED_TRANSCRIPTION_CAPABILITY = "openai:audio-transcriptions"
RECORDED_TRANSCRIPTION_OFFERING = "recorded-synthetic-stt"
RECORDED_RANKING_CAPABILITY = "openai:chat-completions"
RECORDED_RANKING_OFFERING = "recorded-synthetic-ranker"

# A tiny, fixed, obviously-placeholder vocabulary. The words carry no meaning;
# they exist only to exercise word-timestamped caption rendering deterministically.
_SYNTHETIC_VOCABULARY = (
    "recorded",
    "synthetic",
    "clip",
    "moment",
    "highlight",
    "segment",
    "sample",
    "preview",
)


class RecordedTranscriberOffering:
    """A minimal offering shape mirroring the paid provider's selection result."""

    def __init__(self) -> None:
        self.capability = RECORDED_TRANSCRIPTION_CAPABILITY
        self.offering = RECORDED_TRANSCRIPTION_OFFERING


def recorded_transcription_offering() -> RecordedTranscriberOffering:
    return RecordedTranscriberOffering()


class RecordedTranscriber:
    """Deterministic word-timestamped transcript over the finite source timebase.

    Word timestamps are model-shaped and strictly monotonic, spaced evenly across
    the source's ffprobe duration and clamped inside it, so the downstream
    validator, ranker, and renderer behave exactly as on the paid path — only the
    lexical content is synthetic.
    """

    def __init__(self, *, words_per_second: float = 2.0) -> None:
        self.words_per_second = max(0.25, float(words_per_second))
        self.closed = False

    def transcribe_audio_file(
        self,
        source_path: str,
        *,
        chunk_size_seconds: float | None = None,
        capability: str | None = None,
        offering: str | None = None,
        response_format: str | None = None,
        max_total_units: int | None = None,
        **_ignored: Any,
    ) -> dict[str, Any]:
        del chunk_size_seconds, capability, offering, response_format, max_total_units
        probe = probe_media(source_path)
        duration = float(probe.duration_seconds)
        step = 1.0 / self.words_per_second
        count = max(1, int(duration // step))
        words: list[dict[str, Any]] = []
        for index in range(count):
            start = round(index * step, 3)
            end = round(min(start + step * 0.6, duration - 0.001), 3)
            if end <= start:
                # Degenerate final slot on a very short source; stop cleanly.
                break
            words.append(
                {
                    "word": _SYNTHETIC_VOCABULARY[index % len(_SYNTHETIC_VOCABULARY)],
                    "start": start,
                    "end": end,
                }
            )
        if not words:
            # Guarantee at least one valid word for the smallest finite source.
            words.append(
                {
                    "word": _SYNTHETIC_VOCABULARY[0],
                    "start": 0.0,
                    "end": round(min(step * 0.6, duration - 0.001), 3) or 0.001,
                }
            )
        return {
            "text": " ".join(word["word"] for word in words),
            "segments": [],
            "words": words,
            "word_timestamps_available": True,
            "timestamp_source": "recorded_synthetic",
            "actual_units": 0,
            "job_ids": [],
            "work_ids": [],
            "usage": {"cost_usd": 0.0, **RUNNER_PROVENANCE},
        }

    def close(self) -> None:
        self.closed = True


class RecordedRanker:
    """Deterministic moment ranking over already-bounded transcript candidates.

    Selects the first ``max_output_moments`` candidates (they are already ordered
    and non-overlapping by construction) and assigns descending deterministic
    scores. No model call, no network, no cost.
    """

    def __init__(self) -> None:
        self.closed = False

    def rank_moments(
        self,
        candidates: Sequence[Mapping[str, Any]],
        *,
        provider: str = "runner",
        max_total_units: int | None = None,
        max_output_moments: int | None = None,
        max_tokens: int | None = None,
        **_ignored: Any,
    ) -> dict[str, Any]:
        del max_total_units, max_tokens
        ordered = list(candidates)
        limit = len(ordered) if max_output_moments is None else max(0, int(max_output_moments))
        selected = ordered[:limit]
        ranked_moments: list[dict[str, Any]] = []
        for index, candidate in enumerate(selected):
            text = str(candidate.get("text") or "").strip()
            title = " ".join(text.split()[:6]) or f"Recorded moment {index + 1}"
            ranked_moments.append(
                {
                    **candidate,
                    "score": round(1.0 - index * 0.1, 3),
                    "title": title[:160],
                    "reason": "deterministic recorded selection (T1, non-paid)",
                }
            )
        return {
            "provider": "runner",
            "capability": RECORDED_RANKING_CAPABILITY,
            "offering": RECORDED_RANKING_OFFERING,
            "actual_units": 0,
            "job_id": None,
            "work_id": None,
            "ranked_moments": ranked_moments,
            "usage": {"cost_usd": 0.0, **RUNNER_PROVENANCE},
        }

    def close(self) -> None:
        self.closed = True


def _sha_hex(value: Any) -> str:
    """Normalize a ``sha256:<hex>`` or bare-hex value to lowercase hex."""

    text = str(value or "").strip().lower()
    return text.split(":", 1)[-1] if text else ""


VISION_FRAME_MAX_SIDE = 512
VISION_FRAME_MAX_BYTES = 1024 * 1024


def _as_int(value: Any) -> int | None:
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result


def runner_vision_provenance(
    vision_usage: Mapping[str, Any],
    frame_meta: Mapping[str, Any],
) -> dict[str, Any]:
    """Stamp a REAL self-hosted single-frame vision result as T1 (not recorded).

    The portable graph runs for real against the explicit already-running
    self-hosted vision binding, over exactly one locally extracted frame. Unlike
    the recorded transcription/ranking stand-ins, this vision call is genuine:
    the result is stamped ``recorded=False`` and its real capability/offering are
    preserved.

    Two SHA-256s are kept **distinct and never equated**: ``extracted_frame_sha256``
    is the SHA of the local JPEG we hand to the pipeline, and ``model_input_sha256``
    is the authoritative hash the workflow reports for the bytes it actually sent
    the model. They legitimately differ because stock ``InferencePipeline``
    decodes our JPEG and the block re-encodes the numpy frame before sending it,
    so byte identity is NOT required.

    This is fail-closed. It **raises** ``InputValidationError`` unless the real
    workflow usage proves exactly one bounded image operation: ``actual_units``
    and ``max_total_units`` both equal one, no video uploaded, the input is an
    image, zero cost with no paid job/work identifiers, a valid extracted-frame
    SHA-256 and a valid reported ``model_input_sha256``, and model-input
    dimensions that equal the extracted frame's dimensions and stay within the
    512px / 1 MiB bound. Units, hashes, and metadata are never synthesized on top
    of missing or invalid usage.
    """

    frame_hex = _sha_hex(frame_meta.get("sha256"))
    reported_hex = _sha_hex(vision_usage.get("model_input_sha256"))
    actual_units = vision_usage.get("actual_units")
    max_units = vision_usage.get("max_total_units")
    cost = vision_usage.get("cost_usd")
    job_ids = vision_usage.get("job_ids") or []
    work_ids = vision_usage.get("work_ids") or []
    jobs_opened = vision_usage.get("jobs_opened") or 0

    frame_width = _as_int(frame_meta.get("width"))
    frame_height = _as_int(frame_meta.get("height"))
    model_width = _as_int(vision_usage.get("model_input_width"))
    model_height = _as_int(vision_usage.get("model_input_height"))
    model_bytes = _as_int(vision_usage.get("model_input_bytes"))

    problems: list[str] = []
    if actual_units != 1:
        problems.append("vision must report exactly one image unit (actual_units=1)")
    if max_units != 1:
        problems.append("vision max_total_units must equal one")
    if vision_usage.get("model_input_kind") != "image":
        problems.append("vision model input must be an image")
    if vision_usage.get("video_uploaded_to_model") is not False:
        problems.append("no video payload may be uploaded to the model")
    try:
        cost_value = float(cost) if cost is not None else 0.0
    except (TypeError, ValueError):
        cost_value = -1.0
    if cost_value != 0.0:
        problems.append("runner self-hosted vision must be zero cost")
    if job_ids or work_ids or int(jobs_opened or 0) != 0:
        problems.append("runner self-hosted vision must carry no paid job/work identifiers")
    if len(frame_hex) != 64:
        problems.append("extracted frame SHA-256 is missing or malformed")
    if len(reported_hex) != 64:
        problems.append("vision result did not report a valid model_input_sha256")
    if frame_width is None or frame_height is None or frame_width <= 0 or frame_height <= 0:
        problems.append("extracted frame dimensions are missing or invalid")
    if model_width is None or model_height is None or model_width <= 0 or model_height <= 0:
        problems.append("vision result did not report valid model_input dimensions")
    else:
        if (frame_width, frame_height) != (model_width, model_height):
            problems.append(
                "vision model_input dimensions do not equal the extracted frame dimensions"
            )
        if model_width > VISION_FRAME_MAX_SIDE or model_height > VISION_FRAME_MAX_SIDE:
            problems.append(
                f"vision model_input dimensions exceed {VISION_FRAME_MAX_SIDE}px per side"
            )
    if model_bytes is None or model_bytes <= 0 or model_bytes > VISION_FRAME_MAX_BYTES:
        problems.append(
            f"vision model_input_bytes must be positive and at most {VISION_FRAME_MAX_BYTES}"
        )
    if problems:
        raise InputValidationError(
            "runner self-hosted vision proof failed: " + "; ".join(problems)
        )

    # Preserve the real capability/offering already present in ``vision_usage``.
    stamped = dict(vision_usage)
    stamped.update(
        {
            "provider": "runner",
            **RUNNER_VISION_PROVENANCE,
            "input_kind": "extracted_frame",
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "sampled_frame_count": 1,
            "operation_count": 1,
            "actual_units": 1,
            "max_total_units": 1,
            "jobs_opened": 0,
            "job_ids": [],
            "work_ids": [],
            "cost_usd": 0.0,
            # Distinct, never equated: local frame vs. authoritative model input.
            "extracted_frame_sha256": f"sha256:{frame_hex}",
            "model_input_sha256": reported_hex,
            "model_input_width": model_width,
            "model_input_height": model_height,
            "model_input_bytes": model_bytes,
            "model_input_frame_index": 0,
        }
    )
    return stamped


__all__ = [
    "RECORDED_RANKING_CAPABILITY",
    "RECORDED_RANKING_OFFERING",
    "RECORDED_TRANSCRIPTION_CAPABILITY",
    "RECORDED_TRANSCRIPTION_OFFERING",
    "RUNNER_PROVENANCE",
    "RUNNER_RECORDED_PROVENANCE",
    "RUNNER_T1_PROVENANCE",
    "RUNNER_VISION_PROVENANCE",
    "RecordedRanker",
    "RecordedTranscriber",
    "RecordedTranscriberOffering",
    "recorded_transcription_offering",
    "runner_vision_provenance",
]
