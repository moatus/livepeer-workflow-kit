"""Screen and vision block family tests."""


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


def test_screen_slide_capture_block_returns_visual_capture_descriptor():
    video_descriptor = {
        "schema_version": "livepeer.live_video_source.v1",
        "kind": "live_video_source",
        "source_type": "vdo_ninja",
        "source": "stream_123",
        "stream_id": "stream_123",
        "transport": "webrtc",
    }
    block = LivepeerScreenSlideCaptureV1()

    result = block.run(
        video_source_descriptor=video_descriptor,
        duration_seconds=60.0,
        frame_interval_seconds=5.0,
        min_slide_gap_seconds=4.0,
        max_frames=12,
        output_dir="/tmp/visual-capture",
        session_id="sess_capture_contract",
    )

    descriptor = result["capture_descriptor"]
    assert descriptor["kind"] == "screen_slide_capture"
    assert descriptor["schema_version"] == "livepeer.screen_slide_capture.v1"
    assert descriptor["video_source_descriptor"] == video_descriptor
    assert descriptor["duration_seconds"] == 60.0
    assert descriptor["frame_interval_seconds"] == 5.0
    assert descriptor["max_frames"] == 12
    assert descriptor["min_slide_gap_seconds"] == 4.0
    assert descriptor["analysis_model"]["model_id"] == "florence-2-large"
    assert descriptor["execution"]["capture_owned_by_consumer_block"] is True
    assert result["stream_id"] == "stream_123"
    envelope = DescriptorEnvelope.model_validate(descriptor["descriptor_envelope"])
    assert envelope.session_id == "sess_capture_contract"
    assert envelope.descriptor_id == descriptor["descriptor_id"]


def test_florence2_screen_slide_analysis_block_captures_frames_and_emits_slide_artifacts(
    monkeypatch,
    tmp_path,
):
    capture_descriptor = {
        "schema_version": "livepeer.screen_slide_capture.v1",
        "kind": "screen_slide_capture",
        "video_source_descriptor": {
            "kind": "live_video_source",
            "source_type": "vdo_ninja",
            "source": "stream_123",
            "stream_id": "stream_123",
            "password": "",
            "signaling_server": "wss://vdo-signaling-bridge:9443",
            "buffer_ms": 300,
        },
        "source_type": "vdo_ninja",
        "source": "stream_123",
        "stream_id": "stream_123",
        "duration_seconds": 15.0,
        "startup_seconds": 0.0,
        "frame_interval_seconds": 5.0,
        "max_frames": 2,
        "min_slide_gap_seconds": 4.0,
        "slide_change_threshold": 0.72,
    }

    class FakeSegment:
        recording_path = tmp_path / "recording.mp4"
        audio_path = tmp_path / "recording.transcribe.wav"
        log_path = tmp_path / "raspberry.log"

    captured_record_kwargs = {}

    def fake_record_vdo_segment(**kwargs):
        captured_record_kwargs.update(kwargs)
        FakeSegment.recording_path.write_bytes(b"mp4")
        FakeSegment.audio_path.write_bytes(b"wav")
        FakeSegment.log_path.write_text("ok", encoding="utf-8")
        return FakeSegment()

    def fake_extract_video_frames(**kwargs):
        frames_dir = tmp_path / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        frame_a = frames_dir / "frame_000001.jpg"
        frame_b = frames_dir / "frame_000002.jpg"
        frame_a.write_bytes(b"a")
        frame_b.write_bytes(b"b")
        return [
            {"index": 0, "timestamp_seconds": 0.0, "image_path": str(frame_a)},
            {"index": 1, "timestamp_seconds": 5.0, "image_path": str(frame_b)},
        ]

    monkeypatch.setattr("roboflow_livepeer_blocks.block.record_vdo_segment", fake_record_vdo_segment)
    monkeypatch.setattr("roboflow_livepeer_blocks.block.extract_video_frames", fake_extract_video_frames)
    block = LivepeerFlorence2ScreenSlideAnalysisV1(
        roboflow_api_key="rf-key",
        roboflow_inference_url="http://rf-inference:9001",
        analyzer_cls=FakeFlorenceAnalyzer,
    )

    result = block.run(
        capture_descriptor=capture_descriptor,
        output_dir=str(tmp_path / "visual-analysis"),
    )

    session = result["analysis_session"]
    assert result["status"] == "completed"
    assert result["stream_id"] == "stream_123"
    assert result["frame_count"] == 2
    assert result["slide_count"] == 1
    assert result["slides"][0]["ocr_text"] == "Q3 roadmap\nHiring plan\nBudget update"
    assert result["slides"][0]["chat_text"] == ""
    assert result["visual_events"][0]["slide_changed"] is True
    assert result["visual_events"][1]["slide_changed"] is False
    assert result["visual_events"][1]["slide_text"] == "Q3 roadmap\nHiring plan\nBudget update"
    assert "looks good" in result["visual_events"][1]["chat_text"]
    assert "Mute" in result["visual_events"][1]["call_ui_text"]
    assert "Leave" in result["visual_events"][1]["call_ui_text"]
    assert result["meeting_visual_events"][1]["chat_text"] == result["visual_events"][1]["chat_text"]
    assert result["meeting_visual_summary"]["slide_text"] == "Q3 roadmap\nHiring plan\nBudget update"
    assert "looks good" in result["meeting_visual_summary"]["chat_text"]
    assert result["chat_text"] == result["meeting_visual_summary"]["chat_text"]
    assert captured_record_kwargs["audio_only"] is False
    assert captured_record_kwargs["allow_missing_audio"] is True
    assert session["model_id"] == "florence-2-large"
    assert session["capture_descriptor"] == capture_descriptor
    assert session["meeting_events_jsonl_path"]
    assert Path(result["slides_manifest_path"]).exists()
    assert Path(result["events_jsonl_path"]).exists()
    assert Path(result["meeting_events_jsonl_path"]).exists()
    assert Path(result["result_json_path"]).exists()


