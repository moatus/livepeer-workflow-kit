"""Minimal Livepeer capability declarations for installed Roboflow plugins.

Roboflow's existing ``WORKFLOWS_PLUGINS`` setting remains the only plugin
registry. A trusted installed plugin may additionally expose the optional
``load_livepeer_capabilities`` hook to associate its blocks with Livepeer
runtime bundles and packaged interface-profile manifests.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import importlib
from importlib.resources.abc import Traversable
import os
from pathlib import Path
from types import ModuleType
from typing import Mapping, TypeAlias

from .agent_step import AgentInputRequired, response_or_suspend
from .capabilities.bundles import (
    BUILTIN_CAPABILITY_BUNDLES,
    CapabilityBundle,
    merge_capability_bundles,
    validate_bundle_profile_declarations,
)


CapabilityManifestRoot: TypeAlias = str | Path | Traversable


@dataclass(frozen=True)
class LivepeerCapabilities:
    """Additive Livepeer declarations owned by one installed plugin."""

    bundles: tuple[CapabilityBundle, ...] = ()
    manifest_roots: tuple[CapabilityManifestRoot, ...] = ()


def load_installed_livepeer_capabilities(
    *,
    environ: Mapping[str, str] | None = None,
) -> LivepeerCapabilities:
    """Load optional declarations from the configured Roboflow plugins.

    Plugin names are read only from ``WORKFLOWS_PLUGINS``. Their declared
    order is retained, duplicates are ignored, and each module hook is called
    at most once per process.
    """

    env = os.environ if environ is None else environ
    plugin_names = _configured_plugin_names(env.get("WORKFLOWS_PLUGINS", ""))
    declarations = tuple(
        _load_plugin_capabilities(plugin_name) for plugin_name in plugin_names
    )
    bundles = tuple(
        bundle for declaration in declarations for bundle in declaration.bundles
    )
    roots = tuple(
        root for declaration in declarations for root in declaration.manifest_roots
    )
    # Use the package's canonical merge and validation path. The effective
    # built-in/extension result is intentionally discarded here; callers that
    # need it use capability_bundles().
    merge_capability_bundles((*BUILTIN_CAPABILITY_BUNDLES, *bundles))
    return LivepeerCapabilities(bundles=bundles, manifest_roots=roots)


def merge_workflows_plugins_environ(
    environ: Mapping[str, str] | None,
) -> dict[str, str]:
    """Keep installed Workflow plugins when runtime configuration is explicit."""

    if environ is None:
        return dict(os.environ)
    result = dict(environ)
    plugin_names = _configured_plugin_names(
        ",".join(
            (
                os.environ.get("WORKFLOWS_PLUGINS", ""),
                result.get("WORKFLOWS_PLUGINS", ""),
            )
        )
    )
    if plugin_names:
        result["WORKFLOWS_PLUGINS"] = ",".join(plugin_names)
    return result


def _configured_plugin_names(value: str) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for item in str(value or "").split(","):
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        result.append(name)
    return tuple(result)


@lru_cache(maxsize=None)
def _load_plugin_module(plugin_name: str) -> ModuleType:
    return importlib.import_module(plugin_name)


@lru_cache(maxsize=None)
def _load_plugin_capabilities(plugin_name: str) -> LivepeerCapabilities:
    module = _load_plugin_module(plugin_name)
    hook = getattr(module, "load_livepeer_capabilities", None)
    if hook is None:
        return LivepeerCapabilities()
    if not callable(hook):
        raise TypeError(
            f"Roboflow plugin {plugin_name!r} load_livepeer_capabilities must be callable"
        )
    declaration = hook()
    if not isinstance(declaration, LivepeerCapabilities):
        raise TypeError(
            f"Roboflow plugin {plugin_name!r} load_livepeer_capabilities must return "
            "LivepeerCapabilities"
        )
    bundles = tuple(declaration.bundles)
    if not all(isinstance(bundle, CapabilityBundle) for bundle in bundles):
        raise TypeError(
            f"Roboflow plugin {plugin_name!r} declared a non-CapabilityBundle value"
        )
    roots = tuple(declaration.manifest_roots)
    for root in roots:
        if isinstance(root, str) and not root.strip():
            raise ValueError(
                f"Roboflow plugin {plugin_name!r} declared an empty manifest root"
            )
        if not isinstance(root, (str, Path)) and not (
            callable(getattr(root, "is_dir", None))
            and callable(getattr(root, "iterdir", None))
        ):
            raise TypeError(
                f"Roboflow plugin {plugin_name!r} declared an invalid manifest root"
            )
        manifest_root = Path(root) if isinstance(root, str) else root
        if not manifest_root.is_dir():
            raise ValueError(
                f"Roboflow plugin {plugin_name!r} manifest root is not a directory"
            )
    for root in roots:
        try:
            validate_bundle_profile_declarations(root, bundles=bundles)
        except ValueError as exc:
            raise ValueError(f"Roboflow plugin {plugin_name!r} {exc}") from exc
    return LivepeerCapabilities(bundles=bundles, manifest_roots=roots)


__all__ = [
    "AgentInputRequired",
    "CapabilityManifestRoot",
    "LivepeerCapabilities",
    "load_installed_livepeer_capabilities",
    "merge_workflows_plugins_environ",
    "response_or_suspend",
]
