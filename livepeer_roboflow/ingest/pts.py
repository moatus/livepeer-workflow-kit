"""Media-PTS side channel for ffmpeg PCM/video fanout."""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from typing import Any, BinaryIO, Optional

_VIDEO = re.compile(
    r"Parsed_showinfo_\d+.*?\bn:\s*(\d+).*?\bpts_time:\s*([-+0-9.eE]+)"
)
_AUDIO = re.compile(
    r"Parsed_ashowinfo_\d+.*?\bn:\s*(\d+).*?\bpts_time:\s*([-+0-9.eE]+)"
    r".*?\bnb_samples:\s*(\d+)"
)
_RECORD_START = re.compile(r"\[Parsed_(?:a?showinfo)_\d+\s+@")
_RECORD_ID = re.compile(r"Parsed_(?:a?showinfo)_\d+")


@dataclass(frozen=True)
class AudioPtsSpan:
    sample_offset: int
    sample_count: int
    pts_seconds: float


class MediaPtsTracker:
    """Parse ffmpeg ``showinfo``/``ashowinfo`` without opening media again."""

    def __init__(self, stderr: Optional[BinaryIO], *, sample_rate: int = 16_000) -> None:
        self.sample_rate = int(sample_rate)
        self._stderr = stderr
        self._condition = threading.Condition()
        self._video: dict[int, float] = {}
        self._audio: list[AudioPtsSpan] = []
        self._audio_samples = 0
        self._audio_frame_samples: Optional[int] = None
        self._closed = stderr is None
        self._thread: Optional[threading.Thread] = None
        if stderr is not None:
            self._thread = threading.Thread(
                target=self._consume,
                name="livepeer-ffmpeg-media-pts",
                daemon=True,
            )
            self._thread.start()

    def _consume(self) -> None:
        assert self._stderr is not None
        try:
            while True:
                raw = self._stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace")
                starts = [match.start() for match in _RECORD_START.finditer(line)]
                records: list[tuple[str, re.Match[str]]] = []
                for index, start in enumerate(starts):
                    end = starts[index + 1] if index + 1 < len(starts) else len(line)
                    record = line[start:end]
                    audio_match = _AUDIO.search(record)
                    video_match = _VIDEO.search(record)
                    if audio_match is not None:
                        records.append(("audio", audio_match))
                    elif video_match is not None:
                        records.append(("video", video_match))
                seen = {
                    (kind, int(match.group(1)))
                    for kind, match in records
                }
                # Some ffmpeg builds omit the leading ``[`` when concurrent
                # filter logs are coalesced. Recover complete records without
                # allowing one incomplete record to consume fields from the
                # next record.
                for kind, pattern in (("audio", _AUDIO), ("video", _VIDEO)):
                    for match in pattern.finditer(line):
                        if len(_RECORD_ID.findall(match.group(0))) != 1:
                            continue
                        key = (kind, int(match.group(1)))
                        if key not in seen:
                            records.append((kind, match))
                            seen.add(key)
                records.sort(key=lambda item: (item[0], int(item[1].group(1))))
                with self._condition:
                    for kind, match in records:
                        if kind == "audio":
                            frame_index = int(match.group(1))
                            count = int(match.group(3))
                            if self._audio_frame_samples is None:
                                self._audio_frame_samples = count
                            sample_offset = frame_index * self._audio_frame_samples
                            self._audio.append(
                                AudioPtsSpan(
                                    sample_offset=sample_offset,
                                    sample_count=count,
                                    pts_seconds=float(match.group(2)),
                                )
                            )
                            self._audio_samples = max(
                                self._audio_samples,
                                sample_offset + count,
                            )
                        else:
                            self._video[int(match.group(1))] = float(match.group(2))
                    self._condition.notify_all()
        finally:
            with self._condition:
                self._closed = True
                self._condition.notify_all()

    def _wait(self, predicate: Any, timeout: float) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        with self._condition:
            while not predicate() and not self._closed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)

    def video_pts(self, frame_index: int, *, timeout: float = 2.0) -> Optional[float]:
        index = int(frame_index)
        self._wait(
            lambda: index in self._video and bool(self._audio),
            timeout,
        )
        with self._condition:
            value = self._video.get(index)
            origin = self._origin_unlocked()
            return value - origin if value is not None and origin is not None else value

    def audio_pts(self, sample_offset: int, *, timeout: float = 2.0) -> Optional[float]:
        offset = max(0, int(sample_offset))
        self._wait(
            lambda: bool(self._video)
            and bool(self._audio)
            and (
                self._audio[-1].sample_offset + self._audio[-1].sample_count > offset
                or self._closed
            ),
            timeout,
        )
        with self._condition:
            for span in reversed(self._audio):
                if span.sample_offset <= offset < span.sample_offset + span.sample_count:
                    value = span.pts_seconds + (
                        (offset - span.sample_offset) / self.sample_rate
                    )
                    origin = self._origin_unlocked()
                    return value - origin if origin is not None else value
            if self._audio and offset == (
                self._audio[-1].sample_offset + self._audio[-1].sample_count
            ):
                last = self._audio[-1]
                value = last.pts_seconds + (last.sample_count / self.sample_rate)
                origin = self._origin_unlocked()
                return value - origin if origin is not None else value
            # ``asetnsamples`` makes PCM output frames a fixed 1,024 samples.
            # If ffmpeg drops one diagnostic record, reconstruct that frame's
            # timestamp from the observed stream origin rather than shifting
            # every later byte offset or returning no timestamp.
            audio_origin = self._audio_stream_origin_unlocked()
            if audio_origin is not None and (
                offset <= self._audio_samples or self._closed
            ):
                value = audio_origin + (offset / self.sample_rate)
                origin = self._origin_unlocked()
                return value - origin if origin is not None else value
        return None

    def _audio_stream_origin_unlocked(self) -> Optional[float]:
        if not self._audio:
            return None
        first = self._audio[0]
        return first.pts_seconds - (first.sample_offset / self.sample_rate)

    def _origin_unlocked(self) -> Optional[float]:
        candidates: list[float] = []
        if self._video:
            candidates.append(self._video[min(self._video)])
        if self._audio:
            candidates.append(self._audio[0].pts_seconds)
        return min(candidates) if candidates else None

    def snapshot(self) -> dict[str, Any]:
        with self._condition:
            return {
                "clock_source": "ffmpeg_filter_pts",
                "video_frame_count": len(self._video),
                "audio_span_count": len(self._audio),
                "audio_sample_count": self._audio_samples,
                "origin_input_pts_seconds": self._origin_unlocked(),
            }

    def close(self) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)


class TimestampedPcmReader:
    """PCM reader with sample-offset to upstream media-PTS lookup."""

    def __init__(self, stream: BinaryIO, tracker: MediaPtsTracker) -> None:
        self._stream = stream
        self.pts_tracker = tracker

    def read(self, size: int = -1) -> bytes:
        return self._stream.read(size)

    def pts_for_sample(self, sample_offset: int) -> Optional[float]:
        return self.pts_tracker.audio_pts(sample_offset)


__all__ = ["AudioPtsSpan", "MediaPtsTracker", "TimestampedPcmReader"]
