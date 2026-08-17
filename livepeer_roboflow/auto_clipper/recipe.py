"""Session-runtime recipe for the Auto-Clipper flagship."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import unquote, urlparse

from roboflow_livepeer_blocks.chat_ranking_client import LivepeerChatRankingClient
from roboflow_livepeer_blocks.client import LivepeerOpenClearinghouseClient
from roboflow_livepeer_blocks.config import (
    DEFAULT_OPEN_CLEARINGHOUSE_URL,
    OPEN_CLEARINGHOUSE_API_KEY_ENV,
    OPEN_CLEARINGHOUSE_URL_ENV,
)
from roboflow_livepeer_blocks.providers import LivepeerModulesProvider

from ..session_runtime.recipes import RuntimeRecipeContext, RuntimeRecipeRegistry
from .media import extract_preview_frame
from .models import (
    AutoClipperLimits,
    AutoClipperRun,
    InputValidationError,
    RankedMoment,
    RankingRequest,
    RankingResult,
    RenderConfig,
    StageCaps,
    StageName,
    WordTiming,
)
from .recorded import (
    RUNNER_T1_PROVENANCE,
    RecordedRanker,
    RecordedTranscriber,
    recorded_transcription_offering,
    runner_vision_provenance,
)
from .runner import AutoClipperRunner

AUTO_CLIPPER_RECIPE_NAME = "auto-clipper"
AUTO_CLIPPER_RECIPE_VERSION = "v1"
DEFAULT_MAX_SOURCE_BYTES = 2 * 1024 * 1024 * 1024
AUTO_CLIPPER_TRANSCRIPTION_CHUNK_SECONDS = 30.0

# The paid Livepeer data plane (``endpoint``) and the explicit, non-paid T1
# development provider (``runner``) are the only providers Auto-Clipper accepts.
# ``gateway_sdk`` and anything else are rejected with no fallback.
ENDPOINT_PROVIDER = "endpoint"
RUNNER_PROVIDER = "runner"


def _provider_provenance(provider_name: str) -> dict[str, Any]:
    """Return the Decision-010/011 provider-level provenance stamp.

    This carries the shared T1 identity (execution mode, non-paid, T2-ineligible)
    but no ``recorded`` flag: whether a specific capability is recorded is stamped
    per capability, because the ``runner`` run mixes recorded transcription and
    ranking with a real self-hosted vision call.
    """

    if provider_name == RUNNER_PROVIDER:
        return {"provider": RUNNER_PROVIDER, **RUNNER_T1_PROVENANCE}
    return {"provider": provider_name}


# Provider-level identity for the paid production path. The endpoint recipe runs
# real, paid, T2-eligible Livepeer capability calls; this describes the provider
# path, and per-stage paid job/payment/cost data is preserved from real usage.
ENDPOINT_EXECUTION_PROVENANCE = {
    "execution_mode": "livepeer_data_plane",
    "payment_handling": "paid",
    "testing_tier": "T2",
    "t2_eligible": True,
}


def _stage_provenance(provider_name: str, *, recorded: bool) -> dict[str, Any]:
    """Provider/tier stamp for one execution-proof stage."""

    if provider_name == RUNNER_PROVIDER:
        return {"provider": RUNNER_PROVIDER, **RUNNER_T1_PROVENANCE, "recorded": bool(recorded)}
    return {"provider": provider_name, **ENDPOINT_EXECUTION_PROVENANCE, "recorded": False}


def _build_execution_proof(
    *,
    provider_name: str,
    vision: Mapping[str, Any],
    transcription: Mapping[str, Any],
    transcription_offering: Any,
    ranking: Mapping[str, Any],
    materialization: Mapping[str, Any],
    frame_meta: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble the durable, product-surface provider/stage provenance proof.

    Values are taken from the real stage results; nothing paid is synthesized.
    Runner: vision is real (``recorded=false``) while transcription/ranking are
    recorded (``recorded=true``) with zero paid metadata. Endpoint: real paid
    per-stage job/payment/cost data is preserved.
    """

    runner = provider_name == RUNNER_PROVIDER
    timestamp_source = transcription.get("timestamp_source") or (
        "recorded_synthetic" if runner else "model"
    )

    execution = dict(_provider_provenance(provider_name))
    if runner:
        execution["recorded_capabilities"] = ["transcription", "ranking"]
        execution["real_capabilities"] = ["vision"]
    else:
        execution.update(ENDPOINT_EXECUTION_PROVENANCE)

    vision_stage = {
        **_stage_provenance(provider_name, recorded=bool(vision.get("recorded", False))),
        "capability": str(vision.get("capability") or ""),
        "offering": str(vision.get("offering") or ""),
        "actual_units": int(vision.get("actual_units") or 0),
        "max_total_units": int(vision.get("max_total_units") or 0),
        "jobs_opened": int(vision.get("jobs_opened") or 0),
        "job_ids": list(vision.get("job_ids") or []),
        "work_ids": list(vision.get("work_ids") or []),
        "cost_usd": float(vision.get("cost_usd") or 0.0),
        "input_kind": str(vision.get("input_kind") or "extracted_frame"),
        "model_input_kind": str(vision.get("model_input_kind") or "image"),
        "video_uploaded_to_model": bool(vision.get("video_uploaded_to_model")),
        "extracted_frame_sha256": str(frame_meta.get("sha256") or ""),
        "model_input_sha256": str(vision.get("model_input_sha256") or ""),
        "model_input_width": int(vision.get("model_input_width") or 0),
        "model_input_height": int(vision.get("model_input_height") or 0),
        "model_input_bytes": int(vision.get("model_input_bytes") or 0),
        "sampled_frame_count": int(vision.get("sampled_frame_count") or 1),
        "operation_count": int(vision.get("operation_count") or 1),
    }
    transcription_stage = {
        **_stage_provenance(provider_name, recorded=runner),
        "capability": str(getattr(transcription_offering, "capability", "") or ""),
        "offering": str(getattr(transcription_offering, "offering", "") or ""),
        "actual_units": int(transcription.get("actual_units") or 0),
        "cost_usd": _safe_cost(transcription.get("usage")),
        "job_ids": list(transcription.get("job_ids") or []),
        "work_ids": list(transcription.get("work_ids") or []),
        "timestamp_source": timestamp_source,
    }
    ranking_stage = {
        **_stage_provenance(provider_name, recorded=runner),
        "capability": str(ranking.get("capability") or ""),
        "offering": str(ranking.get("offering") or ""),
        "actual_units": int(ranking.get("actual_units") or 0),
        "cost_usd": _safe_cost(ranking.get("usage")),
        "job_id": ranking.get("job_id"),
        "work_id": ranking.get("work_id"),
        "input_timestamp_source": timestamp_source,
    }
    return {
        "schema_version": "livepeer.execution_proof.v1",
        "recipe": {
            "name": AUTO_CLIPPER_RECIPE_NAME,
            "version": AUTO_CLIPPER_RECIPE_VERSION,
        },
        "execution": execution,
        "source_materialization": {
            "kind": str(materialization.get("kind") or ""),
            "materialization_count": int(materialization.get("materialization_count") or 0),
            "bytes": int(materialization.get("bytes") or 0),
        },
        "stages": {
            "vision": vision_stage,
            "transcription": transcription_stage,
            "ranking": ranking_stage,
        },
    }


