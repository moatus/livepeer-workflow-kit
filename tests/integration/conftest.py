from __future__ import annotations

import pytest

from tests.support.loopback import install_loopback_egress_guard


@pytest.fixture(autouse=True)
def _integration_loopback_egress_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    install_loopback_egress_guard(monkeypatch)
