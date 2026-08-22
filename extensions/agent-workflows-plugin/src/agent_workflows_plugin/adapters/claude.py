"""Claude Code headless adapter."""

from __future__ import annotations

import json
from typing import Any, Mapping

from .base import HarnessAdapter, RunInput, RunResult


class ClaudeAdapter(HarnessAdapter):
    name = "claude"

    def run(self, run_input: RunInput) -> RunResult:
        self._validate(run_input)
        allowed = ["Read"]
        if run_input.permission_profile == "workspace-write":
            allowed = ["Read", "Edit", "Bash"]
        cmd = [
            "claude",
            "-p",
            "--bare",
            "--output-format",
            "json",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            *allowed,
            "--no-session-persistence",
        ]
        if run_input.max_turns is not None:
            cmd.extend(["--max-turns", str(run_input.max_turns)])
        if run_input.budget_usd is not None:
            cmd.extend(["--max-budget-usd", str(run_input.budget_usd)])
        if run_input.output_schema is not None:
            cmd.extend(["--json-schema", json.dumps(dict(run_input.output_schema))])
        cmd.extend(["--", run_input.prompt])
        stdout, stderr, code, timed_out = self._run_process(
            cmd,
            cwd=run_input.cwd,
            timeout_sec=run_input.timeout_sec,
        )
        if timed_out:
            return RunResult("", "timeout", code, stdout, raw_stderr=stderr)
        try:
            payload: Mapping[str, Any] = json.loads(stdout)
        except json.JSONDecodeError:
            return RunResult("", "error", code, stdout, raw_stderr=stderr)
        subtype = str(payload.get("subtype") or "")
        status = {
            "success": "success",
            "error_max_turns": "max_turns",
            "error_max_budget_usd": "budget",
        }.get(subtype, "error")
        structured = payload.get("structured_output")
        if run_input.output_schema is not None and status == "success" and structured is None:
            status = "error"
        usage = payload.get("usage") or payload.get("modelUsage") or payload.get("model_usage")
        cost = payload.get("total_cost_usd")
        return RunResult(
            text=str(payload.get("result") or ""),
            structured=structured,
            session_id=str(payload.get("session_id") or "") or None,
            cost_usd=float(cost) if isinstance(cost, (int, float)) else None,
            usage=usage if isinstance(usage, Mapping) else None,
            exit_status=status,  # type: ignore[arg-type]
            exit_code=code,
            raw_stdout=stdout,
            raw_stderr=stderr,
        )
