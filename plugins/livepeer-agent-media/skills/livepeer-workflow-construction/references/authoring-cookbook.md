# Authoring Cookbook

Build portable Roboflow workflow JSON through installed resources and catalog
schemas.

## Start From an Installed Resource

```bash
livepeer-roboflow list --json
livepeer-roboflow build text-completion-single-block --output workflow.json --json
livepeer-roboflow validate workflow.json --json
```

Use the `workflow_path` returned by `build` when chaining commands in a
script. Use `eject` when a selected pack explicitly supports editable export.

## Author From Catalog Schemas

1. Run `blocks --json` and choose canonical discriminators.
2. Run `describe-block BLOCK_TYPE --json` for every block you place or edit.
3. Declare workflow inputs as standard Roboflow `inputs[]`.
4. Use selectors that match the selected blocks' declared output names.
5. Validate the JSON before running it.

Do not copy a block list into prompts or scripts. The installed catalog is the
source of truth.

## Graph Boundary

Keep these outside workflow JSON:

- provider choice and credentials
- Livepeer runtime limits
- local file acquisition and source process lifecycle
- output file storage outside declared workflow outputs

Native-only graphs should contain only stock or third-party Roboflow blocks.
Mixed graphs may add Livepeer task blocks, but the same JSON should run with a
different Livepeer provider without editing block inputs.

## Bounded Text Completion

The `text-completion-single-block` golden declares `prompt` as a
`WorkflowParameter` and exposes `text`, `result`, `usage`, and `events`.
Materialize it with `build`, validate the resulting path, then run it with a
provider option only because the graph contains a Livepeer block.

```bash
livepeer-roboflow build text-completion-single-block --output workflow.json --json
livepeer-roboflow validate workflow.json --json
livepeer-roboflow run --workflow workflow.json --input prompt='"Reply with OK."' --provider endpoint --json
```

Keep `max_tokens` within the schema range returned by `describe-block`.

## Output Selection

Workflow outputs should point to declared block outputs:

```json
{
  "type": "JsonField",
  "name": "text",
  "selector": "$steps.completion.text"
}
```

After `run`, read `result.outputs`; do not infer success from a partial log or
from a provider-specific nested field alone.

## External Profile Plugin

Use this pattern when a catalog profile should become a reusable typed block
without changing the installed Livepeer package. The example wraps the
cataloged `vllm/qwen3-coder-30b` OpenAI-compatible profile. External manifest
capability metadata is documentation-only today, so the executable contract is
the explicit `livepeer_runtime` init parameter.

```python
# qwen_profile_plugin/__init__.py
from typing import Any, List, Literal, Type, Union

from pydantic import ConfigDict, Field
from inference.core.workflows.execution_engine.entities.base import OutputDefinition
from inference.core.workflows.execution_engine.entities.types import (
    DICTIONARY_KIND,
    STRING_KIND,
    Selector,
)
from inference.core.workflows.prototypes.block import (
    BlockResult,
    WorkflowBlock,
    WorkflowBlockManifest,
)


class QwenProfileCompletionManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Qwen Profile Completion",
            "version": "v1",
            "short_description": "Typed wrapper for the cataloged Qwen profile.",
            "block_type": "model",
        }
    )

    type: Literal["qwen_profile_plugin/qwen_profile_completion@v1"]
    prompt: Union[Selector(kind=[STRING_KIND]), str] = Field(
        description="Prompt for the Qwen chat profile."
    )
    max_tokens: int = Field(default=2, ge=1, le=16)

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="text", kind=[STRING_KIND]),
            OutputDefinition(name="data", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="provider_metadata", kind=[DICTIONARY_KIND]),
        ]


class QwenProfileCompletionV1(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return QwenProfileCompletionManifest

    def run(self, prompt: str, max_tokens: int = 2) -> BlockResult:
        if self._runtime is None:
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Qwen profile completion requires an injected LivepeerRuntime",
            )
        execute = getattr(self._runtime, "execute", None)
        if not callable(execute):
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Qwen profile completion requires an injected LivepeerRuntime",
            )
        from livepeer_roboflow.capabilities.gateway_call import (
            GenericGatewayCallDriver,
        )
        from livepeer_roboflow.runtime import run_async_sync

        result = run_async_sync(
            execute(
                GenericGatewayCallDriver(),
                {
                    "app": "vllm/qwen3-coder-30b",
                    "request_path": "/v1/chat/completions",
                    "payload": {
                        "model": "qwen3-coder-30b",
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": max_tokens,
                        "temperature": 0,
                    },
                },
            )
        )
        if result.get("status") != "completed":
            from livepeer_roboflow.finite_workflow import FiniteWorkflowError

            result_data = result.get("data")
            code = result_data.get("code") if isinstance(result_data, dict) else None
            summary = (
                result_data.get("error") if isinstance(result_data, dict) else None
            )
            raise FiniteWorkflowError(
                str(code or "qwen_profile_completion_failed"),
                str(summary or "Qwen profile completion failed"),
            )
        data = result.get("data", {}).get("data", {})
        choices = data.get("choices") if isinstance(data, dict) else []
        message = choices[0].get("message", {}) if choices else {}
        return {
            "text": str(message.get("content") or ""),
            "data": data if isinstance(data, dict) else {},
            "provider_metadata": result.get("provider_metadata") or {},
        }


def load_blocks() -> list[type[WorkflowBlock]]:
    return [QwenProfileCompletionV1]
```
