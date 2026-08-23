"""Audio block family tests."""


from pathlib import Path

from livepeer_roboflow.schemas import DescriptorEnvelope, PCM16Descriptor
from roboflow_livepeer_blocks.block import (
    LivepeerAudioDiarizedTranscribeLocalV1,
    LivepeerAudioTranscribeV1,
    LivepeerFlorence2ScreenSlideAnalysisV1,
    LivepeerLocalAudioIngressLiveAudioSourceV1,
    LivepeerLocalAudioIngressTrueStreamingTranscriptionSessionV1,
    LivepeerPCM16AudioTransformV1,
    LivepeerRTMPMediaSourceV1,
    LivepeerScreenSlideCaptureV1,
    LivepeerTranscriptOutputV1,
    LivepeerTrueStreamingTranscriptionSessionV1,
    LivepeerVDONinjaDirectTrueStreamingSessionV1,
    LivepeerVDONinjaLiveDiarizedSessionV1,
    LivepeerVDONinjaLiveAudioSourceV1,
    LivepeerVDONinjaMediaSourceV1,
    LivepeerVDONinjaRollingAudioCaptureV1,
    LivepeerVDONinjaTrueStreamingSessionV1,
)
from roboflow_livepeer_blocks.livepeer_http_chunking_client import LivepeerRemoteHttpChunkingClient
from tests.support.block_fakes import (
    FakeCapabilityAdapter,
    FakeDiarizedClient,
    FakeFlorenceAnalyzer,
    FakeLiveSource,
    FakeTrueStreamingClient,
)


def test_block_returns_named_aggregate_fields():
    class Runtime:
        async def execute_capability(self, *_args, **_kwargs):
            return {
                "status": "completed",
                "data": {
                    "text": "hello world",
                    "chunks": [{"text": "hello world"}],
                },
                "usage": {},
                "events": [],
                "provider_metadata": {},
            }

    block = LivepeerAudioTranscribeV1(
        api_key="key",
        base_url="https://loc.cloudspe.com",
        livepeer_runtime=Runtime(),
    )

    result = block.run(audio_path="/tmp/audio.mp3")

    assert result["text"] == "hello world"
    assert result["chunks"] == [{"text": "hello world"}]
    assert result["result"]["status"] == "completed"


def test_local_diarized_block_returns_normalized_fields():
    block = LivepeerAudioDiarizedTranscribeLocalV1(
        runner_url="http://runner:8080",
        client_cls=FakeDiarizedClient,
    )

    result = block.run(audio_path="/tmp/audio.wav", num_speakers=1, max_speakers=4)

    assert result["text"] == "speaker_0: hello"
    assert result["speaker_count"] == 1
    assert result["actual_units"] == 2
    assert result["api_endpoint"] == "/v1/audio/transcriptions"
    assert result["segments"][0]["speaker"] == "speaker_0"
    assert result["result"]["artifacts"]["json_path"] == "/tmp/job/audio.json"


def test_pcm16_audio_transform_block_returns_descriptor():
    source_descriptor = {
        "kind": "live_audio_source",
        "source_type": "vdo_ninja",
        "source": "stream_123",
        "stream_id": "stream_123",
        "sample_format": "s16le",
        "sample_rate": 48000,
        "channels": 1,
    }
    block = LivepeerPCM16AudioTransformV1()

    result = block.run(
        source_descriptor=source_descriptor,
        sample_rate=16000,
        frame_duration_seconds=0.08,
        session_id="sess_pcm_contract",
    )

    descriptor = result["pcm_descriptor"]
    assert descriptor["kind"] == "pcm16_audio_stream"
    assert descriptor["source_descriptor"] == source_descriptor
    assert descriptor["input_sample_rate"] == 48000
    assert descriptor["sample_rate"] == 16000
    assert descriptor["channels"] == 1
    assert descriptor["resampler"] == "ffmpeg"
    assert PCM16Descriptor.model_validate(descriptor).session_id == "sess_pcm_contract"
    assert DescriptorEnvelope.model_validate(
        descriptor["descriptor_envelope"]
    ).descriptor_id == descriptor["descriptor_id"]


def test_local_audio_ingest_source_block_returns_descriptor():
    block = LivepeerLocalAudioIngressLiveAudioSourceV1(
        local_audio_ingest_url="http://local-audio-ingest:8765"
    )

    result = block.run(source="ws://127.0.0.1:8765/v1/ingest/audio/test-session")

    descriptor = result["source_descriptor"]
    assert descriptor["kind"] == "live_audio_source"
    assert descriptor["source_type"] == "localhost_ingest"
    assert descriptor["stream_id"] == "test-session"
    assert descriptor["publisher"] == "localhost_ingest_ws"
    assert descriptor["sample_format"] == "s16le"
    assert descriptor["sample_rate"] == 16000
    assert descriptor["channels"] == 1
    assert descriptor["consume_url"] == "ws://127.0.0.1:8765/v1/ingest/audio/test-session/consume"


