"""Tests for the ``livepeer-roboflow`` CLI entry point (``livepeer_roboflow.cli.main``).

These cover the *offline* subcommands (BUILD_PLAN §11 / "test_cli.py"):

* ``version``  — prints platform + session-runtime versions; exit 0.
* ``list --json`` — lists packs + templates; exit 0; JSON shape asserted.
* ``validate meeting-memory --json`` — static checks; exit 0 even when the ``inference``
  plugin import is unavailable (the plugin checks degrade to ``skipped``, never crash).
* ``doctor meeting-memory --json`` — runtime diagnostics over declared workflow
  capability contracts without live runners/source.

stdout is captured with ``capsys`` and parsed back as JSON to assert the contract shape.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from livepeer_roboflow import SESSION_RUNTIME_VERSION, __version__, cli

# Repo root holds workflow-packs/; the CLI resolves these by relative default,
# so the suite runs from the repo root regardless of pytest's invocation cwd.
REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _chdir_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _last_json(capsys: pytest.CaptureFixture[str]) -> Dict[str, Any]:
    """Read captured stdout and parse it as a single JSON object.

    The CLI writes one indented JSON document per invocation when ``--json`` is passed.
    """

    out = capsys.readouterr().out.strip()
    assert out, "expected JSON on stdout"
    return json.loads(out)


# --------------------------------------------------------------------------------------
# version
# --------------------------------------------------------------------------------------


def test_version_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["version", "--json"])
    assert rc == 0

    payload = _last_json(capsys)
    assert payload["command"] == "version"
    assert payload["livepeer_roboflow"] == __version__
    assert payload["session_runtime"] == SESSION_RUNTIME_VERSION


def test_version_human(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["version"])
    assert rc == 0
    out = capsys.readouterr().out
    assert __version__ in out
    assert "livepeer_roboflow" in out


# --------------------------------------------------------------------------------------
# list
# --------------------------------------------------------------------------------------


def test_list_json(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["list", "--json"])
    assert rc == 0

    payload = _last_json(capsys)
    assert payload["command"] == "list"
    assert isinstance(payload["packs"], list)
    assert isinstance(payload["goldens"], list)
    assert isinstance(payload["templates"], list)
    # The hardened meeting-memory pack must be discoverable.
    assert "meeting-memory" in payload["packs"]
    assert "text-completion-single-block" in {
        entry["id"] for entry in payload["goldens"]
    }
    # Templates carry name/version/steps.
    for tpl in payload["templates"]:
        assert "name" in tpl
        assert "version" in tpl
        assert isinstance(tpl["steps"], list)


# --------------------------------------------------------------------------------------
# validate
# --------------------------------------------------------------------------------------


def test_validate_meeting_memory_json(capsys: pytest.CaptureFixture[str]) -> None:
    # validate must return a structured result and exit 0 even when the `inference`
    # plugin import is unavailable (plugin checks degrade to "skipped", never crash).
    rc = cli.main(["validate", "meeting-memory", "--json"])

    payload = _last_json(capsys)
    assert payload["command"] == "validate"
    assert payload["pack"] == "meeting-memory"
    assert "ok" in payload
    assert isinstance(payload["checks"], list) and payload["checks"]

    by_name = {c["check"]: c for c in payload["checks"]}
    # pack.yaml validated and workflow.json parsed (these never depend on `inference`).
    assert by_name["pack_manifest"]["ok"] is True
    assert by_name["workflow_json"]["ok"] is True

    # The plugin import / step-type checks must be present and must NOT be a hard failure:
    # they are either passing (ok True) or skipped (ok None) when `inference` is missing.
    plugin_check = by_name["plugin_blocks_import"]
    assert plugin_check["ok"] in (True, None)
    if plugin_check["ok"] is None:
        assert plugin_check.get("status") == "skipped"

    step_check = by_name["step_types_registered"]
    assert step_check["ok"] in (True, None)

    # Capability contracts are validated structurally, and ejection is deterministic
    # (these are network-free and import-free).
    assert by_name["capability_contracts"]["ok"] is True
    assert by_name["template_expansion_deterministic"]["ok"] is True

    # No check is a hard failure, so the aggregate is ok and the exit code is 0.
    assert all(c["ok"] is not False for c in payload["checks"])
    assert payload["ok"] is True
    assert rc == 0


# --------------------------------------------------------------------------------------
# doctor (declared capabilities + fake source; no live runners)
# --------------------------------------------------------------------------------------


def test_doctor_meeting_memory_json(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    sessions_root = tmp_path / "sessions"
    source = tmp_path / "fixture.mp4"
    source.write_bytes(b"fixture")

    rc = cli.main(
        [
            "doctor",
            "meeting-memory",
            "--source",
            str(source),
            "--sessions-root",
            str(sessions_root),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert payload["command"] == "doctor"
    assert payload["pack"] == "meeting-memory"
    assert payload["source"] == str(source)
    assert isinstance(payload["checks"], list) and payload["checks"]

    # Every check entry follows the spec doctor shape.
    for entry in payload["checks"]:
        for key in ("ok", "step", "capability", "runner_url", "message", "suggested_fix"):
            assert key in entry, f"missing {key!r} in doctor entry: {entry}"

    steps = {entry["step"] for entry in payload["checks"]}
    # Required capabilities are declared by the workflow pack and not probed
    # through a runner task catalog.
    assert "vision.screen_understanding" in steps
    vision = next(entry for entry in payload["checks"] if entry["step"] == "vision.screen_understanding")
    assert vision["ok"] is True
    assert vision["runner_url"] == ""
    assert "contract declared" in vision["message"]
    # Runtime/source/sink checks present.
    assert "source" in steps
    assert "artifacts" in steps
    assert "budget" in steps
    assert "secrets" in steps

    # With declared capability contracts, a reachable source, and a writable sink,
    # doctor passes.
    assert payload["ok"] is True
    assert rc == 0


def test_doctor_endpoint_resolves_dynamic_loc_routes_without_paid_work(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    class _Catalog:
        def find(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                capability=kwargs["capability"],
                offering=kwargs.get("offering") or "nemo-meeting-stream",
            )

    class _EndpointProvider:
        def discover(self) -> _Catalog:
            return _Catalog()

        def choose_image_understanding(
            self,
            *,
            capability: str | None = None,
            offering: str | None = None,
        ) -> Any:
            assert capability in (None, "")
            assert offering is None
            return SimpleNamespace(
                capability="vision:image-understanding",
                offering="vlm-test",
            )

        def require_route(self, offering: Any) -> Dict[str, Any]:
            return {
                "worker_url": f"https://worker.example/{offering.offering}",
                "quote_id": "not-emitted",
            }

    from roboflow_livepeer_blocks import providers

    monkeypatch.setattr(
        providers.LivepeerModulesProvider,
        "from_env",
        classmethod(lambda cls: _EndpointProvider()),
    )
    source = tmp_path / "fixture.mp4"
    source.write_bytes(b"fixture")

    rc = cli.main(
        [
            "doctor",
            "meeting-memory",
            "--source",
            str(source),
            "--sessions-root",
            str(tmp_path / "sessions"),
            "--provider",
            "endpoint",
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 0
    assert payload["ok"] is True
    assert payload["provider"] == "endpoint"
    required = {
        row["step"]: row
        for row in payload["checks"]
        if row["step"] in {"audio.transcribe.stream", "vision.screen_understanding"}
    }
    assert all(row["ok"] is True for row in required.values())
    assert all(row["runner_url"].startswith("https://worker.example/") for row in required.values())
    assert "quote_id" not in json.dumps(payload)
    assert all("paid execution was not started" in row["message"] for row in required.values())


def test_doctor_auto_clipper_resolves_batch_audio_vision_and_chat_routes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    observed: list[Dict[str, Any]] = []

    class _Catalog:
        def find(self, **kwargs: Any) -> Any:
            observed.append(dict(kwargs))
            return SimpleNamespace(
                capability=kwargs["capability"],
                offering={
                    "openai:audio-transcriptions": "whisper-large-v3",
                    "openai:vision": "florence-2-large",
                    "openai:chat-completions": "qwen-default",
                }[kwargs["capability"]],
            )

    class _EndpointProvider:
        def discover(self) -> _Catalog:
            return _Catalog()

        def choose_image_understanding(
            self,
            *,
            capability: str | None = None,
            offering: str | None = None,
        ) -> Any:
            assert capability in (None, "")
            assert offering is None
            observed.append(
                {
                    "capability": "vision:image-understanding",
                    "interaction_mode": "http-reqresp@v0",
                }
            )
            return SimpleNamespace(
                capability="vision:image-understanding",
                offering="vlm-test",
            )

        def require_route(self, offering: Any) -> Dict[str, Any]:
            return {"worker_url": f"https://worker.example/{offering.offering}"}

    from roboflow_livepeer_blocks import providers

    monkeypatch.setattr(
        providers.LivepeerModulesProvider,
        "from_env",
        classmethod(lambda cls: _EndpointProvider()),
    )
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "test-key")
    source = tmp_path / "fixture.mp4"
    source.write_bytes(b"fixture")

    rc = cli.main(
        [
            "doctor",
            "auto-clipper",
            "--source",
            str(source),
            "--sessions-root",
            str(tmp_path / "sessions"),
            "--provider",
            "endpoint",
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 0
    assert payload["ok"] is True
    assert {
        (row["capability"], row["interaction_mode"])
        for row in observed
    } == {
        ("vision:image-understanding", "http-reqresp@v0"),
    }


def test_pack_input_overrides_are_declared_typed_scalars() -> None:
    pack = cli.load_pack("auto-clipper")

    assert cli._parse_pack_input_overrides(pack, ['output_dir="/tmp/out"']) == {
        "output_dir": "/tmp/out",
    }

    with pytest.raises(ValueError, match="does not declare"):
        cli._parse_pack_input_overrides(pack, ["arbitrary_command=true"])
    with pytest.raises(ValueError, match="reserved"):
        cli._parse_pack_input_overrides(pack, ["source=/tmp/other.mp4"])
    with pytest.raises(ValueError, match="more than once"):
        cli._parse_pack_input_overrides(pack, ['output_dir="/a"', 'output_dir="/b"'])
    with pytest.raises(ValueError, match="declared type"):
        cli._parse_pack_input_overrides(pack, ["output_dir=1"])
    with pytest.raises(ValueError, match="non-null JSON scalar"):
        cli._parse_pack_input_overrides(pack, ["output_dir=[1]"])


def test_resolve_source_file_json_starts_and_stops_adapter(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    source = tmp_path / "fixture.mp4"
    source.write_bytes(b"fixture")

    rc = cli.main(
        [
            "resolve-source",
            str(source),
            "--session-dir",
            str(tmp_path / "resolution"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 0
    assert payload["command"] == "resolve-source"
    assert payload["ok"] is True
    assert payload["plan"]["adapter_id"] == "file"
    assert payload["plan"]["video_uri"] == str(source.resolve())
    assert payload["lifecycle"] == {
        "started": True,
        "stopped": True,
        "retained": False,
    }


def test_resolve_source_failure_is_actionable_json(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    missing = tmp_path / "missing.mp4"

    rc = cli.main(["resolve-source", str(missing), "--json"])

    payload = _last_json(capsys)
    assert rc == 1
    assert payload["ok"] is False
    assert payload["preflight"][0]["adapter_id"] == "file"
    assert payload["error"].startswith("SourceResolutionError:")
    assert payload["suggested_fix"]


def test_doctor_pack_does_not_depend_on_runner_broker(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    from livepeer_roboflow import devstream

    monkeypatch.setattr(devstream, "status_ok", lambda *a, **k: True)
    assert not hasattr(cli, "CapabilityBroker")
    source = tmp_path / "fixture.mp4"
    source.write_bytes(b"fixture")

    rc = cli.main(
        [
            "doctor",
            "meeting-memory",
            "--source",
            str(source),
            "--sessions-root",
            str(tmp_path / "sessions"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert payload["command"] == "doctor"
    assert payload["ok"] is True
    assert rc == 0
    by_step = {e["step"]: e for e in payload["checks"]}
    assert by_step["vision.screen_understanding"]["ok"] is True
    assert "contract declared" in by_step["vision.screen_understanding"]["message"]


@pytest.mark.skip(reason="Phase 7 removed session-runtime pack execution")
def test_run_meeting_memory_defaults_auto_vdo_signaling_server_from_env(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    calls: List[Dict[str, Any]] = []

    class _CapturingRuntime:
        def run(self, pack: Any, params: Dict[str, Any], **kwargs: Any) -> Any:
            calls.append({"pack": pack, "params": dict(params), "kwargs": kwargs})
            return SimpleNamespace(
                session_id="sess_cli",
                state="completed",
                status_path=str(tmp_path / "session" / "status.json"),
                events_path=str(tmp_path / "session" / "events.jsonl"),
                event_count=0,
                artifact_manifest_path=str(tmp_path / "session" / "artifact-manifest.json"),
                search_index_path=None,
                search_doc_count=0,
                error=None,
            )

    monkeypatch.setenv("VDO_SIGNALING_SERVER_URL", "wss://bridge.env.test:9443")
    monkeypatch.setattr(cli, "SessionRuntime", _CapturingRuntime)

    rc = cli.main(
        [
            "run",
            "meeting-memory",
            "--source",
            "auto",
            "--session-dir",
            str(tmp_path / "session"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 0
    assert payload["ok"] is True
    assert calls[0]["params"]["source"] == "auto"
    assert calls[0]["params"]["signaling_server"] == "wss://bridge.env.test:9443"


@pytest.mark.skip(reason="Phase 7 removed session-runtime pack execution")
def test_run_meeting_memory_preserves_explicit_signaling_server(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    calls: List[Dict[str, Any]] = []

    class _CapturingRuntime:
        def run(self, pack: Any, params: Dict[str, Any], **kwargs: Any) -> Any:
            calls.append({"pack": pack, "params": dict(params), "kwargs": kwargs})
            return SimpleNamespace(
                session_id="sess_cli",
                state="completed",
                status_path=str(tmp_path / "session" / "status.json"),
                events_path=str(tmp_path / "session" / "events.jsonl"),
                event_count=0,
                artifact_manifest_path=str(tmp_path / "session" / "artifact-manifest.json"),
                search_index_path=None,
                search_doc_count=0,
                error=None,
            )

    monkeypatch.setenv("VDO_SIGNALING_SERVER_URL", "wss://bridge.env.test:9443")
    monkeypatch.setattr(cli, "SessionRuntime", _CapturingRuntime)

    rc = cli.main(
        [
            "run",
            "meeting-memory",
            "--source",
            "auto",
            "--signaling-server",
            "wss://bridge.explicit.test:9443",
            "--session-dir",
            str(tmp_path / "session"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 0
    assert payload["ok"] is True
    assert calls[0]["params"]["signaling_server"] == "wss://bridge.explicit.test:9443"
