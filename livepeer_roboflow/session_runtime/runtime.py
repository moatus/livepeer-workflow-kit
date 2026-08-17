"""Session runtime orchestration — ``SessionRuntime.run(pack, params)``.

This is the core of the Session Runtime Plane. It supervises a Roboflow workflow graph for
one media session: it creates a :class:`Session`, enforces a :class:`BudgetTracker`, pins a
:class:`MediaTimebase`, executes the pack's ``workflow.json`` via the Roboflow
``ExecutionEngine`` (or an injected ``engine_runner``), then normalizes the raw result into
the runtime-owned persistence (``status.json``, ``events.jsonl``, ``artifact-manifest.json``,
``workflow-result.json``, ``search-index/``). See BUILD_PLAN §6 and the spec
"Session Runtime Contract".
"""

from __future__ import annotations

import json
import multiprocessing
import os
import queue
import signal
import threading
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Protocol, runtime_checkable
from urllib.parse import quote

from .. import ids
from ..capabilities import AUDIO_STREAM_TASK, VISION_SCREEN_TASK
from .artifacts import ArtifactStore
from .budget import BudgetExceededError, BudgetPolicy, BudgetTracker
from .events import EventLog
from .normalize import normalize_result
from .search import SearchIndexWriter
from .session import Session, SessionState
from .timebase import MediaTimebase, utc_now_iso

# A workflow runner: (workflow_definition, runtime_parameters) -> raw result (list|dict).
EngineRunner = Callable[[Any, Dict[str, Any]], Any]
VDO_SIGNALING_SERVER_ENV = "VDO_SIGNALING_SERVER_URL"
VISION_BACKEND_ENV = "LIVEPEER_VISION_BACKEND"


class EngineCancelledError(RuntimeError):
    """Raised inside the supervisor when a cancellable engine is stopped."""


@runtime_checkable
class CancellableEngineRunner(Protocol):
    """Callable engine runner with a cooperative cancellation hook.

    Injected long-running runners should implement ``cancel(reason)``. The built-in
    Roboflow runner implements the same contract by isolating the execution engine in a
    process group, so budget expiry terminates both the engine and child media processes.
    """

    def __call__(self, workflow_definition: Any, runtime_parameters: Dict[str, Any]) -> Any:
        ...

    def cancel(self, reason: str = "") -> None:
        ...


@dataclass
class SessionResult:
    """The product contract returned by :meth:`SessionRuntime.run`."""

    session_id: str
    state: str
    status_path: Optional[str] = None
    events_path: Optional[str] = None
    event_count: int = 0
    artifact_manifest_path: Optional[str] = None
    workflow_result_path: Optional[str] = None
    search_index_path: Optional[str] = None
    search_doc_count: int = 0
    budget: Dict[str, Any] = field(default_factory=dict)
    degraded: bool = False
    degradation_reasons: List[str] = field(default_factory=list)
    error: Optional[str] = None


# --------------------------------------------------------------------------- pack access


def _pack_attr(pack: Any, name: str, default: Any = None) -> Any:
    """Resolve a pack attribute directly or via a nested ``.manifest``."""

    if pack is None:
        return default
    if hasattr(pack, name):
        return getattr(pack, name)
    manifest = getattr(pack, "manifest", None)
    if manifest is not None and hasattr(manifest, name):
        return getattr(manifest, name)
    if isinstance(pack, dict) and name in pack:
        return pack[name]
    return default


def _resolve_workflow(pack: Any) -> Any:
    """Return the workflow definition (a JSON dict) from the pack."""

    workflow = _pack_attr(pack, "workflow")
    # If ``workflow`` is a filename string, prefer a loaded ``workflow_definition``.
    if isinstance(workflow, str):
        loaded = _pack_attr(pack, "workflow_definition") or _pack_attr(pack, "workflow_json")
        if loaded is not None:
            return loaded
    return workflow


# The explicit T1 ``runner`` provider (Decision 010/011). Unlike ``endpoint``
# and ``gateway_sdk`` — whose provider-bound tasks are owned by the paid LOC
# catalog — the runner path serves some provider-bound tasks as REAL self-hosted
# calls that must be resolved from ``runners.toml``. Vision is such a task; its
# binding (URL/capability/offering) must reach the stock workflow. Recorded
# transcription/ranking stay unbound (the recipe supplies them synthetically).
RUNNER_PROVIDER = "runner"
RUNNER_REAL_PROVIDER_TASKS = frozenset({VISION_SCREEN_TASK})


def _capability_refs(
    pack: Any,
    *,
    include_provider_tasks: frozenset[str] = frozenset(),
) -> List[tuple[str, bool]]:
    """Return ``(task, optional)`` pairs declared by a pack.

    Provider-bound tasks are catalog-owned and normally excluded. Tasks named in
    ``include_provider_tasks`` are kept even when ``binding: provider`` so an
    explicit provider (e.g. the T1 ``runner`` self-hosted vision path) can bind
    them from ``runners.toml``.
    """

    manifest = getattr(pack, "manifest", None)
    capabilities = getattr(manifest, "capabilities", None)
    refs_with_policy: List[tuple[str, bool]] = []
    for group in ("required", "optional"):
        refs = getattr(capabilities, group, None) or []
        for ref in refs:
            task = getattr(ref, "task", None)
            if task is None and isinstance(ref, dict):
                task = ref.get("task")
            binding = (
                ref.get("binding", "broker")
                if isinstance(ref, dict)
                else getattr(ref, "binding", "broker")
            )
            if binding == "provider" and str(task) not in include_provider_tasks:
                continue
            if task:
                refs_with_policy.append((str(task), group == "optional"))
    return refs_with_policy


