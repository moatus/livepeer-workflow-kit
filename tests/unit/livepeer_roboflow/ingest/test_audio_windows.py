from __future__ import annotations

import asyncio
from fractions import Fraction
from pathlib import Path
import wave

import pytest

from livepeer_roboflow.ingest import (
    AudioFrame,
    AudioPort,
    AudioWindowPolicy,
    materialize_audio_windows,
)


class _ListAudioPort:
    source_id = "mic-a"
    timeline_id = "timeline-a"

    def __init__(self, frames: list[AudioFrame]) -> None:
        self._frames = tuple(frames)

    async def frames(self):
        for frame in self._frames:
            yield frame


def _frame(sequence: int, start_ns: int, *, discontinuity_id: int = 0) -> AudioFrame:
    samples = 1_920
    return AudioFrame(
        source_id="mic-a",
        sequence=sequence,
        start_ns=start_ns,
        end_ns=start_ns + 40_000_000,
        discontinuity_id=discontinuity_id,
        pcm=bytes([sequence + 1, 0]) * samples,
        sample_rate=48_000,
        channels=1,
        sample_format="pcm_s16le",
        original_pts=start_ns,
        original_time_base=Fraction(1, 1_000_000_000),
    )


def _sample_frame(
    sequence: int,
    *,
    start_ns: int,
    samples: int,
    sample_rate: int = 48_000,
) -> AudioFrame:
    duration_ns = samples * 1_000_000_000 // sample_rate
    return AudioFrame(
        source_id="mic-a",
        sequence=sequence,
        start_ns=start_ns,
        end_ns=start_ns + duration_ns,
        discontinuity_id=0,
        pcm=bytes([sequence + 1, 0]) * samples,
        sample_rate=sample_rate,
        channels=1,
        sample_format="pcm_s16le",
        original_pts=sequence,
        original_time_base=Fraction(1, sample_rate),
    )


def _wav_frames(path) -> int:
    with wave.open(str(path), "rb") as wav_file:
        return wav_file.getnframes()


def test_audio_window_materializer_applies_fixed_duration_overlap_and_tail(tmp_path):
    frames = [_frame(index, index * 40_000_000) for index in range(5)]
    policy = AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=40_000_000)

    async def scenario():
        return [
            window
            async for window in materialize_audio_windows(
                _ListAudioPort(frames),
                output_dir=tmp_path,
                policy=policy,
            )
        ]

    windows = asyncio.run(scenario())

    assert [(item.start_ns, item.end_ns) for item in windows] == [
        (0, 80_000_000),
        (40_000_000, 120_000_000),
        (80_000_000, 160_000_000),
        (120_000_000, 200_000_000),
    ]
    assert [item.discontinuity_id for item in windows] == [0, 0, 0, 0]
    assert [_wav_frames(item.path) for item in windows] == [3_840] * 4


def test_audio_window_materializer_never_crosses_discontinuity(tmp_path):
    frames = [
        _frame(0, 0),
        _frame(1, 40_000_000),
        _frame(2, 200_000_000, discontinuity_id=1),
        _frame(3, 240_000_000, discontinuity_id=1),
        _frame(4, 280_000_000, discontinuity_id=1),
    ]
    policy = AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=40_000_000)

    async def scenario():
        return [
            window
            async for window in materialize_audio_windows(
                _ListAudioPort(frames),
                output_dir=tmp_path,
                policy=policy,
            )
        ]

    windows = asyncio.run(scenario())

    assert [(item.start_ns, item.end_ns, item.discontinuity_id) for item in windows] == [
        (0, 80_000_000, 0),
        (200_000_000, 280_000_000, 1),
        (240_000_000, 320_000_000, 1),
    ]
    assert all(not (item.start_ns < 200_000_000 < item.end_ns) for item in windows)


def test_audio_window_materializer_writes_lazily_when_consumer_aborts_mid_batch(
    tmp_path,
):
    frame = AudioFrame(
        source_id="mic-a",
        sequence=0,
        start_ns=0,
        end_ns=240_000_000,
        discontinuity_id=0,
        pcm=bytes([1, 0]) * 11_520,
        sample_rate=48_000,
        channels=1,
        sample_format="pcm_s16le",
        original_pts=0,
        original_time_base=Fraction(1, 48_000),
    )
    policy = AudioWindowPolicy(duration_ns=80_000_000, overlap_ns=0)

    async def scenario():
        async for window in materialize_audio_windows(
            _ListAudioPort([frame]),
            output_dir=tmp_path,
            policy=policy,
        ):
            return window
        raise AssertionError("expected at least one window")

    first_window = asyncio.run(scenario())

    assert first_window.path.exists()
    assert sorted(path.name for path in Path(tmp_path).glob("*.wav")) == [
        first_window.path.name
    ]


def test_audio_window_materializer_tolerates_sub_sample_pts_rounding(tmp_path):
    duration_ns = 1_024 * 1_000_000_000 // 48_000
    frames = [
        _sample_frame(0, start_ns=0, samples=1_024),
        _sample_frame(1, start_ns=duration_ns + 1, samples=1_024),
    ]

    async def scenario():
        return [
            window
            async for window in materialize_audio_windows(
                _ListAudioPort(frames),
                output_dir=tmp_path,
                policy=AudioWindowPolicy(duration_ns=(duration_ns * 2) + 1),
            )
        ]

    windows = asyncio.run(scenario())

    assert [(item.start_ns, item.end_ns) for item in windows] == [
        (0, (duration_ns * 2) + 1)
    ]


def test_audio_window_materializer_rejects_larger_gap_without_silent_join(tmp_path):
    duration_ns = 1_024 * 1_000_000_000 // 48_000
    frames = [
        _sample_frame(0, start_ns=0, samples=1_024),
        _sample_frame(1, start_ns=duration_ns + 1_000_000, samples=1_024),
    ]

    async def scenario():
        return [
            window
            async for window in materialize_audio_windows(
                _ListAudioPort(frames),
                output_dir=tmp_path,
                policy=AudioWindowPolicy(duration_ns=duration_ns * 2),
            )
        ]

    with pytest.raises(ValueError, match="delta_ns=1000000"):
        asyncio.run(scenario())
