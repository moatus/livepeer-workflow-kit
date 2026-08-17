import json
from pathlib import Path

import pytest

from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
    CapabilityProviderError,
    CapabilityRegistry,
    ChatRankingCapabilityAdapter,
    EndpointProvider,
    ExistingClientEndpointTransport,
)
from roboflow_livepeer_blocks.audio import AudioChunk
from roboflow_livepeer_blocks.chat_ranking_client import (
    ChatRankingResponseError,
    LivepeerChatRankingClient,
)
from roboflow_livepeer_blocks.client import (
    ChunkTranscription,
    LivepeerOpenClearinghouseClient,
    aggregate_transcriptions,
)
from roboflow_livepeer_blocks.loc_jobs import execute_paid_job
from roboflow_livepeer_blocks.providers import (
    CapabilityCatalog,
    CapabilityOffering,
    LivepeerModulesProvider,
    ProviderConfigurationError,
    is_image_understanding_offering,
)


class FakeResponse:
    def __init__(self, body, *, status_code=200, headers=None):
        self._body = body
        self.status_code = status_code
        self.headers = headers or {}
        self.text = str(body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


@pytest.mark.parametrize(
    ("metadata_key", "metadata_value"),
    [
        ("input_modalities", "text,image"),
        ("input_modalities", "text image"),
        ("input_content_types", "image/jpeg"),
        ("input_modalities", ["text", "image"]),
    ],
)
def test_image_understanding_accepts_explicit_string_modalities(
    metadata_key,
    metadata_value,
):
    offering = CapabilityOffering(
        capability="openai:chat-completions",
        offering="multimodal-chat",
        work_unit="tokens",
        price_per_work_unit_wei="1",
        extra={
            "interaction_mode": "http-reqresp@v0",
            metadata_key: metadata_value,
            "task": "analyze",
        },
    )

    assert is_image_understanding_offering(offering) is True


@pytest.mark.parametrize(
    "offering",
    [
        CapabilityOffering(
            capability="openai:chat-completions",
            offering="qwen-text",
            work_unit="tokens",
            price_per_work_unit_wei="1",
            extra={
                "interaction_mode": "http-reqresp@v0",
                "input_modalities": "text",
                "task": "analyze",
            },
        ),
        CapabilityOffering(
            capability="image-generation",
            offering="flux-dev",
            work_unit="image",
            price_per_work_unit_wei="1",
            extra={
                "interaction_mode": "http-reqresp@v0",
                "input_content_types": "image/jpeg",
                "task": "analyze",
            },
        ),
        CapabilityOffering(
            capability="openai:vision",
            offering="ambiguous-vision",
            work_unit="image",
            price_per_work_unit_wei="1",
            extra={
                "interaction_mode": "http-reqresp@v0",
                "image": "maybe",
                "task": "analyze",
            },
        ),
        CapabilityOffering(
            capability="openai:vision",
            offering="disabled-vision",
            work_unit="image",
            price_per_work_unit_wei="1",
            extra={
                "interaction_mode": "http-reqresp@v0",
                "image": "false",
                "task": "analyze",
            },
        ),
    ],
)
def test_image_understanding_rejects_text_only_and_generation(offering):
    assert is_image_understanding_offering(offering) is False


class PaidJobHttpClient:
    def __init__(self, broker_body, *, actual_units=7):
        self.broker_body = broker_body
        self.actual_units = actual_units
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith("/v1/jobs"):
            return FakeResponse(
                {
                    "job_id": "job-1",
                    "work_id": "work-1",
                    "broker_url": "https://broker.example",
                    "mode": "handoff",
                    "payment_envelope": {"authorization": "payment"},
                    "settle_endpoint": "/v1/jobs/job-1/settle",
                }
            )
        if url == "https://broker.example/v1/cap":
            return FakeResponse(
                self.broker_body,
                headers={"Livepeer-Work-Units": str(self.actual_units)},
            )
        if url.endswith("/settle"):
            return FakeResponse({"ok": True})
        raise AssertionError(url)


def _chunk(index, start, end):
    return AudioChunk(
        index=index,
        path=Path(f"chunk-{index}.wav"),
        start_seconds=start,
        end_seconds=end,
        duration_seconds=end - start,
        temporary=True,
    )


def test_transcription_aggregation_offsets_only_model_returned_timestamps():
    first = ChunkTranscription(
        chunk=_chunk(0, 0.0, 10.0),
        text="hello",
        actual_units=10,
        job_id="job-0",
        work_id="work-0",
        raw_responses={},
        segments=({"start": 1.0, "end": 2.0, "text": "hello"},),
        words=({"start": 1.1, "end": 1.5, "word": "hello"},),
    )
    second = ChunkTranscription(
        chunk=_chunk(1, 10.0, 20.0),
        text="world",
        actual_units=10,
        job_id="job-1",
        work_id="work-1",
        raw_responses={},
        segments=({"start": 0.25, "end": 1.0, "text": "world"},),
        words=({"start": 0.25, "end": 0.75, "word": "world"},),
    )

    result = aggregate_transcriptions([second, first])

    assert [(item["start"], item["end"]) for item in result["segments"]] == [
        (1.0, 2.0),
        (10.25, 11.0),
    ]
    assert [(item["start"], item["end"]) for item in result["words"]] == [
        (1.1, 1.5),
        (10.25, 10.75),
    ]
    assert all(item["timestamp_source"] == "model" for item in result["words"])
    assert result["words"][1]["chunk_start"] == 0.25
    assert result["word_timestamps_available"] is True


def test_transcription_without_model_words_never_synthesizes_word_timestamps():
    result = aggregate_transcriptions(
        [
            ChunkTranscription(
                chunk=_chunk(0, 0.0, 10.0),
                text="model returned text only",
                actual_units=1,
                job_id="job-0",
                work_id="work-0",
                raw_responses={},
            )
        ]
    )

    assert result["words"] == []
    assert result["word_timestamps_available"] is False
    assert result["chunks"][0]["words"] == []


def test_transcribe_chunk_normalizes_nested_diarization_and_requests_words(tmp_path):
    audio = tmp_path / "chunk.wav"
    audio.write_bytes(b"wav")
    http = PaidJobHttpClient(
        {
            "text": "hello",
            "diarization": {
                "segments": [{"start": 0, "end": 1, "text": "hello"}],
                "words": [{"start": 0.1, "end": 0.6, "word": "hello"}],
            },
        }
    )
    client = LivepeerOpenClearinghouseClient(api_key="key", http_client=http)

    result = client.transcribe_chunk(
        AudioChunk(0, audio, 0, 2, 2, False),
        response_format="verbose_json",
    )

    assert result.words[0]["word"] == "hello"
    broker_form = http.calls[1][1]["data"]
    assert broker_form["response_format"] == "verbose_json"
    assert broker_form["timestamp_granularities[]"] == ["segment", "word"]


@pytest.mark.parametrize(
    "words,error",
    [
        (
            [
                {"start": 0.5, "end": 0.8, "word": "later"},
                {"start": 0.1, "end": 0.2, "word": "earlier"},
            ],
            "not monotonic",
        ),
        ([{"start": 0.5, "end": 2.1, "word": "outside"}], "outside the chunk"),
        ([{"start": 0.5, "word": "missing end"}], "finite number"),
    ],
)
def test_transcribe_chunk_rejects_malformed_model_word_timestamps(
    tmp_path,
    words,
    error,
):
    audio = tmp_path / "chunk.wav"
    audio.write_bytes(b"wav")
    http = PaidJobHttpClient({"text": "bad", "words": words})
    client = LivepeerOpenClearinghouseClient(api_key="key", http_client=http)

    with pytest.raises(RuntimeError, match=error):
        client.transcribe_chunk(AudioChunk(0, audio, 0, 2, 2, False))

    assert http.calls[-1][0].endswith("/settle")


class FakeModulesProvider:
    base_url = "https://loc.example"
    api_key = "key"

    def __init__(self):
        self.choose_calls = []
        self.route_calls = []

    def choose_chat_completion(self, *, offering=None, streaming=False):
        self.choose_calls.append((offering, streaming))
        return CapabilityOffering(
            capability="openai:chat-completions",
            offering=offering or "dynamic-qwen",
            work_unit="tokens",
            price_per_work_unit_wei="1",
            extra={
                "interaction_mode": "http-reqresp@v0",
                "backend_model": "Qwen/Test",
            },
        )

    def require_route(self, offering):
        self.route_calls.append(offering)
        return {"worker_url": "https://worker.example"}


def _ranking_body(content):
    return {
        "choices": [{"message": {"content": json.dumps(content)}}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }


def _candidates():
    return [
        {"candidate_id": "a", "start": 1, "end": 11, "text": "first"},
        {"candidate_id": "b", "start": 20, "end": 30, "text": "second"},
    ]


def test_qwen_ranking_is_dynamically_discovered_bounded_and_schema_constrained():
    provider = FakeModulesProvider()
    http = PaidJobHttpClient(
        _ranking_body(
            {
                "ranked_moments": [
                    {
                        "candidate_id": "b",
                        "score": 0.9,
                        "title": "The payoff",
                        "reason": "strong hook",
                    },
                    {
                        "candidate_id": "a",
                        "score": 0.7,
                        "title": "The setup",
                        "reason": "clear payoff",
                    },
                ]
            }
        ),
        actual_units=30,
    )
    client = LivepeerChatRankingClient(
        modules_provider=provider,
        http_client=http,
    )

    result = client.rank_moments(
        _candidates(),
        provider="endpoint",
        max_total_units=512,
        max_output_moments=2,
    )

    assert provider.choose_calls == [(None, False)]
    assert provider.route_calls[0].offering == "dynamic-qwen"
    assert result["offering"] == "dynamic-qwen"
    assert result["actual_units"] == 30
    assert result["ranked_moments"][0] == {
        "candidate_id": "b",
        "score": 0.9,
        "title": "The payoff",
        "reason": "strong hook",
        "start": 20.0,
        "end": 30.0,
        "text": "second",
    }
    open_payload = http.calls[0][1]["json"]
    assert open_payload["max_total_units"] == 512
    assert 0 < open_payload["estimated_units"] <= 512
    assert open_payload["offering"] == "dynamic-qwen"
    broker_payload = http.calls[1][1]["json"]
    assert broker_payload["response_format"]["json_schema"]["strict"] is True
    assert (
        broker_payload["response_format"]["json_schema"]["schema"]["properties"][
            "ranked_moments"
        ]["maxItems"]
        == 2
    )
    assert http.calls[-1][1]["json"] == {"actual_units": 30}


@pytest.mark.parametrize(
    "content,error",
    [
        (
            {
                "ranked_moments": [
                    {
                        "candidate_id": "a",
                        "score": 1.1,
                        "title": "Invalid",
                        "reason": "invalid",
                    }
                ]
            },
            "outside",
        ),
        (
            {
                "ranked_moments": [
                    {
                        "candidate_id": "unknown",
                        "score": 0.8,
                        "title": "Invalid",
                        "reason": "invalid",
                    }
                ]
            },
            "unknown candidate",
        ),
        (
            {
                "ranked_moments": [
                    {
                        "candidate_id": "a",
                        "score": 0.5,
                        "title": "Lower",
                        "reason": "lower",
                    },
                    {
                        "candidate_id": "b",
                        "score": 0.7,
                        "title": "Higher",
                        "reason": "higher",
                    },
                ]
            },
            "not descending",
        ),
        (
            {
                "ranked_moments": [
                    {"candidate_id": "a", "score": 0.8, "reason": "missing title"}
                ]
            },
            "strict schema",
        ),
        (
            {
                "ranked_moments": [
                    {
                        "candidate_id": "a",
                        "score": 0.8,
                        "title": "x" * 161,
                        "reason": "too long",
                    }
                ]
            },
            "title is invalid",
        ),
    ],
)
def test_qwen_ranking_rejects_malformed_or_out_of_range_output(content, error):
    http = PaidJobHttpClient(_ranking_body(content), actual_units=10)
    client = LivepeerChatRankingClient(
        modules_provider=FakeModulesProvider(),
        http_client=http,
    )

    with pytest.raises(ChatRankingResponseError, match=error):
        client.rank_moments(
            _candidates(),
            provider="endpoint",
            max_total_units=512,
            max_output_moments=2,
            max_tokens=64,
        )

    assert http.calls[-1][0].endswith("/settle")


def test_qwen_ranking_requires_explicit_endpoint_provider_without_network_calls():
    http = PaidJobHttpClient(_ranking_body({"ranked_moments": []}))
    client = LivepeerChatRankingClient(
        modules_provider=FakeModulesProvider(),
        http_client=http,
    )

    with pytest.raises(ProviderConfigurationError, match="no fallback"):
        client.rank_moments(
            _candidates(),
            provider="gateway_sdk",
            max_total_units=64,
        )

    assert http.calls == []


def test_qwen_ranking_rejects_a_token_cap_below_prompt_plus_output_bound():
    provider = FakeModulesProvider()
    http = PaidJobHttpClient(_ranking_body({"ranked_moments": []}))
    client = LivepeerChatRankingClient(
        modules_provider=provider,
        http_client=http,
    )

    with pytest.raises(ValueError, match="prompt plus max_tokens"):
        client.rank_moments(
            _candidates(),
            provider="endpoint",
            max_total_units=128,
        )

    assert provider.choose_calls == []
    assert http.calls == []


def test_provider_discovers_non_streaming_qwen_without_hardcoded_model(monkeypatch):
    raw = json.loads(
        Path("tests/fixtures/loc-capabilities-2026-07-19.sanitized.json").read_text()
    )
    provider = LivepeerModulesProvider(base_url="https://loc.example", api_key="key")
    monkeypatch.setattr(
        provider,
        "discover",
        lambda: CapabilityCatalog(provider_name=provider.name, raw=raw),
    )

    selected = provider.choose_chat_completion(streaming=False)

    assert selected.capability == "openai:chat-completions"
    assert "qwen" in selected.offering.lower()
    assert selected.interaction_mode == "http-reqresp@v0"


def test_shared_chat_adapter_requires_provider_and_preserves_no_fallback():
    class RankClient:
        def rank_moments(self, **kwargs):
            assert kwargs["provider"] == "endpoint"
            return {"ranked_moments": [], "actual_units": 1}

    entry = CapabilityManifestEntry(
        capability="openai:chat-completions",
        offering="dynamic-qwen",
        tasks=("chat",),
        providers=("endpoint",),
        sources=("test",),
        configured=True,
        provider_availability={"endpoint": True},
    )
    adapter = ChatRankingCapabilityAdapter(
        registry=CapabilityRegistry((entry,)),
        providers={
            "endpoint": EndpointProvider(
                ExistingClientEndpointTransport({"rank_moments": RankClient()})
            )
        },
    )

    with pytest.raises(CapabilityProviderError, match="explicit provider"):
        adapter.call({"candidates": [], "max_total_units": 1})
    result = adapter.call(
        {"candidates": [], "max_total_units": 1},
        provider="endpoint",
    )
    assert result["provider"] == "endpoint"
    assert result["data"]["ranked_moments"] == []


def test_paid_job_persists_open_metadata_before_broker_and_redacts_payment():
    http = PaidJobHttpClient({"ok": True}, actual_units=1)
    ordering = []

    def on_open(metadata):
        ordering.append(("open", dict(metadata)))

    def broker_call(url, headers):
        ordering.append(("broker", url))
        return http.post(f"{url}/v1/cap", headers=headers, json={})

    result = execute_paid_job(
        http_client=http,
        base_url="https://loc.example",
        api_key="secret-api-key",
        capability="openai:vision",
        offering="florence-2",
        estimated_units=1,
        max_total_units=1,
        broker_call=broker_call,
        on_open=on_open,
    )

    assert [item[0] for item in ordering] == ["open", "broker"]
    assert ordering[0][1]["job_id"] == "job-1"
    serialized = json.dumps(result.raw_responses)
    assert "payment_envelope" not in serialized
    assert "authorization" not in serialized
    assert "secret-api-key" not in serialized


def test_paid_job_broker_timeout_attempts_zero_settlement_and_preserves_timeout():
    http = PaidJobHttpClient({"unused": True})

    def broker_call(_url, _headers):
        raise TimeoutError("broker timed out")

    with pytest.raises(TimeoutError, match="broker timed out"):
        execute_paid_job(
            http_client=http,
            base_url="https://loc.example",
            api_key="key",
            capability="openai:vision",
            offering="florence-2",
            estimated_units=1,
            max_total_units=1,
            broker_call=broker_call,
        )

    assert http.calls[-1][0].endswith("/settle")
    assert http.calls[-1][1]["json"] == {"actual_units": 0}


def test_paid_job_settlement_failure_does_not_mask_broker_timeout():
    class SettlementFailureClient(PaidJobHttpClient):
        def post(self, url, **kwargs):
            if url.endswith("/settle"):
                self.calls.append((url, kwargs))
                return FakeResponse({"error": "settlement unavailable"}, status_code=503)
            return super().post(url, **kwargs)

    http = SettlementFailureClient({"unused": True})

    with pytest.raises(TimeoutError, match="original broker timeout"):
        execute_paid_job(
            http_client=http,
            base_url="https://loc.example",
            api_key="key",
            capability="openai:vision",
            offering="florence-2",
            estimated_units=1,
            max_total_units=1,
            broker_call=lambda _url, _headers: (_ for _ in ()).throw(
                TimeoutError("original broker timeout")
            ),
        )

    assert http.calls[-1][0].endswith("/settle")
