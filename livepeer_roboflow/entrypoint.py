"""Credential-safe public CLI bootstrap."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Optional, Sequence


ENV_FILE_ENV = "LIVEPEER_ENV_FILE"


class DotenvLoadError(ValueError):
    """Raised when an explicit dotenv path cannot be loaded."""


def load_project_dotenv(env_file: str | Path | None = None) -> Path | None:
    """Load explicit or nearest project ``.env`` without replacing explicit values."""

    from dotenv import find_dotenv, load_dotenv

    explicit = str(env_file or "").strip() or None
    env_value = str(os.environ.get(ENV_FILE_ENV, "")).strip() or None
    if explicit:
        discovered = str(Path(explicit).expanduser())
    elif env_value:
        discovered = str(Path(env_value).expanduser())
    else:
        discovered = find_dotenv(usecwd=True)
    if not discovered:
        return None
    path = Path(discovered)
    if (explicit or env_value) and not path.is_file():
        raise DotenvLoadError(f"env file not found: {path}")
    load_dotenv(dotenv_path=path, override=False, verbose=False)
    return path


def _extract_env_file_option(argv: Sequence[str]) -> tuple[str | None, list[str]]:
    env_file: str | None = None
    cleaned: list[str] = []
    iterator = iter(argv)
    for arg in iterator:
        if arg == "--env-file":
            try:
                env_file = next(iterator)
            except StopIteration as exc:
                raise DotenvLoadError("--env-file requires a path") from exc
        elif arg.startswith("--env-file="):
            env_file = arg.split("=", 1)[1]
        else:
            cleaned.append(arg)
    return env_file, cleaned


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Load local configuration before importing provider-aware CLI modules."""

    import sys

    actual_argv = list(sys.argv[1:] if argv is None else argv)
    try:
        env_file, actual_argv = _extract_env_file_option(actual_argv)
        load_project_dotenv(env_file)
    except DotenvLoadError as exc:
        sys.stderr.write(f"livepeer-roboflow: {exc}\n")
        return 1
    from .cli import main as cli_main

    return cli_main(actual_argv)


__all__ = ["DotenvLoadError", "load_project_dotenv", "main"]
