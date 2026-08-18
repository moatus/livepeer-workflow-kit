"""Generic helpers for authoring Livepeer-backed Roboflow workflow JSON.

This module intentionally avoids task-specific topology. It helps callers build
valid Roboflow workflow dictionaries from chosen blocks, references, and outputs.
"""

from __future__ import annotations

import json
import os
import re
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Dict,
    Iterable,
    List,
    Mapping,
    MutableMapping,
    Optional,
    Union,
    get_args,
    get_origin,
)

PathLike = Union[str, Path]
_UNSET = object()

SESSION_ROOT_ENV = "LIVEPEER_WORKFLOW_SESSION_ROOT"
ARTIFACT_ROOT_ENV = "LIVEPEER_WORKFLOW_ARTIFACT_ROOT"
DEFAULT_SESSION_ROOT = "/workspace/authoring-test"
DEFAULT_ARTIFACT_ROOT = f"{DEFAULT_SESSION_ROOT}/artifacts"

WORKFLOW_IMAGE = "WorkflowImage"
WORKFLOW_VIDEO_METADATA = "WorkflowVideoMetadata"
WORKFLOW_PARAMETER = "WorkflowParameter"
STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE = (
    "roboflow_livepeer_blocks/livepeer_storyboard_content_generation@v1"
)
TEXT_COMPLETION_BLOCK_TYPE = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
SUPPORTED_INPUT_TYPES = frozenset(
    {
        WORKFLOW_IMAGE,
        "InferenceImage",
        WORKFLOW_VIDEO_METADATA,
        WORKFLOW_PARAMETER,
        "InferenceParameter",
        "WorkflowBatchInput",
    }
)

_INPUT_SELECTOR = re.compile(r"^\$inputs\.([^.]+)$")
_STEP_OUTPUT_SELECTOR = re.compile(r"^\$steps\.([^.]+)\.([^.]+)$")


def input_ref(name: str) -> str:
    """Return a Roboflow workflow input reference."""
    return f"$inputs.{name}"


def step_ref(step_name: str, output_name: str) -> str:
    """Return a Roboflow workflow step output reference."""
    return f"$steps.{step_name}.{output_name}"


def json_output(name: str, selector: str) -> Dict[str, str]:
    """Create a JsonField workflow output projection."""
    return {"type": "JsonField", "name": name, "selector": selector}


def session_root() -> str:
    """Return the container-visible workflow session root."""
    return os.getenv(SESSION_ROOT_ENV, DEFAULT_SESSION_ROOT)


def artifact_root() -> str:
    """Return the container-visible root where block artifacts should be written."""
    return os.getenv(ARTIFACT_ROOT_ENV, DEFAULT_ARTIFACT_ROOT)


def artifact_path(*parts: str) -> str:
    """Return a path under the canonical persisted artifact root.

    Use this in authored workflow step parameters such as output_dir. The path
    is container-visible when run through the Docker workbench and maps to the
    host directory mounted at /workspace/authoring-test.
    """
    root = artifact_root().rstrip("/")
    suffix = "/".join(str(part).strip("/") for part in parts if str(part).strip("/"))
    if not suffix:
        return root
    return f"{root}/{suffix}"


@dataclass(frozen=True)
class StepHandle:
    """Reference handle returned after adding a workflow step."""

    name: str

    def output(self, output_name: str) -> str:
        return step_ref(self.name, output_name)


