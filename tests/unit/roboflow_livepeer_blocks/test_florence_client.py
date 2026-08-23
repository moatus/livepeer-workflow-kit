import base64

import pytest

from roboflow_livepeer_blocks.florence_client import (
    COMPAT_LMM_INFER_ENDPOINT,
    DEFAULT_IMAGE_UNDERSTANDING_PROMPT,
    LIVEPEER_CHAT_COMPLETIONS_ENDPOINT,
    PRIMARY_VISION_ANALYZE_ENDPOINT,
    Florence2VisionRunnerClient,
    LivepeerImageUnderstandingClient,
)
from roboflow_livepeer_blocks.vision import Florence2InferenceAnalyzer
from roboflow_livepeer_blocks.providers import CapabilityOffering


TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
GENERIC_VISION_CAPABILITY = "livepeer:image-understanding"
GENERIC_VISION_OFFERING = "catalog-selected-image-understanding"


def write_tiny_raster(tmp_path, name="frame-0.png"):
    image_path = tmp_path / name
    image_path.write_bytes(TINY_PNG_BYTES)
    return image_path


class FakeModulesProvider:
    def __init__(
        self,
        capability=GENERIC_VISION_CAPABILITY,
        offering=GENERIC_VISION_OFFERING,
    ):
        self.capability = capability
        self.offering = offering
        self.requests = []

    def choose_image_understanding(self, *, capability=None, offering=None):
        self.requests.append({"capability": capability, "offering": offering})
        return CapabilityOffering(
            capability=self.capability,
            offering=self.offering,
            work_unit="request",
            price_per_work_unit_wei="1",
            extra={
                "interaction_mode": "http-reqresp@v0",
                "input_modalities": ["text", "image"],
                "task": "analyze",
            },
        )


class FakeResponse:
    def __init__(self, status_code, body, headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        self.text = str(body)

    def json(self):
        return self._body


class FakeHttpClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def post(self, url, data=None, files=None, json=None, headers=None, timeout=None):
        self.requests.append(
            {
                "url": url,
                "data": data,
                "files": files,
                "json": json,
                "headers": headers,
                "timeout": timeout,
            }
        )
        return self.responses.pop(0)


def test_self_hosted_florence_client_posts_primary_v1_vision_analyze_endpoint(tmp_path):
    image_path = tmp_path / "frame.jpg"
    image_path.write_bytes(b"jpg")
    http_client = FakeHttpClient(
        [
            FakeResponse(200, {"results": [{"caption": "a slide"}]}),
            FakeResponse(200, {"results": [{"detailed_caption": "a slide with a roadmap"}]}),
            FakeResponse(200, {"results": [{"ocr_text": "Roadmap"}]}),
            FakeResponse(200, {"results": [{"response": "presentation content"}]}),
        ]
    )
    client = Florence2VisionRunnerClient(
        base_url="http://florence2-runner:8080",
        http_client=http_client,
    )

    result = client.analyze_image(
        image_path=str(image_path),
        model_id="florence-2-large",
        meeting_context_prompt="Separate meeting UI from content.",
    )

    assert http_client.requests[0]["url"] == "http://florence2-runner:8080/v1/vision/analyze"
    assert http_client.requests[0]["json"]["model"] == "florence-2-large"
    assert http_client.requests[0]["json"]["model_id"] == "florence-2-large"
    assert http_client.requests[0]["json"]["task"] == "caption"
    assert http_client.requests[0]["json"]["input"]["type"] == "image_base64"
    assert result["caption"] == "a slide"
    assert result["detailed_caption"] == "a slide with a roadmap"
    assert result["ocr_text"] == "Roadmap"
    assert result["meeting_context"]["text"] == "presentation content"
    assert result["api_endpoint"] == PRIMARY_VISION_ANALYZE_ENDPOINT


def test_self_hosted_florence_client_preserves_runner_usage(tmp_path):
    image_path = write_tiny_raster(tmp_path)
    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "response": "a red square",
                    "usage": {"images": 1, "work_units": 1},
                },
                headers={"X-Livepeer-Work-Units": "1"},
            )
        ]
    )
    client = LivepeerImageUnderstandingClient(
        base_url="http://runner",
        http_client=http_client,
        max_total_units=1,
    )

    result = client.analyze_image(image_path=str(image_path))

    assert result["caption"] == "a red square"
    assert result["usage"] == {
        "provider": "self_hosted_runner",
        "images": 1,
        "work_units": 1,
        "operations": 1,
    }
    assert client.last_usage == result["usage"]


