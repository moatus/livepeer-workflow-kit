import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping

import pytest

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="requires ffmpeg on PATH"
)

import livepeer_roboflow.block_catalog as block_catalog
import livepeer_roboflow.workflow_executor as workflow_executor
from livepeer_roboflow.block_catalog import describe_installed_block
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.workflow_executor import run_workflow, workflow_contains_livepeer_block
from roboflow_livepeer_blocks.local_media import (
    LOCAL_MEDIA_TRIM_BLOCK_TYPE,
    LivepeerLocalMediaTrimV1,
    LocalMediaTrimError,
)


def _make_tone(path: Path, *, duration_seconds: float = 3.0) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration_seconds}",
            str(path),
        ],
        check=True,
    )


def test_local_media_trim_catalog_is_local_not_runtime_backed() -> None:
    entry = describe_installed_block(LOCAL_MEDIA_TRIM_BLOCK_TYPE)

    assert entry["origin"] == "livepeer"
    assert "livepeer" not in entry
    assert entry["local_execution"] == {
        "provider_required": False,
        "driver_id": "local.media.trim.ffmpeg@v1",
    }
    assert entry["input_schema"]["required"] == ["media_path", "transcript_chunks"]


def test_local_media_trim_block_writes_real_artifact(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    _make_tone(source)

    result = LivepeerLocalMediaTrimV1().run(
        media_path=str(source),
        transcript_chunks=[
            {"start": 0.0, "end": 1.0, "text": "brief opening"},
            {"start": 1.0, "end": 2.4, "text": "the important python punchline"},
        ],
        selection_text="important punchline",
        output_dir=str(tmp_path / "clips"),
        start_padding_seconds=0.0,
        end_padding_seconds=0.0,
        max_duration_seconds=2.0,
    )

    clip = Path(result["clip_path"])
    assert clip.is_file()
    assert clip.stat().st_size > 0
    assert result["selection_reason"] == "selection_text_overlap"
    assert result["caption"] == "the important python punchline"
    assert result["start_seconds"] == 1.0
    assert result["end_seconds"] == 2.4


def test_local_media_trim_workflow_does_not_require_provider(tmp_path: Path) -> None:
    source = tmp_path / "source.wav"
    _make_tone(source)
    workflow = {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "audio_path"},
        ],
        "steps": [
            {
                "type": LOCAL_MEDIA_TRIM_BLOCK_TYPE,
                "name": "trim",
                "media_path": "$inputs.audio_path",
                "transcript_chunks": [
                    {"start": 0.0, "end": 1.2, "text": "local clip"},
                ],
                "output_dir": str(tmp_path / "clips"),
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "clip_path",
                "selector": "$steps.trim.clip_path",
            }
        ],
    }

    assert workflow_contains_livepeer_block(workflow) is False
    result = run_workflow(
        workflow,
        input_entries=(f'audio_path="{source}"',),
    )

    assert Path(result.outputs[0]["clip_path"]).is_file()
    assert result.contains_livepeer_blocks is False


def test_runtime_block_detection_survives_catalog_without_livepeer_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        block_catalog,
        "list_installed_blocks",
        lambda: [
            {
                "discriminator": "roboflow_core/expression@v1",
                "deprecated_aliases": [],
                "origin": "roboflow_core",
            }
        ],
    )

    workflow = {
        "steps": [
            {
                "type": "roboflow_livepeer_blocks/livepeer_text_completion@v1",
                "name": "complete",
            }
        ]
    }

    assert workflow_executor.workflow_contains_livepeer_block(workflow) is True
    assert (
        block_catalog.is_livepeer_runtime_discriminator(LOCAL_MEDIA_TRIM_BLOCK_TYPE)
        is False
    )


def test_runtime_block_without_injected_runtime_fails_before_provider_work() -> None:
    from roboflow_livepeer_blocks.text_completion import LivepeerTextCompletionV1

    with pytest.raises(FiniteWorkflowError) as exc_info:
        LivepeerTextCompletionV1(livepeer_runtime=None).run(prompt="hello")

    assert exc_info.value.code == "livepeer_runtime_missing"


@pytest.mark.parametrize(
    "chunks",
    [
        [],
        [{"start": 0.0, "end": 1.0, "text": ""}],
        [{"start": "nope", "end": 1.0, "text": "bad timing"}],
        [{"start": 0.0, "end": 0.0, "text": "bad duration"}],
        [{"text": "missing timing"}],
    ],
)
def test_local_media_trim_fails_closed_without_usable_transcript_chunks(
    tmp_path: Path,
    chunks: list[Any],
) -> None:
    source = tmp_path / "source.wav"
    _make_tone(source)

    with pytest.raises(LocalMediaTrimError) as exc_info:
        LivepeerLocalMediaTrimV1().run(
            media_path=str(source),
            transcript_chunks=chunks,
            output_dir=str(tmp_path / "clips"),
        )

    assert exc_info.value.code == "local_media_transcript_chunks_invalid"
    assert not (tmp_path / "clips").exists()


def test_local_media_trim_valid_transcript_chunks_keep_honest_reason(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.wav"
    _make_tone(source)

    result = LivepeerLocalMediaTrimV1().run(
        media_path=str(source),
        transcript_chunks=[
            {"start": 0.0, "duration": 0.5, "text": "short"},
            {"start": 0.5, "end": 2.0, "transcript": "long transcript backed segment"},
        ],
        selection_text="",
        output_dir=str(tmp_path / "clips"),
        start_padding_seconds=0.0,
        end_padding_seconds=0.0,
    )

    assert result["selection_reason"] == "longest_transcript_chunk"
    segment: Mapping[str, Any] = result["segment"]
    assert segment["text"] == "long transcript backed segment"
    assert segment["start"] == 0.5
    assert segment["end"] == 2.0
