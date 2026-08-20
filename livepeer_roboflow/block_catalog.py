"""Generated installed block catalog for the public authoring surface."""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from typing import Any, Iterable, Mapping, Optional, Sequence

from .capabilities import ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER
from .finite_workflow import FiniteWorkflowError
from .inference_environment import configure_workflow_only_inference
from .runtime import runtime_driver_binding

CATALOG_SCHEMA_VERSION = "livepeer.block_catalog.v1"
DISCRIMINATOR_CONVENTION = (
    "Canonical block discriminators are lowercase package-qualified strings of "
    "the form '<block_source>/<task_name>@v<major>'; class-name aliases are "
    "compatibility-only deprecated aliases."
)
LIVEPEER_BLOCK_SOURCE = "roboflow_livepeer_blocks"
LIVEPEER_ORIGIN = "livepeer"
LIVEPEER_RUNTIME_INIT_PARAMETER = "roboflow_livepeer_blocks.livepeer_runtime"
LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER = "livepeer_runtime"

_LIVEPEER_PROVIDERS = (ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER)
_CONVERGED_BLOCK_CAPABILITIES = {
    "roboflow_livepeer_blocks/livepeer_audio_asr@v1": "audio.asr",
    "roboflow_livepeer_blocks/livepeer_audio_stem_separation@v1": "audio.stem_separation",
    "roboflow_livepeer_blocks/livepeer_text_completion@v1": "text.completion",
    "roboflow_livepeer_blocks/livepeer_text_to_speech@v1": "audio.text_to_speech",
    "roboflow_livepeer_blocks/livepeer_audio_transcribe@v1": "audio.transcription",
    "roboflow_livepeer_blocks/livepeer_gateway_call@v1": "gateway.call",
    "roboflow_livepeer_blocks/livepeer_image_background_removal@v1": "image.background_removal",
    "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1": "image.analysis",
    "roboflow_livepeer_blocks/livepeer_image_upscale@v1": "image.upscale",
    "roboflow_livepeer_blocks/livepeer_text_to_image@v1": "image.text_to_image",
}
_STATIC_RUNTIME_DISCRIMINATORS = frozenset(_CONVERGED_BLOCK_CAPABILITIES)
_STATIC_RUNTIME_ALIASES = frozenset(
    {
        "LivepeerAudioTranscribe",
        "LivepeerImageScreenUnderstanding",
    }
)


def list_installed_blocks(
    *, dynamic_blocks: Sequence[Any] = ()
) -> list[dict[str, Any]]:
    """Return catalog entries from the installed Roboflow block registry."""

    return [
        _block_catalog_entry(block)
        for block in _describe_installed_blocks(dynamic_blocks=dynamic_blocks)
    ]


def describe_installed_block(
    block_type: str, *, dynamic_blocks: Sequence[Any] = ()
) -> dict[str, Any]:
    """Return the catalog entry matching a canonical discriminator or alias."""

    requested = str(block_type or "").strip()
    if not requested:
        raise FiniteWorkflowError(
            "block_type_required", "describe-block requires a block discriminator"
        )
    for entry in list_installed_blocks(dynamic_blocks=dynamic_blocks):
        aliases = {
            str(item["discriminator"])
            for item in entry.get("deprecated_aliases", [])
            if isinstance(item, Mapping)
        }
        if requested == entry["discriminator"] or requested in aliases:
            result = deepcopy(entry)
            if requested in aliases:
                result["matched_deprecated_alias"] = requested
            return result
    raise FiniteWorkflowError(
        "block_type_unknown",
        f"installed Roboflow registry does not expose block {requested!r}",
    )


def catalog_document(
    *,
    dynamic_blocks: Sequence[Any] = (),
    origin: Optional[str] = None,
    task: Optional[str] = None,
    search: Optional[str] = None,
) -> dict[str, Any]:
    blocks = list_installed_blocks(dynamic_blocks=dynamic_blocks)
    blocks = _filter_blocks(blocks, origin=origin, task=task, search=search)
    filters = {
        name: value
        for name, value in {
            "origin": origin,
            "task": task,
            "search": search,
        }.items()
        if value not in (None, "")
    }
    return {
        "catalog_schema_version": CATALOG_SCHEMA_VERSION,
        "discriminator_convention": DISCRIMINATOR_CONVENTION,
        "count": len(blocks),
        "filters": filters,
        "blocks": [_block_summary(block) for block in blocks],
    }


