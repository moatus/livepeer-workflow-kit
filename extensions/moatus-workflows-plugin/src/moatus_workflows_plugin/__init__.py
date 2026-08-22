"""External Roboflow plugin for reviewed Moatus runner protocols.

The package deliberately stays separate from ``roboflow_livepeer_blocks`` so
the Workflow Kit extension path is exercised exactly as another installed
``WORKFLOWS_PLUGINS`` distribution would exercise it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .blocks import (
    MoatusAudioDiarizedTranscribeV1,
    MoatusAudioDiarizedTranscriptionStreamV1,
)
from .bundles import capability_bundles


REGISTERED_INITIALIZERS = {"livepeer_runtime": lambda: None}


def load_blocks() -> list[type[Any]]:
    """Return the blocks consumed by stock Roboflow plugin discovery."""

    return [
        MoatusAudioDiarizedTranscribeV1,
        MoatusAudioDiarizedTranscriptionStreamV1,
    ]


def load_capability_bundles(*, websocket_connector: Any = None) -> tuple[Any, ...]:
    """Return runtime declarations without constructing a provider.

    ``websocket_connector`` is an offline-test seam. Normal hosts call this
    hook without arguments and the streaming driver lazily uses
    ``websockets.connect``.
    """

    return capability_bundles(websocket_connector=websocket_connector)


def capability_manifest_root() -> Path:
    """Return this installed extension's reviewed interface-profile directory."""

    return Path(__file__).with_name("manifests")


def load_livepeer_capabilities() -> Any:
    """Declare runtime bundles and manifests through the installed-plugin hook."""

    from livepeer_roboflow.extensions import LivepeerCapabilities

    return LivepeerCapabilities(
        bundles=load_capability_bundles(),
        manifest_roots=(capability_manifest_root(),),
    )


__all__ = [
    "REGISTERED_INITIALIZERS",
    "capability_manifest_root",
    "load_blocks",
    "load_capability_bundles",
    "load_livepeer_capabilities",
]
