"""Harness adapter registry."""

from __future__ import annotations

from .base import HarnessAdapter, RunInput, RunResult
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .opencode import OpenCodeAdapter


ADAPTERS: dict[str, type[HarnessAdapter]] = {
    "claude": ClaudeAdapter,
    "codex": CodexAdapter,
    "opencode": OpenCodeAdapter,
}


def adapter_for(name: str) -> HarnessAdapter:
    try:
        adapter_type = ADAPTERS[str(name)]
    except KeyError as exc:
        raise ValueError(f"unsupported agent_step harness {name!r}") from exc
    return adapter_type()


__all__ = ["ADAPTERS", "HarnessAdapter", "RunInput", "RunResult", "adapter_for"]
