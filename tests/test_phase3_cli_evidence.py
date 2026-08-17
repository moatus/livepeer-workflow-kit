from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import pytest

from scripts import run_phase3_cli_evidence as MODULE


ROOT = Path(__file__).resolve().parents[1]


def test_direct_evidence_script_bootstraps_repo_package_from_any_cwd(
    tmp_path: Path,
) -> None:
    script = ROOT / "scripts" / "run_phase3_cli_evidence.py"
    command = (
        "import runpy; "
        f"runpy.run_path({str(script)!r}); "
        "import roboflow_livepeer_blocks.providers as providers; "
        "print(providers.__file__)"
    )
    environment = os.environ.copy()
    environment.pop("PYTHONPATH", None)
    completed = subprocess.run(
        [sys.executable, "-c", command],
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert Path(completed.stdout.strip()).resolve().is_relative_to(ROOT)


class FakeExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def invoke(self, command: str, arguments: Sequence[str]) -> Mapping[str, Any]:
        args = list(arguments)
        self.calls.append((command, args))
        base: dict[str, Any] = {
            "schema_version": "livepeer.cli.v1",
            "command": command,
            "ok": True,
        }
        if command == "capabilities":
            base["count"] = 16
        elif command == "search":
            base["count"] = 4
        elif command == "build":
            base["step_count"] = 2
        elif command == "doctor":
            base["checks"] = [{"ok": True}, {"ok": True}]
        elif command in {"run", "run-session"}:
            leaf = "run-session" if command == "run-session" else "run-compat"
            base.update(
                {
                    "state": "completed",
                    "status": str(ROOT / ".test-sessions" / leaf / "status.json"),
                    "events": {"count": 3},
                    "search": {"doc_count": 2},
                    "budgets": {
                        "max_fps": 0.2,
                        "audio_max_total_units": 2,
                    },
                }
            )
        elif command == "status":
            base["status"] = {
                "state": "completed",
                "counts": {"events": 3, "artifacts": 1, "search_documents": 2},
            }
        elif command == "events":
            base.update(
                {
                    "count": 3,
                    "events": [
                        {
                            "event_type": "payment.settled",
                            "work_id": "work_1",
                            "usage": {
                                "actual_units": 1,
                                "payment_metadata_present": True,
                            },
                        }
                    ],
                }
            )
        elif command == "artifacts" and args[0] == "list":
            base["artifacts"] = [
                {
                    "artifact_id": "artifact_1",
                    "uri": "artifact://session/artifacts/transcript.txt",
                    "checksum": "a" * 64,
                }
            ]
            base["count"] = 1
        elif command == "artifacts":
            base["verified"] = True
        elif command in {"transcribe", "analyze"}:
            base["capability_result"] = {
                "status": "completed",
                "usage": {
                    "actual_units": 1,
                    "payment_metadata_present": True,
                },
            }
        return base

    def follow_events(
        self,
        session: Path,
        *,
        sessions_root: Path,
    ) -> Sequence[Mapping[str, Any]]:
        self.calls.append(
            (
                "events-follow",
                [str(session), "--sessions-root", str(sessions_root), "--follow"],
            )
        )
        return [
            {
                "schema_version": "livepeer.cli.event.v1",
                "command": "events",
                "ok": True,
                "sequence": sequence,
                "session_id": "sess_phase3_live",
                "event": {"event_type": f"event.{sequence}"},
                "error": None,
            }
            for sequence in (1, 2, 3)
        ]


def _media(tmp_path: Path) -> Any:
    source = tmp_path / "tiny.mp4"
    audio = tmp_path / "tiny.wav"
    image = tmp_path / "tiny.jpg"
    source.write_bytes(b"tiny-av")
    audio.write_bytes(b"tiny-audio")
    image.write_bytes(b"tiny-image")
    return MODULE.MediaInputs(source=source, audio=audio, image=image)


def _add_vision_proof(evidence: dict[str, Any], image: Path) -> dict[str, Any]:
    analyze = evidence["direct_helpers"]["analyze"]
    analyze["paid_vision_proof"] = {
        "schema_version": "livepeer.paid_vision_t2.v1",
        "paid": True,
        "real_network": True,
        "provider": "endpoint",
        "capability": "openai:vision",
        "offering": "generic-vision-v1",
        "catalog_selection": {
            "catalog_compatibility_verified": True,
            "catalog_selection_method": "livepeer_modules.choose_image_understanding",
            "interaction_mode": "http-reqresp@v0",
            "accepts_image_input": True,
            "image_generation": False,
            "text_only": False,
            "selected_capability": "openai:vision",
            "selected_offering": "generic-vision-v1",
        },
        "operation": "analyze",
        "input_kind": "small_image",
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "input_count": 1,
        "operation_count": 1,
        "job_count": 1,
        "job_ids": ["job-single"],
        "actual_units": analyze["actual_units"],
        "max_total_units": 1,
        "input": {
            "sha256": MODULE._sha256(image),
            "bytes": image.stat().st_size,
            "width": 320,
            "height": 180,
        },
    }
    analyze["max_total_units"] = 1
    source_sha256 = evidence["source"]["sha256"]
    evidence["session_paid_vision_proofs"] = {
        command: {
            "schema_version": "livepeer.paid_vision_t2.v1",
            "paid": True,
            "real_network": True,
            "provider": "endpoint",
            "capability": "openai:vision",
            "offering": "generic-vision-v1",
            "catalog_selection": {
                "catalog_compatibility_verified": True,
                "catalog_selection_method": "livepeer_modules.choose_image_understanding",
                "interaction_mode": "http-reqresp@v0",
                "accepts_image_input": True,
                "image_generation": False,
                "text_only": False,
                "selected_capability": "openai:vision",
                "selected_offering": "generic-vision-v1",
            },
            "operation": command,
            "input_kind": "extracted_frame",
            "model_input_kind": "image",
            "video_uploaded_to_model": False,
            "input_count": 1,
            "operation_count": 1,
            "job_count": 1,
            "job_ids": [f"job-{command}"],
            "actual_units": 1,
            "max_total_units": 1,
            "input": {
                "sha256": ("b" if command == "run" else "c") * 64,
                "bytes": 4096,
                "width": 320,
                "height": 180,
            },
            "extraction": {
                "frame_count": 1,
                "source_sha256": source_sha256,
                "frame_index": 0,
            },
        }
        for command in ("run", "run-session")
    }
    return evidence


def _session_result(_session_dir: Path) -> Mapping[str, Any]:
    return {
        "raw_result": {
            "event_type": "payment.settled",
            "work_id": "work_session",
            "usage": {
                "actual_units": 2,
                "payment_metadata_present": True,
            },
        }
    }


def test_produce_evidence_exercises_every_cli_verb_with_hard_spend_caps(
    tmp_path: Path,
) -> None:
    executor = FakeExecutor()
    evidence = MODULE.produce_evidence(
        executor=executor,
        media=_media(tmp_path),
        work_dir=tmp_path / "work",
        budget_observer=lambda: True,
        session_result_loader=_session_result,
        evidence_id="phase3-test",
        captured_at="2026-07-19T00:00:00Z",
    )

    assert evidence["status"] == "passed"
    assert evidence["tier"] == "T2"
    assert evidence["real_network"] is True
    assert evidence["product_contract"] == {
        "session_completed": True,
        "events_present": True,
        "artifacts_present": True,
        "checksums_valid": True,
        "search_present": True,
        "usage_present": True,
        "payment_present": True,
        "budget_enforcement_observed": True,
        "events_follow_present": True,
    }
    observed = {row["command"] for row in evidence["commands"]}
    assert observed == MODULE.REQUIRED_COMMANDS
    by_command = {command: args for command, args in executor.calls}
    for command in ("run", "run-session"):
        assert by_command[command][by_command[command].index("--duration") + 1] == "1"
        assert by_command[command][by_command[command].index("--max-fps") + 1] == "0.2"
        assert (
            by_command[command][by_command[command].index("--audio-max-total-units") + 1]
            == "2"
        )
        assert by_command[command][by_command[command].index("--provider") + 1] == "endpoint"
    assert by_command["transcribe"][-2:] == ["--max-total-units", "2"]
    assert by_command["analyze"][-2:] == ["--max-total-units", "1"]
    artifact_calls = [args for command, args in executor.calls if command == "artifacts"]
    assert len(artifact_calls) == 2
    assert artifact_calls[0][0] == "list"
    assert artifact_calls[1][0] == "get"
    follow_calls = [args for command, args in executor.calls if command == "events-follow"]
    assert len(follow_calls) == 1
    event_observations = {
        row["command"]: row["observations"] for row in evidence["commands"]
    }["events"]
    assert event_observations["follow"] == {
        "mode": "follow",
        "schema_version": "livepeer.cli.event.v1",
        "record_count": 3,
        "sequences_contiguous": True,
        "single_session": True,
        "real_network_session": True,
    }


def test_missing_optional_artifacts_are_listed_but_not_retrieved(tmp_path: Path) -> None:
    class MissingArtifactExecutor(FakeExecutor):
        def invoke(self, command: str, arguments: Sequence[str]) -> Mapping[str, Any]:
            payload = dict(super().invoke(command, arguments))
            if command == "artifacts" and list(arguments)[0] == "list":
                payload["artifacts"] = [
                    *payload["artifacts"],
                    {
                        "artifact_id": "optional_missing",
                        "missing": True,
                        "checksum": None,
                    },
                ]
            return payload

    executor = MissingArtifactExecutor()
    evidence = MODULE.produce_evidence(
        executor=executor,
        media=_media(tmp_path),
        work_dir=tmp_path / "work",
        budget_observer=lambda: True,
        session_result_loader=_session_result,
    )

    artifact_calls = [args for command, args in executor.calls if command == "artifacts"]
    assert len(artifact_calls) == 2
    observations = {
        row["command"]: row["observations"] for row in evidence["commands"]
    }["artifacts"]
    assert observations["count"] == 2
    assert observations["materialized_count"] == 1
    assert observations["missing_count"] == 1


def test_evidence_matches_phase3_gate_t2_validator(tmp_path: Path) -> None:
    import importlib.util
    import sys

    media = _media(tmp_path)
    evidence = MODULE.produce_evidence(
        executor=FakeExecutor(),
        media=media,
        work_dir=tmp_path / "work",
        budget_observer=lambda: True,
        session_result_loader=_session_result,
    )
    gate_spec = importlib.util.spec_from_file_location(
        "phase3_gate",
        ROOT / "gates" / "phase-3" / "run.py",
    )
    assert gate_spec and gate_spec.loader
    gate = importlib.util.module_from_spec(gate_spec)
    sys.modules[gate_spec.name] = gate
    gate_spec.loader.exec_module(gate)
    failures = gate._validate_t2(evidence)
    assert any("paid vision proof schema" in failure for failure in failures)
    _add_vision_proof(evidence, media.image)
    assert gate._validate_t2(evidence) == []


def test_phase3_gate_rejects_multiimage_and_multijob_analyze_evidence(
    tmp_path: Path,
) -> None:
    media = _media(tmp_path)
    evidence = _add_vision_proof(
        MODULE.produce_evidence(
            executor=FakeExecutor(),
            media=media,
            work_dir=tmp_path / "work",
            budget_observer=lambda: True,
            session_result_loader=_session_result,
        ),
        media.image,
    )
    proof = evidence["direct_helpers"]["analyze"]["paid_vision_proof"]
    proof["input_count"] = 2
    proof["job_count"] = 2
    proof["job_ids"].append("second-job")
    proof["max_total_units"] = 2
    proof["input"]["width"] = 513
    proof["video_uploaded_to_model"] = True
    evidence["direct_helpers"]["analyze"]["max_total_units"] = 2

    gate_spec = importlib.util.spec_from_file_location(
        "phase3_tamper_gate",
        ROOT / "gates/phase-3/run.py",
    )
    assert gate_spec and gate_spec.loader
    gate = importlib.util.module_from_spec(gate_spec)
    gate_spec.loader.exec_module(gate)
    failures = gate._validate_t2(evidence)
    assert any("input_count must equal one" in failure for failure in failures)
    assert any("job_count must equal one" in failure for failure in failures)
    assert any("exactly one job id" in failure for failure in failures)
    assert any("exact one-unit cap" in failure for failure in failures)
    assert any("512px/1MiB" in failure for failure in failures)
    assert any("no video upload" in failure for failure in failures)


@pytest.mark.parametrize(
    ("capability", "offering"),
    [
        ("openai:chat-completions", "qwen3-text-only"),
        ("openai:image-generation", "flux-schnell"),
    ],
)
def test_phase3_gate_rejects_incompatible_vision_identity(
    tmp_path: Path,
    capability: str,
    offering: str,
) -> None:
    media = _media(tmp_path)
    evidence = _add_vision_proof(
        MODULE.produce_evidence(
            executor=FakeExecutor(),
            media=media,
            work_dir=tmp_path / "work",
            budget_observer=lambda: True,
            session_result_loader=_session_result,
        ),
        media.image,
    )
    proof = evidence["direct_helpers"]["analyze"]["paid_vision_proof"]
    proof["capability"] = capability
    proof["offering"] = offering

    gate_spec = importlib.util.spec_from_file_location(
        "phase3_identity_gate",
        ROOT / "gates" / "phase-3" / "run.py",
    )
    assert gate_spec and gate_spec.loader
    gate = importlib.util.module_from_spec(gate_spec)
    gate_spec.loader.exec_module(gate)
    failures = gate._validate_t2(evidence)
    assert any(
        "catalog-selected identity" in failure
        or "image-generation identity" in failure
        for failure in failures
    )


def test_no_compatible_offering_record_is_hashed_semantic_and_unpaid() -> None:
    evidence = MODULE.no_compatible_vision_evidence(
        catalog={"items": [{"name": "openai:chat-completions"}]},
        observed_at="2026-07-27T12:00:00Z",
    )
    blocker = evidence["blocker"]

    assert len(blocker["catalog_sha256"]) == 64
    assert blocker["requested_task"] == "image_understanding"
    assert blocker["compatible_offering_count"] == 0
    assert blocker["paid_call_attempted"] is False


def test_sanitize_scrubs_nested_credentials_and_credential_shaped_text() -> None:
    secret = "pymth_live_SUPERSECRET"
    dirty = {
        "api_key": secret,
        "secret_free": True,
        "nested": {
            "authorization": f"Bearer {secret}",
            "secret_value": secret,
            "url": f"https://example.test/path?token={secret}&safe=yes",
            "message": f"failed using {secret}",
        },
    }

    clean = MODULE.sanitize(dirty, secret_values=(secret,))
    encoded = json.dumps(clean)

    assert secret not in encoded
    assert clean["api_key"] == "[REDACTED]"
    assert clean["secret_free"] is True
    assert clean["nested"]["authorization"] == "[REDACTED]"
    assert clean["nested"]["secret_value"] == "[REDACTED]"
    assert "token=[REDACTED]" in clean["nested"]["url"]
    MODULE._assert_secret_free(clean, secret_values=(secret,))


def test_producer_refuses_missing_budget_observation(tmp_path: Path) -> None:
    with pytest.raises(MODULE.EvidenceError, match="budget_enforcement_observed"):
        MODULE.produce_evidence(
            executor=FakeExecutor(),
            media=_media(tmp_path),
            work_dir=tmp_path / "work",
            budget_observer=lambda: False,
            session_result_loader=_session_result,
        )


def test_producer_refuses_invalid_follow_sequence(tmp_path: Path) -> None:
    class InvalidFollowExecutor(FakeExecutor):
        def follow_events(
            self,
            session: Path,
            *,
            sessions_root: Path,
        ) -> Sequence[Mapping[str, Any]]:
            rows = list(super().follow_events(session, sessions_root=sessions_root))
            rows[1] = {**rows[1], "sequence": 3}
            return rows

    with pytest.raises(MODULE.EvidenceError, match="events_follow_present"):
        MODULE.produce_evidence(
            executor=InvalidFollowExecutor(),
            media=_media(tmp_path),
            work_dir=tmp_path / "work",
            budget_observer=lambda: True,
            session_result_loader=_session_result,
        )


def test_subprocess_cli_rejects_non_envelope_without_exposing_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Completed:
        returncode = 1
        stdout = "not-json"
        stderr = "pymth_live_DO_NOT_REPORT"

    monkeypatch.setattr(MODULE.subprocess, "run", lambda *args, **kwargs: Completed())
    executor = MODULE.SubprocessCLI(python="python3")
    with pytest.raises(MODULE.EvidenceError, match="did not emit one JSON envelope") as exc:
        executor.invoke("capabilities", [])
    assert "pymth_live" not in str(exc.value)


def test_subprocess_cli_observes_follow_ndjson_without_network(tmp_path: Path) -> None:
    sessions_root = tmp_path / "sessions"
    session = sessions_root / "sess_follow"
    session.mkdir(parents=True)
    (session / "status.json").write_text(
        json.dumps({"session_id": "sess_follow", "state": "completed"}) + "\n",
        encoding="utf-8",
    )
    events = [
        {
            "schema_version": "livepeer.event.v1",
            "event_id": f"evt_{sequence}",
            "session_id": "sess_follow",
            "event_type": "session.completed" if sequence == 2 else "transcript.segment",
            "created_at": f"2026-07-19T00:00:0{sequence}Z",
        }
        for sequence in (1, 2)
    ]
    (session / "events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )

    records = MODULE.SubprocessCLI(
        python=sys.executable,
        timeout_seconds=10,
    ).follow_events(session, sessions_root=sessions_root)

    assert [record["sequence"] for record in records] == [1, 2]
    assert all(
        record["schema_version"] == "livepeer.cli.event.v1" for record in records
    )
    assert all(record["session_id"] == "sess_follow" for record in records)
