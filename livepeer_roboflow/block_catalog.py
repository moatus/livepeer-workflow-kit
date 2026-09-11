"""Generated installed block catalog for the public authoring surface."""

from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from typing import Any, Iterable, Mapping, Optional, Sequence

from .capabilities import ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER
from .capabilities.bundles import (
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    CapabilityBundle,
    capability_bundle_for_application,
    capability_bundle_for_block,
)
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
_CAPABILITY_DIAGNOSTICS = {
    "capability_bundle_missing": {
        "summary": "Livepeer runtime block has no loaded capability bundle.",
        "suggested_fix": (
            "Install or enable the plugin capability hook, then rerun blocks or "
            "describe-block."
        ),
    },
    "capability_bundle_load_failed": {
        "summary": "Installed Livepeer capability declarations could not be loaded.",
        "suggested_fix": (
            "Correct the installed plugin capability hook and restart the CLI process."
        ),
    },
    "capability_profile_missing": {
        "summary": "Loaded Livepeer capability bundle has no interface profile.",
        "suggested_fix": (
            "Package a reviewed interface profile and select a default application."
        ),
    },
    "capability_driver_unbound": {
        "summary": "Loaded Livepeer capability bundle has no executable driver factory.",
        "suggested_fix": (
            "Register the bundle's provider-neutral driver factory and reinstall the "
            "plugin."
        ),
    },
    "gateway_connection_unavailable": {
        "summary": "The installed Gateway SDK cannot execute the selected connection type.",
        "suggested_fix": (
            "Install SDK support for the connection type or select a supported profile."
        ),
    },
    "gateway_no_runner_available": {
        "summary": "The selected Gateway application has no live runner right now.",
        "suggested_fix": (
            "The app is advertised but has no live runner right now; preflight with "
            "doctor --provider gateway_sdk --network-discovery "
            "--gateway-application <app> or choose another offering."
        ),
    },
}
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
    bundle, _failure = _installed_bundle_for_block(requested)
    if bundle is not None:
        return True
    discriminators = livepeer_discriminators()
    if discriminators:
        return requested in discriminators
    return requested.casefold().startswith(f"{LIVEPEER_BLOCK_SOURCE}/")


def is_livepeer_runtime_discriminator(block_type: str) -> bool:
    """Return true for Livepeer blocks that require the injected runtime."""

    requested = str(block_type or "").strip()
    if not requested:
        return False
    bundle, _failure = _installed_bundle_for_block(requested)
    if bundle is not None:
        return bool(bundle.providers)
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
    """Return runtime aliases requested by installed Roboflow plugin blocks."""

    parameters = {LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER: runtime}
    for block in _describe_installed_blocks(dynamic_blocks=()):
        if LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER not in _block_init_parameters(block):
            continue
        block_source = str(getattr(block, "block_source", "") or "").strip()
        if block_source:
            parameters[
                f"{block_source}.{LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER}"
            ] = runtime
    return parameters


def _is_static_runtime_discriminator(block_type: str) -> bool:
    requested = str(block_type or "").strip()
    bundle, _failure = _installed_bundle_for_block(requested)
    return (
        bundle is not None
        or requested in _STATIC_RUNTIME_ALIASES
    )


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
    bundle, bundle_failure = _installed_bundle_for_block(discriminator)
    requests_runtime = (
        LIVEPEER_RUNTIME_ALIAS_INIT_PARAMETER in _block_init_parameters(block)
    )
    package_owned = _is_package_livepeer_block(block)
    livepeer_block = package_owned or requests_runtime or bundle is not None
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
        entry["pipeline_compatibility"] = _pipeline_compatibility(schema, block)
        local_execution = schema.get("local_execution")
        if isinstance(local_execution, Mapping) and not requests_runtime:
            entry["local_execution"] = deepcopy(dict(local_execution))
        else:
            entry["livepeer"] = _livepeer_metadata(
                discriminator,
                schema,
                bundle=bundle,
                bundle_failure=bundle_failure,
                external_runtime_block=not package_owned and requests_runtime,
            )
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
        if isinstance(entry.get("pipeline_compatibility"), Mapping):
            summary["pipeline_compatibility"] = deepcopy(
                dict(entry.get("pipeline_compatibility", {}))
            )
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


def _is_package_livepeer_block(block: Any) -> bool:
    """Return true only for blocks owned by the built-in Livepeer plugin."""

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


