"""M4 single-block authoring, execution, persistence, and fail-closed tests."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import copy
import os
from pathlib import Path
import subprocess
import sys
import textwrap
from typing import Any, Mapping, get_args

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
    CapabilityRegistry,
    HandlerEndpointTransport,
    RunnerProvider,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TextCompletionCapabilityAdapter,
)
from livepeer_roboflow.finite_workflow import (
    FiniteWorkflowError,
    load_finite_workflow,
    parse_typed_workflow_inputs,
    run_finite_workflow,
    validate_finite_workflow,
)
from livepeer_roboflow.goldens import build_golden_workflow
from roboflow_livepeer_blocks import load_blocks
from roboflow_livepeer_blocks.authoring import WorkflowBuilder
from roboflow_livepeer_blocks.text_completion import LivepeerTextCompletionV1

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "example-workflows/text-completion-single-block.json"
BLIND_WORKFLOW = ROOT / "tests/fixtures/decision019-blind-authored-workflow.json"
BLIND_WORKFLOW_SHA256 = "ab33b937c22ae9f9496db403a015255948c88dd5d09e4f9c8f94abaf9492cef1"


def _response(**extra: Any) -> Mapping[str, Any]:
    return {
        "id": "m4-recorded",
        "object": "chat.completion",
        "model": "recorded/m4",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
        **extra,
    }


def _recorded_runner_adapter(
    *, handler: Any | None = None, calls: list[Any] | None = None
) -> TextCompletionCapabilityAdapter:
    entry = CapabilityManifestEntry(
        capability="text.completion",
        offering="m4-recorded-loopback",
        tasks=("text.completion",),
        transports=("http-json",),
        providers=("runner",),
        sources=("m4-recorded-fixture",),
        runner_app="recorded/m4",
        work_unit="seconds",
        configured=True,
        provider_availability={"runner": True},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={"execution_mode": "recorded_local"},
    )

    def recorded(*, invocation: Any, entry: Any) -> Mapping[str, Any]:
        if calls is not None:
            calls.append((invocation, entry))
        return (handler or (lambda: _response()))()

    return TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([entry]),
        providers={
            "runner": RunnerProvider(
                HandlerEndpointTransport({"complete_text": recorded})
            )
        },
    )


class _StockShapeEngine:
    """Small injected engine used only when installed Roboflow is unavailable."""

    def __init__(self, workflow: Mapping[str, Any], init: Mapping[str, Any]) -> None:
        self.workflow = workflow
        self.adapter = init["roboflow_livepeer_blocks.text_completion_adapter"]

    def run(self, *, runtime_parameters: Mapping[str, Any]) -> list[dict[str, Any]]:
        [step] = self.workflow["steps"]

        def resolve(value: Any) -> Any:
            if isinstance(value, str) and value.startswith("$inputs."):
                return runtime_parameters[value[len("$inputs.") :]]
            return value

        block = LivepeerTextCompletionV1(self.adapter)
        block_result = block.run(
            prompt=resolve(step["prompt"]),
            provider=resolve(step["provider"]),
            offering=resolve(step.get("offering", "")),
            max_tokens=resolve(step.get("max_tokens", 1)),
            temperature=resolve(step.get("temperature", 0)),
        )
        return [
            {
                output["name"]: block_result[
                    output["selector"].rsplit(".", 1)[-1]
                ]
                for output in self.workflow["outputs"]
            }
        ]


def _engine_factory(
    workflow: Mapping[str, Any], init: Mapping[str, Any]
) -> _StockShapeEngine:
    return _StockShapeEngine(workflow, init)


def _validated() -> Any:
    workflow = load_finite_workflow(GOLDEN)
    inputs = parse_typed_workflow_inputs(
        workflow, ['prompt="Reply with OK."', 'provider="runner"']
    )
    return validate_finite_workflow(
        workflow,
        inputs=inputs,
        provider="runner",
        max_cost_usd=0,
    )


def test_exactly_one_registered_task_discriminator_is_globally_unique() -> None:
    owners: dict[str, str] = {}
    for block in load_blocks():
        literals = [
            value
            for value in get_args(block.get_manifest().model_fields["type"].annotation)
            if isinstance(value, str)
        ]
        for literal in literals:
            assert literal not in owners, f"duplicate {literal}: {owners[literal]}"
            owners[literal] = block.__name__
    assert owners["livepeer_text_completion@v1"] == "LivepeerTextCompletionV1"
    assert sum(value == "LivepeerTextCompletionV1" for value in owners.values()) == 1
    assert not any(
        marker in "livepeer_text_completion@v1"
        for marker in ("qwen", "vllm", "pymt", "gateway_sdk", "endpoint")
    )


def test_manifest_and_builder_match_the_exact_m4_contract() -> None:
    manifest = LivepeerTextCompletionV1.get_manifest()
    outputs = [item.name for item in manifest.describe_outputs()]
    assert outputs == ["text", "result", "usage", "events"]
    builder = WorkflowBuilder()
    prompt = builder.input("prompt", default_value="Reply with OK.")
    provider = builder.input("provider", default_value="gateway_sdk")
    completion = builder.text_completion(
        "completion", prompt=prompt, provider=provider, max_tokens=1, temperature=0
    )
    for output in outputs:
        builder.output(output, completion.output(output))
    assert builder.to_dict() == json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_golden_is_cataloged_and_contains_no_provider_internals() -> None:
    build = build_golden_workflow("text-completion-single-block")
    assert build.workflow == json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert build.sha256 == hashlib.sha256(GOLDEN.read_bytes()).hexdigest()
    serialized = GOLDEN.read_text(encoding="utf-8").lower()
    for forbidden in (
        "signer",
        "payment",
        "manifest",
        "settlement",
        "reservation",
        "session",
        "credential",
        "secret",
    ):
        assert forbidden not in serialized


def test_recorded_t1_delegates_once_and_persists_recomputable_contract(
    tmp_path: Path,
) -> None:
    calls: list[Any] = []
    result = run_finite_workflow(
        _validated(),
        max_cost_usd=0,
        session_dir=tmp_path / "run",
        adapter=_recorded_runner_adapter(calls=calls),
        engine_factory=_engine_factory,
    )
    assert result.state == "completed"
    assert len(calls) == 1
    persisted = json.loads(Path(result.result_path).read_text(encoding="utf-8"))
    [output] = persisted
    assert output["text"] == "OK"
    assert output["result"]["provider"] == "runner"
    assert output["result"]["provider_metadata"]["provider_fallback"] is False
    assert output["usage"]["operation_count"] == 1
    assert result.result_sha256 == hashlib.sha256(
        json.dumps(
            persisted,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()
    metadata = json.loads(Path(result.run_metadata_path).read_text(encoding="utf-8"))
    assert metadata["workflow_sha256"] == result.workflow_sha256
    assert metadata["inputs_sha256"] == result.inputs_sha256
    assert metadata["result_sha256"] == result.result_sha256
    assert metadata["status"] == "completed"
    assert metadata["recorded"] is True
    assert metadata["testing_tier"] == "T1"
    assert metadata["t2_eligible"] is False
    assert metadata["provider_metadata"]["provider_fallback"] is False
    status = json.loads(Path(result.status_path).read_text(encoding="utf-8"))
    assert status["state"] == "completed"
    assert status["operation_count"] == 1
    assert Path(result.events_path).read_text(encoding="utf-8").count("\n") >= 2
    assert Path(result.artifact_manifest_path).read_bytes() == Path(
        result.artifact_manifest_alias_path
    ).read_bytes()
    assert Path(result.search_index_path).is_file()
    for path in Path(result.session_dir).rglob("*"):
        if path.is_file():
            serialized = path.read_text(encoding="utf-8")
            assert "Bearer " not in serialized
            assert "LIVEPEER_GATEWAY_TOKEN" not in serialized


def test_direct_and_stock_shape_workflow_share_the_normalized_contract() -> None:
    adapter = _recorded_runner_adapter()
    direct = adapter.call(
        {
            "prompt": "Reply with OK.",
            "max_tokens": 1,
            "temperature": 0,
            "stream": False,
            "operation_count": 1,
        },
        provider="runner",
        capability="text.completion",
        offering=None,
        options={
            "timeout_seconds": 5.0,
            "budget": {
                "max_cost_usd": 0,
                "expected_units": 1,
                "max_total_units": 1,
            },
        },
    )
    engine = _engine_factory(
        _validated().workflow,
        {"roboflow_livepeer_blocks.text_completion_adapter": adapter},
    )
    [workflow] = engine.run(
        runtime_parameters={"prompt": "Reply with OK.", "provider": "runner"}
    )
    assert workflow["result"] == direct
    assert workflow["usage"] == direct["usage"]
    assert workflow["events"] == direct["events"]


@pytest.mark.parametrize(
    ("entries", "provider", "code"),
    [
        (['prompt="ok"', 'provider="runner"', 'extra=1'], "runner", "workflow_input_undeclared"),
        (['prompt="ok"'], "runner", "provider_mismatch"),
        (['prompt={"bad":true}', 'provider="runner"'], "runner", "workflow_input_type_invalid"),
        (['prompt="ok"', 'provider="gateway_sdk"'], "runner", "provider_mismatch"),
    ],
)
def test_bad_inputs_and_provider_mismatch_fail_before_adapter_selection(
    entries: list[str], provider: str, code: str
) -> None:
    workflow = load_finite_workflow(GOLDEN)
    with pytest.raises(FiniteWorkflowError) as captured:
        inputs = parse_typed_workflow_inputs(workflow, entries)
        validate_finite_workflow(
            workflow, inputs=inputs, provider=provider, max_cost_usd=0
        )
    assert captured.value.code == code


def test_unregistered_and_provider_internal_workflows_fail_closed() -> None:
    workflow = dict(load_finite_workflow(GOLDEN))
    workflow["steps"] = [dict(workflow["steps"][0])]
    inputs = {"prompt": "ok", "provider": "runner"}
    workflow["steps"][0]["type"] = "unknown/block@v1"
    with pytest.raises(FiniteWorkflowError, match="unregistered") as unregistered:
        validate_finite_workflow(
            workflow, inputs=inputs, provider="runner", max_cost_usd=0
        )
    assert unregistered.value.code == "workflow_block_unregistered"
    workflow["steps"][0]["type"] = "livepeer_text_completion@v1"
    workflow["steps"][0]["signer"] = "$inputs.prompt"
    with pytest.raises(FiniteWorkflowError) as captured:
        validate_finite_workflow(
            workflow, inputs=inputs, provider="runner", max_cost_usd=0
        )
    assert captured.value.code == "workflow_provider_internal_forbidden"


def test_hostile_control_claim_never_persists_response(
    tmp_path: Path,
) -> None:
    with pytest.raises(RuntimeError, match="control_claim"):
        run_finite_workflow(
            _validated(),
            max_cost_usd=0,
            session_dir=tmp_path / "hostile",
            adapter=_recorded_runner_adapter(
                handler=lambda: _response(
                    provider_metadata={"decision_013_verified": True},
                    Authorization="Bearer hostile-secret",
                )
            ),
            engine_factory=_engine_factory,
        )
    assert not (tmp_path / "hostile/workflow-result.json").exists()
    status = (tmp_path / "hostile/status.json").read_text(encoding="utf-8")
    assert "hostile-secret" not in status
    assert "decision_013_verified" not in status


def test_cli_run_workflow_is_stable_and_inputs_are_hash_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    monkeypatch.setattr(cli, "_finite_workflow_adapter", lambda *_: _recorded_runner_adapter())
    monkeypatch.setattr(finite, "_validate_stock_graph", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(finite, "_stock_engine", _engine_factory)
    rc = cli.main(
        [
            "run",
            "--workflow",
            str(GOLDEN),
            "--input",
            'prompt="Reply with OK."',
            "--input",
            'provider="runner"',
            "--provider",
            "runner",
            "--max-cost-usd",
            "0",
            "--session-dir",
            str(tmp_path / "cli-run"),
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["command"] == "run"
    assert payload["ok"] is True
    result = payload["result"]
    assert result["provider"] == "runner"
    assert result["budgets"]["max_total_operations"] == 1
    assert set(result["inputs"]) == {"hashes"}
    assert "Reply with OK." not in json.dumps(payload)


@pytest.mark.parametrize(
    "key",
    (
        "api_key",
        "ApiKey",
        "API-KEY",
        "signer_url",
        "SignerURL",
        "signer_headers",
        "payment_envelope",
        "PaymentEnvelope",
        "session_id",
        "SessionID",
    ),
)
def test_compound_provider_internal_keys_fail_recursively(key: str) -> None:
    workflow = copy.deepcopy(load_finite_workflow(GOLDEN))
    workflow["steps"][0]["nested"] = {"deeper": {key: "hostile"}}
    with pytest.raises(FiniteWorkflowError) as captured:
        validate_finite_workflow(
            workflow,
            inputs={"prompt": "ok", "provider": "runner"},
            provider="runner",
            max_cost_usd=0,
        )
    assert captured.value.code == "workflow_provider_internal_forbidden"


@pytest.mark.parametrize(
    "default_value",
    (
        {"api_key": "sk-live-hostile"},
        {"SignerHeaders": {"Authorization": "Bearer hostile"}},
        {"paymentEnvelope": {"value": 1}},
        "Bearer hostile",
    ),
)
def test_workflow_defaults_fail_closed_before_input_resolution(default_value: Any) -> None:
    workflow = copy.deepcopy(load_finite_workflow(GOLDEN))
    workflow["inputs"][0]["default_value"] = default_value
    with pytest.raises(FiniteWorkflowError) as captured:
        parse_typed_workflow_inputs(workflow, ['provider="runner"'])
    assert captured.value.code == "workflow_input_default_forbidden"


def test_exact_blind_workflow_fixture_and_ordinary_defaults_are_accepted() -> None:
    assert hashlib.sha256(BLIND_WORKFLOW.read_bytes()).hexdigest() == BLIND_WORKFLOW_SHA256
    workflow = load_finite_workflow(BLIND_WORKFLOW)
    assert parse_typed_workflow_inputs(workflow, []) == {
        "prompt": "Reply with OK.",
        "provider": "gateway_sdk",
    }


def test_public_validate_and_run_share_default_and_error_path(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    shared_calls: list[tuple[str, bool]] = []
    real_shared = cli._prepare_public_finite_workflow

    def shared(path: Path, args: Any, *, infer_configuration: bool) -> Any:
        shared_calls.append((str(path), infer_configuration))
        return real_shared(path, args, infer_configuration=infer_configuration)

    monkeypatch.setattr(cli, "_prepare_public_finite_workflow", shared)
    monkeypatch.setattr(finite, "_validate_stock_graph", lambda _workflow: None)

    assert cli.main(
        [
            "validate", str(BLIND_WORKFLOW), "--provider", "gateway_sdk",
                "--max-price-wei", "1000", "--json",
        ]
    ) == 0
    validated = json.loads(capsys.readouterr().out)
    assert validated["ok"] is True

    def provider_reached(*_args: Any) -> Any:
        raise FiniteWorkflowError(
            "provider_construction_reached", "shared workflow validation passed"
        )

    monkeypatch.setattr(cli, "_finite_workflow_adapter", provider_reached)
    assert cli.main(
        [
            "run", "--workflow", str(BLIND_WORKFLOW), "--provider", "gateway_sdk",
            "--max-price-wei", "1000", "--json",
        ]
    ) == 1
    run = json.loads(capsys.readouterr().out)
    assert run["error_code"] == "provider_construction_reached"
    assert shared_calls == [
        (str(BLIND_WORKFLOW), True),
        (str(BLIND_WORKFLOW), False),
    ]


@pytest.mark.parametrize("failure_kind", ("secret_default", "stock_graph"))
def test_public_validate_and_run_return_identical_validation_error(
    failure_kind: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    workflow = copy.deepcopy(load_finite_workflow(BLIND_WORKFLOW))
    path = tmp_path / "workflow.json"
    if failure_kind == "secret_default":
        workflow["inputs"][0]["default_value"] = "Bearer hostile"
    path.write_text(json.dumps(workflow), encoding="utf-8")
    if failure_kind == "stock_graph":
        def reject_stock(_workflow: Mapping[str, Any]) -> None:
            raise FiniteWorkflowError(
                "workflow_graph_invalid",
                "workflow failed installed Roboflow graph validation",
            )

        monkeypatch.setattr(finite, "_validate_stock_graph", reject_stock)

    common = [
        "--provider", "gateway_sdk", "--max-price-wei", "1000", "--json",
    ]
    assert cli.main(["validate", str(path), *common]) == 1
    validate_payload = json.loads(capsys.readouterr().out)
    assert cli.main(["run", "--workflow", str(path), *common]) == 1
    run_payload = json.loads(capsys.readouterr().out)
    assert validate_payload["error_code"] == run_payload["error_code"]
    assert validate_payload["error"] == run_payload["error"]


def test_credential_shaped_input_name_and_embedded_url_fail_closed() -> None:
    named = copy.deepcopy(load_finite_workflow(GOLDEN))
    named["inputs"].append({"type": "WorkflowParameter", "name": "apiKey"})
    with pytest.raises(FiniteWorkflowError) as captured:
        parse_typed_workflow_inputs(
            named, ['prompt="ok"', 'provider="runner"', 'apiKey="hostile"']
        )
    assert captured.value.code == "workflow_input_name_forbidden"

    url = copy.deepcopy(load_finite_workflow(GOLDEN))
    url["steps"][0]["offering"] = "http://127.0.0.1:9/private"
    with pytest.raises(FiniteWorkflowError) as captured:
        validate_finite_workflow(
            url,
            inputs={"prompt": "ok", "provider": "runner"},
            provider="runner",
            max_cost_usd=0,
        )
    assert captured.value.code == "workflow_embedded_url_forbidden"


def test_additional_or_non_parameter_workflow_inputs_are_not_admitted() -> None:
    workflow = copy.deepcopy(load_finite_workflow(GOLDEN))
    workflow["inputs"].append({"type": "WorkflowImage", "name": "image"})
    with pytest.raises(FiniteWorkflowError) as captured:
        validate_finite_workflow(
            workflow,
            inputs={"prompt": "ok", "provider": "runner", "image": "x"},
            provider="runner",
            max_cost_usd=0,
        )
    assert captured.value.code == "workflow_input_profile_not_admitted"


def test_cycle_graph_validation_precedes_adapter_construction(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    workflow = copy.deepcopy(load_finite_workflow(GOLDEN))
    workflow["steps"][0]["prompt"] = "$steps.completion.text"
    calls = {"stock": 0, "adapter": 0}

    def stock(_workflow: Mapping[str, Any]) -> None:
        calls["stock"] += 1
        raise FiniteWorkflowError("workflow_cycle_detected", "workflow graph contains a cycle")

    def adapter(*_args: Any) -> Any:
        calls["adapter"] += 1
        raise AssertionError("adapter must not be constructed")

    monkeypatch.setattr(finite, "_validate_stock_graph", stock)
    monkeypatch.setattr(cli, "_finite_workflow_adapter", adapter)
    monkeypatch.setattr(cli, "load_finite_workflow", lambda _path: workflow)
    rc = cli.main(
        [
            "run", "--workflow", str(GOLDEN),
            "--input", 'prompt="ok"', "--input", 'provider="runner"',
            "--provider", "runner", "--max-cost-usd", "0", "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert "workflow graph contains a cycle" in payload["error"]
    assert payload["error_code"] == "workflow_cycle_detected"
    assert calls == {"stock": 1, "adapter": 0}


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    (
        (lambda workflow: workflow["steps"][0].__setitem__("max_tokens", 17), "text_completion_max_tokens_invalid"),
        (lambda workflow: workflow["steps"][0].pop("provider"), "workflow_step_invalid"),
        (lambda workflow: workflow["outputs"][0].__setitem__("selector", "$bad"), "workflow_selector_invalid"),
        (lambda workflow: workflow.__setitem__("steps", "bad"), "workflow_invalid"),
    ),
)
def test_malformed_workflows_raise_stable_typed_summaries(
    mutation: Any, expected_code: str
) -> None:
    workflow = copy.deepcopy(load_finite_workflow(GOLDEN))
    mutation(workflow)
    with pytest.raises(FiniteWorkflowError) as captured:
        validate_finite_workflow(
            workflow,
            inputs={"prompt": "ok", "provider": "runner"},
            provider="runner",
            max_cost_usd=0,
        )
    assert captured.value.code == expected_code
    assert "Details provided in inner error" not in captured.value.summary


def test_public_recorded_local_cli_path_uses_real_adapter_surface(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    monkeypatch.setattr(finite, "_validate_stock_graph", lambda *_args: None)
    monkeypatch.setattr(finite, "_stock_engine", _engine_factory)
    rc = cli.main(
        [
            "run", "--workflow", str(GOLDEN), "--recorded-local",
            "--input", 'prompt="runtime private prompt"',
            "--input", 'provider="runner"', "--provider", "runner",
            "--max-cost-usd", "0", "--session-dir", str(tmp_path / "public"),
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["provider_metadata"]["execution_mode"] == "recorded_local"
    assert payload["text"] == "OK"
    assert payload["cost"]["native"]["authorized_wei"]["value"] == 0
    assert payload["cost"]["native"]["paid_wei"]["value"] == 0
    assert payload["cost"]["usd"] == {
        "status": "unknown",
        "actual": None,
        "source": None,
    }
    metadata = json.loads((tmp_path / "public/run-metadata.json").read_text())
    assert metadata["cost"] == payload["cost"]
    assert metadata["recorded"] is True
    assert metadata["testing_tier"] == "T1"
    assert metadata["t2_eligible"] is False
    persisted_workflow = tmp_path / "public/workflow.json"
    assert json.loads(persisted_workflow.read_text()) == json.loads(GOLDEN.read_text())
    artifact_workflow = tmp_path / "public/artifacts/workflow.json"
    assert artifact_workflow.read_bytes() == persisted_workflow.read_bytes()
    assert hashlib.sha256(
        json.dumps(json.loads(persisted_workflow.read_text()), sort_keys=True,
                   separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest() == metadata["workflow_sha256"]
    for path in (tmp_path / "public").rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "runtime private prompt" not in text
            assert "Bearer " not in text
            assert "api_key" not in text.casefold()


def test_public_authored_workflow_self_configures_stock_runtime(
    tmp_path: Path,
) -> None:
    if importlib.util.find_spec("inference") is None:
        pytest.skip("installed stock Roboflow is optional in the source test environment")
    workflow = {
        "version": "1.0",
        "inputs": [
            {"type": "WorkflowParameter", "name": "prompt"},
            {"type": "WorkflowParameter", "name": "provider"},
        ],
        "steps": [
            {
                "type": "livepeer_text_completion@v1",
                "name": "independent_completion",
                "prompt": "$inputs.prompt",
                "provider": "$inputs.provider",
                "offering": "",
                "max_tokens": 1,
                "temperature": 0,
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": name,
                "selector": f"$steps.independent_completion.{name}",
            }
            for name in ("text", "result", "usage", "events")
        ],
    }
    authored = tmp_path / "independently-authored.json"
    authored.write_text(json.dumps(workflow), encoding="utf-8")
    session = tmp_path / "recorded"
    child = textwrap.dedent(
        """
        import contextlib
        import io
        import json
        import os
        import socket
        import sys

        names = (
            "WORKFLOWS_PLUGIN_ONLY_CORE",
            "WORKFLOWS_PLUGINS",
            "DISABLE_VERSION_CHECK",
        )
        assert all(name not in os.environ for name in names)
        attempts = {"socket": 0, "dns": 0}
        def blocked_connect(*_args, **_kwargs):
            attempts["socket"] += 1
            raise AssertionError("offline public workflow test forbids sockets")
        def blocked_dns(*_args, **_kwargs):
            attempts["dns"] += 1
            raise AssertionError("offline public workflow test forbids DNS")
        socket.socket.connect = blocked_connect
        socket.getaddrinfo = blocked_dns

        from livepeer_roboflow import cli

        def invoke(arguments):
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                return cli.main(arguments), json.loads(output.getvalue())

        workflow, session = sys.argv[1:]
        rc, validated = invoke([
            "validate", workflow, "--provider", "gateway_sdk",
            "--input", 'prompt="offline authored fixture"',
            "--input", 'provider="gateway_sdk"',
            "--max-price-wei", "300000000000", "--json",
        ])
        assert rc == 0 and validated["ok"] is True
        assert any(
            item["check"] == "public_workflow_contract" and item["ok"] is True
            for item in validated["checks"]
        )
        assert os.environ["WORKFLOWS_PLUGIN_ONLY_CORE"] == "true"
        assert os.environ["WORKFLOWS_PLUGINS"] == "roboflow_livepeer_blocks"
        assert os.environ["DISABLE_VERSION_CHECK"] == "True"
        rc, completed = invoke([
            "run", "--workflow", workflow, "--recorded-local",
            "--input", 'prompt="offline authored fixture"',
            "--input", 'provider="runner"', "--provider", "runner",
            "--max-cost-usd", "0", "--session-dir", session, "--json",
        ])
        assert rc == 0 and completed["ok"] is True
        assert completed["budgets"]["max_total_operations"] == 1
        assert completed["provider_metadata"]["execution_mode"] == "recorded_local"
        assert attempts == {"socket": 0, "dns": 0}
        print(json.dumps({"ok": True, "attempts": attempts}, sort_keys=True))
        """
    )
    environment = dict(os.environ)
    for name in (
        "WORKFLOWS_PLUGIN_ONLY_CORE",
        "WORKFLOWS_PLUGINS",
        "DISABLE_VERSION_CHECK",
    ):
        environment.pop(name, None)
    environment.update(
        {
            "PIP_NO_INDEX": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1",
            "PYTHONPATH": str(ROOT),
        }
    )
    completed = subprocess.run(
        [sys.executable, "-c", child, str(authored), str(session)],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {
        "attempts": {"dns": 0, "socket": 0},
        "ok": True,
    }


def test_recorded_local_never_constructs_a_production_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import livepeer_roboflow.finite_workflow as finite

    monkeypatch.setattr(finite, "_validate_stock_graph", lambda *_args: None)

    def forbidden_gateway(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("recorded-local must not construct gateway_sdk")

    monkeypatch.setattr(cli, "create_gateway_text_completion_adapter", forbidden_gateway)
    rc = cli.main(
        [
            "run", "--workflow", str(GOLDEN), "--recorded-local",
            "--input", 'prompt="offline"', "--input", 'provider="gateway_sdk"',
            "--provider", "gateway_sdk", "--max-price-wei", "1000",
            "--session-dir", str(tmp_path / "forbidden"), "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_code"] == "recorded_local_provider_mismatch"
    assert not (tmp_path / "forbidden").exists()


def test_dry_run_without_credentials_boolean_is_preserved() -> None:
    from livepeer_roboflow.cli_contract import redact

    assert redact({"dry_run_without_credentials": True}) == {
        "dry_run_without_credentials": True
    }
    assert redact({"dry_run_without_credentials": "unsafe"}) == {
        "dry_run_without_credentials": "[REDACTED]"
    }


def test_cli_rejects_before_adapter_factory(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = 0

    def forbidden(*_: Any) -> Any:
        nonlocal calls
        calls += 1
        raise AssertionError("adapter selected before input validation")

    monkeypatch.setattr(cli, "_finite_workflow_adapter", forbidden)
    rc = cli.main(
        [
            "run",
            "--workflow",
            str(GOLDEN),
            "--input",
            'prompt="ok"',
            "--input",
            'provider="runner"',
            "--input",
            "undeclared=1",
            "--provider",
            "runner",
            "--max-cost-usd",
            "0",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["schema_version"] == "livepeer.cli.v1"
    assert payload["ok"] is False
    assert "undeclared" in payload["error"]
    assert calls == 0


def test_gateway_old_usd_ceiling_flag_rejects_with_migration(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(
        [
            "run",
            "--workflow",
            str(GOLDEN),
            "--provider",
            "gateway_sdk",
            "--max-cost-usd",
            "0.01",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["error_code"] == "gateway_usd_ceiling_unsupported"
    assert "--max-price-wei" in payload["error"]
    assert payload["result"]["cost"]["native"]["authorized_wei"]["value"] == 0


def test_capabilities_exposes_exact_block_schema_without_inventing_route(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest_registry = CapabilityRegistry.from_local_manifests(
        ROOT / "capability-manifests", environ={}, gateway_configured=False
    )
    monkeypatch.setattr(cli, "_capability_registry", lambda _args: manifest_registry)
    assert cli.main(["search", "--task", "text.completion", "--offline", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    [item] = payload["result"]["items"]
    assert item["block_type"] == "livepeer_text_completion@v1"
    assert item["bounded_execution_mode"] == "single_shot"
    assert item["price_unit"] == "seconds"
    assert item["input_schema"]["required"] == ["prompt", "provider"]
    assert item["output_schema"]["required"] == ["text", "result", "usage", "events"]
    assert item["executable"] is False
    assert item["live_refresh_required"] is True
    assert item["price_unit_status"] == "expected_unverified"
    assert "price_value" not in item
    assert item["metadata"]["dry_run_without_credentials"] is False


def test_offline_search_exposes_recorded_local_runner_surface(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(
        [
            "search", "--task", "text.completion", "--provider", "runner",
            "--offline", "--json",
        ]
    ) == 0
    payload = json.loads(capsys.readouterr().out)
    [item] = payload["items"]
    assert item["block_type"] == "livepeer_text_completion@v1"
    assert item["providers"] == ["runner"]
    assert item["metadata"]["execution_mode"] == "recorded_local"
    assert item["metadata"]["recorded"] is True
    assert item["metadata"]["t2_eligible"] is False
    assert item["metadata"]["payment_operation_performed"] is False
    assert item["metadata"]["provider_fallback"] is False


def test_production_budget_and_default_static_gateway_fail_closed() -> None:
    workflow = load_finite_workflow(GOLDEN)
    values = {"prompt": "ok", "provider": "gateway_sdk"}
    with pytest.raises(FiniteWorkflowError) as captured:
        validate_finite_workflow(workflow, inputs=values, provider="gateway_sdk")
    assert captured.value.code == "native_budget_invalid"


def test_current_public_docs_have_one_gateway_canary_surface() -> None:
    paths = (
        ROOT / "README.md",
        ROOT / "skills/livepeer-workflow-construction/SKILL.md",
        ROOT / "skills/livepeer-workflow-construction/references/installation.md",
        ROOT / "skills/livepeer-workflow-construction/references/cli-contract.md",
        ROOT / "docs/operations/finite-text-completion-workflow.md",
        ROOT / "docs/operations/gateway-sdk-m5-paid-workflow-proof.md",
    )
    for path in paths:
        text = path.read_text(encoding="utf-8")
        assert "--max-price-wei" in text, path
        assert "--reporting-cost-usd" not in text, path
        assert "--max-cost-usd 0.01" not in text, path
        assert "Gateway SDK M5 is absent" not in text, path
        assert "supplies the fresh exact route observation required" not in text, path
    readme = paths[0].read_text(encoding="utf-8")
    assert "one bounded" in readme and "not arbitrary Roboflow composition" in readme
    assert "python3.12 -m venv" not in readme
    assert "python3.12 -m pip --version" in readme
    assert "pip install --user --break-system-packages" in readme
    assert "python3.12-venv" in readme

    marker_start = "<!-- decision020-clean-install-start -->"
    marker_end = "<!-- decision020-clean-install-end -->"

    def marked_block(path: Path) -> str:
        text = path.read_text(encoding="utf-8")
        return text.split(marker_start, 1)[1].split(marker_end, 1)[0].strip()

    canonical = marked_block(ROOT / "README.md")
    assert canonical == marked_block(
        ROOT / "skills/livepeer-workflow-construction/references/installation.md"
    )
    assert canonical == marked_block(
        ROOT
        / "plugins/livepeer-agent-media/skills/livepeer-workflow-construction/references/installation.md"
    )
