"""Codex exec headless adapter."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Mapping

from .base import HarnessAdapter, RunInput, RunResult, json_lines, temp_json_file


class CodexAdapter(HarnessAdapter):
    name = "codex"

    def run(self, run_input: RunInput) -> RunResult:
        self._validate(run_input)
        sandbox = (
            "workspace-write"
            if run_input.permission_profile == "workspace-write"
            else "read-only"
        )
        with tempfile.TemporaryDirectory(prefix="agent-step-codex-") as tmp:
            last_message = Path(tmp) / "last-message.txt"
            cmd = [
                "codex",
                "exec",
                "--cd",
                run_input.cwd,
                "--skip-git-repo-check",
                "--ephemeral",
                "--ignore-user-config",
                "--sandbox",
                sandbox,
                "-c",
                "approval_policy=never",
                "--json",
                "-o",
                str(last_message),
            ]
            schema_file = None
            if run_input.output_schema is not None:
                schema_file = temp_json_file(run_input.output_schema)
                schema_file.close()
                cmd.extend(["--output-schema", schema_file.name])
            cmd.extend(["--", run_input.prompt])
            try:
                stdout, stderr, code, timed_out = self._run_process(
                    cmd,
                    cwd=run_input.cwd,
                    timeout_sec=run_input.timeout_sec,
                )
            finally:
                if schema_file is not None:
                    Path(schema_file.name).unlink(missing_ok=True)
        if timed_out:
            return RunResult("", "timeout", code, stdout, raw_stderr=stderr)
        events = json_lines(stdout)
        session_id = None
        usage = None
        text = ""
        failed = False
        for event in events:
            event_type = str(event.get("type") or "")
            if event_type == "thread.started":
                session_id = str(event.get("thread_id") or "") or None
            elif event_type == "turn.completed":
                item = event.get("usage")
                usage = item if isinstance(item, Mapping) else None
            elif event_type in {"turn.failed", "error"}:
                failed = True
            elif event_type == "item.completed":
                item = event.get("item")
                if isinstance(item, Mapping) and item.get("type") == "agent_message":
                    text = str(item.get("text") or "")
        structured: Any = None
        if run_input.output_schema is not None and text:
            try:
                structured = json.loads(text)
            except json.JSONDecodeError:
                failed = True
        return RunResult(
            text=text,
            structured=structured,
            session_id=session_id,
            usage=usage,
            exit_status="error" if failed or not usage else "success",
            exit_code=code,
            raw_stdout=stdout,
            raw_stderr=stderr,
        )
