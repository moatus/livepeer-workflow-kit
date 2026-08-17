from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

import jsonschema
import pytest
from pydantic import ValidationError

from roboflow_livepeer_blocks import load_blocks
from roboflow_livepeer_blocks.authoring import (
    STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE,
    WorkflowBuilder,
    load_workflow,
    validate_workflow_dict,
)
from roboflow_livepeer_blocks.storyboard import (
    LivepeerStoryboardContentGenerationV1,
    StoryboardConfigurationError,
    StoryboardEndpointAdapter,
    StoryboardEndpointError,
    StoryboardRecipe,
)


ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "example-workflows" / "storyboard-approved-recipe.json"
CAPABILITY_MANIFEST = (
    ROOT / "capability-manifests" / "storyboard-content-generation.json"
)


def recipe() -> dict[str, Any]:
    return {
        "schema_version": "livepeer.storyboard.recipe.v1",
        "recipe_id": "storyboard.recipe.test.v1",
        "source": "storyboard",
        "title": "Reviewed recipe",
        "style": "Clean editorial composition",
        "delivery_promise": "motion_led",
        "storyboard_project_id": "proj_reviewed",
        "scenes": [
            {"title": "One", "prompt": "A deliberate opening composition."},
            {"title": "Two", "prompt": "A resolved product hero composition."},
        ],
    }


class FakeAdapter:
    def __init__(self, response: Mapping[str, Any]) -> None:
        self.response = dict(response)
        self.calls: list[dict[str, Any]] = []

    def execute(
        self,
        parsed: StoryboardRecipe,
        *,
        wait_for_completion: bool,
        timeout_seconds: int,
        poll_interval_seconds: int,
    ) -> Mapping[str, Any]:
        self.calls.append(
            {
                "recipe": parsed.canonical(),
                "wait_for_completion": wait_for_completion,
                "timeout_seconds": timeout_seconds,
                "poll_interval_seconds": poll_interval_seconds,
            }
        )
        return self.response


def test_recipe_is_strict_and_provider_neutral() -> None:
    parsed = StoryboardRecipe.model_validate(recipe())
    payload = parsed.endpoint_payload()
    assert payload["generation_mode"] == "scenes"
    assert payload["auto_plan"] is False
    assert payload["auto_critique"] is False
    assert "global_model_override" not in payload
    assert "model_override" not in payload["scenes"][0]
    with pytest.raises(ValidationError):
        StoryboardRecipe.model_validate(
            {
                **recipe(),
                "scenes": [
                    {
                        "prompt": "Provider-specific scene",
                        "model_override": "some-provider-model",
                    }
                ],
            }
        )
    with pytest.raises(ValidationError):
        StoryboardRecipe.model_validate({**recipe(), "unreviewed": True})


def test_dry_run_is_deterministic_and_never_calls_adapter() -> None:
    adapter = FakeAdapter({"job_id": "should-not-run", "status": "done"})
    block = LivepeerStoryboardContentGenerationV1(endpoint_adapter=adapter)
    first = block.run(recipe(), execution_approved=False)
    second = block.run(recipe(), execution_approved=False)
    assert first == second
    assert first["status"] == "awaiting_approval"
    assert first["approval_required"] is True
    assert first["external_execution"] is False
    assert first["publish_performed"] is False
    assert len(first["recipe_sha256"]) == 64
    assert adapter.calls == []


