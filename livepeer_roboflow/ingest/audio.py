"""Runtime-owned PCM tap reader and streaming transcription path."""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import re
import threading
import time
import traceback
import wave
from pathlib import Path
from typing import Any, Callable, Optional

from ..session_runtime.timebase import SharedAVTimebase
from .models import AudioTap
from .registry import ResolvedSource


FINITE_RUNNER_AUDIO_MODE = "bounded_http_at_eof"
_SYNTHETIC_IDENTITY = re.compile(r"(?:fake|mock|placeholder|synthetic)", re.IGNORECASE)
_LOREM_IPSUM = re.compile(r"\blorem[\s_.:/-]+ipsum\b", re.IGNORECASE)
_SUCCESS_TRANSCRIPTION_STATUSES = frozenset({"completed", "success"})
_BOUNDED_REQUEST_TIMEOUT_SECONDS = 1800.0
_BOUNDED_PROCESS_NAME = "livepeer-bounded-audio-http"


def _is_placeholder_transcript(value: str) -> bool:
    """Reject any standalone or compact synthetic marker, by design."""

    return bool(
        _SYNTHETIC_IDENTITY.search(value)
        or _LOREM_IPSUM.search(value)
    )


def _bounded_transcription_process_main(
    connection: Any,
    runner_url: str,
    request: dict[str, Any],
) -> None:
    """Run the synchronous bounded HTTP client in a killable child process."""

    client: Any = None
    try:
        from roboflow_livepeer_blocks.nemo_client import (
            NemoDiarizedTranscriptionClient,
        )

        client = NemoDiarizedTranscriptionClient(base_url=runner_url)
        result = client.openai_transcribe_audio_file(**request)
        connection.send(("result", result))
    except BaseException as exc:  # noqa: BLE001 - serialize child failure
        connection.send(
            (
                "error",
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                },
            )
        )
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
        connection.close()


def _bounded_factory_process_main(
    connection: Any,
    factory: Callable[[str], Any],
    runner_url: str,
    request: dict[str, Any],
) -> None:
    """Run an injected synchronous client behind the same process boundary."""

    client: Any = None
    try:
        client = factory(runner_url)
        result = client.openai_transcribe_audio_file(**request)
        connection.send(("result", result))
    except BaseException as exc:  # noqa: BLE001 - serialize child failure
        connection.send(
            (
                "error",
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                },
            )
        )
    finally:
        close = getattr(client, "close", None)
        if callable(close):
            close()
        connection.close()


