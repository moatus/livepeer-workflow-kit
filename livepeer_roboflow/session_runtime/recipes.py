"""Typed registry for whole-media session runtime recipes.

Recipes surround a portable Roboflow workflow with runtime-owned stages such as
finite-source materialization, paid capability calls, and local artifact
assembly. They are selected from pack metadata; the CLI and SessionRuntime do
not branch on pack ids.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Protocol, Tuple, runtime_checkable


class RecipeRegistryError(ValueError):
    """Raised for missing, duplicate, or unknown runtime recipe registrations."""


@dataclass
class RuntimeRecipeContext:
    """Runtime-owned services exposed to a registered recipe."""

    pack: Any
    session: Any
    session_dir: Path
    workflow_definition: Mapping[str, Any]
    runtime_parameters: Dict[str, Any]
    capability_bindings: Mapping[str, Any]
    resolved_source: Any
    run_workflow: Callable[[str | None], Any]
    enforce_budget: Callable[[], None]
    record_usage: Callable[[Mapping[str, Any]], None]
    remaining_artifact_bytes: Callable[[], int | None]


@runtime_checkable
class RuntimeRecipe(Protocol):
    """Callable whole-media recipe contract."""

    def __call__(
        self,
        context: RuntimeRecipeContext,
        settings: Mapping[str, Any],
    ) -> Any:
        ...


class RuntimeRecipeRegistry:
    """Explicit name/version registry with no implicit fallback."""

    def __init__(self) -> None:
        self._recipes: Dict[Tuple[str, str], RuntimeRecipe] = {}

    @staticmethod
    def _key(name: str, version: str) -> Tuple[str, str]:
        normalized_name = str(name or "").strip()
        normalized_version = str(version or "").strip()
        if not normalized_name or not normalized_version:
            raise RecipeRegistryError("runtime recipe name and version are required")
        return normalized_name, normalized_version

    def register(
        self,
        name: str,
        version: str,
        recipe: RuntimeRecipe,
        *,
        replace: bool = False,
    ) -> None:
        if not callable(recipe):
            raise RecipeRegistryError("runtime recipe must be callable")
        key = self._key(name, version)
        if key in self._recipes and not replace:
            raise RecipeRegistryError(
                f"runtime recipe {key[0]!r} version {key[1]!r} is already registered"
            )
        self._recipes[key] = recipe

    def resolve(self, declaration: Any) -> tuple[RuntimeRecipe, Mapping[str, Any]]:
        if declaration is None:
            raise RecipeRegistryError("pack does not declare a runtime recipe")
        if isinstance(declaration, Mapping):
            name = declaration.get("name")
            version = declaration.get("version", "v1")
            settings = declaration.get("settings") or {}
        else:
            name = getattr(declaration, "name", None)
            version = getattr(declaration, "version", "v1")
            settings = getattr(declaration, "settings", None) or {}
        if not isinstance(settings, Mapping):
            raise RecipeRegistryError("runtime recipe settings must be a mapping")
        key = self._key(str(name or ""), str(version or ""))
        try:
            return self._recipes[key], dict(settings)
        except KeyError as exc:
            available = ", ".join(
                f"{registered_name}@{registered_version}"
                for registered_name, registered_version in sorted(self._recipes)
            )
            suffix = f"; available: {available}" if available else "; no recipes registered"
            raise RecipeRegistryError(
                f"unknown runtime recipe {key[0]!r} version {key[1]!r}{suffix}"
            ) from exc

    def execute(self, declaration: Any, context: RuntimeRecipeContext) -> Any:
        recipe, settings = self.resolve(declaration)
        return recipe(context, settings)

    def inventory(self) -> list[dict[str, str]]:
        return [
            {"name": name, "version": version}
            for name, version in sorted(self._recipes)
        ]


__all__ = [
    "RecipeRegistryError",
    "RuntimeRecipe",
    "RuntimeRecipeContext",
    "RuntimeRecipeRegistry",
]
