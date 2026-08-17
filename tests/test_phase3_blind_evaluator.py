from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import sys

import pytest

from scripts.run_phase3_blind_evaluator import (
    EvaluatorError,
    _command_executions,
    _credential_values,
    _hardlink_clone_venv,
    _marketplace_document,
    _parser,
    _product_command,
    _python_runtime_mount,
    _retrieved_output_paths,
    _report_schema,
    _shell_program,
    _validate_observed_commands,
    _validate_runner_asr_artifacts,
    build_evidence,
    validate_report,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _cli_output(**value: object) -> str:
    return json.dumps(
        {
            "schema_version": "livepeer.cli.v1",
            "command": value.pop("command"),
            "ok": True,
            "result": {},
            "error": None,
            **value,
        }
    )


def _observed_commands(
    *,
    artifact: Path,
    artifact_id: str = "art_transcript",
    kind: str = "transcript",
    work_root: Path | None = None,
    retrieved_path: Path | None = None,
) -> list[dict[str, object]]:
    retrieved_path = retrieved_path or artifact
    output_path = str(retrieved_path)
    if work_root is not None:
        output_path = str(
            PurePosixPath("/workspace").joinpath(
                *retrieved_path.relative_to(work_root).parts
            )
        )
    digest = _sha256(artifact)
    manifest_row = {
        "artifact_id": artifact_id,
        "kind": kind,
        "uri": f"artifact://sess_test/{artifact.name}",
        "checksum": f"sha256:{digest}",
        "bytes": artifact.stat().st_size,
    }
    return [
        {
            "command": "livepeer-roboflow run --help",
            "exit_code": 0,
            "output": "",
        },
        {
            "command": (
                "livepeer-roboflow run meeting-memory --source /workspace/input.mp4 "
                "--provider endpoint --json"
            ),
            "exit_code": 0,
            "output": _cli_output(command="run", session_id="sess_test"),
        },
        {
            "command": "livepeer-roboflow status sess_test --json",
            "exit_code": 0,
            "output": _cli_output(
                command="status",
                status={"session_id": "sess_test", "state": "completed"},
            ),
        },
        {
            "command": "livepeer-roboflow artifacts list sess_test --json",
            "exit_code": 0,
            "output": _cli_output(
                command="artifacts",
                operation="list",
                artifacts=[manifest_row],
            ),
        },
        {
            "command": (
                f"livepeer-roboflow artifacts get sess_test {artifact_id} "
                f"--output {output_path} --json"
            ),
            "exit_code": 0,
            "output": _cli_output(
                command="artifacts",
                operation="get",
                artifact=manifest_row,
                verified=True,
                output_path=output_path,
            ),
        },
    ]


def test_ephemeral_marketplace_is_complete_and_has_no_mcp() -> None:
    value = _marketplace_document()
    assert value["name"] == "phase3-blind"
    entry = value["plugins"][0]
    assert entry["name"] == "livepeer-agent-media"
    assert entry["source"]["path"] == "./plugins/livepeer-agent-media"
    assert entry["policy"] == {
        "installation": "AVAILABLE",
        "authentication": "ON_INSTALL",
    }
    assert "mcpServers" not in json.dumps(value)


def test_report_schema_requires_structured_recovery_and_artifacts() -> None:
    schema = _report_schema()
    required = set(schema["required"])
    assert {
        "steps",
        "ambiguities",
        "errors",
        "recovery",
        "turns",
        "elapsed_seconds",
        "status_path",
        "artifacts",
    }.issubset(required)
    assert schema["properties"]["artifacts"]["minItems"] == 1
    assert {"artifact_id", "kind"} <= set(
        schema["properties"]["artifacts"]["items"]["required"]
    )


def test_command_transcript_uses_completed_producer_events() -> None:
    output = _cli_output(
        command="status",
        status={"session_id": "sess_test", "state": "completed"},
    )
    stdout = json.dumps(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "livepeer-roboflow status sess_test --json",
                "aggregated_output": output,
                "exit_code": 0,
            },
        }
    )
    assert _command_executions(stdout) == [
        {
            "command": "livepeer-roboflow status sess_test --json",
            "output": output,
            "exit_code": 0,
        }
    ]