def _json_write(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def materialize_finite_source(
    source_uri: Any,
    destination: Path,
    *,
    max_bytes: int = DEFAULT_MAX_SOURCE_BYTES,
) -> tuple[Path, dict[str, Any]]:
    """Resolve a finite local/HTTP recording to one stable local path."""

    if isinstance(source_uri, int):
        raise InputValidationError("Auto-Clipper requires a finite file or HTTP recording")
    text = str(source_uri or "").strip()
    parsed = urlparse(text)
    if parsed.scheme in ("", "file"):
        source = Path(unquote(parsed.path) if parsed.scheme == "file" else text).expanduser()
        source = source.resolve()
        if not source.is_file():
            raise InputValidationError(f"finite recording is not a readable file: {source}")
        if source.stat().st_size > max_bytes:
            raise InputValidationError("finite recording exceeds max_source_bytes")
        return source, {
            "kind": "local",
            "materialization_count": 1,
            "bytes": source.stat().st_size,
        }
    if parsed.scheme not in ("http", "https"):
        raise InputValidationError(
            "Auto-Clipper accepts only finite local files and HTTP(S) recording URLs"
        )

    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - package dependency
        raise RuntimeError("httpx is required to materialize recording URLs") from exc

    suffix = Path(parsed.path).suffix
    if not suffix or len(suffix) > 12:
        suffix = ".media"
    destination = destination.with_suffix(suffix)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    received = 0
    try:
        with httpx.stream("GET", text, timeout=120.0, follow_redirects=True) as response:
            response.raise_for_status()
            content_length = response.headers.get("content-length")
            if content_length and int(content_length) > max_bytes:
                raise InputValidationError("finite recording exceeds max_source_bytes")
            with temporary.open("xb") as stream:
                for chunk in response.iter_bytes():
                    received += len(chunk)
                    if received > max_bytes:
                        raise InputValidationError("finite recording exceeds max_source_bytes")
                    stream.write(chunk)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    return destination.resolve(), {
        "kind": "http",
        "materialization_count": 1,
        "bytes": received,
    }


def transcript_candidates(
    words: Sequence[WordTiming | Mapping[str, Any]],
    *,
    source_duration_seconds: float,
    min_clip_seconds: float,
    max_clip_seconds: float,
    max_candidates: int = 24,
) -> list[dict[str, Any]]:
    """Build bounded, trusted candidate intervals from model-timestamped words."""

    normalized = tuple(
        word if isinstance(word, WordTiming) else WordTiming.model_validate(word)
        for word in words
    )
    if not normalized:
        raise InputValidationError("Auto-Clipper requires model-returned word timestamps")
    if source_duration_seconds < min_clip_seconds:
        raise InputValidationError(
            "recording is shorter than the configured minimum clip duration"
        )
    stride = max(min_clip_seconds, max_clip_seconds * 0.75)
    starts = [0.0]
    cursor = stride
    while cursor < source_duration_seconds and len(starts) < max_candidates:
        starts.append(cursor)
        cursor += stride

    candidates: list[dict[str, Any]] = []
    for start in starts:
        end = min(source_duration_seconds, start + max_clip_seconds)
        if end - start < min_clip_seconds:
            start = max(0.0, source_duration_seconds - min_clip_seconds)
            end = source_duration_seconds
        selected = [
            word
            for word in normalized
            if word.end_seconds > start and word.start_seconds < end
        ]
        if not selected:
            continue
        text = " ".join(word.text for word in selected).strip()
        if not text:
            continue
        candidate = {
            "candidate_id": f"candidate-{len(candidates) + 1:03d}",
            "start": round(start, 3),
            "end": round(end, 3),
            "text": text[:8000],
        }
        if candidates and (
            candidate["start"] == candidates[-1]["start"]
            and candidate["end"] == candidates[-1]["end"]
        ):
            continue
        candidates.append(candidate)
    if not candidates:
        raise InputValidationError("word transcript did not produce any clip candidates")
    return candidates


def _safe_cost(usage: Any) -> float:
    if not isinstance(usage, Mapping):
        return 0.0
    for name in ("cost_usd", "billed_cost_usd", "total_cost_usd"):
        value = usage.get(name)
        if value is not None:
            try:
                return max(0.0, float(value))
            except (TypeError, ValueError):
                continue
    return 0.0


def _workflow_vision_usage(workflow_result: Any) -> dict[str, Any]:
    predictions = workflow_result if isinstance(workflow_result, list) else [workflow_result]
    usage_rows: list[Mapping[str, Any]] = []
    for prediction in predictions:
        if not isinstance(prediction, Mapping):
            continue
        value = prediction.get("usage")
        values = value if isinstance(value, list) else [value]
        usage_rows.extend(row for row in values if isinstance(row, Mapping))
    job_ids: list[str] = []
    work_ids: list[str] = []
    for row in usage_rows:
        job_ids.extend(str(value) for value in row.get("job_ids") or [] if value)
        work_ids.extend(str(value) for value in row.get("work_ids") or [] if value)
    capabilities = {
        str(row.get("capability") or "").strip()
        for row in usage_rows
        if str(row.get("capability") or "").strip()
    }
    offerings = {
        str(row.get("offering") or "").strip()
        for row in usage_rows
        if str(row.get("offering") or "").strip()
    }
    model_input_kinds = {
        str(row.get("model_input_kind") or "").strip()
        for row in usage_rows
        if str(row.get("model_input_kind") or "").strip()
    }
    model_input_sha256s = {
        str(row.get("model_input_sha256") or "").strip()
        for row in usage_rows
        if str(row.get("model_input_sha256") or "").strip()
    }
    return {
        "provider": "endpoint",
        "capability": next(iter(capabilities)) if len(capabilities) == 1 else "",
        "offering": next(iter(offerings)) if len(offerings) == 1 else "",
        "actual_units": sum(int(row.get("actual_units") or 0) for row in usage_rows),
        "max_total_units": sum(
            int(row.get("max_total_units") or 0) for row in usage_rows
        ),
        "jobs_opened": sum(int(row.get("jobs_opened") or 0) for row in usage_rows),
        "job_ids": list(dict.fromkeys(job_ids)),
        "work_ids": list(dict.fromkeys(work_ids)),
        "usage_metadata_present": bool(usage_rows)
        and all(row.get("usage_metadata_present") is True for row in usage_rows),
        "payment_metadata_present": bool(usage_rows)
        and all(row.get("payment_metadata_present") is True for row in usage_rows),
        "model_input_kind": (
            next(iter(model_input_kinds)) if len(model_input_kinds) == 1 else ""
        ),
        "video_uploaded_to_model": bool(usage_rows)
        and any(row.get("video_uploaded_to_model") is True for row in usage_rows),
        "model_input_width": max(
            (int(row.get("model_input_width") or 0) for row in usage_rows),
            default=0,
        ),
        "model_input_height": max(
            (int(row.get("model_input_height") or 0) for row in usage_rows),
            default=0,
        ),
        "model_input_bytes": max(
            (int(row.get("model_input_bytes") or 0) for row in usage_rows),
            default=0,
        ),
        "model_input_sha256": (
            next(iter(model_input_sha256s))
            if len(model_input_sha256s) == 1
            else ""
        ),
        "model_input_frame_index": min(
            (int(row.get("model_input_frame_index") or 0) for row in usage_rows),
            default=0,
        ),
        "cost_usd": sum(_safe_cost(row) for row in usage_rows),
    }


def _limits(settings: Mapping[str, Any], context: RuntimeRecipeContext) -> AutoClipperLimits:
    max_clips = int(settings.get("max_clips", 3))
    max_artifact_bytes = context.remaining_artifact_bytes()
    if max_artifact_bytes is None:
        max_artifact_bytes = 1024 * 1024 * 1024
    render_cap = max(0, int(max_artifact_bytes))
    return AutoClipperLimits(
        max_source_duration_seconds=float(
            settings.get("max_source_duration_seconds", 6 * 60 * 60)
        ),
        min_clip_seconds=float(settings.get("min_clip_seconds", 15)),
        max_clip_seconds=float(settings.get("max_clip_seconds", 60)),
        max_clips=max_clips,
        stages={
            StageName.TRANSCRIBE: StageCaps(
                max_artifacts=2,
                max_artifact_bytes=32 * 1024 * 1024,
                max_cost_usd=float(settings.get("transcription_max_cost_usd", 3.0)),
            ),
            StageName.RANK: StageCaps(
                max_artifacts=1,
                max_artifact_bytes=2 * 1024 * 1024,
                max_cost_usd=float(settings.get("ranking_max_cost_usd", 1.0)),
            ),
            StageName.RENDER: StageCaps(
                max_artifacts=max_clips * 2,
                max_artifact_bytes=render_cap,
                max_cost_usd=0,
            ),
            StageName.PUBLISH: StageCaps(
                max_artifacts=2,
                max_artifact_bytes=min(render_cap, 16 * 1024 * 1024),
                max_cost_usd=0,
            ),
        },
    )


class AutoClipperRuntimeRecipe:
    """Default paid endpoint recipe used by ``run-session auto-clipper``."""

    def __init__(
        self,
        *,
        modules_provider_factory: Callable[[], LivepeerModulesProvider] | None = None,
        transcriber_factory: Callable[[LivepeerModulesProvider], Any] | None = None,
        ranker_factory: Callable[[LivepeerModulesProvider], Any] | None = None,
        recorded_transcriber_factory: Callable[[], Any] | None = None,
        recorded_ranker_factory: Callable[[], Any] | None = None,
        core_runner_factory: Callable[[AutoClipperLimits], AutoClipperRunner] | None = None,
        materializer: Callable[..., tuple[Path, dict[str, Any]]] = materialize_finite_source,
        frame_extractor: Callable[..., tuple[Path, dict[str, Any]]] = extract_preview_frame,
    ) -> None:
        self._modules_provider_factory = (
            modules_provider_factory or LivepeerModulesProvider.from_env
        )
        self._transcriber_factory = transcriber_factory or self._default_transcriber
        self._ranker_factory = ranker_factory or self._default_ranker
        self._recorded_transcriber_factory = (
            recorded_transcriber_factory or RecordedTranscriber
        )
        self._recorded_ranker_factory = recorded_ranker_factory or RecordedRanker
        self._core_runner_factory = core_runner_factory
        self._materializer = materializer
        self._frame_extractor = frame_extractor

    @staticmethod
    def _default_transcriber(provider: LivepeerModulesProvider) -> Any:
        return LivepeerOpenClearinghouseClient(
            api_key=provider.api_key,
            base_url=provider.base_url,
        )

    @staticmethod
    def _default_ranker(provider: LivepeerModulesProvider) -> Any:
        return LivepeerChatRankingClient(modules_provider=provider)

    def __call__(
        self,
        context: RuntimeRecipeContext,
        settings: Mapping[str, Any],
    ) -> Any:
        provider_name = str(
            context.runtime_parameters.get("provider") or ""
        ).strip()
        if provider_name not in (ENDPOINT_PROVIDER, RUNNER_PROVIDER):
            raise InputValidationError(
                "Auto-Clipper requires explicit provider='endpoint' (paid) or the "
                "T1 development provider='runner'; no fallback is allowed"
            )
        is_runner = provider_name == RUNNER_PROVIDER
        source_uri = getattr(
            getattr(context.resolved_source, "plan", None), "video_uri", None
        )
        if source_uri is None:
            source_uri = context.runtime_parameters.get("source")
        max_source_bytes = int(
            settings.get("max_source_bytes", DEFAULT_MAX_SOURCE_BYTES)
        )
        source, materialization = self._materializer(
            source_uri,
            context.session_dir / "work" / "auto-clipper" / "source",
            max_bytes=max_source_bytes,
        )
        context.enforce_budget()

        # Decision 009 / no-heavy-video rule: vision must see exactly one small
        # extracted frame, never the full recording. Derive one bounded frame
        # locally from the single materialized source (no second upstream open)
        # and hand only that still to the portable graph — on BOTH the paid
        # endpoint path and the T1 runner path. Transcription, ranking, and
        # rendering keep using the full materialized source.
        frame_path, frame_meta = self._frame_extractor(
            source,
            context.session_dir / "work" / "auto-clipper" / "vision-frame",
        )
        workflow_result = context.run_workflow(str(frame_path))
        if is_runner:
            # Real self-hosted vision over the one frame; fail-closed and not
            # recorded. The endpoint path keeps its paid-metadata validation.
            vision_usage = runner_vision_provenance(
                _workflow_vision_usage(workflow_result), frame_meta
            )
        else:
            vision_usage = _workflow_vision_usage(workflow_result)
        if vision_usage["jobs_opened"] or vision_usage["actual_units"]:
            context.record_usage(vision_usage)
        context.enforce_budget()

        if is_runner:
            provider = None
            transcription_offering = recorded_transcription_offering()
            transcriber: Any = self._recorded_transcriber_factory()
        else:
            provider = self._modules_provider_factory()
            transcription_offering = provider.choose_audio_transcription(streaming=False)
            transcriber = self._transcriber_factory(provider)
        transcription_cap = int(
            settings.get(
                "transcription_max_total_units",
                context.runtime_parameters.get("audio_max_total_units")
                or (
                    max(
                        1,
                        math.ceil(
                            float(
                                context.runtime_parameters.get("duration_seconds")
                                or 60
                            )
                        ),
                    )
                    + 4
                ),
            )
        )
        try:
            transcription = transcriber.transcribe_audio_file(
                str(source),
                chunk_size_seconds=AUTO_CLIPPER_TRANSCRIPTION_CHUNK_SECONDS,
                capability=transcription_offering.capability,
                offering=transcription_offering.offering,
                response_format="verbose_json",
                max_total_units=transcription_cap,
            )
        finally:
            close = getattr(transcriber, "close", None)
            if callable(close):
                close()
        words = transcription.get("words") or []
        if transcription.get("word_timestamps_available") is not True or not words:
            raise InputValidationError(
                "transcription provider returned no model word timestamps; "
                "Auto-Clipper cannot synthesize them"
            )
        context.record_usage(
            {
                **dict(transcription.get("usage") or {}),
                "actual_units": transcription.get("actual_units", 0),
            }
        )
        context.enforce_budget()

        limits = _limits(settings, context)
        ranking_cap = int(settings.get("ranking_max_total_units", 512))
        ranking_client = (
            self._recorded_ranker_factory()
            if is_runner
            else self._ranker_factory(provider)
        )
        ranking_payload: dict[str, Any] = {}

        def _rank(request: RankingRequest) -> RankingResult:
            nonlocal ranking_payload
            # Rebuild against ffprobe's authoritative duration from the core.
            request_candidates = transcript_candidates(
                request.words,
                source_duration_seconds=request.source_duration_seconds,
                min_clip_seconds=request.min_clip_seconds,
                max_clip_seconds=request.max_clip_seconds,
            )
            ranking_payload = ranking_client.rank_moments(
                request_candidates,
                provider=provider_name,
                max_total_units=ranking_cap,
                max_output_moments=min(request.max_clips, len(request_candidates)),
                max_tokens=min(128, ranking_cap),
            )
            context.record_usage(dict(ranking_payload.get("usage") or {}))
            context.enforce_budget()
            return RankingResult(
                moments=tuple(
                    RankedMoment(
                        start_seconds=moment["start"],
                        end_seconds=moment["end"],
                        score=moment["score"],
                        title=moment["title"],
                        reason=moment.get("reason", ""),
                        clip_id=moment.get("candidate_id"),
                    )
                    for moment in ranking_payload.get("ranked_moments") or []
                ),
                cost_usd=_safe_cost(ranking_payload.get("usage")),
            )

        output_dir = context.session_dir / "work" / "auto-clipper" / "outputs"
        if self._core_runner_factory is None:
            core = AutoClipperRunner(
                limits=limits,
                render_config=RenderConfig(
                    width=int(settings.get("render_width", 1080)),
                    height=int(settings.get("render_height", 1920)),
                    fps=int(settings.get("render_fps", 30)),
                    caption_font_size=int(settings.get("caption_font_size", 52)),
                ),
            )
        else:
            core = self._core_runner_factory(limits)
        try:
            run = core.run(
                source_path=source,
                words=words,
                ranking=_rank,
                output_dir=output_dir,
                transcription_cost_usd=_safe_cost(transcription.get("usage")),
            )
        finally:
            close = getattr(ranking_client, "close", None)
            if callable(close):
                close()
        context.enforce_budget()

        provenance = _provider_provenance(provider_name)
        # Transcription and ranking are the recorded capabilities under runner.
        recorded_stamp = {"recorded": True} if is_runner else {}
        transcript_path = _json_write(
            output_dir / "transcript-words.json",
            {
                "schema_version": "livepeer.transcript_words.v1",
                "text": transcription.get("text", ""),
                "segments": transcription.get("segments") or [],
                "words": words,
                "word_timestamps_available": True,
                "capability": transcription_offering.capability,
                "offering": transcription_offering.offering,
                "actual_units": transcription.get("actual_units", 0),
                "job_ids": transcription.get("job_ids") or [],
                "work_ids": transcription.get("work_ids") or [],
                **({"timestamp_source": transcription["timestamp_source"]}
                   if transcription.get("timestamp_source") else {}),
                **provenance,
                **recorded_stamp,
            },
        )
        ranked_path = _json_write(
            output_dir / "ranked-moments.json",
            {
                "schema_version": "livepeer.ranked_moments.v1",
                "provider": ranking_payload.get("provider"),
                "capability": ranking_payload.get("capability"),
                "offering": ranking_payload.get("offering"),
                "actual_units": ranking_payload.get("actual_units"),
                "job_id": ranking_payload.get("job_id"),
                "work_id": ranking_payload.get("work_id"),
                "ranked_moments": ranking_payload.get("ranked_moments") or [],
                "usage": ranking_payload.get("usage") or {},
                **({k: v for k, v in provenance.items() if k != "provider"}),
                **recorded_stamp,
            },
        )
        return _runtime_result(
            context=context,
            provider_name=provider_name,
            workflow_result=workflow_result,
            run=run,
            transcript_path=transcript_path,
            ranked_path=ranked_path,
            transcription=transcription,
            transcription_offering=transcription_offering,
            ranking=ranking_payload,
            vision=vision_usage,
            materialization=materialization,
            frame_meta=frame_meta,
        )


def _runtime_result(
    *,
    context: RuntimeRecipeContext,
    provider_name: str,
    workflow_result: Any,
    run: AutoClipperRun,
    transcript_path: Path,
    ranked_path: Path,
    transcription: Mapping[str, Any],
    transcription_offering: Any,
    ranking: Mapping[str, Any],
    vision: Mapping[str, Any],
    materialization: Mapping[str, Any],
    frame_meta: Mapping[str, Any],
) -> list[Any]:
    output = Path(run.output_dir)
    execution_proof = _build_execution_proof(
        provider_name=provider_name,
        vision=vision,
        transcription=transcription,
        transcription_offering=transcription_offering,
        ranking=ranking,
        materialization=materialization,
        frame_meta=frame_meta,
    )
    execution_proof_path = _json_write(
        output / "execution-proof.json",
        execution_proof,
    )
    artifacts: list[dict[str, Any]] = [
        {
            "kind": "execution_proof",
            "path": str(execution_proof_path),
            "step_id": "runtime_execution_proof",
            "result_field": "execution_proof_json_path",
            "mime_type": "application/json",
        },
        {
            "kind": "transcript_words",
            "path": str(transcript_path),
            "step_id": "runtime_word_transcription",
            "result_field": "transcript_words_json_path",
            "mime_type": "application/json",
        },
        {
            "kind": "ranked_moments",
            "path": str(ranked_path),
            "step_id": "runtime_moment_ranking",
            "result_field": "ranked_moments_json_path",
            "mime_type": "application/json",
        },
        {
            "kind": "clips_manifest",
            "path": str(output / run.clip_manifest.path),
            "step_id": "runtime_clip_renderer",
            "result_field": "clips_manifest_path",
            "mime_type": "application/json",
        },
        {
            "kind": "publish_manifest",
            "path": str(output / run.publish_manifest.path),
            "step_id": "runtime_publish_handoff",
            "result_field": "publish_manifest_path",
            "mime_type": "application/json",
        },
    ]
    events: list[dict[str, Any]] = []
    search_documents: list[dict[str, Any]] = []
    for clip in run.rendered_clips:
        video_path = output / clip.video.path
        captions_path = output / clip.captions.path
        artifacts.extend(
            (
                {
                    "kind": "captioned_clip",
                    "path": str(video_path),
                    "step_id": "runtime_clip_renderer",
                    "result_field": f"{clip.plan.clip_id}_video",
                    "mime_type": "video/mp4",
                },
                {
                    "kind": "clip_captions",
                    "path": str(captions_path),
                    "step_id": "runtime_clip_renderer",
                    "result_field": f"{clip.plan.clip_id}_captions",
                    "mime_type": "application/x-subrip",
                },
            )
        )
        events.extend(
            (
                {
                    "event_type": "clip.selected",
                    "media_start_seconds": clip.plan.start_seconds,
                    "media_end_seconds": clip.plan.end_seconds,
                    "dedupe_key": f"clip:selected:{clip.plan.clip_id}",
                    "payload": {
                        "clip_id": clip.plan.clip_id,
                        "score": clip.plan.score,
                        "title": clip.plan.title,
                        "reason": clip.plan.reason,
                    },
                },
                {
                    "event_type": "clip.rendered",
                    "media_start_seconds": clip.plan.start_seconds,
                    "media_end_seconds": clip.plan.end_seconds,
                    "dedupe_key": f"clip:rendered:{clip.plan.clip_id}",
                    "payload": {
                        "clip_id": clip.plan.clip_id,
                        "video": str(video_path),
                        "captions": str(captions_path),
                        "width": clip.width,
                        "height": clip.height,
                    },
                },
            )
        )
        search_documents.append(
            {
                "kind": "clip",
                "text": f"{clip.plan.title}\n{clip.plan.reason}".strip(),
                "media_start_seconds": clip.plan.start_seconds,
                "media_end_seconds": clip.plan.end_seconds,
                "metadata": {
                    "clip_id": clip.plan.clip_id,
                    "score": clip.plan.score,
                },
            }
        )
    events.append(
        {
            "event_type": "publish.ready",
            "dedupe_key": "publish:ready",
            "payload": {
                "state": "prepared",
                "external_publishing_performed": False,
                "approval_required": True,
            },
        }
    )
    recipe_result = {
        "events": events,
        "artifacts": artifacts,
        "search_documents": search_documents,
        "execution_proof_json_path": str(execution_proof_path),
        "execution_proof": execution_proof,
        "transcript_words_json_path": str(transcript_path),
        "ranked_moments_json_path": str(ranked_path),
        "clips_manifest_path": str(output / run.clip_manifest.path),
        "publish_manifest_path": str(output / run.publish_manifest.path),
        "auto_clipper": {
            "source_materialization": dict(materialization),
            "word_count": len(transcription.get("words") or []),
            "selected_clip_count": len(run.rendered_clips),
            "execution": {
                **_provider_provenance(provider_name),
                **(
                    {
                        "recorded_capabilities": ["transcription", "ranking"],
                        "real_capabilities": ["vision"],
                    }
                    if provider_name == RUNNER_PROVIDER
                    else {}
                ),
            },
            "stage_usage": {
                stage.value: usage.model_dump(mode="json")
                for stage, usage in run.stage_usage.items()
            },
            "providers": {
                "vision": dict(vision),
                "transcription": {
                    "provider": provider_name,
                    "actual_units": transcription.get("actual_units", 0),
                    "job_ids": transcription.get("job_ids") or [],
                    "work_ids": transcription.get("work_ids") or [],
                },
                "ranking": {
                    key: ranking.get(key)
                    for key in (
                        "provider",
                        "capability",
                        "offering",
                        "actual_units",
                        "job_id",
                        "work_id",
                        "usage",
                    )
                },
            },
        },
    }
    if isinstance(workflow_result, list):
        return [*workflow_result, recipe_result]
    return [workflow_result, recipe_result]


def default_runtime_recipe_registry() -> RuntimeRecipeRegistry:
    registry = RuntimeRecipeRegistry()
    registry.register(
        AUTO_CLIPPER_RECIPE_NAME,
        AUTO_CLIPPER_RECIPE_VERSION,
        AutoClipperRuntimeRecipe(),
    )
    return registry


__all__ = [
    "AUTO_CLIPPER_RECIPE_NAME",
    "AUTO_CLIPPER_RECIPE_VERSION",
    "AUTO_CLIPPER_TRANSCRIPTION_CHUNK_SECONDS",
    "AutoClipperRuntimeRecipe",
    "default_runtime_recipe_registry",
    "materialize_finite_source",
    "transcript_candidates",
]
