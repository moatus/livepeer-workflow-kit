"""Direct Livepeer Open Clearinghouse handoff client for audio transcription."""

from __future__ import annotations

import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from .audio import AudioChunk, materialize_audio_chunks
from .config import DEFAULT_OPEN_CLEARINGHOUSE_URL
from .loc_jobs import execute_paid_job

try:
    import httpx
except ImportError:  # pragma: no cover - exercised only in minimal environments
    httpx = None  # type: ignore[assignment]


DEFAULT_CAPABILITY = "openai:audio-transcriptions"
DEFAULT_OFFERING = "whisper-large-v3"
DEFAULT_RESPONSE_FORMAT = "json"
@dataclass(frozen=True)
class ChunkTranscription:
    chunk: AudioChunk
    text: str
    actual_units: int
    job_id: Optional[str]
    work_id: Optional[str]
    raw_responses: Dict[str, Any]
    segments: tuple[Dict[str, Any], ...] = ()
    words: tuple[Dict[str, Any], ...] = ()


def _extract_text(payload: Any) -> str:
    if isinstance(payload, dict):
        text = payload.get("text")
        if isinstance(text, str):
            return text
        if isinstance(payload.get("transcript"), str):
            return payload["transcript"]
    if isinstance(payload, str):
        return payload
    return ""


def _transcription_body(payload: Any) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        return {}
    body = payload
    for key in ("data", "result", "transcription"):
        nested = body.get(key)
        if isinstance(nested, Mapping):
            body = nested
            break
    return body


def _finite_timestamp(value: Any, *, label: str) -> float:
    if isinstance(value, bool):
        raise RuntimeError(f"transcription {label} must be a finite number")
    try:
        timestamp = float(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            f"transcription {label} must be a finite number"
        ) from exc
    if not math.isfinite(timestamp):
        raise RuntimeError(f"transcription {label} must be a finite number")
    return timestamp


def _timestamped_items(
    payload: Any,
    *,
    key: str,
    duration_seconds: float,
) -> tuple[Dict[str, Any], ...]:
    body = _transcription_body(payload)
    raw_items = body.get(key)
    if raw_items is None:
        diarization = body.get("diarization")
        if isinstance(diarization, Mapping):
            raw_items = diarization.get(key)
    if raw_items is None:
        return ()
    if not isinstance(raw_items, list):
        raise RuntimeError(f"transcription {key} must be an array")

    normalized: List[Dict[str, Any]] = []
    previous_start = -1.0
    previous_end = -1.0
    content_key = "word" if key == "words" else "text"
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, Mapping):
            raise RuntimeError(f"transcription {key}[{index}] must be an object")
        start = _finite_timestamp(raw.get("start"), label=f"{key}[{index}].start")
        end = _finite_timestamp(raw.get("end"), label=f"{key}[{index}].end")
        if start < 0 or end < start or end > duration_seconds + 1e-6:
            raise RuntimeError(
                f"transcription {key}[{index}] timestamps are outside the chunk"
            )
        if start < previous_start or end < previous_end:
            raise RuntimeError(f"transcription {key} timestamps are not monotonic")
        content = raw.get(content_key)
        if key == "words" and not isinstance(content, str):
            content = raw.get("text")
        if not isinstance(content, str):
            raise RuntimeError(
                f"transcription {key}[{index}].{content_key} must be a string"
            )
        item = dict(raw)
        item["start"] = start
        item["end"] = end
        item[content_key] = content
        normalized.append(item)
        previous_start = start
        previous_end = end
    return tuple(normalized)


def _offset_items(
    items: tuple[Dict[str, Any], ...],
    *,
    chunk: AudioChunk,
) -> List[Dict[str, Any]]:
    return [
        {
            **item,
            "start": chunk.start_seconds + float(item["start"]),
            "end": chunk.start_seconds + float(item["end"]),
            "chunk_start": float(item["start"]),
            "chunk_end": float(item["end"]),
            "chunk_index": chunk.index,
            "timestamp_source": "model",
        }
        for item in items
    ]


def _assert_global_monotonic(items: List[Dict[str, Any]], *, key: str) -> None:
    previous_start = -1.0
    previous_end = -1.0
    for item in items:
        start = float(item["start"])
        end = float(item["end"])
        if start < previous_start or end < previous_end:
            raise RuntimeError(f"aggregated transcription {key} are not monotonic")
        previous_start = start
        previous_end = end