def test_product_document_inspection_is_limited_to_installed_plugin() -> None:
    plugin_skill = (
        "/workspace/home/.codex/plugins/cache/phase3-blind/"
        "livepeer-agent-media/0.3.0/skills/livepeer-workflow-construction/SKILL.md"
    )
    assert _product_command(f"sed -n '1,240p' {plugin_skill}") == (
        True,
        "product_document_inspection",
    )
    assert _product_command(
        f"sed -n '1,20p' {plugin_skill} && sed -n '20,40p' {plugin_skill}"
    ) == (True, "product_document_inspection")
    references = plugin_skill.rsplit("/", 1)[0] + "/references"
    assert _product_command(
        f"cat {references}/cli-contract.md {references}/recovery.md"
    ) == (True, "product_document_inspection")
    assert _product_command(
        "for f in references/cli-contract.md references/recovery.md; "
        f"do sed -n '1,260p' \"{references}/$f\"; done"
    ) == (True, "product_document_inspection")
    assert _product_command(
        "for f in cli-contract.md recovery.md; "
        f"do sed -n '1,260p' \"{references}/$f\"; done"
    ) == (True, "product_document_inspection")
    assert _product_command("sed -n '1,20p' /etc/passwd")[0] is False
    assert _product_command("cat /etc/passwd")[0] is False
    assert _product_command(
        "for f in references/cli-contract.md; "
        "do sed -n '1,260p' \"/etc/$f\"; done"
    )[0] is False


def test_retained_launcher_discovery_failure_is_product_inspection() -> None:
    retained_command = "/bin/bash -lc 'command -v livepeer-roboflow'"
    assert _product_command(_shell_program(retained_command)) == (
        True,
        "product_launcher_inspection",
    )
    transcript = _validate_observed_commands(
        [
            {
                "command": retained_command,
                "exit_code": 0,
                "output": "/workspace/venv/bin/livepeer-roboflow\n",
            },
            {
                "command": "/bin/bash -lc 'livepeer-roboflow run --help'",
                "exit_code": 0,
                "output": "",
            },
            {
                "command": (
                    "/bin/bash -lc 'livepeer-roboflow run-session meeting-memory "
                    "--source /workspace/input.mp4 --provider runner "
                    "--max-cost-usd 0 --json'"
                ),
                "exit_code": 0,
                "output": "",
            },
        ],
        expected_provider="runner",
    )
    assert transcript[0]["classification"] == "product_launcher_inspection"


def test_quote_aware_sequences_validate_every_primitive() -> None:
    plugin = (
        "/workspace/home/.codex/plugins/cache/phase3-blind/"
        "livepeer-agent-media/0.3.0"
    )
    command = (
        f"sed -n '1,240p' {plugin}/skills/"
        "livepeer-workflow-construction/SKILL.md "
        "&& command -v livepeer-roboflow || "
        f"test -x {plugin}/scripts/livepeer-cli "
        f"&& printf '%s\\n' {plugin}/scripts/livepeer-cli\n"
        "livepeer-roboflow search 'audio && video || transcript' --json"
    )
    assert _product_command(command) == (True, "product_command_batch")