def test_florence2_screen_slide_analysis_routes_rtmp_video_to_network_recorder(
    monkeypatch,
    tmp_path,
):
    capture_descriptor = {
        "schema_version": "livepeer.screen_slide_capture.v1",
        "kind": "screen_slide_capture",
        "video_source_descriptor": {
            "kind": "live_video_source",
            "source_type": "rtmp",
            "source": "rtmp://livepeer-ingest:1935/live/obs-test",
            "stream_id": "obs-test",
        },
        "source_type": "rtmp",
        "source": "rtmp://livepeer-ingest:1935/live/obs-test",
        "stream_id": "obs-test",
        "duration_seconds": 10.0,
        "startup_seconds": 2.0,
        "frame_interval_seconds": 5.0,
        "max_frames": 1,
        "min_slide_gap_seconds": 4.0,
        "slide_change_threshold": 0.72,
    }

    class FakeSegment:
        recording_path = tmp_path / "recording.mp4"
        audio_path = tmp_path / "recording.transcribe.wav"
        log_path = tmp_path / "ffmpeg.log"

    captured_record_kwargs = {}

    def fake_record_network_media_segment(**kwargs):
        captured_record_kwargs.update(kwargs)
        FakeSegment.recording_path.write_bytes(b"mp4")
        FakeSegment.audio_path.write_bytes(b"wav")
        FakeSegment.log_path.write_text("ok", encoding="utf-8")
        return FakeSegment()

    def fake_extract_video_frames(**kwargs):
        frame = tmp_path / "frame_000001.jpg"
        frame.write_bytes(b"a")
        return [{"index": 0, "timestamp_seconds": 0.0, "image_path": str(frame)}]

    monkeypatch.setattr(
        "roboflow_livepeer_blocks.block.record_network_media_segment",
        fake_record_network_media_segment,
    )
    monkeypatch.setattr("roboflow_livepeer_blocks.block.extract_video_frames", fake_extract_video_frames)
    block = LivepeerFlorence2ScreenSlideAnalysisV1(
        vision_backend="local",
        analyzer_cls=FakeFlorenceAnalyzer,
    )

    result = block.run(
        capture_descriptor=capture_descriptor,
        output_dir=str(tmp_path / "visual-analysis"),
    )

    assert captured_record_kwargs["source"] == "rtmp://livepeer-ingest:1935/live/obs-test"
    assert captured_record_kwargs["duration_seconds"] == 10.0
    assert captured_record_kwargs["startup_seconds"] == 2.0
    assert result["stream_id"] == "obs-test"
    assert result["status"] == "completed"