def test_approved_execution_returns_assets_without_publishing() -> None:
    adapter = FakeAdapter(
        {
            "job_id": "cjob_approved123",
            "status": "done",
            "viewer_url": "https://storyboard.example/v/proj_approved",
            "scenes": [
                {
                    "index": 0,
                    "title": "One",
                    "status": "done",
                    "url": "https://assets.example/one.mp4",
                },
                {
                    "index": 1,
                    "title": "Two",
                    "status": "failed",
                    "error": "upstream rejected",
                },
            ],
        }
    )
    result = LivepeerStoryboardContentGenerationV1(
        endpoint_adapter=adapter
    ).run(
        recipe(),
        execution_approved=True,
        wait_for_completion=True,
        timeout_seconds=90,
        poll_interval_seconds=3,
    )
    assert result["job_id"] == "cjob_approved123"
    assert result["status"] == "done"
    assert result["viewer_url"].endswith("/proj_approved")
    assert result["assets"] == [
        {
            "scene_index": 0,
            "title": "One",
            "url": "https://assets.example/one.mp4",
            "status": "done",
        }
    ]
    assert result["approval_required"] is False
    assert result["external_execution"] is True
    assert result["publish_performed"] is False
    assert adapter.calls[0]["timeout_seconds"] == 90


def test_storyboard_cost_gate_is_returned_and_never_auto_confirmed() -> None:
    requests: list[tuple[str, str, Mapping[str, Any] | None]] = []

    def request_json(
        method: str,
        path: str,
        payload: Mapping[str, Any] | None,
    ) -> Mapping[str, Any]:
        requests.append((method, path, payload))
        return {
            "job_id": "cjob_confirm123",
            "status": "awaiting_confirmation",
            "cost_confirm": {"total_usd": 1.25},
        }

    adapter = StoryboardEndpointAdapter(
        base_url="https://storyboard.example",
        api_key="not-a-real-key",
        request_json=request_json,
        sleep=lambda _: None,
    )
    result = LivepeerStoryboardContentGenerationV1(
        endpoint_adapter=adapter
    ).run(recipe(), execution_approved=True)
    assert result["status"] == "awaiting_confirmation"
    assert result["approval_required"] is True
    assert result["publish_performed"] is False
    assert len(requests) == 1
    method, path, payload = requests[0]
    assert method == "POST"
    assert path == "/api/creative/submit"
    assert payload is not None
    assert "confirm" not in payload
    assert payload["scenes"] == [
        {"title": "One", "prompt": "A deliberate opening composition."},
        {"title": "Two", "prompt": "A resolved product hero composition."},
    ]


def test_endpoint_adapter_uses_submit_then_bounded_status_profile() -> None:
    requests: list[tuple[str, str, Mapping[str, Any] | None]] = []
    responses = iter(
        [
            {"job_id": "cjob_poll123", "status": "pending"},
            {
                "job_id": "cjob_poll123",
                "status": "done",
                "viewer_url": "https://storyboard.example/v/proj_poll",
            },
        ]
    )

    def request_json(
        method: str,
        path: str,
        payload: Mapping[str, Any] | None,
    ) -> Mapping[str, Any]:
        requests.append((method, path, payload))
        return next(responses)

    adapter = StoryboardEndpointAdapter(
        base_url="https://storyboard.example/",
        api_key="not-a-real-key",
        request_json=request_json,
        sleep=lambda _: None,
    )
    result = adapter.execute(
        StoryboardRecipe.model_validate(recipe()),
        wait_for_completion=True,
        timeout_seconds=30,
        poll_interval_seconds=1,
    )
    assert result["status"] == "done"
    assert [(method, path) for method, path, _ in requests] == [
        ("POST", "/api/creative/submit"),
        ("GET", "/api/creative/cjob_poll123"),
    ]


def test_endpoint_wait_timeout_returns_durable_handle_instead_of_retry_error() -> None:
    times = iter([0.0, 2.0])
    adapter = StoryboardEndpointAdapter(
        base_url="https://storyboard.example",
        api_key="not-a-real-key",
        request_json=lambda *_: {
            "job_id": "cjob_durable123",
            "status": "pending",
        },
        monotonic=lambda: next(times),
        sleep=lambda _: None,
    )
    result = adapter.execute(
        StoryboardRecipe.model_validate(recipe()),
        wait_for_completion=True,
        timeout_seconds=1,
        poll_interval_seconds=1,
    )
    assert result == {
        "job_id": "cjob_durable123",
        "status": "pending",
        "wait_timed_out": True,
    }


