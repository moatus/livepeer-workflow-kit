from pathlib import Path

from roboflow_livepeer_blocks.framework import (
    AudioTranscriptionConfig,
    CapabilityProfile,
    SourceCaptureConfig,
    TranscriptionProfiles,
    VisionAnalysisConfig,
    _florence2_screen_slide_analysis_step,
    _screen_slide_capture_step,
    materialize_vdo_transcription_workflow,
    vdo_transcription_workflow_spec,
)


def test_source_capture_defaults_include_visual_with_derived_frame_rate():
    capture = SourceCaptureConfig(video_frame_interval_seconds=4.0)

    assert capture.include_visual is True
    assert capture.video_frame_rate == 0.25


def test_vdo_transcription_workflow_spec_maps_coarse_authoring_inputs(tmp_path: Path):
    profile = CapabilityProfile(
        role="audio.transcription",
        backend="livepeer_remote",
        capability="openai:audio-transcriptions",
        offering="nemo-meeting-stream",
    )

    spec = vdo_transcription_workflow_spec(
        output_root=tmp_path,
        signaling_server="wss://bridge.test:9443",
        password="bridge-password",
        duration_seconds=12.5,
        audio_startup_timeout_seconds=4.5,
        audio_ingest_mode="direct_pcm",
        audio_segment_duration_seconds=6.0,
        audio_segment_startup_seconds=2.0,
        max_speakers=3,
        profiles=TranscriptionProfiles(audio_transcription=profile),
    )

    assert spec.capture == SourceCaptureConfig(
        signaling_server="wss://bridge.test:9443",
        password="bridge-password",
        include_visual=False,
    )
    assert spec.capture.video_frame_rate == 0.0
    assert spec.audio == AudioTranscriptionConfig(
        output_dir=tmp_path / "audio-true-streaming",
        duration_seconds=12.5,
        startup_timeout_seconds=4.5,
        max_speakers=3,
        ingest_mode="direct_pcm",
        segment_duration_seconds=6.0,
        segment_startup_seconds=2.0,
    )
    assert spec.profiles.audio_transcription is profile


def test_materialize_vdo_transcription_workflow_emits_current_stock_shape(
    tmp_path: Path,
):
    profile = CapabilityProfile(
        role="audio.transcription",
        backend="livepeer_remote_http",
        capability="openai:audio-transcriptions",
        offering="nemo-meeting",
    )
    spec = vdo_transcription_workflow_spec(
        output_root=tmp_path,
        signaling_server="wss://bridge.test:9443",
        duration_seconds=8.0,
        audio_startup_timeout_seconds=3.0,
        profiles=TranscriptionProfiles(audio_transcription=profile),
    )

    workflow = materialize_vdo_transcription_workflow(spec)

    assert workflow["version"] == "1.0"
    assert workflow["inputs"] == [{"type": "WorkflowParameter", "name": "source"}]
    assert [step["name"] for step in workflow["steps"]] == [
        "vdo_media_source",
        "pcm16_transform",
        "true_streaming_transcription",
        "transcript_output",
    ]
    assert workflow["steps"][0] == {
        "type": "roboflow_livepeer_blocks/livepeer_vdo_ninja_media_source@v1",
        "name": "vdo_media_source",
        "source": "$inputs.source",
        "signaling_server": "wss://bridge.test:9443",
        "password": "",
        "buffer_ms": 300,
        "audio_enabled": True,
        "video_enabled": False,
        "audio_sample_rate": 48000,
        "audio_channels": 1,
        "video_frame_rate": 0.0,
    }
    assert workflow["steps"][2] == {
        "type": "roboflow_livepeer_blocks/livepeer_true_streaming_transcription_session@v1",
        "name": "true_streaming_transcription",
        "pcm_descriptor": "$steps.pcm16_transform.pcm_descriptor",
        "duration_seconds": 8.0,
        "startup_timeout_seconds": 3.0,
        "output_dir": str(tmp_path / "audio-true-streaming"),
        "session_id": "",
        "language": "en",
        "preset": "meeting",
        "max_speakers": 4,
        "transcription_backend": "livepeer_remote_http",
        "livepeer_capability": "openai:audio-transcriptions",
        "livepeer_offering": "nemo-meeting",
        "vdo_ingest_mode": "segmented_wav",
        "vdo_segment_duration_seconds": 30.0,
        "vdo_segment_startup_seconds": 8.0,
    }
    assert workflow["outputs"][-3:] == [
        {
            "type": "JsonField",
            "name": "transcript_events_jsonl_path",
            "selector": "$steps.transcript_output.events_jsonl_path",
        },
        {
            "type": "JsonField",
            "name": "transcript_result_json_path",
            "selector": "$steps.transcript_output.result_json_path",
        },
        {
            "type": "JsonField",
            "name": "transcript_text_path",
            "selector": "$steps.transcript_output.transcript_text_path",
        },
    ]


def test_screen_slide_helpers_preserve_vision_profile_and_artifact_paths(
    tmp_path: Path,
):
    vision = VisionAnalysisConfig(
        capture_output_dir=tmp_path / "slides",
        analysis_output_dir=tmp_path / "analysis",
        duration_seconds=20.0,
        startup_seconds=2.0,
        frame_interval_seconds=4.0,
        max_frames=5,
        min_slide_gap_seconds=3.0,
        slide_change_threshold=0.8,
        model_id="florence2-large",
        runner_url="http://runner.local",
    )
    profile = CapabilityProfile(
        role="vision.screen_slide_analysis",
        backend="livepeer_remote",
        capability="image.analysis",
        offering="florence2",
    )

    assert _screen_slide_capture_step(vision) == {
        "type": "roboflow_livepeer_blocks/livepeer_screen_slide_capture@v1",
        "name": "screen_slide_capture",
        "video_source_descriptor": "$steps.vdo_media_source.video_source_descriptor",
        "duration_seconds": 20.0,
        "startup_seconds": 2.0,
        "frame_interval_seconds": 4.0,
        "max_frames": 5,
        "min_slide_gap_seconds": 3.0,
        "slide_change_threshold": 0.8,
        "output_dir": str(tmp_path / "slides"),
    }
    assert _florence2_screen_slide_analysis_step(
        vision=vision,
        profile=profile,
    ) == {
        "type": "roboflow_livepeer_blocks/livepeer_florence2_screen_slide_analysis@v1",
        "name": "florence2_screen_slide_analysis",
        "capture_descriptor": "$steps.screen_slide_capture.capture_descriptor",
        "output_dir": str(tmp_path / "analysis"),
        "model_id": "florence2-large",
        "vision_backend": "livepeer_remote",
        "florence2_runner_url": "http://runner.local",
        "livepeer_capability": "image.analysis",
        "livepeer_offering": "florence2",
    }