def _provider_bound_task_allowlist(provider: Any) -> frozenset[str]:
    """Provider-bound tasks an explicit provider resolves from ``runners.toml``."""

    if str(provider or "").strip() == RUNNER_PROVIDER:
        return RUNNER_REAL_PROVIDER_TASKS
    return frozenset()


def _bindings_from_broker(
    pack: Any,
    broker: Any,
    *,
    provider: Any = None,
) -> Dict[str, Any]:
    """Resolve pack capability bindings into JSON-serializable runtime context.

    ``provider`` selects the binding policy: ``endpoint``/``gateway_sdk`` keep
    provider-bound tasks catalog-owned (unbound here), while ``runner`` also
    binds its real self-hosted tasks (vision) from the broker.
    """

    if broker is None:
        return {}
    include = _provider_bound_task_allowlist(provider)
    bindings: Dict[str, Any] = {}
    for task, optional in _capability_refs(pack, include_provider_tasks=include):
        try:
            binding = broker.resolve(task)
        except Exception as exc:
            if optional:
                continue
            raise RuntimeError(
                f"required capability {task!r} could not be resolved: {exc}"
            ) from exc
        if not bool(getattr(binding, "configured", True)):
            if optional:
                continue
            raise RuntimeError(
                f"required capability {task!r} resolved without a runner URL"
            )
        to_dict = getattr(binding, "to_dict", None)
        payload = to_dict() if callable(to_dict) else dict(getattr(binding, "__dict__", {}))
        ws_url = getattr(binding, "ws_url", None)
        bounded_url = getattr(binding, "bounded_url", None)
        analyze_url = getattr(binding, "analyze_url", None)
        if ws_url:
            payload["ws_url"] = ws_url
        if bounded_url:
            payload["bounded_url"] = bounded_url
        if analyze_url:
            payload["analyze_url"] = analyze_url
        bindings[task] = payload
    return bindings


def _artifact_requirements(pack: Any) -> List[Any]:
    """Return pack-declared required artifact specifications."""

    manifest = getattr(pack, "manifest", None)
    artifacts = getattr(manifest, "artifacts", None)
    if artifacts is None and isinstance(pack, dict):
        artifacts = pack.get("artifacts")
    if isinstance(artifacts, dict):
        return list(artifacts.get("required") or [])
    return list(getattr(artifacts, "required", None) or [])


def _pack_input_defaults(pack: Any) -> Dict[str, Any]:
    """Return declared non-null pack input defaults."""

    manifest = getattr(pack, "manifest", None)
    inputs = getattr(manifest, "inputs", None)
    if inputs is None and isinstance(pack, dict):
        inputs = pack.get("inputs")
    defaults: Dict[str, Any] = {}
    for name, declaration in dict(inputs or {}).items():
        if isinstance(declaration, dict):
            value = declaration.get("default")
        else:
            value = getattr(declaration, "default", None)
        if value is not None:
            defaults[str(name)] = value
    return defaults


def _requirement_value(requirement: Any, name: str, default: Any = None) -> Any:
    if isinstance(requirement, dict):
        return requirement.get(name, default)
    return getattr(requirement, name, default)


def _source_involves_vdo(source: Any) -> bool:
    """Return True when a source value should use the VDO signaling bridge."""

    s = str(source or "").strip().lower()
    return (
        s in ("", "auto")
        or s.startswith("vdo")
        or s.startswith("stream_")
        or "vdo" in s
    )


def _resolve_vdo_signaling_server(runtime_parameters: Dict[str, Any]) -> str:
    """Resolve the legacy VDO auto signaling default for runtime parameters."""

    explicit = runtime_parameters.get("signaling_server")
    if explicit not in (None, ""):
        return str(explicit)
    if not _source_involves_vdo(runtime_parameters.get("source", "auto")):
        return ""
    return os.environ.get(VDO_SIGNALING_SERVER_ENV, "") or ""


# --------------------------------------------------------------------- default engine


def _engine_init_parameters(runtime_parameters: Dict[str, Any]) -> Dict[str, Any]:
    """Map runtime/broker bindings to Roboflow block initializer parameters."""

    init_parameters: Dict[str, Any] = {}

    def _copy(source_key: str, target_key: Optional[str] = None) -> None:
        value = runtime_parameters.get(source_key)
        if value not in (None, ""):
            init_parameters[target_key or source_key] = value

    _copy("audio_runner_url", "runner_url")
    _copy("transcription_backend")
    _copy("audio_livepeer_capability", "livepeer_capability")
    _copy("audio_livepeer_offering", "livepeer_offering")
    _copy("vision_backend")
    _copy("florence2_runner_url")
    _copy("vision_livepeer_capability", "vision_capability")
    _copy("vision_livepeer_offering", "vision_offering")
    _copy("livepeer_api_key")
    _copy("livepeer_base_url")
    _copy("roboflow_api_key")
    _copy("roboflow_inference_url")

    # Registered plugin initializers are namespaced by Roboflow and are checked
    # before unqualified explicit parameters. Keep the generic keys for injected
    # engines, and add the authoritative plugin namespace for stock execution.
    init_parameters.update(
        {
            f"roboflow_livepeer_blocks.{key}": value
            for key, value in tuple(init_parameters.items())
        }
    )
    return init_parameters


def _default_engine_runner(
    workflow_definition: Any,
    runtime_parameters: Dict[str, Any],
    *,
    init_parameters: Optional[Dict[str, Any]] = None,
) -> Any:
    """Run the real Roboflow ``ExecutionEngine`` (lazy import of ``inference``).

    The import is deferred so that importing :mod:`livepeer_roboflow.session_runtime` does
    not require the heavy ``inference`` package; only an actual default run does.
    """

    from ..inference_environment import configure_workflow_only_inference

    configure_workflow_only_inference()

    from inference.core.workflows.execution_engine.core import ExecutionEngine

    engine = ExecutionEngine.init(
        workflow_definition=workflow_definition,
        init_parameters=init_parameters or _engine_init_parameters(runtime_parameters),
        max_concurrent_steps=1,
    )
    return engine.run(runtime_parameters=runtime_parameters)