class WorkflowBuilder:
    """Small builder for Roboflow workflow JSON.

    The builder only owns workflow mechanics:
    inputs, step dictionaries, output selectors, serialization, and basic
    validation. It does not choose blocks or impose a workflow shape.
    """

    def __init__(self, *, version: str = "1.0", artifact_root: Optional[str] = None) -> None:
        self.version = version
        self.artifact_root = artifact_root or artifact_path()
        self._inputs: List[Dict[str, str]] = []
        self._steps: List[Dict[str, Any]] = []
        self._outputs: List[Dict[str, str]] = []
        self._step_names: set[str] = set()
        self._input_types: Dict[str, str] = {}
        self._output_names: set[str] = set()
        self._extra_fields: Dict[str, Any] = {}

    def artifact_path(self, *parts: str) -> str:
        suffix = "/".join(str(part).strip("/") for part in parts if str(part).strip("/"))
        if not suffix:
            return self.artifact_root
        return f"{self.artifact_root.rstrip('/')}/{suffix}"

    def input(
        self,
        name: str,
        *,
        input_type: str = "WorkflowParameter",
        default_value: Any = _UNSET,
    ) -> str:
        if not name:
            raise ValueError("input name must be non-empty")
        if input_type not in SUPPORTED_INPUT_TYPES:
            raise ValueError(f"unsupported workflow input type: {input_type}")
        previous_type = self._input_types.get(name)
        if previous_type is not None:
            if previous_type != input_type:
                raise ValueError(
                    f"input {name!r} already uses type {previous_type}, "
                    f"not {input_type}"
                )
            return input_ref(name)
        declaration: Dict[str, Any] = {"type": input_type, "name": name}
        if default_value is not _UNSET:
            declaration["default_value"] = default_value
        self._inputs.append(declaration)
        self._input_types[name] = input_type
        return input_ref(name)

    def image_input(self, name: str = "image") -> str:
        """Add a frame input populated by vanilla ``InferencePipeline``."""
        return self.input(name, input_type=WORKFLOW_IMAGE)

    def video_metadata_input(self, name: str = "video_metadata") -> str:
        """Add the per-frame metadata input populated by ``InferencePipeline``."""
        return self.input(name, input_type=WORKFLOW_VIDEO_METADATA)

    def text_completion(
        self,
        name: str,
        *,
        prompt: Any,
        max_tokens: Any = 1,
        temperature: Any = 0.0,
    ) -> StepHandle:
        """Add the bounded provider-neutral ``text.completion`` task block."""

        parameters = {
            "prompt": prompt,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        return self.step(name, TEXT_COMPLETION_BLOCK_TYPE, **parameters)

    def step(self, name: str, block_type: str, **parameters: Any) -> StepHandle:
        if not name:
            raise ValueError("step name must be non-empty")
        if name in self._step_names:
            raise ValueError(f"duplicate step name: {name}")
        if not block_type:
            raise ValueError("step block type must be non-empty")
        step: Dict[str, Any] = {"type": block_type, "name": name}
        step.update(parameters)
        self._steps.append(step)
        self._step_names.add(name)
        return StepHandle(name)

    def output(self, name: str, selector: str) -> None:
        if not name:
            raise ValueError("output name must be non-empty")
        if name in self._output_names:
            raise ValueError(f"duplicate output name: {name}")
        if not selector:
            raise ValueError("output selector must be non-empty")
        self._outputs.append(json_output(name, selector))
        self._output_names.add(name)

    def extend_outputs(self, outputs: List[Mapping[str, str]]) -> None:
        for output in outputs:
            self.output(str(output["name"]), str(output["selector"]))

    def to_dict(self) -> Dict[str, Any]:
        workflow: Dict[str, Any] = deepcopy(self._extra_fields)
        workflow.update(
            {
                "version": self.version,
                "inputs": deepcopy(self._inputs),
                "steps": deepcopy(self._steps),
                "outputs": deepcopy(self._outputs),
            }
        )
        validate_workflow_dict(workflow)
        validate_with_roboflow(workflow)
        return workflow

    @classmethod
    def from_dict(
        cls,
        workflow: Mapping[str, Any],
        *,
        artifact_root: Optional[str] = None,
    ) -> "WorkflowBuilder":
        """Load a validated workflow without losing supported JSON fields."""
        validate_workflow_dict(workflow)
        validate_with_roboflow(workflow)
        builder = cls(
            version=str(workflow["version"]),
            artifact_root=artifact_root,
        )
        builder._inputs = deepcopy(list(workflow.get("inputs", [])))
        builder._steps = deepcopy(list(workflow["steps"]))
        builder._outputs = deepcopy(list(workflow.get("outputs", [])))
        builder._input_types = {
            str(item["name"]): str(item["type"]) for item in builder._inputs
        }
        builder._step_names = {str(item["name"]) for item in builder._steps}
        builder._output_names = {str(item["name"]) for item in builder._outputs}
        builder._extra_fields = deepcopy(
            {
                key: value
                for key, value in workflow.items()
                if key not in {"version", "inputs", "steps", "outputs"}
            }
        )
        return builder

    @classmethod
    def from_json(
        cls,
        path: PathLike,
        *,
        artifact_root: Optional[str] = None,
    ) -> "WorkflowBuilder":
        """Load a workflow JSON file into a round-trippable builder."""
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError("workflow JSON must contain an object")
        return cls.from_dict(raw, artifact_root=artifact_root)

    def write_json(self, path: PathLike, *, indent: int = 2) -> Path:
        output_path = Path(path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        workflow = self.to_dict()
        output_path.write_text(
            json.dumps(workflow, indent=indent, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return output_path


def validate_workflow_dict(workflow: Mapping[str, Any]) -> None:
    """Validate workflow structure, references, block types, and block outputs."""
    if not isinstance(workflow, Mapping):
        raise ValueError("workflow must be an object")
    if not workflow.get("version"):
        raise ValueError("workflow must include a version")

    inputs = workflow.get("inputs", [])
    if not isinstance(inputs, list):
        raise ValueError("workflow inputs must be a list")
    seen_inputs: set[str] = set()
    for index, workflow_input in enumerate(inputs):
        if not isinstance(workflow_input, MutableMapping):
            raise ValueError(f"input {index} must be an object")
        input_type = workflow_input.get("type")
        input_name = workflow_input.get("name")
        if input_type not in SUPPORTED_INPUT_TYPES:
            raise ValueError(
                f"input {index} must use a supported workflow input type"
            )
        if not isinstance(input_name, str) or not input_name:
            raise ValueError(f"input {index} must include a non-empty name")
        if input_name in seen_inputs:
            raise ValueError(f"duplicate input name: {input_name}")
        seen_inputs.add(input_name)

    steps = workflow.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("workflow must include at least one step")
    seen_steps: set[str] = set()
    step_types: Dict[str, str] = {}
    for index, step in enumerate(steps):
        if not isinstance(step, MutableMapping):
            raise ValueError(f"step {index} must be an object")
        step_type = step.get("type")
        step_name = step.get("name")
        if not isinstance(step_type, str) or not step_type:
            raise ValueError(f"step {index} must include a non-empty type")
        if not isinstance(step_name, str) or not step_name:
            raise ValueError(f"step {index} must include a non-empty name")
        if step_name in seen_steps:
            raise ValueError(f"duplicate step name: {step_name}")
        seen_steps.add(step_name)
        step_types[step_name] = step_type

    outputs = workflow.get("outputs", [])
    if not isinstance(outputs, list):
        raise ValueError("workflow outputs must be a list")
    seen_outputs: set[str] = set()
    for index, output in enumerate(outputs):
        if not isinstance(output, MutableMapping):
            raise ValueError(f"output {index} must be an object")
        if output.get("type") != "JsonField":
            raise ValueError(f"output {index} must use type JsonField")
        output_name = output.get("name")
        selector = output.get("selector")
        if not isinstance(output_name, str) or not output_name:
            raise ValueError(f"output {index} must include a non-empty name")
        if output_name in seen_outputs:
            raise ValueError(f"duplicate output name: {output_name}")
        if not isinstance(selector, str) or not selector:
            raise ValueError(f"output {index} must include a non-empty selector")
        seen_outputs.add(output_name)

    block_outputs = _registered_block_outputs()
    for step_name, step_type in step_types.items():
        if step_type not in block_outputs:
            raise ValueError(
                f"step {step_name!r} uses unregistered block type: {step_type}"
            )

    for index, step in enumerate(steps):
        for path, selector in _find_selectors(
            {key: value for key, value in step.items() if key not in {"name", "type"}},
            path=f"step {index}",
        ):
            _validate_selector(
                selector,
                path=path,
                input_names=seen_inputs,
                step_types=step_types,
                block_outputs=block_outputs,
            )

    for index, output in enumerate(outputs):
        _validate_selector(
            str(output["selector"]),
            path=f"output {index} selector",
            input_names=seen_inputs,
            step_types=step_types,
            block_outputs=block_outputs,
        )


def validate_with_roboflow(
    workflow: Mapping[str, Any],
    *,
    require_available: bool = False,
) -> bool:
    """Validate with Roboflow's parser when its optional package is available.

    Returns ``True`` after parser validation. If Roboflow or one of its
    optional runtime dependencies is not installed, returns ``False`` so
    lightweight authoring remains supported. Set ``require_available=True`` to
    turn that compatibility skip into an error. Parser validation errors are
    never skipped.
    """
    try:
        import inference

        inference_path = Path(inference.__file__).resolve()
        if (
            "references" in inference_path.parts
            and "roboflow-inference" in inference_path.parts
        ):
            if require_available:
                raise RuntimeError(
                    "authoritative Roboflow validation requires an installed "
                    "distribution outside references/roboflow-inference"
                )
            return False
        from inference.core.workflows.execution_engine.introspection.blocks_loader import (
            load_blocks_from_plugin,
            load_workflow_blocks,
        )
        from inference.core.workflows.execution_engine.v1.compiler.syntactic_parser import (
            parse_workflow_definition,
        )
        available_blocks = load_workflow_blocks()
        sources = {block.block_source for block in available_blocks}
        if "roboflow_livepeer_blocks" not in sources:
            available_blocks = [
                *available_blocks,
                *load_blocks_from_plugin("roboflow_livepeer_blocks"),
            ]
    except ModuleNotFoundError as error:
        if require_available:
            raise RuntimeError(
                "Roboflow parser validation requires the optional 'inference' "
                "package and its runtime dependencies"
            ) from error
        return False

    parse_workflow_definition(
        raw_workflow_definition=deepcopy(dict(workflow)),
        available_blocks=available_blocks,
    )
    return True


def _find_selectors(value: Any, *, path: str) -> Iterable[tuple[str, str]]:
    if isinstance(value, str):
        if value.startswith("$"):
            yield path, value
        return
    if isinstance(value, Mapping):
        for key, nested in value.items():
            yield from _find_selectors(nested, path=f"{path}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            yield from _find_selectors(nested, path=f"{path}[{index}]")


def _validate_selector(
    selector: str,
    *,
    path: str,
    input_names: set[str],
    step_types: Mapping[str, str],
    block_outputs: Mapping[str, frozenset[str]],
) -> None:
    input_match = _INPUT_SELECTOR.fullmatch(selector)
    if input_match:
        input_name = input_match.group(1)
        if input_name not in input_names:
            raise ValueError(f"{path} references missing input: {input_name}")
        return

    step_match = _STEP_OUTPUT_SELECTOR.fullmatch(selector)
    if step_match:
        step_name, output_name = step_match.groups()
        if step_name not in step_types:
            raise ValueError(f"{path} references missing step: {step_name}")
        available_outputs = block_outputs[step_types[step_name]]
        if output_name not in available_outputs:
            raise ValueError(
                f"{path} references unknown output {output_name!r} "
                f"on step {step_name!r}"
            )
        return

    raise ValueError(
        f"{path} must be a $inputs.<name> or $steps.<step>.<output> selector"
    )


def _registered_block_outputs() -> Dict[str, frozenset[str]]:
    from roboflow_livepeer_blocks import load_blocks

    registry: Dict[str, frozenset[str]] = {}
    for block in load_blocks():
        manifest = block.get_manifest()
        outputs = frozenset(
            str(output.name) for output in manifest.describe_outputs()
        )
        type_field = getattr(manifest, "model_fields", {}).get("type")
        annotation = getattr(type_field, "annotation", None)
        for type_name in _string_literals(annotation):
            if type_name in registry:
                raise ValueError(f"duplicate registered block type: {type_name}")
            registry[type_name] = outputs
    return registry


def _string_literals(annotation: Any) -> Iterable[str]:
    if annotation is None:
        return
    arguments = get_args(annotation)
    if get_origin(annotation) is Union:
        for argument in arguments:
            yield from _string_literals(argument)
        return
    for argument in arguments:
        if isinstance(argument, str):
            yield argument


def load_workflow(path: PathLike) -> Dict[str, Any]:
    workflow = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(workflow, Mapping):
        raise ValueError("workflow JSON must contain an object")
    validate_workflow_dict(workflow)
    validate_with_roboflow(workflow)
    return workflow


__all__ = [
    "StepHandle",
    "WorkflowBuilder",
    "ARTIFACT_ROOT_ENV",
    "DEFAULT_ARTIFACT_ROOT",
    "DEFAULT_SESSION_ROOT",
    "SESSION_ROOT_ENV",
    "STORYBOARD_CONTENT_GENERATION_BLOCK_TYPE",
    "TEXT_COMPLETION_BLOCK_TYPE",
    "SUPPORTED_INPUT_TYPES",
    "WORKFLOW_IMAGE",
    "WORKFLOW_PARAMETER",
    "WORKFLOW_VIDEO_METADATA",
    "artifact_path",
    "artifact_root",
    "input_ref",
    "json_output",
    "load_workflow",
    "session_root",
    "step_ref",
    "validate_workflow_dict",
    "validate_with_roboflow",
]
