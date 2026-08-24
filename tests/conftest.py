from __future__ import annotations

import os
import warnings
from pathlib import Path
from typing import Any

import pytest


_TIER_MARKERS = frozenset({"unit", "contract", "integration"})
_XDIST_AUTO_WORKER_CAP = 16


class _XdistHookSpecs:
    @pytest.hookspec(firstresult=True)
    def pytest_xdist_auto_num_workers(self, config: pytest.Config) -> int:
        pass


def pytest_addhooks(pluginmanager: pytest.PytestPluginManager) -> None:
    if not pluginmanager.hasplugin("xdist"):
        pluginmanager.add_hookspecs(_XdistHookSpecs)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        tier = _tier_for_node(config, item)
        if tier is not None:
            item.add_marker(tier)


def _tier_for_node(config: pytest.Config, node: Any) -> str | None:
    path = Path(node.path)
    tests_root = Path(config.rootpath) / "tests"
    try:
        relative = path.relative_to(tests_root)
    except ValueError:
        return None
    if not relative.parts:
        return None
    tier = relative.parts[0]
    return tier if tier in _TIER_MARKERS else None


def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    del config
    configured = os.environ.get("PYTEST_XDIST_AUTO_NUM_WORKERS")
    if configured:
        try:
            return max(1, int(configured))
        except ValueError:
            warnings.warn(
                "PYTEST_XDIST_AUTO_NUM_WORKERS is not a number: "
                f"{configured!r}. Using repository default.",
                RuntimeWarning,
                stacklevel=2,
            )
    return min(_XDIST_AUTO_WORKER_CAP, _available_cpu_count())


def _available_cpu_count() -> int:
    if hasattr(os, "sched_getaffinity"):
        try:
            return max(1, len(os.sched_getaffinity(0)))
        except OSError:
            pass
    return max(1, os.cpu_count() or 1)
