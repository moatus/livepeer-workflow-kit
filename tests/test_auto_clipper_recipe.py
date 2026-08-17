from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from livepeer_roboflow.auto_clipper import (
    ArtifactRecord,
    AutoClipperLimits,
    AutoClipperRun,
    ClipPlan,
    MediaProbe,
    RankedMoment,
    RankingRequest,
    RenderedClip,
    StageName,
    StageUsage,
    WordTiming,
)
from livepeer_roboflow.auto_clipper.recipe import (
    AutoClipperRuntimeRecipe,
    materialize_finite_source,
    transcript_candidates,
)
from livepeer_roboflow.auto_clipper.manifests import artifact_record
from livepeer_roboflow.session_runtime.recipes import RuntimeRecipeContext


def _words() -> list[dict[str, Any]]:
    return [
        {"word": f"word-{index}", "start": float(index), "end": index + 0.4}
        for index in range(16)
    ]


def test_transcript_candidates_require_real_words_and_finite_duration() -> None:
    candidates = transcript_candidates(
        _words(),
        source_duration_seconds=20,
        min_clip_seconds=15,
        max_clip_seconds=20,
    )
    assert candidates[0]["start"] == 0
    assert candidates[0]["end"] == 20
    assert "word-0" in candidates[0]["text"]

    with pytest.raises(Exception, match="word timestamps"):
        transcript_candidates(
            [],
            source_duration_seconds=20,
            min_clip_seconds=15,
            max_clip_seconds=20,
        )


def test_materialize_finite_source_reuses_local_file_once(tmp_path: Path) -> None:
    source = tmp_path / "recording.mp4"
    source.write_bytes(b"finite-recording")

    path, metadata = materialize_finite_source(
        source,
        tmp_path / "unused-destination",
        max_bytes=1024,
    )

    assert path == source.resolve()
    assert metadata == {
        "kind": "local",
        "materialization_count": 1,
        "bytes": len(b"finite-recording"),
    }


class _Provider:
    api_key = "test-key"
    base_url = "https://loc.invalid"

    def choose_audio_transcription(self, *, streaming: bool = False) -> Any:
        assert streaming is False
        return type(
            "Offering",
            (),
            {
                "capability": "openai:audio-transcriptions",
                "offering": "whisper-large-v3",
            },
        )()


