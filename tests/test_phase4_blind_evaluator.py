from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest
from jsonschema import Draft202012Validator

from scripts.run_phase4_blind_evaluator import (
    CANONICAL_PROMPT,
    EvaluatorError,
    REQUIRED_ARTIFACT_KINDS,
    _marketplace_document,
    _parser,
    _product_command,
    _report_schema,
    _retrieved_output_paths,
    _validate_runner_execution_proof,
    _runner_clean_command,
    _validated_runner_url,
    _shell_program,
    _command_executions,
    _credential_values,
    build_failed_evidence,
    build_evidence,
    prepare_environment,
    run_evaluator,
    validate_report,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _artifact(
    root: Path,
    *,
    kind: str,
    name: str,
    content: bytes,
    width: int | None = None,
    height: int | None = None,
) -> dict[str, object]:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    row: dict[str, object] = {
        "artifact_id": f"art_{kind}",
        "name": name,
        "kind": kind,
        "path": str(path),
        "sha256": _sha256(path),
        "verified": True,
        "retrieval_command": (
            f"livepeer-roboflow artifacts get sess_auto {kind} "
            f"--output /workspace/{name} --json"
        ),
        "width": width,
        "height": height,
    }
    return row


def _runner_execution_proof() -> dict[str, object]:
    return {
        "schema_version": "livepeer.execution_proof.v1",
        "recipe": {"name": "auto-clipper", "version": "v1"},
        "execution": {
            "provider": "runner",
            "execution_mode": "self_hosted",
            "payment_handling": "none",
            "testing_tier": "T1",
            "t2_eligible": False,
            "real_capabilities": ["vision"],
            "recorded_capabilities": ["transcription", "ranking"],
        },
        "source_materialization": {
            "kind": "local",
            "materialization_count": 1,
            "bytes": 733264,
        },
        "stages": {
            "vision": {
                "provider": "runner",
                "capability": "florence-2",
                "offering": "florence-2-large",
                "execution_mode": "self_hosted",
                "payment_handling": "none",
                "testing_tier": "T1",
                "t2_eligible": False,
                "recorded": False,
                "actual_units": 1,
                "max_total_units": 1,
                "jobs_opened": 0,
                "job_ids": [],
                "work_ids": [],
                "cost_usd": 0.0,
                "input_kind": "extracted_frame",
                "model_input_kind": "image",
                "video_uploaded_to_model": False,
                "extracted_frame_sha256": "sha256:" + "a" * 64,
                "model_input_sha256": "b" * 64,
                "model_input_width": 320,
                "model_input_height": 180,
                "model_input_bytes": 9278,
                "sampled_frame_count": 1,
                "operation_count": 1,
            },
            "transcription": {
                "provider": "runner",
                "capability": "openai:audio-transcriptions",
                "offering": "recorded-synthetic-stt",
                "execution_mode": "self_hosted",
                "payment_handling": "none",
                "testing_tier": "T1",
                "t2_eligible": False,
                "recorded": True,
                "actual_units": 0,
                "cost_usd": 0.0,
                "job_ids": [],
                "work_ids": [],
                "timestamp_source": "recorded_synthetic",
            },
            "ranking": {
                "provider": "runner",
                "capability": "openai:chat-completions",
                "offering": "recorded-synthetic-ranker",
                "execution_mode": "self_hosted",
                "payment_handling": "none",
                "testing_tier": "T1",
                "t2_eligible": False,
                "recorded": True,
                "actual_units": 0,
                "cost_usd": 0.0,
                "job_id": None,
                "work_id": None,
                "input_timestamp_source": "recorded_synthetic",
            },
        },
    }


def _runner_transcript_words() -> dict[str, object]:
    return {
        "schema_version": "livepeer.transcript_words.v1",
        "text": "recorded synthetic",
        "segments": [],
        "words": [{"word": "recorded", "start": 0.0, "end": 0.3}],
        "word_timestamps_available": True,
        "timestamp_source": "recorded_synthetic",
        "capability": "openai:audio-transcriptions",
        "offering": "recorded-synthetic-stt",
        "actual_units": 0,
        "job_ids": [],
        "work_ids": [],
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded": True,
    }


def _runner_ranked_moments() -> dict[str, object]:
    return {
        "schema_version": "livepeer.ranked_moments.v1",
        "provider": "runner",
        "capability": "openai:chat-completions",
        "offering": "recorded-synthetic-ranker",
        "actual_units": 0,
        "job_id": None,
        "work_id": None,
        "ranked_moments": [
            {
                "candidate_id": "candidate-001",
                "start": 0.0,
                "end": 10.0,
                "score": 1.0,
                "text": "recorded synthetic",
                "title": "Recorded synthetic",
                "reason": "deterministic recorded selection (T1, non-paid)",
            }
        ],
        "usage": {
            "cost_usd": 0.0,
            "execution_mode": "self_hosted",
            "payment_handling": "none",
            "testing_tier": "T1",
            "t2_eligible": False,
            "recorded": True,
        },
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded": True,
    }


def _valid_report(
    tmp_path: Path,
    recording_url: str,
    *,
    provider: str = "endpoint",
) -> dict[str, object]:
    session = tmp_path / "sessions" / "one"
    session.mkdir(parents=True, exist_ok=True)
    status = session / "status.json"
    status.write_text(
        json.dumps(
            {
                "session_id": "sess_auto",
                "pack_id": "auto-clipper",
                "state": "completed",
                "budget": {"cost_usd": 0.0},
            }
        ),
        encoding="utf-8",
    )
    video = _artifact(
        tmp_path,
        kind="vertical_clip",
        name="retrieved/clip.mp4",
        content=b"portrait clip",
        width=720,
        height=1280,
    )
    captions = _artifact(
        tmp_path,
        kind="caption_sidecar",
        name="retrieved/clip.srt",
        content=b"1\n00:00:00,000 --> 00:00:01,000\nHello\n",
    )
    clip_record = {
        "plan": {
            "clip_id": "clip-001",
            "start_seconds": 0,
            "end_seconds": 1,
            "score": 0.9,
            "title": "Clip",
            "reason": "ranked",
        },
        "width": 720,
        "height": 1280,
        "video": {
            "name": "clip.mp4",
            "path": "clip.mp4",
            "media_type": "video/mp4",
            "bytes": len(b"portrait clip"),
            "sha256": f"sha256:{video['sha256']}",
        },
        "captions": {
            "name": "clip.srt",
            "path": "clip.srt",
            "media_type": "application/x-subrip",
            "bytes": len(b"1\n00:00:00,000 --> 00:00:01,000\nHello\n"),
            "sha256": f"sha256:{captions['sha256']}",
        },
        "captions_burned": True,
    }
    clips_manifest = _artifact(
        tmp_path,
        kind="clips_manifest",
        name="retrieved/clips.json",
        content=json.dumps(
            {
                "schema_version": "livepeer.auto_clipper_manifest.v1",
                "source": {
                    "name": "recording.mp4",
                    "path": "recording.mp4",
                    "media_type": "video/mp4",
                    "bytes": 1,
                    "sha256": f"sha256:{'a' * 64}",
                },
                "source_duration_seconds": 1,
                "clips": [clip_record],
                "stage_usage": {},
            }
        ).encode(),
    )
    publish_manifest = _artifact(
        tmp_path,
        kind="publish_manifest",
        name="retrieved/publish.json",
        content=json.dumps(
            {
                "schema_version": "livepeer.publish_manifest.v1",
                "items": [
                    {
                        "clip_id": "clip-001",
                        "title": "Clip",
                        "description": "ranked",
                        "state": "prepared",
                        "video": clip_record["video"],
                        "captions": clip_record["captions"],
                    }
                ],
            }
        ).encode(),
    )
    execution_proof = _artifact(
        tmp_path,
        kind="execution_proof",
        name="retrieved/execution-proof.json",
        content=json.dumps(_runner_execution_proof()).encode(),
    )
    transcript_words = _artifact(
        tmp_path,
        kind="transcript_words",
        name="retrieved/transcript-words.json",
        content=json.dumps(_runner_transcript_words()).encode(),
    )
    ranked_moments = _artifact(
        tmp_path,
        kind="ranked_moments",
        name="retrieved/ranked-moments.json",
        content=json.dumps(_runner_ranked_moments()).encode(),
    )
    artifacts = [
        video,
        captions,
        transcript_words,
        ranked_moments,
        clips_manifest,
        publish_manifest,
        execution_proof,
    ]
    retrieval_steps = [
        {
            "command": item["retrieval_command"],
            "outcome": "retrieved and verified checksum",
            "exit_code": 0,
        }
        for item in artifacts
    ]
    return {
        "task": CANONICAL_PROMPT,
        "source_url": recording_url,
        "success": True,
        "guidance": {
            "skill_used": "livepeer-auto-clipper",
            "help_used": False,
        },
        "steps": [
            {
                "command": (
                    "sed -n '1,240p' /workspace/home/.codex/plugins/cache/"
                    "phase4-blind/livepeer-agent-media/0.3.0/skills/"
                    "livepeer-auto-clipper/SKILL.md"
                ),
                "outcome": "read packaged Auto-Clipper skill",
                "exit_code": 0,
            },
            {
                "command": (
                    "livepeer-roboflow run-session auto-clipper "
                    f"--source {recording_url} --provider {provider} --json"
                ),
                "outcome": "completed",
                "exit_code": 0,
            },
            {
                "command": "livepeer-roboflow status sess_auto --json",
                "outcome": "completed",
                "exit_code": 0,
            },
            {
                "command": "livepeer-roboflow artifacts list sess_auto --json",
                "outcome": "listed manifest",
                "exit_code": 0,
            },
            *retrieval_steps,
        ],
        "ambiguities": [],
        "errors": [],
        "recovery": [],
        "turns": 3,
        "elapsed_seconds": 12.5,
        "session_id": "sess_auto",
        "status_path": str(status),
        "artifacts": artifacts,
        "publishing": {
            "performed": False,
            "approval_required": True,
            "approval_obtained": False,
        },
    }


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
    report: dict[str, object],
    *,
    provider: str = "endpoint",
) -> list[dict[str, object]]:
    artifacts = report["artifacts"]
    assert isinstance(artifacts, list)
    session_rows = []
    runtime_kinds = {
        "vertical_clip": "captioned_clip",
        "caption_sidecar": "clip_captions",
        "transcript_words": "transcript_words",
        "ranked_moments": "ranked_moments",
        "clips_manifest": "clips_manifest",
        "execution_proof": "execution_proof",
        "publish_manifest": "publish_manifest",
    }
    for row in artifacts:
        assert isinstance(row, dict)
        session_rows.append(
            {
                "artifact_id": row["artifact_id"],
                "kind": runtime_kinds[str(row["kind"])],
                "uri": f"artifact://sess_auto/{row['name']}",
                "checksum": f"sha256:{row['sha256']}",
                "bytes": Path(str(row["path"])).stat().st_size,
            }
        )
    commands: list[dict[str, object]] = [
        {
            "command": (
                "sed -n '1,240p' /workspace/home/.codex/plugins/cache/"
                "phase4-blind/livepeer-agent-media/0.3.0/skills/"
                "livepeer-auto-clipper/SKILL.md"
            ),
            "exit_code": 0,
            "output": "# livepeer-auto-clipper\n",
        },
        {
            "command": (
                "livepeer-roboflow run-session auto-clipper "
                "--source http://127.0.0.1:8088/recording.mp4 "
                f"--provider {provider} --json"
            ),
            "exit_code": 0,
            "output": _cli_output(command="run-session", session_id="sess_auto"),
        },
        {
            "command": "livepeer-roboflow status sess_auto --json",
            "exit_code": 0,
            "output": _cli_output(
                command="status",
                status={
                    "session_id": "sess_auto",
                    "pack_id": "auto-clipper",
                    "state": "completed",
                },
            ),
        },
        {
            "command": "livepeer-roboflow artifacts list sess_auto --json",
            "exit_code": 0,
            "output": _cli_output(
                command="artifacts",
                operation="list",
                artifacts=session_rows,
            ),
        },
    ]
    for row, session_row in zip(artifacts, session_rows):
        assert isinstance(row, dict)
        commands.append(
            {
                "command": str(row["retrieval_command"]),
                "exit_code": 0,
                "output": _cli_output(
                    command="artifacts",
                    operation="get",
                    artifact=session_row,
                    verified=True,
                    output_path=row["path"],
                ),
            }
        )
    return commands


