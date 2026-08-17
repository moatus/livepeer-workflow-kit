"""Finite-source orchestration for the standalone Auto-Clipper core."""

from __future__ import annotations

import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .budget import StageLedger
from .manifests import (
    artifact_record,
    build_clip_manifest,
    build_publish_manifest,
    manifest_json_bytes,
    write_json_manifest,
)
from .media import probe_media, render_clip
from .models import (
    AutoClipperLimits,
    AutoClipperRun,
    InputValidationError,
    RankedMoment,
    RankingInput,
    RankingRequest,
    RankingResult,
    RenderConfig,
    StageName,
    WordTiming,
    ensure_materialized_file,
)
from .selection import select_moments, validate_word_transcript


class AutoClipperRunner:
    """Run the provider-neutral Auto-Clipper stages over finite local inputs."""

    def __init__(
        self,
        *,
        limits: AutoClipperLimits | None = None,
        render_config: RenderConfig | None = None,
        ffmpeg_binary: str | None = None,
        ffprobe_binary: str | None = None,
        subprocess_timeout_seconds: float = 300,
    ) -> None:
        self.limits = limits or AutoClipperLimits()
        self.render_config = render_config or RenderConfig()
        self.ffmpeg_binary = ffmpeg_binary
        self.ffprobe_binary = ffprobe_binary
        self.subprocess_timeout_seconds = subprocess_timeout_seconds

    def run(
        self,
        *,
        source_path: str | Path,
        words: Sequence[WordTiming | Mapping[str, Any]],
        ranking: RankingInput,
        output_dir: str | Path,
        transcription_cost_usd: float = 0,
    ) -> AutoClipperRun:
        """Create captioned portrait clips and prepared publishing artifacts.

        ``source_path`` must already be a finite, materialized file and
        ``words`` must already be normalized onto its timebase. ``ranking`` may
        be a callable or an already-produced result, keeping network/model
        selection outside this core.
        """

        source = ensure_materialized_file(source_path)
        output = Path(output_dir).expanduser().resolve()
        if output.exists() and not output.is_dir():
            raise InputValidationError(f"output_dir is not a directory: {output}")
        if output.exists() and any(output.iterdir()):
            raise InputValidationError(f"output_dir must be empty: {output}")
        output.mkdir(parents=True, exist_ok=True)

        ledger = StageLedger(self.limits.stages)
        try:
            probe = probe_media(
                source,
                ffprobe_binary=self.ffprobe_binary,
                timeout_seconds=min(self.subprocess_timeout_seconds, 30),
            )
            if probe.duration_seconds > self.limits.max_source_duration_seconds:
                raise InputValidationError(
                    "source exceeds max_source_duration_seconds "
                    f"({probe.duration_seconds:.3f}>"
                    f"{self.limits.max_source_duration_seconds:.3f})"
                )
            normalized_words = validate_word_transcript(
                words,
                source_duration_seconds=probe.duration_seconds,
            )
            ledger.record(StageName.TRANSCRIBE, cost_usd=transcription_cost_usd)

            request = RankingRequest(
                source_path=str(source),
                source_duration_seconds=probe.duration_seconds,
                words=normalized_words,
                max_clips=self.limits.max_clips,
                min_clip_seconds=self.limits.min_clip_seconds,
                max_clip_seconds=self.limits.max_clip_seconds,
            )
            ranking_result = _resolve_ranking(ranking, request)
            ledger.record(StageName.RANK, cost_usd=ranking_result.cost_usd)
            plans = select_moments(
                ranking_result.moments,
                source_duration_seconds=probe.duration_seconds,
                limits=self.limits,
            )

            # Count is knowable before rendering; byte usage is charged after
            # materialization and any failure rolls the empty output directory
            # back to its initial state.
            ledger.record(StageName.RENDER, artifacts=len(plans) * 2)
            rendered_items = []
            for plan in plans:
                rendered_clip = render_clip(
                    source_path=source,
                    words=normalized_words,
                    plan=plan,
                    output_dir=output,
                    config=self.render_config,
                    ffmpeg_binary=self.ffmpeg_binary,
                    timeout_seconds=self.subprocess_timeout_seconds,
                )
                # Enforce the byte ceiling after each render so a single large
                # clip stops the recipe before subsequent ffmpeg work begins.
                ledger.record(
                    StageName.RENDER,
                    artifact_bytes=(
                        rendered_clip.video.bytes + rendered_clip.captions.bytes
                    ),
                )
                rendered_items.append(rendered_clip)
            rendered = tuple(rendered_items)

            ledger.record(StageName.PUBLISH, artifacts=2)
            publish_manifest_value = build_publish_manifest(rendered)
            publish_manifest_bytes = manifest_json_bytes(publish_manifest_value)

            # Include the final manifest byte usage inside the clip manifest
            # itself. Its decimal byte count can change the serialized length,
            # so converge the tiny fixed point before committing either file.
            manifest_bytes = len(publish_manifest_bytes)
            for _ in range(10):
                usage = ledger.snapshot()
                publish_usage = usage[StageName.PUBLISH]
                usage[StageName.PUBLISH] = publish_usage.model_copy(
                    update={"artifact_bytes": manifest_bytes}
                )
                clip_manifest_value = build_clip_manifest(
                    source_path=source,
                    probe=probe,
                    clips=rendered,
                    stage_usage=usage,
                )
                clip_manifest_bytes = manifest_json_bytes(clip_manifest_value)
                observed_bytes = len(clip_manifest_bytes) + len(publish_manifest_bytes)
                if observed_bytes == manifest_bytes:
                    break
                manifest_bytes = observed_bytes
            else:
                raise RuntimeError("manifest byte accounting did not converge")

            ledger.record(StageName.PUBLISH, artifact_bytes=manifest_bytes)
            clip_manifest_path = output / "clip-manifest.json"
            publish_manifest_path = output / "publish-manifest.json"
            write_json_manifest(clip_manifest_path, clip_manifest_bytes)
            write_json_manifest(publish_manifest_path, publish_manifest_bytes)

            return AutoClipperRun(
                source=probe,
                selected_moments=plans,
                rendered_clips=rendered,
                clip_manifest=artifact_record(
                    clip_manifest_path,
                    root=output,
                    media_type="application/json",
                ),
                publish_manifest=artifact_record(
                    publish_manifest_path,
                    root=output,
                    media_type="application/json",
                ),
                stage_usage=ledger.snapshot(),
                output_dir=str(output),
            )
        except Exception:
            _clear_directory(output)
            raise


