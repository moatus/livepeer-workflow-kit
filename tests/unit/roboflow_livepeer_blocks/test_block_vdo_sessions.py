"""VDO.Ninja session and media-source block tests."""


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


def _fake_vdo_stream_resolver(**kwargs):
    return {
        "source": kwargs["source"],
        "stream_id": "stream_123",
        "signaling_server": kwargs["signaling_server"],
        "password": kwargs.get("password", ""),
    }


def test_vdo_rolling_audio_capture_block_returns_segment_fields(monkeypatch):
    def fake_capture_rolling_audio_segments(**kwargs):
        assert kwargs["source"] == "stream_123"
        assert kwargs["segment_count"] == 2
        return {
            "stream_id": "stream_123",
            "segments": [
                {"index": 0, "audio_path": "/tmp/seg0.wav"},
                {"index": 1, "audio_path": "/tmp/seg1.wav"},
            ],
            "audio_paths": ["/tmp/seg0.wav", "/tmp/seg1.wav"],
            "first_audio_path": "/tmp/seg0.wav",
            "latest_audio_path": "/tmp/seg1.wav",
            "segment_count": 2,
            "output_dir": "/tmp",
        }

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.capture_rolling_audio_segments",
        fake_capture_rolling_audio_segments,
    )

    block = LivepeerVDONinjaRollingAudioCaptureV1()
    result = block.run(source="stream_123", segment_count=2)

    assert result["stream_id"] == "stream_123"
    assert result["latest_audio_path"] == "/tmp/seg1.wav"
    assert result["audio_paths"] == ["/tmp/seg0.wav", "/tmp/seg1.wav"]
    assert result["result"]["segment_count"] == 2


def test_vdo_live_diarized_session_block_persists_events_and_transcript(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.LivepeerVDONinjaAudioSegmentSource",
        FakeLiveSource,
    )
    block = LivepeerVDONinjaLiveDiarizedSessionV1(
        runner_url="http://runner:8080",
        client_cls=FakeDiarizedClient,
    )

    result = block.run(
        source="stream_123",
        segment_count=1,
        output_dir=str(tmp_path),
        session_id="live_fake",
    )

    assert result["session_id"] == "live_fake"
    assert result["status"] == "closed"
    assert result["text"] == "speaker_0: hello"
    assert result["audio_paths"] == ["/tmp/seg0.wav"]
    assert result["live_segments"][0]["speaker"] == "speaker_0"
    assert result["result"]["event_count"] == 4
    assert result["result"]["created"]["event_type"] == "session.started"
    assert result["result"]["finished"]["event_type"] == "session.finished"
    assert result["events_jsonl_path"]
    assert result["provisional_transcript_jsonl_path"]
    assert result["transcript_event_count"] >= 3
    assert result["transcript_events"][0]["event_type"] == "transcript.session.started"
    assert result["transcript_events"][1]["event_type"] == "transcript.chunk_ingested"
    assert result["transcript_events"][1]["text"] == "hello live"
    assert result["transcript_events"][2]["text_status"] == "available"
    assert result["transcript_events"][2]["text"] == "hello live"
    assert result["result"]["provisional_transcript_jsonl_path"] == result["provisional_transcript_jsonl_path"]
    assert result["result_json_path"]
    assert result["transcript_text_path"]


def test_vdo_true_streaming_session_block_uses_persistent_session_runner(
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr(
        "roboflow_livepeer_blocks.true_streaming.LivepeerVDONinjaAudioSegmentSource",
        FakeLiveSource,
    )
    block = LivepeerVDONinjaTrueStreamingSessionV1(
        runner_url="http://runner:8080",
        client_cls=FakeTrueStreamingClient,
    )

    result = block.run(
        source="stream_123",
        segment_count=1,
        output_dir=str(tmp_path),
        session_id="stream_fake",
    )

    assert result["session_id"] == "stream_fake"
    assert result["status"] == "closed"
    assert result["text"] == "hello true stream"
    assert result["audio_paths"] == ["/tmp/seg0.wav"]
    assert result["speaker_count"] == 1
    assert result["speakers"][0]["id"] == "speaker_0"
    assert result["transcript_event_count"] == 3
    assert result["events_jsonl_path"]
    assert result["result_json_path"]
    assert result["transcript_text_path"]
    assert result["result"]["events"][0]["event_type"] == "session.snapshot"
    assert result["result"]["events"][1]["event_type"] == "source.audio_chunk"


def test_vdo_live_audio_source_block_returns_descriptor(monkeypatch):
    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.resolve_vdo_stream_source",
        _fake_vdo_stream_resolver,
    )
    block = LivepeerVDONinjaLiveAudioSourceV1()

    result = block.run(
        source="https://vdo.ninja/?view=stream_123&bitrate=6000&codec=h264",
        signaling_server="wss://localhost:9443",
        buffer_ms=250,
    )

    descriptor = result["source_descriptor"]
    assert descriptor["kind"] == "live_audio_source"
    assert descriptor["source_type"] == "vdo_ninja"
    assert descriptor["stream_id"] == "stream_123"
    assert descriptor["publisher"] == "raspberry_ninja_fdsink"
    assert descriptor["sample_format"] == "s16le"
    assert descriptor["sample_rate"] == 48000
    assert descriptor["channels"] == 1
    assert descriptor["buffer_ms"] == 250
    assert descriptor["signaling_server"] == "wss://localhost:9443"
    assert descriptor["available_tracks"] == ["audio", "video"]
    assert descriptor["selected_tracks"] == ["audio"]
    assert descriptor["media_source"]["kind"] == "live_media_source_ref"


