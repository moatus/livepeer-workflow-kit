"""Portable Storyboard recipe execution block.

Storyboard defines a reviewed, provider-neutral scene recipe. The Livepeer
workflow runs that exact recipe only after an explicit approval input. The
endpoint adapter uses Storyboard's public creative-job REST contract and never
confirms a cost gate or publishes an artifact on the caller's behalf.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from hashlib import sha256
from typing import Any, Callable, Dict, List, Literal, Mapping, Optional, Protocol, Type, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

try:
    from inference.core.workflows.execution_engine.entities.base import OutputDefinition
    from inference.core.workflows.execution_engine.entities.types import (
        BOOLEAN_KIND,
        DICTIONARY_KIND,
        INTEGER_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        Selector,
    )
    from inference.core.workflows.prototypes.block import (
        AirGappedAvailability,
        BlockResult,
        WorkflowBlock,
        WorkflowBlockManifest,
    )
except ModuleNotFoundError:  # pragma: no cover - lightweight authoring fallback
    from .block import (
        BOOLEAN_KIND,
        DICTIONARY_KIND,
        INTEGER_KIND,
        LIST_OF_VALUES_KIND,
        STRING_KIND,
        AirGappedAvailability,
        BlockResult,
        OutputDefinition,
        Selector,
        WorkflowBlock,
        WorkflowBlockManifest,
    )


STORYBOARD_BLOCK_TYPE = (
    "roboflow_livepeer_blocks/livepeer_storyboard_content_generation@v1"
)
STORYBOARD_RECIPE_SCHEMA_VERSION = "livepeer.storyboard.recipe.v1"
STORYBOARD_API_KEY_ENV = "STORYBOARD_API_KEY"
STORYBOARD_BASE_URL_ENV = "STORYBOARD_BASE_URL"
DEFAULT_STORYBOARD_BASE_URL = "https://storyboard.daydream.monster"

TERMINAL_STATUSES = frozenset({"done", "partial", "failed", "timed_out", "paused"})
KNOWN_STATUSES = TERMINAL_STATUSES | frozenset(
    {"pending", "running", "awaiting_confirmation"}
)


class StoryboardConfigurationError(RuntimeError):
    """Raised when approved execution lacks safe endpoint configuration."""


class StoryboardEndpointError(RuntimeError):
    """Raised when Storyboard violates or rejects its creative-job contract."""


class StoryboardRecipeScene(BaseModel):
    """One provider-neutral scene in a Storyboard-authored recipe."""

    model_config = ConfigDict(extra="forbid", strict=True)

    title: Optional[str] = Field(default=None, min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=800)

    @field_validator("title", "prompt")
    @classmethod
    def _nonblank_scene_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("scene text must not be blank")
        return value


class StoryboardRecipe(BaseModel):
    """Strict portable recipe accepted by the workflow block."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: Literal["livepeer.storyboard.recipe.v1"]
    recipe_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{2,127}$")
    source: Literal["storyboard"]
    title: str = Field(min_length=1, max_length=120)
    scenes: List[StoryboardRecipeScene] = Field(min_length=1, max_length=30)
    style: Optional[str] = Field(default=None, max_length=200)
    delivery_promise: Optional[
        Literal["motion_led", "source_led", "data_explainer", "hybrid"]
    ] = None
    storyboard_project_id: Optional[str] = Field(default=None, max_length=128)

    @field_validator("title", "style", "storyboard_project_id")
    @classmethod
    def _nonblank_recipe_text(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("recipe text must not be blank")
        return value

    def canonical(self) -> Dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)

    def endpoint_payload(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "title": self.title,
            "scenes": [
                scene.model_dump(mode="json", exclude_none=True)
                for scene in self.scenes
            ],
            # A reviewed recipe already defines every scene. Never ask the
            # endpoint to auto-plan or substitute a provider/model-specific
            # recipe.
            "auto_plan": False,
            "generation_mode": "scenes",
            # The approved recipe covers scene generation only. Do not add an
            # implicit paid critic call outside that reviewed work.
            "auto_critique": False,
        }
        if self.style is not None:
            payload["style"] = self.style
        if self.delivery_promise is not None:
            payload["delivery_promise"] = self.delivery_promise
        return payload