def test_artifact_inspection_is_derived_from_exact_successful_get(
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "transcript-result.json"
    artifact.write_text('{"text":"hello"}', encoding="utf-8")
    command = (
        "livepeer-roboflow artifacts get sess_test art_transcript "
        "--output /workspace/transcript-result.json --json "
        "&& sed -n '1,20p' /workspace/transcript-result.json"
    )
    observations = [{"command": command, "exit_code": 0, "output": ""}]
    retrieved = _retrieved_output_paths(
        observations,
        workspace_root=tmp_path,
    )
    assert retrieved == frozenset(
        {PurePosixPath("/workspace/transcript-result.json")}
    )
    assert _product_command(
        command,
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    ) == (True, "product_command_batch")
    assert not _product_command(
        "sed -n '1,20p' /workspace/unretrieved.json",
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    )[0]


def test_phase3_command_policy_rejects_unsafe_effects() -> None:
    plugin = (
        "/workspace/home/.codex/plugins/cache/phase3-blind/"
        "livepeer-agent-media/0.3.0"
    )
    retrieved = frozenset({PurePosixPath("/workspace/transcript.txt")})
    rejected = (
        f"sed -n '1,20p' {plugin}/skills/livepeer-workflow-construction/SKILL.md "
        "&& curl https://example.invalid",
        "command -v curl",
        "command -v livepeer-roboflow | xargs echo",
        "command -v livepeer-roboflow > /workspace/path.txt",
        "command -v livepeer-roboflow && $(touch /workspace/pwned)",
        "command -v livepeer-roboflow && `touch /workspace/pwned`",
        "command -v livepeer-roboflow & touch /workspace/pwned",
        "command -v livepeer-roboflow &&",
        "test -x /tmp/livepeer-cli",
        "printf '%s\\n' \"$LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY\"",
        "source /workspace/credentials.env; printenv LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
        "sed -n '1,20p' /workspace/credentials.env",
        "sed -n '1,20p' /etc/passwd",
        "sed -i 's/a/b/' /workspace/transcript.txt",
        "sed -n '1,20p' /workspace/transcript.txt > /workspace/copy.txt",
        "sha256sum /etc/passwd",
        "jq . /workspace/transcript.txt > /workspace/copy.json",
        "touch /workspace/transcript.txt",
        "mkdir -p /workspace/output",
        "cp /workspace/transcript.txt /workspace/copy.txt",
        "curl https://example.invalid",
        "wget https://example.invalid",
        "nc example.invalid 80",
        "python -c 'from livepeer_roboflow import SessionRuntime'",
        "/tmp/livepeer-roboflow status sess_test --json",
        "livepeer-roboflow validate /tmp/workflow.json --json",
        "livepeer-roboflow validate /work/repos/livepeer/workflow.json --json",
        "livepeer-roboflow validate references/roboflow-inference/workflow.json --json",
        "livepeer-roboflow validate /workspace/credentials.env --json",
        "livepeer-roboflow status \"$LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY\" --json",
        (
            "livepeer-roboflow artifacts get sess_test art_transcript "
            "--output /workspace/credentials.env --json"
        ),
    )
    for command in rejected:
        assert not _product_command(
            command,
            retrieved_output_paths=retrieved,
        )[0], command


def test_product_commands_accept_exact_credential_prefix_and_output_inspection(
    tmp_path: Path,
) -> None:
    command = (
        "set -a\n"
        "source /workspace/credentials.env\n"
        "set +a\n"
        "livepeer-roboflow status sess_test --json"
    )
    assert _product_command(command) == (True, "product_cli")
    assert _product_command(
        command + "\nlivepeer-roboflow artifacts list sess_test --json"
    ) == (True, "product_command_batch")
    assert _product_command(command + "\npython -c 'print(1)'")[0] is False
    artifact_dir = tmp_path / "session-artifacts"
    artifact_dir.mkdir()
    artifact = artifact_dir / "transcript.txt"
    artifact.write_text('{"text":"hello"}', encoding="utf-8")
    output_path = PurePosixPath("/workspace/session-artifacts/transcript.txt")
    retrieved = frozenset({output_path})
    classify = lambda value: _product_command(
        value,
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    )
    assert classify(
        "sha256sum /workspace/session-artifacts/transcript.txt"
    ) == (True, "product_output_inspection")
    assert classify("sed -n '1,40p' /workspace/session-artifacts/transcript.txt") == (
        True,
        "product_output_inspection",
    )
    assert classify(
        "jq '{text}' /workspace/session-artifacts/transcript.txt"
    ) == (True, "product_output_inspection")
    assert classify(
        "stat /workspace/session-artifacts/transcript.txt"
    ) == (True, "product_output_inspection")
    assert classify("sed -n '1,40p' /workspace/transcript.txt")[0] is False
    assert classify("sed -n '1,40p' /workspace/credentials.env")[0] is False
    assert classify(
        "sed -n '1,40p' /workspace/artifacts/sessions/raw/status.json"
    )[0] is False


def test_validate_report_checks_completed_session_and_artifact_hash(tmp_path: Path) -> None:
    session = tmp_path / "sessions" / "one"
    session.mkdir(parents=True)
    status = session / "status.json"
    status.write_text(
        json.dumps({"session_id": "sess_test", "state": "completed"}),
        encoding="utf-8",
    )
    artifact = session / "transcript.txt"
    artifact.write_text("hello", encoding="utf-8")
    report = {
        "task": "capture",
        "success": True,
        "steps": [{"command": "livepeer-roboflow run", "outcome": "ok", "exit_code": 0}],
        "ambiguities": [],
        "errors": [],
        "recovery": [],
        "turns": 2,
        "elapsed_seconds": 3.5,
        "session_id": "sess_test",
        "status_path": str(status),
        "artifacts": [
            {
                "artifact_id": "art_transcript",
                "kind": "transcript",
                "name": "transcript.txt",
                "path": str(artifact),
                "sha256": _sha256(artifact),
            }
        ],
    }

    sanitized, artifacts = validate_report(
        report,
        work_root=tmp_path,
        observed_commands=_observed_commands(
            artifact=artifact,
            work_root=tmp_path,
        ),
    )

    assert sanitized["steps"][0]["exit_code"] == 0
    assert artifacts == [
        {
            "artifact_id": "art_transcript",
            "kind": "transcript",
            "name": "transcript.txt",
            "path": str(artifact),
            "bytes": 5,
            "sha256": _sha256(artifact),
            "verified": True,
        }
    ]
    assert sanitized["producer_validation"]["product_surface_only"] is True


def test_validate_report_rejects_escape_and_wrong_hash(tmp_path: Path) -> None:
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"session_id": "sess_test", "state": "completed"}))
    outside = tmp_path.parent / "outside.txt"
    outside.write_text("secret")
    retrieved = tmp_path / "retrieved.txt"
    retrieved.write_text("secret")
    report = {
        "task": "capture",
        "success": True,
        "steps": [{"command": "x", "outcome": "ok", "exit_code": 0}],
        "ambiguities": [],
        "errors": [],
        "recovery": [],
        "turns": 1,
        "elapsed_seconds": 0,
        "session_id": "sess_test",
        "status_path": str(status),
        "artifacts": [
            {
                "artifact_id": "art_transcript",
                "kind": "transcript",
                "name": "x",
                "path": str(outside),
                "sha256": "0" * 64,
            }
        ],
    }
    with pytest.raises(EvaluatorError, match="escapes"):
        validate_report(
            report,
            work_root=tmp_path,
            observed_commands=_observed_commands(
                artifact=outside,
                work_root=tmp_path,
                retrieved_path=retrieved,
            ),
        )