def _resolve_ranking(
    ranking: RankingInput,
    request: RankingRequest,
) -> RankingResult:
    value = ranking(request) if callable(ranking) else ranking
    if isinstance(value, RankingResult):
        return value
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise InputValidationError(
            "ranking must return RankingResult or a sequence of moment mappings"
        )
    try:
        return RankingResult(
            moments=tuple(
                moment
                if isinstance(moment, RankedMoment)
                else RankedMoment.model_validate(moment)
                for moment in value
            )
        )
    except Exception as exc:
        raise InputValidationError(f"ranking returned invalid moments: {exc}") from exc


def _clear_directory(directory: Path) -> None:
    for child in directory.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


def run_auto_clipper(
    *,
    source_path: str | Path,
    words: Sequence[WordTiming | Mapping[str, Any]],
    ranking: RankingInput,
    output_dir: str | Path,
    limits: AutoClipperLimits | None = None,
    render_config: RenderConfig | None = None,
    transcription_cost_usd: float = 0,
) -> AutoClipperRun:
    """Convenience entrypoint using local ``ffmpeg`` and ``ffprobe``."""

    return AutoClipperRunner(
        limits=limits,
        render_config=render_config,
    ).run(
        source_path=source_path,
        words=words,
        ranking=ranking,
        output_dir=output_dir,
        transcription_cost_usd=transcription_cost_usd,
    )


__all__ = ["AutoClipperRunner", "run_auto_clipper"]
