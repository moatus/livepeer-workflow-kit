from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from livepeer_roboflow.auto_clipper import (
    AutoClipperLimits,
    AutoClipperRunner,
    InputValidationError,
    RankedMoment,
    RankingRequest,
    RankingResult,
    RenderConfig,
    StageCaps,
    StageLedger,
    StageLimitExceeded,
    StageName,
    WordTiming,
    caption_cues,
    render_srt,
    select_moments,
    validate_word_transcript,
)


def _stages(
    *,
    transcription_cost: float = 1,
    ranking_cost: float = 1,
    render_bytes: int = 32 * 1024 * 1024,
) -> dict[StageName, StageCaps]:
    return {
        StageName.TRANSCRIBE: StageCaps(
            max_artifacts=2,
            max_artifact_bytes=1024,
            max_cost_usd=transcription_cost,
        ),
        StageName.RANK: StageCaps(
            max_artifacts=1,
            max_artifact_bytes=1024,
            max_cost_usd=ranking_cost,
        ),
        StageName.RENDER: StageCaps(
            max_artifacts=4,
            max_artifact_bytes=render_bytes,
            max_cost_usd=0,
        ),
        StageName.PUBLISH: StageCaps(
            max_artifacts=2,
            max_artifact_bytes=1024 * 1024,
            max_cost_usd=0,
        ),
    }


def _limits(**overrides: object) -> AutoClipperLimits:
    values: dict[str, object] = {
        "max_source_duration_seconds": 10,
        "min_clip_seconds": 1,
        "max_clip_seconds": 3,
        "max_clips": 2,
        "stages": _stages(),
    }
    values.update(overrides)
    return AutoClipperLimits.model_validate(values)


def _words() -> tuple[WordTiming, ...]:
    return (
        WordTiming(text="This", start_seconds=0.2, end_seconds=0.5),
        WordTiming(text="is", start_seconds=0.55, end_seconds=0.7),
        WordTiming(text="the first moment", start_seconds=0.75, end_seconds=1.5),
        WordTiming(text="This", start_seconds=2.0, end_seconds=2.25),
        WordTiming(text="is another", start_seconds=2.3, end_seconds=2.8),
        WordTiming(text="moment", start_seconds=2.85, end_seconds=3.35),
    )


@pytest.fixture(scope="module")
def finite_av_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is required")
    path = tmp_path_factory.mktemp("auto-clipper-source") / "source.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=15:duration=4",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000:duration=4",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return path


def test_word_transcript_rejects_out_of_order_and_out_of_bounds() -> None:
    with pytest.raises(InputValidationError, match="preceding word"):
        validate_word_transcript(
            [
                {"text": "later", "start_seconds": 2, "end_seconds": 2.2},
                {"text": "earlier", "start_seconds": 1, "end_seconds": 1.2},
            ],
            source_duration_seconds=3,
        )
    with pytest.raises(InputValidationError, match="finite source duration"):
        validate_word_transcript(
            [{"text": "outside", "start_seconds": 2.9, "end_seconds": 3.1}],
            source_duration_seconds=3,
        )


def test_word_and_moment_models_accept_normalized_provider_aliases() -> None:
    words = validate_word_transcript(
        [{"word": "hello", "start": 0.1, "end": 0.4}],
        source_duration_seconds=1,
    )
    assert words == (
        WordTiming(text="hello", start_seconds=0.1, end_seconds=0.4),
    )
    selected = select_moments(
        [{"start": 0, "end": 1, "score": 1, "title": "alias moment"}],
        source_duration_seconds=1,
        limits=_limits(
            max_clips=1,
            stages={
                **_stages(),
                StageName.RENDER: StageCaps(
                    max_artifacts=2,
                    max_artifact_bytes=1024,
                    max_cost_usd=0,
                ),
            },
        ),
    )
    assert selected[0].start_seconds == 0


def test_selection_is_score_ordered_non_overlapping_and_bounded() -> None:
    selected = select_moments(
        [
            {
                "start_seconds": 0,
                "end_seconds": 1.5,
                "score": 0.5,
                "title": "lower overlap",
            },
            {
                "start_seconds": 0.5,
                "end_seconds": 2,
                "score": 0.9,
                "title": "winner",
                "clip_id": "best",
            },
            {
                "start_seconds": 2.2,
                "end_seconds": 3.5,
                "score": 0.7,
                "title": "second",
            },
        ],
        source_duration_seconds=4,
        limits=_limits(),
    )
    assert [moment.clip_id for moment in selected] == ["best", "clip-002"]
    assert [moment.title for moment in selected] == ["winner", "second"]


def test_generated_clip_ids_do_not_collide_with_explicit_ids() -> None:
    selected = select_moments(
        [
            {
                "start": 0,
                "end": 1,
                "score": 1,
                "title": "explicit",
                "clip_id": "clip-002",
            },
            {"start": 2, "end": 3, "score": 0.5, "title": "generated"},
        ],
        source_duration_seconds=4,
        limits=_limits(),
    )
    assert [moment.clip_id for moment in selected] == ["clip-002", "clip-003"]


def test_caption_cues_are_clip_relative_and_emit_subrip() -> None:
    plan = select_moments(
        [
            {
                "start_seconds": 2,
                "end_seconds": 3.5,
                "score": 1,
                "title": "captioned",
            }
        ],
        source_duration_seconds=4,
        limits=_limits(max_clips=1, stages={
            **_stages(),
            StageName.RENDER: StageCaps(
                max_artifacts=2,
                max_artifact_bytes=1024,
                max_cost_usd=0,
            ),
        }),
    )[0]
    cues = caption_cues(_words(), plan, RenderConfig(width=180, height=320))
    assert cues[0].start_seconds == 0
    assert cues[-1].end_seconds == pytest.approx(1.35)
    content = render_srt(cues)
    assert "00:00:00,000 -->" in content
    assert "This is another moment" in content