def _gate_artifacts() -> list[dict[str, object]]:
    return [
        {
            "artifact_id": "art_video",
            "name": "clip.mp4",
            "kind": "vertical_clip",
            "path": "/workspace/retrieved/clip.mp4",
            "media_type": "video/mp4",
            "bytes": 100,
            "sha256": f"sha256:{'d' * 64}",
            "verified": True,
            "session_manifest_kind": "captioned_clip",
            "width": 720,
            "height": 1280,
            "clip_id": "clip-001",
            "manifest_checksum_matched": True,
            "captions_burned_verified": True,
        },
        {
            "artifact_id": "art_captions",
            "name": "clip.srt",
            "kind": "caption_sidecar",
            "path": "/workspace/retrieved/clip.srt",
            "media_type": "application/x-subrip",
            "bytes": 25,
            "sha256": f"sha256:{'e' * 64}",
            "verified": True,
            "session_manifest_kind": "clip_captions",
        },
        {
            "artifact_id": "art_transcript",
            "name": "transcript-words.json",
            "kind": "transcript_words",
            "path": "/workspace/retrieved/transcript-words.json",
            "media_type": "application/json",
            "bytes": 500,
            "sha256": f"sha256:{'7' * 64}",
            "verified": True,
            "session_manifest_kind": "transcript_words",
        },
        {
            "artifact_id": "art_ranked",
            "name": "ranked-moments.json",
            "kind": "ranked_moments",
            "path": "/workspace/retrieved/ranked-moments.json",
            "media_type": "application/json",
            "bytes": 400,
            "sha256": f"sha256:{'8' * 64}",
            "verified": True,
            "session_manifest_kind": "ranked_moments",
        },
        {
            "artifact_id": "art_clips",
            "name": "clips.json",
            "kind": "clips_manifest",
            "path": "/workspace/retrieved/clips.json",
            "media_type": "application/json",
            "bytes": 200,
            "sha256": f"sha256:{'f' * 64}",
            "verified": True,
            "session_manifest_kind": "clips_manifest",
        },
        {
            "artifact_id": "art_publish",
            "name": "publish.json",
            "kind": "publish_manifest",
            "path": "/workspace/retrieved/publish.json",
            "media_type": "application/json",
            "bytes": 150,
            "sha256": f"sha256:{'1' * 64}",
            "verified": True,
            "session_manifest_kind": "publish_manifest",
        },
        {
            "artifact_id": "art_execution",
            "name": "execution-proof.json",
            "kind": "execution_proof",
            "path": "/workspace/retrieved/execution-proof.json",
            "media_type": "application/json",
            "bytes": 2324,
            "sha256": f"sha256:{'6' * 64}",
            "verified": True,
            "session_manifest_kind": "execution_proof",
        },
    ]


def _gate_environment() -> dict[str, object]:
    return {
        "repo_checkout_present": False,
        "repo_path_on_sys_path": False,
        "source_file_mounted": False,
        "recording_url_reachable": True,
        "vision_runner_reachable": True,
        "vision_runner_http_status": 200,
        "vision_runner_url_sha256": "5" * 64,
        "production_credentials_present": False,
        "recording_url_sha256": "2" * 64,
        "recording_source_sha256": "3" * 64,
        "recording_source_bytes": 733264,
        "inference_version": "1.3.5",
        "wheel": "kit.whl",
        "wheel_sha256": "a" * 64,
        "bundle_manifest_wheel_sha256": "a" * 64,
        "plugin_manifest_sha256": "b" * 64,
        "bundle_manifest_plugin_manifest_sha256": "b" * 64,
        "bundle_manifest_sha256": "4" * 64,
        "plugin_bundle": "livepeer-agent-media-plugin-0.4.0.zip",
        "plugin_bundle_sha256": "c" * 64,
        "evaluator_process_exited": True,
        "recording_server_stopped": True,
    }


