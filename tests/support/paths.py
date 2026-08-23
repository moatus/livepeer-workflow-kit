"""Path helpers for tests."""

from __future__ import annotations

from pathlib import Path


def repo_root(anchor: str | Path) -> Path:
    path = Path(anchor).resolve()
    candidates = (path if path.is_dir() else path.parent, *path.parents)
    for candidate in candidates:
        if (candidate / "pyproject.toml").is_file() and (candidate / "AGENTS.md").is_file():
            return candidate
    raise RuntimeError(f"could not locate repository root from {anchor!r}")