def is_livepeer_discriminator(block_type: str) -> bool:
    """Return true only for installed Livepeer canonical discriminators or aliases."""

    requested = str(block_type or "").strip()
    if not requested:
        return False
    discriminators = livepeer_discriminators()
    if discriminators:
        return requested in discriminators
    return requested.casefold().startswith(f"{LIVEPEER_BLOCK_SOURCE}/")


def is_livepeer_runtime_discriminator(block_type: str) -> bool:
    """Return true for Livepeer blocks that require the injected runtime."""

    requested = str(block_type or "").strip()
    if not requested:
        return False
    try:
        blocks = list_installed_blocks()
    except (FiniteWorkflowError, ImportError, ModuleNotFoundError):
        return _is_static_runtime_discriminator(requested)
    for entry in blocks:
        aliases = {
            str(item["discriminator"])
            for item in entry.get("deprecated_aliases", [])
            if isinstance(item, Mapping)
        }
        if requested != entry["discriminator"] and requested not in aliases:
            continue
        livepeer = entry.get("livepeer")
        if not isinstance(livepeer, Mapping):
            return False
        return bool(livepeer.get("providers"))
    return _is_static_runtime_discriminator(requested)


def block_requests_livepeer_runtime(block_type: str) -> bool:
    """Return true when a registered block explicitly requests Livepeer runtime."""

    requested = str(block_type or "").strip()
    if not requested:
        return False
    if is_livepeer_runtime_discriminator(requested):
        return True
    try:
        blocks = _describe_installed_blocks(dynamic_blocks=())
    except (FiniteWorkflowError, ImportError, ModuleNotFoundError):
        return False
    for block in blocks:
        discriminators = {
            str(getattr(block, "manifest_type_identifier", "") or ""),
            *(
                str(alias)
                for alias in getattr(block, "manifest_type_identifier_aliases", ())
            ),
        }
        if requested not in discriminators:
            continue
        return LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER in _block_init_parameters(block)
    return False


def workflow_needs_livepeer_runtime(workflow: Mapping[str, Any]) -> bool:
    """Return true only when at least one workflow step needs Livepeer runtime."""

    steps = workflow.get("steps", [])
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        return False
    return any(
        isinstance(step, Mapping)
        and block_requests_livepeer_runtime(str(step.get("type") or ""))
        for step in steps
    )


def livepeer_runtime_init_parameters(runtime: Any) -> dict[str, Any]:
    """Return the intentionally supported runtime init-parameter aliases."""

    return {
        LIVEPEER_RUNTIME_INIT_PARAMETER: runtime,
        LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER: runtime,
    }


def _is_static_runtime_discriminator(block_type: str) -> bool:
    requested = str(block_type or "").strip()
    return requested in _STATIC_RUNTIME_DISCRIMINATORS or requested in _STATIC_RUNTIME_ALIASES


def _block_init_parameters(block: Any) -> frozenset[str]:
    block_class = getattr(block, "block_class", None)
    getter = getattr(block_class, "get_init_parameters", None)
    if not callable(getter):
        return frozenset()
    try:
        parameters = getter()
    except Exception:
        return frozenset()
    if not isinstance(parameters, Sequence) or isinstance(parameters, (str, bytes)):
        return frozenset()
    return frozenset(str(parameter) for parameter in parameters)


@lru_cache(maxsize=1)
def livepeer_capability_block_index() -> dict[str, dict[str, Any]]:
    """Return installed typed Livepeer block coverage keyed by capability id."""

    result: dict[str, dict[str, Any]] = {}
    try:
        blocks = list_installed_blocks()
    except (FiniteWorkflowError, ImportError, ModuleNotFoundError):
        return result
    for block in blocks:
        if block.get("origin") != LIVEPEER_ORIGIN:
            continue
        livepeer = block.get("livepeer")
        if not isinstance(livepeer, Mapping):
            continue
        capability_id = str(livepeer.get("capability_id") or "").strip()
        if not capability_id or not livepeer.get("driver_id"):
            continue
        result[capability_id] = {
            "block_type": block["discriminator"],
            "livepeer": deepcopy(dict(livepeer)),
        }
    return result


@lru_cache(maxsize=1)
def livepeer_discriminators() -> frozenset[str]:
    result: set[str] = set()
    try:
        blocks = list_installed_blocks()
    except (FiniteWorkflowError, ImportError, ModuleNotFoundError):
        return frozenset()
    for entry in blocks:
        if entry.get("origin") != LIVEPEER_ORIGIN:
            continue
        result.add(str(entry["discriminator"]))
        result.update(
            str(alias["discriminator"])
            for alias in entry.get("deprecated_aliases", [])
            if isinstance(alias, Mapping)
        )
    return frozenset(result)


