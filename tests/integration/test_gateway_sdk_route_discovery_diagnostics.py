"""Offline adversarial coverage for route-discovery doctor diagnostics."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

import pytest

livepeer_gateway = pytest.importorskip(
    "livepeer_gateway", reason="route-discovery diagnostics require SDK 1.x"
)
jsonschema = pytest.importorskip(
    "jsonschema", reason="route-discovery diagnostics validate generated route schemas"
)

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import project_live_runner_candidates
from livepeer_roboflow.finite_workflow import (
    FiniteWorkflowError,
    GATEWAY_M5_REVIEWED_APPLICATION,
    GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION,
    load_gateway_route_observation,
)
from tests.support.paths import repo_root


APPLICATION = GATEWAY_M5_REVIEWED_APPLICATION
CAPTURED_AT = "2026-08-16T16:00:00Z"


def _candidate(
    name: str,
    price: Any,
    *,
    app: str = APPLICATION,
    mode: str = "single-shot",
    currency: str = "wei",
    unit: str = "seconds",
    raw: Any = None,
) -> Any:
    return livepeer_gateway.LiveRunnerInstance(
        url=f"https://runner.invalid/{name}",
        app=app,
        runner_id=f"runner-{name}",
        mode=mode,
        orchestrator_url=f"https://orchestrator.invalid/{name}",
        raw=raw,
        price_info=livepeer_gateway.LiveRunnerPriceInfo(
            price=price, currency=currency, unit=unit
        ),
    )


def _diagnostic(projection: Mapping[str, Any]) -> dict[str, Any]:
    failure_code = projection.get("failure_code")
    return {
        "provider": "gateway_sdk",
        "state": "externally_blocked" if failure_code else "execution_ready",
        "ok": failure_code is None,
        "logical_discovery_invocations": 1,
        "http_request_count": None,
        "application_request_performed": False,
        "paid_side_effect": False,
        "failure": (
            {"code": failure_code, "retryable": False, "may_have_been_charged": False}
            if failure_code
            else None
        ),
        "discovery": {
            **dict(projection),
            "logical_discovery_invocations": 1,
            "http_request_count": None,
        },
    }


def _projection(candidates: list[Any], *, application: str = APPLICATION) -> dict[str, Any]:
    return project_live_runner_candidates(
        candidates,
        application=application,
        captured_at=CAPTURED_AT,
        target_execution_mode="single_shot",
        reviewed_application=APPLICATION,
    )


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    projection: Mapping[str, Any],
    *,
    application: str = APPLICATION,
    output: Path | None = None,
) -> tuple[int, Mapping[str, Any], Path, Path]:
    monkeypatch.setattr(cli, "gateway_sdk_doctor", lambda *_args, **_kwargs: _diagnostic(projection))
    observation = output or (tmp_path / "route.json")
    failure = Path(str(observation) + ".failure.json")
    rc = cli.main(
        [
            "doctor",
            "--provider",
            "gateway_sdk",
            "--network-discovery",
            "--gateway-application",
            application,
            "--gateway-route-observation-output",
            str(observation),
            "--json",
        ]
    )
    return rc, json.loads(capsys.readouterr().out), observation, failure


def _failure(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    result = payload.get("result")
    assert isinstance(result, Mapping)
    failure = result.get("gateway_route_discovery_failure")
    assert isinstance(failure, Mapping)
    assert failure["schema_version"] == GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION
    return failure


def _assert_zero_side_effects(failure: Mapping[str, Any]) -> None:
    assert failure["selection_performed"] is False
    assert failure["application_request_performed"] is False
    assert failure["payment_operation_performed"] is False
    assert failure["cursor_next_calls"] == 0
    assert failure["call_runner_calls"] == 0


def test_t1_tie_emits_deterministic_observation_artifact_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    rc, payload, observation, artifact = _invoke(
        monkeypatch, capsys, tmp_path, _projection([_candidate("a", 1), _candidate("b", "1")])
    )
    assert rc == 0 and payload["ok"] is True
    assert observation.is_file() and not artifact.exists()
    route = json.loads(observation.read_text())["route_observation"]
    assert route["tied_minimum_count"] == 2
    assert route["cheapest_unique"] is False
    assert route["selected_candidate_identity_hash"] == min(
        route["tied_minimum_candidate_identity_hashes"]
    )
    assert route["selection_performed"] is False


def test_t2_persistent_sibling_is_filtered_before_price_comparison() -> None:
    result = _projection(
        [_candidate("single", 2), _candidate("persistent", 1, mode="persistent")]
    )
    assert result["route_observation"]["price"]["value"] == 2
    assert result["candidate_count_total"] == 2
    assert result["candidate_count_exact_application"] == 2
    assert result["candidate_count_eligible"] == 1
    assert result["candidate_count_projected"] == 1
    assert result["rejected_reason_counts"] == {"execution_mode_not_target": 1}


def test_t3_malformed_eligible_aborts_and_omits_dimensions() -> None:
    malformed = replace(_candidate("bad", 1), price_info=None)
    result = _projection([_candidate("good", 2), malformed])
    assert result["failure_code"] == "candidate_price_incomplete"
    assert result["candidate_count_eligible"] == 2
    assert result["candidate_count_projected"] == 1
    assert "price_dimension_set" not in result
    assert result["route_observation"] is None


def test_t4_foreign_malformed_candidate_is_ignored() -> None:
    foreign = replace(_candidate("foreign", 0, app="hostile foreign app"), price_info=None)
    result = _projection([foreign, _candidate("exact", 3)])
    assert result["route_observation"]["price"]["value"] == 3
    assert result["candidate_count_total"] == 2
    assert result["candidate_count_exact_application"] == 1
    assert result["rejected_reason_counts"] == {"application_not_target": 1}


def test_t5_all_foreign_reports_explicit_counts_without_raw_apps() -> None:
    result = _projection([_candidate("x", 1, app="foreign-one"), _candidate("y", 2, app="foreign-two")])
    assert result["failure_code"] == "no_compatible_runner"
    assert result["candidate_count_total"] == 2
    assert result["candidate_count_exact_application"] == 0
    assert result["candidate_count_eligible"] == 0
    assert result["candidate_count_projected"] == 0
    encoded = json.dumps(result)
    assert "foreign-one" not in encoded and "foreign-two" not in encoded


def test_t6_mixed_dimensions_are_reported_without_price_values() -> None:
    result = _projection([_candidate("wei", 1), _candidate("usd", 2, currency="usd")])
    assert result["failure_code"] == "mixed_candidate_price_contract"
    assert result["price_dimension_set"] == [
        {"currency": "usd", "unit": "seconds"},
        {"currency": "wei", "unit": "seconds"},
    ]
    failure = cli._gateway_route_discovery_failure_document(
        _diagnostic(result), requested_application=APPLICATION
    )
    assert "price_value" not in failure
    assert all(set(item) == {"currency", "unit"} for item in failure["price_dimension_set"])


def test_t7_empty_currency_never_surfaces_fake_usd() -> None:
    result = _projection([_candidate("empty", 1, currency="")])
    assert result["failure_code"] == "candidate_price_currency_invalid"
    assert "price_dimension_set" not in result
    assert "usd" not in json.dumps(result).lower()


def test_t8_hostile_raw_values_leak_nowhere(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    hostile = "Bearer hostile-secret https://hostile.invalid raw-session-receipt"
    projection = _projection([_candidate("a", 1, raw={"hostile": hostile}), _candidate("b", 1)])
    rc, payload, observation, artifact = _invoke(monkeypatch, capsys, tmp_path, projection)
    assert rc == 0 and observation.is_file() and not artifact.exists()
    encoded = json.dumps(payload) + observation.read_text()
    assert hostile not in encoded
    assert "hostile.invalid" not in encoded


def test_t9_unreviewed_application_is_hash_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    unreviewed = "unreviewed-hostile-application"
    projection = _projection([_candidate("u", 1, app=unreviewed)], application=unreviewed)
    rc, payload, _, _ = _invoke(
        monkeypatch, capsys, tmp_path, projection, application=unreviewed
    )
    assert rc == 1
    failure = _failure(payload)
    assert "reviewed_application" not in failure
    assert hashlib.sha256(unreviewed.encode()).hexdigest() in failure["observed_application_sha256"]
    assert unreviewed not in json.dumps(payload)


def test_t10_failure_artifact_is_rejected_as_observation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _, _, _, artifact = _invoke(
        monkeypatch,
        capsys,
        tmp_path,
        _projection([_candidate("a", 1), _candidate("b", 1, unit="fixed")]),
    )
    with pytest.raises(FiniteWorkflowError) as caught:
        load_gateway_route_observation(artifact)
    assert caught.value.code == "route_observation_invalid"


def test_t11_failure_then_success_atomically_removes_stale_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    observation = tmp_path / "route.json"
    _invoke(
        monkeypatch,
        capsys,
        tmp_path,
        _projection([_candidate("a", 1), _candidate("b", 1, unit="fixed")]),
        output=observation,
    )
    failure = Path(str(observation) + ".failure.json")
    assert failure.exists() and not observation.exists()
    rc, payload, _, _ = _invoke(
        monkeypatch,
        capsys,
        tmp_path,
        _projection([_candidate("only", 2)]),
        output=observation,
    )
    assert rc == 0 and payload["ok"] is True
    assert observation.exists() and not failure.exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_t12_write_failure_is_typed_and_leaves_no_temporary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    observation = tmp_path / "route.json"
    original = Path.write_text

    def fail_observation(self: Path, *args: Any, **kwargs: Any) -> int:
        if self == observation.with_name(observation.name + ".tmp"):
            raise OSError("hostile raw path and secret")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_observation)
    rc, payload, _, failure_path = _invoke(
        monkeypatch, capsys, tmp_path, _projection([_candidate("only", 2)]), output=observation
    )
    assert rc == 1
    assert payload["error_code"] == "route_observation_write_failed"
    assert _failure(payload)["failure_stage"] == "artifact_write"
    assert not observation.exists() and not failure_path.exists()
    assert not list(tmp_path.glob("*.tmp"))
    assert "hostile raw path" not in json.dumps(payload)


def test_observation_reparse_failure_is_normalized_and_leaves_no_temporary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    observation = tmp_path / "route.json"

    def reject_reparse(_path: Path) -> Mapping[str, Any]:
        raise FiniteWorkflowError("route_observation_invalid", "hostile inner error")

    monkeypatch.setattr(cli, "load_gateway_route_observation", reject_reparse)
    rc, payload, _, failure_path = _invoke(
        monkeypatch, capsys, tmp_path, _projection([_candidate("only", 2)]), output=observation
    )
    assert rc == 1
    assert payload["error_code"] == "route_observation_invalid"
    assert _failure(payload)["failure_stage"] == "artifact_write"
    assert not observation.exists() and not failure_path.exists()
    assert not list(tmp_path.glob("*.tmp"))
    assert "hostile inner error" not in json.dumps(payload)


def test_explicit_distinct_failure_output_is_honored(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    projection = _projection([_candidate("a", 1), _candidate("b", 1, unit="fixed")])
    monkeypatch.setattr(cli, "gateway_sdk_doctor", lambda *_args, **_kwargs: _diagnostic(projection))
    observation = tmp_path / "route.json"
    failure = tmp_path / "diagnostic.json"
    rc = cli.main(
        [
            "doctor",
            "--provider",
            "gateway_sdk",
            "--network-discovery",
            "--gateway-application",
            APPLICATION,
            "--gateway-route-observation-output",
            str(observation),
            "--gateway-route-discovery-failure-output",
            str(failure),
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1 and not observation.exists() and failure.is_file()
    assert json.loads(failure.read_text()) == _failure(payload)


def test_t13_every_failure_attests_zero_selection_application_payment_and_calls() -> None:
    cases = [
        _projection([]),
        _projection([_candidate("empty", 1, currency="")]),
        _projection([_candidate("a", 1), _candidate("b", 2, unit="fixed")]),
        _projection([replace(_candidate("bad", 1), price_info=None)]),
    ]
    for projection in cases:
        failure = cli._gateway_route_discovery_failure_document(
            _diagnostic(projection), requested_application=APPLICATION
        )
        _assert_zero_side_effects(failure)


def test_t14_diagnostic_sha_is_deterministic() -> None:
    forward = _projection([_candidate("b", 1, unit="fixed"), _candidate("a", 1)])
    reverse = _projection([_candidate("a", 1), _candidate("b", 1, unit="fixed")])
    left = cli._gateway_route_discovery_failure_document(
        _diagnostic(forward), requested_application=APPLICATION
    )
    right = cli._gateway_route_discovery_failure_document(
        _diagnostic(reverse), requested_application=APPLICATION
    )
    assert left == right
    canonical = json.dumps(left, sort_keys=True, separators=(",", ":")).encode()
    assert hashlib.sha256(canonical).hexdigest() == (
        "4c4bc6549413b0a9f01bdb34ad834c30a83ee6010d7b2bf466655a7d8fb9fdff"
    )
    assert hashlib.sha256(canonical).hexdigest() == hashlib.sha256(
        json.dumps(right, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def test_generic_error_rejects_arbitrary_structured_result() -> None:
    with pytest.raises(ValueError):
        FiniteWorkflowError(
            "unsafe",
            "unsafe",
            route_discovery_failure={"arbitrary": "https://hostile.invalid"},
        )


def test_shipped_failure_json_schema_accepts_the_validated_document() -> None:
    projection = _projection([_candidate("a", 1), _candidate("b", 1, unit="fixed")])
    failure = cli._gateway_route_discovery_failure_document(
        _diagnostic(projection), requested_application=APPLICATION
    )
    root = repo_root(__file__)
    schema = json.loads(
        (root / "schemas/cli/gateway-route-discovery-failure.v2.json").read_text()
    )
    jsonschema.Draft202012Validator(schema).validate(failure)
