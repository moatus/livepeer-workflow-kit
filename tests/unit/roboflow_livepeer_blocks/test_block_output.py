"""Output block tests."""


from roboflow_livepeer_blocks.block import LivepeerTranscriptOutputV1


def test_transcript_output_block_normalizes_session_result():
    session = {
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
        "events": [
            {"event_type": "source.connected"},
            {"event_type": "audio.frame.received"},
            {"event_type": "audio.frame.received"},
            {"event_type": "transcript.session.finished"},
        ],
        "events_jsonl_path": "/tmp/events.jsonl",
        "result_json_path": "/tmp/result.json",
        "transcript_text_path": "/tmp/transcript.txt",
        "publisher_log_path": "/tmp/raspberry.log",
        "ffmpeg_log_path": "/tmp/ffmpeg.log",
    }
    block = LivepeerTranscriptOutputV1()

    result = block.run(transcription_session=session)

    assert result["text"] == "hello composable stream"
    assert result["speaker_count"] == 1
    assert result["event_counts"]["audio.frame.received"] == 2
    assert result["event_counts"]["source.connected"] == 1
    assert result["result"] == session
