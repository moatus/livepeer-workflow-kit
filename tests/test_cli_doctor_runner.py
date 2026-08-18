"""``doctor auto-clipper --provider runner`` guidance (Decision 011).

Under the T1 ``runner`` provider the REAL self-hosted ``vision.screen_understanding``
binding is required and gates the diagnosis; the recorded transcription and
ranking capabilities are advisory (served by deterministic recorded providers on
the bounded run). So a missing recorded-task binding still passes, but a dead or
unreachable vision binding turns the diagnosis red.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities import CapabilityProbe
from livepeer_roboflow.packs import load_pack

pytestmark = pytest.mark.skip(reason="Phase 7 removed the public runner provider surface")

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _chdir_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(REPO_ROOT)


def _healthy_probe(task: str) -> CapabilityProbe:
    return CapabilityProbe(
        task=task,
        ok=True,
        reachable=True,
        model_loaded=True,
        status_code=200,
        detail=f"fake self-hosted runner for {task}",
        suggested_fix="",
        runner_url=f"http://fake-runner/{task}",
        capability=task,
    )


class _BaseBroker:
    def __init__(self, config: Dict[str, Any] | None = None) -> None:
        self.config = config or {}
        self.probed: List[str] = []

    def doctor_entry(self, task: str, probe: CapabilityProbe) -> Dict[str, Any]:
        return {
            "ok": probe.ok,
            "step": task,
            "capability": task,
            "runner_url": probe.runner_url,
            "message": probe.detail,
            "suggested_fix": probe.suggested_fix,
        }


class _RecordedTasksMissingBroker(_BaseBroker):
    """Vision reachable; transcribe/chat runner bindings absent (recorded)."""

    def probe(self, task: str, *, timeout: float = 5.0, client: Any = None) -> CapabilityProbe:
        self.probed.append(task)
        if task != "vision.screen_understanding":
            raise RuntimeError(f"no self-hosted runner configured for {task!r}")
        return _healthy_probe(task)


class _DeadVisionBroker(_BaseBroker):
    """Recorded tasks reachable; the real vision binding is unreachable."""

    def probe(self, task: str, *, timeout: float = 5.0, client: Any = None) -> CapabilityProbe:
        self.probed.append(task)
        if task == "vision.screen_understanding":
            raise RuntimeError("self-hosted vision runner is unreachable")
        return _healthy_probe(task)


def _run_doctor(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
    broker: type,
) -> tuple[int, Dict[str, Any]]:
    monkeypatch.setattr(cli, "CapabilityBroker", broker)
    source = tmp_path / "recording.mp4"
    source.write_bytes(b"finite recording")
    rc = cli.main(
        [
            "doctor",
            "auto-clipper",
            "--source",
            str(source),
            "--provider",
            "runner",
            "--sessions-root",
            str(tmp_path / "sessions"),
            "--json",
        ]
    )
    return rc, json.loads(capsys.readouterr().out.strip())


def _by_step(payload: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {
        entry["step"]: entry
        for entry in payload["checks"]
        if entry.get("provider") == "runner"
    }


def test_doctor_runner_missing_recorded_bindings_is_advisory_and_passes(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    rc, payload = _run_doctor(monkeypatch, capsys, tmp_path, _RecordedTasksMissingBroker)
    entries = _by_step(payload)

    # Recorded capabilities are advisory even when their binding is absent.
    assert entries["transcribe"]["advisory"] is True
    assert entries["chat"]["advisory"] is True
    # Real vision is required and reachable here.
    assert entries["vision.screen_understanding"]["advisory"] is False
    assert entries["vision.screen_understanding"]["ok"] is True
    for entry in entries.values():
        assert entry["paid"] is False
        assert entry["t2_eligible"] is False

    assert payload["ok"] is True
    assert rc == 0


def test_doctor_runner_dead_vision_binding_turns_red(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Any,
) -> None:
    rc, payload = _run_doctor(monkeypatch, capsys, tmp_path, _DeadVisionBroker)
    entries = _by_step(payload)

    vision = entries["vision.screen_understanding"]
    assert vision["advisory"] is False  # required, gates the diagnosis
    assert vision["ok"] is False
    # Recorded tasks stay advisory.
    assert entries["transcribe"]["advisory"] is True
    assert entries["chat"]["advisory"] is True

    # A dead required vision binding fails doctor.
    assert payload["ok"] is False
    assert rc == 1


def test_doctor_meeting_memory_requires_real_bounded_eof_audio_probe() -> None:
    class Broker(_BaseBroker):
        def __init__(self) -> None:
            super().__init__()
            self.probe_calls: list[tuple[str, str | None]] = []

        def probe(
            self,
            task: str,
            *,
            timeout: float = 5.0,
            client: Any = None,
            execution_mode: str | None = None,
        ) -> CapabilityProbe:
            del timeout, client
            self.probe_calls.append((task, execution_mode))
            return _healthy_probe(task)

    broker = Broker()
    pack = load_pack("meeting-memory", packs_root=REPO_ROOT / "workflow-packs")
    entries = cli._doctor_provider_checks(
        SimpleNamespace(provider="runner", timeout=5.0),
        pack,
        broker,  # type: ignore[arg-type]
    )
    by_task = {entry["step"]: entry for entry in entries}

    assert ("audio.transcribe.stream", "bounded_http_at_eof") in broker.probe_calls
    assert by_task["audio.transcribe.stream"]["advisory"] is False
    assert by_task["audio.transcribe.stream"]["paid"] is False
    assert by_task["audio.transcribe.stream"]["t2_eligible"] is False
