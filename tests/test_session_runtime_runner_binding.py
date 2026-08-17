"""Provider-aware capability binding for the T1 ``runner`` vision path.

Auto-Clipper declares ``vision.screen_understanding`` as ``binding: provider``.
For ``endpoint``/``gateway_sdk`` that task is catalog-owned and stays unbound in
the runtime. For the explicit T1 ``runner`` path it is a REAL self-hosted call
whose ``runners.toml`` binding (URL/capability/offering/model_id) must reach the
stock workflow init parameters — otherwise stock InferencePipeline raises
"No compatible Livepeer image-understanding offering supplied a model id".

Recorded transcription and ranking (also ``binding: provider``) must remain
unbound under ``runner`` because the recipe supplies them synthetically.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

from livepeer_roboflow.capabilities import VISION_SCREEN_TASK
from livepeer_roboflow.session_runtime import runtime as rt
from livepeer_roboflow.session_runtime.runtime import SessionRuntime


def _auto_clipper_like_pack() -> SimpleNamespace:
    required = [
        SimpleNamespace(task="transcribe", binding="provider"),
        SimpleNamespace(task=VISION_SCREEN_TASK, binding="provider"),
        SimpleNamespace(task="chat", binding="provider"),
    ]
    capabilities = SimpleNamespace(required=required, optional=[])
    return SimpleNamespace(manifest=SimpleNamespace(capabilities=capabilities))


class _VisionBinding:
    configured = True
    ws_url = None
    analyze_url = None

    def __init__(self) -> None:
        self.url = "http://florence2-runner:8080"
        self.capability = "florence-2"
        self.offering = "florence-2-large"
        self.transport = "http"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "capability": self.capability,
            "offering": self.offering,
            "transport": self.transport,
        }


class _VisionOnlyBroker:
    """Broker with a self-hosted vision binding; transcribe/chat are unbound."""

    def __init__(self) -> None:
        self.resolved: list[str] = []

    def resolve(self, task: str) -> _VisionBinding:
        self.resolved.append(task)
        if task == VISION_SCREEN_TASK:
            return _VisionBinding()
        raise KeyError(f"no self-hosted runner binding for {task!r}")


def test_runner_binds_provider_vision_from_broker() -> None:
    broker = _VisionOnlyBroker()
    bindings = rt._bindings_from_broker(
        _auto_clipper_like_pack(), broker, provider="runner"
    )

    assert VISION_SCREEN_TASK in bindings
    vision = bindings[VISION_SCREEN_TASK]
    assert vision["url"] == "http://florence2-runner:8080"
    assert vision["capability"] == "florence-2"
    assert vision["offering"] == "florence-2-large"
    # Recorded capabilities are NOT bound (recipe supplies them synthetically).
    assert "transcribe" not in bindings
    assert "chat" not in bindings
    assert broker.resolved == [VISION_SCREEN_TASK]


def test_endpoint_leaves_provider_vision_catalog_owned() -> None:
    broker = _VisionOnlyBroker()
    bindings = rt._bindings_from_broker(
        _auto_clipper_like_pack(), broker, provider="endpoint"
    )
    # Provider-bound tasks stay catalog-owned; nothing is bound from runners.toml.
    assert bindings == {}
    assert broker.resolved == []


def _build_params(provider: str, bindings: Dict[str, Any], tmp_path: Path) -> Dict[str, Any]:
    session = SimpleNamespace(session_id="sess_test")
    return SessionRuntime()._build_runtime_parameters(
        {"provider": provider, "source": str(tmp_path / "recording.mp4")},
        session=session,
        session_dir=tmp_path,
        duration_seconds=60,
        capability_bindings=bindings,
    )


def test_runner_carries_vision_binding_into_workflow_init(tmp_path: Path) -> None:
    broker = _VisionOnlyBroker()
    bindings = rt._bindings_from_broker(
        _auto_clipper_like_pack(), broker, provider="runner"
    )
    params = _build_params("runner", bindings, tmp_path)

    assert params["florence2_runner_url"] == "http://florence2-runner:8080"
    assert params["vision_livepeer_capability"] == "florence-2"
    assert params["vision_livepeer_offering"] == "florence-2-large"
    assert params["model_id"] == "florence-2-large"
    # Self-hosted direct path, not the paid catalog remote.
    assert params["vision_backend"] == "remote"


def test_endpoint_keeps_catalog_vision_and_no_self_hosted_binding(tmp_path: Path) -> None:
    params = _build_params("endpoint", {}, tmp_path)

    # Endpoint is catalog-owned: no static self-hosted URL/model id is injected.
    assert params["vision_backend"] == "livepeer_remote"
    assert params["florence2_runner_url"] == ""
    assert not params.get("model_id")
    assert params["vision_livepeer_offering"] == ""
    assert params["vision_livepeer_capability"] == ""