class RuntimeAudioTranscriptionRunner:
    """Consume a resolved PCM tap and emit normalized transcript artifacts."""

    def __init__(
        self,
        *,
        client_factory: Optional[Callable[[str], Any]] = None,
        bounded_client_factory: Optional[Callable[[str], Any]] = None,
        bounded_process_target: Optional[Callable[..., None]] = None,
        bounded_shutdown_grace_seconds: float = 1.0,
    ) -> None:
        self._client_factory = client_factory
        self._bounded_client_factory = bounded_client_factory
        self._bounded_process_target = (
            bounded_process_target or _bounded_transcription_process_main
        )
        self._bounded_shutdown_grace_seconds = max(
            0.0, float(bounded_shutdown_grace_seconds)
        )
        self._cancelled = threading.Event()
        self._bounded_process_stop_lock = threading.Lock()

    @staticmethod
    def _default_client(url: str) -> Any:
        from roboflow_livepeer_blocks.true_streaming import NemoTrueStreamingWebSocketClient

        return NemoTrueStreamingWebSocketClient(base_url=url)

    @staticmethod
    def _loc_client(runtime_parameters: dict[str, Any], api_key: str) -> Any:
        from roboflow_livepeer_blocks.config import (
            DEFAULT_OPEN_CLEARINGHOUSE_URL,
            DEFAULT_TRUE_STREAMING_CAPABILITY,
            DEFAULT_TRUE_STREAMING_OFFERING,
        )
        from roboflow_livepeer_blocks.livepeer_http_chunking_client import (
            LivepeerRemoteFallbackTransportClient,
        )

        duration = max(
            1,
            int(math.ceil(float(runtime_parameters.get("duration_seconds") or 1))),
        )
        max_units = int(
            runtime_parameters.get("audio_max_total_units")
            or runtime_parameters.get("livepeer_max_total_units")
            or duration + 4
        )
        return LivepeerRemoteFallbackTransportClient(
            api_key=api_key,
            base_url=str(
                runtime_parameters.get("livepeer_base_url")
                or os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL")
                or DEFAULT_OPEN_CLEARINGHOUSE_URL
            ),
            capability=str(
                runtime_parameters.get("audio_livepeer_capability")
                or DEFAULT_TRUE_STREAMING_CAPABILITY
            ),
            realtime_offering=str(
                runtime_parameters.get("audio_livepeer_offering")
                or DEFAULT_TRUE_STREAMING_OFFERING
            ),
            estimated_runway_units=duration,
            max_total_units=max_units,
            chunk_size_seconds=min(10.0, float(duration)),
        )

    def __call__(
        self,
        resolved_source: ResolvedSource,
        *,
        runtime_parameters: dict[str, Any],
        shared_timebase: SharedAVTimebase,
    ) -> dict[str, Any]:
        tap = resolved_source.plan.audio_tap
        if tap is None:
            return {}
        if tap.transport != "pipe":
            raise RuntimeError(
                f"runtime audio path requires a readable PCM pipe, got {tap.transport!r}"
            )
        provider = str(runtime_parameters.get("provider") or "endpoint")
        if provider == "gateway_sdk":
            raise RuntimeError(
                "runtime PCM gateway_sdk streaming requires provisioned signer "
                "credentials and a credentialed reserved-session transport; endpoint "
                "fallback is forbidden"
            )
        if provider not in {"endpoint", "runner"}:
            raise RuntimeError(f"unsupported runtime PCM provider {provider!r}")
        runner_url = str(runtime_parameters.get("audio_runner_url") or "")
        audio_mode = str(runtime_parameters.get("audio_transcription_mode") or "").strip()
        livepeer_api_key = (
            ""
            if provider == "runner"
            else str(
                runtime_parameters.get("livepeer_api_key")
                or os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
                or ""
            )
        )
        if provider == "runner":
            if audio_mode != FINITE_RUNNER_AUDIO_MODE:
                raise RuntimeError(
                    "runner PCM transcription requires explicit "
                    f"audio_transcription_mode={FINITE_RUNNER_AUDIO_MODE!r}"
                )
            if not bool(resolved_source.plan.metadata.get("finite_source", False)):
                raise RuntimeError(
                    "runner bounded EOF transcription requires a finite source; "
                    "live sources require a real streaming production provider"
                )
            if not runner_url:
                raise RuntimeError(
                    "audio_runner_url is required for bounded runner transcription"
                )
            return self._run_finite_runner(
                resolved_source,
                tap=tap,
                runner_url=runner_url,
                runtime_parameters=runtime_parameters,
                shared_timebase=shared_timebase,
            )
        if not livepeer_api_key:
            raise RuntimeError(
                "endpoint PCM transcription requires "
                "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY; direct runner WebSocket "
                "fallback is forbidden"
            )

        reader = resolved_source.open_audio_tap()
        session_id = str(runtime_parameters["session_id"])
        output_dir = Path(runtime_parameters["output_dir"]) / "runtime-audio"
        output_dir.mkdir(parents=True, exist_ok=True)
        events_path = output_dir / "transcript-events.jsonl"
        text_path = output_dir / "transcript.txt"
        result_path = output_dir / "transcript-result.json"
        if self._client_factory is not None:
            client = self._client_factory(runner_url)
            transport_kind = "injected"
        else:
            client = self._loc_client(runtime_parameters, livepeer_api_key)
            transport_kind = "loc_ws_realtime"
        frame_duration = float(runtime_parameters.get("audio_frame_duration_seconds") or 0.08)
        bytes_per_sample = 2
        frame_bytes = max(
            bytes_per_sample * tap.channels,
            int(tap.sample_rate * frame_duration) * bytes_per_sample * tap.channels,
        )
        events: list[dict[str, Any]] = []
        samples_sent = 0
        session_context = client.connect_session(
            session_id=session_id,
            language=str(runtime_parameters.get("language") or "en"),
            preset=str(runtime_parameters.get("preset") or "meeting"),
            max_speakers=int(runtime_parameters.get("max_speakers") or 4),
            sample_rate=tap.sample_rate,
            frame_duration_seconds=frame_duration,
        )
        with session_context as transport:
            while True:
                if self._cancelled.is_set():
                    raise RuntimeError("bounded runner transcription was cancelled")
                frame = reader.read(frame_bytes)
                if not frame:
                    break
                sample_count = len(frame) // (bytes_per_sample * tap.channels)
                sample_clock_start = samples_sent / tap.sample_rate
                pts_lookup = getattr(reader, "pts_for_sample", None)
                start_seconds = (
                    pts_lookup(samples_sent) if callable(pts_lookup) else None
                )
                if start_seconds is None:
                    start_seconds = sample_clock_start
                samples_sent += sample_count
                end_seconds = (
                    pts_lookup(samples_sent) if callable(pts_lookup) else None
                )
                if end_seconds is None:
                    end_seconds = start_seconds + (sample_count / tap.sample_rate)
                shared_timebase.observe("audio", end_seconds)
                emitted = transport.send_audio_frame(
                    frame,
                    source_event={
                        "media_start_seconds": start_seconds,
                        "media_end_seconds": end_seconds,
                        "sample_clock_start_seconds": sample_clock_start,
                        "timebase": shared_timebase.snapshot(),
                    },
                )
                events.extend(
                    {**dict(event), "session_id": session_id} for event in emitted
                )
            events.extend(
                {**dict(event), "session_id": session_id}
                for event in transport.finish()
            )
        # Some transports retain all received events rather than returning every
        # event from finish; merge deterministically without duplicating identities.
        for event in getattr(session_context, "events", []):
            owned_event = {**dict(event), "session_id": session_id}
            if owned_event not in events:
                events.append(owned_event)
        text = " ".join(
            str(event.get("text") or "").strip()
            for event in events
            if event.get("event_type") == "transcript.segment"
            and str(event.get("text") or "").strip()
        ).strip()
        opened = [
            event
            for event in events
            if event.get("event_type") == "payment.session.opened"
        ]
        closed = [
            event
            for event in events
            if event.get("event_type") == "payment.session.closed"
        ]
        usage_events = [
            *closed,
            *(
                event
                for event in events
                if event.get("event_type") == "payment.job.completed"
            ),
        ]
        actual_units = sum(
            (
                int(event.get("actual_units") or 0)
                for event in usage_events
            ),
        )
        fallback_used = any(
            event.get("event_type") == "transcript.transport.fallback"
            for event in events
        )
        observed_transport = (
            "loc_http_chunking_fallback"
            if fallback_used and transport_kind == "loc_ws_realtime"
            else transport_kind
        )
        with events_path.open("w", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event, sort_keys=True) + "\n")
        text_path.write_text(text + ("\n" if text else ""), encoding="utf-8")
        result = {
            "session_id": session_id,
            "status": "closed",
            "text": text,
            "events": events,
            "transcript_events": events,
            "sent_audio_seconds": samples_sent / tap.sample_rate,
            "sent_frame_count": (
                (samples_sent + int(tap.sample_rate * frame_duration) - 1)
                // int(tap.sample_rate * frame_duration)
            ),
            "provider": provider,
            "provider_metadata": {
                "transport": observed_transport,
                "fallback_used": fallback_used,
            },
            "usage": {
                "actual_units": actual_units,
                "usage_metadata_present": bool(actual_units),
                "payment_metadata_present": bool(
                    opened
                    and (
                        closed
                        or any(
                            event.get("event_type") == "payment.job.completed"
                            for event in events
                        )
                    )
                ),
                "budget": {
                    "max_total_units": runtime_parameters.get(
                        "audio_max_total_units",
                        runtime_parameters.get("livepeer_max_total_units"),
                    )
                },
            },
            "transcript_events_jsonl_path": str(events_path),
            "events_jsonl_path": str(events_path),
            "transcript_text_path": str(text_path),
            "transcript_result_json_path": str(result_path),
            "result_json_path": str(result_path),
            "timebase": shared_timebase.snapshot(),
        }
        result_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result

    def _run_finite_runner(
        self,
        resolved_source: ResolvedSource,
        *,
        tap: AudioTap,
        runner_url: str,
        runtime_parameters: dict[str, Any],
        shared_timebase: SharedAVTimebase,
    ) -> dict[str, Any]:
        """Materialize one existing PCM tap, then call the bounded runner once at EOF."""

        reader = resolved_source.open_audio_tap()
        session_id = str(runtime_parameters["session_id"])
        output_dir = Path(runtime_parameters["output_dir"]) / "runtime-audio"
        output_dir.mkdir(parents=True, exist_ok=True)
        audio_path = output_dir / "finite-source-pcm.wav"
        events_path = output_dir / "transcript-events.jsonl"
        text_path = output_dir / "transcript.txt"
        result_path = output_dir / "transcript-result.json"
        frame_duration = float(runtime_parameters.get("audio_frame_duration_seconds") or 0.08)
        bytes_per_sample = 2
        frame_bytes = max(
            bytes_per_sample * tap.channels,
            int(tap.sample_rate * frame_duration) * bytes_per_sample * tap.channels,
        )
        samples_written = 0
        with wave.open(str(audio_path), "wb") as output:
            output.setnchannels(tap.channels)
            output.setsampwidth(bytes_per_sample)
            output.setframerate(tap.sample_rate)
            while True:
                frame = reader.read(frame_bytes)
                if not frame:
                    break
                if len(frame) % (bytes_per_sample * tap.channels):
                    raise RuntimeError("runtime PCM tap ended with a partial audio sample")
                sample_count = len(frame) // (bytes_per_sample * tap.channels)
                pts_lookup = getattr(reader, "pts_for_sample", None)
                end_seconds = (
                    pts_lookup(samples_written + sample_count)
                    if callable(pts_lookup)
                    else None
                )
                if end_seconds is None:
                    end_seconds = (
                        tap.start_media_seconds
                        + (samples_written + sample_count) / tap.sample_rate
                    )
                samples_written += sample_count
                output.writeframesraw(frame)
                shared_timebase.observe("audio", end_seconds)
        if samples_written <= 0:
            raise RuntimeError("finite source produced no PCM audio for transcription")
        if self._cancelled.is_set():
            raise RuntimeError("bounded runner transcription was cancelled before HTTP execution")

        request = {
            "audio_path": str(audio_path),
            "language": str(runtime_parameters.get("language") or "en"),
            "preset": str(runtime_parameters.get("preset") or "meeting"),
            "max_speakers": int(runtime_parameters.get("max_speakers") or 4),
            "response_format": "verbose_json",
            "include_words": True,
            "include_artifacts": False,
        }
        bounded = self._bounded_transcribe(
            runner_url,
            request=request,
            timeout_seconds=float(
                runtime_parameters.get("audio_bounded_request_timeout_seconds")
                or _BOUNDED_REQUEST_TIMEOUT_SECONDS
            ),
        )
        duration_seconds = samples_written / tap.sample_rate
        asr_model, segments, words = _validated_bounded_transcription(
            bounded,
            duration_seconds=duration_seconds,
        )
        models = dict(bounded["models"])
        models["asr"] = asr_model
        events = _bounded_transcript_events(
            session_id=session_id,
            segments=segments,
            asr_model=asr_model,
            media_offset_seconds=float(tap.start_media_seconds),
        )
        text = str(bounded.get("text") or "").strip()
        actual_units = int(bounded.get("actual_units") or 0)
        execution = {
            "provider": "runner",
            "execution_mode": "self_hosted",
            "payment_handling": "none",
            "testing_tier": "T1",
            "t2_eligible": False,
            "recorded": False,
            "transport": FINITE_RUNNER_AUDIO_MODE,
            "api_endpoint": "/v1/audio/transcriptions",
            "finite_source": True,
            "source_materialization_count": 1,
        }
        with events_path.open("w", encoding="utf-8") as handle:
            for event in events:
                handle.write(json.dumps(event, sort_keys=True) + "\n")
        text_path.write_text(text + "\n", encoding="utf-8")
        result = {
            "session_id": session_id,
            "status": "closed",
            "text": text,
            "events": events,
            "transcript_events": events,
            "sent_audio_seconds": duration_seconds,
            "sent_frame_count": (
                (samples_written + int(tap.sample_rate * frame_duration) - 1)
                // int(tap.sample_rate * frame_duration)
            ),
            **execution,
            "provider_metadata": execution,
            "usage": {
                "actual_units": actual_units,
                "usage_metadata_present": True,
                "payment_metadata_present": False,
                "cost_usd": 0.0,
                "job_ids": [],
                "work_ids": [],
                "budget": {
                    "max_total_units": runtime_parameters.get(
                        "audio_max_total_units",
                        runtime_parameters.get("livepeer_max_total_units"),
                    )
                },
            },
            "models": models,
            "words": words,
            "audio_materialization_path": str(audio_path),
            "transcript_events_jsonl_path": str(events_path),
            "events_jsonl_path": str(events_path),
            "transcript_text_path": str(text_path),
            "transcript_result_json_path": str(result_path),
            "result_json_path": str(result_path),
            "timebase": shared_timebase.snapshot(),
        }
        result_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result

    def _bounded_transcribe(
        self,
        runner_url: str,
        *,
        request: dict[str, Any],
        timeout_seconds: float,
    ) -> Any:
        """Execute one bounded request with a process-backed cancellation boundary."""

        if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
            raise RuntimeError("bounded runner request timeout must be positive and finite")
        if self._bounded_client_factory is not None:
            if "fork" not in multiprocessing.get_all_start_methods():
                raise RuntimeError(
                    "injected bounded clients require a fork-capable test platform"
                )
            context = multiprocessing.get_context("fork")
            target: Callable[..., None] = _bounded_factory_process_main
            process_args = (
                self._bounded_client_factory,
                runner_url,
                request,
            )
        else:
            context = multiprocessing.get_context("spawn")
            target = self._bounded_process_target
            process_args = (runner_url, request)
        receiving, sending = context.Pipe(duplex=False)
        process = context.Process(
            target=target,
            args=(sending, *process_args),
            name=_BOUNDED_PROCESS_NAME,
        )
        process.start()
        sending.close()
        deadline = time.monotonic() + timeout_seconds
        message: Any = None
        try:
            while process.is_alive():
                if receiving.poll(0.05):
                    try:
                        message = receiving.recv()
                    except EOFError:
                        message = None
                    break
                if self._cancelled.is_set():
                    self._stop_bounded_process(process)
                    raise RuntimeError("bounded runner transcription was cancelled")
                if time.monotonic() >= deadline:
                    self._stop_bounded_process(process)
                    raise RuntimeError("bounded runner transcription request timed out")
            process.join(timeout=self._bounded_shutdown_grace_seconds)
            if message is None and receiving.poll():
                try:
                    message = receiving.recv()
                except EOFError:
                    message = None
        finally:
            receiving.close()
            if process.is_alive():
                self._stop_bounded_process(process)
        if message is None:
            if self._cancelled.is_set():
                raise RuntimeError("bounded runner transcription was cancelled")
            raise RuntimeError(
                "bounded runner transcription process exited without a result "
                f"(exitcode={process.exitcode})"
            )
        kind, payload = message
        if kind == "result":
            return payload
        raise RuntimeError(
            f"bounded runner transcription failed: {payload.get('type')}: "
            f"{payload.get('message')}"
        )

    def _stop_bounded_process(self, process: Any) -> None:
        """Terminate then kill the bounded worker within a finite shutdown budget."""

        with self._bounded_process_stop_lock:
            if not process.is_alive():
                process.join(timeout=0)
                return
            process.terminate()
            process.join(timeout=self._bounded_shutdown_grace_seconds)
            if process.is_alive():
                process.kill()
                process.join(timeout=self._bounded_shutdown_grace_seconds)
            if process.is_alive():
                raise RuntimeError(
                    "bounded runner transcription process did not stop after kill"
                )

    def cancel(self, reason: str = "") -> None:
        del reason
        self._cancelled.set()


