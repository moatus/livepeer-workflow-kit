"""Extension API for agent-step suspension/resume checkpoints."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, is_dataclass
import hashlib
import json
from pathlib import Path
import threading
import uuid
from typing import Any, Iterator, Mapping


@dataclass
class AgentInputRequired(Exception):
    """Signal that a workflow step needs the launching agent to supply input."""

    request_id: str
    request: Mapping[str, Any]
    response_schema: Mapping[str, Any] | None = None
    responses: Mapping[str, Any] | None = None
    paid_call_memo: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        super().__init__(f"agent input required for {self.request_id}")


@dataclass
class AgentRunState:
    responses: dict[str, Any]
    paid_call_memo: dict[str, Any]
    request_index: int = 0


_STATE: ContextVar[AgentRunState | None] = ContextVar(
    "livepeer_agent_run_state",
    default=None,
)
_GLOBAL_STATE_LOCK = threading.Lock()
_GLOBAL_STATE: AgentRunState | None = None


@contextmanager
def agent_run_context(
    *,
    responses: Mapping[str, Any] | None = None,
    paid_call_memo: Mapping[str, Any] | None = None,
) -> Iterator[AgentRunState]:
    global _GLOBAL_STATE
    state = AgentRunState(
        responses=dict(responses or {}),
        paid_call_memo=dict(paid_call_memo or {}),
    )
    token = _STATE.set(state)
    with _GLOBAL_STATE_LOCK:
        previous_global = _GLOBAL_STATE
        _GLOBAL_STATE = state
    try:
        yield state
    finally:
        with _GLOBAL_STATE_LOCK:
            _GLOBAL_STATE = previous_global
        _STATE.reset(token)


def current_agent_run_state() -> AgentRunState | None:
    return _GLOBAL_STATE or _STATE.get()


def response_or_suspend(
    request: Mapping[str, Any],
    *,
    response_schema: Mapping[str, Any] | None = None,
) -> Any:
    state = current_agent_run_state()
    if state is None:
        state = AgentRunState(responses={}, paid_call_memo={})
    request_id = _request_id(request)
    if request_id in state.responses:
        return state.responses[request_id]
    raise AgentInputRequired(
        request_id=request_id,
        request=dict(request),
        response_schema=dict(response_schema) if response_schema is not None else None,
        responses=dict(state.responses),
        paid_call_memo=dict(state.paid_call_memo),
    )


def paid_call_memo_get(key: str) -> Any:
    state = current_agent_run_state()
    if state is None:
        return None
    return state.paid_call_memo.get(key)


def paid_call_memo_put(key: str, value: Mapping[str, Any]) -> None:
    state = current_agent_run_state()
    if state is not None:
        state.paid_call_memo[str(key)] = dict(value)


def paid_call_key(*, provider: str, driver_id: str, inputs: Any, prepared: Any) -> str:
    payload = {
        "provider": provider,
        "driver_id": driver_id,
        "inputs": _stable_value(inputs),
        "prepared": _stable_value(prepared),
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def new_checkpoint_path(root: str | Path = "artifacts/checkpoints") -> Path:
    return Path(root).expanduser().resolve() / f"{uuid.uuid4().hex}.json"


def load_checkpoint(token: str | Path) -> dict[str, Any]:
    path = Path(token).expanduser()
    if not path.is_absolute():
        path = path.resolve()
    return dict(json.loads(path.read_text(encoding="utf-8")))


def write_checkpoint(path: str | Path, payload: Mapping[str, Any]) -> Path:
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(
        json.dumps(dict(payload), indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    tmp.replace(target)
    return target


def _request_id(request: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        _stable_value(request),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:16]
    return f"agent_step:{digest}"


def _stable_value(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _stable_value(asdict(value))
    if isinstance(value, Mapping):
        return {
            str(key): _stable_value(item)
            for key, item in value.items()
            if str(key) not in {"deadline", "timeout_seconds"}
        }
    if isinstance(value, (list, tuple)):
        return [_stable_value(item) for item in value]
    if isinstance(value, bytes):
        return {"bytes_sha256": hashlib.sha256(value).hexdigest(), "length": len(value)}
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


__all__ = [
    "AgentInputRequired",
    "agent_run_context",
    "current_agent_run_state",
    "load_checkpoint",
    "new_checkpoint_path",
    "paid_call_key",
    "paid_call_memo_get",
    "paid_call_memo_put",
    "response_or_suspend",
    "write_checkpoint",
]