def test_livepeer_plugin_loader_registers_visual_blocks():
    from roboflow_livepeer_blocks import load_blocks

    block_names = {block.__name__ for block in load_blocks()}

    assert "LivepeerImageScreenUnderstandingV1" in block_names
    assert "LivepeerScreenSlideCaptureV1" not in block_names
    assert "LivepeerFlorence2ScreenSlideAnalysisV1" not in block_names


def test_florence2_screen_slide_analysis_can_route_to_remote_runner(
    monkeypatch,
    tmp_path,
):
    capture_descriptor = {
        "schema_version": "livepeer.screen_slide_capture.v1",
        "kind": "screen_slide_capture",
        "video_source_descriptor": {
            "kind": "live_video_source",
            "source_type": "vdo_ninja",
            "source": "stream_123",
            "stream_id": "stream_123",
            "password": "",
            "signaling_server": "wss://vdo-signaling-bridge:9443",
            "buffer_ms": 300,
        },
        "source_type": "vdo_ninja",
        "source": "stream_123",
        "stream_id": "stream_123",
        "duration_seconds": 5.0,
        "startup_seconds": 0.0,
        "frame_interval_seconds": 5.0,
        "max_frames": 1,
        "min_slide_gap_seconds": 4.0,
        "slide_change_threshold": 0.72,
    }

    class FakeSegment:
        recording_path = tmp_path / "recording.mp4"
        audio_path = tmp_path / "recording.transcribe.wav"
        log_path = tmp_path / "raspberry.log"

    class CapturingAnalyzer:
        captured = {}

        def __init__(self, **kwargs):
            type(self).captured = kwargs

        def analyze_image(self, image_path, meeting_context_prompt=""):
            return {
                "caption": "Remote slide",
                "detailed_caption": "Remote slide with bullet points",
                "ocr_text": "Quarterly update",
                "meeting_context": {
                    "supported": bool(meeting_context_prompt),
                    "prompt": meeting_context_prompt,
                    "text": meeting_context_prompt,
                    "error": "",
                },
            }

    def fake_record_vdo_segment(**_kwargs):
        FakeSegment.recording_path.write_bytes(b"mp4")
        FakeSegment.audio_path.write_bytes(b"wav")
        FakeSegment.log_path.write_text("ok", encoding="utf-8")
        return FakeSegment()

    def fake_extract_video_frames(**_kwargs):
        from PIL import Image

        frame_path = tmp_path / "frame_000001.jpg"
        Image.new("RGB", (16, 16), "white").save(frame_path, format="JPEG")
        return [{"index": 0, "timestamp_seconds": 0.0, "image_path": str(frame_path)}]

    monkeypatch.setattr("roboflow_livepeer_blocks.block.record_vdo_segment", fake_record_vdo_segment)
    monkeypatch.setattr("roboflow_livepeer_blocks.block.extract_video_frames", fake_extract_video_frames)
    block = LivepeerFlorence2ScreenSlideAnalysisV1(
        analyzer_cls=CapturingAnalyzer,
        vision_backend="remote",
        florence2_runner_url="https://vision.example",
    )

    result = block.run(
        capture_descriptor=capture_descriptor,
        output_dir=str(tmp_path / "visual-analysis"),
        vision_backend="remote",
        florence2_runner_url="https://vision.example",
    )

    assert CapturingAnalyzer.captured["vision_backend"] == "remote"
    assert CapturingAnalyzer.captured["runner_url"] == "https://vision.example"
    assert result["analysis_session"]["vision_backend"] == "remote"
    assert result["analysis_session"]["remote_transport"] == "direct_runner"
    assert result["analysis_session"]["florence2_runner_url"] == "https://vision.example"