def test_validate_report_rejects_non_product_commands_and_fabricated_retrieval(
    tmp_path: Path,
) -> None:
    session = tmp_path / "sessions" / "one"
    session.mkdir(parents=True)
    status = session / "status.json"
    status.write_text(
        json.dumps({"session_id": "sess_test", "state": "completed"}),
        encoding="utf-8",
    )
    artifact = tmp_path / "transcript.txt"
    artifact.write_text("hello", encoding="utf-8")
    report = {
        "task": "capture",
        "success": True,
        "steps": [
            {
                "command": "livepeer-roboflow run meeting-memory",
                "outcome": "completed",
                "exit_code": 0,
            }
        ],
        "ambiguities": [],
        "errors": [],
        "recovery": [],
        "turns": 1,
        "elapsed_seconds": 1,
        "session_id": "sess_test",
        "status_path": str(status),
        "artifacts": [
            {
                "artifact_id": "art_transcript",
                "kind": "transcript",
                "name": artifact.name,
                "path": str(artifact),
                "sha256": _sha256(artifact),
            }
        ],
    }
    observed = _observed_commands(artifact=artifact, work_root=tmp_path)
    observed.append(
        {
            "command": "python -c 'from livepeer_roboflow.session_runtime import SessionRuntime'",
            "exit_code": 0,
            "output": "",
        }
    )
    with pytest.raises(EvaluatorError, match="non-product evaluator command"):
        validate_report(
            report,
            work_root=tmp_path,
            observed_commands=observed,
        )

    observed = _observed_commands(artifact=artifact, work_root=tmp_path)
    observed.pop()
    with pytest.raises(EvaluatorError, match="no successful artifacts-get"):
        validate_report(
            report,
            work_root=tmp_path,
            observed_commands=observed,
        )

    observed = _observed_commands(artifact=artifact, work_root=tmp_path)
    listed = json.loads(str(observed[3]["output"]))
    listed["artifacts"][0]["checksum"] = f"sha256:{'0' * 64}"
    observed[3]["output"] = json.dumps(listed)
    with pytest.raises(EvaluatorError, match="session manifest checksum"):
        validate_report(
            report,
            work_root=tmp_path,
            observed_commands=observed,
        )