def test_self_hosted_florence_client_falls_back_to_legacy_infer_lmm(tmp_path):
    image_path = tmp_path / "frame.jpg"
    image_path.write_bytes(b"jpg")
    http_client = FakeHttpClient(
        [
            FakeResponse(404, {"detail": "not found"}),
            FakeResponse(200, {"caption": "a dashboard"}),
            FakeResponse(404, {"detail": "not found"}),
            FakeResponse(200, {"detailed_caption": "a dashboard with charts"}),
            FakeResponse(404, {"detail": "not found"}),
            FakeResponse(200, {"ocr_text": "Revenue"}),
        ]
    )
    client = Florence2VisionRunnerClient(base_url="http://runner", http_client=http_client)

    result = client.analyze_image(image_path=str(image_path), model_id="florence-2-large")

    assert [request["url"] for request in http_client.requests] == [
        "http://runner/v1/vision/analyze",
        "http://runner/infer/lmm",
        "http://runner/v1/vision/analyze",
        "http://runner/infer/lmm",
        "http://runner/v1/vision/analyze",
        "http://runner/infer/lmm",
    ]
    assert result["caption"] == "a dashboard"
    assert result["detailed_caption"] == "a dashboard with charts"
    assert result["ocr_text"] == "Revenue"
    assert result["api_endpoint"] == COMPAT_LMM_INFER_ENDPOINT


def test_paid_image_understanding_uses_one_catalog_selected_job_and_raster(tmp_path):
    image_path = write_tiny_raster(tmp_path)
    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "job_id": "vision-job-1",
                    "work_id": "vision-work-1",
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/1/settle",
                },
            ),
            FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "content": "A slide with quarterly metrics and Revenue."
                            }
                        }
                    ]
                },
                headers={"X-Livepeer-Work-Units": "1"},
            ),
            FakeResponse(200, {"ok": True}),
        ]
    )
    modules_provider = FakeModulesProvider()
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        use_livepeer_gateway=True,
        http_client=http_client,
        modules_provider=modules_provider,
    )

    result = client.analyze_image(image_path=str(image_path))

    assert [request["url"] for request in http_client.requests] == [
        "https://loc.example/v1/jobs",
        "https://broker.example/v1/cap",
        "https://loc.example/v1/jobs/1/settle",
    ]
    assert modules_provider.requests == [{"capability": None, "offering": None}]
    assert http_client.requests[0]["json"] == {
        "capability": GENERIC_VISION_CAPABILITY,
        "offering": GENERIC_VISION_OFFERING,
        "estimated_units": 1,
        "max_total_units": 1,
    }
    broker_payload = http_client.requests[1]["json"]
    assert "task" not in broker_payload
    assert "input" not in broker_payload
    assert broker_payload["model"] == GENERIC_VISION_OFFERING
    assert broker_payload["messages"][0]["role"] == "user"
    assert broker_payload["messages"][0]["content"][0] == {
        "type": "text",
        "text": DEFAULT_IMAGE_UNDERSTANDING_PROMPT,
    }
    image_parts = [
        part
        for part in broker_payload["messages"][0]["content"]
        if part["type"] == "image_url"
    ]
    assert len(image_parts) == 1
    assert image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert all(request["files"] is None for request in http_client.requests)
    assert result["caption"] == "A slide with quarterly metrics and Revenue."
    assert result["api_endpoint"] == LIVEPEER_CHAT_COMPLETIONS_ENDPOINT
    assert result["model_input_kind"] == "image"
    assert result["video_uploaded_to_model"] is False
    assert result["model_input_width"] == 1
    assert result["model_input_height"] == 1
    assert result["model_input_bytes"] == len(TINY_PNG_BYTES)
    assert result["usage"]["actual_units"] == 1
    assert result["usage"]["max_total_units"] == 1
    assert result["usage"]["remaining_units"] == 0
    assert result["usage"]["jobs_opened"] == 1
    assert result["usage"]["job_ids"] == ["vision-job-1"]
    assert result["usage"]["work_ids"] == ["vision-work-1"]
    assert result["usage"]["request_id"]
    assert set(result["usage"]["lifecycle_response_sha256"]) == {
        "open_job",
        "inference",
        "settlement",
    }
    assert all(
        len(value) == 64
        for value in result["usage"]["lifecycle_response_sha256"].values()
    )
    assert result["usage"]["model_input_kind"] == "image"
    assert result["usage"]["video_uploaded_to_model"] is False
    assert result["usage"]["catalog_selection"] == {
        "catalog_compatibility_verified": True,
        "catalog_selection_method": (
            "livepeer_modules.choose_image_understanding"
        ),
        "interaction_mode": "http-reqresp@v0",
        "accepts_image_input": True,
        "image_generation": False,
        "text_only": False,
        "selected_capability": GENERIC_VISION_CAPABILITY,
        "selected_offering": GENERIC_VISION_OFFERING,
    }


