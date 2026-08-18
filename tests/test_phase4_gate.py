from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.skip(reason="Phase 7 supersedes Phase 4 gate product-surface checks")


REPO_ROOT = Path(__file__).resolve().parents[1]
GATE_PATH = REPO_ROOT / "gates" / "phase-4" / "run.py"
EVIDENCE = GATE_PATH.parent / "evidence"


@pytest.fixture(scope="module")
def gate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("phase4_gate_under_test", GATE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _example(name: str) -> dict:
    return json.loads((EVIDENCE / name).read_text(encoding="utf-8"))


def test_phase4_evidence_examples_satisfy_contract_validators(gate: ModuleType) -> None:
    assert gate._validate_t2(_example("auto-clipper-live-e2e.example.json")) == []
    assert gate._validate_t3(_example("blind-evaluator.example.json")) == []


def test_t2_validator_rejects_noncanonical_source_and_provider_proofs(
    gate: ModuleType,
) -> None:
    value = _example("auto-clipper-live-e2e.example.json")
    value["source"]["recording_url"] = "/tmp/local.mp4"
    value["source"]["materialization"]["materialization_count"] = 2
    value["source"]["materialization"]["http_request_count"] = 0
    value["transcription"]["timestamp_source"] = "estimated"
    value["transcription"]["payment"]["cost_usd"] = 0
    value["ranking"]["offering"] = "llama"
    value["ranking"]["used_word_timestamps"] = False
    failures = gate._validate_t2(value)
    assert any("HTTP(S)" in failure for failure in failures)
    assert any("materialization_count" in failure for failure in failures)
    assert any("transport request" in failure for failure in failures)
    assert any("timestamp_source" in failure for failure in failures)
    assert any("transcription: positive paid" in failure for failure in failures)
    assert any("Qwen ranking evidence" in failure for failure in failures)
    assert any("did not consume word timestamps" in failure for failure in failures)


def test_t2_validator_rejects_multiframe_and_multijob_vision_evidence(
    gate: ModuleType,
) -> None:
    value = _example("auto-clipper-live-e2e.example.json")
    value["vision"]["sampled_frame_count"] = 2
    value["vision"]["operation_count"] = 2
    value["paid_calls"]["vision"]["count"] = 2
    value["paid_calls"]["vision"]["job_ids_present"] = 2
    value["paid_calls"]["vision"]["work_ids_present"] = 2
    value["vision"]["usage"]["max_total_units"] = 2
    value["paid_calls"]["vision"]["max_total_units"] = 2
    value["vision"]["input"]["width"] = 513
    value["vision"]["video_uploaded_to_model"] = True

    failures = gate._validate_t2(value)
    assert any("sampled_frame_count must equal one" in failure for failure in failures)
    assert any("operation_count must equal one" in failure for failure in failures)
    assert any("exactly one job and one operation" in failure for failure in failures)
    assert any(
        "actual_units/max_total_units must both equal one" in failure
        for failure in failures
    )
    assert any("512px/1MiB" in failure for failure in failures)
    assert any("no video upload" in failure for failure in failures)


def test_t2_validator_does_not_require_florence(gate: ModuleType) -> None:
    value = _example("auto-clipper-live-e2e.example.json")
    value["vision"]["offering"] = "generic-vision-v9"
    value["paid_calls"]["vision"]["offering"] = "generic-vision-v9"
    value["vision"]["catalog_selection"]["selected_offering"] = "generic-vision-v9"
    assert gate._validate_t2(value) == []


@pytest.mark.parametrize(
    ("capability", "offering"),
    [
        ("openai:chat-completions", "qwen3-text-only"),
        ("openai:image-generation", "flux-1"),
    ],
)
def test_t2_validator_rejects_incompatible_vision_identity(
    gate: ModuleType,
    capability: str,
    offering: str,
) -> None:
    value = _example("auto-clipper-live-e2e.example.json")
    value["vision"]["capability"] = capability
    value["vision"]["offering"] = offering
    value["paid_calls"]["vision"]["capability"] = capability
    value["paid_calls"]["vision"]["offering"] = offering
    value["vision"]["catalog_selection"]["selected_capability"] = capability
    value["vision"]["catalog_selection"]["selected_offering"] = offering
    failures = gate._validate_t2(value)
    assert any(
        "catalog-selected identity" in failure
        or "image-generation identity" in failure
        or "text-only Qwen/chat identity" in failure
        for failure in failures
    )


def test_truthful_no_offering_is_a_specific_red_external_blocker(
    gate: ModuleType,
) -> None:
    value = {
        "schema_version": "livepeer.phase4_evidence.v1",
        "evidence_kind": "auto_clipper_live_e2e",
        "status": "external_blocked",
        "secret_free": True,
        "blocker": {
            "code": "loc_no_compatible_vision_offering",
            "catalog_checked": True,
            "catalog_sha256": "a" * 64,
            "requested_task": "image_understanding",
            "compatible_offering_count": 0,
            "paid_call_attempted": False,
            "observed_at": "2026-07-27T12:00:00Z",
        },
    }
    assert gate._validate_t2(value) == [
        "external blocker: LOC catalog exposes no compatible vision offering"
    ]

    value["blocker"]["paid_call_attempted"] = True
    assert gate._validate_t2(value) == [
        "invalid LOC no-compatible-vision external blocker"
    ]


def test_t2_validator_rejects_caps_event_order_and_artifact_defects(
    gate: ModuleType,
) -> None:
    value = _example("auto-clipper-live-e2e.example.json")
    value["stage_caps"]["rank"]["cost_usd"] = 2
    value["stage_caps"]["rank"]["max_cost_usd"] = 1
    value["runtime_events"][2]["sequence"] = 1
    value["required_artifacts"][0]["verified"] = False
    value["clips"][0]["ffprobe"]["width"] = 1920
    value["clips"][0]["caption_burned_verified"] = False
    value["publish_handoff"]["external_upload_performed"] = True
    value["cleanup"]["orphan_processes_absent"] = False
    failures = gate._validate_t2(value)
    assert any("rank: invalid cost_usd" in failure for failure in failures)
    assert any("events are absent, duplicated, or unordered" in failure for failure in failures)
    assert any("checksum was not verified" in failure for failure in failures)
    assert any("exact 9:16" in failure for failure in failures)
    assert any("burned captions" in failure for failure in failures)
    assert any("approval-required" in failure for failure in failures)
    assert any("orphan_processes_absent" in failure for failure in failures)


def test_t2_validator_rejects_clip_outside_source_and_duration_bounds(
    gate: ModuleType,
) -> None:
    value = _example("auto-clipper-live-e2e.example.json")
    value["clips"][0]["start_seconds"] = 20
    value["clips"][0]["end_seconds"] = 25
    failures = gate._validate_t2(value)
    assert any("source bounds invalid" in failure for failure in failures)

    value = _example("auto-clipper-live-e2e.example.json")
    value["clips"][0]["end_seconds"] = 22.5
    failures = gate._validate_t2(value)
    assert any("duration outside selection bounds" in failure for failure in failures)


def test_t3_validator_rejects_instructional_isolation_and_unverified_clip(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    value["environment"]["repo_checkout_present"] = True
    value["task"]["product_surface_only"] = False
    value["retrieved_clip"]["manifest_checksum_matched"] = False
    value["retrieved_clip"]["ffprobe"]["height"] = 1080
    value["retrieved_clip"]["captions"]["sha256"] = "not-a-checksum"
    value["publish_handoff"]["external_upload_performed"] = True
    failures = gate._validate_t3(value)
    assert any("repo_checkout_present" in failure for failure in failures)
    assert any("non-product surface" in failure for failure in failures)
    assert any("manifest checksum" in failure for failure in failures)
    assert any("ffprobe-verified 9:16" in failure for failure in failures)
    assert any("sha256 invalid" in failure for failure in failures)
    assert any("external upload" in failure for failure in failures)


def test_t3_validator_rejects_orthogonality_and_runner_payment_mutations(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    value["satisfies_t2"] = True
    value["phase_gate_role"] = "t2_and_t3"
    value["environment"]["production_credentials_present"] = True
    value["environment"]["credentials_provided"] = True
    value["environment"]["vision_runner_reachable"] = False
    value["environment"]["vision_runner_http_status"] = 0
    value["environment"]["vision_runner_url_sha256"] = "invalid"
    value["environment"]["vision_runner_url"] = "http://raw.example.test"
    value["task"]["execution_provider"] = "endpoint"
    value["task"]["execution_testing_tier"] = "T2"
    value["task"]["paid_execution"] = True
    value["execution"]["execution_mode"] = "production"
    value["execution"]["payment_handling"] = "paid"
    value["execution"]["t2_eligible"] = True
    value["execution"]["real_capabilities"] = []
    value["execution"]["recorded_capabilities"] = []
    value["source_materialization"]["materialization_count"] = 2
    value["execution_stages"]["vision"]["recorded"] = True
    failures = gate._validate_t3(value)
    assert any("T3-only" in failure for failure in failures)
    assert any("production_credentials_present" in failure for failure in failures)
    assert any("vision_runner_reachable" in failure for failure in failures)
    assert any("vision_runner_url_sha256" in failure for failure in failures)
    assert any("HTTP reachability status" in failure for failure in failures)
    assert any("raw vision runner URL" in failure for failure in failures)
    assert any("explicit non-paid runner T1" in failure for failure in failures)
    for field in (
        "execution",
        "materialization",
        "stages",
    ):
        assert any(field in failure for failure in failures)


def test_t3_validator_rejects_hash_transcript_cleanup_and_artifact_mutations(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    value["environment"]["bundle_manifest_wheel_sha256"] = "9" * 64
    value["environment"]["bundle_manifest_plugin_manifest_sha256"] = "8" * 64
    producer = value["report"]["producer_validation"]
    producer["status_correlated"] = False
    producer["artifact_get_correlated"] = False
    producer["packaged_schemas_validated"] = []
    producer["artifact_ids"] = ["invented"]
    producer["execution_proof_sha256"] = "sha256:" + "0" * 64
    producer["commands"][0]["command"] = "python scripts/run_internal.py"
    producer["commands"] = producer["commands"][:-1]
    value["artifacts"][0]["sha256"] = "sha256:" + "7" * 64
    value["cleanup"]["recording_server_stopped"] = False
    failures = gate._validate_t3(value)
    assert any("wheel hash" in failure for failure in failures)
    assert any("plugin manifest hash" in failure for failure in failures)
    assert any("status/session correlation" in failure for failure in failures)
    assert any("artifact list/get correlation" in failure for failure in failures)
    assert any("packaged schema" in failure for failure in failures)
    assert any("execution proof reference" in failure for failure in failures)
    assert any("product isolation" in failure for failure in failures)
    assert any("artifact ids" in failure for failure in failures)
    assert any("does not correlate" in failure for failure in failures)
    assert any("recording_server_stopped" in failure for failure in failures)


def test_t3_validator_rejects_label_only_execution_claims(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    producer = value["report"]["producer_validation"]
    producer.pop("execution_proof")
    producer.pop("execution_proof_validated")
    producer["execution_provider"] = "runner"
    producer["runner_cost_usd"] = 0.0
    failures = gate._validate_t3(value)
    assert any("packaged schema validation failed" in failure for failure in failures)
    assert any("schema validation is missing" in failure for failure in failures)
    assert any("not derived from the execution proof" in failure for failure in failures)


def test_t3_validator_rejects_altered_execution_proof_stage_metadata(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    proof = value["report"]["producer_validation"]["execution_proof"]
    proof["source_materialization"]["materialization_count"] = 2
    vision = proof["stages"]["vision"]
    vision["provider"] = "endpoint"
    vision["recorded"] = True
    vision["actual_units"] = 2
    vision["video_uploaded_to_model"] = True
    vision["cost_usd"] = 0.1
    vision["job_ids"] = ["paid-job"]
    vision["model_input_sha256"] = "a" * 64
    transcription = proof["stages"]["transcription"]
    transcription["recorded"] = False
    transcription["job_ids"] = ["paid-job"]
    transcription["timestamp_source"] = "model"
    ranking = proof["stages"]["ranking"]
    ranking["recorded"] = False
    ranking["job_id"] = "paid-job"
    ranking["input_timestamp_source"] = "model"
    value["execution"] = copy.deepcopy(proof["execution"])
    value["source_materialization"] = copy.deepcopy(
        proof["source_materialization"]
    )
    value["execution_stages"] = copy.deepcopy(proof["stages"])
    failures = gate._validate_t3(value)
    assert any("one finite materialization" in failure for failure in failures)
    assert any("vision field provider" in failure for failure in failures)
    assert any("vision field recorded" in failure for failure in failures)
    assert any("vision field actual_units" in failure for failure in failures)
    assert any("vision hashes" in failure for failure in failures)
    assert any("transcription field recorded" in failure for failure in failures)
    assert any("transcription paid ids/timestamps" in failure for failure in failures)
    assert any("ranking paid ids/timestamps" in failure for failure in failures)

    value = _example("blind-evaluator.example.json")
    value["report"]["producer_validation"]["execution_proof"]["stages"]["vision"][
        "model_input_width"
    ] = 513
    failures = gate._validate_t3(value)
    assert any("packaged schema validation failed" in failure for failure in failures)


def test_t3_validator_rejects_execution_proof_artifact_checksum_mismatch(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    proof_artifact = next(
        artifact
        for artifact in value["artifacts"]
        if artifact["kind"] == "execution_proof"
    )
    proof_artifact["sha256"] = "sha256:" + "0" * 64
    failures = gate._validate_t3(value)
    assert any("execution proof reference" in failure for failure in failures)


def test_t3_validator_requires_packaged_skill_read_but_not_help(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    commands = value["report"]["producer_validation"]["commands"]
    assert all("--help" not in row["command"] for row in commands)
    assert gate._validate_t3(value) == []

    quoted = _example("blind-evaluator.example.json")
    quoted_commands = quoted["report"]["producer_validation"]["commands"]
    quoted_commands[0]["command"] = (
        "/bin/bash -lc \"sed -n '1,240p' "
        "/workspace/home/.codex/plugins/cache/phase4-blind/"
        "livepeer-agent-media/0.3.0/skills/"
        "livepeer-auto-clipper/SKILL.md\""
    )
    assert gate._validate_t3(quoted) == []

    value["report"]["producer_validation"]["packaged_skill_read"] = False
    commands[0]["command"] = "livepeer-roboflow run-session --help"
    commands[0]["classification"] = "product_cli"
    failures = gate._validate_t3(value)
    assert any("skill read is missing" in failure for failure in failures)
    assert any("has no packaged" in failure for failure in failures)


def test_t3_validator_rejects_duplicate_or_mislabeled_stage_artifact(
    gate: ModuleType,
) -> None:
    value = _example("blind-evaluator.example.json")
    transcript = next(
        artifact
        for artifact in value["artifacts"]
        if artifact["kind"] == "transcript_words"
    )
    transcript["kind"] = "ranked_moments"
    transcript["session_manifest_kind"] = "ranked_moments"
    failures = gate._validate_t3(value)
    assert any("incomplete or duplicated" in failure for failure in failures)
    assert any("schema/checksum/stage correlation" in failure for failure in failures)


def test_t3_evidence_must_match_current_plugin_bundle(
    gate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    value = _example("blind-evaluator.example.json")
    value["example"] = False
    value["environment"]["plugin_bundle_sha256"] = "1" * 64
    monkeypatch.setattr(
        gate,
        "_load_evidence",
        lambda filename, kind: (
            gate._check("evidence_blind_evaluator", True, {"failures": []}),
            value,
        ),
    )
    result = gate._t3_evidence_check("2" * 64)
    assert result["ok"] is False
    assert any(
        "current plugin bundle" in failure
        for failure in result["detail"]["failures"]
    )


def test_phase4_product_surface_and_plugin_bundle_are_complete(
    gate: ModuleType,
) -> None:
    surface = gate._phase4_product_surface()
    assert surface["ok"], surface["detail"]
    bundle = gate._phase4_plugin_packaging()
    assert bundle["ok"], bundle["detail"]
    assert bundle["detail"]["missing_outer"] == []
    assert bundle["detail"]["missing_wheel"] == []
    for field in (
        "sha256",
        "wheel_sha256",
        "plugin_manifest_sha256",
        "bundle_manifest_sha256",
    ):
        assert gate._checksum(bundle["detail"][field]), field


def test_gate_reports_phase_specific_green_separately_from_inherited_red(
    gate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    green = lambda name: {"name": name, "ok": True, "detail": {}}  # noqa: E731
    monkeypatch.setattr(
        gate,
        "_phase3_regression",
        lambda: {
            "name": "phase_3_regression",
            "ok": False,
            "detail": {"failed": ["gateway_sdk_live_parity"]},
        },
    )
    monkeypatch.setattr(gate, "_run", lambda name, *args, **kwargs: green(name))
    monkeypatch.setattr(gate, "_phase4_product_surface", lambda: green("surface"))
    monkeypatch.setattr(gate, "_phase4_plugin_packaging", lambda: green("plugin"))
    monkeypatch.setattr(
        gate,
        "_evidence_check",
        lambda filename, kind, validator: green(f"evidence_{kind}"),
    )
    monkeypatch.setattr(
        gate,
        "_t3_evidence_check",
        lambda expected_plugin_bundle_sha256: green("evidence_blind_evaluator"),
    )
    monkeypatch.setattr(gate, "_evidence_secret_scan", lambda: green("secrets"))

    result = gate._run_gate()
    assert result["inherited_ok"] is False
    assert result["phase_specific_ok"] is True
    assert result["cumulative_ok"] is False
    assert result["ok"] is False


def test_runner_t3_can_never_replace_independent_paid_t2_check(
    gate: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    green = lambda name: {"name": name, "ok": True, "detail": {}}  # noqa: E731
    monkeypatch.setattr(gate, "_phase3_regression", lambda: green("phase3"))
    monkeypatch.setattr(gate, "_run", lambda name, *args, **kwargs: green(name))
    monkeypatch.setattr(gate, "_phase4_product_surface", lambda: green("surface"))
    monkeypatch.setattr(
        gate,
        "_phase4_plugin_packaging",
        lambda: {
            "name": "plugin",
            "ok": True,
            "detail": {
                "sha256": "1" * 64,
                "wheel_sha256": "2" * 64,
                "plugin_manifest_sha256": "3" * 64,
                "bundle_manifest_sha256": "4" * 64,
            },
        },
    )
    monkeypatch.setattr(
        gate,
        "_evidence_check",
        lambda filename, kind, validator: {
            "name": f"evidence_{kind}",
            "ok": False,
            "detail": {"failures": ["paid T2 remains unavailable"]},
        },
    )
    monkeypatch.setattr(
        gate,
        "_t3_evidence_check",
        lambda expected_packaging: green("evidence_blind_evaluator"),
    )
    monkeypatch.setattr(gate, "_evidence_secret_scan", lambda: green("secrets"))
    result = gate._run_gate()
    assert result["inherited_ok"] is True
    assert result["phase_specific_ok"] is False
    assert result["ok"] is False
    t2 = next(
        check
        for check in result["checks"]
        if check["name"] == "evidence_auto_clipper_live_e2e"
    )
    assert t2["ok"] is False


def test_example_marker_cannot_satisfy_live_evidence_loader(
    gate: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evidence_dir = tmp_path / "evidence"
    evidence_dir.mkdir()
    value = copy.deepcopy(_example("auto-clipper-live-e2e.example.json"))
    (evidence_dir / "auto-clipper-live-e2e.json").write_text(
        json.dumps(value),
        encoding="utf-8",
    )
    monkeypatch.setattr(gate, "EVIDENCE_DIR", evidence_dir)
    check, _ = gate._load_evidence(
        "auto-clipper-live-e2e.json",
        "auto_clipper_live_e2e",
    )
    assert check["ok"] is False
    assert "example evidence cannot satisfy the live gate" in check["detail"]["failures"]