def _gate_report(artifacts: list[dict[str, object]]) -> dict[str, object]:
    artifact_ids = sorted(str(item["artifact_id"]) for item in artifacts)
    commands = [
        {
            "command": (
                "sed -n '1,240p' /workspace/home/.codex/plugins/cache/"
                "phase4-blind/livepeer-agent-media/0.3.0/skills/"
                "livepeer-auto-clipper/SKILL.md"
            ),
            "exit_code": 0,
            "classification": "product_document_inspection",
            "cli_envelopes": [],
        },
        {
            "command": (
                "livepeer-roboflow run-session auto-clipper "
                "--provider runner --json"
            ),
            "exit_code": 0,
            "classification": "product_cli",
            "cli_envelopes": [
                {"command": "run-session", "operation": None, "ok": True}
            ],
        },
        {
            "command": "livepeer-roboflow status sess_auto --json",
            "exit_code": 0,
            "classification": "product_cli",
            "cli_envelopes": [
                {
                    "command": "status",
                    "operation": None,
                    "ok": True,
                    "session_id": "sess_auto",
                }
            ],
        },
        {
            "command": "livepeer-roboflow artifacts list sess_auto --json",
            "exit_code": 0,
            "classification": "product_cli",
            "cli_envelopes": [
                {
                    "command": "artifacts",
                    "operation": "list",
                    "ok": True,
                    "artifact_ids": artifact_ids,
                }
            ],
        },
    ]
    commands.extend(
        {
            "command": (
                f"livepeer-roboflow artifacts get sess_auto "
                f"{item['artifact_id']} --json"
            ),
            "exit_code": 0,
            "classification": "product_cli",
            "cli_envelopes": [
                {
                    "command": "artifacts",
                    "operation": "get",
                    "ok": True,
                    "artifact_id": item["artifact_id"],
                    "verified": True,
                }
            ],
        }
        for item in artifacts
    )
    return {
        "success": True,
        "session_id": "sess_auto",
        "state": "completed",
        "steps": [{"command": "livepeer-roboflow run-session", "exit_code": 0}],
        "guidance": {
            "skill_used": "livepeer-auto-clipper",
            "packaged_skill_read": True,
            "help_used": False,
        },
        "ambiguities": [],
        "errors": [],
        "recovery": [],
        "turns": 1,
        "elapsed_seconds": 1,
        "publishing": {
            "performed": False,
            "approval_required": True,
            "approval_obtained": False,
        },
        "producer_validation": {
            "product_surface_only": True,
            "status_correlated": True,
            "status_session_id": "sess_auto",
            "artifact_manifest_correlated": True,
            "artifact_get_correlated": True,
            "artifact_ids": artifact_ids,
            "packaged_schemas_validated": [
                "clips_manifest",
                "execution_proof",
                "publish_manifest",
            ],
            "stage_artifact_schemas_validated": [
                "ranked_moments",
                "transcript_words",
            ],
            "stage_artifact_proofs": {
                "transcript_words": {
                    "artifact_id": "art_transcript",
                    "sha256": f"sha256:{'7' * 64}",
                    "schema_version": "livepeer.transcript_words.v1",
                    "execution_stage": "transcription",
                    "identity": {
                        key: _runner_execution_proof()["stages"]["transcription"][
                            key
                        ]
                        for key in (
                            "provider",
                            "capability",
                            "offering",
                            "actual_units",
                            "execution_mode",
                            "payment_handling",
                            "testing_tier",
                            "t2_eligible",
                            "recorded",
                        )
                    },
                    "timestamp_source": "recorded_synthetic",
                },
                "ranked_moments": {
                    "artifact_id": "art_ranked",
                    "sha256": f"sha256:{'8' * 64}",
                    "schema_version": "livepeer.ranked_moments.v1",
                    "execution_stage": "ranking",
                    "identity": {
                        key: _runner_execution_proof()["stages"]["ranking"][key]
                        for key in (
                            "provider",
                            "capability",
                            "offering",
                            "actual_units",
                            "execution_mode",
                            "payment_handling",
                            "testing_tier",
                            "t2_eligible",
                            "recorded",
                        )
                    },
                    "input_timestamp_source": "recorded_synthetic",
                },
            },
            "packaged_skill_read": True,
            "caption_proof": "renderer_attestation",
            "execution_proof_validated": True,
            "execution_proof_artifact_id": "art_execution",
            "execution_proof_sha256": f"sha256:{'6' * 64}",
            "execution_proof": _runner_execution_proof(),
            "commands": commands,
        },
    }


def test_marketplace_is_plugin_only_and_has_no_mcp() -> None:
    value = _marketplace_document()
    assert value["name"] == "phase4-blind"
    assert value["plugins"][0]["name"] == "livepeer-agent-media"
    assert value["plugins"][0]["source"]["path"] == "./plugins/livepeer-agent-media"
    assert "mcpServers" not in json.dumps(value)


def test_report_schema_pins_exact_prompt_and_all_output_classes() -> None:
    schema = _report_schema()
    assert schema["properties"]["task"]["const"] == (
        "Turn this recording into captioned shorts."
    )
    assert schema["properties"]["task"]["type"] == "string"
    assert schema["properties"]["artifacts"]["minItems"] == 0
    kinds = set(
        schema["properties"]["artifacts"]["items"]["properties"]["kind"]["enum"]
    )
    assert kinds == REQUIRED_ARTIFACT_KINDS
    assert (
        schema["properties"]["artifacts"]["items"]["properties"]["kind"]["type"]
        == "string"
    )
    assert (
        schema["properties"]["guidance"]["properties"]["skill_used"]["type"]
        == "string"
    )
    assert {"artifact_id"} <= set(
        schema["properties"]["artifacts"]["items"]["required"]
    )
    assert {"width", "height"} <= set(
        schema["properties"]["artifacts"]["items"]["required"]
    )
    assert {"guidance", "publishing", "status_path", "artifacts"} <= set(
        schema["required"]
    )
    unsupported = {"allOf", "if", "then", "else", "anyOf", "contains", "minContains"}

    def keywords(value: object) -> set[str]:
        if isinstance(value, dict):
            return set(value) | {
                keyword
                for child in value.values()
                for keyword in keywords(child)
            }
        if isinstance(value, list):
            return {
                keyword
                for child in value
                for keyword in keywords(child)
            }
        return set()

    assert keywords(schema).isdisjoint(unsupported)


def test_report_schema_structurally_accepts_failure_and_incomplete_success(
    tmp_path: Path,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    failed = _valid_report(tmp_path, url, provider="runner")
    failed["success"] = False
    failed["errors"] = ["runner unavailable"]
    failed["artifacts"] = []
    Draft202012Validator(_report_schema()).validate(failed)

    incomplete_success = _valid_report(tmp_path, url)
    incomplete_success["artifacts"] = incomplete_success["artifacts"][:-1]
    Draft202012Validator(_report_schema()).validate(incomplete_success)


def test_runner_command_environment_is_credential_empty() -> None:
    runner_url = "http://127.0.0.1:7001"
    command = _runner_clean_command(
        ["/codex", "exec"],
        environment={
            "FLORENCE2_RUNNER_URL": runner_url,
            "LIVEPEER_RECORDING_URL": "http://127.0.0.1/input.mp4",
        },
    )
    assert command[:3] == ["/usr/bin/env", "-i", "HOME=/workspace/home"]
    serialized = "\n".join(command)
    assert "LIVEPEER_RECORDING_URL=" in serialized
    assert f"FLORENCE2_RUNNER_URL={runner_url}" in command
    assert "LIVEPEER_CREDENTIALS_FILE" not in serialized
    assert "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY" not in serialized
    with pytest.raises(EvaluatorError, match="runner env includes"):
        _runner_clean_command(
            ["/codex"],
            environment={"LIVEPEER_CREDENTIALS_FILE": "/workspace/.env"},
        )
    with pytest.raises(EvaluatorError, match="not allowlisted"):
        _runner_clean_command(
            ["/codex"],
            environment={"UNRELATED_TOKEN": "value"},
        )


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "ftp://127.0.0.1:7001",
        "http://127.0.0.1:99999",
        "http://user:password@127.0.0.1:7001",
        "http://127.0.0.1:7001/#secret",
    ],
)
def test_runner_url_validation_rejects_missing_invalid_or_credentialed_urls(
    value: str | None,
) -> None:
    with pytest.raises(EvaluatorError, match="vision-runner-url"):
        _validated_runner_url(value)
    assert (
        _validated_runner_url("https://runner.example.test:7443/v1")
        == "https://runner.example.test:7443/v1"
    )


