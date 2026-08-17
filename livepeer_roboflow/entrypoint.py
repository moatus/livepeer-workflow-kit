"""Credential-safe public CLI bootstrap."""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Sequence


def load_project_dotenv() -> Path | None:
    """Load the nearest project ``.env`` without replacing explicit values."""

    from dotenv import find_dotenv, load_dotenv

    discovered = find_dotenv(usecwd=True)
    if not discovered:
        return None
    path = Path(discovered)
    load_dotenv(dotenv_path=path, override=False, verbose=False)
    return path


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Load local configuration before importing provider-aware CLI modules."""

    load_project_dotenv()
    from .cli import main as cli_main

    return cli_main(argv)


__all__ = ["load_project_dotenv", "main"]