def test_vdo_live_audio_source_block_resolves_auto_source(monkeypatch):
    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.resolve_vdo_stream_source",
        lambda **kwargs: {
            "source": "stream_new",
            "stream_id": "stream_new",
            "signaling_server": kwargs["signaling_server"],
            "password": "false",
            "auto_resolved": True,
            "requested_source": kwargs["source"],
            "status_url": "https://localhost:9443/statusz",
        },
    )
    block = LivepeerVDONinjaLiveAudioSourceV1()

    result = block.run(source="auto", signaling_server="wss://localhost:9443")

    descriptor = result["source_descriptor"]
    assert result["source"] == "stream_new"
    assert result["stream_id"] == "stream_new"
    assert descriptor["source"] == "stream_new"
    assert descriptor["stream_id"] == "stream_new"
    assert descriptor["auto_resolved"] is True
    assert descriptor["requested_source"] == "auto"
    assert descriptor["bridge_status_url"] == "https://localhost:9443/statusz"
    assert descriptor["signaling_server"] == "wss://localhost:9443"
    assert descriptor["password"] == "false"


def test_vdo_media_source_block_returns_audio_and_video_descriptors(monkeypatch):
    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.resolve_vdo_stream_source",
        _fake_vdo_stream_resolver,
    )
    block = LivepeerVDONinjaMediaSourceV1()

    result = block.run(
        source="https://vdo.ninja/?view=stream_123&bitrate=6000&codec=h264",
        signaling_server="wss://localhost:9443",
        buffer_ms=250,
        video_frame_rate=0.5,
        session_id="sess_block_contract",
    )

    media = result["media_descriptor"]
    audio = result["audio_source_descriptor"]
    video = result["video_source_descriptor"]
    assert result["tracks"] == ["audio", "video"]
    assert media["kind"] == "live_media_source"
    assert media["stream_id"] == "stream_123"
    assert media["audio_source_descriptor"] == audio
    assert media["video_source_descriptor"] == video
    assert audio["kind"] == "live_audio_source"
    assert audio["selected_tracks"] == ["audio"]
    assert audio["media_source"]["kind"] == "live_media_source_ref"
    assert video["kind"] == "live_video_source"
    assert video["selected_tracks"] == ["video"]
    assert video["consumer"] == "future_frame_sampler"
    assert video["default_frame_rate"] == 0.5
    assert video["signaling_server"] == "wss://localhost:9443"
    for descriptor in (media, audio, video):
        envelope = DescriptorEnvelope.model_validate(descriptor["descriptor_envelope"])
        assert envelope.session_id == "sess_block_contract"
        assert envelope.descriptor_id == descriptor["descriptor_id"]


def test_vdo_media_source_block_accepts_bridge_url_as_source(monkeypatch):
    captured = {}

    def fake_resolve(**kwargs):
        captured.update(kwargs)
        return {
            "source": "stream_new",
            "stream_id": "stream_new",
            "signaling_server": "wss://localhost:9443",
            "password": "false",
            "auto_resolved": True,
            "requested_source": "auto",
            "status_url": "https://localhost:9443/statusz",
        }

    monkeypatch.setattr("roboflow_livepeer_blocks.block.resolve_vdo_stream_source", fake_resolve)
    block = LivepeerVDONinjaMediaSourceV1()

    result = block.run(source="wss://localhost:9443")

    assert captured["source"] == "wss://localhost:9443"
    assert result["stream_id"] == "stream_new"
    assert result["media_descriptor"]["auto_resolved"] is True
    assert result["audio_source_descriptor"]["source"] == "stream_new"
    assert result["video_source_descriptor"]["source"] == "stream_new"
    assert result["audio_source_descriptor"]["password"] == "false"
    assert result["video_source_descriptor"]["password"] == "false"


