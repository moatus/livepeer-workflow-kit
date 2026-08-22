"""OpenCode run headless adapter."""

from __future__ import annotations

import json
from typing import Any, Mapping

from .base import HarnessAdapter, RunInput, RunResult, json_lines


class OpenCodeAdapter(HarnessAdapter):
    name = "opencode"

    def run(self, run_input: RunInput) -> RunResult:
        self._validate(run_input)
        permission = {
            "read": "allow",
            "edit": "deny",
            "bash": "deny",
            "external_directory": "deny",
        }
        if run_input.permission_profile == "workspace-write":
            permission.update({"edit": "allow"})
        cmd = [
            "opencode",
            "run",
            "--dir",
            run_input.cwd,
            "--format",
            "json",
            "--pure",
            "--",
            run_input.prompt,
        ]
        stdout, stderr, code, timed_out = self._run_process(
            cmd,
            cwd=run_input.cwd,
            timeout_sec=run_input.timeout_sec,
            env={
                "OPENCODE_DISABLE_CLAUDE_CODE": "1",
                "OPENCODE_DISABLE_DEFAULT_PLUGINS": "1",
                "OPENCODE_PERMISSION": json.dumps(permission, sort_keys=True),
            },
        )
        if timed_out:
            return RunResult("", "timeout", code, stdout, raw_stderr=stderr)
        text = ""
        session_id = None
        usage = None
        failed = code != 0
        for event in json_lines(stdout):
            if event.get("sessionID"):
                session_id = str(event.get("sessionID"))
            if event.get("type") == "error":
                failed = True
            if event.get("type") == "step_finish":
                part = event.get("part")
                usage = part if isinstance(part, Mapping) else usage
            if event.get("type") == "text":
                part = event.get("part")
                if isinstance(part, Mapping) and part.get("type") == "text":
                    text = str(part.get("text") or "")
        return RunResult(
            text=text,
            structured=None,
            session_id=session_id,
            usage=usage,
            exit_status="error" if failed else "success",
            exit_code=code,
            raw_stdout=stdout,
            raw_stderr=stderr,
        )