def test_true_streaming_transcription_session_block_runs_pcm_descriptor(monkeypatch):
    class FakeComposableRunner:
        def run(self):
            return {
                "session_id": "stream_composable",
                "stream_id": "stream_123",
                "status": "closed",
                "source_mode": "vdo_ninja_fdsink_live_pcm",
                "source": "stream_123",
                "sent_audio_seconds": 30.0,
                "sent_frame_count": 375,
                "text": "hello composable stream",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 1.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events": [{"event_type": "source.connected"}],
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
                "publisher_log_path": "/tmp/raspberry.log",
                "ffmpeg_log_path": "/tmp/ffmpeg.log",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeComposableRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_vdo_direct_true_streaming_runner",
        fake_build_runner,
    )
    pcm_descriptor = {
        "kind": "pcm16_audio_stream",
        "source_descriptor": {
            "kind": "live_audio_source",
            "source_type": "vdo_ninja",
            "source": "stream_123",
            "stream_id": "stream_123",
            "password": "",
            "signaling_server": "wss://vdo-signaling-bridge:9443",
            "buffer_ms": 300,
        },
        "sample_rate": 16000,
        "frame_duration_seconds": 0.08,
    }
    block = LivepeerTrueStreamingTranscriptionSessionV1(runner_url="http://runner:8080")

    result = block.run(
        pcm_descriptor=pcm_descriptor,
        duration_seconds=30,
        session_id="stream_composable",
    )

    assert captured["runner_url"] == "http://runner:8080"
    assert captured["source"] == "stream_123"
    assert captured["signaling_server"] == "wss://vdo-signaling-bridge:9443"
    assert captured["duration_seconds"] == 30.0
    assert captured["sample_rate"] == 16000
    assert result["transcription_session"]["pcm_descriptor"] == pcm_descriptor
    assert result["source_mode"] == "vdo_ninja_fdsink_live_pcm"
    assert result["text"] == "hello composable stream"


def test_true_streaming_transcription_session_block_runs_rtmp_pcm_descriptor(monkeypatch):
    class FakeNetworkMediaRunner:
        def run(self):
            return {
                "session_id": "stream_rtmp",
                "stream_id": "obs-test",
                "status": "closed",
                "source_mode": "rtmp_ffmpeg_live_pcm",
                "source": "rtmp://livepeer-ingest:1935/live/obs-test",
                "sent_audio_seconds": 10.0,
                "sent_frame_count": 125,
                "text": "hello rtmp stream",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 1.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events": [{"event_type": "source.connected"}],
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
                "publisher_log_path": "",
                "ffmpeg_log_path": "/tmp/ffmpeg.log",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeNetworkMediaRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_network_media_true_streaming_runner",
        fake_build_runner,
    )
    pcm_descriptor = {
        "kind": "pcm16_audio_stream",
        "source_descriptor": {
            "kind": "live_audio_source",
            "source_type": "rtmp",
            "source": "rtmp://livepeer-ingest:1935/live/obs-test",
            "stream_id": "obs-test",
            "sample_rate": 48000,
            "channels": 2,
        },
        "sample_rate": 16000,
        "frame_duration_seconds": 0.08,
    }
    block = LivepeerTrueStreamingTranscriptionSessionV1(runner_url="http://runner:8080")

    result = block.run(
        pcm_descriptor=pcm_descriptor,
        duration_seconds=10,
        session_id="stream_rtmp",
    )

    assert captured["source_type"] == "rtmp"
    assert captured["source"] == "rtmp://livepeer-ingest:1935/live/obs-test"
    assert captured["input_sample_rate"] == 48000
    assert captured["input_channels"] == 2
    assert result["source_mode"] == "rtmp_ffmpeg_live_pcm"
    assert result["vdo_ingest_mode"] == ""
    assert result["text"] == "hello rtmp stream"


