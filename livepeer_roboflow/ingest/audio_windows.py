"""Timestamp-preserving bounded audio window materialization."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator, Iterator
import wave

from .models import AudioFrame, AudioPort

_NS_PER_SECOND = 1_000_000_000


@dataclass(frozen=True)
class AudioWindowPolicy:
    """Fixed-duration audio windowing policy owned by the application."""

    duration_ns: int
    overlap_ns: int = 0

    def __post_init__(self) -> None:
        if self.duration_ns <= 0:
            raise ValueError("duration_ns must be positive")
        if self.overlap_ns < 0:
            raise ValueError("overlap_ns must be non-negative")
        if self.overlap_ns >= self.duration_ns:
            raise ValueError("overlap_ns must be smaller than duration_ns")

    @classmethod
    def from_seconds(
        cls, *, duration_seconds: float, overlap_seconds: float = 0.0
    ) -> "AudioWindowPolicy":
        return cls(
            duration_ns=_seconds_to_ns(duration_seconds, "duration_seconds"),
            overlap_ns=_seconds_to_ns(overlap_seconds, "overlap_seconds"),
        )

    @property
    def stride_ns(self) -> int:
        return self.duration_ns - self.overlap_ns


@dataclass(frozen=True)
class AudioWindow:
    """Materialized bounded audio input with authoritative source timing."""

    source_id: str
    sequence: int
    start_ns: int
    end_ns: int
    discontinuity_id: int
    path: Path
    sample_rate: int
    channels: int
    sample_format: str
    source_start_sequence: int
    source_end_sequence: int

    def as_dict(self) -> dict[str, object]:
        return {
            "source_id": self.source_id,
            "sequence": self.sequence,
            "start_ns": self.start_ns,
            "end_ns": self.end_ns,
            "discontinuity_id": self.discontinuity_id,
            "path": str(self.path),
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "sample_format": self.sample_format,
            "source_start_sequence": self.source_start_sequence,
            "source_end_sequence": self.source_end_sequence,
        }


async def materialize_audio_windows(
    audio_port: AudioPort,
    *,
    output_dir: str | Path,
    policy: AudioWindowPolicy,
    prefix: str = "audio-window",
) -> AsyncIterator[AudioWindow]:
    """Materialize ordered WAV windows without crossing discontinuities."""

    materializer = _WindowMaterializer(
        output_dir=Path(output_dir),
        policy=policy,
        prefix=prefix,
    )
    async for frame in audio_port.frames():
        for window in materializer.add(frame):
            yield window
    for window in materializer.finish():
        yield window


class _WindowMaterializer:
    def __init__(
        self,
        *,
        output_dir: Path,
        policy: AudioWindowPolicy,
        prefix: str,
    ) -> None:
        self._output_dir = output_dir
        self._policy = policy
        self._prefix = _safe_prefix(prefix)
        self._window_sequence = 0
        self._reset_segment()

    def add(self, frame: AudioFrame) -> Iterator[AudioWindow]:
        self._validate_frame(frame)
        if self._discontinuity_id is None:
            self._start_segment(frame)
        elif frame.discontinuity_id != self._discontinuity_id:
            yield from self.finish()
            self._start_segment(frame)
            self._append(frame)
            yield from self._emit_full_windows()
            return
        self._append(frame)
        yield from self._emit_full_windows()

    def finish(self) -> Iterator[AudioWindow]:
        try:
            if self._segment_start_ns is None or self._buffer_end_ns is None:
                return
            if self._last_emitted_end_ns is None:
                if self._buffer_end_ns > self._next_window_start_ns:
                    yield self._write_window(self._next_window_start_ns, self._buffer_end_ns)
            elif self._buffer_end_ns > self._last_emitted_end_ns:
                yield self._write_window(self._next_window_start_ns, self._buffer_end_ns)
        finally:
            self._reset_segment()

    def _emit_full_windows(self) -> Iterator[AudioWindow]:
        assert self._buffer_end_ns is not None
        while (
            self._buffer_end_ns - self._next_window_start_ns
            >= self._policy.duration_ns
        ):
            end_ns = self._next_window_start_ns + self._policy.duration_ns
            yield self._write_window(self._next_window_start_ns, end_ns)
            self._next_window_start_ns = end_ns - self._policy.overlap_ns
            self._drop_before(self._next_window_start_ns)

    def _write_window(self, start_ns: int, end_ns: int) -> AudioWindow:
        assert self._source_id is not None
        assert self._discontinuity_id is not None
        assert self._sample_rate is not None
        assert self._channels is not None
        assert self._sample_format is not None
        assert self._buffer_start_ns is not None
        assert self._source_start_sequence is not None
        assert self._source_end_sequence is not None
        pcm = self._slice_pcm(start_ns, end_ns)
        self._output_dir.mkdir(parents=True, exist_ok=True)
        path = self._output_dir / f"{self._prefix}-{self._window_sequence:06d}.wav"
        _write_wav(
            path,
            pcm=pcm,
            sample_rate=self._sample_rate,
            channels=self._channels,
            sample_format=self._sample_format,
        )
        window = AudioWindow(
            source_id=self._source_id,
            sequence=self._window_sequence,
            start_ns=start_ns,
            end_ns=end_ns,
            discontinuity_id=self._discontinuity_id,
            path=path,
            sample_rate=self._sample_rate,
            channels=self._channels,
            sample_format=self._sample_format,
            source_start_sequence=self._source_start_sequence,
            source_end_sequence=self._source_end_sequence,
        )
        self._window_sequence += 1
        self._last_emitted_end_ns = end_ns
        return window

    def _slice_pcm(self, start_ns: int, end_ns: int) -> bytes:
        assert self._buffer_start_ns is not None
        assert self._sample_rate is not None
        assert self._bytes_per_sample_frame is not None
        start_sample = _ns_to_sample_offset(
            start_ns - self._buffer_start_ns,
            self._sample_rate,
        )
        end_sample = _ns_to_sample_offset(
            end_ns - self._buffer_start_ns,
            self._sample_rate,
        )
        start_byte = start_sample * self._bytes_per_sample_frame
        end_byte = end_sample * self._bytes_per_sample_frame
        return bytes(self._buffer[start_byte:end_byte])

    def _drop_before(self, start_ns: int) -> None:
        assert self._buffer_start_ns is not None
        assert self._sample_rate is not None
        assert self._bytes_per_sample_frame is not None
        if start_ns <= self._buffer_start_ns:
            return
        samples = _ns_to_sample_offset(start_ns - self._buffer_start_ns, self._sample_rate)
        byte_count = samples * self._bytes_per_sample_frame
        if byte_count > 0:
            del self._buffer[:byte_count]
            self._buffer_start_ns = start_ns

    def _append(self, frame: AudioFrame) -> None:
        if self._buffer_start_ns is None:
            self._buffer_start_ns = frame.start_ns
        self._buffer.extend(frame.pcm)
        self._buffer_end_ns = frame.end_ns
        self._source_end_sequence = frame.sequence

    def _start_segment(self, frame: AudioFrame) -> None:
        self._source_id = frame.source_id
        self._discontinuity_id = frame.discontinuity_id
        self._sample_rate = frame.sample_rate
        self._channels = frame.channels
        self._sample_format = frame.sample_format
        self._bytes_per_sample_frame = (
            _sample_width_bytes(frame.sample_format) * frame.channels
        )
        self._segment_start_ns = frame.start_ns
        self._buffer_start_ns = frame.start_ns
        self._buffer_end_ns = frame.start_ns
        self._next_window_start_ns = frame.start_ns
        self._source_start_sequence = frame.sequence
        self._source_end_sequence = frame.sequence

    def _validate_frame(self, frame: AudioFrame) -> None:
        if frame.end_ns <= frame.start_ns:
            raise ValueError("audio frame end_ns must be greater than start_ns")
        if not frame.pcm:
            raise ValueError("audio frame pcm must not be empty")
        if frame.sample_rate <= 0:
            raise ValueError("audio frame sample_rate must be positive")
        if frame.channels <= 0:
            raise ValueError("audio frame channels must be positive")
        if self._discontinuity_id is None:
            return
        if frame.discontinuity_id != self._discontinuity_id:
            return
        if (
            frame.source_id != self._source_id
            or frame.sample_rate != self._sample_rate
            or frame.channels != self._channels
            or frame.sample_format != self._sample_format
        ):
            raise ValueError("audio format changed within one discontinuity")
        if self._buffer_end_ns is not None:
            delta_ns = frame.start_ns - self._buffer_end_ns
            tolerance_ns = _contiguity_tolerance_ns(frame.sample_rate)
            if abs(delta_ns) > tolerance_ns:
                raise ValueError(
                    "audio frames must be contiguous within one discontinuity "
                    f"(delta_ns={delta_ns})"
                )

    def _reset_segment(self) -> None:
        self._source_id: str | None = None
        self._discontinuity_id: int | None = None
        self._sample_rate: int | None = None
        self._channels: int | None = None
        self._sample_format: str | None = None
        self._bytes_per_sample_frame: int | None = None
        self._segment_start_ns: int | None = None
        self._buffer_start_ns: int | None = None
        self._buffer_end_ns: int | None = None
        self._next_window_start_ns = 0
        self._last_emitted_end_ns: int | None = None
        self._source_start_sequence: int | None = None
        self._source_end_sequence: int | None = None
        self._buffer = bytearray()


def _write_wav(
    path: Path,
    *,
    pcm: bytes,
    sample_rate: int,
    channels: int,
    sample_format: str,
) -> None:
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(_sample_width_bytes(sample_format))
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm)


def _sample_width_bytes(sample_format: str) -> int:
    if sample_format in {"pcm_s8", "pcm_u8"}:
        return 1
    if sample_format in {"pcm_s24le", "pcm_s24be"}:
        return 3
    if sample_format in {"pcm_s32le", "pcm_s32be", "pcm_f32le", "pcm_f32be"}:
        return 4
    return 2


def _ns_to_sample_offset(delta_ns: int, sample_rate: int) -> int:
    if delta_ns <= 0:
        return 0
    numerator = delta_ns * sample_rate
    quotient, remainder = divmod(numerator, _NS_PER_SECOND)
    if remainder * 2 >= _NS_PER_SECOND:
        quotient += 1
    return quotient


def _contiguity_tolerance_ns(sample_rate: int) -> int:
    return max(1, (_NS_PER_SECOND + sample_rate - 1) // sample_rate)


def _seconds_to_ns(value: float, field: str) -> int:
    seconds = float(value)
    if seconds < 0:
        raise ValueError(f"{field} must be non-negative")
    return int(round(seconds * _NS_PER_SECOND))


def _safe_prefix(value: str) -> str:
    prefix = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "-" for ch in value)
    return prefix.strip("-_") or "audio-window"


__all__ = [
    "AudioWindow",
    "AudioWindowPolicy",
    "materialize_audio_windows",
]
