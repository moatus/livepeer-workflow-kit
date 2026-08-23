"""Thin stock-Roboflow workflow executor used by ``run --workflow``."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import inspect
import json
import os
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .block_catalog import (
    LIVEPEER_RUNTIME_INIT_PARAMETER,
    livepeer_runtime_init_parameters,
    workflow_needs_livepeer_runtime,
)
from .agent_step import AgentInputRequired, agent_run_context
from .cli_contract import redact
from .finite_workflow import (
    FiniteWorkflowError,
    _canonical_json_bytes,
    _stable_stock_graph_error,
    load_finite_workflow,
)
from .inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from . import runtime as runtime_module
from .runtime import close_runtime_sync
from .runtime import validate_livepeer_runtime_options

@dataclass(frozen=True)
class WorkflowRunResult:
    workflow: Mapping[str, Any]
    inputs: Mapping[str, Any]
    outputs: Sequence[Mapping[str, Any]]
    workflow_sha256: str
    inputs_sha256: str
    contains_livepeer_blocks: bool


class _DeferredLivepeerRuntime:
    """Runtime reference injected during stock graph initialization."""

    def __init__(self) -> None:
        self._runtime: Any = None

    def bind(self, runtime: Any) -> None:
        if self._runtime is not None:
            raise RuntimeError("Livepeer runtime was already bound")
        self._runtime = runtime

    def _require_runtime(self) -> Any:
        if self._runtime is None:
            raise FiniteWorkflowError(
                "livepeer_runtime_missing",
                "Livepeer runtime was not created before block execution",
            )
        return self._runtime

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        return await self._require_runtime().execute(*args, **kwargs)

    async def execute_capability(self, *args: Any, **kwargs: Any) -> Any:
        return await self._require_runtime().execute_capability(*args, **kwargs)

    def first_safe_error(self) -> FiniteWorkflowError | None:
        runtime = self._runtime
        if runtime is None:
            return None
        getter = getattr(runtime, "first_safe_error", None)
        if not callable(getter):
            return None
        error = getter()
        return error if isinstance(error, FiniteWorkflowError) else None

    def cancel(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            cancel = getattr(runtime, "cancel", None)
            if callable(cancel):
                cancel()

    async def aclose(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            closer = getattr(runtime, "aclose", None)
            if callable(closer):
                result = closer()
                if inspect.isawaitable(result):
                    await result


def load_workflow_json(path: str | Path) -> Mapping[str, Any]:
    """Load portable workflow JSON without converting it to a kit graph model."""

    return load_finite_workflow(path)


def workflow_contains_livepeer_block(workflow: Mapping[str, Any]) -> bool:
    return workflow_needs_livepeer_runtime(workflow)


def create_cli_livepeer_runtime(
    *,
    provider: str | None,
    max_price_wei: str | int | None,
    allow_unpriced_gateway_spend: bool,
    timeout_seconds: str | int | float | None = None,
    operation_timeout_seconds: str | int | float | None = None,
    execution_mode: str = "finite",
    environ: Mapping[str, str] | None = None,
) -> Any:
    """Construct the one shared Livepeer runtime for CLI-owned stock hosts."""

    return runtime_module.create_livepeer_runtime(
        provider=provider,
        max_price_wei=max_price_wei,
        allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
        timeout_seconds=timeout_seconds,
        operation_timeout_seconds=operation_timeout_seconds,
        execution_mode=execution_mode,
        environ=environ,
    )


def run_workflow(
    workflow: Mapping[str, Any],
    *,
    input_entries: Sequence[str] = (),
    provider: str | None = None,
    max_price_wei: str | int | None = None,
    allow_unpriced_gateway_spend: bool = False,
    timeout_seconds: str | int | None = None,
    load_livepeer_plugin: bool = True,
    agent_responses: Mapping[str, Any] | None = None,
    paid_call_memo: Mapping[str, Any] | None = None,
    engine_factory: Callable[[Mapping[str, Any], Mapping[str, Any], bool], Any] | None = None,
) -> WorkflowRunResult:
    """Execute an authored workflow through stock Roboflow and return its outputs."""

    livepeer_environ = dict(os.environ)
    inputs = parse_workflow_inputs(workflow, input_entries)
    uses_livepeer = workflow_contains_livepeer_block(workflow)
    init_parameters: dict[str, Any] = {}
    runtime: Any = None
    runtime_ref: _DeferredLivepeerRuntime | None = None
    if uses_livepeer:
        validate_livepeer_runtime_options(
            provider=provider,
            max_price_wei=max_price_wei,
            allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
        )
        runtime_ref = _DeferredLivepeerRuntime()
        init_parameters.update(livepeer_runtime_init_parameters(runtime_ref))
    factory = engine_factory or _stock_engine
    try:
        with agent_run_context(
            responses=agent_responses,
            paid_call_memo=paid_call_memo,
        ) as agent_state:
            engine = factory(workflow, init_parameters, load_livepeer_plugin)
            if uses_livepeer:
                runtime = create_cli_livepeer_runtime(
                    provider=provider,
                    max_price_wei=max_price_wei,
                    allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
                    timeout_seconds=timeout_seconds,
                    execution_mode="finite",
                    environ=livepeer_environ,
                )
                runtime_ref.bind(runtime)  # type: ignore[union-attr]
            raw_outputs = engine.run(runtime_parameters=dict(inputs))
    except AgentInputRequired as exc:
        exc.responses = dict(agent_state.responses)
        exc.paid_call_memo = dict(agent_state.paid_call_memo)
        raise
    except FiniteWorkflowError:
        raise
    except Exception as exc:
        if (agent_request := _find_agent_input_required(exc)) is not None:
            agent_request.responses = dict(agent_state.responses)
            agent_request.paid_call_memo = dict(agent_state.paid_call_memo)
            raise agent_request
        raise _stable_stock_graph_error(exc) from exc
    except BaseException:
        raise
    finally:
        if runtime_ref is not None:
            close_runtime_sync(runtime_ref)
        elif runtime is not None:
            close_runtime_sync(runtime)
    outputs = _require_output_sets(redact(raw_outputs))
    return WorkflowRunResult(
        workflow=deepcopy(dict(workflow)),
        inputs=deepcopy(dict(inputs)),
        outputs=outputs,
        workflow_sha256=hashlib.sha256(_canonical_json_bytes(workflow)).hexdigest(),
        inputs_sha256=hashlib.sha256(_canonical_json_bytes(inputs)).hexdigest(),
        contains_livepeer_blocks=uses_livepeer,
    )


def _stock_engine(
    workflow: Mapping[str, Any],
    init_parameters: Mapping[str, Any],
    load_livepeer_plugin: bool,
) -> Any:
    configure_workflow_only_inference(
        plugin=DEFAULT_WORKFLOWS_PLUGIN if load_livepeer_plugin else None
    )
    from inference.core.workflows.execution_engine.core import ExecutionEngine

    return ExecutionEngine.init(
        workflow_definition=deepcopy(dict(workflow)),
        init_parameters=dict(init_parameters),
        max_concurrent_steps=1,
    )


def parse_workflow_inputs(
    workflow: Mapping[str, Any], entries: Sequence[str]
) -> Mapping[str, Any]:
    """Parse declared workflow inputs without finite-executor portability rules."""

    declarations = {
        str(item.get("name")): item
        for item in workflow.get("inputs", [])
        if isinstance(item, Mapping) and item.get("name")
    }
    values: dict[str, Any] = {}
    for entry in entries:
        key, separator, raw = str(entry).partition("=")
        key = key.strip()
        if not separator or not key or not raw.strip():
            raise FiniteWorkflowError(
                "workflow_input_invalid", "--input must use KEY=JSON_VALUE"
            )
        if key not in declarations:
            raise FiniteWorkflowError(
                "workflow_input_undeclared", f"workflow does not declare input {key!r}"
            )
        if key in values:
            raise FiniteWorkflowError(
                "workflow_input_duplicate", f"workflow input {key!r} was provided twice"
            )
        try:
            values[key] = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise FiniteWorkflowError(
                "workflow_input_invalid",
                f"workflow input {key!r} requires valid JSON",
            ) from exc

    for name, declaration in declarations.items():
        if name in values:
            continue
        if "default_value" in declaration:
            values[name] = deepcopy(declaration["default_value"])
            continue
        raise FiniteWorkflowError(
            "workflow_input_missing", f"required workflow input {name!r} is missing"
        )
    return values


def _require_output_sets(value: Any) -> Sequence[Mapping[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(item, Mapping) for item in value):
        raise FiniteWorkflowError(
            "workflow_result_invalid",
            "stock Roboflow workflow did not return output objects",
        )
    return [dict(item) for item in value]


def _find_agent_input_required(exc: BaseException) -> AgentInputRequired | None:
    seen: set[int] = set()
    pending: list[Any] = [exc]
    while pending:
        current = pending.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, AgentInputRequired):
            return current
        pending.append(getattr(current, "inner_error", None))
        pending.append(getattr(current, "__cause__", None))
        pending.append(getattr(current, "__context__", None))
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
    return None
