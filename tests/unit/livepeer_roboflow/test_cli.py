"""Tests for the ``livepeer-roboflow`` CLI entry point (``livepeer_roboflow.cli.main``).

These cover the offline subcommands:

* ``version``  — prints the platform version; exit 0.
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

from livepeer_roboflow import __version__, cli
from livepeer_roboflow.ingest import SourceResolutionError
from tests.support.paths import repo_root

# Repo root holds workflow-packs/; the CLI resolves these by relative default,
# so the suite runs from the repo root regardless of pytest's invocation cwd.
REPO_ROOT = repo_root(__file__)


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
    assert "session_runtime" not in payload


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
        for key in ("ok", "step", "capability", "message", "suggested_fix"):
            assert key in entry, f"missing {key!r} in doctor entry: {entry}"
        assert "runner_url" not in entry

    steps = {entry["step"] for entry in payload["checks"]}
    # Required capabilities are declared by the workflow pack and not probed
    # through a runner task catalog.
    assert "vision.screen_understanding" in steps
    vision = next(entry for entry in payload["checks"] if entry["step"] == "vision.screen_understanding")
    assert vision["ok"] is True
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

    monkeypatch.setattr(
        cli,
        "create_endpoint_modules_provider",
        lambda: _EndpointProvider(),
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
    assert all("runner_url" not in row for row in required.values())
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

    monkeypatch.setattr(
        cli,
        "create_endpoint_modules_provider",
        lambda: _EndpointProvider(),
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
    assert payload["error_code"] is None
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


def test_resolve_source_preflight_projects_platform_error_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FakeRegistry:
        def preflight(self, uri: str) -> list[Dict[str, Any]]:
            assert uri == "https://www.youtube.com/watch?v=public-video"
            return [
                {
                    "ok": False,
                    "adapter_id": "platform-url",
                    "error": "platform resolver backend is unavailable",
                    "actions": [
                        "Install the platform extra: roboflow-livepeer-blocks[platform]"
                    ],
                    "error_code": "source_resolver_unavailable",
                    "suggested_fix": (
                        "Install the platform extra: roboflow-livepeer-blocks[platform]"
                    ),
                }
            ]

    monkeypatch.setattr(cli, "default_registry", lambda **_kwargs: FakeRegistry())

    rc = cli.main(
        [
            "resolve-source",
            "https://www.youtube.com/watch?v=public-video",
            "--preflight-only",
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "source_resolver_unavailable"
    assert payload["suggested_fix"] == (
        "Install the platform extra: roboflow-livepeer-blocks[platform]"
    )


def test_resolve_source_json_does_not_leak_uri_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = "https://alice:hunter2@media.test/live/index.m3u8?token=query-secret#frag-secret"
    calls: list[str] = []

    class FakeRegistry:
        def preflight(self, uri: str) -> list[Dict[str, Any]]:
            calls.append(uri)
            return [
                {
                    "ok": True,
                    "adapter_id": "hls",
                    "checks": [
                        {
                            "check": "manifest",
                            "ok": True,
                            "uri": "https://media.test/live/index.m3u8",
                        }
                    ],
                }
            ]

    monkeypatch.setattr(cli, "default_registry", lambda **_kwargs: FakeRegistry())

    rc = cli.main(["resolve-source", source, "--preflight-only", "--json"])

    payload = _last_json(capsys)
    encoded = json.dumps(payload, sort_keys=True)
    assert rc == 0
    assert calls == [source]
    assert payload["source"] == "https://media.test/live/index.m3u8"
    for forbidden in ("alice", "hunter2", "token=query-secret", "frag"):
        assert forbidden not in encoded


@pytest.mark.parametrize(
    ("source", "public", "adapter_id"),
    [
        (
            "https://alice:hunter2@media.test/live/index.m3u8?token=query-secret#frag-secret",
            "https://media.test/live/index.m3u8",
            "hls",
        ),
        (
            "https://bob:pa55@media.test/video.mp4?sig=hidden#video-frag",
            "https://media.test/video.mp4",
            "http",
        ),
    ],
)
def test_resolve_source_full_json_sanitizes_public_plan_uri_fields(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    source: str,
    public: str,
    adapter_id: str,
) -> None:
    probed: list[str] = []

    def fake_probe(uri: str, *_args: Any, **_kwargs: Any) -> bool:
        probed.append(uri)
        return True

    monkeypatch.setattr("livepeer_roboflow.ingest.adapters._http_probe", fake_probe)

    rc = cli.main(
        [
            "resolve-source",
            source,
            "--session-dir",
            str(tmp_path / "resolution"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    encoded = json.dumps(payload, sort_keys=True)
    assert rc == 0
    assert source in probed
    assert payload["source"] == public
    assert payload["plan"]["adapter_id"] == adapter_id
    assert payload["plan"]["source_uri"] == public
    assert payload["plan"]["video_uri"] == public
    assert payload["plan"]["audio_tap"]["uri"] == public
    for forbidden in (
        "alice",
        "hunter2",
        "bob",
        "pa55",
        "token=query-secret",
        "sig=hidden",
        "frag",
    ):
        assert forbidden not in encoded


def test_resolve_source_full_error_does_not_leak_uri_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    source = "unknown://alice:hunter2@media.test/input?token=query-secret#frag-secret"
    public = "unknown://media.test/input"
    calls: list[tuple[str, str]] = []

    class FakeRegistry:
        def preflight(self, uri: str) -> list[Dict[str, Any]]:
            calls.append(("preflight", uri))
            return []

        def resolve_source(self, uri: str, **_kwargs: Any) -> None:
            calls.append(("resolve", uri))
            raise SourceResolutionError(f"no source adapter matches {uri!r}")

    monkeypatch.setattr(cli, "default_registry", lambda **_kwargs: FakeRegistry())

    rc = cli.main(
        [
            "resolve-source",
            source,
            "--session-dir",
            str(tmp_path / "resolution"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    encoded = json.dumps(payload, sort_keys=True)
    assert rc == 1
    assert calls == [("preflight", source), ("resolve", source)]
    assert payload["source"] == public
    assert payload["error"] == (
        "SourceResolutionError: no source adapter matches "
        f"{public!r}"
    )
    for forbidden in ("alice", "hunter2", "token=query-secret", "frag"):
        assert forbidden not in encoded


def test_resolve_source_materialize_retains_finite_platform_artifact(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    artifact = tmp_path / "resolution" / "platform" / "finite.mp4"
    stopped = {"count": 0}

    class FakePlan:
        def as_dict(self) -> Dict[str, Any]:
            return {
                "adapter_id": "platform-url",
                "tier": 1,
                "source_uri": "https://www.youtube.com/watch",
                "video_uri": str(artifact),
                "audio_tap": {"uri": str(artifact), "transport": "demux"},
                "timebase": {},
                "listener": None,
                "metadata": {
                    "platform_resolution": {
                        "mode": "finite",
                        "requested_mode": "finite",
                        "selected": {"candidate_id": "candidate-1"},
                    }
                },
            }

    class FakeResolved:
        plan = FakePlan()

        def stop(self) -> None:
            stopped["count"] += 1

    class FakeRegistry:
        def preflight(self, _uri: str) -> list[Dict[str, Any]]:
            return [{"ok": True, "adapter_id": "platform-url"}]

        def resolve_source(self, _uri: str, **kwargs: Any) -> FakeResolved:
            policy = kwargs["source_policy"]
            assert policy.mode == "finite"
            assert policy.max_download_bytes == 12_345
            assert policy.max_duration_seconds == 67
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_bytes(b"finite")
            return FakeResolved()

    monkeypatch.setattr(cli, "default_registry", lambda **_kwargs: FakeRegistry())

    rc = cli.main(
        [
            "resolve-source",
            "https://www.youtube.com/watch?v=public-video",
            "--session-dir",
            str(tmp_path / "resolution"),
            "--materialize",
            "--max-download-bytes",
            "12345",
            "--max-duration-seconds",
            "67",
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 0
    assert payload["ok"] is True
    assert payload["plan"]["adapter_id"] == "platform-url"
    assert payload["plan"]["video_uri"] == str(artifact)
    assert payload["lifecycle"] == {
        "started": True,
        "stopped": False,
        "retained": True,
    }
    assert stopped["count"] == 0
    assert artifact.exists()


def test_resolve_source_materialize_limits_require_materialize(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(
        [
            "resolve-source",
            "https://www.youtube.com/watch?v=public-video",
            "--max-download-bytes",
            "12345",
            "--json",
        ]
    )

    payload = _last_json(capsys)
    assert rc == 2
    assert payload["command"] == "resolve-source"
    assert payload["ok"] is False
    assert "--max-download-bytes" in payload["error"]


def test_resolve_source_materialize_refuses_live_platform_without_leaking_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    class FakeRegistry:
        def preflight(self, _uri: str) -> list[Dict[str, Any]]:
            return [{"ok": True, "adapter_id": "platform-url"}]

        def resolve_source(self, _uri: str, **kwargs: Any) -> None:
            assert kwargs["source_policy"].mode == "finite"
            raise SourceResolutionError(
                "platform source is live; open it as a media session",
                code="source_open_failed",
            )

    monkeypatch.setattr(cli, "default_registry", lambda **_kwargs: FakeRegistry())

    rc = cli.main(
        [
            "resolve-source",
            "https://www.twitch.tv/channel?token=query-secret",
            "--session-dir",
            str(tmp_path / "resolution"),
            "--materialize",
            "--json",
        ]
    )

    payload = _last_json(capsys)
    encoded = json.dumps(payload, sort_keys=True)
    assert rc == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "source_open_failed"
    assert "live-media application" in payload["suggested_fix"]
    assert "query-secret" not in encoded
    assert "Authorization" not in encoded


def test_doctor_source_check_projects_stable_error_code(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    class FakeRegistry:
        def preflight(self, _uri: str) -> list[Dict[str, Any]]:
            return [
                {
                    "ok": False,
                    "adapter_id": "platform-url",
                    "error": "platform resolver backend is unavailable",
                    "actions": [
                        "Install the platform extra: roboflow-livepeer-blocks[platform]"
                    ],
                    "error_code": "source_resolver_unavailable",
                }
            ]

    monkeypatch.setattr(cli, "default_registry", lambda **_kwargs: FakeRegistry())

    rc = cli.main(
        [
            "doctor",
            "meeting-memory",
            "--source",
            "https://www.youtube.com/watch?v=public-video",
            "--sessions-root",
            str(tmp_path / "sessions"),
            "--json",
        ]
    )

    payload = _last_json(capsys)
    source = next(row for row in payload["checks"] if row["step"] == "source")
    assert rc == 1
    assert source["ok"] is False
    assert source["error_code"] == "source_resolver_unavailable"
    assert source["suggested_fix"] == (
        "Install the platform extra: roboflow-livepeer-blocks[platform]"
    )


def test_doctor_pack_does_not_depend_on_runner_broker(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    assert not hasattr(cli, "CapabilityBroker")
    assert not hasattr(cli, "status_ok")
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