def test_florence2_screen_slide_analysis_can_route_to_livepeer_gateway(
    monkeypatch,
    tmp_path,
):
    capture_descriptor = {
        "schema_version": "livepeer.screen_slide_capture.v1",
        "kind": "screen_slide_capture",
        "video_source_descriptor": {
            "kind": "live_video_source",
            "source_type": "vdo_ninja",
            "source": "stream_123",
            "stream_id": "stream_123",
            "password": "",
            "signaling_server": "wss://vdo-signaling-bridge:9443",
            "buffer_ms": 300,
        },
        "source_type": "vdo_ninja",
        "source": "stream_123",
        "stream_id": "stream_123",
        "duration_seconds": 5.0,
        "startup_seconds": 0.0,
        "frame_interval_seconds": 5.0,
        "max_frames": 1,
        "min_slide_gap_seconds": 4.0,
        "slide_change_threshold": 0.72,
    }

    class FakeSegment:
        recording_path = tmp_path / "recording.mp4"
        audio_path = tmp_path / "recording.transcribe.wav"
        log_path = tmp_path / "raspberry.log"

    class CapturingAnalyzer:
        captured = {}

        def __init__(self, **kwargs):
            type(self).captured = kwargs

        def analyze_image(self, image_path, meeting_context_prompt="", tasks=None):
            assert tasks is not None
            return {
                "caption": "Remote slide",
                "detailed_caption": "Remote slide with bullet points",
                "ocr_text": "Quarterly update",
                "meeting_context": {
                    "supported": bool(meeting_context_prompt),
                    "prompt": meeting_context_prompt,
                    "text": meeting_context_prompt,
                    "error": "",
                },
            }

    def fake_record_vdo_segment(**_kwargs):
        FakeSegment.recording_path.write_bytes(b"mp4")
        FakeSegment.audio_path.write_bytes(b"wav")
        FakeSegment.log_path.write_text("ok", encoding="utf-8")
        return FakeSegment()

    def fake_extract_video_frames(**_kwargs):
        frame_path = tmp_path / "frame_000001.jpg"
        from PIL import Image

        Image.new("RGB", (16, 16), "white").save(frame_path, format="JPEG")
        return [{"index": 0, "timestamp_seconds": 0.0, "image_path": str(frame_path)}]

    monkeypatch.setattr("roboflow_livepeer_blocks.block.record_vdo_segment", fake_record_vdo_segment)
    monkeypatch.setattr("roboflow_livepeer_blocks.block.extract_video_frames", fake_extract_video_frames)
    class _Provider:
        def choose_image_understanding(self, **_kwargs):
            return type(
                "SelectedVisionOffering",
                (),
                {
                    "capability": "vision:image-understanding",
                    "offering": "vlm-test",
                },
            )()

    monkeypatch.setattr(
        "livepeer_roboflow.runtime.create_endpoint_modules_provider",
        lambda **_kwargs: _Provider(),
    )

    block = LivepeerFlorence2ScreenSlideAnalysisV1(
        analyzer_cls=CapturingAnalyzer,
        vision_backend="livepeer_remote",
        florence2_runner_url="https://vision.example",
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        vision_capability="vision:image-understanding",
        vision_offering="vlm-test",
    )

    result = block.run(
        capture_descriptor=capture_descriptor,
        output_dir=str(tmp_path / "visual-analysis"),
        vision_backend="livepeer_remote",
        florence2_runner_url="https://vision.example",
        livepeer_capability="vision:image-understanding",
        livepeer_offering="vlm-test",
    )

    assert CapturingAnalyzer.captured["livepeer_api_key"] == "lp-key"
    assert CapturingAnalyzer.captured["livepeer_base_url"] == "https://loc.example"
    assert CapturingAnalyzer.captured["livepeer_capability"] == "vision:image-understanding"
    assert CapturingAnalyzer.captured["livepeer_offering"] == "vlm-test"
    assert CapturingAnalyzer.captured["model_id"] == "vlm-test"
    assert result["analysis_session"]["remote_transport"] == "livepeer_clearinghouse"
    assert result["analysis_session"]["florence2_runner_url"] == ""
    assert (
        result["analysis_session"]["livepeer_capability"]
        == "vision:image-understanding"
    )
    assert result["analysis_session"]["remote_primary_endpoint"] == "/v1/chat/completions"
    assert result["analysis_session"]["livepeer_offering"] == "vlm-test"