def _pipeline_compatibility(
    schema: Mapping[str, Any],
    block: Any | None = None,
) -> dict[str, Any]:
    properties = {
        str(name): value
        for name, value in dict(schema.get("properties") or {}).items()
        if name not in {"type", "name"}
    }
    property_names = set(properties)
    per_frame_image_fields = _per_frame_image_fields(properties, block)
    if per_frame_image_fields:
        return {
            "stock_inference_pipeline": True,
            "required_input": "per_frame_image",
            "meaningful_per_frame": True,
            "stock_supplied_inputs": ["WorkflowImage"],
            "per_frame_image_fields": per_frame_image_fields,
            "notes": (
                "Consumes the stock InferencePipeline WorkflowImage input once per "
                f"video frame through {_field_list(per_frame_image_fields)}."
            ),
        }
    bounded_fields = sorted(
        name for name in property_names if _is_bounded_media_field(name)
    )
    if bounded_fields:
        if any(name.startswith("audio_") for name in bounded_fields):
            notes = (
                "Requires bounded audio input via "
                f"{_field_list(bounded_fields)}. Stock InferencePipeline does not "
                "supply a live audio track."
            )
        else:
            notes = (
                "Requires bounded media input via "
                f"{_field_list(bounded_fields)}; stock InferencePipeline does not "
                "convert video frames for this block."
            )
        return {
            "stock_inference_pipeline": True,
            "required_input": "bounded_media_path",
            "meaningful_per_frame": False,
            "stock_supplied_inputs": [],
            "bounded_media_fields": bounded_fields,
            "notes": notes,
        }
    return {
        "stock_inference_pipeline": True,
        "required_input": "constant_workflow_parameter",
        "meaningful_per_frame": False,
        "stock_supplied_inputs": [],
        "notes": (
            "Provide required values as WorkflowParameter inputs or upstream block "
            "outputs; stock gates or rate limiters should guard expensive calls."
        ),
    }


def _per_frame_image_fields(
    properties: Mapping[str, Any],
    block: Any | None,
) -> list[str]:
    image_kind_fields = sorted(
        name for name, schema in properties.items() if _declares_workflow_image(schema)
    )
    batch_fields = _batch_accepting_fields(block)
    if batch_fields:
        batched_image_fields = [
            name for name in image_kind_fields if name in batch_fields
        ]
        if batched_image_fields:
            return batched_image_fields
    if image_kind_fields:
        return image_kind_fields
    if "image" in properties:
        return ["image"]
    return []


def _batch_accepting_fields(block: Any | None) -> frozenset[str]:
    if block is None:
        return frozenset()
    block_class = getattr(block, "block_class", None)
    manifest_getter = getattr(block_class, "get_manifest", None)
    if not callable(manifest_getter):
        return frozenset()
    try:
        manifest = manifest_getter()
    except Exception:
        return frozenset()
    getter = getattr(manifest, "get_parameters_accepting_batches", None)
    if not callable(getter):
        return frozenset()
    try:
        fields = getter()
    except Exception:
        return frozenset()
    if not isinstance(fields, Sequence) or isinstance(fields, (str, bytes)):
        return frozenset()
    return frozenset(str(field) for field in fields)


def _declares_workflow_image(schema: Any) -> bool:
    if isinstance(schema, Mapping):
        kind = schema.get("kind")
        if isinstance(kind, Sequence) and not isinstance(kind, (str, bytes)):
            for item in kind:
                if not isinstance(item, Mapping):
                    continue
                if str(item.get("name") or "").casefold() == "image":
                    return True
                if str(item.get("internal_data_type") or "") == "WorkflowImageData":
                    return True
        return any(_declares_workflow_image(value) for value in schema.values())
    if isinstance(schema, Sequence) and not isinstance(schema, (str, bytes)):
        return any(_declares_workflow_image(item) for item in schema)
    return False


def _is_bounded_media_field(name: str) -> bool:
    return name.endswith(("_path", "_url", "_base64")) and name.startswith(
        ("audio_", "image_", "media_", "video_")
    )


def _field_list(fields: Sequence[str]) -> str:
    values = [str(field) for field in fields]
    if not values:
        return ""
    if len(values) == 1:
        return values[0]
    if len(values) == 2:
        return f"{values[0]} or {values[1]}"
    return f"{', '.join(values[:-1])}, or {values[-1]}"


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


