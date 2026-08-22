"""External Roboflow plugin for unified agent workflow steps."""

from __future__ import annotations

from typing import Any

from .blocks import AgentStepV1


REGISTERED_INITIALIZERS: dict[str, Any] = {}


def load_blocks() -> list[type[Any]]:
    return [AgentStepV1]


__all__ = ["REGISTERED_INITIALIZERS", "load_blocks"]
