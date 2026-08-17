from __future__ import annotations

from pathlib import Path

import pytest

from livepeer_roboflow.session_runtime.recipes import (
    RecipeRegistryError,
    RuntimeRecipeContext,
    RuntimeRecipeRegistry,
)


def _context() -> RuntimeRecipeContext:
    return RuntimeRecipeContext(
        pack={"pack_id": "example"},
        session=object(),
        session_dir=Path("/tmp/session"),
        workflow_definition={"version": "1.0"},
        runtime_parameters={},
        capability_bindings={},
        resolved_source=None,
        run_workflow=lambda video_reference=None: {
            "workflow": "ok",
            "video_reference": video_reference,
        },
        enforce_budget=lambda: None,
        record_usage=lambda usage: None,
        remaining_artifact_bytes=lambda: 1024,
    )


def test_recipe_registry_executes_exact_name_and_version() -> None:
    registry = RuntimeRecipeRegistry()
    registry.register(
        "auto-clipper",
        "v1",
        lambda context, settings: {
            "workflow": context.run_workflow(None),
            "max_clips": settings["max_clips"],
        },
    )

    result = registry.execute(
        {
            "name": "auto-clipper",
            "version": "v1",
            "settings": {"max_clips": 2},
        },
        _context(),
    )

    assert result == {
        "workflow": {"workflow": "ok", "video_reference": None},
        "max_clips": 2,
    }
    assert registry.inventory() == [{"name": "auto-clipper", "version": "v1"}]


def test_recipe_registry_has_no_version_or_name_fallback() -> None:
    registry = RuntimeRecipeRegistry()
    registry.register("auto-clipper", "v1", lambda context, settings: {})

    with pytest.raises(RecipeRegistryError, match="unknown runtime recipe"):
        registry.resolve({"name": "auto-clipper", "version": "v2"})
    with pytest.raises(RecipeRegistryError, match="unknown runtime recipe"):
        registry.resolve({"name": "another-recipe", "version": "v1"})


def test_recipe_registry_rejects_duplicate_registration() -> None:
    registry = RuntimeRecipeRegistry()
    registry.register("auto-clipper", "v1", lambda context, settings: {})
    with pytest.raises(RecipeRegistryError, match="already registered"):
        registry.register("auto-clipper", "v1", lambda context, settings: {})
