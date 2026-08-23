from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.support.loopback import install_loopback_egress_guard


_TIER_MARKERS = frozenset({"unit", "contract", "integration"})


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        tier = _tier_for_node(config, item)
        if tier is not None:
            item.add_marker(tier)


@pytest.fixture(autouse=True)
def _integration_loopback_egress_guard(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    if _tier_for_node(request.config, request.node) == "integration":
        install_loopback_egress_guard(monkeypatch)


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