class LivepeerOpenClearinghouseClient:
    def __init__(
        self,
        api_key: Optional[str],
        base_url: str = DEFAULT_OPEN_CLEARINGHOUSE_URL,
        timeout_seconds: float = 120.0,
        http_client: Any = None,
    ) -> None:
        if not api_key:
            raise ValueError("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY is required")
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            if httpx is None:
                raise RuntimeError("httpx is required to call Livepeer Open Clearinghouse")
            self._client = httpx.Client(timeout=timeout_seconds)
            self._owns_client = True

    def close(self) -> None:
        if self._owns_client and hasattr(self._client, "close"):
            self._client.close()

    def __enter__(self) -> "LivepeerOpenClearinghouseClient":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def transcribe_chunk(
        self,
        chunk: AudioChunk,
        capability: str = DEFAULT_CAPABILITY,
        offering: str = DEFAULT_OFFERING,
        response_format: str = DEFAULT_RESPONSE_FORMAT,
        max_total_units: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
    ) -> ChunkTranscription:
        estimated_units = max(1, math.ceil(chunk.duration_seconds))
        cap = max_total_units or estimated_units + 10

        def _call_broker(broker_url: str, broker_headers: Dict[str, str]) -> Any:
            form: Dict[str, Any] = {
                "model": offering,
                "response_format": response_format,
            }
            if response_format == "verbose_json":
                form["timestamp_granularities[]"] = ["segment", "word"]
            with Path(chunk.path).open("rb") as audio_file:
                return self._client.post(
                    f"{broker_url}/v1/cap",
                    headers=broker_headers,
                    data=form,
                    files={
                        "file": (
                            Path(chunk.path).name,
                            audio_file,
                            "application/octet-stream",
                        )
                    },
                    **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
                )

        paid = execute_paid_job(
            http_client=self._client,
            base_url=self.base_url,
            api_key=self.api_key,
            capability=capability,
            offering=offering,
            estimated_units=estimated_units,
            max_total_units=cap,
            broker_call=_call_broker,
            timeout_seconds=timeout_seconds,
        )
        segments = _timestamped_items(
            paid.body,
            key="segments",
            duration_seconds=chunk.duration_seconds,
        )
        words = _timestamped_items(
            paid.body,
            key="words",
            duration_seconds=chunk.duration_seconds,
        )

        return ChunkTranscription(
            chunk=chunk,
            text=_extract_text(_transcription_body(paid.body)),
            actual_units=paid.actual_units,
            job_id=paid.job_id,
            work_id=paid.work_id,
            raw_responses=paid.raw_responses,
            segments=segments,
            words=words,
        )

    def transcribe_audio_file(
        self,
        audio_path: str,
        chunk_size_seconds: float = 10.0,
        capability: str = DEFAULT_CAPABILITY,
        offering: str = DEFAULT_OFFERING,
        response_format: str = DEFAULT_RESPONSE_FORMAT,
        max_total_units_per_chunk: Optional[int] = None,
        max_total_units: Optional[int] = None,
        timeout_seconds: Optional[float] = None,
    ) -> Dict[str, Any]:
        if max_total_units is not None and max_total_units <= 0:
            raise ValueError("max_total_units must be greater than zero")
        if (
            max_total_units_per_chunk is not None
            and max_total_units_per_chunk <= 0
        ):
            raise ValueError("max_total_units_per_chunk must be greater than zero")
        remaining_units = max_total_units
        with tempfile.TemporaryDirectory(prefix="livepeer-audio-chunks-") as chunk_dir:
            chunks = materialize_audio_chunks(
                audio_path=audio_path,
                output_dir=chunk_dir,
                chunk_size_seconds=chunk_size_seconds,
            )
            chunk_results: List[ChunkTranscription] = []
            for chunk in chunks:
                if remaining_units is not None and remaining_units <= 0:
                    raise RuntimeError(
                        "transcription stopped before opening another job: "
                        "max_total_units exhausted"
                    )
                chunk_cap = max_total_units_per_chunk
                if remaining_units is not None:
                    chunk_cap = (
                        remaining_units
                        if chunk_cap is None
                        else min(chunk_cap, remaining_units)
                    )
                result = self.transcribe_chunk(
                    chunk=chunk,
                    capability=capability,
                    offering=offering,
                    response_format=response_format,
                    max_total_units=chunk_cap,
                    timeout_seconds=timeout_seconds,
                )
                chunk_results.append(result)
                if remaining_units is not None:
                    remaining_units -= result.actual_units
                    if remaining_units < 0:
                        raise RuntimeError(
                            "transcription provider exceeded max_total_units"
                        )
        return aggregate_transcriptions(
            results=chunk_results,
            source_audio_path=str(Path(audio_path)),
        )


def aggregate_transcriptions(
    results: List[ChunkTranscription],
    source_audio_path: Optional[str] = None,
) -> Dict[str, Any]:
    ordered = sorted(results, key=lambda result: result.chunk.index)
    segments = [
        item
        for result in ordered
        for item in _offset_items(result.segments, chunk=result.chunk)
    ]
    words = [
        item
        for result in ordered
        for item in _offset_items(result.words, chunk=result.chunk)
    ]
    _assert_global_monotonic(segments, key="segments")
    _assert_global_monotonic(words, key="words")
    return {
        "text": " ".join(result.text.strip() for result in ordered if result.text.strip()),
        "segments": segments,
        "words": words,
        "word_timestamps_available": bool(words),
        "chunks": [
            {
                "index": result.chunk.index,
                "start_seconds": result.chunk.start_seconds,
                "end_seconds": result.chunk.end_seconds,
                "duration_seconds": result.chunk.duration_seconds,
                "temporary": result.chunk.temporary,
                "audio_path": source_audio_path or str(result.chunk.path),
                "chunk_file_path": (
                    None if result.chunk.temporary else str(result.chunk.path)
                ),
                "text": result.text,
                "segments": _offset_items(result.segments, chunk=result.chunk),
                "words": _offset_items(result.words, chunk=result.chunk),
                "word_timestamps_available": bool(result.words),
                "actual_units": result.actual_units,
                "job_id": result.job_id,
                "work_id": result.work_id,
            }
            for result in ordered
        ],
        "actual_units": sum(result.actual_units for result in ordered),
        "job_ids": [result.job_id for result in ordered if result.job_id],
        "work_ids": [result.work_id for result in ordered if result.work_id],
        "raw_responses": [result.raw_responses for result in ordered],
    }
