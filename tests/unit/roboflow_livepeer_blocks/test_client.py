from pathlib import Path

import pytest

from roboflow_livepeer_blocks.audio import AudioChunk
from roboflow_livepeer_blocks.client import (
    ChunkTranscription,
    LivepeerOpenClearinghouseClient,
    aggregate_transcriptions,
)
from tests.support.fakes import FakeHTTPResponse


class FakeHttpClient:
    def __init__(self):
        self.calls = []
        self.broker_headers = {"X-Livepeer-Work-Units": "7"}
        self.broker_status = 200
        self.broker_body = {"text": "hello"}

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith("/v1/jobs"):
            return FakeHTTPResponse(
                {
                    "job_id": "job-1",
                    "work_id": "work-1",
                    "broker_url": "https://broker.example",
                    "mode": "handoff",
                    "payment_envelope": "pay",
                    "settle_endpoint": "/v1/jobs/job-1/settle",
                },
                json_body_text=False,
            )
        if url.endswith("/v1/cap"):
            return FakeHTTPResponse(
                self.broker_body,
                status_code=self.broker_status,
                headers=self.broker_headers,
                json_body_text=False,
            )
        if url.endswith("/settle"):
            return FakeHTTPResponse({"ok": True}, json_body_text=False)
        raise AssertionError(url)


def test_transcribe_chunk_uses_direct_handoff_flow(tmp_path):
    audio_file = tmp_path / "chunk.mp3"
    audio_file.write_bytes(b"audio")
    fake_http = FakeHttpClient()
    client = LivepeerOpenClearinghouseClient(
        api_key="key",
        base_url="https://loc.cloudspe.com",
        http_client=fake_http,
    )

    result = client.transcribe_chunk(
        AudioChunk(
            index=0,
            path=audio_file,
            start_seconds=0,
            end_seconds=6.1,
            duration_seconds=6.1,
            temporary=False,
        )
    )

    assert result.text == "hello"
    assert result.actual_units == 7
    assert result.job_id == "job-1"
    assert [call[0] for call in fake_http.calls] == [
        "https://loc.cloudspe.com/v1/jobs",
        "https://broker.example/v1/cap",
        "https://loc.cloudspe.com/v1/jobs/job-1/settle",
    ]
    assert fake_http.calls[0][1]["json"]["estimated_units"] == 7
    assert fake_http.calls[0][1]["headers"]["X-API-Key"] == "key"
    assert fake_http.calls[1][1]["headers"]["Livepeer-Capability"] == "openai:audio-transcriptions"
    assert fake_http.calls[1][1]["headers"]["Livepeer-Payment"] == "pay"
    assert fake_http.calls[1][1]["data"] == {
        "model": "whisper-large-v3",
        "response_format": "json",
    }
    assert fake_http.calls[2][1]["json"] == {"actual_units": 7}


def test_transcribe_audio_file_enforces_one_total_budget_across_chunks(
    tmp_path,
    monkeypatch,
):
    audio_file = tmp_path / "audio.wav"
    audio_file.write_bytes(b"audio")
    chunks = [
        AudioChunk(
            index=index,
            path=audio_file,
            start_seconds=float(index),
            end_seconds=float(index + 1),
            duration_seconds=1.0,
            temporary=False,
        )
        for index in range(3)
    ]
    monkeypatch.setattr(
        "roboflow_livepeer_blocks.client.materialize_audio_chunks",
        lambda **kwargs: chunks,
    )
    fake_http = FakeHttpClient()
    fake_http.broker_headers = {"X-Livepeer-Work-Units": "1"}
    client = LivepeerOpenClearinghouseClient(
        api_key="key",
        base_url="https://loc.cloudspe.com",
        http_client=fake_http,
    )

    result = client.transcribe_audio_file(
        str(audio_file),
        max_total_units=3,
    )

    assert result["actual_units"] == 3
    assert [
        kwargs["json"]["max_total_units"]
        for url, kwargs in fake_http.calls
        if url.endswith("/v1/jobs")
    ] == [3, 2, 1]


def test_transcribe_chunk_fails_loudly_when_success_response_has_no_work_units_header(tmp_path):
    audio_file = tmp_path / "chunk.mp3"
    audio_file.write_bytes(b"audio")
    fake_http = FakeHttpClient()
    fake_http.broker_headers = {}
    client = LivepeerOpenClearinghouseClient(
        api_key="key",
        base_url="https://loc.cloudspe.com",
        http_client=fake_http,
    )

    try:
        client.transcribe_chunk(
            AudioChunk(
                index=0,
                path=audio_file,
                start_seconds=0,
                end_seconds=6.1,
                duration_seconds=6.1,
                temporary=False,
            )
        )
    except RuntimeError as error:
        assert "Livepeer-Work-Units" in str(error)
    else:
        raise AssertionError("Expected RuntimeError when work units header is missing")

    assert fake_http.calls[-1][0] == "https://loc.cloudspe.com/v1/jobs/job-1/settle"
    assert fake_http.calls[-1][1]["json"] == {"actual_units": 0}


def test_transcribe_chunk_settles_zero_units_before_raising_broker_error(tmp_path):
    audio_file = tmp_path / "chunk.mp3"
    audio_file.write_bytes(b"audio")
    fake_http = FakeHttpClient()
    fake_http.broker_status = 507
    fake_http.broker_headers = {}
    fake_http.broker_body = {"detail": {"error": {"message": "GPU out of memory"}}}
    client = LivepeerOpenClearinghouseClient(
        api_key="key",
        base_url="https://loc.cloudspe.com",
        http_client=fake_http,
    )

    try:
        client.transcribe_chunk(
            AudioChunk(
                index=0,
                path=audio_file,
                start_seconds=0,
                end_seconds=6.1,
                duration_seconds=6.1,
                temporary=False,
            )
        )
    except RuntimeError as error:
        assert "status 507" in str(error)
    else:
        raise AssertionError("Expected RuntimeError for broker failure")

    assert fake_http.calls[-1][0] == "https://loc.cloudspe.com/v1/jobs/job-1/settle"
    assert fake_http.calls[-1][1]["json"] == {"actual_units": 0}


def test_aggregate_transcriptions_stitches_ordered_text():
    first = ChunkTranscription(
        chunk=AudioChunk(1, Path("b.mp3"), 10, 20, 10, True),
        text="world",
        actual_units=3,
        job_id="job-b",
        work_id="work-b",
        raw_responses={"b": True},
    )
    second = ChunkTranscription(
        chunk=AudioChunk(0, Path("a.mp3"), 0, 10, 10, True),
        text="hello",
        actual_units=2,
        job_id="job-a",
        work_id="work-a",
        raw_responses={"a": True},
    )

    aggregate = aggregate_transcriptions([first, second], source_audio_path="/tmp/source.mp3")

    assert aggregate["text"] == "hello world"
    assert aggregate["actual_units"] == 5
    assert aggregate["job_ids"] == ["job-a", "job-b"]
    assert aggregate["work_ids"] == ["work-a", "work-b"]
    assert [chunk["index"] for chunk in aggregate["chunks"]] == [0, 1]
    assert [chunk["audio_path"] for chunk in aggregate["chunks"]] == [
        "/tmp/source.mp3",
        "/tmp/source.mp3",
    ]
    assert [chunk["chunk_file_path"] for chunk in aggregate["chunks"]] == [None, None]
