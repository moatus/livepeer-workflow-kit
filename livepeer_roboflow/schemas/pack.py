"""Workflow pack manifest (`pack.yaml`) contract.

Mirrors the spec "Pack Manifest" example exactly. The manifest is the contract agents can
inspect before running or modifying a pack.
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from .capability import CapabilityRef


class PackInput(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_: Optional[str] = Field(default=None, alias="schema")
    type: Optional[str] = None
    required: bool = False
    default: Any = None
    description: Optional[str] = None


class PackOutput(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_: Optional[str] = Field(default=None, alias="schema")


class PackBudget(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_cost_usd: Optional[float] = None
    max_gpu_seconds: Optional[float] = None
    max_artifact_mb: Optional[float] = None


class PackRuntimeRecipe(BaseModel):
    """Registered whole-media recipe selected by a workflow pack."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    version: str = Field(default="v1", min_length=1)
    settings: Dict[str, Any] = Field(default_factory=dict)


class PackRuntime(BaseModel):
    model_config = ConfigDict(extra="allow")

    bounded: bool = True
    default_duration_seconds: int = 60
    max_duration_seconds: int = 3600
    timebase: str = "media"
    heartbeat_seconds: float = 5.0
    retry_policy: str = "standard-streaming"
    idle_timeout_seconds: Optional[float] = None
    cancellation_grace_seconds: float = 5.0
    budget: PackBudget = Field(default_factory=PackBudget)
    recipe: Optional[PackRuntimeRecipe] = None


class PackArtifactRequirement(BaseModel):
    """A pack-declared workflow artifact and its missing-output policy."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    result_field: str
    produced_by_step_id: Optional[str] = None
    mime_type: Optional[str] = None
    on_missing: Literal["fail", "degrade"] = "fail"


class PackArtifacts(BaseModel):
    model_config = ConfigDict(extra="allow")

    retention_days: int = 30
    default_sink: str = "local"
    signed_urls: bool = False
    required: List[PackArtifactRequirement] = Field(default_factory=list)


class PackSearch(BaseModel):
    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    index_events: bool = True
    index_transcript: bool = True
    index_visual_context: bool = True


class PackCapabilities(BaseModel):
    model_config = ConfigDict(extra="allow")

    required: List[CapabilityRef] = Field(default_factory=list)
    optional: List[CapabilityRef] = Field(default_factory=list)


class PackCompatibility(BaseModel):
    model_config = ConfigDict(extra="allow")

    roboflow_blocks: Optional[str] = None
    livepeer_session_runtime: Optional[str] = None


class PackTests(BaseModel):
    model_config = ConfigDict(extra="allow")

    golden_fixtures: List[str] = Field(default_factory=list)
    acceptance: List[str] = Field(default_factory=list)


class PackManifest(BaseModel):
    """Top-level `pack.yaml` model."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    pack_id: str
    version: str = "0.1.0"
    workflow: str = "workflow.json"
    description: Optional[str] = None
    inputs: Dict[str, PackInput] = Field(default_factory=dict)
    outputs: Dict[str, PackOutput] = Field(default_factory=dict)
    capabilities: PackCapabilities = Field(default_factory=PackCapabilities)
    runtime: PackRuntime = Field(default_factory=PackRuntime)
    artifacts: PackArtifacts = Field(default_factory=PackArtifacts)
    search: PackSearch = Field(default_factory=PackSearch)
    compatibility: PackCompatibility = Field(default_factory=PackCompatibility)
    tests: PackTests = Field(default_factory=PackTests)


__all__ = [
    "PackInput",
    "PackOutput",
    "PackBudget",
    "PackRuntimeRecipe",
    "PackRuntime",
    "PackArtifactRequirement",
    "PackArtifacts",
    "PackSearch",
    "PackCapabilities",
    "PackCompatibility",
    "PackTests",
    "PackManifest",
]