def _validated_bounded_transcription(
    result: Any,
    *,
    duration_seconds: float,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(result, dict):
        raise RuntimeError("bounded runner transcription returned a non-object result")
    if (
        str(result.get("status") or "").strip().lower()
        not in _SUCCESS_TRANSCRIPTION_STATUSES
    ):
        raise RuntimeError("bounded runner transcription did not report success")
    if result.get("api_endpoint") != "/v1/audio/transcriptions":
        raise RuntimeError("bounded runner transcription did not use the canonical endpoint")
    if int(result.get("actual_units") or 0) <= 0:
        raise RuntimeError("bounded runner transcription returned no real work units")
    text = str(result.get("text") or "").strip()
    if not text:
        raise RuntimeError("bounded runner transcription returned empty text")
    text_candidates = [text]
    for segment in result.get("segments") or []:
        if isinstance(segment, dict):
            text_candidates.append(str(segment.get("text") or "").strip())
    if any(_is_placeholder_transcript(candidate) for candidate in text_candidates):
        raise RuntimeError("bounded runner returned placeholder transcript text")
    identities = [str(result.get("mode") or "")]
    models = result.get("models")
    if not isinstance(models, dict):
        raise RuntimeError("bounded runner transcription omitted ASR model identity")
    asr_identity = models.get("asr")
    if not isinstance(asr_identity, str) or not asr_identity.strip():
        raise RuntimeError("bounded runner transcription omitted ASR model identity")
    asr_model = asr_identity.strip()
    identities.extend(str(value) for value in models.values())
    if any(_SYNTHETIC_IDENTITY.search(identity.lower()) for identity in identities):
        raise RuntimeError("bounded runner returned a fake/mock model identity")
    source_segments = result.get("segments")
    if not isinstance(source_segments, list) or not source_segments:
        raise RuntimeError(
            "bounded runner transcription returned no explicit timed segments"
        )
    segments: list[dict[str, Any]] = []
    for index, segment in enumerate(source_segments):
        if not isinstance(segment, dict):
            raise RuntimeError(f"bounded transcript segment {index} is not an object")
        segment_text = str(segment.get("text") or "").strip()
        if not segment_text:
            raise RuntimeError(f"bounded transcript segment {index} has empty text")
        timing: dict[str, float] = {}
        for field in ("start", "end"):
            if field not in segment:
                raise RuntimeError(
                    f"bounded transcript segment {index} omitted explicit {field}"
                )
            value = segment[field]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise RuntimeError(
                    f"bounded transcript segment {index} has nonnumeric {field}"
                )
            number = float(value)
            if not math.isfinite(number):
                raise RuntimeError(
                    f"bounded transcript segment {index} has non-finite {field}"
                )
            timing[field] = number
        start = timing["start"]
        end = timing["end"]
        if start < 0 or end < start or end > duration_seconds + 1e-3:
            raise RuntimeError(f"bounded transcript segment {index} is outside the audio")
        normalized = dict(segment)
        normalized["start"] = start
        normalized["end"] = end
        normalized["text"] = segment_text
        segments.append(normalized)
    source_words = result.get("words")
    if not isinstance(source_words, list) or not source_words:
        raise RuntimeError(
            "bounded runner transcription returned no explicit timed words"
        )
    words: list[dict[str, Any]] = []
    for index, word in enumerate(source_words):
        if not isinstance(word, dict):
            raise RuntimeError(f"bounded transcript word {index} is not an object")
        word_text = str(word.get("word") or word.get("text") or "").strip()
        if not word_text:
            raise RuntimeError(f"bounded transcript word {index} has empty text")
        timing: dict[str, float] = {}
        for field in ("start", "end"):
            if field not in word:
                raise RuntimeError(
                    f"bounded transcript word {index} omitted explicit {field}"
                )
            value = word[field]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise RuntimeError(
                    f"bounded transcript word {index} has nonnumeric {field}"
                )
            number = float(value)
            if not math.isfinite(number):
                raise RuntimeError(
                    f"bounded transcript word {index} has non-finite {field}"
                )
            timing[field] = number
        start = timing["start"]
        end = timing["end"]
        if start < 0 or end < start or end > duration_seconds + 1e-3:
            raise RuntimeError(f"bounded transcript word {index} is outside the audio")
        normalized = dict(word)
        normalized["start"] = start
        normalized["end"] = end
        normalized["word"] = word_text
        words.append(normalized)
    return asr_model, segments, words


def _bounded_transcript_events(
    *,
    session_id: str,
    segments: list[dict[str, Any]],
    asr_model: str,
    media_offset_seconds: float,
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        normalized.append(
            {
                "event_type": "transcript.segment",
                "session_id": session_id,
                "event_id": f"{session_id}:bounded:{index:06d}",
                "status": "closed",
                "start": segment["start"],
                "end": segment["end"],
                "media_start_seconds": media_offset_seconds + segment["start"],
                "media_end_seconds": media_offset_seconds + segment["end"],
                "speaker": segment.get("speaker"),
                "text": segment["text"],
                "is_provisional": False,
                "is_final": True,
                "authority": "nemo_bounded_asr",
                "text_status": "available",
                "asr_model": asr_model,
                "dedupe_key": (
                    f"{session_id}:bounded:{segment['start']}:{segment['end']}:"
                    f"{segment.get('speaker')}"
                ),
                "payload": {
                    "text": segment["text"],
                    "speaker": segment.get("speaker"),
                    "asr_model": asr_model,
                },
                "transport": FINITE_RUNNER_AUDIO_MODE,
                "recorded": False,
                "testing_tier": "T1",
                "t2_eligible": False,
            }
        )
    return normalized


__all__ = ["FINITE_RUNNER_AUDIO_MODE", "RuntimeAudioTranscriptionRunner"]
