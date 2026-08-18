"""Phase 6 runtime-convergence coverage for construction and direct helpers."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import time
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import audio_transcription
from livepeer_roboflow.capabilities.gateway_sdk import GATEWAY_CONFIGURATION_ENVS
from livepeer_roboflow.capabilities.image_analysis import ImageAnalysisDriver
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    LivepeerRuntime,
    RunLimits,
    execute_livepeer_capability,
)
import livepeer_roboflow.runtime as runtime_module
import livepeer_roboflow.workflow_executor as workflow_executor
import roboflow_livepeer_blocks.image_blocks as image_blocks_module
from roboflow_livepeer_blocks.config import (
    OPEN_CLEARINGHOUSE_API_KEY_ENV,
    OPEN_CLEARINGHOUSE_URL_ENV,
)
from roboflow_livepeer_blocks.image_blocks import LivepeerImageScreenUnderstandingV1


ROOT = Path(__file__).resolve().parents[1]
LIVEPEER_AUDIO = "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1"
LIVEPEER_IMAGE = "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"


class _AudioClient:
    application = "test/audio"
    calls: list[dict[str, Any]] = []

    def __init__(self) -> None:
        type(self).calls = []

    async def transcribe_pcm(
        self,
        pcm: bytes,
        *,
        timeout_seconds: float,
        **kwargs: Any,
    ) -> Mapping[str, Any]:
        assert pcm == b"\0\0"
        assert timeout_seconds > 0
        self.calls.append(dict(kwargs))
        return {
            "status": "completed",
            "text": "phase six transcript",
            "segments": [{"text": "phase six transcript", "start": 0, "end": 1}],
            "actual_units": int(kwargs.get("max_total_units") or 1),
            "job_ids": ["audio-job"],
            "work_ids": ["audio-work"],
        }


class _MalformedAudioClient:
    application = "test/audio"

    async def transcribe_pcm(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
        return {"status": "completed", "segments": []}


class _OverBudgetAudioClient:
    application = "test/audio"

    async def transcribe_pcm(
        self,
        _pcm: bytes,
        *,
        max_total_units: int | None = None,
        **_kwargs: Any,
    ) -> Mapping[str, Any]:
        return {
            "status": "completed",
            "text": "too much",
            "segments": [{"text": "too much", "start": 0, "end": 1}],
            "actual_units": int(max_total_units or 1) + 1,
        }


class _ImageClient:
    application = "test/image"

    async def analyze_image(
        self,
        *,
        image_path: str,
        meeting_context_prompt: str = "",
        tasks: tuple[str, ...] = ("<CAPTION>",),
        timeout_seconds: float,
        **_kwargs: Any,
    ) -> Mapping[str, Any]:
        assert Path(image_path).is_file()
        assert meeting_context_prompt == ""
        assert tasks
        assert timeout_seconds > 0
        return {
            "status": "completed",
            "data": {
                "caption": "phase six image",
                "meeting_context": {"text": meeting_context_prompt},
            },
            "usage": {"images": 1},
            "events": [{"event_type": "image.analyzed"}],
        }


@pytest.fixture(autouse=True)
def _phase6_no_live_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OPEN_CLEARINGHOUSE_API_KEY_ENV, raising=False)
    monkeypatch.delenv(OPEN_CLEARINGHOUSE_URL_ENV, raising=False)
    for name in GATEWAY_CONFIGURATION_ENVS:
        monkeypatch.delenv(name, raising=False)


def test_phase6_structural_single_runtime_construction_location() -> None:
    definitions: list[tuple[str, str]] = []
    forbidden_calls: list[tuple[str, int, str]] = []
    endpoint_provider_constructions: list[tuple[str, int, str]] = []
    package_paths = sorted(
        path
        for package in ("livepeer_roboflow", "roboflow_livepeer_blocks")
        for path in (ROOT / package).rglob("*.py")
        if "__pycache__" not in path.parts
    )
    forbidden_constructor_calls = {
        "EndpointProvider",
        "ExistingClientEndpointTransport",
        "GatewaySDKProvider.from_env",
        "HandlerEndpointTransport",
        "livepeer_roboflow.capabilities.adapters.EndpointProvider",
        "livepeer_roboflow.capabilities.adapters.ExistingClientEndpointTransport",
        "livepeer_roboflow.capabilities.adapters.GatewaySDKProvider.from_env",
        "livepeer_roboflow.capabilities.adapters.HandlerEndpointTransport",
    }
    from roboflow_livepeer_blocks import load_blocks

    default_block_modules = {
        Path(__import__(block.__module__, fromlist=["__file__"]).__file__)
        .resolve()
        .relative_to(ROOT)
        .as_posix()
        for block in load_blocks()
    }
    raw_block_client_calls = {
        "http.client.HTTPConnection",
        "http.client.HTTPSConnection",
        "httpx.AsyncClient",
        "httpx.Client",
        "requests.get",
        "requests.post",
        "requests.request",
        "requests.Session",
        "socket.create_connection",
        "socket.socket",
        "urllib.request.build_opener",
        "urllib.request.Request",
        "urllib.request.urlopen",
        "websockets.connect",
        "websockets.sync.client.connect",
    }
    block_provider_factory_calls = {
        "create_endpoint_modules_provider",
        "LivepeerModulesProvider.from_env",
        "require_livepeer_modules_provider",
        "livepeer_roboflow.runtime.create_endpoint_modules_provider",
        "roboflow_livepeer_blocks.providers.LivepeerModulesProvider.from_env",
        "roboflow_livepeer_blocks.providers.require_livepeer_modules_provider",
    }
    for path in package_paths:
        relative = str(path.relative_to(ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        import_aliases = _import_aliases(tree)
        parents: dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                parents[child] = parent
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name == "create_livepeer_runtime":
                    definitions.append((relative, node.name))
                if node.name == "_direct_capability_client":
                    forbidden_calls.append((relative, node.lineno, node.name))
            if isinstance(node, ast.Call):
                name = _resolved_call_name(node.func, import_aliases)
                if name in forbidden_constructor_calls:
                    forbidden_calls.append((relative, node.lineno, name))
                if (
                    relative in default_block_modules
                    and name in block_provider_factory_calls
                ):
                    forbidden_calls.append((relative, node.lineno, name))
                if name in {
                    "LivepeerModulesProvider",
                    "LivepeerModulesProvider.from_env",
                }:
                    if not (
                        relative == "livepeer_roboflow/runtime.py"
                        and _enclosing_function(node, parents)
                        == "create_endpoint_modules_provider"
                    ):
                        endpoint_provider_constructions.append(
                            (relative, node.lineno, name)
                        )
                if relative in default_block_modules and name in raw_block_client_calls:
                    forbidden_calls.append((relative, node.lineno, name))

    assert definitions == [("livepeer_roboflow/runtime.py", "create_livepeer_runtime")]
    assert forbidden_calls == []
    assert endpoint_provider_constructions == []


def test_phase6_structural_call_scan_resolves_provider_and_http_aliases() -> None:
    tree = ast.parse(
        """