def test_paid_client_reuses_preselected_offering_without_catalog_refetch(tmp_path):
    image_path = write_tiny_raster(tmp_path)
    selected = FakeModulesProvider().choose_image_understanding()
    modules_provider = FakeModulesProvider()
    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "job_id": "vision-job-1",
                    "work_id": "vision-work-1",
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/1/settle",
                },
            ),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "one image"}}]},
                headers={"X-Livepeer-Work-Units": "1"},
            ),
            FakeResponse(200, {"ok": True}),
        ]
    )
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        capability=selected.capability,
        offering=selected.offering,
        use_livepeer_gateway=True,
        http_client=http_client,
        modules_provider=modules_provider,
        selected_offering=selected,
    )

    result = client.analyze_image(image_path=str(image_path))

    assert modules_provider.requests == []
    assert result["usage"]["catalog_compatibility_verified"] is True
    assert result["usage"]["catalog_selection"]["selected_offering"] == (
        GENERIC_VISION_OFFERING
    )


def test_paid_image_understanding_cached_client_allows_sequential_invocations(
    tmp_path,
):
    first_image = write_tiny_raster(tmp_path, "frame-1.png")
    second_image = write_tiny_raster(tmp_path, "frame-2.png")
    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "job_id": "vision-job-1",
                    "work_id": "vision-work-1",
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/vision-job-1/settle",
                },
            ),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "first frame"}}]},
                headers={"X-Livepeer-Work-Units": "1"},
            ),
            FakeResponse(200, {"ok": True}),
            FakeResponse(
                200,
                {
                    "job_id": "vision-job-2",
                    "work_id": "vision-work-2",
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/vision-job-2/settle",
                },
            ),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "second frame"}}]},
                headers={"X-Livepeer-Work-Units": "1"},
            ),
            FakeResponse(200, {"ok": True}),
        ]
    )
    modules_provider = FakeModulesProvider()
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        use_livepeer_gateway=True,
        http_client=http_client,
        modules_provider=modules_provider,
    )

    first = client.analyze_image(
        image_path=str(first_image),
        timeout_seconds=1.25,
        max_total_units=1,
    )
    second = client.analyze_image(
        image_path=str(second_image),
        timeout_seconds=2.5,
        max_total_units=1,
    )

    assert first["caption"] == "first frame"
    assert second["caption"] == "second frame"
    assert modules_provider.requests == [{"capability": None, "offering": None}]
    assert [request["json"]["max_total_units"] for request in http_client.requests[::3]] == [
        1,
        1,
    ]
    assert [request["timeout"] for request in http_client.requests] == [
        1.25,
        1.25,
        1.25,
        2.5,
        2.5,
        2.5,
    ]
    assert first["usage"]["job_ids"] == ["vision-job-1"]
    assert second["usage"]["job_ids"] == ["vision-job-2"]