def _describe_installed_blocks(*, dynamic_blocks: Sequence[Any]) -> Sequence[Any]:
    configure_workflow_only_inference(plugin=LIVEPEER_BLOCK_SOURCE)
    from inference.core.workflows.execution_engine.introspection.blocks_loader import (
        describe_available_blocks,
    )

    return describe_available_blocks(list(dynamic_blocks)).blocks


def _block_catalog_entry(block: Any) -> dict[str, Any]:
    schema = deepcopy(dict(block.block_schema))
    discriminator = str(block.manifest_type_identifier)
    aliases = [str(item) for item in block.manifest_type_identifier_aliases]
    source = str(block.block_source)
    livepeer_block = _is_livepeer_block(block)
    entry: dict[str, Any] = {
        "discriminator": discriminator,
        "version": str(schema.get("version") or ""),
        "purpose": _purpose(schema, block),
        "source": source,
        "class": str(block.fully_qualified_block_class_name),
        "origin": _origin(source, livepeer_block),
        "deprecated_aliases": [
            {
                "discriminator": alias,
                "canonical": discriminator,
                "deprecated": True,
                "reason": "canonical_discriminator_convention",
            }
            for alias in aliases
        ],
        "input_schema": _input_schema(schema),
        "input_defaults": _input_defaults(schema),
        "output_schema": _output_schema(block.outputs_manifest),
    }
    if livepeer_block:
        local_execution = schema.get("local_execution")
        if isinstance(local_execution, Mapping):
            entry["local_execution"] = deepcopy(dict(local_execution))
        else:
            entry["livepeer"] = _livepeer_metadata(discriminator, schema)
    return entry


def _block_summary(entry: Mapping[str, Any]) -> dict[str, Any]:
    summary = {
        "discriminator": entry["discriminator"],
        "version": entry["version"],
        "purpose": entry["purpose"],
        "source": entry["source"],
        "origin": entry["origin"],
        "deprecated_aliases": deepcopy(list(entry.get("deprecated_aliases", []))),
    }
    if entry.get("origin") == LIVEPEER_ORIGIN:
        if isinstance(entry.get("livepeer"), Mapping):
            summary["livepeer"] = deepcopy(dict(entry.get("livepeer", {})))
        if isinstance(entry.get("local_execution"), Mapping):
            summary["local_execution"] = deepcopy(dict(entry.get("local_execution", {})))
    return summary


def _filter_blocks(
    blocks: Sequence[Mapping[str, Any]],
    *,
    origin: Optional[str],
    task: Optional[str],
    search: Optional[str],
) -> list[Mapping[str, Any]]:
    return [
        block
        for block in blocks
        if _matches_origin(block, origin)
        and _matches_task(block, task)
        and _matches_search(block, search)
    ]


def _matches_origin(block: Mapping[str, Any], origin: Optional[str]) -> bool:
    wanted = str(origin or "").strip()
    if not wanted:
        return True
    return _contains(str(block.get("origin") or ""), wanted)


def _matches_task(block: Mapping[str, Any], task: Optional[str]) -> bool:
    wanted = str(task or "").strip()
    if not wanted:
        return True
    candidates = [str(block.get("discriminator") or "")]
    livepeer = block.get("livepeer")
    if isinstance(livepeer, Mapping):
        candidates.extend(
            str(livepeer.get(key) or "")
            for key in ("capability_id", "driver_id")
        )
    local_execution = block.get("local_execution")
    if isinstance(local_execution, Mapping):
        candidates.extend(str(value) for value in local_execution.values())
    return any(_contains(candidate, wanted) for candidate in candidates)


def _matches_search(block: Mapping[str, Any], search: Optional[str]) -> bool:
    wanted = str(search or "").strip()
    if not wanted:
        return True
    return any(_contains(candidate, wanted) for candidate in _catalog_search_strings(block))


def _catalog_search_strings(block: Mapping[str, Any]) -> list[str]:
    values = [
        str(block.get("discriminator") or ""),
        str(block.get("purpose") or ""),
        str(block.get("source") or ""),
        str(block.get("origin") or ""),
        str(block.get("class") or ""),
    ]
    livepeer = block.get("livepeer")
    if isinstance(livepeer, Mapping):
        values.extend(str(value) for value in livepeer.values())
    local_execution = block.get("local_execution")
    if isinstance(local_execution, Mapping):
        values.extend(str(value) for value in local_execution.values())
    for alias in block.get("deprecated_aliases", []):
        if isinstance(alias, Mapping):
            values.extend(str(value) for value in alias.values())
    return values