def _livepeer_metadata(
    discriminator: str,
    schema: Mapping[str, Any],
    *,
    bundle: CapabilityBundle | None,
    bundle_failure: Mapping[str, str] | None,
    external_runtime_block: bool,
) -> dict[str, Any]:
    capability_id = _declared_capability_id(schema)
    if not capability_id:
        capability_id = bundle.capability_id if bundle is not None else ""
    diagnostic = dict(bundle_failure or {})
    if not diagnostic and external_runtime_block:
        diagnostic = _external_bundle_diagnostic(bundle)
    try:
        binding = runtime_driver_binding(capability_id)
    except (ImportError, ModuleNotFoundError, TypeError, ValueError):
        binding = None
        diagnostic = diagnostic or capability_diagnostic(
            "capability_bundle_load_failed"
        )
    if binding is None or diagnostic:
        capability_id = capability_id or _capability_from_discriminator(discriminator)
        reason = str(diagnostic.get("code") or "no_converged_driver_binding")
        metadata: dict[str, Any] = {
            "origin_marker": LIVEPEER_ORIGIN,
            "capability_id": capability_id,
            "driver_id": bundle.driver_id if bundle is not None else None,
            "providers": list(bundle.providers) if bundle is not None else [],
            "executability": {
                provider: {
                    "executable": False,
                    "reason": reason,
                }
                for provider in _LIVEPEER_PROVIDERS
            },
        }
        if diagnostic:
            metadata["diagnostic"] = diagnostic
        _add_bundle_profile_metadata(metadata, bundle)
        return metadata
    metadata = {
        "origin_marker": LIVEPEER_ORIGIN,
        **binding.catalog_metadata(),
    }
    _add_bundle_profile_metadata(metadata, bundle)
    if external_runtime_block:
        gateway_status = metadata.get("executability", {}).get(GATEWAY_SDK_PROVIDER)
        if isinstance(gateway_status, Mapping) and gateway_status.get("executable") is False:
            metadata["diagnostic"] = capability_diagnostic(
                "gateway_connection_unavailable",
                summary=str(
                    gateway_status.get("message")
                    or _CAPABILITY_DIAGNOSTICS[
                        "gateway_connection_unavailable"
                    ]["summary"]
                ),
            )
    return metadata


def _installed_bundle_for_block(
    discriminator: str,
) -> tuple[CapabilityBundle | None, Mapping[str, str] | None]:
    try:
        return capability_bundle_for_block(discriminator), None
    except (ImportError, ModuleNotFoundError, TypeError, ValueError):
        return None, capability_diagnostic("capability_bundle_load_failed")


def _external_bundle_diagnostic(
    bundle: CapabilityBundle | None,
) -> dict[str, str]:
    if bundle is None:
        return capability_diagnostic("capability_bundle_missing") or {}
    if (
        bundle.application_client_binding == GATEWAY_ADAPTER_APPLICATION_CLIENT
        and not bundle.profiles
    ):
        return capability_diagnostic("capability_profile_missing") or {}
    if bundle.driver_factory is None:
        return capability_diagnostic("capability_driver_unbound") or {}
    return {}


def _add_bundle_profile_metadata(
    metadata: dict[str, Any], bundle: CapabilityBundle | None
) -> None:
    if bundle is None or not bundle.profiles:
        return
    metadata["interface_profiles"] = bundle.catalog_profiles()
    profile = bundle.default_profile()
    if profile is not None:
        metadata["connection_type"] = str(profile.connection_type or "buffered_http")


def capability_diagnostic(
    code: str, *, summary: str | None = None
) -> dict[str, str] | None:
    template = _CAPABILITY_DIAGNOSTICS.get(code)
    if template is None:
        return None
    return {
        "code": code,
        "summary": str(summary or template["summary"]),
        "suggested_fix": template["suggested_fix"],
    }


def gateway_doctor_mode(application: str) -> str:
    requested = str(application or "").strip()
    bundle = capability_bundle_for_application(requested) if requested else None
    profile = (
        next((item for item in bundle.profiles if item.app == requested), None)
        if bundle is not None
        else None
    )
    return (
        "reserved_session"
        if profile is not None
        and profile.connection_type in {"persistent_websocket", "trickle_session"}
        else "single_shot"
    )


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
    "capability_diagnostic",
    "catalog_document",
    "describe_installed_block",
    "gateway_doctor_mode",
    "is_livepeer_discriminator",
    "is_livepeer_runtime_discriminator",
    "list_installed_blocks",
    "livepeer_capability_block_index",
    "livepeer_discriminators",
]