def test_stage_ledger_rejects_cost_and_artifact_caps_without_mutation() -> None:
    ledger = StageLedger(_stages(ranking_cost=0.25))
    ledger.record(StageName.RANK, cost_usd=0.2)
    with pytest.raises(StageLimitExceeded, match="rank stage cap exceeded"):
        ledger.record(StageName.RANK, cost_usd=0.1)
    assert ledger.snapshot()[StageName.RANK].cost_usd == pytest.approx(0.2)

    ledger.record(StageName.RENDER, artifacts=4)
    with pytest.raises(StageLimitExceeded, match="artifacts 5>4"):
        ledger.record(StageName.RENDER, artifacts=1)


def test_real_runner_renders_portrait_captioned_clips_and_manifests(
    finite_av_source: Path,
    tmp_path: Path,
) -> None:
    seen: list[RankingRequest] = []

    def rank(request: RankingRequest) -> RankingResult:
        seen.append(request)
        return RankingResult(
            moments=(
                RankedMoment(
                    start_seconds=0.1,
                    end_seconds=1.6,
                    score=0.8,
                    title="First key point",
                ),
                RankedMoment(
                    start_seconds=1.9,
                    end_seconds=3.4,
                    score=0.7,
                    title="Second key point",
                ),
            ),
            cost_usd=0.05,
        )

    output = tmp_path / "output"
    result = AutoClipperRunner(
        limits=_limits(),
        render_config=RenderConfig(
            width=180,
            height=320,
            fps=15,
            preset="ultrafast",
            caption_font_size=16,
        ),
    ).run(
        source_path=finite_av_source,
        words=_words(),
        ranking=rank,
        output_dir=output,
        transcription_cost_usd=0.1,
    )

    assert len(seen) == 1
    assert seen[0].source_path == str(finite_av_source.resolve())
    assert seen[0].words == _words()
    assert len(result.rendered_clips) == 2
    assert result.stage_usage[StageName.TRANSCRIBE].cost_usd == pytest.approx(0.1)
    assert result.stage_usage[StageName.RANK].cost_usd == pytest.approx(0.05)
    assert result.stage_usage[StageName.RENDER].artifacts == 4
    assert result.stage_usage[StageName.PUBLISH].artifacts == 2

    for clip in result.rendered_clips:
        video = output / clip.video.path
        captions = output / clip.captions.path
        assert video.is_file() and captions.is_file()
        assert clip.width == 180 and clip.height == 320
        assert clip.video.sha256 == (
            "sha256:" + hashlib.sha256(video.read_bytes()).hexdigest()
        )
        assert "-->" in captions.read_text(encoding="utf-8")
        probe = json.loads(
            subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height",
                    "-of",
                    "json",
                    str(video),
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
        assert probe["streams"][0] == {"width": 180, "height": 320}

    clip_manifest = json.loads((output / result.clip_manifest.path).read_text())
    publish_manifest = json.loads((output / result.publish_manifest.path).read_text())
    assert clip_manifest["schema_version"] == "livepeer.auto_clipper_manifest.v1"
    assert len(clip_manifest["clips"]) == 2
    assert all(clip["captions_burned"] is True for clip in clip_manifest["clips"])
    assert clip_manifest["stage_usage"] == {
        stage.value: usage.model_dump(mode="json")
        for stage, usage in result.stage_usage.items()
    }
    assert result.stage_usage[StageName.PUBLISH].artifact_bytes == (
        result.clip_manifest.bytes + result.publish_manifest.bytes
    )
    assert publish_manifest["schema_version"] == "livepeer.publish_manifest.v1"
    assert {item["state"] for item in publish_manifest["items"]} == {"prepared"}


def test_cost_cap_fails_before_render_and_rolls_back_output(
    finite_av_source: Path,
    tmp_path: Path,
) -> None:
    output = tmp_path / "cost-failure"
    runner = AutoClipperRunner(
        limits=_limits(stages=_stages(ranking_cost=0.01)),
        render_config=RenderConfig(width=180, height=320),
    )
    with pytest.raises(StageLimitExceeded, match="rank stage cap exceeded"):
        runner.run(
            source_path=finite_av_source,
            words=_words(),
            ranking=RankingResult(
                moments=(
                    RankedMoment(
                        start_seconds=0.1,
                        end_seconds=1.6,
                        score=1,
                        title="Too expensive",
                    ),
                ),
                cost_usd=0.02,
            ),
            output_dir=output,
        )
    assert output.is_dir()
    assert list(output.iterdir()) == []


def test_selected_moment_without_words_fails_and_rolls_back(
    finite_av_source: Path,
    tmp_path: Path,
) -> None:
    output = tmp_path / "uncaptioned"
    with pytest.raises(InputValidationError, match="contains no transcript words"):
        AutoClipperRunner(
            limits=_limits(),
            render_config=RenderConfig(width=180, height=320),
        ).run(
            source_path=finite_av_source,
            words=(
                WordTiming(text="only early", start_seconds=0.1, end_seconds=0.5),
            ),
            ranking=(
                RankedMoment(
                    start_seconds=2,
                    end_seconds=3.2,
                    score=1,
                    title="No captions",
                ),
            ),
            output_dir=output,
        )
    assert list(output.iterdir()) == []
