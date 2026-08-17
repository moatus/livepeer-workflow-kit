"""Session Runtime Plane — lifecycle, timebase, budget, events, artifacts, search.

This package owns what Roboflow graphs are not designed to own: long-lived streaming
execution. :class:`SessionRuntime` supervises a workflow graph for one media session and
produces the runtime-owned persistence (``status.json``, ``events.jsonl``,
``artifact-manifest.json``, ``workflow-result.json``, ``search-index/``). See BUILD_PLAN §6
and the spec "Session Runtime Contract".

The default engine runner imports ``inference`` lazily, so importing this package does not
require the heavy Roboflow execution engine.
"""

from __future__ import annotations

from .artifacts import ArtifactStore
from .budget import BudgetExceededError, BudgetPolicy, BudgetTracker
from .events import EventLog
from .normalize import normalize_result
from .runtime import SessionResult, SessionRuntime
from .recipes import (
    RecipeRegistryError,
    RuntimeRecipe,
    RuntimeRecipeContext,
    RuntimeRecipeRegistry,
)
from .search import SearchIndexWriter
from .session import Session, SessionState
from .timebase import MediaTimebase, SharedAVTimebase

__all__ = [
    "SessionRuntime",
    "RecipeRegistryError",
    "RuntimeRecipe",
    "RuntimeRecipeContext",
    "RuntimeRecipeRegistry",
    "SessionResult",
    "Session",
    "SessionState",
    "MediaTimebase",
    "SharedAVTimebase",
    "BudgetPolicy",
    "BudgetExceededError",
    "BudgetTracker",
    "EventLog",
    "ArtifactStore",
    "SearchIndexWriter",
    "normalize_result",
]