def test_endpoint_adapter_rejects_missing_auth_and_contract_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STORYBOARD_API_KEY", raising=False)
    with pytest.raises(StoryboardConfigurationError):
        StoryboardEndpointAdapter.from_env()

    adapter = StoryboardEndpointAdapter(
        base_url="https://storyboard.example",
        api_key="not-a-real-key",
        request_json=lambda *_: {"job_id": "cjob_bad123", "status": "mystery"},
    )
    with pytest.raises(StoryboardEndpointError, match="unsupported status"):
        adapter.execute(
            StoryboardRecipe.model_validate(recipe()),
            wait_for_completion=False,
            timeout_seconds=30,
            poll_interval_seconds=1,
        )


def test_block_rejects_coercive_execution_controls() -> None:
    block = LivepeerStoryboardContentGenerationV1()
    with pytest.raises(TypeError, match="execution_approved"):
        block.run(recipe(), execution_approved="false")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="wait_for_completion"):
        block.run(recipe(), wait_for_completion=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="timeout_seconds"):
        block.run(recipe(), timeout_seconds=0)


def test_manifest_has_unique_type_and_strict_outputs() -> None:
    block = LivepeerStoryboardContentGenerationV1
    manifest = block.get_manifest()
    schema = manifest.model_json_schema()
    assert STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE in schema["properties"]["type"][
        "enum"
    ]
    assert schema["properties"]["execution_approved"]["default"] is False
    assert "storyboard_base_url" not in schema["properties"]
    output_names = {output.name for output in manifest.describe_outputs()}
    assert output_names == {
        "recipe",
        "recipe_sha256",
        "job",
        "job_id",
        "status",
        "viewer_url",
        "assets",
        "approval_required",
        "external_execution",
        "publish_performed",
    }

    type_literals: list[str] = []
    for registered in load_blocks():
        type_schema = registered.get_manifest().model_json_schema()["properties"][
            "type"
        ]
        type_literals.extend(type_schema.get("enum", []))
    assert type_literals.count(STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE) == 1


def test_authoring_registry_and_portable_golden() -> None:
    workflow = json.loads(GOLDEN.read_text(encoding="utf-8"))
    validate_workflow_dict(workflow)
    loaded = load_workflow(GOLDEN)
    assert loaded == workflow
    step = workflow["steps"][0]
    assert step["type"] == STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE
    assert step["recipe"] == "$inputs.recipe"
    assert all("source" not in str(item["name"]).lower() for item in workflow["inputs"])
    assert workflow["inputs"][1]["default_value"] is False
    assert {output["name"] for output in workflow["outputs"]} >= {
        "recipe_sha256",
        "assets",
        "approval_required",
        "publish_performed",
    }

    builder = WorkflowBuilder()
    recipe_input = builder.input("recipe")
    approved = builder.input("execution_approved")
    step_handle = builder.step(
        "storyboard",
        STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE,
        recipe=recipe_input,
        execution_approved=approved,
    )
    builder.output("status", step_handle.output("status"))
    assert builder.to_dict()["steps"][0]["type"] == STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE


def test_capability_manifest_is_discoverable_and_approval_gated() -> None:
    capability = json.loads(CAPABILITY_MANIFEST.read_text(encoding="utf-8"))
    schema = json.loads(
        (ROOT / "schemas" / "capabilities" / "capability_metadata.v1.json").read_text(
            encoding="utf-8"
        )
    )
    jsonschema.validate(capability, schema)
    assert capability["task"] == "content.generate.storyboard"
    assert (
        capability["block_type"] == STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE
    )
    assert capability["api_profile_id"] == "livepeer.storyboard.creative-job.http@1"
    assert capability["provider_neutral"] is True
    assert capability["endpoint"]["submit"] == {
        "method": "POST",
        "path": "/api/creative/submit",
    }
    assert capability["approval_policy"] == {
        "external_execution_default": "denied",
        "workflow_input": "execution_approved",
        "storyboard_cost_confirmation": "never_automatic",
        "external_publishing": "never",
    }
    assert "mcp" not in json.dumps(capability).lower()