def test_true_streaming_transcription_session_block_can_use_segmented_vdo_ingest(
    monkeypatch,
):
    class FakeSegmentedRunner:
        def run(self):
            return {
                "session_id": "stream_segmented",
                "stream_id": "stream_123",
                "status": "closed",
                "captured_segments": [
                    {
                        "index": 0,
                        "stream_id": "stream_123",
                        "audio_duration_seconds": 12.0,
                        "requested_duration_seconds": 12.0,
                    },
                    {
                        "index": 1,
                        "stream_id": "stream_123",
                        "audio_duration_seconds": 12.0,
                        "requested_duration_seconds": 12.0,
                    },
                ],
                "audio_paths": ["/tmp/seg0.wav", "/tmp/seg1.wav"],
                "text": "hello segmented stream",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 24.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events": [{"event_type": "source.audio_chunk"}],
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeSegmentedRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_vdo_true_streaming_runner",
        fake_build_runner,
    )
    pcm_descriptor = {
        "kind": "pcm16_audio_stream",
        "source_descriptor": {
            "kind": "live_audio_source",
            "source_type": "vdo_ninja",
            "source": "stream_123",
            "stream_id": "stream_123",
            "password": "false",
            "signaling_server": "wss://vdo-signaling-bridge:9443",
            "buffer_ms": 300,
        },
        "sample_rate": 16000,
        "frame_duration_seconds": 0.08,
    }
    block = LivepeerTrueStreamingTranscriptionSessionV1(runner_url="http://runner:8080")

    result = block.run(
        pcm_descriptor=pcm_descriptor,
        duration_seconds=24,
        startup_timeout_seconds=45,
        session_id="stream_segmented",
        vdo_ingest_mode="segmented_wav",
        vdo_segment_duration_seconds=12,
        vdo_segment_startup_seconds=6,
    )

    assert captured["runner_url"] == "http://runner:8080"
    assert captured["source"] == "stream_123"
    assert captured["password"] == "false"
    assert captured["signaling_server"] == "wss://vdo-signaling-bridge:9443"
    assert captured["segment_count"] == 2
    assert captured["segment_duration_seconds"] == 12.0
    assert captured["startup_seconds"] == 6.0
    assert captured["audio_only"] is True
    assert captured["client_init_kwargs"]["initial_receive_timeout_seconds"] == 45.0
    assert result["transcription_session"]["pcm_descriptor"] == pcm_descriptor
    assert result["source_mode"] == "vdo_ninja_segmented_wav"
    assert result["sent_audio_seconds"] == 24.0
    assert result["sent_frame_count"] == 300
    assert result["text"] == "hello segmented stream"


def test_true_streaming_transcription_session_block_can_use_explicit_livepeer_remote_http_backend(
    monkeypatch,
):
    class FakeSegmentedRunner:
        def run(self):
            return {
                "session_id": "stream_segmented_http",
                "stream_id": "stream_123",
                "status": "closed",
                "captured_segments": [
                    {
                        "index": 0,
                        "stream_id": "stream_123",
                        "audio_duration_seconds": 12.0,
                        "requested_duration_seconds": 12.0,
                    }
                ],
                "audio_paths": ["/tmp/seg0.wav"],
                "text": "hello segmented http",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 12.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events": [{"event_type": "source.audio_chunk"}],
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeSegmentedRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_vdo_true_streaming_runner",
        fake_build_runner,
    )
    pcm_descriptor = {
        "kind": "pcm16_audio_stream",
        "source_descriptor": {
            "kind": "live_audio_source",
            "source_type": "vdo_ninja",
            "source": "wss://localhost:9443/?view=stream_123&bitrate=6000&codec=h264",
            "stream_id": "stream_123",
            "password": "false",
            "signaling_server": "wss://localhost:9443",
            "buffer_ms": 300,
        },
        "sample_rate": 16000,
        "frame_duration_seconds": 0.08,
    }
    block = LivepeerTrueStreamingTranscriptionSessionV1(
        runner_url="http://runner:8080",
        api_key="test-key",
        base_url="https://loc.cloudspe.com",
    )

    result = block.run(
        pcm_descriptor=pcm_descriptor,
        duration_seconds=12,
        session_id="stream_segmented_http",
        transcription_backend="livepeer_remote_http",
        vdo_ingest_mode="segmented_wav",
        vdo_segment_duration_seconds=12,
        vdo_segment_startup_seconds=6,
    )

    assert captured["runner_url"] == "https://loc.cloudspe.com"
    assert captured["client_cls"] is LivepeerRemoteHttpChunkingClient
    assert captured["client_init_kwargs"] == {
        "api_key": "test-key",
        "capability": "openai:audio-transcriptions",
        "offering": "nemo-meeting",
        "chunk_size_seconds": 12.08,
    }
    assert captured["source"] == "wss://localhost:9443/?view=stream_123&bitrate=6000&codec=h264"
    assert result["source"] == "wss://localhost:9443/?view=stream_123&bitrate=6000&codec=h264"
    assert result["source_mode"] == "vdo_ninja_segmented_wav"
    assert result["text"] == "hello segmented http"