def test_rtmp_media_source_block_returns_audio_and_video_descriptors():
    block = LivepeerRTMPMediaSourceV1()

    result = block.run(
        source="rtmp://livepeer-ingest:1935/live/obs-test",
        session_id="sess_rtmp_contract",
    )

    media = result["media_descriptor"]
    audio = result["audio_source_descriptor"]
    video = result["video_source_descriptor"]
    assert result["stream_id"] == "obs-test"
    assert result["tracks"] == ["audio", "video"]
    assert media["source_type"] == "rtmp"
    assert media["transport"] == "rtmp"
    assert audio["kind"] == "live_audio_source"
    assert audio["source_type"] == "rtmp"
    assert audio["publisher"] == "obs_custom_rtmp"
    assert audio["decoder"] == "ffmpeg"
    assert video["kind"] == "live_video_source"
    assert video["consumer"] == "ffmpeg_frame_sampler"
    assert video["default_frame_rate"] == 1.0
    for descriptor in (media, audio, video):
        assert DescriptorEnvelope.model_validate(
            descriptor["descriptor_envelope"]
        ).session_id == "sess_rtmp_contract"


def test_vdo_direct_true_streaming_session_block_uses_live_pipe_runner(monkeypatch):
    class FakeDirectRunner:
        def run(self):
            return {
                "session_id": "stream_direct",
                "stream_id": "stream_123",
                "status": "closed",
                "source_mode": "vdo_ninja_fdsink_live_pcm",
                "source": "stream_123",
                "sent_audio_seconds": 60.0,
                "sent_frame_count": 750,
                "text": "hello direct stream",
                "speaker_count": 1,
                "speakers": [{"id": "speaker_0", "talk_seconds": 1.0}],
                "transcript_events": [{"event_type": "transcript.segment"}],
                "transcript_event_count": 1,
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "/tmp/transcript.txt",
                "publisher_log_path": "/tmp/raspberry.log",
                "ffmpeg_log_path": "/tmp/ffmpeg.log",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeDirectRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_vdo_direct_true_streaming_runner",
        fake_build_runner,
    )
    block = LivepeerVDONinjaDirectTrueStreamingSessionV1(runner_url="http://runner:8080")

    result = block.run(
        source="stream_123",
        signaling_server="wss://vdo-signaling-bridge:9443",
        duration_seconds=60,
        session_id="stream_direct",
    )

    assert captured["runner_url"] == "http://runner:8080"
    assert captured["source"] == "stream_123"
    assert captured["signaling_server"] == "wss://vdo-signaling-bridge:9443"
    assert captured["duration_seconds"] == 60.0
    assert result["source_mode"] == "vdo_ninja_fdsink_live_pcm"
    assert result["sent_audio_seconds"] == 60.0
    assert result["text"] == "hello direct stream"


def test_vdo_direct_true_streaming_remote_fallback_defers_chunk_upload_until_finish(monkeypatch):
    class FakeDirectRunner:
        def run(self):
            return {
                "session_id": "stream_direct",
                "stream_id": "stream_123",
                "status": "closed",
                "source_mode": "vdo_ninja_fdsink_live_pcm",
                "source": "stream_123",
                "sent_audio_seconds": 12.0,
                "sent_frame_count": 150,
                "text": "",
                "speaker_count": 0,
                "speakers": [],
                "transcript_events": [],
                "transcript_event_count": 0,
                "events_jsonl_path": "/tmp/events.jsonl",
                "result_json_path": "/tmp/result.json",
                "transcript_text_path": "",
                "publisher_log_path": "/tmp/raspberry.log",
                "ffmpeg_log_path": "/tmp/ffmpeg.log",
            }

    captured = {}

    def fake_build_runner(**kwargs):
        captured.update(kwargs)
        return FakeDirectRunner()

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.build_vdo_direct_true_streaming_runner",
        fake_build_runner,
    )
    block = LivepeerVDONinjaDirectTrueStreamingSessionV1(
        runner_url="http://runner:8080",
        api_key="test-key",
        transcription_backend="livepeer_remote",
    )

    block.run(
        source="stream_123",
        signaling_server="wss://vdo-signaling-bridge:9443",
        duration_seconds=12.0,
        frame_duration_seconds=0.08,
        session_id="stream_direct",
    )

    assert captured["client_init_kwargs"]["chunk_size_seconds"] == 12.08
