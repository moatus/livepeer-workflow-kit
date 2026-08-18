"""Runtime-owned PCM tap reader and streaming transcription path."""

from __future__ import annotations

import json
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from ..session_runtime.timebase import SharedAVTimebase
from .models import AudioTap
from .registry import ResolvedSource


class RuntimeAudioTranscriptionRunner:
    """Consume a resolved PCM tap and emit normalized transcript artifacts."""

    def __init__(
        self,
        *,
        client_factory: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self._client_factory = client_factory
        self._cancelled = threading.Event()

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
        if provider != "endpoint":
            raise RuntimeError(f"unsupported runtime PCM provider {provider!r}")
        livepeer_api_key = str(
            runtime_parameters.get("livepeer_api_key")
            or os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
            or ""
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
            endpoint_base_url = str(
                runtime_parameters.get("livepeer_base_url")
                or os.getenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL")
                or ""
            )
            client = self._client_factory(endpoint_base_url)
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

    def cancel(self, reason: str = "") -> None:
        del reason
        self._cancelled.set()


__all__ = ["RuntimeAudioTranscriptionRunner"]