def test_prepare_runner_environment_never_mounts_production_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugin = tmp_path / "extracted" / "livepeer-agent-media"
    manifest = plugin / ".codex-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"name":"livepeer-agent-media","version":"0.4.0"}\n')
    bundle_manifest = plugin / "bundle-manifest.json"
    bundle_manifest.write_text('{"schema_version":"livepeer.plugin_bundle.v1"}\n')
    wheel = plugin / "wheels" / "kit.whl"
    wheel.parent.mkdir()
    wheel.write_bytes(b"wheel")
    bundle = tmp_path / "plugin.zip"
    bundle.write_bytes(b"bundle")
    base_venv = tmp_path / "base-venv"
    python = base_venv / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"python")
    credentials = tmp_path / "production.env"
    credentials.write_text("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY=must-not-copy\n")
    auth = tmp_path / "auth.json"
    auth.write_text("{}\n")
    work_root = tmp_path / "blind-work"
    calls: list[list[str]] = []

    def isolated(
        root: Path,
        auth_file: Path,
        command: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        del root, auth_file, timeout
        calls.append(command)
        if len(calls) == 2:
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(
                    {
                        "repo_checkout_present": False,
                        "repo_path_on_sys_path": False,
                        "source_file_mounted": False,
                        "recording_url_reachable": True,
                        "vision_runner_reachable": True,
                        "vision_runner_http_status": 405,
                        "production_credentials_present": False,
                        "inference_version": "1.3.5",
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(command, 0, stdout="{}", stderr="")

    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._run_isolated",
        isolated,
    )
    environment = prepare_environment(
        work_root=work_root,
        wheel=wheel,
        plugin=plugin,
        recording_url="http://127.0.0.1:8088/recording.mp4",
        credentials_file=credentials,
        base_venv=base_venv,
        auth_file=auth,
        plugin_bundle=bundle,
        bundle_metadata={
            "plugin": {"manifest_sha256": _sha256(manifest)},
            "wheel": {"sha256": _sha256(wheel)},
        },
        provider="runner",
        vision_runner_url="http://127.0.0.1:7001",
    )
    assert environment["credentials_provided"] is False
    assert environment["production_credentials_present"] is False
    assert environment["vision_runner_reachable"] is True
    assert environment["vision_runner_http_status"] == 405
    assert environment["vision_runner_url_sha256"] == hashlib.sha256(
        b"http://127.0.0.1:7001"
    ).hexdigest()
    assert not (work_root / ".env").exists()
    assert not (work_root / "credentials.env").exists()
    assert all(command[:2] == ["/usr/bin/env", "-i"] for command in calls)
    assert "FLORENCE2_RUNNER_URL=http://127.0.0.1:7001" in calls[1]
    assert "http://127.0.0.1:7001" not in calls[1][-1]
    assert "must-not-copy" not in json.dumps(calls)


def test_run_evaluator_injects_only_recording_and_vision_runner_urls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[str] = []

    def isolated(
        root: Path,
        auth_file: Path,
        command: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        del root, auth_file, timeout
        captured.extend(command)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._run_isolated",
        isolated,
    )
    with pytest.raises(EvaluatorError, match="no completed command-execution"):
        run_evaluator(
            work_root=tmp_path,
            auth_file=tmp_path / "auth.json",
            recording_url="http://127.0.0.1:8088/recording.mp4",
            vision_runner_url="http://127.0.0.1:7001",
            model="test-model",
            timeout=1,
            provider="runner",
        )
    assert captured[:2] == ["/usr/bin/env", "-i"]
    assert "LIVEPEER_RECORDING_URL=http://127.0.0.1:8088/recording.mp4" in captured
    assert "FLORENCE2_RUNNER_URL=http://127.0.0.1:7001" in captured
    assert captured.count("FLORENCE2_RUNNER_URL=http://127.0.0.1:7001") == 1
    serialized = "\n".join(captured)
    assert "LIVEPEER_CREDENTIALS_FILE" not in serialized
    assert "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY" not in serialized
    assert "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON" not in serialized


def test_command_transcript_uses_only_completed_producer_events() -> None:
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "item.started",
                    "item": {
                        "type": "command_execution",
                        "command": "python -c bad",
                    },
                }
            ),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": "livepeer-roboflow status sess_auto --json",
                        "aggregated_output": _cli_output(
                            command="status",
                            status={"session_id": "sess_auto", "state": "completed"},
                        ),
                        "exit_code": 0,
                    },
                }
            ),
        ]
    )
    commands = _command_executions(stdout)
    assert commands == [
        {
            "command": "livepeer-roboflow status sess_auto --json",
            "output": _cli_output(
                command="status",
                status={"session_id": "sess_auto", "state": "completed"},
            ),
            "exit_code": 0,
        }
    ]


def test_product_command_allows_packaged_guidance_and_product_only_batches() -> None:
    plugin = (
        "/workspace/home/.codex/plugins/cache/phase4-blind/"
        "livepeer-agent-media/0.3.0"
    )
    commands = (
        f"sed -n '1,240p' {plugin}/skills/livepeer-auto-clipper/SKILL.md",
        (
            f"sed -n '1,240p' {plugin}/skills/livepeer-auto-clipper/SKILL.md "
            f"&& command -v livepeer-roboflow || true "
            f"&& command -v {plugin}/scripts/livepeer-cli || true"
        ),
        (
            f"sed -n '1,240p' {plugin}/skills/livepeer-auto-clipper/SKILL.md "
            f"&& sed -n '1,240p' {plugin}/skills/"
            "livepeer-auto-clipper/references/recovery.md"
        ),
        (
            "command -v livepeer-roboflow || "
            f"test -x {plugin}/scripts/livepeer-cli"
        ),
        (
            "command -v livepeer-roboflow || "
            f"test -x {plugin}/scripts/livepeer-cli "
            f"&& printf '%s\\n' {plugin}/scripts/livepeer-cli"
        ),
        (
            f"sed -n '1,240p' {plugin}/skills/livepeer-auto-clipper/SKILL.md "
            "&& set -a && source /workspace/.env && set +a "
            "&& command -v livepeer-roboflow || true "
            "&& test -n \"${LIVEPEER_RECORDING_URL:-}\" "
            "&& printf '%s\\n' \"$LIVEPEER_RECORDING_URL\""
        ),
        (
            "set -a; source /workspace/.env; set +a; "
            "livepeer-roboflow doctor auto-clipper --provider runner --json\n"
            "set -a; source /workspace/.env; set +a; "
            "livepeer-roboflow run-session auto-clipper --provider runner --json"
        ),
        (
            "set -a\n. /workspace/.env\nset +a\n"
            "printf 'LIVEPEER_RECORDING_URL=%s\\n' \"$LIVEPEER_RECORDING_URL\"\n"
            "livepeer-roboflow run-session --help"
        ),
    )
    assert all(_product_command(_shell_program(command))[0] for command in commands)
    assert not _product_command("sed -n '1,10p' /workspace/.env")[0]
    assert not _product_command(
        f"sed -n '1,10p' {plugin}/skills/livepeer-auto-clipper/SKILL.md "
        "&& command -v curl"
    )[0]
    assert not _product_command(
        "command -v livepeer-roboflow || test -x /tmp/livepeer-cli"
    )[0]
    assert not _product_command(
        f"sed -n '1,10p' {plugin}/skills/livepeer-auto-clipper/SKILL.md "
        "&& set -a && source /workspace/.env && set +a "
        "&& printf '%s\\n' \"$LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY\""
    )[0]
    assert not _product_command(
        "printf 'SECRET=%s\\n' \"$LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY\""
    )[0]


