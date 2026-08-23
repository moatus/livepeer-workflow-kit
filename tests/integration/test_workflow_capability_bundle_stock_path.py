"""Regression coverage for capability-bundle blocks on the stock workflow path."""

from __future__ import annotations

from typing import Any, Mapping

from livepeer_roboflow import workflow_executor


BACKGROUND_REMOVAL_WORKFLOW = {
    "version": "1.0",
    "inputs": [
        {
            "type": "WorkflowParameter",
            "name": "image_base64",
            "default_value": "aW5wdXQ=",
        }
    ],
    "steps": [
        {
            "type": "roboflow_livepeer_blocks/livepeer_image_background_removal@v1",
            "name": "remove_background",
            "image_base64": "$inputs.image_base64",
            "media_type": "image/png",
            "output_format": "png",
        }
    ],
    "outputs": [
        {
            "type": "JsonField",
            "name": "content_type",
            "selector": "$steps.remove_background.content_type",
        }
    ],
}


class _CapabilityRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, Any]]] = []
        self.close_count = 0

    async def execute_capability(
        self, capability_id: str, inputs: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self.calls.append((capability_id, dict(inputs)))
        return {
            "status": "completed",
            "data": {
                "image": {
                    "base64": "b3V0cHV0",
                    "content_type": "image/png",
                },
                "image_url": "",
                "image_base64": "b3V0cHV0",
                "content_type": "image/png",
                "artifact": {
                    "kind": "inline_base64",
                    "content_type": "image/png",
                    "bytes": 6,
                },
            },
            "provider_metadata": {"provider": "gateway_sdk"},
        }

    async def aclose(self) -> None:
        self.close_count += 1


def test_stock_workflow_forwards_capability_bundle_execution(
    monkeypatch: Any,
) -> None:
    runtime = _CapabilityRuntime()
    monkeypatch.setattr(
        workflow_executor.runtime_module,
        "create_livepeer_runtime",
        lambda **_kwargs: runtime,
    )

    result = workflow_executor.run_workflow(
        BACKGROUND_REMOVAL_WORKFLOW,
        provider="gateway_sdk",
        max_price_wei="10",
        timeout_seconds="5",
    )

    assert result.outputs == [{"content_type": "image/png"}]
    assert runtime.calls == [
        (
            "image.background_removal",
            {
                "image_path": None,
                "image_url": None,
                "image_base64": "aW5wdXQ=",
                "media_type": "image/png",
                "output_format": "png",
                "timeout_seconds": None,
            },
        )
    ]
    assert runtime.close_count == 1