def test_runner_asr_artifacts_require_real_identity_timing_and_zero_cost(
    tmp_path: Path,
) -> None:
    execution = {
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded": False,
        "transport": "bounded_http_at_eof",
        "api_endpoint": "/v1/audio/transcriptions",
        "finite_source": True,
        "source_materialization_count": 1,
    }
    event = {
        "text": "real bounded transcript",
        "start": 0.1,
        "end": 1.2,
        "media_start_seconds": 0.1,
        "media_end_seconds": 1.2,
        "authority": "nemo_bounded_asr",
        "asr_model": "stt_en_conformer_ctc_small",
        "transport": "bounded_http_at_eof",
        "recorded": False,
        "is_final": True,
    }
    result = {
        **execution,
        "provider_metadata": execution,
        "text": "real bounded transcript",
        "models": {"asr": "stt_en_conformer_ctc_small"},
        "sent_audio_seconds": 2.0,
        "events": [event],
        "transcript_events": [event],
        "words": [
            {"word": "real", "start": 0.1, "end": 0.4},
            {"word": "bounded", "start": 0.4, "end": 0.8},
            {"word": "transcript", "start": 0.8, "end": 1.2},
        ],
        "usage": {
            "actual_units": 2,
            "payment_metadata_present": False,
            "cost_usd": 0.0,
            "job_ids": [],
            "work_ids": [],
        },
    }
    paths = {
        "transcript-events.jsonl": tmp_path / "transcript-events.jsonl",
        "transcript.txt": tmp_path / "transcript.txt",
        "transcript-result.json": tmp_path / "transcript-result.json",
    }
    paths["transcript-events.jsonl"].write_text(
        json.dumps(event) + "\n",
        encoding="utf-8",
    )
    paths["transcript.txt"].write_text("real bounded transcript\n", encoding="utf-8")
    paths["transcript-result.json"].write_text(
        json.dumps(result),
        encoding="utf-8",
    )

    proof = _validate_runner_asr_artifacts(paths)
    assert proof["validated"] is True
    assert proof["model_identity"] == "stt_en_conformer_ctc_small"
    assert proof["segment_count"] == 1
    assert proof["word_count"] == 3
    assert proof["actual_units"] == 2

    result["models"]["asr"] = "fake-model"
    paths["transcript-result.json"].write_text(json.dumps(result), encoding="utf-8")
    with pytest.raises(EvaluatorError, match="placeholder ASR model identity"):
        _validate_runner_asr_artifacts(paths)


