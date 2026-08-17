import json
import importlib.util
import signal
import sys
from types import SimpleNamespace
from pathlib import Path


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_meeting_copilot_e2e_window.py"
PRODUCTION_WORKFLOW_PATH = (
    Path(__file__).resolve().parents[1]
    / "production-workflows"
    / "meeting-copilot-visual-audio-e2e-window.json"
)


def load_harness_module():
    spec = importlib.util.spec_from_file_location("run_meeting_copilot_e2e_window", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_build_workflow_materializes_finite_composable_visual_audio_window(tmp_path):
    harness = load_harness_module()

    workflow = harness.build_workflow(
        source="auto",
        signaling_server="wss://vdo-signaling-bridge:9443",
        password="false",
        run_dir=tmp_path / "run-1",
        duration_seconds=30.0,
        audio_startup_timeout_seconds=180.0,
        startup_seconds=8.0,
        frame_interval_seconds=5.0,
        max_frames=7,
        min_slide_gap_seconds=4.0,
        slide_change_threshold=0.72,
        model_id="florence-2-large",
        max_speakers=4,
        transcription_backend="livepeer_remote",
        transcription_capability="openai:audio-transcriptions",
        transcription_offering="nemo-meeting-stream",
        transcription_estimated_runway_units=30,
        transcription_max_total_units=60,
        vision_backend="livepeer_remote",
        florence2_runner_url="http://florence2-runner:8080",
        livepeer_capability="openai:vision",
        livepeer_offering="florence-2-large",
    )

    step_by_name = {step["name"]: step for step in workflow["steps"]}
    assert workflow["inputs"] == [{"type": "WorkflowParameter", "name": "source"}]
    assert step_by_name["vdo_media_source"]["type"].endswith("livepeer_vdo_ninja_media_source@v1")
    assert step_by_name["vdo_media_source"]["signaling_server"] == "wss://vdo-signaling-bridge:9443"
    assert step_by_name["vdo_media_source"]["password"] == "false"
    assert step_by_name["true_streaming_transcription"]["duration_seconds"] == 30.0
    assert step_by_name["true_streaming_transcription"]["startup_timeout_seconds"] == 180.0
    assert step_by_name["true_streaming_transcription"]["transcription_backend"] == "livepeer_remote"
    assert step_by_name["true_streaming_transcription"]["livepeer_capability"] == "openai:audio-transcriptions"
    assert step_by_name["true_streaming_transcription"]["livepeer_offering"] == "nemo-meeting-stream"
    assert step_by_name["true_streaming_transcription"]["livepeer_estimated_runway_units"] == 30
    assert step_by_name["true_streaming_transcription"]["livepeer_max_total_units"] == 60
    assert step_by_name["screen_slide_capture"]["duration_seconds"] == 30.0
    assert step_by_name["screen_slide_capture"]["frame_interval_seconds"] == 5.0
    assert step_by_name["screen_slide_capture"]["max_frames"] == 7
    assert step_by_name["florence2_screen_slide_analysis"]["model_id"] == "florence-2-large"
    assert step_by_name["florence2_screen_slide_analysis"]["vision_backend"] == "livepeer_remote"
    assert step_by_name["florence2_screen_slide_analysis"]["florence2_runner_url"] == "http://florence2-runner:8080"
    assert step_by_name["florence2_screen_slide_analysis"]["livepeer_capability"] == "openai:vision"
    assert step_by_name["florence2_screen_slide_analysis"]["livepeer_offering"] == "florence-2-large"
    assert "audio-true-streaming" in step_by_name["true_streaming_transcription"]["output_dir"]
    assert "visual-analysis" in step_by_name["florence2_screen_slide_analysis"]["output_dir"]
    output_names = {output["name"] for output in workflow["outputs"]}
    assert "meeting_visual_events" in output_names
    assert "meeting_visual_summary" in output_names
    assert "slide_text" in output_names
    assert "chat_text" in output_names
    assert "call_ui_text" in output_names
    assert "browser_or_player_chrome_text" in output_names
    assert "meeting_visual_events_jsonl_path" in output_names


def test_architecture_envelope_preserves_thin_glue_layer_contract(tmp_path):
    harness = load_harness_module()

    envelope = harness.architecture_envelope(run_id="meeting-copilot-test", run_dir=tmp_path)

    assert envelope["workflow_pack"] == "meeting-memory"
    assert envelope["session_id"] == "meeting-copilot-test"
    assert envelope["capture_id"] == "meeting-copilot-test"
    assert envelope["thin_glue_layer"] is True
    assert envelope["workflow_brain"] == "roboflow-workflows"
    assert envelope["remote_endpoint_ready"] is True
    assert "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL" in envelope["swappable_endpoints"]["audio_transcription_runner"]
    assert envelope["event_log_path"] == str(tmp_path / "events.jsonl")


def test_summarize_result_extracts_agent_status_fields():
    harness = load_harness_module()

    summary = harness.summarize_result(
        [
            {
                "stream_id": "stream_123",
                "audio_status": "closed",
                "visual_status": "completed",
                "sent_audio_seconds": 30.08,
                "sent_frame_count": 376,
                "frame_count": 7,
                "slide_count": 2,
                "text": "hello",
                "recording_path": "/tmp/recording.webm",
                "transcript_result_json_path": "/tmp/transcript.json",
                "visual_result_json_path": "/tmp/visual.json",
                "meeting_visual_events_jsonl_path": "/tmp/meeting-visual-events.jsonl",
                "chat_text": "hello in chat",
                "call_ui_text": "",
                "browser_or_player_chrome_text": "",
            }
        ]
    )

    assert summary == {
        "stream_id": "stream_123",
        "audio_status": "closed",
        "visual_status": "completed",
        "sent_audio_seconds": 30.08,
        "sent_frame_count": 376,
        "frame_count": 7,
        "slide_count": 2,
        "has_text": True,
        "recording_path": "/tmp/recording.webm",
        "transcript_result_json_path": "/tmp/transcript.json",
        "visual_result_json_path": "/tmp/visual.json",
        "meeting_visual_events_jsonl_path": "/tmp/meeting-visual-events.jsonl",
        "chat_or_ui_text_separated": True,
    }


def test_main_fails_preflight_before_workflow_materialization(monkeypatch, tmp_path):
    harness = load_harness_module()

    def fail_preflight(**kwargs):
        return {"ok": False, "error_type": "TimeoutError", "error": "no live stream"}

    def build_workflow_should_not_run(**kwargs):
        raise AssertionError("workflow must not be materialized after preflight failure")

    monkeypatch.setattr(harness, "preflight_stream", fail_preflight)
    monkeypatch.setattr(harness, "build_workflow", build_workflow_should_not_run)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "run_meeting_copilot_e2e_window.py",
            "--source",
            "auto",
            "--output-root",
            str(tmp_path),
            "--run-id",
            "no-live-stream",
        ],
    )

    assert harness.main() == 2
    run_dir = tmp_path / "no-live-stream"
    assert (run_dir / "status.json").exists()
    assert not (run_dir / "workflow.json").exists()
    assert not (run_dir / "runtime-parameters.json").exists()