def _default_engine_process_main(
    connection: Any,
    workflow_definition: Any,
    runtime_parameters: Dict[str, Any],
    init_parameters: Dict[str, Any],
) -> None:
    """Child-process entrypoint for cancellable default-engine execution."""

    try:
        if os.name == "posix":
            # Put the workflow and any ffmpeg/GStreamer children it starts into their own
            # process group. The parent can then terminate the whole execution tree.
            os.setsid()
        result = _default_engine_runner(
            workflow_definition,
            runtime_parameters,
            init_parameters=init_parameters,
        )
        connection.send(("result", result))
    except BaseException as exc:  # noqa: BLE001 - transport child failure to parent
        connection.send(
            (
                "error",
                {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                },
            )
        )
    finally:
        connection.close()


class _CancellableDefaultEngineRunner:
    """Run Roboflow in an isolated process that the budget supervisor can stop."""

    def __init__(self, *, cancellation_grace_seconds: float = 5.0) -> None:
        self._cancellation_grace_seconds = max(0.0, float(cancellation_grace_seconds))
        self._lock = threading.Lock()
        self._process: Any = None
        self._cancel_requested = False
        self._cancel_reason = ""

    def __call__(
        self,
        workflow_definition: Any,
        runtime_parameters: Dict[str, Any],
    ) -> Any:
        # ``spawn`` avoids forking a multi-threaded parent (the supervisor invokes this
        # callable from its monitoring thread).
        context = multiprocessing.get_context("spawn")
        receiving, sending = context.Pipe(duplex=False)
        process = context.Process(
            target=_default_engine_process_main,
            args=(
                sending,
                workflow_definition,
                runtime_parameters,
                _engine_init_parameters(runtime_parameters),
            ),
            name="livepeer-workflow-engine",
        )
        process.start()
        sending.close()
        with self._lock:
            self._process = process
            cancel_requested = self._cancel_requested
            cancel_reason = self._cancel_reason
        if cancel_requested:
            self.cancel(cancel_reason)

        message: Any = None
        try:
            while process.is_alive():
                if receiving.poll(0.1):
                    message = receiving.recv()
                    break
            process.join()
            if message is None and receiving.poll():
                message = receiving.recv()
        finally:
            receiving.close()
            with self._lock:
                self._process = None

        if message is None:
            if self._cancel_requested:
                raise EngineCancelledError(
                    self._cancel_reason or "workflow engine cancelled"
                )
            raise RuntimeError(
                f"workflow engine process exited without a result (exitcode={process.exitcode})"
            )
        kind, payload = message
        if kind == "result":
            return payload
        raise RuntimeError(
            f"default workflow engine failed: {payload.get('type')}: "
            f"{payload.get('message')}\n{payload.get('traceback')}"
        )

    def cancel(self, reason: str = "") -> None:
        """Terminate the engine process group and wait for it to stop."""

        with self._lock:
            self._cancel_requested = True
            self._cancel_reason = reason or "workflow engine cancelled"
            process = self._process
        if process is None:
            return
        if not process.is_alive():
            process.join()
            return

        if os.name == "posix" and process.pid is not None:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            except OSError:
                process.terminate()
        else:
            process.terminate()

        process.join(timeout=self._cancellation_grace_seconds)
        if process.is_alive():
            if os.name == "posix" and process.pid is not None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except (ProcessLookupError, OSError):
                    process.kill()
            else:
                process.kill()
            process.join()


def _cancel_engine_runner(runner: Any, reason: str) -> bool:
    """Invoke an injected runner's cancellation hook, returning whether one existed."""

    cancel = getattr(runner, "cancel", None)
    if not callable(cancel):
        return False
    try:
        cancel(reason)
    except TypeError:
        cancel()
    return True


def _usage_from_result(raw_result: Any) -> Dict[str, float]:
    """Extract normalized cost/GPU usage fields when an engine result provides them."""

    result = raw_result[0] if isinstance(raw_result, list) and raw_result else raw_result
    if not isinstance(result, dict):
        return {}
    candidates = [
        result.get("usage"),
        result.get("payment"),
        result.get("provider_metadata"),
    ]
    usage: Dict[str, float] = {}
    aliases = {
        "cost_usd": ("cost_usd", "billed_cost_usd", "total_cost_usd"),
        "gpu_seconds": ("gpu_seconds", "total_gpu_seconds"),
    }
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        for normalized, keys in aliases.items():
            if normalized in usage:
                continue
            for key in keys:
                value = candidate.get(key)
                if value is None:
                    continue
                try:
                    usage[normalized] = float(value)
                except (TypeError, ValueError):
                    pass
                break
    return usage