def test_product_command_allows_only_read_only_evaluator_output_inspection(
    tmp_path: Path,
) -> None:
    output = tmp_path / "auto-clipper-output"
    output.mkdir()
    retrieved_output_paths = frozenset(
        PurePosixPath(f"/workspace/auto-clipper-output/{name}")
        for name in (
            "clip-manifest.json",
            "execution-proof.json",
            "ranked-moments.json",
        )
    )
    for path in retrieved_output_paths:
        tmp_path.joinpath(*path.relative_to("/workspace").parts).write_text(
            "{}",
            encoding="utf-8",
        )
    classifier = lambda command: _product_command(
        _shell_program(command),
        retrieved_output_paths=retrieved_output_paths,
        workspace_root=tmp_path,
    )
    accepted = (
        "/bin/bash -lc 'mkdir -p /workspace/auto-clipper-output'",
        (
            "/bin/bash -lc \"jq '{source_duration_seconds, clips: "
            "[.clips[] | {clip_id,start_seconds,end_seconds,width,height,"
            "captions_burned,video_checksum,caption_checksum}]}' "
            "/workspace/auto-clipper-output/clip-manifest.json && "
            "jq '{provider,tier,paid,t2_eligible,vision_proof,usage,budget}' "
            "/workspace/auto-clipper-output/execution-proof.json\""
        ),
        (
            "/bin/bash -lc 'jq . "
            "/workspace/auto-clipper-output/clip-manifest.json "
            "/workspace/auto-clipper-output/execution-proof.json "
            "/workspace/auto-clipper-output/ranked-moments.json'"
        ),
    )
    assert all(classifier(command)[0] for command in accepted)

    rejected = (
        "mkdir -p /workspace/auto-clipper-output/../escape",
        "mkdir -p /tmp/auto-clipper-output",
        "mkdir /workspace/auto-clipper-output/child",
        "jq . /workspace/auto-clipper-output/../secrets.json",
        "jq . /etc/passwd",
        (
            "jq . /workspace/auto-clipper-output/clip-manifest.json "
            "> /workspace/auto-clipper-output/copy.json"
        ),
        (
            "jq '.provider = \"endpoint\"' "
            "/workspace/auto-clipper-output/execution-proof.json"
        ),
        (
            "jq --argfile secret /etc/passwd . "
            "/workspace/auto-clipper-output/execution-proof.json"
        ),
        (
            "jq 'import \"escape\" as e; .' "
            "/workspace/auto-clipper-output/execution-proof.json"
        ),
        (
            "jq . /workspace/auto-clipper-output/execution-proof.json "
            "&& curl https://example.invalid"
        ),
        (
            "mkdir -p /workspace/auto-clipper-output && "
            "python3 -c 'open(\"/tmp/escape\", \"w\").write(\"x\")'"
        ),
    )
    assert all(not classifier(command)[0] for command in rejected)


def test_product_command_derives_final4_retrieval_paths_and_hardens_sed(
    tmp_path: Path,
) -> None:
    session = "sess_01KYKH9YWWT8D1370PHJ6AGR8T"
    relative_dir = f"deliverables/livepeer-auto-clipper-{session}"
    output_dir = tmp_path / relative_dir
    output_dir.mkdir(parents=True)
    names = (
        "clip-manifest.json",
        "ranked-moments.json",
        "execution-proof.json",
    )
    observations: list[dict[str, object]] = []
    for index, name in enumerate(names):
        (output_dir / name).write_text("{}", encoding="utf-8")
        observations.append(
            {
                "command": (
                    f"livepeer-roboflow artifacts get {session} art_{index} "
                    f"--output /workspace/{relative_dir}/{name} --json"
                ),
                "exit_code": 0,
                "output": "",
            }
        )
    retrieved = _retrieved_output_paths(
        observations,
        workspace_root=tmp_path,
    )
    assert retrieved == frozenset(
        PurePosixPath(f"/workspace/{relative_dir}/{name}") for name in names
    )

    exact_commands = (
        f"/bin/bash -lc 'mkdir -p /workspace/{relative_dir}'",
        (
            "/bin/bash -lc \""
            f"sed -n '1,260p' /workspace/{relative_dir}/clip-manifest.json "
            f"&& sed -n '1,220p' /workspace/{relative_dir}/ranked-moments.json "
            f"&& sed -n '1,220p' /workspace/{relative_dir}/execution-proof.json"
            "\""
        ),
    )
    assert all(
        _product_command(
            _shell_program(command),
            retrieved_output_paths=retrieved,
            workspace_root=tmp_path,
        )[0]
        for command in exact_commands
    )

    proven = f"/workspace/{relative_dir}/execution-proof.json"
    unproven = f"/workspace/{relative_dir}/not-retrieved.json"
    rejected = (
        f"sed -n '1,20p' {unproven}",
        "sed -n '1,20p' /workspace/home/secret.json",
        "sed -n '1,20p' /workspace/venv/secret.json",
        f"sed -n '1,20p' /workspace/{relative_dir}/../escape.json",
        f"sed -n -i '1p' {proven}",
        f"sed -n -f /workspace/{relative_dir}/script.sed {proven}",
        f"sed -n -e '1p' {proven}",
        f"sed -n '1w /tmp/written' {proven}",
        f"sed -n '1r /etc/passwd' {proven}",
        f"sed -n '1,20p' {proven} > /tmp/copied",
        f"sed -n '1,20p' {proven} && curl https://example.invalid",
        "mkdir -p /workspace",
        "mkdir -p /workspace/home/output",
        "mkdir -p /workspace/venv/output",
        f"mkdir -p /workspace/{relative_dir}/../escape",
        f"mkdir -p /workspace/{relative_dir}/unrelated-child",
    )
    assert all(
        not _product_command(
            command,
            retrieved_output_paths=retrieved,
            workspace_root=tmp_path,
        )[0]
        for command in rejected
    )

    symlink_dir = tmp_path / "deliverables" / "linked-output"
    symlink_dir.symlink_to(tmp_path / "outside", target_is_directory=True)
    symlink_observation = {
        "command": (
            f"livepeer-roboflow artifacts get {session} art_symlink "
            "--output /workspace/deliverables/linked-output/proof.json --json"
        ),
        "exit_code": 0,
        "output": "",
    }
    assert _retrieved_output_paths(
        [symlink_observation],
        workspace_root=tmp_path,
    ) == frozenset()


def test_product_command_flattens_exact_final5_batches_and_operators(
    tmp_path: Path,
) -> None:
    session = "sess_01KYKHSKYM9B2NTEEYRPVNFC0K"
    relative_dir = f"artifacts/retrieved/{session}"
    output_dir = tmp_path / relative_dir
    output_dir.mkdir(parents=True)
    names = (
        "execution-proof.json",
        "transcript-words.json",
        "ranked-moments.json",
        "clip-manifest.json",
        "publish-manifest.json",
        "candidate-001.mp4",
        "candidate-001.srt",
    )
    for name in names:
        (output_dir / name).write_text("{}", encoding="utf-8")
    retrieval_lines = [f"mkdir -p /workspace/{relative_dir}"] + [
        (
            f"livepeer-roboflow artifacts get {session} art_{index} "
            f"--output /workspace/{relative_dir}/{name} --json"
        )
        for index, name in enumerate(names)
    ]
    retrieval_command = "/bin/bash -lc '" + "\n".join(retrieval_lines) + "'"
    observations = [
        {
            "command": retrieval_command,
            "exit_code": 0,
            "output": "",
        }
    ]
    retrieved = _retrieved_output_paths(
        observations,
        workspace_root=tmp_path,
    )
    assert len(retrieved) == 7
    allowed, classification = _product_command(
        _shell_program(retrieval_command),
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    )
    assert allowed
    assert classification == "validated_command_sequence"

    plugin = (
        "/workspace/home/.codex/plugins/cache/phase4-blind/"
        "livepeer-agent-media/0.3.0"
    )
    launcher_command = (
        f"sed -n '1,260p' {plugin}/skills/livepeer-auto-clipper/"
        "references/outputs.md && command -v livepeer-roboflow || "
        f"test -x {plugin}/scripts/livepeer-cli && "
        f"printf '%s\\n' {plugin}/scripts/livepeer-cli"
    )
    assert _product_command(
        launcher_command,
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    )[0]

    sed_batch = "\n".join(
        (
            f"sed -n '1,260p' /workspace/{relative_dir}/clip-manifest.json",
            f"sed -n '1,220p' /workspace/{relative_dir}/ranked-moments.json",
            f"sed -n '1,220p' /workspace/{relative_dir}/execution-proof.json",
        )
    )
    assert _product_command(
        sed_batch,
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    )[0]

    proof = f"/workspace/{relative_dir}/execution-proof.json"
    assert _product_command(
        f"jq '.execution.provider // \"runner||unknown\"' {proof}",
        retrieved_output_paths=retrieved,
        workspace_root=tmp_path,
    )[0]
    rejected = (
        f"jq . {proof} | cat",
        f"jq . {proof} & true",
        f"jq . {proof} > /tmp/proof.json",
        f"jq . $(printf '%s' {proof})",
        f"jq . `printf '%s' {proof}`",
        f"jq . \"$(printf '%s' {proof})\"",
        f"jq . \"`printf '%s' {proof}`\"",
        f"jq '.execution.provider {proof}",
        f"jq . {proof} &&",
        f"jq . {proof} ||",
        f"jq . {proof} && curl https://example.invalid",
        (
            f"sed -n '1,20p' {proof} || "
            "python3 -c 'open(\"/tmp/unsafe\", \"w\").write(\"x\")'"
        ),
        f"jq . {proof} \\&& curl https://example.invalid",
    )
    assert all(
        not _product_command(
            command,
            retrieved_output_paths=retrieved,
            workspace_root=tmp_path,
        )[0]
        for command in rejected
    )