def test_paid_image_understanding_callback_reports_one_bounded_job(tmp_path):
    image_path = write_tiny_raster(tmp_path)
    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "job_id": "vision-job-1",
                    "work_id": "vision-work-1",
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/vision-job-1/settle",
                },
            ),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "a detailed scene"}}]},
                headers={"X-Livepeer-Work-Units": "1"},
            ),
            FakeResponse(200, {"ok": True}),
        ]
    )
    opened = []
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        use_livepeer_gateway=True,
        http_client=http_client,
        max_total_units=1,
        job_open_callback=lambda metadata: opened.append(metadata),
        modules_provider=FakeModulesProvider(),
    )

    result = client.analyze_image(image_path=str(image_path))

    assert [request["url"] for request in http_client.requests] == [
        "https://loc.example/v1/jobs",
        "https://broker.example/v1/cap",
        "https://loc.example/v1/jobs/vision-job-1/settle",
    ]
    assert http_client.requests[0]["json"]["max_total_units"] == 1
    assert opened[0]["job_id"] == "vision-job-1"
    assert "payment_envelope" not in opened[0]
    assert result["usage"]["jobs_opened"] == 1
    assert result["usage"]["actual_units"] == 1
    assert result["video_uploaded_to_model"] is False


def test_paid_image_understanding_uses_one_openai_style_multimodal_payload(tmp_path):
    image_path = write_tiny_raster(tmp_path)

    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/1/settle",
                },
            ),
            FakeResponse(
                200,
                {"choices": [{"message": {"content": "a slide with metrics"}}]},
                headers={"X-Livepeer-Work-Units": "1"},
            ),
            FakeResponse(200, {"ok": True}),
        ]
    )
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        use_livepeer_gateway=True,
        http_client=http_client,
        modules_provider=FakeModulesProvider(),
    )

    result = client.analyze_image(image_path=str(image_path))

    urls = [request["url"] for request in http_client.requests]
    assert "" not in urls
    assert urls.count("https://broker.example/v1/cap") == 1
    assert all(not url.endswith("/infer/lmm") for url in urls)
    content = http_client.requests[1]["json"]["messages"][0]["content"]
    assert [part["type"] for part in content] == ["text", "image_url"]
    assert content[0]["text"] == DEFAULT_IMAGE_UNDERSTANDING_PROMPT
    assert result["caption"] == "a slide with metrics"
    assert result["api_endpoint"] == LIVEPEER_CHAT_COMPLETIONS_ENDPOINT
    assert result["usage"]["jobs_opened"] == 1
    assert result["usage"]["actual_units"] == 1
    assert result["video_uploaded_to_model"] is False


def test_paid_image_understanding_does_not_fallback_after_broker_404(tmp_path):
    image_path = write_tiny_raster(tmp_path)
    http_client = FakeHttpClient(
        [
            FakeResponse(
                200,
                {
                    "broker_url": "https://broker.example",
                    "payment_envelope": {"test": True},
                    "mode": "http-reqresp@v0",
                    "settle_endpoint": "/v1/jobs/1/settle",
                },
            ),
            FakeResponse(404, {"error": "NO_ROUTE_AVAILABLE"}),
            FakeResponse(200, {"ok": True}),
        ]
    )
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        use_livepeer_gateway=True,
        http_client=http_client,
        modules_provider=FakeModulesProvider(),
    )

    with pytest.raises(RuntimeError, match="NO_ROUTE_AVAILABLE"):
        client.analyze_image(image_path=str(image_path))

    assert [request["url"] for request in http_client.requests] == [
        "https://loc.example/v1/jobs",
        "https://broker.example/v1/cap",
        "https://loc.example/v1/jobs/1/settle",
    ]
    assert http_client.requests[0]["json"]["capability"] == GENERIC_VISION_CAPABILITY
    assert (
        http_client.requests[1]["json"]["messages"][0]["content"][0]["text"]
        == DEFAULT_IMAGE_UNDERSTANDING_PROMPT
    )