def test_phase3_uses_actual_credentials_for_raw_and_final_secret_scan(
    tmp_path: Path,
) -> None:
    secret = "opaque-phase3-secret"
    credentials = tmp_path / "credentials.env"
    credentials.write_text(
        f"LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY={secret}\n",
        encoding="utf-8",
    )
    assert secret in _credential_values(credentials)
    with pytest.raises(EvaluatorError, match="did not establish product-surface"):
        build_evidence(
            environment={},
            report={"turns": 1, "elapsed_seconds": 1},
            artifacts=[],
            observed_turns=1,
            observed_elapsed=1,
            secret_values=(secret,),
        )
    with pytest.raises(EvaluatorError, match="final blind-evaluator evidence"):
        build_evidence(
            environment={},
            report={
                "turns": 1,
                "elapsed_seconds": 1,
                "errors": [secret],
                "producer_validation": {"product_surface_only": True},
            },
            artifacts=[],
            observed_turns=1,
            observed_elapsed=1,
            secret_values=(secret,),
        )


def test_evidence_marks_environmental_isolation() -> None:
    value = build_evidence(
        environment={
            "repo_checkout_present": False,
            "repo_path_on_sys_path": False,
            "inference_version": "1.3.5",
            "wheel": "kit.whl",
            "wheel_sha256": "a" * 64,
            "plugin_manifest_sha256": "b" * 64,
            "plugin_bundle": "livepeer-agent-media-plugin-0.3.0.zip",
            "plugin_bundle_sha256": "d" * 64,
        },
        report={
            "steps": [],
            "ambiguities": [],
            "errors": [],
            "recovery": [],
            "turns": 1,
            "elapsed_seconds": 1,
            "producer_validation": {
                "product_surface_only": True,
                "artifact_manifest_correlated": True,
                "commands": [{"command": "livepeer-roboflow", "exit_code": 0}],
            },
        },
        artifacts=[
            {
                "artifact_id": "art_transcript",
                "kind": "transcript",
                "name": "transcript.txt",
                "path": "/workspace/transcript.txt",
                "bytes": 1,
                "sha256": "c" * 64,
                "verified": True,
            }
        ],
        observed_turns=2,
        observed_elapsed=3,
    )
    assert value["tier"] == "T3"
    assert value["environment"]["isolated_environment"] is True
    assert value["environment"]["repo_checkout_present"] is False
    assert value["environment"]["plugin_bundle"] == "livepeer-agent-media-plugin-0.3.0.zip"
    assert value["environment"]["plugin_bundle_sha256"] == "d" * 64
    assert value["report"]["turns"] == 2
    assert value["task"]["product_surface_only"] is True


def test_authoritative_cli_surface_accepts_plugin_bundle() -> None:
    args = _parser().parse_args(
        [
            "--work-root",
            "/tmp/work",
            "--source",
            "/tmp/input.mp4",
            "--base-venv",
            "/tmp/venv",
            "--plugin-bundle",
            "/tmp/livepeer-agent-media-plugin-0.3.0.zip",
            "--provider",
            "runner",
        ]
    )
    assert args.plugin_bundle.name == "livepeer-agent-media-plugin-0.3.0.zip"
    assert args.wheel is None
    assert args.plugin is None
    assert args.allow_unbundled_artifacts is False
    assert args.credentials_file is None


def test_python_runtime_mount_exposes_only_base_interpreter_tree(tmp_path: Path) -> None:
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").symlink_to(Path(sys.executable).resolve())

    runtime, parents = _python_runtime_mount(tmp_path)

    assert runtime == Path(sys.base_prefix).resolve()
    assert runtime not in parents
    assert Path("/") not in parents


def test_venv_clone_collapses_host_home_interpreter_symlink_chain(tmp_path: Path) -> None:
    source_bin = tmp_path / "source" / "bin"
    source_bin.mkdir(parents=True)
    outside = tmp_path / "managed-python"
    outside.symlink_to(Path(sys.executable).resolve())
    (source_bin / "python3").symlink_to(outside)
    (source_bin / "python").symlink_to("python3")

    destination = tmp_path / "cloned"
    _hardlink_clone_venv(tmp_path / "source", destination)

    expected = Path(sys.executable).resolve()
    assert (destination / "bin" / "python").readlink() == expected
    assert (destination / "bin" / "python3").readlink() == expected