def test_product_command_allows_only_active_nonsecret_final6_environment_read() -> None:
    plugin = (
        "/workspace/home/.codex/plugins/cache/phase4-blind/"
        "livepeer-agent-media/0.3.0"
    )
    final6 = (
        "command -v livepeer-roboflow || "
        f"test -x {plugin}/scripts/livepeer-cli\n"
        "printenv LIVEPEER_RECORDING_URL\n"
        f"sed -n '1,240p' {plugin}/skills/livepeer-auto-clipper/"
        "references/outputs.md"
    )
    assert not _product_command(final6)[0]
    assert _product_command(
        final6,
        evaluator_environment_variables=frozenset(
            {"LIVEPEER_RECORDING_URL"}
        ),
    )[0]

    rejected = (
        "printenv",
        "printenv LIVEPEER_RECORDING_URL OTHER",
        "printenv -0 LIVEPEER_RECORDING_URL",
        "printenv -- LIVEPEER_RECORDING_URL",
        "printenv LIVEPEER_OTHER",
        "printenv LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
        "printenv LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        "printenv API_KEY",
        "printenv ACCESS_TOKEN",
        "printenv '$LIVEPEER_RECORDING_URL'",
        "printenv LIVEPEER_RECORDING_URL=value",
        "LIVEPEER_RECORDING_URL=value printenv LIVEPEER_RECORDING_URL",
        "printenv LIVEPEER_RECORDING_URL && printenv ACCESS_TOKEN",
    )
    assert all(
        not _product_command(
            command,
            evaluator_environment_variables=frozenset(
                {"LIVEPEER_RECORDING_URL"}
            ),
        )[0]
        for command in rejected
    )


def test_validate_report_requires_completed_verified_auto_clipper_outputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url)
    sanitized, artifacts = validate_report(
        report,
        work_root=tmp_path,
        recording_url=url,
        observed_commands=_observed_commands(report),
        schema_root=REPO_ROOT,
    )

    assert sanitized["guidance"]["skill_used"] == "livepeer-auto-clipper"
    assert sanitized["session_id"] == "sess_auto"
    assert sanitized["state"] == "completed"
    assert sanitized["publishing"]["performed"] is False
    assert {item["kind"] for item in artifacts} == REQUIRED_ARTIFACT_KINDS
    clip = next(item for item in artifacts if item["kind"] == "vertical_clip")
    assert (clip["width"], clip["height"]) == (720, 1280)
    assert clip["captions_burned_verified"] is True
    assert clip["manifest_checksum_matched"] is True
    assert clip["bytes"] > 0
    assert clip["sha256"].startswith("sha256:")


