"""Shared headless harness adapter contract."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal, Mapping


PermissionProfile = Literal["deny-unlisted", "workspace-write"]
ExitStatus = Literal["success", "max_turns", "budget", "timeout", "error"]
_FORBIDDEN_PROFILES = {
    "bypass",
    "bypasspermissions",
    "danger-full-access",
    "dangerously-skip-permissions",
    "skip-permissions",
    "yolo",
}


@dataclass(frozen=True)
class RunInput:
    prompt: str
    cwd: str
    timeout_sec: float
    permission_profile: PermissionProfile
    max_turns: int | None = None
    budget_usd: float | None = None
    output_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class RunResult:
    text: str
    exit_status: ExitStatus
    exit_code: int
    raw_stdout: str
    structured: Any = None
    session_id: str | None = None
    cost_usd: float | None = None
    usage: Mapping[str, Any] | None = None
    raw_stderr: str = ""


class HarnessAdapter:
    name: str

    def run(self, run_input: RunInput) -> RunResult:
        raise NotImplementedError

    def _validate(self, run_input: RunInput) -> None:
        if not str(run_input.prompt or "").strip():
            raise ValueError("harness prompt is required")
        if run_input.timeout_sec <= 0:
            raise ValueError("delegated agent_step requires LIVEPEER_AGENT_STEP_TIMEOUT_SEC")
        profile = str(run_input.permission_profile or "deny-unlisted")
        if profile.casefold() in _FORBIDDEN_PROFILES:
            raise ValueError(f"permission profile {profile!r} is refused")
        if profile not in {"deny-unlisted", "workspace-write"}:
            raise ValueError(f"unsupported permission profile {profile!r}")

    def _run_process(
        self,
        cmd: list[str],
        *,
        cwd: str,
        timeout_sec: float,
        env: Mapping[str, str] | None = None,
    ) -> tuple[str, str, int, bool]:
        merged_env = dict(os.environ)
        if env:
            merged_env.update({str(key): str(value) for key, value in env.items()})
        process = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=merged_env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout_sec)
            return stdout, stderr, int(process.returncode or 0), False
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                stdout, stderr = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                stdout, stderr = process.communicate()
            return stdout, stderr, int(process.returncode or 143), True


def json_lines(stdout: str) -> list[Mapping[str, Any]]:
    events: list[Mapping[str, Any]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, Mapping):
            events.append(item)
    return events


def temp_json_file(value: Mapping[str, Any]) -> tempfile.NamedTemporaryFile[str]:
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        suffix=".json",
        delete=False,
    )
    json.dump(dict(value), handle, sort_keys=True)
    handle.flush()
    return handle


def ensure_cwd(path: str) -> str:
    target = Path(path).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    return str(target)
