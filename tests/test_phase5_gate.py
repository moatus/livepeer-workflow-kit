"""Phase 5 cumulative gate and ecosystem evidence contracts."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.skip(reason="Phase 7 supersedes Phase 5 gate product-surface checks")

REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = REPO_ROOT / "gates/phase-5/run.py"
EVIDENCE_DIR = GATE_PATH.parent / "evidence"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "phase5_gate_under_test",
        GATE_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _example() -> dict:
    return json.loads(
        (EVIDENCE_DIR / "ecosystem-preparation.example.json").read_text(
            encoding="utf-8"
        )
    )


def test_phase5_example_satisfies_evidence_validator(gate: ModuleType) -> None:
    assert gate._validate_evidence(_example()) == []


def test_evidence_rejects_publication_mcp_and_storyboard_bypasses(
    gate: ModuleType,
) -> None:
    value = _example()
    value["release"]["external_actions_performed"] = True
    value["release"]["final_product_name_selected"] = True
    value["mcp"]["implementation_added"] = True
    value["storyboard"]["cost_gate_auto_confirmed"] = True
    value["storyboard"]["external_publishing_performed"] = True
    value["faceless_channel_engine"]["skill_added"] = True

    failures = gate._validate_evidence(value)

    assert any("release preparation" in failure for failure in failures)
    assert any("MCP deferral" in failure for failure in failures)
    assert any("Storyboard safety" in failure for failure in failures)
    assert any("Faceless deferral" in failure for failure in failures)


def test_hash_pinned_foundation_fixture_and_release_drafts_pass(
    gate: ModuleType,
) -> None:
    foundation = gate._foundation_contract()
    assert foundation["ok"], foundation["detail"]
    assert (
        foundation["detail"]["fixture_sha256"]
        == gate.FOUNDATION_FIXTURE_SHA256
    )
    producer = gate._foundation_source_contract()
    assert producer["ok"], producer["detail"]
    decision = gate._decision006_contract()
    assert decision["ok"], decision["detail"]
    live_t2_decision = gate._decision007_contract()
    assert live_t2_decision["ok"], live_t2_decision["detail"]
    registry_trust_decision = gate._decision008_contract()
    assert registry_trust_decision["ok"], registry_trust_decision["detail"]
    release = gate._release_preparation()
    assert release["ok"], release["detail"]
    boundaries = gate._ecosystem_deferrals()
    assert boundaries["ok"], boundaries["detail"]


def test_decision006_gate_requires_record_and_both_amendments(
    gate: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing-decision.md"
    monkeypatch.setattr(gate, "DECISION_006", missing)
    assert gate._decision006_contract()["ok"] is False

    decision = tmp_path / "006.md"
    decision.write_text(
        "\n".join(
            (
                "Context Choice scheduling idempotency per-episode budgets T2 T3",
                "Governing text amended",
                "livepeer-agent-media-roadmap.md",
                "livepeer-agent-media-product-spec.md",
            )
        ),
        encoding="utf-8",
    )
    roadmap = tmp_path / "roadmap.md"
    roadmap.write_text("Faceless Channel Engine", encoding="utf-8")
    spec = tmp_path / "spec.md"
    spec.write_text("Faceless Channel Engine remains unshipped", encoding="utf-8")
    monkeypatch.setattr(gate, "DECISION_006", decision)
    monkeypatch.setattr(gate, "ROADMAP", roadmap)
    monkeypatch.setattr(gate, "PRODUCT_SPEC", spec)
    check = gate._decision006_contract()
    assert check["ok"] is False
    assert any("amendment" in failure for failure in check["detail"]["failures"])


def test_decision007_gate_requires_record_and_exact_amendments(
    gate: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing-decision.md"
    monkeypatch.setattr(gate, "DECISION_007", missing)
    assert gate._decision007_contract()["ok"] is False

    decision = tmp_path / "007.md"
    decision.write_text(
        "\n".join(
            (
                "Real-Network Ecosystem Proof deployed service health search resolve",
                "every declared per-profile resource access-path-specific availability",
                "Storyboard cost-confirmation boundary no external action",
                "Governing text amended",
                "livepeer-agent-media-roadmap.md",
                "livepeer-agent-media-product-spec.md",
            )
        ),
        encoding="utf-8",
    )
    roadmap = tmp_path / "roadmap.md"
    roadmap.write_text(
        "Phase 5 gate preserves all earlier gates and adds two fresh",
        encoding="utf-8",
    )
    spec = tmp_path / "spec.md"
    spec.write_text(
        "deployed Foundation-operated service",
        encoding="utf-8",
    )
    monkeypatch.setattr(gate, "DECISION_007", decision)
    monkeypatch.setattr(gate, "ROADMAP", roadmap)
    monkeypatch.setattr(gate, "PRODUCT_SPEC", spec)

    check = gate._decision007_contract()

    assert check["ok"] is False
    failures = " ".join(check["detail"]["failures"])
    assert "roadmap amendment lacks" in failures
    assert "product spec amendment lacks" in failures


def test_decision008_gate_requires_record_and_exact_amendments(
    gate: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing-decision.md"
    monkeypatch.setattr(gate, "DECISION_008", missing)
    assert gate._decision008_contract()["ok"] is False

    decision = tmp_path / "008.md"
    decision.write_text(
        "\n".join(
            (
                "Fail Closed on Unverifiable Registry Signatures",
                "canonical signed bytes signer-binding last-known-good dataset",
                "unsupported, malformed, or invalid; injected verifier",
                "invalid-signature replay fixtures",
                "Governing text amended",
                "livepeer-agent-media-roadmap.md",
                "livepeer-agent-media-product-spec.md",
            )
        ),
        encoding="utf-8",
    )
    roadmap = tmp_path / "roadmap.md"
    roadmap.write_text("signed registry sources fail closed", encoding="utf-8")
    spec = tmp_path / "spec.md"
    spec.write_text("normative canonical signed bytes", encoding="utf-8")
    monkeypatch.setattr(gate, "DECISION_008", decision)
    monkeypatch.setattr(gate, "ROADMAP", roadmap)
    monkeypatch.setattr(gate, "PRODUCT_SPEC", spec)

    check = gate._decision008_contract()

    assert check["ok"] is False
    failures = " ".join(check["detail"]["failures"])
    assert "roadmap amendment lacks" in failures
    assert "product spec amendment lacks" in failures


def test_foundation_source_gate_rejects_cross_repo_fixture_drift(
    gate: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    producer = tmp_path / "foundation-search-response.json"
    producer.write_text('{"drift":true}', encoding="utf-8")
    monkeypatch.setattr(gate, "DISCOVERY_FIXTURE", producer)
    monkeypatch.setattr(
        gate.subprocess,
        "run",
        lambda *_args, **_kwargs: type(
            "Completed", (), {"returncode": 0, "stdout": "", "stderr": ""}
        )(),
    )

    check = gate._foundation_source_contract()

    assert check["ok"] is False
    assert "search fixture differs" in " ".join(check["detail"]["failures"])


def test_actual_ecosystem_evidence_is_non_example_and_valid(
    gate: ModuleType,
) -> None:
    check = gate._evidence_contract()
    assert check["ok"], check["detail"]


def test_example_marker_cannot_satisfy_gate_evidence(
    gate: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "ecosystem-preparation.json"
    path.write_text(json.dumps(_example()), encoding="utf-8")
    monkeypatch.setattr(gate, "EVIDENCE", path)

    check = gate._evidence_contract()

    assert check["ok"] is False
    assert "example evidence cannot satisfy the gate" in check["detail"]["failures"]


def test_phase5_live_evidence_contracts_require_dynamic_resources_and_safety(
    gate: ModuleType,
) -> None:
    foundation = json.loads(
        (
            EVIDENCE_DIR / "foundation-live-e2e.example.json"
        ).read_text(encoding="utf-8")
    )
    foundation["example"] = False
    foundation["base_url"] = "https://discover.livepeer.org"
    foundation["deployment_approval_reference"] = "deployment-approved-20260719"
    foundation["resources"][0]["url"] = (
        "https://discover.livepeer.org/v1/guides/profile"
    )
    assert gate._validate_foundation_live_evidence(foundation) == []

    stale_catalog = copy.deepcopy(foundation)
    stale_catalog["catalog_sha256"] = "0" * 64
    assert any(
        "current pinned catalog" in failure
        for failure in gate._validate_foundation_live_evidence(stale_catalog)
    )

    broken = copy.deepcopy(foundation)
    broken["resources"][0]["fetched_sha256"] = "0" * 64
    broken["dynamic_freshness"]["dynamic_overlay_observed"] = False
    failures = gate._validate_foundation_live_evidence(broken)
    assert any("resource hash mismatch" in failure for failure in failures)
    assert any("dynamic freshness" in failure for failure in failures)

    storyboard = json.loads(
        (
            EVIDENCE_DIR / "storyboard-live-e2e.example.json"
        ).read_text(encoding="utf-8")
    )
    storyboard["example"] = False
    storyboard["base_url"] = "https://storyboard.daydream.monster"
    storyboard["execution_approval_reference"] = "execution-approved-20260719"
    storyboard["account_spend_cap_reference"] = "account-cap-ticket-20260719"
    assert gate._validate_storyboard_live_evidence(storyboard) == []
    storyboard["cost_gate_auto_confirmed"] = True
    storyboard["publish_performed"] = True
    assert any(
        "spend/cost/publish" in failure
        for failure in gate._validate_storyboard_live_evidence(storyboard)
    )


def test_gate_reports_phase_specific_separately_from_inherited(
    gate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    green = lambda name: {"name": name, "ok": True, "detail": {}}  # noqa: E731
    monkeypatch.setattr(
        gate,
        "_phase4_regression",
        lambda: {
            "name": "phase_4_regression",
            "ok": False,
            "detail": {"failed": ["gateway_sdk_live_parity"]},
        },
    )
    for function in (
        "_run_focused_tests",
        "_foundation_contract",
        "_foundation_source_contract",
        "_decision006_contract",
        "_decision007_contract",
        "_decision008_contract",
        "_storyboard_surface",
        "_installed_storyboard_surface",
        "_release_preparation",
        "_ecosystem_deferrals",
        "_evidence_contract",
        "_phase5_live_t2_evidence",
        "_orientation_freshness",
        "_secret_scan",
    ):
        monkeypatch.setattr(gate, function, lambda name=function: green(name))

    result = gate._run_gate()

    assert result["inherited_ok"] is False
    assert result["phase_specific_ok"] is True
    assert result["cumulative_ok"] is False
    assert result["ok"] is False


def test_phase5_remains_cumulative_over_phase4_paid_vision_contract(
    gate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inherited = {
        "name": "phase_4_regression",
        "ok": False,
        "detail": {
            "failed": [
                "vision sampled_frame_count must equal one",
                "vision must use exactly one job and one operation",
            ]
        },
    }
    monkeypatch.setattr(gate, "_phase4_regression", lambda: inherited)
    monkeypatch.setattr(
        gate,
        "_run_focused_tests",
        lambda: gate._check("focused", True, {}),
    )
    for name in (
        "_foundation_contract",
        "_foundation_source_contract",
        "_decision006_contract",
        "_decision007_contract",
        "_decision008_contract",
        "_storyboard_surface",
        "_installed_storyboard_surface",
        "_release_preparation",
        "_ecosystem_deferrals",
        "_evidence_contract",
        "_phase5_live_t2_evidence",
        "_orientation_freshness",
        "_secret_scan",
    ):
        monkeypatch.setattr(
            gate,
            name,
            lambda name=name: gate._check(name, True, {}),
        )

    result = gate._run_gate()
    assert result["inherited_ok"] is False
    assert result["phase_specific_ok"] is True
    assert result["ok"] is False


def test_evidence_validator_does_not_mutate_input(gate: ModuleType) -> None:
    value = _example()
    before = copy.deepcopy(value)
    gate._validate_evidence(value)
    assert value == before