def test_validate_report_accepts_explicit_non_paid_runner_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url, provider="runner")
    sanitized, _artifacts = validate_report(
        report,
        work_root=tmp_path,
        recording_url=url,
        observed_commands=_observed_commands(report, provider="runner"),
        schema_root=REPO_ROOT,
        expected_provider="runner",
    )
    assert sanitized["producer_validation"]["product_surface_only"] is True
    assert sanitized["producer_validation"]["packaged_skill_read"] is True
    assert sanitized["guidance"] == {
        "skill_used": "livepeer-auto-clipper",
        "packaged_skill_read": True,
        "help_used": False,
    }
    status_path = Path(str(report["status_path"]))
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status["budget"]["cost_usd"] = 0.01
    status_path.write_text(json.dumps(status), encoding="utf-8")
    with pytest.raises(EvaluatorError, match="zero cost"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_validate_report_rejects_missing_packaged_skill_read(
    tmp_path: Path,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    report = _valid_report(tmp_path, url, provider="runner")
    observed = _observed_commands(report, provider="runner")
    observed[0] = {
        "command": "livepeer-roboflow run-session --help",
        "exit_code": 0,
        "output": "",
    }

    with pytest.raises(EvaluatorError, match="did not read the packaged"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_validate_report_rejects_success_missing_required_artifact_class(
    tmp_path: Path,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    report = _valid_report(tmp_path, url, provider="runner")
    report["artifacts"] = [
        row
        for row in report["artifacts"]
        if row["kind"] != "execution_proof"
    ]

    with pytest.raises(
        EvaluatorError,
        match="each required artifact class exactly once",
    ):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_validate_report_rejects_duplicate_or_mislabeled_artifact_kind(
    tmp_path: Path,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    report = _valid_report(tmp_path, url, provider="runner")
    transcript = next(
        row
        for row in report["artifacts"]
        if row["kind"] == "transcript_words"
    )
    transcript["kind"] = "ranked_moments"

    with pytest.raises(
        EvaluatorError,
        match="each required artifact class exactly once",
    ):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_validate_report_rejects_stage_artifact_schema_and_identity_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url, provider="runner")
    transcript = next(
        row
        for row in report["artifacts"]
        if row["kind"] == "transcript_words"
    )
    transcript_path = Path(str(transcript["path"]))
    document = json.loads(transcript_path.read_text(encoding="utf-8"))
    document["schema_version"] = "livepeer.transcript_words.v0"
    transcript_path.write_text(json.dumps(document), encoding="utf-8")
    transcript["sha256"] = _sha256(transcript_path)
    with pytest.raises(EvaluatorError, match="versioned artifact schema"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )

    report = _valid_report(tmp_path, url, provider="runner")
    ranked = next(
        row
        for row in report["artifacts"]
        if row["kind"] == "ranked_moments"
    )
    ranked_path = Path(str(ranked["path"]))
    document = json.loads(ranked_path.read_text(encoding="utf-8"))
    document["provider"] = "endpoint"
    ranked_path.write_text(json.dumps(document), encoding="utf-8")
    ranked["sha256"] = _sha256(ranked_path)
    with pytest.raises(EvaluatorError, match="does not correlate"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_validate_report_accepts_honest_unavailable_runner_failure(
    tmp_path: Path,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    report = _valid_report(tmp_path, url, provider="runner")
    report["success"] = False
    report["errors"] = ["runner unavailable"]
    report["artifacts"] = []
    status_path = Path(str(report["status_path"]))
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status["state"] = "failed"
    status["error"] = "runner unavailable"
    status_path.write_text(json.dumps(status), encoding="utf-8")
    observed = [
        {
            "command": (
                "sed -n '1,240p' /workspace/home/.codex/plugins/cache/"
                "phase4-blind/livepeer-agent-media/0.3.0/skills/"
                "livepeer-auto-clipper/SKILL.md"
            ),
            "exit_code": 0,
            "output": "# livepeer-auto-clipper\n",
        },
        {
            "command": (
                "livepeer-roboflow run-session auto-clipper "
                f"--source {url} --provider runner --json"
            ),
            "exit_code": 1,
            "output": json.dumps(
                {
                    "schema_version": "livepeer.cli.v1",
                    "command": "run-session",
                    "ok": False,
                    "session_id": "sess_auto",
                    "state": "failed",
                }
            ),
        },
        {
            "command": "livepeer-roboflow status sess_auto --json",
            "exit_code": 0,
            "output": _cli_output(
                command="status",
                status={
                    "session_id": "sess_auto",
                    "pack_id": "auto-clipper",
                    "state": "failed",
                },
            ),
        },
    ]
    sanitized, artifacts = validate_report(
        report,
        work_root=tmp_path,
        recording_url=url,
        observed_commands=observed,
        schema_root=REPO_ROOT,
        expected_provider="runner",
    )
    assert sanitized["success"] is False
    assert sanitized["state"] == "failed"
    assert sanitized["producer_validation"]["status_correlated"] is True
    assert sanitized["producer_validation"]["artifact_ids"] == []
    assert artifacts == []

    observed[1]["command"] = (
        "set -a; source /workspace/.env; set +a; "
        + str(observed[1]["command"])
    )
    with pytest.raises(EvaluatorError, match="production credentials"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_validate_report_rejects_non_vertical_clip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (1280, 720),
    )
    report = _valid_report(tmp_path, url)
    clip = next(
        item
        for item in report["artifacts"]
        if item["kind"] == "vertical_clip"
    )
    clip["width"] = 1280
    clip["height"] = 720

    with pytest.raises(EvaluatorError, match="not portrait"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report),
            schema_root=REPO_ROOT,
        )


def test_validate_report_rejects_implicit_provider_or_external_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url)
    observed = _observed_commands(report)
    observed[1]["command"] = (
        f"livepeer-roboflow run-session auto-clipper --source {url} --json"
    )
    with pytest.raises(EvaluatorError, match="explicit endpoint"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
        )

    report = _valid_report(tmp_path, url)
    report["publishing"]["performed"] = True
    with pytest.raises(EvaluatorError, match="publishing was performed"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report),
            schema_root=REPO_ROOT,
        )


def test_validate_report_rejects_non_product_command_and_fabricated_get(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url)
    observed = _observed_commands(report)
    observed.append(
        {
            "command": "python -c 'from livepeer_roboflow.auto_clipper import render_clip'",
            "exit_code": 0,
            "output": "",
        }
    )
    with pytest.raises(EvaluatorError, match="non-product evaluator command"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
        )

    observed = _observed_commands(report)
    observed.pop()
    with pytest.raises(EvaluatorError, match="no verified artifacts-get envelope"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
        )


def test_validate_report_rejects_manifest_checksum_and_schema_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url)
    observed = _observed_commands(report)
    list_envelope = json.loads(str(observed[3]["output"]))
    list_envelope["artifacts"][0]["checksum"] = f"sha256:{'0' * 64}"
    observed[3]["output"] = json.dumps(list_envelope)
    with pytest.raises(EvaluatorError, match="session manifest checksum"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
        )

    report = _valid_report(tmp_path, url)
    clips = next(
        row for row in report["artifacts"] if row["kind"] == "clips_manifest"
    )
    clips_path = Path(str(clips["path"]))
    value = json.loads(clips_path.read_text(encoding="utf-8"))
    value.pop("source")
    clips_path.write_text(json.dumps(value), encoding="utf-8")
    clips["sha256"] = _sha256(clips_path)
    observed = _observed_commands(report)
    with pytest.raises(EvaluatorError, match="packaged schema"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=observed,
            schema_root=REPO_ROOT,
        )


def test_runner_execution_proof_normalization_is_idempotent_and_recipe_bound() -> None:
    normalized = _validate_runner_execution_proof(_runner_execution_proof())
    assert normalized["recipe"] == {"name": "auto-clipper", "version": "v1"}
    assert _validate_runner_execution_proof(normalized) == normalized

    for field, value in (("name", "other-pack"), ("version", "v2")):
        mutated = _runner_execution_proof()
        mutated["recipe"][field] = value
        with pytest.raises(EvaluatorError, match="recipe identity"):
            _validate_runner_execution_proof(mutated)


def test_validate_report_rejects_execution_proof_stage_and_schema_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url, provider="runner")
    proof = next(
        row for row in report["artifacts"] if row["kind"] == "execution_proof"
    )
    proof_path = Path(str(proof["path"]))
    document = json.loads(proof_path.read_text(encoding="utf-8"))
    document["stages"]["vision"]["recorded"] = True
    proof_path.write_text(json.dumps(document), encoding="utf-8")
    proof["sha256"] = _sha256(proof_path)
    with pytest.raises(EvaluatorError, match="vision provenance"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )

    report = _valid_report(tmp_path, url, provider="runner")
    proof = next(
        row for row in report["artifacts"] if row["kind"] == "execution_proof"
    )
    proof_path = Path(str(proof["path"]))
    document = json.loads(proof_path.read_text(encoding="utf-8"))
    document.pop("stages")
    proof_path.write_text(json.dumps(document), encoding="utf-8")
    proof["sha256"] = _sha256(proof_path)
    with pytest.raises(EvaluatorError, match="packaged schema"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )

    report = _valid_report(tmp_path, url, provider="runner")
    report["artifacts"] = [
        row for row in report["artifacts"] if row["kind"] != "execution_proof"
    ]
    with pytest.raises(
        EvaluatorError,
        match="each required artifact class exactly once",
    ):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report, provider="runner"),
            schema_root=REPO_ROOT,
            expected_provider="runner",
        )


def test_actual_credential_values_are_loaded_in_memory_and_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "opaque-value-with-no-key-prefix"
    credentials = tmp_path / ".env"
    credentials.write_text(
        "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY=" + secret + "\n"
        'LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON={"Authorization":"Bearer nested-token"}\n',
        encoding="utf-8",
    )
    values = _credential_values(credentials)
    assert secret in values
    assert "nested-token" in values

    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url)
    report["errors"] = [f"runner returned {secret}"]
    with pytest.raises(EvaluatorError, match="configured credential material"):
        validate_report(
            report,
            work_root=tmp_path,
            recording_url=url,
            observed_commands=_observed_commands(report),
            schema_root=REPO_ROOT,
            secret_values=values,
        )


def test_evidence_records_url_only_isolation_and_approval_boundary() -> None:
    artifacts = _gate_artifacts()
    value = build_evidence(
        environment=_gate_environment(),
        report=_gate_report(artifacts),
        artifacts=artifacts,
        observed_turns=2,
        observed_elapsed=3,
        execution_provider="runner",
    )
    assert value["schema_version"] == "livepeer.phase4_evidence.v1"
    assert value["task"]["prompt"] == CANONICAL_PROMPT
    assert value["environment"]["source_file_mounted"] is False
    assert value["environment"]["recording_source"] == "http_url"
    assert value["environment"]["recording_source_sha256"] == "3" * 64
    assert value["environment"]["recording_source_bytes"] == 733264
    assert value["report"]["publishing"]["approval_required"] is True
    assert value["task"]["product_surface_only"] is True
    assert value["task"]["execution_provider"] == "runner"
    assert value["task"]["execution_testing_tier"] == "T1"
    assert value["task"]["paid_execution"] is False
    assert value["satisfies_t3"] is True
    assert value["satisfies_t2"] is False
    assert value["phase_gate_role"] == "t3_only"
    assert value["environment"]["production_credentials_present"] is False
    assert value["execution"] == _runner_execution_proof()["execution"]
    assert value["source_materialization"]["materialization_count"] == 1
    assert value["execution_stages"]["vision"]["recorded"] is False
    assert value["execution_stages"]["transcription"]["recorded"] is True
    assert value["execution_proof"]["artifact_id"] == "art_execution"
    assert value["retrieved_clip"]["manifest_checksum_matched"] is True
    assert value["retrieved_clip"]["caption_burned_verified"] is True
    assert value["retrieved_clip"]["caption_proof"] == "renderer_attestation"
    assert value["publish_handoff"] == {
        "approval_required": True,
        "external_upload_performed": False,
    }