def test_paid_image_understanding_requires_credentials_before_any_request(tmp_path):
    image_path = write_tiny_raster(tmp_path)
    http_client = FakeHttpClient([])
    client = LivepeerImageUnderstandingClient(
        livepeer_api_key="",
        livepeer_base_url="https://loc.example",
        use_livepeer_gateway=True,
        http_client=http_client,
    )

    with pytest.raises(ValueError, match="LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"):
        client.analyze_image(image_path=str(image_path))

    assert http_client.requests == []


def test_self_hosted_florence_analyzer_keeps_legacy_multitask_compatibility():
    calls = []

    class FakeRemoteClient:
        def __init__(self, base_url, **kwargs):
            self.base_url = base_url
            self.kwargs = kwargs

        def analyze_image(self, **kwargs):
            calls.append({"base_url": self.base_url, "kwargs": self.kwargs, **kwargs})
            return {
                "caption": "remote caption",
                "detailed_caption": "remote details",
                "ocr_text": "remote text",
                "meeting_context": {"text": "remote context"},
            }

    analyzer = Florence2InferenceAnalyzer(
        model_id="florence-2-large",
        vision_backend="remote",
        runner_url="http://remote-runner",
        livepeer_api_key="",
        remote_client_cls=FakeRemoteClient,
    )

    result = analyzer.analyze_image("/tmp/frame.jpg", meeting_context_prompt="context prompt")

    assert calls == [
        {
            "base_url": "http://remote-runner",
            "kwargs": {
                "livepeer_api_key": "",
                "livepeer_base_url": "https://loc.cloudspe.com",
                "capability": "",
                "offering": "",
                "use_livepeer_gateway": False,
                "max_total_units": 3,
                "job_open_callback": None,
            },
            "image_path": "/tmp/frame.jpg",
            "model_id": "florence-2-large",
            "meeting_context_prompt": "context prompt",
            "tasks": ("<CAPTION>", "<DETAILED_CAPTION>", "<OCR>"),
        }
    ]
    assert result["caption"] == "remote caption"


def test_legacy_analyzer_can_delegate_one_generic_paid_image_operation():
    calls = []

    class FakeRemoteClient:
        def __init__(self, base_url, **kwargs):
            self.base_url = base_url
            self.kwargs = kwargs

        def analyze_image(self, **kwargs):
            calls.append({"base_url": self.base_url, "kwargs": self.kwargs, **kwargs})
            return {
                "caption": "brokered caption",
                "detailed_caption": "brokered details",
                "ocr_text": "brokered text",
                "meeting_context": {"text": ""},
            }

    analyzer = Florence2InferenceAnalyzer(
        model_id="",
        vision_backend="livepeer_remote",
        runner_url="",
        livepeer_api_key="lp-key",
        livepeer_base_url="https://loc.example",
        livepeer_capability=GENERIC_VISION_CAPABILITY,
        livepeer_offering=GENERIC_VISION_OFFERING,
        max_total_units=1,
        remote_client_cls=FakeRemoteClient,
    )

    result = analyzer.analyze_image(
        "/tmp/frame.png",
        tasks=(DEFAULT_IMAGE_UNDERSTANDING_PROMPT,),
    )

    assert len(calls) == 1
    assert calls[0]["kwargs"] == {
        "livepeer_api_key": "lp-key",
        "livepeer_base_url": "https://loc.example",
        "capability": GENERIC_VISION_CAPABILITY,
        "offering": GENERIC_VISION_OFFERING,
        "use_livepeer_gateway": True,
        "max_total_units": 1,
        "job_open_callback": None,
    }
    assert calls[0]["image_path"] == "/tmp/frame.png"
    assert calls[0]["model_id"] == ""
    assert calls[0]["meeting_context_prompt"] == ""
    assert calls[0]["tasks"] == (DEFAULT_IMAGE_UNDERSTANDING_PROMPT,)
    assert result["caption"] == "brokered caption"