class _Transcriber:
    closed = False

    def transcribe_audio_file(self, _path: str, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["response_format"] == "verbose_json"
        assert kwargs["chunk_size_seconds"] == 30.0
        assert kwargs["max_total_units"] > 0
        return {
            "text": " ".join(word["word"] for word in _words()),
            "segments": [],
            "words": _words(),
            "word_timestamps_available": True,
            "actual_units": 2,
            "job_ids": ["job-a"],
            "work_ids": ["work-a"],
        }

    def close(self) -> None:
        self.closed = True


class _Ranker:
    closed = False

    def rank_moments(self, candidates: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["provider"] == "endpoint"
        assert kwargs["max_total_units"] == 512
        selected = candidates[0]
        return {
            "provider": "endpoint",
            "capability": "openai:chat-completions",
            "offering": "qwen",
            "actual_units": 32,
            "job_id": "job-b",
            "work_id": "work-b",
            "usage": {"total_tokens": 32},
            "ranked_moments": [
                {
                    **selected,
                    "score": 0.9,
                    "title": "Strong opening",
                    "reason": "Clear standalone idea",
                }
            ],
        }

    def close(self) -> None:
        self.closed = True


class _Core:
    def __init__(self, limits: AutoClipperLimits) -> None:
        self.limits = limits

    def run(
        self,
        *,
        source_path: Path,
        words: Any,
        ranking: Any,
        output_dir: Path,
        transcription_cost_usd: float,
    ) -> AutoClipperRun:
        request = RankingRequest(
            source_path=str(source_path),
            source_duration_seconds=20,
            words=tuple(WordTiming.model_validate(word) for word in words),
            max_clips=self.limits.max_clips,
            min_clip_seconds=self.limits.min_clip_seconds,
            max_clip_seconds=self.limits.max_clip_seconds,
        )
        ranked = ranking(request)
        moment: RankedMoment = ranked.moments[0]
        output_dir.mkdir(parents=True)
        video = output_dir / "clip-001.mp4"
        captions = output_dir / "clip-001.srt"
        clip_manifest = output_dir / "clip-manifest.json"
        publish_manifest = output_dir / "publish-manifest.json"
        video.write_bytes(b"video")
        captions.write_text("captions\n", encoding="utf-8")
        clip_manifest.write_text("{}\n", encoding="utf-8")
        publish_manifest.write_text("{}\n", encoding="utf-8")
        plan = ClipPlan(
            clip_id="clip-001",
            start_seconds=moment.start_seconds,
            end_seconds=moment.end_seconds,
            score=moment.score,
            title=moment.title,
            reason=moment.reason,
        )
        rendered = RenderedClip(
            plan=plan,
            width=1080,
            height=1920,
            video=artifact_record(video, root=output_dir, media_type="video/mp4"),
            captions=artifact_record(
                captions,
                root=output_dir,
                media_type="application/x-subrip",
            ),
            captions_burned=True,
        )
        usage = {stage: StageUsage() for stage in StageName}
        return AutoClipperRun(
            source=MediaProbe(
                path=str(source_path),
                duration_seconds=20,
                width=1920,
                height=1080,
                has_audio=True,
            ),
            selected_moments=(plan,),
            rendered_clips=(rendered,),
            clip_manifest=artifact_record(
                clip_manifest,
                root=output_dir,
                media_type="application/json",
            ),
            publish_manifest=artifact_record(
                publish_manifest,
                root=output_dir,
                media_type="application/json",
            ),
            stage_usage=usage,
            output_dir=str(output_dir),
        )


def test_runtime_recipe_returns_generic_events_artifacts_and_search(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    source.write_bytes(b"recording")
    workflow_calls: list[str | None] = []
    usage: list[dict[str, Any]] = []
    context = RuntimeRecipeContext(
        pack={"pack_id": "auto-clipper"},
        session=object(),
        session_dir=tmp_path / "session",
        workflow_definition={"version": "1.0"},
        runtime_parameters={
            "provider": "endpoint",
            "source": str(source),
            "duration_seconds": 20,
        },
        capability_bindings={},
        resolved_source=None,
        run_workflow=lambda video_reference=None: workflow_calls.append(
            video_reference
        )
        or [
            {
                "usage": [
                    {
                        "provider": "endpoint",
                        "capability": "vision:image-understanding",
                        "offering": "vlm-test",
                        "actual_units": 1,
                        "max_total_units": 1,
                        "jobs_opened": 1,
                        "job_ids": ["vision-job-1"],
                        "work_ids": ["vision-work-1"],
                        "usage_metadata_present": True,
                        "payment_metadata_present": True,
                        "model_input_kind": "image",
                        "video_uploaded_to_model": False,
                        "model_input_width": 320,
                        "model_input_height": 180,
                        "model_input_bytes": 2048,
                        "model_input_sha256": "0" * 64,
                        "model_input_frame_index": 0,
                    }
                ]
            }
        ],
        enforce_budget=lambda: None,
        record_usage=lambda value: usage.append(dict(value)),
        remaining_artifact_bytes=lambda: 16 * 1024 * 1024,
    )
    transcriber = _Transcriber()
    ranker = _Ranker()
    # Decision 009: vision must receive one locally extracted frame, never the
    # full recording — even on the paid endpoint path. Inject a fake extractor so
    # this unit test needs no ffmpeg while still proving the frame is what is fed.
    frame_path = tmp_path / "vision-frame.jpg"

    def _fake_frame_extractor(src: Any, dest: Any, **_kwargs: Any) -> Any:
        return frame_path, {
            "input_kind": "extracted_frame",
            "sha256": "sha256:" + "0" * 64,
            "bytes": 4096,
            "width": 320,
            "height": 180,
        }

    recipe = AutoClipperRuntimeRecipe(
        modules_provider_factory=_Provider,
        transcriber_factory=lambda _provider: transcriber,
        ranker_factory=lambda _provider: ranker,
        core_runner_factory=_Core,
        frame_extractor=_fake_frame_extractor,
    )

    result = recipe(
        context,
        {
            "max_clips": 1,
            "min_clip_seconds": 15,
            "max_clip_seconds": 20,
            "ranking_max_total_units": 512,
        },
    )

    recipe_result = result[-1]
    # Vision received the extracted frame, NOT the full source video.
    assert workflow_calls == [str(frame_path)]
    assert workflow_calls[0] != str(source.resolve())
    assert transcriber.closed is True
    assert ranker.closed is True
    assert recipe_result["auto_clipper"]["source_materialization"][
        "materialization_count"
    ] == 1
    assert recipe_result["auto_clipper"]["word_count"] == 16
    assert recipe_result["auto_clipper"]["selected_clip_count"] == 1
    assert {event["event_type"] for event in recipe_result["events"]} == {
        "clip.selected",
        "clip.rendered",
        "publish.ready",
    }
    # 5 base artifacts (execution_proof, transcript, ranked, clips, publish) + 2 per clip.
    assert len(recipe_result["artifacts"]) == 7
    artifact_kinds = {artifact["kind"] for artifact in recipe_result["artifacts"]}
    assert "execution_proof" in artifact_kinds
    # Endpoint execution proof preserves the paid-path identity.
    proof = recipe_result["execution_proof"]
    assert proof["schema_version"] == "livepeer.execution_proof.v1"
    assert proof["execution"]["provider"] == "endpoint"
    assert proof["execution"]["payment_handling"] == "paid"
    assert proof["stages"]["transcription"]["recorded"] is False
    assert proof["stages"]["transcription"]["job_ids"] == ["job-a"]
    assert recipe_result["search_documents"][0]["kind"] == "clip"
    assert usage
    assert usage[0]["actual_units"] == 1
    assert usage[0]["jobs_opened"] == 1
    assert recipe_result["auto_clipper"]["providers"]["vision"] == {
        "provider": "endpoint",
        "capability": "vision:image-understanding",
        "offering": "vlm-test",
        "actual_units": 1,
        "max_total_units": 1,
        "jobs_opened": 1,
        "job_ids": ["vision-job-1"],
        "work_ids": ["vision-work-1"],
        "usage_metadata_present": True,
        "payment_metadata_present": True,
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "model_input_width": 320,
        "model_input_height": 180,
        "model_input_bytes": 2048,
        "model_input_sha256": "0" * 64,
        "model_input_frame_index": 0,
        "cost_usd": 0.0,
    }