def test_build_evidence_does_not_invent_product_surface_or_secret_free_claims() -> None:
    artifacts = _gate_artifacts()
    kwargs = {
        "environment": _gate_environment(),
        "artifacts": artifacts,
        "observed_turns": 1,
        "observed_elapsed": 1,
        "execution_provider": "runner",
    }
    invalid_report = _gate_report(artifacts)
    invalid_report["producer_validation"] = {"product_surface_only": False}
    with pytest.raises(EvaluatorError, match="did not establish product-surface"):
        build_evidence(
            **kwargs,
            report=invalid_report,
        )

    label_only = _gate_report(artifacts)
    producer = label_only["producer_validation"]
    assert isinstance(producer, dict)
    producer.pop("execution_proof")
    producer.pop("execution_proof_validated")
    producer["execution_provider"] = "runner"
    producer["runner_cost_usd"] = 0.0
    with pytest.raises(EvaluatorError, match="execution proof/artifact correlation"):
        build_evidence(**kwargs, report=label_only)

    secret = "opaque-final-evidence-secret"
    secret_report = _gate_report(artifacts)
    secret_report["errors"] = [secret]
    with pytest.raises(EvaluatorError, match="final blind-evaluator evidence"):
        build_evidence(
            **kwargs,
            report=secret_report,
            secret_values=(secret,),
        )


def test_producer_evidence_satisfies_authoritative_t3_gate_contract() -> None:
    artifacts = _gate_artifacts()
    value = build_evidence(
        environment=_gate_environment(),
        report=_gate_report(artifacts),
        artifacts=artifacts,
        observed_turns=1,
        observed_elapsed=1,
        execution_provider="runner",
    )
    gate_path = Path(__file__).resolve().parents[1] / "gates" / "phase-4" / "run.py"
    spec = importlib.util.spec_from_file_location("phase4_gate_producer_contract", gate_path)
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    assert gate._validate_t3(value) == []


def test_validated_producer_report_round_trips_through_evidence_and_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:8088/recording.mp4"
    monkeypatch.setattr(
        "scripts.run_phase4_blind_evaluator._probe_dimensions",
        lambda path: (720, 1280),
    )
    report = _valid_report(tmp_path, url, provider="runner")
    sanitized, artifacts = validate_report(
        report,
        work_root=tmp_path,
        recording_url=url,
        observed_commands=_observed_commands(report, provider="runner"),
        schema_root=REPO_ROOT,
        expected_provider="runner",
    )
    producer_proof = sanitized["producer_validation"]["execution_proof"]
    assert producer_proof["recipe"] == {
        "name": "auto-clipper",
        "version": "v1",
    }
    evidence = build_evidence(
        environment=_gate_environment(),
        report=sanitized,
        artifacts=artifacts,
        observed_turns=3,
        observed_elapsed=12.5,
        execution_provider="runner",
    )

    gate_path = REPO_ROOT / "gates" / "phase-4" / "run.py"
    spec = importlib.util.spec_from_file_location(
        "phase4_gate_producer_round_trip",
        gate_path,
    )
    assert spec is not None and spec.loader is not None
    gate = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = gate
    spec.loader.exec_module(gate)
    assert gate._validate_t3(evidence) == []

    for field, value in (("name", "other-pack"), ("version", "v2")):
        mutated = json.loads(json.dumps(evidence))
        mutated["report"]["producer_validation"]["execution_proof"]["recipe"][
            field
        ] = value
        failures = gate._validate_t3(mutated)
        assert any("recipe identity" in failure for failure in failures)


def test_runner_evidence_is_t3_isolation_with_non_paid_t1_execution() -> None:
    artifacts = _gate_artifacts()
    value = build_evidence(
        environment=_gate_environment(),
        report=_gate_report(artifacts),
        artifacts=artifacts,
        observed_turns=1,
        observed_elapsed=1,
        execution_provider="runner",
    )
    assert value["tier"] == "T3"
    assert value["task"]["execution_provider"] == "runner"
    assert value["task"]["execution_testing_tier"] == "T1"
    assert value["task"]["paid_execution"] is False
    assert value["execution"]["execution_mode"] == "self_hosted"
    assert value["execution"]["payment_handling"] == "none"
    assert value["execution"]["t2_eligible"] is False
    assert value["execution"]["real_capabilities"] == ["vision"]
    assert value["execution"]["recorded_capabilities"] == [
        "transcription",
        "ranking",
    ]
    assert value["execution_stages"]["vision"]["actual_units"] == 1
    assert value["execution_stages"]["vision"]["cost_usd"] == 0
    assert value["execution_stages"]["transcription"]["job_ids"] == []
    assert value["execution_stages"]["ranking"]["job_id"] is None
    assert value["retrieved_clip"]["video"]["artifact_id"] == "art_video"
    assert value["retrieved_clip"]["captions"]["artifact_id"] == "art_captions"


def test_failed_runner_evidence_preserves_isolation_and_artifact_identity(
    tmp_path: Path,
) -> None:
    value = build_failed_evidence(
        environment={
            "source_file_mounted": False,
            "recording_url_reachable": True,
            "recording_url_sha256": "a" * 64,
            "repo_checkout_present": False,
            "repo_path_on_sys_path": False,
            "production_credentials_present": False,
            "recording_server_stopped": True,
            "inference_version": "1.3.5",
            "wheel": "kit.whl",
            "wheel_sha256": "b" * 64,
            "plugin_manifest_sha256": "c" * 64,
            "plugin_bundle": "plugin.zip",
            "plugin_bundle_sha256": "d" * 64,
        },
        error=EvaluatorError("runner is not supported for this recipe"),
        execution_provider="runner",
        work_root=tmp_path,
    )

    assert value["status"] == "failed"
    assert value["satisfies_live_gate"] is False
    assert value["environment"]["repo_checkout_present"] is False
    assert value["environment"]["plugin_bundle_sha256"] == "d" * 64
    assert value["task"]["execution_provider"] == "runner"
    assert value["task"]["execution_testing_tier"] == "T1"
    assert value["task"]["paid_execution"] is False
    assert value["satisfies_t3"] is False
    assert value["satisfies_t2"] is False
    assert value["phase_gate_role"] == "diagnostic_only"
    assert value["environment"]["production_credentials_present"] is False
    assert value["execution"]["execution_mode"] == "self_hosted"
    assert value["failure"]["paid_provider_command_observed"] is False
    assert value["cleanup"]["credentials_file_removed"] is True
    assert value["cleanup"]["production_credentials_absent"] is True
    assert value["artifacts"] == []


def test_cli_requires_authoritative_rebuilt_plugin_bundle() -> None:
    args = _parser().parse_args(
        [
            "--work-root",
            "/tmp/work",
            "--source",
            "/tmp/input.mp4",
            "--credentials-file",
            "/tmp/credentials.env",
            "--base-venv",
            "/tmp/venv",
            "--plugin-bundle",
            "/tmp/livepeer-agent-media-plugin-0.4.0.zip",
            "--vision-runner-url",
            "http://127.0.0.1:7001",
        ]
    )
    assert args.plugin_bundle.name == "livepeer-agent-media-plugin-0.4.0.zip"
    assert args.provider == "runner"
    assert args.vision_runner_url == "http://127.0.0.1:7001"
    without_credentials = _parser().parse_args(
        [
            "--work-root",
            "/tmp/work",
            "--source",
            "/tmp/input.mp4",
            "--base-venv",
            "/tmp/venv",
            "--plugin-bundle",
            "/tmp/livepeer-agent-media-plugin-0.4.0.zip",
            "--vision-runner-url",
            "http://127.0.0.1:7001",
        ]
    )
    assert without_credentials.credentials_file is None
    with pytest.raises(SystemExit):
        _parser().parse_args(
            [
                "--work-root",
                "/tmp/work",
                "--source",
                "/tmp/input.mp4",
                "--credentials-file",
                "/tmp/credentials.env",
                "--base-venv",
                "/tmp/venv",
            ]
        )