import httpx as hx
import requests as req
import socket as sock_mod
import websockets as ws
from urllib.request import urlopen as open_url
from websockets.sync.client import connect as sync_connect
from livepeer_roboflow.runtime import create_endpoint_modules_provider as factory

hx.Client()
req.Session()
sock_mod.socket()
ws.connect("wss://example.invalid")
sync_connect("wss://example.invalid")
open_url("https://example.invalid")
factory(environ={"LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY": "block-held"})
"""
    )
    aliases = _import_aliases(tree)
    observed = {
        _resolved_call_name(node.func, aliases)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }

    assert {
        "httpx.Client",
        "requests.Session",
        "socket.socket",
        "websockets.connect",
        "websockets.sync.client.connect",
        "urllib.request.urlopen",
        "livepeer_roboflow.runtime.create_endpoint_modules_provider",
    } <= observed


def test_transcribe_direct_success_matches_authored_workflow_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0",
    )
    monkeypatch.setattr(runtime_module, "_UnconfiguredEndpointAudioTranscriptionClient", _AudioClient)

    rc = cli.main(
        ["transcribe", str(audio_path), "--provider", "endpoint", "--json"]
    )
    direct_result = json.loads(capsys.readouterr().out)["capability_result"]

    workflow_result = workflow_executor.run_workflow(
        _audio_workflow(str(audio_path)),
        provider="endpoint",
        timeout_seconds=30,
    ).outputs[0]["result"]

    assert rc == 0
    assert direct_result["status"] == workflow_result["status"] == "completed"
    assert direct_result["data"] == workflow_result["data"]
    assert direct_result["provider_metadata"]["driver_id"] == (
        workflow_result["provider_metadata"]["driver_id"]
    )
    assert direct_result["provider_metadata"]["provider"] == "endpoint"


def test_transcribe_direct_max_total_units_is_command_wide_not_per_chunk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0",
    )
    monkeypatch.setattr(runtime_module, "_UnconfiguredEndpointAudioTranscriptionClient", _AudioClient)

    rc = cli.main(
        [
            "transcribe",
            str(audio_path),
            "--provider",
            "endpoint",
            "--max-total-units",
            "2",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert _AudioClient.calls == [
        {
            "chunk_size_seconds": 10.0,
            "capability": "openai:audio-transcriptions",
            "offering": "whisper-large-v3",
            "response_format": "json",
            "max_total_units": 2,
            "max_total_units_per_chunk": None,
        }
    ]
    assert payload["capability_result"]["provider_metadata"]["request_bounds"][
        "max_total_units"
    ] == 2
    assert payload["capability_result"]["provider_metadata"]["request_bounds"][
        "max_total_units_per_chunk"
    ] is None


def test_transcribe_direct_max_total_units_rejects_provider_overrun(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0",
    )
    monkeypatch.setattr(
        runtime_module,
        "_UnconfiguredEndpointAudioTranscriptionClient",
        _OverBudgetAudioClient,
    )

    rc = cli.main(
        [
            "transcribe",
            str(audio_path),
            "--provider",
            "endpoint",
            "--max-total-units",
            "2",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["error_code"] == "audio_max_total_units_exceeded"


def test_direct_gateway_helpers_require_max_price_before_client_construction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    image_path = tmp_path / "image.jpg"
    image_path.write_bytes(b"fixture")

    def forbidden_client(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("gateway client construction attempted without max price")

    monkeypatch.setattr(
        runtime_module,
        "_GatewaySDKUnavailableAudioTranscriptionClient",
        forbidden_client,
    )
    monkeypatch.setattr(
        runtime_module,
        "_GatewaySDKUnavailableImageAnalysisClient",
        forbidden_client,
    )

    transcribe_rc = cli.main(
        ["transcribe", str(audio_path), "--provider", "gateway_sdk", "--json"]
    )
    transcribe = json.loads(capsys.readouterr().out)
    analyze_rc = cli.main(
        ["analyze", str(image_path), "--provider", "gateway_sdk", "--json"]
    )
    analyze = json.loads(capsys.readouterr().out)

    assert transcribe_rc == analyze_rc == 1
    assert transcribe["error_code"] == "gateway_max_price_required"
    assert analyze["error_code"] == "gateway_max_price_required"


def test_transcribe_direct_failure_safe_code_matches_authored_workflow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"fixture")
    monkeypatch.setattr(
        audio_transcription,
        "materialize_pcm16_mono_16khz",
        lambda _path: b"\0\0",
    )
    monkeypatch.setattr(
        runtime_module,
        "_UnconfiguredEndpointAudioTranscriptionClient",
        _MalformedAudioClient,
    )

    rc = cli.main(
        ["transcribe", str(audio_path), "--provider", "endpoint", "--json"]
    )
    direct = json.loads(capsys.readouterr().out)
    with pytest.raises(FiniteWorkflowError) as exc_info:
        workflow_executor.run_workflow(
            _audio_workflow(str(audio_path)),
            provider="endpoint",
            timeout_seconds=30,
        )

    assert rc == 1
    assert direct["error_code"] == exc_info.value.code == "malformed_result"


def test_image_block_missing_runtime_fails_before_credentials_discovery_or_provider_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(OPEN_CLEARINGHOUSE_API_KEY_ENV, "must-not-be-read")

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("provider, credential, network, or image work attempted")

    assert not hasattr(image_blocks_module, "init_open_clearinghouse_api_key")
    assert not hasattr(image_blocks_module, "LivepeerModulesProvider")
    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(forbidden),
    )

    block = LivepeerImageScreenUnderstandingV1()
    with pytest.raises(FiniteWorkflowError) as exc_info:
        block.run(
            image=object(),
            provider="gateway_sdk",
            vision_backend="livepeer_remote",
        )

    assert exc_info.value.code == "livepeer_runtime_missing"


def test_analyze_direct_success_matches_injected_block_runtime_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    image_path = tmp_path / "frame.jpg"
    image_path.write_bytes(b"image")
    monkeypatch.setattr(runtime_module, "_UnconfiguredEndpointImageAnalysisClient", _ImageClient)
    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(_write_image),
    )

    rc = cli.main(
        [
            "analyze",
            str(image_path),
            "--provider",
            "endpoint",
            "--json",
        ]
    )
    direct_result = json.loads(capsys.readouterr().out)["capability_result"]
    workflow_output = workflow_executor.run_workflow(
        _image_workflow(),
        provider="endpoint",
        timeout_seconds=30,
        engine_factory=_image_engine_factory(tmp_path),
    ).outputs[0]
    workflow_result = workflow_output["result"]

    assert rc == 0
    assert direct_result["status"] == workflow_result["status"] == "completed"
    assert direct_result["data"] == workflow_result["data"]
    assert direct_result["provider_metadata"]["driver_id"] == (
        workflow_result["provider_metadata"]["driver_id"]
    )
    assert direct_result["provider_metadata"]["provider"] == "endpoint"


def test_image_runtime_rejects_multiple_frames_before_provider_work(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Runtime:
        async def execute(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
            raise AssertionError("runtime provider work attempted")

    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("image write attempted"))),
    )
    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=_Runtime())

    with pytest.raises(ValueError, match="exactly one extracted frame"):
        block.run(
            image=[object(), object()],
            output_dir=str(tmp_path),
            max_total_units=1,
        )


def test_image_runtime_allows_one_paid_operation_per_block_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Runtime:
        calls = 0

        async def execute(self, *_args: Any, **_kwargs: Any) -> Mapping[str, Any]:
            self.calls += 1
            return {
                "status": "completed",
                "data": {"caption": "once"},
                "usage": {"images": 1},
                "events": [],
                "provider_metadata": {"provider": "endpoint"},
            }

    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(_write_image),
    )
    runtime = _Runtime()
    block = LivepeerImageScreenUnderstandingV1(livepeer_runtime=runtime)

    first = block.run(
        image=object(),
        output_dir=str(tmp_path),
        max_total_units=1,
    )

    assert first[0]["status"] == "completed"
    assert runtime.calls == 1
    with pytest.raises(RuntimeError, match="more than one operation"):
        block.run(
            image=object(),
            output_dir=str(tmp_path),
            max_total_units=1,
        )
    assert runtime.calls == 1


def test_missing_provider_configuration_and_driver_binding_have_distinct_safe_codes() -> None:
    class _UnboundDriver:
        driver_id = "test.unbound-driver@v1"

        async def prepare(
            self, inputs: Mapping[str, Any], *, deadline: float
        ) -> Mapping[str, Any]:
            del deadline
            return dict(inputs)

        async def invoke(
            self, application: Any, prepared: Mapping[str, Any]
        ) -> Mapping[str, Any]:
            del application, prepared
            return {}

        def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
            return dict(result)

    with pytest.raises(FiniteWorkflowError) as missing_provider:
        execute_livepeer_capability(ImageAnalysisDriver(), {}, provider=None)

    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 10,
            cancellation=CancellationState(),
        ),
    )
    with pytest.raises(FiniteWorkflowError) as missing_driver:
        runtime_module.run_async_sync(runtime.execute(_UnboundDriver(), {}))

    assert missing_provider.value.code == "provider_required"
    assert missing_driver.value.code == "driver_unsupported"
    assert missing_provider.value.code != missing_driver.value.code


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _call_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return ""


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                bound_name = alias.asname or alias.name.split(".")[0]
                aliases[bound_name] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name == "*":
                    continue
                bound_name = alias.asname or alias.name
                aliases[bound_name] = f"{node.module}.{alias.name}"
    return aliases


def _resolved_call_name(node: ast.AST, aliases: Mapping[str, str]) -> str:
    name = _call_name(node)
    if not name:
        return ""
    head, separator, tail = name.partition(".")
    if head not in aliases:
        return name
    resolved = aliases[head]
    return f"{resolved}{separator}{tail}" if separator else resolved


def _enclosing_function(node: ast.AST, parents: Mapping[ast.AST, ast.AST]) -> str:
    current = parents.get(node)
    while current is not None:
        if isinstance(current, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return current.name
        current = parents.get(current)
    return ""


def _audio_workflow(audio_path: str) -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_AUDIO,
                "name": "transcribe",
                "audio_path": audio_path,
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "result",
                "selector": "$steps.transcribe.result",
            }
        ],
    }


def _image_workflow() -> dict[str, Any]:
    return {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": LIVEPEER_IMAGE,
                "name": "analyze",
                "image": "$inputs.image",
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "result",
                "selector": "$steps.analyze.result",
            }
        ],
    }


def _image_engine_factory(tmp_path: Path) -> Any:
    def factory(
        workflow: Mapping[str, Any],
        init_parameters: Mapping[str, Any],
        load_livepeer_plugin: bool,
    ) -> Any:
        assert workflow["steps"][0]["type"] == LIVEPEER_IMAGE
        assert load_livepeer_plugin is True

        class _Engine:
            def run(self, runtime_parameters: Mapping[str, Any]) -> list[dict[str, Any]]:
                del runtime_parameters
                block = LivepeerImageScreenUnderstandingV1(
                    livepeer_runtime=init_parameters[
                        workflow_executor.LIVEPEER_RUNTIME_INIT_PARAMETER
                    ]
                )
                result = block.run(
                    image=object(),
                    output_dir=str(tmp_path),
                    max_total_units=1,
                    analysis_mode="image_understanding",
                )[0]["result"]
                return [{"result": result}]

        return _Engine()

    return factory


def _write_image(
    _image: Any,
    directory: Path,
    index: int,
    *,
    bound_for_paid: bool,
) -> Path:
    assert bound_for_paid is True
    path = directory / f"runtime-frame-{index}.jpg"
    path.write_bytes(b"image")
    return path