def _contains(value: str, wanted: str) -> bool:
    normalized = value.casefold().replace("_", "-").replace(".", "-")
    needle = wanted.casefold().replace("_", "-").replace(".", "-")
    return needle in normalized


def _is_livepeer_block(block: Any) -> bool:
    """Return true only for blocks shipped by this package-owned plugin."""

    class_name = str(getattr(block, "fully_qualified_block_class_name", ""))
    return (
        str(getattr(block, "block_source", "")) == LIVEPEER_BLOCK_SOURCE
        and class_name.startswith(f"{LIVEPEER_BLOCK_SOURCE}.")
    )


def _origin(source: str, livepeer_block: bool) -> str:
    if livepeer_block:
        return LIVEPEER_ORIGIN
    if source == LIVEPEER_ORIGIN:
        return "third_party"
    return source


def _purpose(schema: Mapping[str, Any], block: Any) -> str:
    for key in ("short_description", "description", "long_description", "name"):
        value = schema.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return str(getattr(block, "human_friendly_block_name", "") or "").strip()


def _input_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    properties = {
        str(name): deepcopy(value)
        for name, value in dict(schema.get("properties") or {}).items()
        if name not in {"type", "name"}
    }
    required = [
        str(item)
        for item in schema.get("required", [])
        if str(item) not in {"type", "name"}
    ]
    result: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }
    defs = schema.get("$defs")
    if isinstance(defs, Mapping):
        result["$defs"] = deepcopy(dict(defs))
    return result


def _input_defaults(schema: Mapping[str, Any]) -> dict[str, Any]:
    defaults: dict[str, Any] = {}
    for name, property_schema in dict(schema.get("properties") or {}).items():
        if name in {"type", "name"} or not isinstance(property_schema, Mapping):
            continue
        if "default" in property_schema:
            defaults[str(name)] = deepcopy(property_schema["default"])
    return defaults


def _output_schema(outputs_manifest: Iterable[Any]) -> dict[str, Any]:
    properties: dict[str, Any] = {}
    required: list[str] = []
    for output in outputs_manifest:
        name = str(getattr(output, "name"))
        required.append(name)
        kinds = []
        for kind in getattr(output, "kind", []) or []:
            if hasattr(kind, "model_dump"):
                kinds.append(kind.model_dump())
            elif hasattr(kind, "dict"):
                kinds.append(kind.dict())
            else:
                kinds.append({"name": str(getattr(kind, "name", kind))})
        properties[name] = {"kind": kinds}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": properties,
    }


def _livepeer_metadata(discriminator: str, schema: Mapping[str, Any]) -> dict[str, Any]:
    capability_id = _declared_capability_id(schema)
    if not capability_id:
        capability_id = _CONVERGED_BLOCK_CAPABILITIES.get(discriminator, "")
    binding = runtime_driver_binding(capability_id)
    if binding is None:
        capability_id = capability_id or _capability_from_discriminator(discriminator)
        return {
            "origin_marker": LIVEPEER_ORIGIN,
            "capability_id": capability_id,
            "driver_id": None,
            "providers": [],
            "executability": {
                provider: {
                    "executable": False,
                    "reason": "no_converged_driver_binding",
                }
                for provider in _LIVEPEER_PROVIDERS
            },
        }
    return {
        "origin_marker": LIVEPEER_ORIGIN,
        **binding.catalog_metadata(),
    }


def _declared_capability_id(schema: Mapping[str, Any]) -> str:
    capability_extra = schema.get("capability")
    if not isinstance(capability_extra, Mapping):
        return ""
    return str(capability_extra.get("task") or capability_extra.get("capability") or "")


def _capability_from_discriminator(discriminator: str) -> str:
    stem = discriminator.rsplit("/", 1)[-1].split("@", 1)[0]
    if stem.startswith("livepeer_"):
        stem = stem[len("livepeer_") :]
    return "livepeer." + stem.replace("_", ".")


__all__ = [
    "CATALOG_SCHEMA_VERSION",
    "DISCRIMINATOR_CONVENTION",
    "LIVEPEER_BLOCK_SOURCE",
    "LIVEPEER_ORIGIN",
    "catalog_document",
    "describe_installed_block",
    "is_livepeer_discriminator",
    "is_livepeer_runtime_discriminator",
    "list_installed_blocks",
    "livepeer_capability_block_index",
    "livepeer_discriminators",
]