class StoryboardAdapter(Protocol):
    """Provider-neutral execution boundary used by the Roboflow block."""

    def execute(
        self,
        recipe: StoryboardRecipe,
        *,
        wait_for_completion: bool,
        timeout_seconds: int,
        poll_interval_seconds: int,
    ) -> Mapping[str, Any]:
        """Submit a recipe and optionally poll its bounded job lifecycle."""


RequestJSON = Callable[
    [str, str, Optional[Mapping[str, Any]]],
    Mapping[str, Any],
]


class StoryboardEndpointAdapter:
    """Adapter for Storyboard's asynchronous creative-job REST surface."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        request_json: Optional[RequestJSON] = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.base_url = _validate_base_url(base_url)
        self.api_key = str(api_key or "").strip()
        if not self.api_key:
            raise StoryboardConfigurationError(
                f"approved Storyboard execution requires {STORYBOARD_API_KEY_ENV}"
            )
        self._request_json = request_json or self._http_json
        self._sleep = sleep
        self._monotonic = monotonic

    @classmethod
    def from_env(cls) -> "StoryboardEndpointAdapter":
        return cls(
            base_url=(
                os.getenv(STORYBOARD_BASE_URL_ENV)
                or DEFAULT_STORYBOARD_BASE_URL
            ),
            api_key=os.getenv(STORYBOARD_API_KEY_ENV, ""),
        )

    def _http_json(
        self,
        method: str,
        path: str,
        payload: Optional[Mapping[str, Any]],
    ) -> Mapping[str, Any]:
        body = None
        if payload is not None:
            body = json.dumps(dict(payload), separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=body,
            method=method,
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30.0) as response:
                decoded = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            error_body = exc.read().decode("utf-8", errors="replace")
            raise StoryboardEndpointError(
                f"Storyboard {method} {path} returned HTTP {exc.code}: "
                f"{error_body[:500]}"
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise StoryboardEndpointError(
                f"Storyboard {method} {path} failed: {exc}"
            ) from exc
        if not isinstance(decoded, Mapping):
            raise StoryboardEndpointError(
                f"Storyboard {method} {path} returned a non-object JSON response"
            )
        return decoded

    def execute(
        self,
        recipe: StoryboardRecipe,
        *,
        wait_for_completion: bool,
        timeout_seconds: int,
        poll_interval_seconds: int,
    ) -> Mapping[str, Any]:
        submitted = dict(
            self._request_json(
                "POST",
                "/api/creative/submit",
                recipe.endpoint_payload(),
            )
        )
        job_id = str(submitted.get("job_id") or "").strip()
        status = _validate_job_status(submitted.get("status"))
        if not job_id:
            raise StoryboardEndpointError(
                "Storyboard creative submission did not return job_id"
            )
        submitted["job_id"] = job_id
        submitted["status"] = status
        if (
            not wait_for_completion
            or status in TERMINAL_STATUSES
            or status == "awaiting_confirmation"
        ):
            return submitted

        deadline = self._monotonic() + timeout_seconds
        current = submitted
        while self._monotonic() < deadline:
            self._sleep(poll_interval_seconds)
            encoded_job_id = urllib.parse.quote(job_id, safe="")
            current = dict(
                self._request_json(
                    "GET",
                    f"/api/creative/{encoded_job_id}",
                    None,
                )
            )
            current_job_id = str(current.get("job_id") or job_id).strip()
            if current_job_id != job_id:
                raise StoryboardEndpointError(
                    "Storyboard poll response changed the creative job id"
                )
            current["job_id"] = job_id
            current["status"] = _validate_job_status(current.get("status"))
            if (
                current["status"] in TERMINAL_STATUSES
                or current["status"] == "awaiting_confirmation"
            ):
                return current
        # Submission is durable and continues on Storyboard. Return the last
        # observed handle instead of raising and inviting a workflow retry
        # that could duplicate externally billed work.
        current["wait_timed_out"] = True
        return current


def _validate_base_url(value: str) -> str:
    normalized = str(value or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(normalized)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise StoryboardConfigurationError(
            "Storyboard base URL must be an absolute http(s) URL"
        )
    return normalized


def _validate_job_status(value: Any) -> str:
    status = str(value or "").strip()
    if status not in KNOWN_STATUSES:
        raise StoryboardEndpointError(
            f"Storyboard creative job returned unsupported status {status!r}"
        )
    return status


def _recipe_hash(recipe: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(recipe),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return sha256(canonical).hexdigest()


def _assets_from_job(job: Mapping[str, Any]) -> List[Dict[str, Any]]:
    scenes = job.get("scenes")
    if not isinstance(scenes, list):
        return []
    assets: List[Dict[str, Any]] = []
    for scene in scenes:
        if not isinstance(scene, Mapping):
            continue
        url = str(scene.get("url") or "").strip()
        if not url:
            continue
        assets.append(
            {
                "scene_index": scene.get("index"),
                "title": str(scene.get("title") or ""),
                "url": url,
                "status": str(scene.get("status") or ""),
            }
        )
    return assets


class LivepeerStoryboardContentGenerationManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Livepeer Storyboard Content Generation",
            "version": "v1",
            "short_description": (
                "Run an approved provider-neutral Storyboard scene recipe."
            ),
            "long_description": (
                "Storyboard defines a strict scene recipe; Livepeer Agent Media "
                "submits that exact recipe through the Storyboard creative-job "
                "REST profile. Execution is dry-run by default, Storyboard cost "
                "confirmation is never automated, and publishing is never performed."
            ),
            "license": "Apache-2.0",
            "block_type": "model",
            "search_keywords": [
                "livepeer",
                "storyboard",
                "content generation",
                "creative recipe",
                "approval",
                "portable",
            ],
            "capability": {
                "task": "content.generate.storyboard",
                "api_profile": "livepeer.storyboard.creative-job.http@1",
                "transport": "http-json",
                "provider_neutral": True,
                "approval_required": True,
            },
            "ui_manifest": {
                "section": "model",
                "icon": "fal fa-clapperboard",
                "blockPriority": 20,
            },
        }
    )

    type: Literal[
        "roboflow_livepeer_blocks/livepeer_storyboard_content_generation@v1",
        "LivepeerStoryboardContentGeneration",
    ]
    recipe: Union[Selector(kind=[DICTIONARY_KIND]), Dict[str, Any]] = Field(
        description=(
            "Strict livepeer.storyboard.recipe.v1 object authored and reviewed "
            "outside the workflow."
        ),
        examples=["$inputs.recipe"],
    )
    execution_approved: Union[Selector(kind=[BOOLEAN_KIND]), bool] = Field(
        default=False,
        description=(
            "Explicit approval to initiate externally billed Storyboard execution. "
            "False performs a deterministic dry run with no network request."
        ),
    )
    wait_for_completion: Union[Selector(kind=[BOOLEAN_KIND]), bool] = Field(
        default=True,
        description=(
            "Poll the creative job until terminal or awaiting_confirmation."
        ),
    )
    timeout_seconds: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=300,
        ge=1,
        le=1800,
    )
    poll_interval_seconds: Union[Selector(kind=[INTEGER_KIND]), int] = Field(
        default=10,
        ge=1,
        le=60,
    )

    @classmethod
    def describe_outputs(cls) -> List[OutputDefinition]:
        return [
            OutputDefinition(name="recipe", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="recipe_sha256", kind=[STRING_KIND]),
            OutputDefinition(name="job", kind=[DICTIONARY_KIND]),
            OutputDefinition(name="job_id", kind=[STRING_KIND]),
            OutputDefinition(name="status", kind=[STRING_KIND]),
            OutputDefinition(name="viewer_url", kind=[STRING_KIND]),
            OutputDefinition(name="assets", kind=[LIST_OF_VALUES_KIND]),
            OutputDefinition(name="approval_required", kind=[BOOLEAN_KIND]),
            OutputDefinition(name="external_execution", kind=[BOOLEAN_KIND]),
            OutputDefinition(name="publish_performed", kind=[BOOLEAN_KIND]),
        ]

    @classmethod
    def get_air_gapped_availability(cls) -> AirGappedAvailability:
        return AirGappedAvailability(
            available=False,
            reason="approved execution requires Storyboard endpoint; dry run remains local",
        )

    @classmethod
    def get_execution_engine_compatibility(cls) -> Optional[str]:
        return ">=1.3.0,<2.0.0"


class LivepeerStoryboardContentGenerationV1(WorkflowBlock):
    """Roboflow wrapper around the provider-neutral Storyboard adapter."""

    def __init__(self, *, endpoint_adapter: Optional[StoryboardAdapter] = None) -> None:
        self._endpoint_adapter = endpoint_adapter

    @classmethod
    def get_init_parameters(cls) -> List[str]:
        return []

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return LivepeerStoryboardContentGenerationManifest

    def run(
        self,
        recipe: Dict[str, Any],
        execution_approved: bool = False,
        wait_for_completion: bool = True,
        timeout_seconds: int = 300,
        poll_interval_seconds: int = 10,
    ) -> BlockResult:
        if not isinstance(execution_approved, bool):
            raise TypeError("execution_approved must be a boolean")
        if not isinstance(wait_for_completion, bool):
            raise TypeError("wait_for_completion must be a boolean")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or not 1 <= timeout_seconds <= 1800
        ):
            raise ValueError("timeout_seconds must be an integer from 1 to 1800")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, int)
            or not 1 <= poll_interval_seconds <= 60
        ):
            raise ValueError(
                "poll_interval_seconds must be an integer from 1 to 60"
            )
        parsed = StoryboardRecipe.model_validate(recipe)
        canonical_recipe = parsed.canonical()
        recipe_digest = _recipe_hash(canonical_recipe)
        if not execution_approved:
            return {
                "recipe": canonical_recipe,
                "recipe_sha256": recipe_digest,
                "job": {},
                "job_id": "",
                "status": "awaiting_approval",
                "viewer_url": "",
                "assets": [],
                "approval_required": True,
                "external_execution": False,
                "publish_performed": False,
            }

        adapter = self._endpoint_adapter or StoryboardEndpointAdapter.from_env()
        job = dict(
            adapter.execute(
                parsed,
                wait_for_completion=wait_for_completion,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
        )
        status = _validate_job_status(job.get("status"))
        return {
            "recipe": canonical_recipe,
            "recipe_sha256": recipe_digest,
            "job": job,
            "job_id": str(job.get("job_id") or ""),
            "status": status,
            "viewer_url": str(job.get("viewer_url") or ""),
            "assets": _assets_from_job(job),
            "approval_required": status == "awaiting_confirmation",
            "external_execution": True,
            # The content-generation profile deliberately has no publish route.
            "publish_performed": False,
        }


__all__ = [
    "DEFAULT_STORYBOARD_BASE_URL",
    "STORYBOARD_API_KEY_ENV",
    "STORYBOARD_BASE_URL_ENV",
    "STORYBOARD_BLOCK_TYPE",
    "STORYBOARD_RECIPE_SCHEMA_VERSION",
    "LivepeerStoryboardContentGenerationManifest",
    "LivepeerStoryboardContentGenerationV1",
    "StoryboardAdapter",
    "StoryboardConfigurationError",
    "StoryboardEndpointAdapter",
    "StoryboardEndpointError",
    "StoryboardRecipe",
    "StoryboardRecipeScene",
]
