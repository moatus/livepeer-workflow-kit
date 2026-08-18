"""Phase 3 agent-grade CLI contracts (offline, deterministic, and cwd-independent)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest
from jsonschema import Draft202012Validator

from livepeer_roboflow import cli
from livepeer_roboflow.cli_contract import (
    CLI_EVENT_SCHEMA_VERSION,
    CLI_SCHEMA_VERSION,
    redact,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _json(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    output = capsys.readouterr().out.strip()
    assert output
    return json.loads(output)


def _assert_envelope(payload: Dict[str, Any], command: str, ok: bool) -> None:
    assert payload["schema_version"] == CLI_SCHEMA_VERSION
    assert payload["command"] == command
    assert payload["ok"] is ok
    assert isinstance(payload["result"], dict)
    assert (payload["error"] is None) is ok


def test_usage_error_is_json_and_exit_two(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["transcribe", "audio.wav", "--json"])
    payload = _json(capsys)
    assert rc == 2
    _assert_envelope(payload, "transcribe", False)
    assert payload["error"].startswith("usage:")


def test_operational_error_is_json_and_exit_one(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    rc = cli.main(["status", "missing", "--sessions-root", str(tmp_path), "--json"])
    payload = _json(capsys)
    assert rc == 1
    _assert_envelope(payload, "status", False)
    assert "session not found" in payload["error"]


def test_capabilities_and_search_are_cwd_independent(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)

    assert cli.main(["capabilities", "--json"]) == 0
    capabilities = _json(capsys)
    _assert_envelope(capabilities, "capabilities", True)
    assert capabilities["count"] > 0
    assert capabilities["manifest"]["schema_version"] == "livepeer.capability_manifest.v1"

    assert cli.main(["search", "--task", "transcribe", "--json"]) == 0
    search = _json(capsys)
    _assert_envelope(search, "search", True)
    assert search["filters"] == {"task": "transcribe"}
    assert search["count"] > 0


def test_build_golden_is_cwd_independent_and_writes_sourcemap(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "screen.json"
    rc = cli.main(
        ["build", "screen-understanding", "--output", str(output), "--json"]
    )
    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, "build", True)
    assert output.is_file()
    assert (tmp_path / "screen.sourcemap.json").is_file()
    assert hashlib.sha256(output.read_bytes()).hexdigest() == payload["sha256"]


def test_validate_standalone_workflow(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    stock_checks: list[Dict[str, Any]] = []

    def stock(workflow: Dict[str, Any], *, require_stock_parser: bool) -> None:
        assert require_stock_parser is True
        stock_checks.append(workflow)

    monkeypatch.setattr(cli, "validate_public_workflow", stock)
    output = tmp_path / "screen.json"
    assert cli.main(
        ["build", "screen-understanding", "--output", str(output), "--json"]
    ) == 0
    _json(capsys)

    rc = cli.main(["validate", str(output), "--json"])
    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, "validate", True)
    assert payload["target_kind"] == "workflow"
    assert {item["check"] for item in payload["checks"]} == {
        "public_workflow_contract",
    }
    assert len(stock_checks) == 1


def _session(tmp_path: Path, *, external_artifact: bool = False) -> tuple[Path, str]:
    session = tmp_path / "sessions" / "sess_cli"
    artifact = (
        tmp_path / "external.txt"
        if external_artifact
        else session / "artifacts" / "transcript.txt"
    )
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("hello world\n", encoding="utf-8")
    checksum = f"sha256:{hashlib.sha256(artifact.read_bytes()).hexdigest()}"
    session.mkdir(parents=True, exist_ok=True)
    (session / "status.json").write_text(
        json.dumps({"session_id": "sess_cli", "state": "completed"}) + "\n",
        encoding="utf-8",
    )
    events = [
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_1",
            "session_id": "sess_cli",
            "event_type": "transcript.segment",
            "created_at": "2026-07-19T00:00:00Z",
        },
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_2",
            "session_id": "sess_cli",
            "event_type": "session.completed",
            "created_at": "2026-07-19T00:00:01Z",
        },
    ]
    (session / "events.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )
    (session / "artifact-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "livepeer.artifact_manifest.v1",
                "session_id": "sess_cli",
                "root_uri": "artifact://sess_cli",
                "artifacts": [
                    {
                        "artifact_id": "art_1",
                        "kind": "transcript",
                        "uri": "artifact://sess_cli/artifacts/transcript.txt",
                        "local_path": str(artifact),
                        "checksum": checksum,
                    }
                ],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return session, checksum


def test_status_events_and_artifact_list_get(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    session, checksum = _session(tmp_path)
    root = session.parent

    assert cli.main(["status", "sess_cli", "--sessions-root", str(root), "--json"]) == 0
    status = _json(capsys)
    _assert_envelope(status, "status", True)
    assert status["status"]["state"] == "completed"

    assert cli.main(
        ["events", "sess_cli", "--sessions-root", str(root), "--tail", "1", "--json"]
    ) == 0
    events = _json(capsys)
    _assert_envelope(events, "events", True)
    assert events["count"] == 1
    assert events["events"][0]["event_id"] == "evt_2"

    assert cli.main(
        ["artifacts", "list", "sess_cli", "--sessions-root", str(root), "--json"]
    ) == 0
    listed = _json(capsys)
    _assert_envelope(listed, "artifacts", True)
    assert listed["operation"] == "list"
    assert listed["artifacts"][0]["checksum"] == checksum

    destination = tmp_path / "retrieved.txt"
    assert cli.main(
        [
            "artifacts",
            "get",
            "sess_cli",
            "art_1",
            "--sessions-root",
            str(root),
            "--output",
            str(destination),
            "--json",
        ]
    ) == 0
    retrieved = _json(capsys)
    _assert_envelope(retrieved, "artifacts", True)
    assert retrieved["operation"] == "get"
    assert retrieved["verified"] is True
    assert destination.read_text(encoding="utf-8") == "hello world\n"


def test_status_resolves_runtime_id_when_directory_is_timestamp_named(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    session, _checksum = _session(tmp_path)
    timestamped = session.with_name("20260720T002302Z")
    session.rename(timestamped)

    rc = cli.main(
        [
            "status",
            "sess_cli",
            "--sessions-root",
            str(timestamped.parent),
            "--json",
        ]
    )

    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, "status", True)
    assert payload["session_dir"] == str(timestamped.resolve())
    assert payload["status"]["session_id"] == "sess_cli"


def test_artifact_get_rejects_manifest_path_escape(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    session, _ = _session(tmp_path, external_artifact=True)
    rc = cli.main(
        [
            "artifacts",
            "get",
            str(session),
            "art_1",
            "--json",
        ]
    )
    payload = _json(capsys)
    assert rc == 1
    _assert_envelope(payload, "artifacts", False)
    assert "escapes the session directory" in payload["error"]


def test_artifact_get_rejects_checksum_tampering(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    session, _ = _session(tmp_path)
    (session / "artifacts" / "transcript.txt").write_text("tampered", encoding="utf-8")
    rc = cli.main(["artifacts", "get", str(session), "art_1", "--json"])
    payload = _json(capsys)
    assert rc == 1
    assert "checksum mismatch" in payload["error"]


def test_events_follow_json_is_versioned_ndjson(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    session, _ = _session(tmp_path)
    rc = cli.main(["events", str(session), "--follow", "--json"])
    assert rc == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]
    assert [record["sequence"] for record in records] == [1, 2]
    assert all(record["schema_version"] == CLI_EVENT_SCHEMA_VERSION for record in records)
    assert all(record["session_id"] == "sess_cli" for record in records)


def test_events_follow_failure_is_one_versioned_ndjson_record(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    rc = cli.main(
        [
            "events",
            "missing",
            "--sessions-root",
            str(tmp_path),
            "--follow",
            "--json",
        ]
    )
    assert rc == 1
    record = json.loads(capsys.readouterr().out)
    assert record["schema_version"] == CLI_EVENT_SCHEMA_VERSION
    assert record["ok"] is False
    assert record["event"] is None
    assert "session not found" in record["error"]


def test_exported_cli_schemas_validate_finite_and_stream_records(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    assert cli.main(["version", "--json"]) == 0
    finite = _json(capsys)
    finite_schema = json.loads(
        (REPO_ROOT / "schemas" / "cli" / "cli-envelope.v1.json").read_text(
            encoding="utf-8"
        )
    )
    Draft202012Validator(finite_schema).validate(finite)

    session, _ = _session(tmp_path)
    assert cli.main(["events", str(session), "--follow", "--json"]) == 0
    records = [
        json.loads(line)
        for line in capsys.readouterr().out.strip().splitlines()
    ]
    stream_schema = json.loads(
        (REPO_ROOT / "schemas" / "cli" / "cli-stream-record.v1.json").read_text(
            encoding="utf-8"
        )
    )
    validator = Draft202012Validator(stream_schema)
    for record in records:
        validator.validate(record)


@pytest.mark.parametrize(
    ("verb", "path_name", "method_name"),
    [
        ("transcribe", "sample.wav", "transcribe"),
        ("analyze", "frame.jpg", "analyze_image"),
    ],
)
def test_direct_helpers_are_explicit_and_surface_normalized_result(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    verb: str,
    path_name: str,
    method_name: str,
) -> None:
    media = tmp_path / path_name
    media.write_bytes(b"fixture")
    calls: list[Dict[str, Any]] = []

    def fake_execute(driver: Any, input: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
        calls.append({"driver": driver, "input": input, **kwargs})
        return {
            "schema_version": "livepeer.capability_result.v1",
            "capability": "test:capability",
            "offering": "test-offering",
            "provider": "endpoint",
            "status": "completed",
            "data": {"text": "ok"},
            "events": [],
            "artifacts": [],
            "usage": {},
            "provider_metadata": {},
            "session": {},
        }

    monkeypatch.setattr(cli, "execute_livepeer_capability", fake_execute)
    rc = cli.main(
        [
            verb,
            str(media),
            "--provider",
            "endpoint",
            "--max-total-units",
            "7",
            "--json",
        ]
    )
    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, verb, True)
    assert payload["provider"] == "endpoint"
    assert payload["max_total_units"] == 7
    assert payload["capability_result"]["status"] == "completed"
    assert calls[0]["provider"] == "endpoint"
    assert calls[0]["max_price_wei"] is None
    assert calls[0]["timeout_seconds"] is None
    if verb == "transcribe":
        assert calls[0]["input"]["max_total_units"] == 7
        assert "max_total_units_per_chunk" not in calls[0]["input"]
    else:
        assert calls[0]["input"]["max_total_units"] == 7


def test_runner_provider_is_not_on_direct_helper_provider_surface() -> None:
    parser = cli.build_parser()
    for command, path in (("analyze", "frame.png"), ("transcribe", "sample.wav")):
        with pytest.raises(cli.CLIUsageError):
            parser.parse_args(
                [
                    command,
                    path,
                    "--provider",
                    "runner",
                    "--json",
                ]
            )

    analyze = parser.parse_args(
        [
            "analyze",
            "frame.png",
            "--provider",
            "endpoint",
            "--max-total-units",
            "1",
            "--json",
        ]
    )
    assert analyze.provider == "endpoint"
    assert analyze.max_total_units == 1
    with pytest.raises(cli.CLIUsageError):
        parser.parse_args(
            [
                "analyze",
                "frame.png",
                "--provider",
                "runner",
                "--json",
            ]
        )


@pytest.mark.parametrize("value", ["0", "-1", "not-an-int"])
def test_direct_helper_rejects_invalid_work_unit_cap(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    value: str,
) -> None:
    media = tmp_path / "sample.wav"
    media.write_bytes(b"fixture")
    rc = cli.main(
        [
            "transcribe",
            str(media),
            "--provider",
            "endpoint",
            "--max-total-units",
            value,
            "--json",
        ]
    )
    payload = _json(capsys)
    assert rc == 2
    _assert_envelope(payload, "transcribe", False)


@pytest.mark.skip(reason="Phase 7 removed run-session")
def test_run_session_alias_propagates_provider(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("LIVEPEER_VISION_BACKEND", raising=False)
    calls: list[Dict[str, Any]] = []

    class Runtime:
        def run(self, pack: Any, params: Dict[str, Any], **kwargs: Any) -> Any:
            calls.append(
                {
                    "params": dict(params),
                    "max_cost_usd": pack.manifest.runtime.budget.max_cost_usd,
                }
            )
            return SimpleNamespace(
                session_id="sess_alias",
                state="completed",
                degraded=False,
                degradation_reasons=[],
                status_path=str(tmp_path / "status.json"),
                events_path=str(tmp_path / "events.jsonl"),
                event_count=0,
                artifact_manifest_path=str(tmp_path / "artifact-manifest.json"),
                search_index_path=None,
                search_doc_count=0,
                error=None,
            )

    monkeypatch.setattr(cli, "SessionRuntime", Runtime)
    rc = cli.main(
        [
            "run-session",
            "meeting-memory",
            "--source",
            "fixture.mp4",
            "--provider",
            "gateway_sdk",
            "--max-fps",
            "0.5",
            "--audio-max-total-units",
            "9",
            "--max-cost-usd",
            "0.25",
            "--session-dir",
            str(tmp_path),
            "--json",
        ]
    )
    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, "run-session", True)
    assert calls[0]["params"]["provider"] == "gateway_sdk"
    assert calls[0]["params"]["max_fps"] == 0.5
    assert calls[0]["params"]["audio_max_total_units"] == 9
    assert calls[0]["max_cost_usd"] == 0.25
    assert payload["budgets"] == {
        "max_fps": 0.5,
        "audio_max_total_units": 9,
        "max_cost_usd": 0.25,
    }


@pytest.mark.skip(reason="Phase 7 removed run-session and the runner provider")
def test_run_session_propagates_self_hosted_backend_only_for_runner_provider(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    calls: list[Dict[str, Any]] = []

    class Runtime:
        def run(self, pack: Any, params: Dict[str, Any], **kwargs: Any) -> Any:
            calls.append(dict(params))
            return SimpleNamespace(
                session_id="sess_runner",
                state="completed",
                degraded=False,
                degradation_reasons=[],
                status_path=str(tmp_path / "status.json"),
                events_path=str(tmp_path / "events.jsonl"),
                event_count=0,
                artifact_manifest_path=str(tmp_path / "artifact-manifest.json"),
                search_index_path=None,
                search_doc_count=0,
                error=None,
            )

    monkeypatch.setenv("LIVEPEER_VISION_BACKEND", "remote")
    monkeypatch.setattr(cli, "SessionRuntime", Runtime)

    rc = cli.main(
        [
            "run-session",
            "meeting-memory",
            "--source",
            "fixture.mp4",
            "--provider",
            "runner",
            "--session-dir",
            str(tmp_path),
            "--json",
        ]
    )

    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, "run-session", True)
    assert calls[0]["provider"] == "runner"
    assert calls[0]["vision_backend"] == "remote"
    assert calls[0]["max_fps"] == pytest.approx(
        math.nextafter(1.0 / 60.0, 0.0)
    )
    assert payload["budgets"]["requested_max_fps"] == 0.2
    assert payload["budgets"]["max_fps"] == calls[0]["max_fps"]
    assert payload["budgets"]["runner_single_frame_cap"] is True


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--max-fps", "0"),
        ("--max-fps", "nan"),
        ("--audio-max-total-units", "-1"),
        ("--max-cost-usd", "0"),
    ],
)
def test_run_session_rejects_invalid_budget_caps_as_usage_errors(
    capsys: pytest.CaptureFixture[str],
    option: str,
    value: str,
) -> None:
    rc = cli.main(
        [
            "run-session",
            "meeting-memory",
            "--provider",
            "endpoint",
            option,
            value,
            "--json",
        ]
    )
    payload = _json(capsys)
    assert rc == 2
    _assert_envelope(payload, "run-session", False)


@pytest.mark.skip(reason="Phase 7 removed the runner provider")
def test_runner_accepts_explicit_zero_cost_ceiling(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    calls: list[Dict[str, Any]] = []

    class Runtime:
        def run(self, pack: Any, params: Dict[str, Any], **kwargs: Any) -> Any:
            calls.append(
                {
                    "provider": params["provider"],
                    "max_cost_usd": pack.manifest.runtime.budget.max_cost_usd,
                }
            )
            return SimpleNamespace(
                session_id="sess_zero_cost_runner",
                state="completed",
                degraded=False,
                degradation_reasons=[],
                status_path=str(tmp_path / "status.json"),
                events_path=str(tmp_path / "events.jsonl"),
                event_count=0,
                artifact_manifest_path=str(tmp_path / "artifact-manifest.json"),
                search_index_path=None,
                search_doc_count=0,
                error=None,
            )

    monkeypatch.setattr(cli, "SessionRuntime", Runtime)
    rc = cli.main(
        [
            "run-session",
            "meeting-memory",
            "--source",
            "fixture.mp4",
            "--provider",
            "runner",
            "--max-cost-usd",
            "0",
            "--session-dir",
            str(tmp_path),
            "--json",
        ]
    )

    payload = _json(capsys)
    assert rc == 0
    _assert_envelope(payload, "run-session", True)
    assert calls == [{"provider": "runner", "max_cost_usd": 0.0}]
    assert payload["budgets"]["max_cost_usd"] == 0.0


def test_recursive_secret_redaction_covers_errors(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "super-secret")

    def fail(_: Any) -> Any:
        raise ValueError(
            "authorization=Bearer super-secret api_key=super-secret"
        )

    monkeypatch.setattr(cli, "cmd_version", fail)
    parser = cli.build_parser()
    # Patch the parser target because build_parser snapshots the callable.
    args = parser.parse_args(["version", "--json"])
    args.func = fail
    monkeypatch.setattr(cli, "build_parser", lambda: parser)

    rc = cli.main(["version", "--json"])
    payload = _json(capsys)
    assert rc == 1
    assert payload["error_code"] == "invalid_value"
    serialized = json.dumps(payload)
    assert "super-secret" not in serialized
    assert "[REDACTED]" in serialized


def test_recursive_secret_redaction_covers_nested_header_variants() -> None:
    value = {
        "metadata": {
            "X-API-Key": "hidden",
            "nested": [{"signer_headers": {"Authorization": "Bearer hidden"}}],
        },
        "safe": "visible",
    }
    redacted = redact(value)
    serialized = json.dumps(redacted)
    assert "hidden" not in serialized
    assert redacted["safe"] == "visible"
