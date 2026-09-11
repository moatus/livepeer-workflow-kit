"""Exact bounded endpoint path for the advertised FLUX.1-dev offering."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli, runtime as runtime_module, workflow_executor
from livepeer_roboflow.capabilities.bundles import (
    ENDPOINT_PAID_JSON_APPLICATION_CLIENT,
    capability_bundle_for_block,
    validate_bundle_profile_declarations,
)
from livepeer_roboflow.capabilities.image_promotions import (
    IMAGE_TEXT_TO_IMAGE_APPLICATION,
    IMAGE_TEXT_TO_IMAGE_CAPABILITY,
    IMAGE_TEXT_TO_IMAGE_MODEL,
    TextToImageDriver,
)
from livepeer_roboflow.endpoint_paid_json import EndpointPaidJSONApplicationClient
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from roboflow_livepeer_blocks import load_blocks
from roboflow_livepeer_blocks.image_promotions import (
    IMAGE_TEXT_TO_IMAGE_BLOCK_TYPE,
    LivepeerTextToImageManifest,
    LivepeerTextToImageV1,
)
from tests.support.paths import repo_root


ROOT = repo_root(__file__)


def _png(width: int, height: int, *, padding: int = 0) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x06\x00\x00\x00"
        + (b"x" * padding)
    )


def _encoded_png(width: int, height: int, *, padding: int = 0) -> str:
    return base64.b64encode(_png(width, height, padding=padding)).decode("ascii")


class _EndpointShapeFake:
    def __init__(self, response: Mapping[str, Any]) -> None:
        self.response = dict(response)
        self.calls: list[dict[str, Any]] = []
        self.close_count = 0

    async def execute(self, **kwargs: Any) -> Mapping[str, Any]:
        self.calls.append(dict(kwargs))
        return dict(self.response)

    async def aclose(self) -> None:
        self.close_count += 1


def _carrier(
    *, width: int = 256, height: int = 256, encoded: str | None = None
) -> Mapping[str, Any]:
    return {
        "data": {
            "created": 1_788_264_000,
            "data": [{"b64_json": encoded or _encoded_png(width, height)}],
        },
        "content_type": "application/json",
        "actual_units": 1,
        "job_ids": ["job-safe"],
        "work_ids": ["work-safe"],
    }


def _workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [
            {
                "type": "WorkflowParameter",
                "name": "prompt",
                "default_value": "a red paper circle on white",
            }
        ],
        "steps": [
            {
                "type": IMAGE_TEXT_TO_IMAGE_BLOCK_TYPE,
                "name": "generate",
                "prompt": "$inputs.prompt",
                "width": 256,
                "height": 256,
                "seed": 7,
                "num_inference_steps": 28,
                "guidance_scale": 3.5,
                "num_images_per_prompt": 1,
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "content_type",
                "selector": "$steps.generate.content_type",
            },
            {
                "type": "JsonField",
                "name": "artifacts",
                "selector": "$steps.generate.artifacts",
            },
        ],
    }


def test_flux_bundle_manifest_loader_and_profile_contract() -> None:
    bundle = capability_bundle_for_block(IMAGE_TEXT_TO_IMAGE_BLOCK_TYPE)
    assert bundle is not None
    assert bundle.capability_id == IMAGE_TEXT_TO_IMAGE_CAPABILITY
    assert bundle.providers == ("endpoint",)
    assert bundle.application_client_binding == ENDPOINT_PAID_JSON_APPLICATION_CLIENT
    assert bundle.default_profile().app == IMAGE_TEXT_TO_IMAGE_APPLICATION
    assert LivepeerTextToImageV1 in load_blocks()

    schema = LivepeerTextToImageManifest.model_json_schema()
    properties = schema["properties"]
    assert properties["height"]["default"] == 1024
    assert "provider" not in properties
    assert "offering" not in properties
    assert "application" not in properties
    assert "credentials" not in properties
    assert "artifacts" in {
        output.name for output in LivepeerTextToImageManifest.describe_outputs()
    }

    validate_bundle_profile_declarations(ROOT / "capability-manifests")
    profile = json.loads(
        (
            ROOT
            / "capability-manifests"
            / "image-generation-black-forest-labs-flux.1-dev.interface-profile.json"
        ).read_text(encoding="utf-8")
    )
    assert profile["request"]["path"] == "/v1/images/generations"
    assert profile["networkBinding"]["workUnit"]["name"] == "images"
    assert profile["networkBinding"]["pricePerUnitWei"] == "12177000000000"
    assert profile["verification"] == {
        "status": "verified",
        "verified": "2026-09-01",
    }


def test_flux_driver_emits_exact_openai_request_and_normalizes_png() -> None:
    image = _png(256, 256)
    application = _EndpointShapeFake(_carrier())
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=10,
        application_clients={TextToImageDriver.driver_id: application},
        environ={},
    )
    try:
        result = asyncio.run(
            runtime.execute_capability(
                IMAGE_TEXT_TO_IMAGE_CAPABILITY,
                {
                    "prompt": "red dot",
                    "width": 256,
                    "height": 256,
                    "seed": 7,
                },
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert application.calls == [
        {
            "payload": {
                "model": IMAGE_TEXT_TO_IMAGE_MODEL,
                "prompt": "red dot",
                "n": 1,
                "size": "256x256",
                "response_format": "b64_json",
                "guidance_scale": 3.5,
                "num_inference_steps": 28,
                "seed": 7,
            },
            "timeout_seconds": pytest.approx(10, abs=0.1),
            "max_total_units": 1,
        }
    ]
    artifact = result["data"]["artifacts"][0]
    assert artifact == {
        "kind": "image",
        "content_type": "image/png",
        "sha256": hashlib.sha256(image).hexdigest(),
        "bytes": len(image),
        "width": 256,
        "height": 256,
    }
    assert result["usage"] == {
        "images": 1,
        "requested_images": 1,
        "actual_units": 1,
        "output_pixels": 65_536,
    }
    assert result["provider_metadata"]["provider"] == "endpoint"
    assert result["provider_metadata"]["actual_units"] == 1
    assert result["provider_metadata"]["job_ids"] == ["job-safe"]


def test_flux_executes_through_stock_workflow_with_injected_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = _EndpointShapeFake(_carrier())

    def runtime_factory(**_kwargs: Any) -> Any:
        return runtime_module.create_livepeer_runtime(
            provider="endpoint",
            max_price_wei=None,
            timeout_seconds=10,
            application_clients={TextToImageDriver.driver_id: application},
            environ={},
        )

    monkeypatch.setattr(workflow_executor, "create_cli_livepeer_runtime", runtime_factory)
    result = workflow_executor.run_workflow(
        _workflow(),
        provider="endpoint",
        timeout_seconds="10",
    )

    assert result.outputs[0]["content_type"] == "image/png"
    assert result.outputs[0]["artifacts"][0]["width"] == 256
    assert application.calls[0]["max_total_units"] == 1
    assert application.close_count == 1


@pytest.mark.parametrize(
    "response",
    [
        {"data": {"created": 1, "data": []}},
        {"data": {"created": 1, "data": [{"b64_json": "not-base64"}]}},
        _carrier(width=128, height=128),
        {"data": {"created": 1, "data": [{"url": "file:///tmp/output.png"}]}},
    ],
)
def test_flux_malformed_results_fail_closed(response: Mapping[str, Any]) -> None:
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=10,
        application_clients={
            TextToImageDriver.driver_id: _EndpointShapeFake(response)
        },
        environ={},
    )
    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            asyncio.run(
                runtime.execute_capability(
                    IMAGE_TEXT_TO_IMAGE_CAPABILITY,
                    {"prompt": "red dot", "width": 256, "height": 256},
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)
    assert exc_info.value.code == "image_text_to_image_response_malformed"


def test_flux_decoded_artifact_bound_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import livepeer_roboflow.capabilities.image_promotions as image_module

    monkeypatch.setattr(image_module, "IMAGE_JSON_MAX_OUTPUT_BYTES", 32)
    application = _EndpointShapeFake(
        _carrier(encoded=_encoded_png(256, 256, padding=64))
    )
    runtime = runtime_module.create_livepeer_runtime(
        provider="endpoint",
        max_price_wei=None,
        timeout_seconds=10,
        application_clients={TextToImageDriver.driver_id: application},
        environ={},
    )
    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            asyncio.run(
                runtime.execute_capability(
                    IMAGE_TEXT_TO_IMAGE_CAPABILITY,
                    {"prompt": "red dot", "width": 256, "height": 256},
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)
    assert exc_info.value.code == "image_text_to_image_response_malformed"


class _Response:
    def __init__(
        self,
        body: Mapping[str, Any],
        *,
        status_code: int = 200,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self._body = dict(body)
        self.status_code = status_code
        self.headers = dict(headers or {})
        self.content = json.dumps(self._body).encode("utf-8")
        self.text = self.content.decode("utf-8")

    def json(self) -> Mapping[str, Any]:
        return dict(self._body)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _HTTPClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> _Response:
        self.calls.append({"url": url, **kwargs})
        if url.endswith("/v1/jobs"):
            return _Response(
                {
                    "job_id": "job-1",
                    "work_id": "work-1",
                    "broker_url": "https://broker.invalid",
                    "settle_endpoint": "/v1/jobs/job-1/settle",
                    "payment_envelope": {"safe": "fixture"},
                    "mode": "http-reqresp@v0",
                }
            )
        if url == "https://broker.invalid/v1/cap":
            return _Response(
                {"created": 1, "data": [{"b64_json": _encoded_png(256, 256)}]},
                headers={"Livepeer-Work-Units": "1"},
            )
        if url.endswith("/v1/jobs/job-1/settle"):
            return _Response({"ok": True})
        raise AssertionError(url)


def test_endpoint_paid_json_transport_opens_executes_and_settles_one_image() -> None:
    http = _HTTPClient()
    client = EndpointPaidJSONApplicationClient(
        api_key="secret-fixture-key",
        base_url="https://loc.invalid",
        capability="openai:images-generations",
        offering=IMAGE_TEXT_TO_IMAGE_APPLICATION,
        http_client=http,
    )
    payload = {
        "model": IMAGE_TEXT_TO_IMAGE_MODEL,
        "prompt": "red dot",
        "n": 1,
        "size": "256x256",
        "response_format": "b64_json",
    }
    result = asyncio.run(
        client.execute(payload=payload, timeout_seconds=5, max_total_units=1)
    )

    assert [call["url"] for call in http.calls] == [
        "https://loc.invalid/v1/jobs",
        "https://broker.invalid/v1/cap",
        "https://loc.invalid/v1/jobs/job-1/settle",
    ]
    assert http.calls[0]["json"] == {
        "capability": "openai:images-generations",
        "offering": IMAGE_TEXT_TO_IMAGE_APPLICATION,
        "estimated_units": 1,
        "max_total_units": 1,
    }
    assert http.calls[1]["json"] == payload
    assert http.calls[2]["json"] == {"actual_units": 1}
    assert result["actual_units"] == 1
    assert "secret-fixture-key" not in json.dumps(result)


def test_flux_describe_and_static_validate_do_not_construct_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    workflow_path = tmp_path / "flux.json"
    workflow_path.write_text(json.dumps(_workflow()), encoding="utf-8")

    def forbidden_provider(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("static catalog and validation must not construct providers")

    monkeypatch.setattr(
        runtime_module,
        "_endpoint_image_generation_client_from_env",
        forbidden_provider,
    )
    assert cli.main(["describe-block", IMAGE_TEXT_TO_IMAGE_BLOCK_TYPE, "--json"]) == 0
    described = json.loads(capsys.readouterr().out)
    assert described["result"]["block"]["livepeer"]["providers"] == ["endpoint"]

    assert cli.main(["validate", str(workflow_path), "--json"]) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["ok"] is True
