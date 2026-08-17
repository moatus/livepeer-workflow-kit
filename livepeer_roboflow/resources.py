"""Locate bundled non-code assets in source, editable, and wheel installs.

Assets are deliberately addressed relative to the product root rather than
the process working directory.  An editable checkout keeps them at the
repository root, a ``pip --target`` installation places them next to the
package under ``share/``, and a normal wheel install places them under the
environment's data prefix.
"""

from __future__ import annotations

import sysconfig
import site
from pathlib import Path
from typing import Iterable

_SOURCE_ROOT = Path(__file__).resolve().parent.parent
_TARGET_DATA_ROOT = _SOURCE_ROOT / "share" / "livepeer-agent-media"
_INSTALLED_DATA_ROOT = (
    Path(sysconfig.get_path("data")) / "share" / "livepeer-agent-media"
)
_USER_DATA_ROOT = Path(site.getuserbase()) / "share" / "livepeer-agent-media"


def _relative_asset_path(relative: str) -> Path:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"asset path must be relative and remain within the bundle: {relative!r}")
    return path


def asset_candidates(relative: str) -> tuple[Path, ...]:
    """Return deterministic source/editable/wheel candidates for an asset."""

    path = _relative_asset_path(relative)
    candidates: Iterable[Path] = (
        _SOURCE_ROOT / path,
        _TARGET_DATA_ROOT / path,
        _USER_DATA_ROOT / path,
        _INSTALLED_DATA_ROOT / path,
    )
    # The editable and ``--target`` candidates can resolve to the same path.
    return tuple(dict.fromkeys(candidates))


def asset_path(relative: str, *, required: bool = False) -> Path:
    """Return the best available path for a bundled product asset.

    The returned fallback is deterministic even when the asset is absent,
    preserving the former behavior used by optional pack discovery.  Callers
    that require a shipped resource should pass ``required=True`` for an
    actionable ``FileNotFoundError``.
    """

    candidates = asset_candidates(relative)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    if required:
        searched = ", ".join(str(candidate) for candidate in candidates)
        raise FileNotFoundError(f"bundled asset {relative!r} was not found; searched: {searched}")
    return candidates[-1]


__all__ = ["asset_candidates", "asset_path"]