def test_true_streaming_transcription_session_block_selects_http_only_remote_backend(
    monkeypatch,
):
    class FakeSegmentedRunner:
        def run(self):
            return {
                "session_id": "stream_http",
                "stream_id": "stream_123",
                "status": "closed",
                "captured_segments": [
                    {
                        "index": 0,
                        "stream_id": "stream_123",
                        "audio_duration_seconds": 30.0,
                        "requested_duration_seconds": 30.0,
                    },
                ],
                "audio_paths": ["/tmp/seg0.wav"],
                "text": "hello http",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 30.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events": [{"event_type": "source.audio_chunk"}],
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeSegmentedRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_vdo_true_streaming_runner",
        fake_build_runner,
    )
    pcm_descriptor = {
        "kind": "pcm16_audio_stream",
        "source_descriptor": {
            "kind": "live_audio_source",
            "source_type": "vdo_ninja",
            "source": "https://vdo.ninja/?view=stream_123",
            "stream_id": "stream_123",
            "password": "false",
            "signaling_server": "wss://vdo-signaling-bridge:9443",
            "buffer_ms": 300,
        },
        "sample_rate": 16000,
        "frame_duration_seconds": 0.08,
    }
    block = LivepeerTrueStreamingTranscriptionSessionV1(
        runner_url="http://runner:8080",
        api_key="test-key",
        base_url="https://loc.cloudspe.com",
    )

    result = block.run(
        pcm_descriptor=pcm_descriptor,
        duration_seconds=30,
        startup_timeout_seconds=45,
        session_id="stream_http",
        transcription_backend="livepeer_remote_http",
        vdo_ingest_mode="segmented_wav",
        vdo_segment_duration_seconds=30,
        livepeer_offering="nemo-meeting-stream",
    )

    assert captured["runner_url"] == "https://loc.cloudspe.com"
    assert captured["source"] == "https://vdo.ninja/?view=stream_123"
    assert captured["client_cls"] is LivepeerRemoteHttpChunkingClient
    assert captured["client_init_kwargs"] == {
        "api_key": "test-key",
        "capability": "openai:audio-transcriptions",
        "offering": "nemo-meeting",
        "chunk_size_seconds": 16.08,
    }
    assert result["vdo_ingest_mode"] == "segmented_wav"
    assert result["text"] == "hello http"


def test_local_audio_ingest_true_streaming_transcription_session_block_runs_pcm_descriptor(
    monkeypatch,
):
    class FakeLocalComposableRunner:
        def run(self):
            return {
                "session_id": "stream_local",
                "stream_id": "test-session",
                "status": "closed",
                "source_mode": "localhost_ingest_pcm",
                "source": "ws://127.0.0.1:8765/v1/ingest/audio/test-session",
                "sent_audio_seconds": 18.0,
                "sent_frame_count": 225,
                "text": "hello localhost stream",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 1.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events": [{"event_type": "source.connected"}],
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
                "publisher_log_path": "",
                "ffmpeg_log_path": "",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeLocalComposableRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_local_audio_ingest_true_streaming_runner",
        fake_build_runner,
    )
    pcm_descriptor = {
        "kind": "pcm16_audio_stream",
        "source_descriptor": {
            "kind": "live_audio_source",
            "source_type": "localhost_ingest",
            "source": "ws://127.0.0.1:8765/v1/ingest/audio/test-session",
            "stream_id": "test-session",
            "status_url": "http://127.0.0.1:8765/v1/ingest/audio/test-session",
            "consume_url": "ws://127.0.0.1:8765/v1/ingest/audio/test-session/consume",
        },
        "sample_rate": 16000,
        "frame_duration_seconds": 0.08,
    }
    block = LivepeerLocalAudioIngressTrueStreamingTranscriptionSessionV1(
        runner_url="http://runner:8080",
        local_audio_ingest_url="http://local-audio-ingest:8765",
    )

    result = block.run(
        pcm_descriptor=pcm_descriptor,
        duration_seconds=18,
        session_id="stream_local",
    )

    assert captured["runner_url"] == "http://runner:8080"
    assert captured["local_audio_ingest_url"] == "http://local-audio-ingest:8765"
    assert captured["source"] == "ws://127.0.0.1:8765/v1/ingest/audio/test-session"
    assert captured["duration_seconds"] == 18.0
    assert result["source_mode"] == "localhost_ingest_pcm"
    assert result["text"] == "hello localhost stream"