def test_harness_terminates_direct_child_process_groups(monkeypatch):
    harness = load_harness_module()
    running = {12345: True, 23456: True}
    sent_signals = []

    def fake_run(command, **kwargs):
        assert command == ["pgrep", "-P", str(harness.os.getpid())]
        return SimpleNamespace(stdout="12345\n23456\n")

    def fake_killpg(pid, sig):
        sent_signals.append((pid, sig))
        running[pid] = False

    monkeypatch.setattr(harness.subprocess, "run", fake_run)
    monkeypatch.setattr(harness.os, "killpg", fake_killpg)
    monkeypatch.setattr(harness, "_process_is_running", lambda pid: running.get(pid, False))
    monkeypatch.setattr(harness.time, "sleep", lambda seconds: None)

    assert harness.terminate_child_process_groups() == [12345, 23456]
    assert sent_signals == [
        (12345, signal.SIGINT),
        (23456, signal.SIGINT),
    ]


def test_harness_exposes_no_preflight_bypass_or_synthetic_publisher_flag():
    source = SCRIPT_PATH.read_text(encoding="utf-8")

    assert "allow-preflight-failure" not in source
    assert "--test" not in source


def test_production_meeting_copilot_workflow_matches_bounded_e2e_contract():
    workflow = json.loads(PRODUCTION_WORKFLOW_PATH.read_text(encoding="utf-8"))
    step_by_name = {step["name"]: step for step in workflow["steps"]}

    inputs = {item["name"]: item["type"] for item in workflow["inputs"]}
    assert inputs["image"] == "WorkflowImage"
    assert inputs["video_metadata"] == "WorkflowVideoMetadata"
    assert "source" not in inputs
    assert step_by_name["screen_understanding"]["type"].endswith(
        "livepeer_image_screen_understanding@v1"
    )
    assert step_by_name["screen_understanding"]["image"] == "$inputs.image"
    serialized = json.dumps(workflow)
    assert "livepeer_vdo_ninja_media_source" not in serialized
    assert "livepeer_pcm16_audio_transform" not in serialized
    assert "livepeer_screen_slide_capture" not in serialized
    output_names = {output["name"] for output in workflow["outputs"]}
    assert {
        "visual_status",
        "visual_result",
        "visual_events",
        "visual_artifacts",
        "usage",
    }.issubset(output_names)
