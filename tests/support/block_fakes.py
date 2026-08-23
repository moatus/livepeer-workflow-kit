"""Shared fakes for split Roboflow Livepeer block unit tests."""

from __future__ import annotations


class FakeClient:
    def __init__(self, api_key, base_url):
        self.api_key = api_key
        self.base_url = base_url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def transcribe_audio_file(self, **kwargs):
        self.kwargs = kwargs
        return {
            "text": "hello world",
            "chunks": [{"index": 0}],
            "actual_units": 12,
            "job_ids": ["job-1"],
            "work_ids": ["work-1"],
            "raw_responses": [{"ok": True}],
        }


class FakeCapabilityAdapter:
    def call(self, _payload, **_kwargs):
        return {
            "status": "completed",
            "data": {
                "text": "hello world",
                "chunks": [{"index": 0}],
                "actual_units": 12,
                "job_ids": ["job-1"],
                "work_ids": ["work-1"],
                "raw_responses": [{"ok": True}],
            },
        }


class FakeDiarizedClient:
    def __init__(self, base_url):
        self.base_url = base_url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def diarized_transcribe_audio_file(self, **kwargs):
        self.kwargs = kwargs
        return {
            "text": "speaker_0: hello",
            "speaker_count": 1,
            "speakers": [{"id": "speaker_0", "talk_seconds": 1.0}],
            "segments": [{"speaker": "speaker_0", "start": 0.0, "end": 1.0, "text": "hello"}],
            "words": [{"speaker": "speaker_0", "start": 0.0, "end": 0.5, "word": "hello"}],
            "artifacts": {"json_path": "/tmp/job/audio.json"},
            "usage": {"work_units": 2},
            "actual_units": 2,
            "api_endpoint": "/v1/audio/transcriptions",
        }

    def create_live_session(self, **kwargs):
        self.create_kwargs = kwargs
        return {
            "event_type": "session.started",
            "session_id": kwargs.get("session_id") or "live_fake",
            "status": "active",
        }

    def ingest_live_audio_file(self, **kwargs):
        self.ingest_kwargs = kwargs
        return {
            "event_type": "audio.ingested",
            "session_id": kwargs["session_id"],
            "status": "active",
            "chunk": {
                "sequence_index": kwargs["sequence_index"],
                "start": 0.0,
                "end": 1.0,
                "duration_seconds": 1.0,
                "text": "hello live",
                "text_status": "available",
                "asr_model": "fake-live-asr",
            },
            "segments": [{"speaker": "speaker_0", "start": 0.0, "end": 1.0, "text": "hello live"}],
            "new_segments": [
                {"speaker": "speaker_0", "start": 0.0, "end": 1.0, "text": "hello live"}
            ],
        }

    def finish_live_session(self, **kwargs):
        self.finish_kwargs = kwargs
        return {
            "event_type": "session.finished",
            "session_id": kwargs["session_id"],
            "status": "closed",
            "final_audio_path": "/tmp/audio-diarized-transcription-runner/live_sessions/live_fake/session.wav",
            "segments": [{"speaker": "speaker_0", "start": 0.0, "end": 1.0, "text": ""}],
            "final_transcription": {
                "text": "speaker_0: hello",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 1.0}],
                "segments": [{"speaker": "speaker_0", "start": 0.0, "end": 1.0, "text": "hello"}],
                "words": [{"speaker": "speaker_0", "start": 0.0, "end": 0.5, "word": "hello"}],
            },
        }


class FakeLiveSegment:
    stream_id = "stream_123"
    index = 0
    audio_path = "/tmp/seg0.wav"

    def as_dict(self):
        return {
            "stream_id": self.stream_id,
            "index": self.index,
            "audio_path": self.audio_path,
            "audio_duration_seconds": 1.0,
        }


class FakeLiveSource:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.stream_id = "stream_123"
        self.closed = False

    def open(self):
        self.opened = True

    def segments(self):
        yield FakeLiveSegment()

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class FakeTrueStreamingSession:
    def __init__(self, session_id):
        self.session_id = session_id
        self.events = [
            {
                "event_type": "session.snapshot",
                "session_id": session_id,
                "status": "active",
                "models": {
                    "streaming_asr": "nvidia/nemotron-speech-streaming-en-0.6b",
                    "streaming_diarization": "nvidia/diar_streaming_sortformer_4spk-v2.1",
                },
            }
        ]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def send_audio_file(self, audio_path, source_segment=None):
        return [
            {
                "event_type": "speaker.update",
                "session_id": self.session_id,
                "start": 0.0,
                "end": 1.0,
                "speaker": "speaker_0",
                "is_provisional": True,
                "is_final": False,
                "source_segment": source_segment,
            },
            {
                "event_type": "transcript.segment",
                "session_id": self.session_id,
                "start": 0.0,
                "end": 1.0,
                "speaker": "speaker_0",
                "text": "hello true stream",
                "is_provisional": True,
                "is_final": False,
                "source_segment": source_segment,
            },
        ]

    def finish(self):
        return [
            {
                "event_type": "transcript.segment",
                "session_id": self.session_id,
                "start": 0.0,
                "end": 1.0,
                "speaker": "speaker_0",
                "text": "hello true stream",
                "is_provisional": False,
                "is_final": True,
            },
            {
                "event_type": "transcript.session.finished",
                "session_id": self.session_id,
                "status": "closed",
                "is_final": True,
            },
        ]


class FakeTrueStreamingClient:
    def __init__(self, base_url):
        self.base_url = base_url

    def connect_session(self, **kwargs):
        self.kwargs = kwargs
        return FakeTrueStreamingSession(kwargs["session_id"])


class FakeFlorenceAnalyzer:
    def __init__(self, *, model_id, api_key=None, api_url=""):
        self.model_id = model_id
        self.api_key = api_key
        self.api_url = api_url

    def analyze_image(self, image_path):
        if image_path.endswith("frame_000001.jpg"):
            return {
                "caption": "A presentation slide is visible",
                "detailed_caption": "A slide with a title and several bullet points.",
                "ocr_text": "Q3 roadmap\nHiring plan\nBudget update",
            }
        return {
            "caption": "The same presentation slide remains on screen",
            "detailed_caption": "The same slide remains visible with unchanged bullets and meeting chat on the side.",
            "ocr_text": "Q3 roadmap\nHiring plan\nBudget update\nChat\nTo everyone: looks good\nMute\nLeave",
        }