class SessionRuntime:
    """Supervises one workflow execution as a Livepeer media session."""

    def __init__(
        self,
        *,
        clock: Optional[Callable[[], datetime]] = None,
        source_registry: Any = None,
        recipe_registry: Any = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._source_registry = source_registry
        self._recipe_registry = recipe_registry

    def resolve_source(
        self,
        uri: str,
        *,
        session_id: str,
        session_dir: Path,
        timebase: Optional[MediaTimebase] = None,
    ) -> Any:
        """Resolve and start a source through the runtime-owned adapter registry."""

        from ..ingest import default_registry

        if self._source_registry is None:
            self._source_registry = default_registry()
        registry = self._source_registry
        return registry.resolve_source(
            uri,
            session_id=session_id,
            session_dir=Path(session_dir),
            timebase=timebase,
        )

    # ----------------------------------------------------------------- helpers

    def _build_runtime_parameters(
        self,
        params: Dict[str, Any],
        *,
        session: Session,
        session_dir: Path,
        duration_seconds: Optional[float],
        capability_bindings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Map CLI/pack params to workflow ``runtime_parameters``.

        Block ``output_dir`` parameters are redirected under ``session_dir/work`` so blocks
        write their own files inside the session's working area.
        """

        work_dir = session_dir / "work"
        work_dir.mkdir(parents=True, exist_ok=True)

        runtime_parameters: Dict[str, Any] = dict(params or {})
        bindings = capability_bindings or {}

        runtime_parameters.setdefault("source", params.get("source", "auto"))
        resolved_signaling_server = _resolve_vdo_signaling_server(runtime_parameters)
        if resolved_signaling_server:
            runtime_parameters["signaling_server"] = resolved_signaling_server
        else:
            runtime_parameters.setdefault("signaling_server", "")
        if duration_seconds is not None:
            runtime_parameters["duration_seconds"] = duration_seconds
        else:
            runtime_parameters.setdefault(
                "duration_seconds", params.get("duration_seconds", 60)
            )

        # Redirect any block output directory to the session work dir.
        runtime_parameters["output_dir"] = str(work_dir)
        for key in list(runtime_parameters.keys()):
            if key.endswith("output_dir") and key != "output_dir":
                runtime_parameters[key] = str(work_dir)

        runtime_parameters["session_id"] = session.session_id
        runtime_parameters["livepeer_session"] = {
            "session_id": session.session_id,
            "session_dir": str(session_dir),
            "work_dir": str(work_dir),
            "artifact_root_uri": f"artifact://{session.session_id}",
        }
        audio_binding = bindings.get(AUDIO_STREAM_TASK) or {}
        vision_binding = bindings.get(VISION_SCREEN_TASK) or {}
        requested_provider = str(
            runtime_parameters.get("provider") or "endpoint"
        ).strip().lower()
        if audio_binding.get("url"):
            runtime_parameters["runner_url"] = audio_binding["url"]
            runtime_parameters["audio_runner_url"] = audio_binding["url"]
            # ``local`` is the block library's name for direct native-runner
            # WebSocket access. Without this explicit binding, the block's default
            # ``livepeer_remote_http`` path ignores runner_url and calls LOC instead.
            runtime_parameters["transcription_backend"] = "local"
            if requested_provider == RUNNER_PROVIDER:
                from ..ingest.audio import FINITE_RUNNER_AUDIO_MODE

                runtime_parameters.setdefault(
                    "audio_transcription_mode", FINITE_RUNNER_AUDIO_MODE
                )
        if audio_binding.get("ws_url"):
            runtime_parameters["audio_runner_ws_url"] = audio_binding["ws_url"]
        if audio_binding.get("bounded_url"):
            runtime_parameters["audio_runner_bounded_url"] = audio_binding["bounded_url"]
        if audio_binding.get("capability"):
            runtime_parameters["audio_livepeer_capability"] = audio_binding["capability"]
        if audio_binding.get("offering"):
            runtime_parameters["audio_livepeer_offering"] = audio_binding["offering"]
        if requested_provider not in {"endpoint", "gateway_sdk", "runner"}:
            raise ValueError(f"unsupported capability provider {requested_provider!r}")
        explicit_vision_backend = (
            str(
                params.get("vision_backend")
                or os.environ.get(VISION_BACKEND_ENV, "")
            ).strip()
            if requested_provider == "runner"
            else ""
        )
        normalized_vision_backend = (
            explicit_vision_backend.lower().replace("-", "_")
        )
        explicit_self_hosted_vision = normalized_vision_backend in {
            "local",
            "local_runner",
            "remote",
            "remote_runner",
            "runner",
            "self_hosted",
        }
        paid_catalog_vision = requested_provider in {"endpoint", "gateway_sdk"}
        effective_bindings = dict(bindings)
        if paid_catalog_vision:
            # LOC catalog selection is the paid-provider authority. Never let a
            # static runners.toml model, offering, direct URL, or vision binding
            # bypass it. An omitted provider follows the portable endpoint default.
            effective_bindings.pop(VISION_SCREEN_TASK, None)
            for key in (
                "florence2_runner_url",
                "vision_runner_url",
                "vision_analyze_url",
                "model_id",
                "vision_livepeer_capability",
                "vision_livepeer_offering",
            ):
                runtime_parameters.pop(key, None)
            runtime_parameters["vision_backend"] = "livepeer_remote"
        else:
            if not explicit_self_hosted_vision:
                explicit_vision_backend = "remote"
            if vision_binding.get("url"):
                runtime_parameters["florence2_runner_url"] = vision_binding["url"]
                runtime_parameters["vision_runner_url"] = vision_binding["url"]
                runtime_parameters["vision_backend"] = (
                    explicit_vision_backend or "remote"
                )
            if vision_binding.get("analyze_url"):
                runtime_parameters["vision_analyze_url"] = vision_binding["analyze_url"]
            if vision_binding.get("offering"):
                runtime_parameters["model_id"] = vision_binding["offering"]
                runtime_parameters["vision_livepeer_offering"] = vision_binding["offering"]
            if vision_binding.get("capability"):
                runtime_parameters["vision_livepeer_capability"] = vision_binding["capability"]

        runtime_parameters["capabilities"] = effective_bindings
        runtime_parameters["capability_bindings"] = effective_bindings
        runtime_parameters.setdefault("audio_runner_url", "")
        runtime_parameters.setdefault("audio_runner_ws_url", "")
        runtime_parameters.setdefault("audio_runner_bounded_url", "")
        runtime_parameters.setdefault("audio_livepeer_capability", "")
        runtime_parameters.setdefault("audio_livepeer_offering", "")
        runtime_parameters.setdefault("transcription_backend", "")
        runtime_parameters.setdefault("vision_backend", "")
        runtime_parameters.setdefault("florence2_runner_url", "")
        runtime_parameters.setdefault("vision_runner_url", "")
        runtime_parameters.setdefault("vision_analyze_url", "")
        runtime_parameters.setdefault("vision_livepeer_capability", "")
        runtime_parameters.setdefault("vision_livepeer_offering", "")

        return runtime_parameters

    def _enforce_budget(
        self,
        tracker: BudgetTracker,
        session: Session,
        status_path: Path,
    ) -> None:
        """Persist the latest budget snapshot and raise if a limit is exceeded."""

        session.budget = tracker.snapshot()
        session.write_status(status_path)
        if session.budget.get("exceeded"):
            raise BudgetExceededError(session.budget.get("reason") or "budget exceeded")

    def _apply_runtime_provenance(self, value: Any, session: Session) -> Any:
        """Stamp runtime-owned session provenance onto descriptor-shaped outputs."""

        descriptor_kinds = {
            "live_media_source",
            "live_audio_source",
            "live_video_source",
            "pcm16_audio_stream",
            "screen_slide_capture",
        }

        if isinstance(value, list):
            return [self._apply_runtime_provenance(item, session) for item in value]
        if not isinstance(value, dict):
            return value

        for key, child in list(value.items()):
            value[key] = self._apply_runtime_provenance(child, session)

        kind = value.get("kind")
        schema_version = str(value.get("schema_version") or "")
        is_descriptor = kind in descriptor_kinds or schema_version.startswith(
            (
                "livepeer.descriptor.",
                "livepeer.live_",
                "livepeer.pcm16_",
                "livepeer.screen_slide_capture",
            )
        )
        if not is_descriptor:
            return value

        previous_session_id = value.get("session_id")
        value["session_id"] = session.session_id
        value.setdefault("descriptor_id", ids.descriptor_id())
        value.setdefault("timebase", dict(session.timebase))

        metadata = value.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        if previous_session_id and previous_session_id != session.session_id:
            metadata.setdefault("source_session_id", previous_session_id)
        value["metadata"] = metadata

        provenance = value.get("provenance")
        if not isinstance(provenance, dict):
            provenance = {}
        provenance.setdefault("producer", schema_version or str(kind or "workflow"))
        value["provenance"] = provenance
        envelope = value.get("descriptor_envelope")
        if isinstance(envelope, dict):
            envelope["session_id"] = session.session_id
            envelope.setdefault("descriptor_id", value["descriptor_id"])
            envelope.setdefault("step_id", value.get("step_id") or "")
            envelope.setdefault("kind", str(kind or "descriptor"))
            envelope.setdefault("timebase", dict(session.timebase))
            envelope.setdefault("provenance", dict(provenance))
        return value

    def _write_workflow_result(
        self,
        path: Path,
        *,
        raw_result: Any,
        normalized: Dict[str, Any],
    ) -> Path:
        """Write ``workflow-result.json`` (normalized summary + raw result)."""

        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "events": normalized.get("events", []),
            "artifacts": normalized.get("artifacts", []),
            "search_documents": normalized.get("search_documents", []),
            "raw_result": raw_result,
        }
        path.write_text(json.dumps(payload, indent=2, default=str) + "\n", encoding="utf-8")
        return path

    def _run_engine_supervised(
        self,
        runner: EngineRunner,
        workflow_definition: Any,
        runtime_parameters: Dict[str, Any],
        *,
        tracker: BudgetTracker,
        session: Session,
        status_path: Path,
        heartbeat_seconds: float,
        cancellation_grace_seconds: float,
    ) -> Any:
        """Run an engine while periodically enforcing budget and heartbeat policy.

        Execution happens on a worker thread so the session supervisor remains active.
        On budget expiry it calls the runner's ``cancel`` hook and joins the worker before
        returning control; the built-in runner kills its process group. This deliberately
        never implements a caller-only timeout that leaves media work running.
        """

        outcomes: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

        def _invoke() -> None:
            try:
                outcomes.put(("result", runner(workflow_definition, runtime_parameters)))
            except BaseException as exc:  # noqa: BLE001 - re-raise on supervisor thread
                outcomes.put(("error", exc))

        worker = threading.Thread(
            target=_invoke,
            name="livepeer-workflow-supervised-run",
            daemon=False,
        )
        worker.start()
        poll_seconds = max(0.01, min(float(heartbeat_seconds or 1.0), 0.25))
        try:
            while worker.is_alive():
                worker.join(timeout=poll_seconds)
                if not worker.is_alive():
                    break
                session.heartbeat(clock=self._clock)
                self._enforce_budget(tracker, session, status_path)
        except BudgetExceededError as exc:
            _cancel_engine_runner(runner, str(exc))
            worker.join(timeout=max(0.0, float(cancellation_grace_seconds)))
            if worker.is_alive():
                # An injected runner without a working cancellation hook is not allowed
                # to escape into the background. Join it before surfacing expiry.
                worker.join()
            raise

        kind, payload = outcomes.get()
        if kind == "error":
            raise payload
        return payload

    # --------------------------------------------------------------------- run

    def run(
        self,
        pack: Any,
        params: Dict[str, Any],
        *,
        session_dir: Any,
        broker: Any = None,
        duration_seconds: Optional[float] = None,
        bounded: Optional[bool] = None,
        engine_runner: Optional[EngineRunner] = None,
    ) -> SessionResult:
        """Execute ``pack`` under runtime supervision and return a :class:`SessionResult`."""

        # Pack defaults are part of the executable product surface. Explicit
        # caller values always win and no product-specific CLI flags are needed.
        params = {**_pack_input_defaults(pack), **dict(params or {})}
        session_dir = Path(session_dir)
        session_dir.mkdir(parents=True, exist_ok=True)

        pack_id = _pack_attr(pack, "pack_id")
        pack_runtime = _pack_attr(pack, "runtime")
        pack_search = _pack_attr(pack, "search")
        recipe_declaration = (
            getattr(pack_runtime, "recipe", None) if pack_runtime is not None else None
        )

        status_path = session_dir / "status.json"
        events_path = session_dir / "events.jsonl"
        manifest_path = session_dir / "artifact-manifest.json"
        result_path = session_dir / "workflow-result.json"
        search_dir = session_dir / "search-index"

        # 1) Create + start the session, write the first status.json.
        session = Session(
            session_id=ids.session_id(),
            pack_id=pack_id,
            state=SessionState.CREATED,
            created_at=utc_now_iso(clock=self._clock),
        )
        session.transition(SessionState.STARTING, clock=self._clock)

        # 3) Timebase: capture session_started_at wallclock now.
        timebase = MediaTimebase.now(clock=self._clock)
        session.timebase = timebase.as_dict()
        session.write_status(status_path)

        tracker: Optional[BudgetTracker] = None
        resolved_source: Any = None

        try:
            # 2) Budget policy + tracker from pack.runtime.budget (+ duration / bounded).
            #    An unbounded session with no stop policy raises ValueError here and is
            #    recorded as a failed session below.
            pack_budget = (
                getattr(pack_runtime, "budget", None) if pack_runtime is not None else None
            )
            resolved_bounded = (
                bounded
                if bounded is not None
                else bool(getattr(pack_runtime, "bounded", True))
                if pack_runtime is not None
                else True
            )
            # ``duration_seconds`` is the requested media window, not the execution
            # supervisor's deadline. The pack's max duration is the hard session budget
            # and leaves room for post-window inference/draining.
            max_duration = (
                getattr(pack_runtime, "max_duration_seconds", None)
                if pack_runtime is not None
                else duration_seconds
            )
            idle_timeout = (
                getattr(pack_runtime, "idle_timeout_seconds", None)
                if pack_runtime is not None
                else None
            )
            heartbeat_seconds = (
                float(getattr(pack_runtime, "heartbeat_seconds", 1.0))
                if pack_runtime is not None
                else 1.0
            )
            cancellation_grace_seconds = (
                float(getattr(pack_runtime, "cancellation_grace_seconds", 5.0))
                if pack_runtime is not None
                else 5.0
            )
            policy = BudgetPolicy.from_pack_budget(
                pack_budget,
                bounded=resolved_bounded,
                max_duration_seconds=max_duration,
                idle_timeout_seconds=idle_timeout,
            )
            tracker = BudgetTracker(policy=policy).start()
            self._enforce_budget(tracker, session, status_path)

            # 4) Build runtime_parameters; redirect block output dirs under session work.
            requested_provider = params.get("provider")
            provider_include = _provider_bound_task_allowlist(requested_provider)
            if (
                broker is None
                and engine_runner is None
                and any(
                    not optional
                    for _, optional in _capability_refs(
                        pack, include_provider_tasks=provider_include
                    )
                )
            ):
                raise RuntimeError(
                    "a capability broker is required to execute this pack's required capabilities"
                )
            capability_bindings = _bindings_from_broker(
                pack, broker, provider=requested_provider
            )
            runtime_parameters = self._build_runtime_parameters(
                params,
                session=session,
                session_dir=session_dir,
                duration_seconds=duration_seconds,
                capability_bindings=capability_bindings,
            )

            workflow_definition = _resolve_workflow(pack)
            from ..ingest import (
                AVInferencePipelineRunner,
                ChainedResolvedSource,
                InferencePipelineWorkflowRunner,
                RuntimeAudioTranscriptionRunner,
                workflow_uses_image_input,
            )

            portable_video_workflow = workflow_uses_image_input(workflow_definition)
            if portable_video_workflow and engine_runner is None:
                source_uri = str(params.get("source") or "").strip()
                if not source_uri:
                    raise ValueError("portable image workflows require a source URI")
                requires_audio = any(
                    task == AUDIO_STREAM_TASK and not optional
                    for task, optional in _capability_refs(pack)
                ) and recipe_declaration is None
                # Direct Tier-1 resolution stays process-free. AV execution upgrades
                # live sources to one runtime-owned ffmpeg input with local video/PCM
                # branches, preventing InferencePipeline and transcription from opening
                # the upstream independently.
                original_source = self.resolve_source(
                    source_uri,
                    session_id=session.session_id,
                    session_dir=session_dir,
                    timebase=timebase,
                )
                resolved_source = original_source
                if (
                    requires_audio
                    and original_source.plan.video_uri is not None
                    and original_source.plan.adapter_id != "ffmpeg-fanout"
                ):
                    concrete_uri = str(original_source.plan.video_uri)
                    try:
                        fanout_source = self.resolve_source(
                            f"fanout://local?source={quote(concrete_uri, safe='')}",
                            session_id=session.session_id,
                            session_dir=session_dir,
                            timebase=timebase,
                        )
                    except Exception:
                        original_source.stop()
                        raise
                    resolved_source = ChainedResolvedSource(
                        original_source, fanout_source
                    )
                source_plan = resolved_source.plan
                runtime_parameters["source_plan"] = source_plan.as_dict()
                runtime_parameters["video_uri"] = source_plan.video_uri
                runtime_parameters["audio_tap"] = (
                    source_plan.audio_tap.as_dict() if source_plan.audio_tap else None
                )
                runtime_parameters["timebase"] = dict(source_plan.timebase)

            # 5) Execute the workflow (state -> running).
            session.transition(SessionState.RUNNING, clock=self._clock)
            session.heartbeat(clock=self._clock)
            self._enforce_budget(tracker, session, status_path)

            if recipe_declaration is not None:
                from .recipes import RuntimeRecipeContext

                if self._recipe_registry is None:
                    from ..auto_clipper.recipe import default_runtime_recipe_registry

                    self._recipe_registry = default_runtime_recipe_registry()
                recipe, recipe_settings = self._recipe_registry.resolve(
                    recipe_declaration
                )
                recipe_settings = {
                    **dict(recipe_settings),
                    **{
                        key: runtime_parameters[key]
                        for key in recipe_settings
                        if key in runtime_parameters
                    },
                }
                workflow_cancel_targets: List[Any] = []

                def _recipe_workflow(video_reference: str | None = None) -> Any:
                    self._enforce_budget(tracker, session, status_path)
                    recipe_parameters = dict(runtime_parameters)
                    if video_reference:
                        recipe_parameters["video_uri"] = video_reference
                    if engine_runner is not None:
                        workflow_runner: EngineRunner = engine_runner
                    elif portable_video_workflow:
                        reference = video_reference or (
                            resolved_source.plan.video_uri
                            if resolved_source is not None
                            else None
                        )
                        if reference is None:
                            raise ValueError(
                                "runtime recipe workflow requires a materialized video reference"
                            )
                        workflow_runner = InferencePipelineWorkflowRunner(
                            video_reference=reference,
                            max_fps=recipe_parameters.get("max_fps"),
                            finite_source=True,
                        )
                    else:
                        workflow_runner = _CancellableDefaultEngineRunner(
                            cancellation_grace_seconds=cancellation_grace_seconds
                        )
                    workflow_cancel_targets.append(workflow_runner)
                    try:
                        value = workflow_runner(
                            workflow_definition,
                            recipe_parameters,
                        )
                    finally:
                        workflow_cancel_targets.remove(workflow_runner)
                    self._enforce_budget(tracker, session, status_path)
                    return value

                def _record_recipe_usage(value: Mapping[str, Any]) -> None:
                    usage_value = _usage_from_result(dict(value))
                    if usage_value.get("cost_usd") is not None:
                        tracker.add_cost(usage_value["cost_usd"])
                    if usage_value.get("gpu_seconds") is not None:
                        tracker.add_gpu_seconds(usage_value["gpu_seconds"])
                    tracker.mark_activity()
                    self._enforce_budget(tracker, session, status_path)

                def _remaining_artifact_bytes() -> int | None:
                    limit = tracker.policy.max_artifact_mb
                    if limit is None:
                        return None
                    remaining_mb = max(0.0, float(limit) - tracker.artifact_mb)
                    return int(remaining_mb * 1024 * 1024)

                recipe_context = RuntimeRecipeContext(
                    pack=pack,
                    session=session,
                    session_dir=session_dir,
                    workflow_definition=workflow_definition,
                    runtime_parameters=runtime_parameters,
                    capability_bindings=capability_bindings,
                    resolved_source=resolved_source,
                    run_workflow=_recipe_workflow,
                    enforce_budget=lambda: self._enforce_budget(
                        tracker, session, status_path
                    ),
                    record_usage=_record_recipe_usage,
                    remaining_artifact_bytes=_remaining_artifact_bytes,
                )

                class _RecipeRunner:
                    def __call__(
                        self,
                        _workflow_definition: Any,
                        _runtime_parameters: Dict[str, Any],
                    ) -> Any:
                        return recipe(recipe_context, recipe_settings)

                    def cancel(self, reason: str = "") -> None:
                        cancel_recipe = getattr(recipe, "cancel", None)
                        if callable(cancel_recipe):
                            cancel_recipe(reason)
                        for target in list(workflow_cancel_targets):
                            _cancel_engine_runner(target, reason)

                runner = _RecipeRunner()
            elif engine_runner is not None:
                runner: EngineRunner = engine_runner
            elif portable_video_workflow:
                if resolved_source.plan.video_uri is None:
                    raise ValueError("resolved source has no video branch")
                video_runner = InferencePipelineWorkflowRunner(
                    video_reference=resolved_source.plan.video_uri,
                    max_fps=runtime_parameters.get("max_fps"),
                    finite_source=bool(
                        resolved_source.plan.metadata.get("finite_source", False)
                    ),
                )
                if resolved_source.plan.audio_tap is not None:
                    runner = AVInferencePipelineRunner(
                        video_runner=video_runner,
                        resolved_source=resolved_source,
                        audio_runner=RuntimeAudioTranscriptionRunner(),
                        timebase=timebase,
                        cancellation_grace_seconds=cancellation_grace_seconds,
                    )
                else:
                    runner = video_runner
            else:
                runner = _CancellableDefaultEngineRunner(
                    cancellation_grace_seconds=cancellation_grace_seconds
                )
            raw_result = self._run_engine_supervised(
                runner,
                workflow_definition,
                runtime_parameters,
                tracker=tracker,
                session=session,
                status_path=status_path,
                heartbeat_seconds=heartbeat_seconds,
                cancellation_grace_seconds=cancellation_grace_seconds,
            )
            tracker.mark_activity()
            usage = _usage_from_result(raw_result)
            if usage.get("cost_usd") is not None:
                tracker.add_cost(usage["cost_usd"])
            if usage.get("gpu_seconds") is not None:
                tracker.add_gpu_seconds(usage["gpu_seconds"])
            self._enforce_budget(tracker, session, status_path)
            raw_result = self._apply_runtime_provenance(raw_result, session)

            # 6) Normalize -> events / artifacts / search.
            session.transition(SessionState.DRAINING, clock=self._clock)
            session.write_status(status_path)

            normalized = normalize_result(session, raw_result)

            # events.jsonl
            event_log = EventLog(events_path)
            event_log.extend(normalized.get("events", []))

            # artifact-manifest.json
            store = ArtifactStore(session.session_id, session_dir)
            declared_requirements = {
                str(_requirement_value(requirement, "result_field")): requirement
                for requirement in _artifact_requirements(pack)
                if _requirement_value(requirement, "result_field")
            }
            observed_fields: set[str] = set()
            for artifact in normalized.get("artifacts", []):
                result_field = str(artifact.get("result_field") or "")
                requirement = declared_requirements.get(result_field)
                if requirement is not None:
                    observed_fields.add(result_field)
                kind = (
                    str(_requirement_value(requirement, "kind"))
                    if requirement is not None
                    else artifact.get("kind", "artifact")
                )
                step_id = (
                    _requirement_value(requirement, "produced_by_step_id")
                    if requirement is not None
                    else artifact.get("step_id")
                )
                on_missing = (
                    str(_requirement_value(requirement, "on_missing", "fail"))
                    if requirement is not None
                    else "degrade"
                )
                required = on_missing == "fail"
                store.add(
                    kind,
                    artifact.get("path"),
                    step_id,
                    mime_type=(
                        _requirement_value(requirement, "mime_type")
                        if requirement is not None
                        else artifact.get("mime_type")
                    ),
                    retention=artifact.get("retention", "default"),
                    required=required,
                )
                if not required and not Path(str(artifact.get("path") or "")).is_file():
                    session.degraded = True
                    session.degradation_reasons.append(
                        f"artifact {kind!r} from {result_field!r} is missing"
                    )

            # A required declaration is authoritative even when the workflow omitted the
            # expected path entirely; absence cannot be hidden by normalization.
            for result_field, requirement in declared_requirements.items():
                if result_field in observed_fields:
                    continue
                kind = str(_requirement_value(requirement, "kind"))
                on_missing = str(_requirement_value(requirement, "on_missing", "fail"))
                if on_missing == "degrade":
                    store.add(
                        kind,
                        None,
                        _requirement_value(requirement, "produced_by_step_id"),
                        mime_type=_requirement_value(requirement, "mime_type"),
                        required=False,
                    )
                    session.degraded = True
                    session.degradation_reasons.append(
                        f"workflow omitted required artifact field {result_field!r} ({kind})"
                    )
                else:
                    store.add(
                        kind,
                        None,
                        _requirement_value(requirement, "produced_by_step_id"),
                        mime_type=_requirement_value(requirement, "mime_type"),
                        required=True,
                    )

            search_enabled = bool(getattr(pack_search, "enabled", False)) if pack_search else False
            search_index_path: Optional[str] = None
            search_doc_count = 0
            if search_enabled:
                writer = SearchIndexWriter(session.session_id, search_dir)
                writer.add_documents(normalized.get("search_documents", []))
                writer.write()
                search_index_path = str(search_dir / "index.json")
                search_doc_count = writer.count

            # artifact manifest top-level URIs.
            store.set_uris(
                status_uri=f"artifact://{session.session_id}/status.json",
                events_uri=f"artifact://{session.session_id}/events.jsonl",
                workflow_result_uri=f"artifact://{session.session_id}/workflow-result.json",
                search_index_uri=(
                    f"artifact://{session.session_id}/search-index/index.json"
                    if search_enabled
                    else None
                ),
            )
            store.set_degraded(session.degradation_reasons)
            store.write_manifest(manifest_path)
            tracker.add_artifact_mb(store.total_bytes() / (1024 * 1024))
            self._enforce_budget(tracker, session, status_path)

            # workflow-result.json
            self._write_workflow_result(
                result_path, raw_result=raw_result, normalized=normalized
            )

            # 7) State -> completed; record counts + final budget; write status.
            session.counts = {
                "events": event_log.count,
                "artifacts": store.count,
                "search_documents": search_doc_count,
            }
            session.transition(SessionState.COMPLETED, clock=self._clock)
            session.budget = tracker.snapshot()
            session.write_status(status_path)

            return SessionResult(
                session_id=session.session_id,
                state=str(session.state),
                status_path=str(status_path),
                events_path=str(events_path),
                event_count=event_log.count,
                artifact_manifest_path=str(manifest_path),
                workflow_result_path=str(result_path),
                search_index_path=search_index_path,
                search_doc_count=search_doc_count,
                budget=session.budget,
                degraded=session.degraded,
                degradation_reasons=list(session.degradation_reasons),
                error=None,
            )

        except BudgetExceededError as exc:
            session.set_error(f"{type(exc).__name__}: {exc}", clock=self._clock)
            session.transition(SessionState.EXPIRED, clock=self._clock)
            if tracker is not None:
                try:
                    session.budget = tracker.snapshot()
                except Exception:  # pragma: no cover - snapshot must not mask the real error
                    pass
            try:
                session.write_status(status_path)
            except Exception:  # pragma: no cover - status write best-effort on failure
                pass
            raise
        except Exception as exc:  # noqa: BLE001 - record + re-raise
            session.set_error(f"{type(exc).__name__}: {exc}", clock=self._clock)
            session.transition(SessionState.FAILED, clock=self._clock)
            if tracker is not None:
                try:
                    session.budget = tracker.snapshot()
                except Exception:  # pragma: no cover - snapshot must not mask the real error
                    pass
            try:
                session.write_status(status_path)
            except Exception:  # pragma: no cover - status write best-effort on failure
                pass
            raise
        finally:
            if resolved_source is not None:
                resolved_source.stop()


__all__ = [
    "SessionRuntime",
    "SessionResult",
    "EngineRunner",
    "BudgetExceededError",
    "_engine_init_parameters",
]
