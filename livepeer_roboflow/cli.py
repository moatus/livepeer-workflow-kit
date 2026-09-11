"""The ``livepeer-roboflow`` agent API and operator CLI.

The public execution surface is stock Roboflow workflow execution plus
Livepeer capability bindings.  Static commands validate and inspect packs,
``run`` resolves a pack to workflow JSON/default inputs and delegates to the
Phase 1 workflow executor, and direct helpers perform one bounded capability
call.  JSON commands emit the stable ``livepeer.cli.v1`` envelope; exit codes
are ``0`` success, ``1`` operational failure, and ``2`` usage error.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import logging
import math
import os
import re
import signal
import shutil
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import SplitResult, urlsplit, urlunsplit

from . import __version__
from .agent_step import (
    AgentInputRequired,
    load_checkpoint,
    new_checkpoint_path,
    write_checkpoint,
)
from .block_catalog import (
    capability_diagnostic,
    catalog_document,
    describe_installed_block,
    gateway_doctor_mode,
    livepeer_capability_block_index,
)
from .capabilities import (
    ENDPOINT_PROVIDER,
    FOUNDATION_DISCOVERY_URL_ENV,
    GATEWAY_SDK_PROVIDER,
    VISION_SCREEN_TASK,
    CapabilityManifestEntry,
    CapabilityRegistry,
    FoundationDiscoveryClient,
    FoundationDiscoveryError,
    gateway_configuration_fields_present,
    gateway_sdk_doctor,
    build_capability_registry,
    registry_from_foundation,
    registry_from_foundation_discovery_feeds,
)
from .capabilities.audio_transcription import AudioTranscriptionDriver
from .capabilities.bundles import capability_bundle_for_application
from .capabilities.image_analysis import ImageAnalysisDriver
from .capabilities.registry import gateway_connection_type_for_entry
from .cli_contract import (
    CLI_EVENT_SCHEMA_VERSION,
    CLI_SCHEMA_VERSION,
    envelope,
    event_record,
    redact,
)
from .cli_sessions import (
    SessionAccessError,
    artifact_rows,
    copy_artifact,
    find_artifact,
    follow_events,
    read_events,
    read_status,
    resolve_session_dir,
    verify_artifact,
)
from .ingest import (
    MediaSelectionPolicy,
    default_registry,
    source_error_code,
    source_error_code_from_preflight,
    source_error_suggested_fix,
)
from .inference_environment import configure_workflow_only_inference
from .finite_workflow import (
    FiniteWorkflowError,
    GATEWAY_M5_REVIEWED_APPLICATION,
    GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION,
    GATEWAY_ROUTE_DISCOVERY_PRODUCER,
    GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION,
    cost_from_capability_result,
    load_gateway_route_observation,
    load_finite_workflow,
    parse_max_price_wei,
    prepayment_run_cost,
    unknown_run_cost,
    validate_installed_stock_graph,
    validate_gateway_route_discovery_failure,
    validate_public_workflow,
)
from .packs import DEFAULT_PACKS_ROOT, PackError, list_packs, load_pack
from .resources import asset_path
from .templates import TEMPLATES, eject_workflow
from .workflow_executor import (
    create_cli_livepeer_runtime,
    load_workflow_json,
    run_workflow,
    workflow_contains_livepeer_block,
)
from .workflow_pipeline import WorkflowPipelineTermination, run_workflow_pipeline
from .runtime import (
    close_runtime_sync,
    create_endpoint_modules_provider,
    run_async_sync,
    validate_livepeer_runtime_options,
)

# Plugin namespace + step-type prefix used by the meeting-memory workflow blocks.
PLUGIN_NAMESPACE = "roboflow_livepeer_blocks"

# Default location for runtime session output.
DEFAULT_SESSIONS_ROOT = "artifacts/sessions"
DEFAULT_CHECKPOINTS_ROOT = "artifacts/checkpoints"


# ======================================================================================
# small output helpers
# ======================================================================================


def _emit(payload: Dict[str, Any], *, as_json: bool, render: Callable[[Dict[str, Any]], str]) -> None:
    """Print ``payload`` either as indented JSON or via the human ``render`` function."""

    if as_json:
        command = str(payload.get("command") or "unknown")
        ok = bool(payload.get("ok", True))
        error_value = payload.get("error")
        error = str(error_value) if error_value not in (None, "") else None
        result = {
            key: value
            for key, value in payload.items()
            if key not in {"schema_version", "command", "ok", "result", "error"}
        }
        sys.stdout.write(
            json.dumps(
                envelope(
                    command=command,
                    ok=ok,
                    result=result,
                    error=error,
                    compatibility=payload,
                    secret_values=_configured_secret_values(),
                ),
                indent=2,
                default=str,
            )
            + "\n"
        )
    else:
        sys.stdout.write(render(payload) + "\n")


def _emit_describe_block(payload: Dict[str, Any], *, as_json: bool) -> None:
    if not as_json:
        _emit(
            payload,
            as_json=False,
            render=lambda item: (
                f"{item['block']['discriminator']}: {item['block']['purpose']}"
            ),
        )
        return

    block = dict(payload["block"])
    document = envelope(
        command="describe-block",
        ok=True,
        result={"block": block},
        compatibility=payload,
        secret_values=_configured_secret_values(),
    )
    for container in (document.get("result"), document):
        if not isinstance(container, dict):
            continue
        projected = container.get("block")
        if not isinstance(projected, dict):
            continue
        for key in ("input_schema", "input_defaults", "output_schema"):
            if key in block:
                projected[key] = block[key]
    sys.stdout.write(json.dumps(document, indent=2, default=str) + "\n")


def _status_glyph(ok: bool) -> str:
    return "ok  " if ok else "FAIL"


def _configured_secret_values() -> Tuple[str, ...]:
    names = (
        "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
        "LIVEPEER_GATEWAY_TOKEN",
        "LIVEPEER_GATEWAY_SIGNER_URL",
        "LIVEPEER_SIGNER",
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        "LIVEPEER_GATEWAY_DISCOVERY_URL",
        "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON",
        "LIVEPEER_GATEWAY_ORCHESTRATORS",
        "ROBOFLOW_API_KEY",
    )
    values = [value for name in names if (value := os.environ.get(name))]
    try:
        from .capabilities.gateway_sdk import resolve_gateway_sdk_config

        config = resolve_gateway_sdk_config(os.environ)
    except Exception:
        pass
    else:
        values.extend(config.secret_values())
    return tuple(dict.fromkeys(values))


# ======================================================================================
# plugin block discovery (best-effort; degrades when `inference` is unavailable)
# ======================================================================================


def _load_registered_block_types() -> Tuple[Optional[List[str]], Optional[str]]:
    """Return ``(registered_type_strings, error)`` for the Roboflow plugin blocks.

    Imports ``roboflow_livepeer_blocks.load_blocks`` and collects each block's registered
    ``type`` Literal value (e.g. ``roboflow_livepeer_blocks/livepeer_stream_transcription@v1``).
    The plugin's manifests subclass Roboflow's ``WorkflowBlockManifest``, which may require the
    heavy ``inference`` package — so this is best-effort: on any import/inspection failure it
    returns ``(None, "<reason>")`` and callers degrade the check to ``skipped`` rather than
    crashing.
    """

    configure_workflow_only_inference(plugin=PLUGIN_NAMESPACE)

    try:
        from roboflow_livepeer_blocks import load_blocks
    except Exception as exc:  # noqa: BLE001 - degrade, do not crash
        return None, f"could not import {PLUGIN_NAMESPACE}.load_blocks: {exc}"

    try:
        blocks = load_blocks()
    except Exception as exc:  # noqa: BLE001
        return None, f"{PLUGIN_NAMESPACE}.load_blocks() failed: {exc}"

    types: List[str] = []
    for block in blocks:
        try:
            manifest = block.get_manifest()
        except Exception as exc:  # noqa: BLE001 - one bad block must not break discovery
            return None, f"block {getattr(block, '__name__', block)!r} get_manifest() failed: {exc}"
        type_value = _extract_type_literals(manifest)
        types.extend(type_value)

    # De-duplicate, preserve order.
    seen: set[str] = set()
    unique: List[str] = []
    for t in types:
        if t and t not in seen:
            seen.add(t)
            unique.append(t)
    return unique, None


def _extract_type_literals(manifest: Any) -> List[str]:
    """Pull the ``type`` field's allowed Literal values out of a pydantic manifest model.

    Block manifests declare ``type: Literal["roboflow_livepeer_blocks/...@v1", "<alias>"]``.
    Both the task name and any compatibility alias count as registered types.
    """

    fields = getattr(manifest, "model_fields", None)
    if not isinstance(fields, dict) or "type" not in fields:
        return []
    annotation = getattr(fields["type"], "annotation", None)
    # Literal[...] exposes its members via typing.get_args.
    try:
        from typing import get_args

        args = get_args(annotation)
    except Exception:  # pragma: no cover - defensive
        args = ()
    return [str(a) for a in args if isinstance(a, str)]


def _workflow_step_types(workflow: Dict[str, Any]) -> List[str]:
    """Return the ``type`` string of every step in a workflow dict (in order)."""

    steps = workflow.get("steps", []) or []
    return [str(step.get("type", "")) for step in steps if isinstance(step, dict)]


def _required_capability_tasks(pack: Any) -> List[str]:
    """Return the required capability task names declared by the pack manifest."""

    manifest = getattr(pack, "manifest", None)
    capabilities = getattr(manifest, "capabilities", None)
    required = getattr(capabilities, "required", None) or []
    tasks: List[str] = []
    for ref in required:
        task = getattr(ref, "task", None)
        if task is None and isinstance(ref, dict):
            task = ref.get("task")
        if task:
            tasks.append(str(task))
    return tasks


def _required_capability_refs(pack: Any) -> List[Any]:
    manifest = getattr(pack, "manifest", None)
    capabilities = getattr(manifest, "capabilities", None)
    return list(getattr(capabilities, "required", None) or [])


def _optional_capability_tasks(pack: Any) -> List[str]:
    """Return the optional capability task names declared by the pack manifest."""

    manifest = getattr(pack, "manifest", None)
    capabilities = getattr(manifest, "capabilities", None)
    optional = getattr(capabilities, "optional", None) or []
    tasks: List[str] = []
    for ref in optional:
        task = getattr(ref, "task", None)
        if task is None and isinstance(ref, dict):
            task = ref.get("task")
        if task:
            tasks.append(str(task))
    return tasks


def _doctor_declared_capability_entries(
    pack: Any,
    *,
    optional: bool = False,
) -> List[Dict[str, Any]]:
    manifest = getattr(pack, "manifest", None)
    capabilities = getattr(manifest, "capabilities", None)
    refs = (
        getattr(capabilities, "optional", None) or []
        if optional
        else getattr(capabilities, "required", None) or []
    )
    entries: List[Dict[str, Any]] = []
    for ref in refs:
        task = getattr(ref, "task", None)
        if task is None and isinstance(ref, dict):
            task = ref.get("task")
        if not task:
            continue
        task_text = str(task)
        entries.append(
            {
                "ok": True,
                "step": task_text,
                "capability": task_text,
                "optional": optional,
                "message": (
                    "capability contract declared; execution resolves through "
                    "the selected workflow provider."
                ),
                "suggested_fix": "",
            }
        )
    return entries


# ======================================================================================
# validate
# ======================================================================================


def cmd_validate(args: argparse.Namespace) -> int:
    """Static validation of a workflow JSON file or pack. No network."""

    target_path = Path(args.pack).expanduser()
    if target_path.is_file():
        return _validate_standalone_workflow(target_path, args)

    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: Optional[bool], message: str, *, detail: Any = None) -> None:
        entry: Dict[str, Any] = {"check": name, "ok": ok, "message": message}
        if ok is None:
            entry["status"] = "skipped"
        if detail is not None:
            entry["detail"] = detail
        checks.append(entry)

    # 1) Load the pack: pack.yaml validates as PackManifest + workflow.json parses.
    pack = None
    try:
        pack = load_pack(args.pack, packs_root=args.packs_root)
        add("pack_manifest", True, f"pack.yaml validates as PackManifest (pack_id={pack.pack_id}).")
        add(
            "workflow_json",
            True,
            f"workflow.json parses ({len(pack.workflow.get('steps', []) or [])} steps).",
        )
    except PackError as exc:
        add("pack_manifest", False, str(exc))
        # Without a pack we cannot do the remaining checks meaningfully.
        result = _validate_result(args.pack, checks)
        _emit_validate(result, as_json=args.json)
        return 0 if result["ok"] else 1

    # 2) Plugin blocks import + collect registered @v1 type strings (best-effort).
    registered_types, plugin_error = _load_registered_block_types()
    if registered_types is None:
        add(
            "plugin_blocks_import",
            None,
            f"skipped: plugin block import unavailable ({plugin_error}).",
        )
    else:
        add(
            "plugin_blocks_import",
            True,
            f"imported {PLUGIN_NAMESPACE}; {len(registered_types)} registered block types.",
        )

    # 3) Every workflow step 'type' is a known registered block type.
    step_types = _workflow_step_types(pack.workflow)
    if registered_types is None:
        add(
            "step_types_registered",
            None,
            "skipped: cannot verify step types without the plugin registry.",
            detail={"step_types": step_types},
        )
    else:
        known = set(registered_types)
        unknown = sorted({t for t in step_types if t and t not in known})
        if unknown:
            add(
                "step_types_registered",
                False,
                f"{len(unknown)} workflow step type(s) are not registered blocks: "
                f"{', '.join(unknown)}.",
                detail={"unknown_types": unknown},
            )
        else:
            add(
                "step_types_registered",
                True,
                f"all {len(step_types)} workflow step types are registered blocks.",
            )

    # 4) Capability declarations are structural. Runtime provider resolution is
    # handled by the Phase 1 executor, not a static runner task catalog.
    refs = _required_capability_refs(pack)
    invalid_provider = [
        str(getattr(ref, "task", ""))
        for ref in refs
        if getattr(ref, "binding", "broker") == "provider"
        and (
            (
                not str(getattr(ref, "provider_capability", "") or "").strip()
                and str(getattr(ref, "task", "")) != "vision.screen_understanding"
            )
            or not str(getattr(ref, "interaction_mode", "") or "").strip()
        )
    ]
    if invalid_provider:
        add(
            "capability_contracts",
            False,
            "provider-bound task(s) lack provider_capability/interaction_mode: "
            f"{', '.join(invalid_provider)}.",
            detail={"required": [str(getattr(ref, "task")) for ref in refs]},
        )
    else:
        add(
            "capability_contracts",
            True,
            f"{len(refs)} required capability declaration(s) are structurally valid.",
            detail={"required": [str(getattr(ref, "task")) for ref in refs]},
        )

    # 5) Template expansion is deterministic (eject twice, compare).
    try:
        first_wf, first_map = eject_workflow(pack)
        second_wf, second_map = eject_workflow(pack)
        deterministic = (
            json.dumps(first_wf, sort_keys=True) == json.dumps(second_wf, sort_keys=True)
            and json.dumps(first_map, sort_keys=True) == json.dumps(second_map, sort_keys=True)
        )
        if deterministic:
            add("template_expansion_deterministic", True, "eject is deterministic (two runs match).")
        else:
            add(
                "template_expansion_deterministic",
                False,
                "eject is NOT deterministic: two expansions differ.",
            )
    except Exception as exc:  # noqa: BLE001
        add("template_expansion_deterministic", False, f"eject failed: {exc}")

    result = _validate_result(args.pack, checks)
    _emit_validate(result, as_json=args.json)
    return 0 if result["ok"] else 1


def _validate_standalone_workflow(path: Path, args: argparse.Namespace) -> int:
    """Validate through the same callable path used by ``run --workflow``."""

    configure_workflow_only_inference(plugin=PLUGIN_NAMESPACE)
    workflow = load_finite_workflow(path)
    validate_public_workflow(workflow, require_stock_parser=True)
    checks = [
        {
            "check": "public_workflow_contract",
            "ok": True,
            "message": (
                "workflow passed the shared portable, authoring, and installed-stock "
                "validation path."
            ),
        }
    ]
    payload = {
        "command": "validate",
        "target": str(path.resolve()),
        "target_kind": "workflow",
        "ok": True,
        "checks": checks,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"validate {item['target']}: {'OK' if item['ok'] else 'FAILED'}\n"
            + "\n".join(
                f"  [{_status_glyph(bool(check['ok']))}] {check['check']}: "
                f"{check['message']}"
                for check in item["checks"]
            )
        ),
    )
    return 0


def _validate_result(pack_name: str, checks: List[Dict[str, Any]]) -> Dict[str, Any]:
    # A check with ok=None is "skipped" and does not fail validation.
    ok = all(c["ok"] is not False for c in checks)
    return {"command": "validate", "pack": pack_name, "ok": ok, "checks": checks}


def _emit_validate(result: Dict[str, Any], *, as_json: bool) -> None:
    def render(payload: Dict[str, Any]) -> str:
        lines = [f"validate {payload['pack']}: {'OK' if payload['ok'] else 'FAILED'}"]
        for check in payload["checks"]:
            if check["ok"] is None:
                glyph = "skip"
            elif check["ok"]:
                glyph = "ok  "
            else:
                glyph = "FAIL"
            lines.append(f"  [{glyph}] {check['check']}: {check['message']}")
        return "\n".join(lines)

    _emit(result, as_json=as_json, render=render)


def cmd_doctor(args: argparse.Namespace) -> int:
    """Runtime diagnostics globally or for one pack."""

    if args.pack and (
        getattr(args, "gateway_route_observation_output", None)
        or getattr(args, "gateway_route_discovery_failure_output", None)
    ):
        raise CLIUsageError(
            "gateway route discovery outputs are available only for global doctor"
        )
    if not args.pack:
        return _doctor_global(args)

    entries: List[Dict[str, Any]] = []

    # Load the pack first so we know its required/optional capabilities and budget/search.
    pack = None
    pack_error: Optional[str] = None
    try:
        pack = load_pack(args.pack, packs_root=args.packs_root)
    except PackError as exc:
        pack_error = str(exc)

    if pack is None:
        entries.append(
            {
                "ok": False,
                "step": "pack",
                "capability": args.pack,
                "message": pack_error or f"could not load pack '{args.pack}'.",
                "suggested_fix": "Check the pack id/path and that pack.yaml + workflow.json exist.",
            }
        )
        result = {"command": "doctor", "pack": args.pack, "source": args.source, "ok": False, "checks": entries}
        _emit_doctor(result, as_json=args.json)
        return 1
    # 1) Required capabilities: report declared contracts, or resolve the
    # explicitly selected provider without initiating paid inference.
    if args.provider:
        entries.extend(_doctor_provider_checks(args, pack))
        if args.provider == GATEWAY_SDK_PROVIDER:
            for task in _optional_capability_tasks(pack):
                diagnostic = gateway_sdk_doctor(
                    os.environ,
                    network_discovery=bool(args.network_discovery),
                    application=args.gateway_application,
                    timeout=args.timeout,
                    target_execution_mode=gateway_doctor_mode(args.gateway_application),
                    reviewed_application=_gateway_doctor_reviewed_application(
                        args.gateway_application
                    ),
                )
                entries.append(
                    _gateway_sdk_doctor_entry(task, diagnostic, optional=True)
                )
    else:
        entries.extend(_doctor_declared_capability_entries(pack))
        entries.extend(_doctor_declared_capability_entries(pack, optional=True))

        # 2) Source preflight through the same adapter registry used by pack diagnostics.
    entries.append(_doctor_source_adapter_check(args))

    # 3) Artifact sink writable (can create the sessions dir).
    entries.append(_doctor_artifact_sink_check(args))

    # 4) Search sink reachable (writable sessions dir is sufficient for the local sink).
    entries.append(_doctor_search_sink_check(args, pack))

    # 5) Budget configured (pack.runtime.budget).
    entries.append(_doctor_budget_check(pack))

    # 6) Secrets present.
    entries.append(_doctor_secrets_check())

    # Aggregate ok = every non-optional entry ok.
    aggregate_ok = all(
        e.get("ok", False)
        for e in entries
        if not e.get("optional")
    )
    result = {
        "command": "doctor",
        "pack": pack.pack_id,
        "source": args.source,
        "provider": args.provider,
        "ok": aggregate_ok,
        "checks": entries,
    }
    _emit_doctor(result, as_json=args.json)
    return 0 if aggregate_ok else 1


def _doctor_provider_checks(
    args: argparse.Namespace,
    pack: Any,
) -> List[Dict[str, Any]]:
    """Check an explicit provider without executing a paid capability.

    The endpoint path resolves a real LOC route for every required task.  The
    signer-backed path validates configuration but deliberately leaves
    reservation/payment to the bounded run.
    """

    refs = _required_capability_refs(pack)
    tasks = _required_capability_tasks(pack)
    if args.provider == ENDPOINT_PROVIDER:
        try:
            provider = create_endpoint_modules_provider()
            catalog = provider.discover()
        except Exception as exc:  # noqa: BLE001 - doctor reports configuration/discovery
            return [
                {
                    "ok": False,
                    "step": task,
                    "capability": task,
                    "message": f"endpoint discovery failed: {exc}",
                    "suggested_fix": (
                        "Check LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY and the endpoint URL, "
                        "then re-run doctor with --provider endpoint."
                    ),
                }
                for task in tasks
            ]

        entries: List[Dict[str, Any]] = []
        for ref, task in zip(refs, tasks):
            try:
                binding_kind = str(getattr(ref, "binding", "broker"))
                if binding_kind == "provider":
                    capability = str(
                        getattr(ref, "provider_capability", None) or ""
                    )
                    interaction_mode = getattr(ref, "interaction_mode", None)
                    declared_offering = getattr(ref, "offering", None)
                    if task == "vision.screen_understanding":
                        offering = provider.choose_image_understanding(
                            capability=capability or None,
                            offering=declared_offering,
                        )
                    elif not capability:
                        raise ValueError(
                            f"provider-bound capability {task!r} has no provider_capability"
                        )
                    else:
                        offering = catalog.find(
                            capability=capability,
                            offering=declared_offering,
                            interaction_mode=interaction_mode,
                        )
                else:
                    capability, interaction_mode = _endpoint_contract_for_task(task)
                    if task == "vision.screen_understanding":
                        offering = provider.choose_image_understanding()
                    else:
                        offering = catalog.find(
                            capability=capability,
                            offering=None,
                            interaction_mode=interaction_mode,
                        )
                route = provider.require_route(offering)
                entries.append(
                    {
                        "ok": bool(route.get("worker_url")),
                        "step": task,
                        "capability": task,
                        "message": (
                            "LOC route resolved for "
                            f"{offering.capability}/{offering.offering}; "
                            "paid execution was not started by doctor."
                        ),
                        "suggested_fix": (
                            ""
                            if route.get("worker_url")
                            else "Retry endpoint discovery or select another configured offering."
                        ),
                    }
                )
            except Exception as exc:  # noqa: BLE001 - one bad route must not crash doctor
                entries.append(
                    {
                        "ok": False,
                        "step": task,
                        "capability": task,
                        "message": f"endpoint route resolution failed: {exc}",
                        "suggested_fix": (
                            f"Search for an endpoint offering matching {task!r}, "
                            "then re-run doctor."
                        ),
                    }
                )
        return entries

    try:
        diagnostic = gateway_sdk_doctor(
            os.environ,
            network_discovery=bool(args.network_discovery),
            application=args.gateway_application,
            timeout=args.timeout,
            target_execution_mode=gateway_doctor_mode(args.gateway_application),
            reviewed_application=_gateway_doctor_reviewed_application(
                args.gateway_application
            ),
        )
    except Exception as exc:  # noqa: BLE001 - stable diagnostic boundary
        diagnostic = {
            "state": "externally_blocked",
            "ok": False,
            "failure": {
                "code": "sdk_unavailable",
                "error_type": type(exc).__name__,
                "may_have_been_charged": False,
            },
            "suggested_fix": "Install the compatible gateway extra on Python 3.12+.",
            "network_discovery_performed": False,
            "logical_discovery_invocations": 0,
            "http_request_count": None,
            "application_request_performed": False,
            "paid_side_effect": False,
            "discovery": {
                "candidate_count_total": 0,
                "candidate_count_exact_application": 0,
                "candidate_count_eligible": 0,
                "candidate_count_projected": 0,
                "rejected_reason_counts": {},
                "observed_application_sha256": [],
                "normalized_execution_modes": [],
                "tied_cheapest_count": 0,
                "cheapest_unique": False,
                "candidate_identity_hashes": [],
                "logical_discovery_invocations": 0,
                "http_request_count": None,
                "selection_performed": False,
                "application_request_performed": False,
                "payment_operation_performed": False,
                "cursor_next_calls": 0,
                "call_runner_calls": 0,
            },
        }
    return [_gateway_sdk_doctor_entry(task, diagnostic) for task in tasks]


def _endpoint_contract_for_task(task: str) -> Tuple[str, str]:
    if task == "vision.screen_understanding":
        return "vision:image-understanding", "http-reqresp@v0"
    if task == "audio.transcribe.stream":
        return "openai:audio-transcriptions", "ws-realtime@v0"
    if task in {"audio.transcribe.file", "audio.transcribe.batch"}:
        return "openai:audio-transcriptions", "http-reqresp@v0"
    if task in {"text.complete", "chat.completions"}:
        return "openai:chat-completions", "http-reqresp@v0"
    raise ValueError(f"task {task!r} has no endpoint capability contract")


def _gateway_sdk_doctor_entry(
    task: str,
    diagnostic: Mapping[str, Any],
    *,
    optional: bool = False,
) -> Dict[str, Any]:
    state = str(diagnostic.get("state") or "externally_blocked")
    return {
        "ok": bool(diagnostic.get("ok")),
        "step": task,
        "capability": task,
        "provider": GATEWAY_SDK_PROVIDER,
        "state": state,
        "optional": optional,
        "message": (
            f"gateway_sdk diagnostic state is {state}; "
            "doctor performed no application or paid operation."
        ),
        "suggested_fix": str(diagnostic.get("suggested_fix") or ""),
        "diagnostic": dict(diagnostic),
    }


def _gateway_doctor_reviewed_application(application: Any) -> str:
    """Expose an application identity only when an installed profile reviews it."""

    requested = str(application or "").strip()
    if requested == GATEWAY_M5_REVIEWED_APPLICATION:
        return GATEWAY_M5_REVIEWED_APPLICATION
    bundle = capability_bundle_for_application(requested) if requested else None
    if bundle is not None:
        profile = next(
            (item for item in bundle.profiles if item.app == requested),
            None,
        )
        if profile is not None and profile.supports_provider(GATEWAY_SDK_PROVIDER):
            return requested
    # Preserve hash-only diagnostics for arbitrary, unreviewed app names.
    return GATEWAY_M5_REVIEWED_APPLICATION


def _doctor_global(args: argparse.Namespace) -> int:
    """Inspect the local agent environment without selecting or probing a pack."""

    if args.provider == GATEWAY_SDK_PROVIDER:
        observation_output = getattr(
            args, "gateway_route_observation_output", None
        )
        failure_output = getattr(
            args, "gateway_route_discovery_failure_output", None
        )
        if failure_output and not observation_output:
            raise CLIUsageError(
                "--gateway-route-discovery-failure-output requires "
                "--gateway-route-observation-output"
            )
        if observation_output and (
            not args.network_discovery or not args.gateway_application
        ):
            raise CLIUsageError(
                "--gateway-route-observation-output requires --network-discovery "
                "and --gateway-application"
            )
        if observation_output and failure_output and (
            Path(observation_output).resolve() == Path(failure_output).resolve()
        ):
            raise CLIUsageError(
                "route observation and discovery failure outputs must be distinct"
            )
        diagnostic = gateway_sdk_doctor(
            os.environ,
            network_discovery=bool(args.network_discovery),
            application=args.gateway_application,
            timeout=args.timeout,
            target_execution_mode=gateway_doctor_mode(args.gateway_application),
            reviewed_application=_gateway_doctor_reviewed_application(
                args.gateway_application
            ),
        )
        if observation_output:
            observation_path = Path(observation_output)
            failure_path = (
                Path(failure_output)
                if failure_output
                else Path(str(observation_path) + ".failure.json")
            )
            discovery = diagnostic.get("discovery")
            observation = (
                discovery.get("route_observation")
                if isinstance(discovery, Mapping)
                else None
            )
            if not isinstance(observation, Mapping):
                failure = _gateway_route_discovery_failure_document(
                    diagnostic,
                    requested_application=args.gateway_application,
                )
                try:
                    _write_gateway_route_discovery_failure(
                        observation_path, failure_path, failure
                    )
                except FiniteWorkflowError as exc:
                    write_failure = _gateway_route_discovery_failure_document(
                        diagnostic,
                        requested_application=args.gateway_application,
                        failure_code=exc.code,
                        failure_stage="artifact_write",
                    )
                    raise FiniteWorkflowError(
                        exc.code,
                        exc.summary,
                        route_discovery_failure=write_failure,
                    ) from None
                raise FiniteWorkflowError(
                    str(failure["failure_code"]),
                    "doctor did not produce one deterministically selected exact minimum-price route observation",
                    route_discovery_failure=failure,
                )
            try:
                _write_gateway_route_observation(
                    observation_path, observation, diagnostic
                )
                _remove_stale_gateway_route_failure(
                    observation_path, failure_path
                )
            except FiniteWorkflowError as exc:
                failure = _gateway_route_discovery_failure_document(
                    diagnostic,
                    requested_application=args.gateway_application,
                    failure_code=exc.code,
                    failure_stage="artifact_write",
                )
                raise FiniteWorkflowError(
                    exc.code,
                    exc.summary,
                    route_discovery_failure=failure,
                ) from None
        payload = {
            "command": "doctor",
            "scope": "provider",
            "provider": GATEWAY_SDK_PROVIDER,
            "state": diagnostic["state"],
            "ok": bool(diagnostic["ok"]),
            "gateway_sdk": diagnostic,
        }
        _emit(
            payload,
            as_json=args.json,
            render=lambda item: (
                f"doctor gateway_sdk: {item['state']} "
                f"({'OK' if item['ok'] else 'BLOCKED'})"
            ),
        )
        return 0 if payload["ok"] else 1

    if (
        getattr(args, "gateway_route_observation_output", None)
        or getattr(args, "gateway_route_discovery_failure_output", None)
    ):
        raise CLIUsageError(
            "gateway route discovery outputs require --provider gateway_sdk"
        )

    registry = default_registry(mediamtx_binary_path=args.mediamtx_binary)
    ingest = registry.doctor().as_dict()
    template_dirs = (Path.home() / ".config" / "livepeer-agent-media" / "ingest",)
    templates: List[Dict[str, Any]] = []
    for directory in template_dirs:
        if not directory.is_dir():
            continue
        for path in sorted((*directory.glob("*.yaml"), *directory.glob("*.yml"))):
            try:
                from .ingest import load_template_adapter

                adapter = load_template_adapter(path)
                templates.append(
                    {
                        "path": str(path),
                        "adapter_id": adapter.adapter_id,
                        "ok": True,
                        "error": None,
                    }
                )
            except Exception as exc:  # noqa: BLE001 - report every template
                templates.append(
                    {
                        "path": str(path),
                        "adapter_id": None,
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    provider_auth = {
        ENDPOINT_PROVIDER: {
            "configured": bool(os.environ.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")),
            "required": "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
        },
        GATEWAY_SDK_PROVIDER: {
            "configured": gateway_sdk_doctor(os.environ)["state"]
            == "configured_unverified",
            "preferred": "LIVEPEER_GATEWAY_TOKEN",
            "decomposed": (
                "LIVEPEER_GATEWAY_SIGNER_URL and "
                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON"
            ),
        },
    }
    binaries = {
        name: {"ok": bool(path := shutil.which(name)), "path": path}
        for name in ("ffmpeg", "ffprobe")
    }
    registry = build_capability_registry(runners_path=None)
    capability_tasks = sorted(
        {
            task
            for entry in registry.entries
            for task in getattr(entry, "tasks", ())
            if str(task).strip()
        }
    )
    capabilities = {"ok": True, "tasks": capability_tasks, "error": None}
    sink = _doctor_artifact_sink_check(args)
    ok = (
        all(item["ok"] for item in binaries.values())
        and capabilities["ok"]
        and sink["ok"]
        and all(item["ok"] for item in templates)
    )
    payload = {
        "command": "doctor",
        "scope": "global",
        "ok": ok,
        "binaries": binaries,
        "ingest": ingest,
        "ingest_templates": templates,
        "provider_auth": provider_auth,
        "capabilities": capabilities,
        "artifact_sink": sink,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"doctor global: {'OK' if item['ok'] else 'FAILED'}\n"
            f"  capabilities: {len(item['capabilities']['tasks'])} declared tasks\n"
            f"  ingest adapters: {len(item['ingest'].get('adapters', []))}\n"
            f"  templates: {len(item['ingest_templates'])}"
        ),
    )
    return 0 if ok else 1


def _write_gateway_route_observation(
    path: Path,
    observation: Mapping[str, Any],
    diagnostic: Mapping[str, Any],
) -> None:
    document = {
        "schema_version": GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION,
        "producer": GATEWAY_ROUTE_DISCOVERY_PRODUCER,
        "route_observation": dict(observation),
        "logical_discovery_invocations": diagnostic.get(
            "logical_discovery_invocations"
        ),
        "http_request_count": diagnostic.get("http_request_count"),
        "application_request_performed": diagnostic.get(
            "application_request_performed"
        ),
        "paid_side_effect": diagnostic.get("paid_side_effect"),
    }
    # Round-trip through the strict consumer before publication.
    temporary = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        load_gateway_route_observation(temporary)
        temporary.replace(path)
    except FiniteWorkflowError:
        _unlink_route_artifact(temporary)
        raise FiniteWorkflowError(
            "route_observation_invalid",
            "route observation failed strict validation",
        ) from None
    except (TypeError, ValueError):
        _unlink_route_artifact(temporary)
        raise FiniteWorkflowError(
            "route_observation_invalid",
            "route observation failed strict validation",
        ) from None
    except OSError:
        _unlink_route_artifact(temporary)
        raise FiniteWorkflowError(
            "route_observation_write_failed",
            "route observation could not be written atomically",
        ) from None


def _gateway_route_discovery_failure_document(
    diagnostic: Mapping[str, Any],
    *,
    requested_application: Any,
    failure_code: str | None = None,
    failure_stage: str | None = None,
) -> Mapping[str, Any]:
    discovery = diagnostic.get("discovery")
    safe = dict(discovery) if isinstance(discovery, Mapping) else {}
    underlying = diagnostic.get("failure")
    underlying_code = (
        underlying.get("code") if isinstance(underlying, Mapping) else None
    )
    code = str(failure_code or underlying_code or safe.get("failure_code") or "route_observation_unavailable")
    stage = failure_stage or str(safe.get("failure_stage") or "")
    if not stage:
        if code == "discovery_unavailable":
            stage = "runner_selector"
        elif code in {"no_compatible_runner", "application_not_reviewed"}:
            stage = "candidate_filter"
        elif code in {"mixed_candidate_price_contract", "ambiguous_cheapest_candidate"}:
            stage = "price_comparison"
        elif code.startswith("candidate_"):
            stage = "candidate_projection"
        else:
            stage = "configuration"
    document: dict[str, Any] = {
        "schema_version": GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION,
        "producer": GATEWAY_ROUTE_DISCOVERY_PRODUCER,
        "failure_code": code,
        "failure_stage": stage,
        "logical_discovery_invocations": _safe_nonnegative_count(
            safe.get(
                "logical_discovery_invocations",
                diagnostic.get("logical_discovery_invocations"),
            ),
            maximum=1,
        ),
        "http_request_count": (
            safe.get("http_request_count")
            if type(safe.get("http_request_count")) is int
            and safe.get("http_request_count") >= 0
            else None
        ),
        "candidate_count_total": _safe_nonnegative_count(safe.get("candidate_count_total")),
        "candidate_count_exact_application": _safe_nonnegative_count(
            safe.get("candidate_count_exact_application")
        ),
        "candidate_count_eligible": _safe_nonnegative_count(
            safe.get("candidate_count_eligible")
        ),
        "candidate_count_projected": _safe_nonnegative_count(
            safe.get("candidate_count_projected")
        ),
        "rejected_reason_counts": dict(safe.get("rejected_reason_counts") or {}),
        "observed_application_sha256": list(
            safe.get("observed_application_sha256") or []
        ),
        "normalized_execution_modes": list(
            safe.get("normalized_execution_modes") or []
        ),
        "tied_cheapest_count": _safe_nonnegative_count(
            safe.get("tied_cheapest_count")
        ),
        "cheapest_unique": safe.get("cheapest_unique") is True,
        "candidate_identity_hashes": list(
            safe.get("candidate_identity_hashes") or []
        ),
        "selection_performed": False,
        "application_request_performed": False,
        "payment_operation_performed": False,
        "cursor_next_calls": 0,
        "call_runner_calls": 0,
    }
    captured_at = safe.get("captured_at")
    if isinstance(captured_at, str):
        document["captured_at"] = captured_at
    if requested_application == GATEWAY_M5_REVIEWED_APPLICATION:
        document["reviewed_application"] = GATEWAY_M5_REVIEWED_APPLICATION
    if "price_dimension_set" in safe:
        document["price_dimension_set"] = list(safe["price_dimension_set"])
    return validate_gateway_route_discovery_failure(document)


def _safe_nonnegative_count(value: Any, *, maximum: int | None = None) -> int:
    if type(value) is not int or value < 0 or (maximum is not None and value > maximum):
        return 0
    return value


def _write_gateway_route_discovery_failure(
    observation_path: Path,
    failure_path: Path,
    failure: Mapping[str, Any],
) -> None:
    validated = validate_gateway_route_discovery_failure(failure)
    observation_temporary = observation_path.with_name(observation_path.name + ".tmp")
    failure_temporary = failure_path.with_name(failure_path.name + ".tmp")
    try:
        _unlink_route_artifact(observation_path)
        _unlink_route_artifact(observation_temporary)
        failure_path.parent.mkdir(parents=True, exist_ok=True)
        failure_temporary.write_text(
            json.dumps(validated, indent=2, sort_keys=True, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        reparsed = json.loads(failure_temporary.read_text(encoding="utf-8"))
        validate_gateway_route_discovery_failure(reparsed)
        failure_temporary.replace(failure_path)
    except (OSError, json.JSONDecodeError):
        _unlink_route_artifact(failure_temporary)
        _unlink_route_artifact(observation_temporary)
        _unlink_route_artifact(observation_path)
        raise FiniteWorkflowError(
            "route_observation_write_failed",
            "route discovery failure could not be written atomically",
        ) from None
    except (TypeError, ValueError):
        _unlink_route_artifact(failure_temporary)
        _unlink_route_artifact(observation_temporary)
        _unlink_route_artifact(observation_path)
        raise FiniteWorkflowError(
            "route_observation_invalid",
            "route discovery failure failed strict validation",
        ) from None


def _remove_stale_gateway_route_failure(
    observation_path: Path, failure_path: Path
) -> None:
    failure_temporary = failure_path.with_name(failure_path.name + ".tmp")
    try:
        _unlink_route_artifact(failure_temporary)
        _unlink_route_artifact(failure_path)
    except FiniteWorkflowError:
        _unlink_route_artifact(observation_path)
        _unlink_route_artifact(observation_path.with_name(observation_path.name + ".tmp"))
        raise


def _unlink_route_artifact(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        raise FiniteWorkflowError(
            "route_observation_write_failed",
            "route discovery artifacts could not be updated atomically",
        ) from None


def _doctor_source_adapter_check(args: argparse.Namespace) -> Dict[str, Any]:
    """Preflight ``--source`` through the runtime-owned source registry."""

    registry = default_registry(
        mediamtx_binary_path=getattr(args, "mediamtx_binary", None),
    )
    rows = list(registry.preflight(args.source))
    passing = [row for row in rows if row.get("ok") is True]
    selected = passing[0] if passing else (rows[0] if rows else {})
    actions = list(selected.get("actions") or [])
    if passing:
        return {
            "ok": True,
            "step": "source",
            "capability": f"media.source.{selected.get('adapter_id', 'unknown')}",
            "message": (
                f"Source resolved by adapter {selected.get('adapter_id')} "
                f"(tier {selected.get('tier', 'unknown')})."
            ),
            "suggested_fix": "",
            "adapter": selected,
        }
    message = (
        str(selected.get("error") or "no source adapter passed preflight")
        if rows
        else f"no source adapter matches {args.source!r}"
    )
    error_code = source_error_code_from_preflight(rows)
    entry = {
        "ok": False,
        "step": "source",
        "capability": f"media.source.{selected.get('adapter_id', 'unresolved')}",
        "message": message,
        "suggested_fix": source_error_suggested_fix(
            error_code,
            actions=actions,
            fallback="Check the URI and adapter requirements.",
        ),
        "adapter": selected or None,
    }
    entry["error_code"] = error_code
    return entry


def cmd_resolve_source(args: argparse.Namespace) -> int:
    """Preflight or normalize a source URI without owning pipeline execution."""

    if not args.materialize and (
        args.max_download_bytes is not None or args.max_duration_seconds is not None
    ):
        raise CLIUsageError(
            "--max-download-bytes and --max-duration-seconds require --materialize"
        )
    registry = default_registry(mediamtx_binary_path=args.mediamtx_binary)
    preflight = list(registry.preflight(args.source))
    public_source = str(_stream_source_identity(args.source)["reference"])
    payload: Dict[str, Any] = {
        "command": "resolve-source",
        "source": public_source,
        "ok": False,
        "preflight": preflight,
        "plan": None,
        "lifecycle": {
            "started": False,
            "stopped": False,
            "retained": False,
        },
        "error": None,
        "error_code": None,
        "suggested_fix": "",
    }
    passing = [row for row in preflight if row.get("ok") is True]
    if args.preflight_only:
        payload["ok"] = bool(passing)
        if not passing:
            payload["error"] = "no matching source adapter passed preflight"
            payload["error_code"] = source_error_code_from_preflight(preflight)
            actions = [
                action
                for row in preflight
                for action in (row.get("actions") or [])
            ]
            payload["suggested_fix"] = source_error_suggested_fix(
                str(payload["error_code"] or "source_resolution_failed"),
                actions=actions,
            )
        _emit_resolve_source(payload, as_json=args.json)
        return 0 if payload["ok"] else 1

    session_dir = Path(args.session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    resolved = None
    try:
        source_policy = (
            MediaSelectionPolicy(
                mode="finite",
                require_video=True,
                allow_download=True,
                max_download_bytes=args.max_download_bytes,
                max_duration_seconds=args.max_duration_seconds,
            )
            if args.materialize
            else None
        )
        resolved = registry.resolve_source(
            args.source,
            session_id=args.session_id,
            session_dir=session_dir,
            source_policy=source_policy,
        )
        payload["plan"] = _public_source_plan_dict(resolved.plan.as_dict())
        payload["lifecycle"]["started"] = True
        if _should_retain_materialized_source(args, resolved.plan.as_dict()):
            payload["lifecycle"]["retained"] = True
            resolved = None
        payload["ok"] = True
    except Exception as exc:  # noqa: BLE001 - stable diagnostic envelope
        payload["error_code"] = source_error_code(exc)
        payload["error"] = _public_resolve_source_error(
            exc,
            raw_source=args.source,
            public_source=public_source,
        )
        actions = [
            action
            for row in preflight
            for action in (row.get("actions") or [])
        ]
        payload["suggested_fix"] = source_error_suggested_fix(
            str(payload["error_code"]),
            actions=actions,
            materialize=bool(args.materialize),
        )
    finally:
        if resolved is not None:
            resolved.stop()
            payload["lifecycle"]["stopped"] = True
    _emit_resolve_source(payload, as_json=args.json)
    return 0 if payload["ok"] else 1


def _should_retain_materialized_source(
    args: argparse.Namespace,
    plan: Mapping[str, Any],
) -> bool:
    if not bool(getattr(args, "materialize", False)):
        return False
    if plan.get("adapter_id") != "platform-url":
        return False
    metadata = plan.get("metadata")
    if not isinstance(metadata, Mapping):
        return False
    resolution = metadata.get("platform_resolution")
    return isinstance(resolution, Mapping) and resolution.get("mode") == "finite"


_SOURCE_PLAN_URI_KEYS = {
    "control_uri",
    "publish_uri",
    "source_uri",
    "uri",
    "video_uri",
}


def _public_source_reference(value: Any) -> str:
    return str(_stream_source_identity(value)["reference"])


def _public_source_plan_dict(value: Any, *, key: Optional[str] = None) -> Any:
    if isinstance(value, Mapping):
        return {
            str(item_key): _public_source_plan_dict(item_value, key=str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_public_source_plan_dict(item) for item in value]
    if isinstance(value, tuple):
        return [_public_source_plan_dict(item) for item in value]
    if key in _SOURCE_PLAN_URI_KEYS and isinstance(value, str):
        return _public_source_reference(value)
    return value


def _public_resolve_source_error(
    exc: Exception,
    *,
    raw_source: Any,
    public_source: str,
) -> str:
    raw = str(raw_source)
    message = str(exc)
    if raw:
        message = message.replace(repr(raw), repr(public_source))
        message = message.replace(raw, public_source)
    return f"{type(exc).__name__}: {message}"


def _emit_resolve_source(result: Dict[str, Any], *, as_json: bool) -> None:
    def render(payload: Dict[str, Any]) -> str:
        if payload["ok"]:
            plan = payload.get("plan") or {}
            adapter = plan.get("adapter_id") or (
                next(
                    (
                        row.get("adapter_id")
                        for row in payload.get("preflight", [])
                        if row.get("ok") is True
                    ),
                    "unknown",
                )
            )
            return f"resolve-source {payload['source']}: OK ({adapter})"
        detail = payload.get("error") or "preflight failed"
        fix = payload.get("suggested_fix")
        return (
            f"resolve-source {payload['source']}: FAILED\n  {detail}"
            + (f"\n  fix: {fix}" if fix else "")
        )

    _emit(result, as_json=as_json, render=render)


def _doctor_artifact_sink_check(args: argparse.Namespace) -> Dict[str, Any]:
    """Check the artifact sink is writable by creating the sessions root directory."""

    sessions_root = Path(args.sessions_root)
    try:
        sessions_root.mkdir(parents=True, exist_ok=True)
        probe = sessions_root / ".doctor_write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return {
            "ok": True,
            "step": "artifacts",
            "capability": "artifact.sink.local",
            "message": f"Artifact sink is writable at {sessions_root}.",
            "suggested_fix": "",
        }
    except OSError as exc:
        return {
            "ok": False,
            "step": "artifacts",
            "capability": "artifact.sink.local",
            "message": f"Artifact sink not writable at {sessions_root}: {exc}",
            "suggested_fix": "Ensure the sessions directory is writable or pass --sessions-root.",
        }


def _doctor_search_sink_check(args: argparse.Namespace, pack: Any) -> Dict[str, Any]:
    """Check the search sink: enabled in the pack and the local sink dir is writable."""

    search = getattr(getattr(pack, "manifest", None), "search", None)
    enabled = bool(getattr(search, "enabled", False))
    if not enabled:
        return {
            "ok": True,
            "step": "search",
            "capability": "search.index.local",
            "message": "Search indexing is disabled for this pack (nothing to check).",
            "suggested_fix": "",
            "optional": True,
        }
    sessions_root = Path(args.sessions_root)
    try:
        sessions_root.mkdir(parents=True, exist_ok=True)
        return {
            "ok": True,
            "step": "search",
            "capability": "search.index.local",
            "message": f"Search sink is writable (local) under {sessions_root}.",
            "suggested_fix": "",
        }
    except OSError as exc:
        return {
            "ok": False,
            "step": "search",
            "capability": "search.index.local",
            "message": f"Search sink not writable under {sessions_root}: {exc}",
            "suggested_fix": "Ensure the sessions directory is writable or pass --sessions-root.",
        }


def _doctor_budget_check(pack: Any) -> Dict[str, Any]:
    """Check a budget/stop policy is configured for the pack's runtime."""

    runtime = getattr(getattr(pack, "manifest", None), "runtime", None)
    bounded = bool(getattr(runtime, "bounded", True)) if runtime is not None else True
    budget = getattr(runtime, "budget", None) if runtime is not None else None
    max_cost = getattr(budget, "max_cost_usd", None) if budget is not None else None
    max_gpu = getattr(budget, "max_gpu_seconds", None) if budget is not None else None
    max_duration = getattr(runtime, "max_duration_seconds", None) if runtime is not None else None

    has_stop_policy = bool(max_cost or max_gpu or max_duration)
    if bounded or has_stop_policy:
        bits = []
        if max_duration:
            bits.append(f"max_duration={max_duration}s")
        if max_cost:
            bits.append(f"max_cost=${max_cost}")
        if max_gpu:
            bits.append(f"max_gpu={max_gpu}s")
        detail = ", ".join(bits) if bits else ("bounded" if bounded else "")
        return {
            "ok": True,
            "step": "budget",
            "capability": "runtime.budget",
            "message": f"Budget policy configured ({detail or 'bounded session'}).",
            "suggested_fix": "",
        }
    return {
        "ok": False,
        "step": "budget",
        "capability": "runtime.budget",
        "message": "Unbounded session with no stop policy (max_cost/max_gpu/max_duration).",
        "suggested_fix": (
            "Set runtime.bounded: true or a budget (max_cost_usd / max_gpu_seconds) or "
            "max_duration_seconds in pack.yaml."
        ),
    }


def _doctor_secrets_check() -> Dict[str, Any]:
    """Report on optional API-key secrets used by the runner clients.

    Secrets are optional for the local/remote-runner path (the runners are consumed by URL),
    so a missing key is reported as ``ok`` with a note rather than a hard failure.
    """

    import os

    present = [
        name
        for name in ("ROBOFLOW_API_KEY", "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
        if os.environ.get(name)
    ]
    return {
        "ok": True,
        "step": "secrets",
        "capability": "secrets",
        "message": (
            f"Secrets present: {', '.join(present)}."
            if present
            else "No API-key secrets set (not required for URL-bound remote runners)."
        ),
        "suggested_fix": "",
    }


def _emit_doctor(result: Dict[str, Any], *, as_json: bool) -> None:
    def render(payload: Dict[str, Any]) -> str:
        header = f"doctor {payload['pack']} (source={payload['source']}): " + (
            "OK" if payload["ok"] else "FAILED"
        )
        lines = [header]
        for check in payload["checks"]:
            glyph = _status_glyph(bool(check.get("ok")))
            opt = " (optional)" if check.get("optional") else ""
            lines.append(f"  [{glyph}] {check.get('step')}{opt}: {check.get('message')}")
            fix = check.get("suggested_fix")
            if not check.get("ok") and fix:
                lines.append(f"         fix: {fix}")
        return "\n".join(lines)

    _emit(result, as_json=as_json, render=render)


# ======================================================================================
# run
# ======================================================================================


def _default_session_dir(sessions_root: str, session_hint: Optional[str]) -> Path:
    """Choose a default session directory under ``sessions_root``.

    Uses a UTC timestamp; the runtime assigns the real ``session_id`` and writes status
    inside this directory. ``session_hint`` (if given) is used verbatim as the leaf name.
    """

    leaf = session_hint or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return Path(sessions_root) / leaf


_RESERVED_PACK_INPUTS = {
    "source",
    "provider",
    "duration",
    "duration_seconds",
    "max_fps",
    "max_cost_usd",
    "audio_max_total_units",
    "session_id",
    "capabilities",
    "capability_bindings",
}


def _parse_pack_input_overrides(
    pack: Any,
    entries: Sequence[str],
) -> Dict[str, Any]:
    """Parse repeatable declared ``--input KEY=JSON_VALUE`` overrides."""

    declarations = dict(getattr(pack.manifest, "inputs", None) or {})
    overrides: Dict[str, Any] = {}
    for entry in entries:
        key, separator, raw = str(entry).partition("=")
        key = key.strip()
        if not separator or not key or not raw.strip():
            raise ValueError("--input must use KEY=JSON_VALUE")
        if key in _RESERVED_PACK_INPUTS:
            raise ValueError(
                f"pack input {key!r} is reserved; use its dedicated CLI option"
            )
        if key not in declarations:
            available = ", ".join(
                sorted(name for name in declarations if name not in _RESERVED_PACK_INPUTS)
            )
            raise ValueError(
                f"pack does not declare input {key!r}; available: {available or 'none'}"
            )
        if key in overrides:
            raise ValueError(f"pack input {key!r} was provided more than once")
        declaration = declarations[key]
        declared_type = str(getattr(declaration, "type", None) or "").lower()
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            if declared_type == "string":
                value = raw
            else:
                raise ValueError(
                    f"pack input {key!r} requires a valid JSON {declared_type or 'scalar'}"
                ) from None
        if isinstance(value, (dict, list)) or value is None:
            raise ValueError(f"pack input {key!r} must be a non-null JSON scalar")
        valid = (
            declared_type in ("", "any")
            or (declared_type == "string" and isinstance(value, str))
            or (
                declared_type == "integer"
                and isinstance(value, int)
                and not isinstance(value, bool)
            )
            or (
                declared_type == "number"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            )
            or (declared_type == "boolean" and isinstance(value, bool))
        )
        if not valid:
            raise ValueError(
                f"pack input {key!r} must match declared type {declared_type!r}"
            )
        overrides[key] = value
    return overrides


def _pack_workflow_input_entries(pack: Any, entries: Sequence[str]) -> Tuple[str, ...]:
    """Resolve pack manifest defaults into stock workflow input entries."""

    workflow_inputs = {
        str(item.get("name")): item
        for item in (pack.workflow.get("inputs", []) or [])
        if isinstance(item, Mapping) and item.get("name")
    }
    supplied: set[str] = set()
    explicit: list[str] = []
    for entry in entries:
        key, separator, raw = str(entry).partition("=")
        key = key.strip()
        if not separator or not key or not raw.strip():
            raise ValueError("--input must use KEY=JSON_VALUE")
        if key in supplied:
            raise ValueError(f"workflow input {key!r} was provided more than once")
        supplied.add(key)
        explicit.append(str(entry))

    defaults: list[str] = []
    for name, declaration in dict(getattr(pack.manifest, "inputs", None) or {}).items():
        if name in supplied or name not in workflow_inputs:
            continue
        default = getattr(declaration, "default", None)
        if default is not None:
            defaults.append(f"{name}={json.dumps(default, sort_keys=True)}")
    return tuple((*defaults, *explicit))


def cmd_run(args: argparse.Namespace) -> int:
    """Run a workflow or pack through the generic stock Roboflow executor."""

    if getattr(args, "workflow", None):
        return _cmd_run_workflow(args)
    if not getattr(args, "pack", None):
        raise CLIUsageError("run requires a pack or --workflow PATH")

    try:
        pack = load_pack(args.pack, packs_root=args.packs_root)
    except PackError as exc:
        _emit(
            {"command": args.command, "pack": args.pack, "ok": False, "error": str(exc)},
            as_json=args.json,
            render=lambda p: f"run {p['pack']}: FAILED to load pack: {p['error']}",
        )
        return 1
    input_entries = _pack_workflow_input_entries(pack, args.input)
    try:
        result = run_workflow(
            pack.workflow,
            input_entries=input_entries,
            provider=args.provider,
            max_price_wei=args.max_price_wei,
            timeout_seconds=args.timeout_seconds,
            **(
                {"allow_unpriced_gateway_spend": True}
                if args.allow_unpriced_gateway_spend
                else {}
            ),
        )
    except AgentInputRequired as exc:
        return _emit_agent_input_required(
            args,
            exc,
            {
                "source": {"kind": "pack", "pack": pack.pack_id},
                "workflow": pack.workflow,
                "workflow_path": str(pack.workflow_path),
                "input_entries": list(input_entries),
                "provider": args.provider,
                "max_price_wei": args.max_price_wei,
                "allow_unpriced_gateway_spend": bool(args.allow_unpriced_gateway_spend),
                "timeout_seconds": args.timeout_seconds,
            },
        )
    payload = {
        "command": args.command,
        "pack": pack.pack_id,
        "workflow": str(pack.workflow_path),
        "provider": args.provider if result.contains_livepeer_blocks else None,
        "allow_unpriced_gateway_spend": (
            args.allow_unpriced_gateway_spend if result.contains_livepeer_blocks else False
        ),
        "ok": True,
        "state": "completed",
        "outputs": list(result.outputs),
        "contains_livepeer_blocks": result.contains_livepeer_blocks,
        "workflow_sha256": result.workflow_sha256,
        "inputs_sha256": result.inputs_sha256,
    }
    _emit(payload, as_json=args.json, render=_render_run)
    return 0


def _cmd_run_workflow(args: argparse.Namespace) -> int:
    if args.pack:
        raise CLIUsageError("run accepts either PACK or --workflow PATH, not both")
    if getattr(args, "source", "auto") != "auto" or getattr(args, "duration", None) is not None:
        raise CLIUsageError(
            "workflow execution does not accept --source or --duration"
        )
    workflow = load_workflow_json(Path(args.workflow))
    if (
        workflow_contains_livepeer_block(workflow)
        and args.provider == GATEWAY_SDK_PROVIDER
    ):
        if getattr(args, "max_cost_usd", None) is not None:
            raise FiniteWorkflowError(
                "gateway_usd_ceiling_unsupported",
                "gateway_sdk accepts --max-price-wei for native spend ceilings; "
                "--max-cost-usd is unsupported",
            )
    input_entries = getattr(args, "input", []) or []
    try:
        result = run_workflow(
            workflow,
            input_entries=input_entries,
            provider=args.provider,
            max_price_wei=args.max_price_wei,
            timeout_seconds=args.timeout_seconds,
            **(
                {"allow_unpriced_gateway_spend": True}
                if args.allow_unpriced_gateway_spend
                else {}
            ),
        )
    except AgentInputRequired as exc:
        return _emit_agent_input_required(
            args,
            exc,
            {
                "source": {"kind": "workflow"},
                "workflow": workflow,
                "workflow_path": str(Path(args.workflow)),
                "input_entries": list(input_entries),
                "provider": args.provider,
                "max_price_wei": args.max_price_wei,
                "allow_unpriced_gateway_spend": bool(args.allow_unpriced_gateway_spend),
                "timeout_seconds": args.timeout_seconds,
            },
        )
    payload = {
        "command": "run",
        "workflow": str(Path(args.workflow)),
        "provider": args.provider if result.contains_livepeer_blocks else None,
        "allow_unpriced_gateway_spend": (
            args.allow_unpriced_gateway_spend if result.contains_livepeer_blocks else False
        ),
        "ok": True,
        "state": "completed",
        "outputs": list(result.outputs),
        "contains_livepeer_blocks": result.contains_livepeer_blocks,
        "workflow_sha256": result.workflow_sha256,
        "inputs_sha256": result.inputs_sha256,
    }
    _emit(payload, as_json=args.json, render=_render_workflow_run)
    return 0


def execute_livepeer_capability(
    driver: Any,
    inputs: Mapping[str, Any],
    *,
    provider: str | None,
    max_price_wei: str | int | None = None,
    allow_unpriced_gateway_spend: bool = False,
    timeout_seconds: str | int | float | None = None,
) -> Mapping[str, Any]:
    """Run a direct CLI capability through the shared CLI runtime helper."""

    runtime = create_cli_livepeer_runtime(
        provider=provider,
        max_price_wei=max_price_wei,
        allow_unpriced_gateway_spend=allow_unpriced_gateway_spend,
        timeout_seconds=timeout_seconds,
        execution_mode="finite",
    )
    try:
        return run_async_sync(runtime.execute(driver, inputs))
    finally:
        close_runtime_sync(runtime)


# ======================================================================================
# stream
# ======================================================================================


class _StreamOutputClosed(BaseException):
    """Public stdout closed by the caller, for example through ``| head``."""


class _StreamSignalState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reason: str | None = None

    def request(self, signum: int) -> None:
        try:
            signal_name = signal.Signals(signum).name
        except ValueError:  # pragma: no cover - defensive for unusual platforms
            signal_name = f"signal {signum}"
        with self._lock:
            if self._reason is None:
                self._reason = f"{signal_name} requested stock pipeline termination"
            reason = self._reason
        raise WorkflowPipelineTermination(reason)

    def reason(self) -> str | None:
        with self._lock:
            return self._reason


@contextlib.contextmanager
def _stream_json_output_boundary(as_json: bool) -> Any:
    public_stdout = sys.stdout
    if not as_json:
        yield public_stdout
        return

    previous_logging_disable = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with contextlib.redirect_stdout(sys.stderr):
            yield public_stdout
    finally:
        logging.disable(previous_logging_disable)


@contextlib.contextmanager
def _stream_signal_boundary() -> Any:
    previous_handlers: list[tuple[int, Any]] = []
    signal_state = _StreamSignalState()

    def _request_termination(signum: int, _frame: Any) -> None:
        signal_state.request(signum)

    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            previous_handlers.append((signum, signal.getsignal(signum)))
            signal.signal(signum, _request_termination)
        except (ValueError, OSError, AttributeError):
            continue
    try:
        yield signal_state
    finally:
        for signum, handler in reversed(previous_handlers):
            try:
                signal.signal(signum, handler)
            except (ValueError, OSError, AttributeError):
                continue


def cmd_stream(args: argparse.Namespace) -> int:
    """Run stock Roboflow ``InferencePipeline`` and emit prediction records."""

    prediction_sequence = 0

    with _stream_json_output_boundary(args.json) as public_stdout:
        with _stream_signal_boundary() as signal_state:
            workflow = load_workflow_json(Path(args.workflow))
            validate_public_workflow(workflow, require_stock_parser=True)

            def on_prediction(prediction: Any, video_frame: Any) -> None:
                nonlocal prediction_sequence
                prediction_sequence += 1
                if args.json:
                    _write_json_line(
                        public_stdout,
                        _stream_prediction_record(
                            sequence=prediction_sequence,
                            source=args.source,
                            prediction=prediction,
                            video_frame=video_frame,
                            secret_values=_configured_secret_values(),
                        ),
                    )
                else:
                    public_stdout.write(f"stream prediction {prediction_sequence}\n")
                    public_stdout.flush()

            result = run_workflow_pipeline(
                workflow,
                source=args.source,
                input_entries=tuple(args.input or ()),
                max_fps=args.max_fps,
                provider=args.provider,
                max_price_wei=args.max_price_wei,
                allow_unpriced_gateway_spend=bool(args.allow_unpriced_gateway_spend),
                operation_timeout_seconds=args.operation_timeout_seconds,
                on_prediction=on_prediction,
                status_update_handlers=(_stream_status_update,),
                require_local_file_source=False,
                termination_reason=signal_state.reason,
            )

            if args.json:
                _write_json_line(
                    public_stdout,
                    _stream_summary_record(
                        result=result,
                        source=args.source,
                        secret_values=_configured_secret_values(),
                    ),
                )
            else:
                public_stdout.write(
                    f"stream {args.workflow}: completed "
                    f"({result.prediction_count} prediction"
                    f"{'' if result.prediction_count == 1 else 's'})\n"
                )
                public_stdout.flush()
    return 0


def _stream_prediction_record(
    *,
    sequence: int,
    source: Any,
    prediction: Any,
    video_frame: Any,
    secret_values: Sequence[str],
) -> Mapping[str, Any]:
    record = {
        "schema_version": CLI_EVENT_SCHEMA_VERSION,
        "command": "stream",
        "ok": True,
        "record_type": "prediction",
        "sequence": sequence,
        "source": redact(_stream_source_identity(source), secret_values=secret_values),
        "frame": redact(
            _stream_frame_identity(video_frame, sequence=sequence),
            secret_values=secret_values,
        ),
        "prediction": redact(prediction, secret_values=secret_values),
    }
    return record


def _stream_summary_record(
    *,
    result: Any,
    source: Any,
    secret_values: Sequence[str],
) -> Mapping[str, Any]:
    record = {
        "schema_version": CLI_EVENT_SCHEMA_VERSION,
        "command": "stream",
        "ok": True,
        "record_type": "summary",
        "state": str(getattr(result, "state", "completed") or "completed"),
        "source": redact(_stream_source_identity(source), secret_values=secret_values),
        "prediction_count": int(result.prediction_count),
        "contains_livepeer_blocks": bool(result.contains_livepeer_blocks),
        "workflow_sha256": result.workflow_sha256,
        "inputs_sha256": result.inputs_sha256,
    }
    reason = getattr(result, "termination_reason", None)
    if reason:
        record["termination_reason"] = str(reason)
    return record


def _emit_stream_terminal_error(
    *,
    code: str,
    summary: str,
    result: Mapping[str, Any] | None = None,
) -> None:
    _write_json_line(
        sys.stdout,
        _stream_terminal_error_record(
            code=code,
            summary=summary,
            result=result,
            secret_values=_configured_secret_values(),
        ),
    )


def _stream_terminal_error_record(
    *,
    code: str,
    summary: str,
    result: Mapping[str, Any] | None,
    secret_values: Sequence[str],
) -> Mapping[str, Any]:
    return redact(
        {
            "schema_version": CLI_EVENT_SCHEMA_VERSION,
            "command": "stream",
            "ok": False,
            "record_type": "error",
            "error_code": code,
            "error": summary,
            "result": dict(result or {}),
        },
        secret_values=secret_values,
    )


def _stream_source_identity(source: Any) -> Mapping[str, Any]:
    raw = str(source)
    parsed = urlsplit(raw)
    if parsed.scheme and parsed.netloc:
        host = parsed.hostname or ""
        netloc = host
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port is not None:
            netloc = f"{host}:{port}"
        sanitized = urlunsplit(
            SplitResult(
                scheme=parsed.scheme,
                netloc=netloc,
                path=parsed.path,
                query="",
                fragment="",
            )
        )
        return {
            "kind": "url",
            "reference": sanitized,
            "identity_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        }
    path = Path(raw).expanduser() if raw else Path(raw)
    reference = str(path) if raw.startswith("~") else raw
    return {
        "kind": "reference",
        "reference": reference,
        "identity_sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    }


def _stream_frame_identity(video_frame: Any, *, sequence: int) -> Mapping[str, Any]:
    frame: dict[str, Any] = {"callback_sequence": sequence}
    if isinstance(video_frame, Mapping):
        for key in (
            "source_id",
            "frame_id",
            "frame_number",
            "frame_timestamp",
            "fps",
            "measured_fps",
            "comes_from_video_file",
        ):
            if key in video_frame:
                _stream_add_identity_value(frame, key, video_frame[key])
        return frame

    for key in (
        "source_id",
        "frame_id",
        "frame_number",
        "frame_timestamp",
        "fps",
        "measured_fps",
        "comes_from_video_file",
    ):
        try:
            value = getattr(video_frame, key)
        except Exception:
            continue
        _stream_add_identity_value(frame, key, value)
    return frame


def _stream_add_identity_value(target: dict[str, Any], key: str, value: Any) -> None:
    if hasattr(value, "isoformat") and callable(value.isoformat):
        target[key] = value.isoformat()
        return
    if value is None or isinstance(value, (str, int, bool)):
        target[key] = value
        return
    if isinstance(value, float) and math.isfinite(value):
        target[key] = value


def _stream_status_update(update: Any) -> None:
    event = _stream_update_name(update, "event_type")
    severity = _stream_update_name(update, "severity")
    if not event and not severity:
        return
    suffix = f" ({severity})" if severity else ""
    sys.stderr.write(f"stream status: {event or 'update'}{suffix}\n")
    sys.stderr.flush()


def _stream_update_name(update: Any, attribute: str) -> str:
    value = getattr(update, attribute, "")
    return str(getattr(value, "name", value or ""))


def _write_json_line(output: Any, record: Mapping[str, Any]) -> None:
    try:
        encoded = json.dumps(_json_safe_value(record), default=str, allow_nan=False)
        output.write(encoded + "\n")
        output.flush()
    except BrokenPipeError as exc:
        raise _StreamOutputClosed() from exc


def _json_safe_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    return value


def cmd_resume(args: argparse.Namespace) -> int:
    checkpoint_path = Path(args.token).expanduser()
    checkpoint = load_checkpoint(checkpoint_path)
    response = _parse_resume_input(args.input)
    request_id = str(checkpoint.get("pending_request_id") or "")
    if not request_id:
        raise FiniteWorkflowError(
            "checkpoint_invalid",
            "resume checkpoint does not contain a pending request",
        )
    responses = dict(checkpoint.get("responses") or {})
    responses[request_id] = response
    try:
        result = run_workflow(
            checkpoint["workflow"],
            input_entries=tuple(checkpoint.get("input_entries") or ()),
            provider=checkpoint.get("provider"),
            max_price_wei=checkpoint.get("max_price_wei"),
            allow_unpriced_gateway_spend=bool(
                checkpoint.get("allow_unpriced_gateway_spend")
            ),
            timeout_seconds=checkpoint.get("timeout_seconds"),
            agent_responses=responses,
            paid_call_memo=checkpoint.get("paid_call_memo") or {},
        )
    except AgentInputRequired as exc:
        updated = {
            **checkpoint,
            "responses": dict(exc.responses or responses),
            "paid_call_memo": dict(exc.paid_call_memo or {}),
        }
        return _emit_agent_input_required(args, exc, updated, checkpoint_path)
    checkpoint_path.unlink(missing_ok=True)
    payload = {
        "command": "resume",
        "workflow": str(checkpoint.get("workflow_path") or checkpoint_path),
        "ok": True,
        "state": "completed",
        "outputs": list(result.outputs),
        "contains_livepeer_blocks": result.contains_livepeer_blocks,
        "workflow_sha256": result.workflow_sha256,
        "inputs_sha256": result.inputs_sha256,
    }
    _emit(payload, as_json=args.json, render=_render_workflow_run)
    return 0


def _emit_agent_input_required(
    args: argparse.Namespace,
    exc: AgentInputRequired,
    checkpoint: Mapping[str, Any],
    checkpoint_path: Path | None = None,
) -> int:
    path = checkpoint_path or new_checkpoint_path(DEFAULT_CHECKPOINTS_ROOT)
    now = datetime.now(timezone.utc).isoformat()
    payload = {
        "schema_version": "livepeer.agent_checkpoint.v1",
        **dict(checkpoint),
        "responses": dict(exc.responses or checkpoint.get("responses") or {}),
        "paid_call_memo": dict(
            exc.paid_call_memo or checkpoint.get("paid_call_memo") or {}
        ),
        "pending_request_id": exc.request_id,
        "pending_request": dict(exc.request),
        "pending_response_schema": (
            dict(exc.response_schema) if exc.response_schema is not None else None
        ),
        "created_at": str(checkpoint.get("created_at") or now),
        "updated_at": now,
    }
    path = write_checkpoint(path, payload)
    result = {
        "status": "agent_input_required",
        "error_code": "agent_input_required",
        "request_id": exc.request_id,
        "request": dict(exc.request),
        "response_schema": exc.response_schema,
        "resume_token": str(path),
        "resume_path": str(path),
    }
    _emit(
        {
            "command": getattr(args, "command", "run"),
            "ok": False, "error": "agent input required",
            **result,
        },
        as_json=getattr(args, "json", False),
        render=lambda item: (
            f"{item['command']}: AGENT INPUT REQUIRED\n"
            f"  request_id: {item['request_id']}\n"
            f"  resume: livepeer-roboflow resume {item['resume_token']} --input JSON"
        ),
    )
    return 3


def _parse_resume_input(value: str) -> Any:
    raw = str(value or "")
    if raw.startswith("@"):
        raw = Path(raw[1:]).expanduser().read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FiniteWorkflowError(
            "resume_input_invalid",
            "resume --input requires JSON or @file containing JSON",
        ) from exc


def _render_workflow_run(payload: Dict[str, Any]) -> str:
    return (
        f"run {payload['workflow']}: {payload['state'].upper()}\n"
        f"  outputs: {len(payload['outputs'])}\n"
        f"  workflow: {payload['workflow_sha256']}"
    )


def _read_session_id(status_path: Path) -> Optional[str]:
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("session_id") if isinstance(data, dict) else None


def _render_run(payload: Dict[str, Any]) -> str:
    return (
        f"run {payload['pack']}: {payload['state'].upper()}\n"
        f"  workflow: {payload['workflow']}\n"
        f"  outputs:  {len(payload['outputs'])}\n"
        f"  sha256:   {payload['workflow_sha256']}"
    )


# ======================================================================================
# eject
# ======================================================================================


def cmd_eject(args: argparse.Namespace) -> int:
    """Eject a pack into an editable ``workflow.json`` + ``.sourcemap.json``."""

    try:
        pack = load_pack(args.pack, packs_root=args.packs_root)
    except PackError as exc:
        _emit(
            {"command": "eject", "pack": args.pack, "ok": False, "error": str(exc)},
            as_json=args.json,
            render=lambda p: f"eject {p['pack']}: FAILED: {p['error']}",
        )
        return 1

    try:
        workflow, source_map = eject_workflow(pack)
    except Exception as exc:  # noqa: BLE001
        _emit(
            {"command": "eject", "pack": pack.pack_id, "ok": False, "error": str(exc)},
            as_json=args.json,
            render=lambda p: f"eject {p['pack']}: FAILED: {p['error']}",
        )
        return 1

    output = Path(args.output) if args.output else Path(f"{pack.pack_id}-workflow.json")
    sourcemap_path = output.with_name(f"{output.stem}.sourcemap.json")

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(workflow, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    sourcemap_path.write_text(
        json.dumps(source_map, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    payload = {
        "command": "eject",
        "pack": pack.pack_id,
        "ok": True,
        "workflow_path": str(output),
        "sourcemap_path": str(sourcemap_path),
        "step_count": len(workflow.get("steps", []) or []),
        "source": source_map.get("source"),
    }

    def render(p: Dict[str, Any]) -> str:
        return (
            f"eject {p['pack']}: wrote {p['step_count']}-step workflow\n"
            f"  workflow:  {p['workflow_path']}\n"
            f"  sourcemap: {p['sourcemap_path']}  (source={p['source']})"
        )

    _emit(payload, as_json=args.json, render=render)
    return 0


# ======================================================================================
# list
# ======================================================================================


def cmd_list(args: argparse.Namespace) -> int:
    """List available workflow packs, goldens, and graph templates."""

    packs = list_packs(packs_root=args.packs_root)
    goldens = _golden_index_entries()
    templates = [
        {"name": tpl.name, "version": tpl.version, "steps": tpl.step_types()}
        for tpl in TEMPLATES.values()
    ]
    payload = {
        "command": "list",
        "packs": packs,
        "goldens": goldens,
        "templates": templates,
    }

    def render(p: Dict[str, Any]) -> str:
        lines = ["packs:"]
        if p["packs"]:
            lines += [f"  - {name}" for name in p["packs"]]
        else:
            lines.append("  (none found)")
        lines.append("goldens:")
        lines += [f"  - {entry['id']}" for entry in p["goldens"]]
        lines.append("templates:")
        for tpl in p["templates"]:
            lines.append(f"  - {tpl['name']}@{tpl['version']} ({len(tpl['steps'])} steps)")
        return "\n".join(lines)

    _emit(payload, as_json=args.json, render=render)
    return 0


# ======================================================================================
# version
# ======================================================================================


def cmd_version(args: argparse.Namespace) -> int:
    """Print the platform version."""

    payload = {
        "command": "version",
        "livepeer_roboflow": __version__,
    }

    def render(p: Dict[str, Any]) -> str:
        return f"livepeer_roboflow {p['livepeer_roboflow']}"

    _emit(payload, as_json=args.json, render=render)
    return 0


# ======================================================================================
# capability discovery / search
# ======================================================================================


def _load_catalog(
    path: Optional[str],
    *,
    offline: bool = False,
) -> Optional[Dict[str, Any]]:
    if not path:
        if offline or not os.environ.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"):
            return None
        return dict(create_endpoint_modules_provider().discover().raw)
    catalog_path = Path(path).expanduser()
    try:
        raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"could not load capability catalog {catalog_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError("capability catalog must be a JSON object")
    return raw


def _capability_registry(args: argparse.Namespace) -> Any:
    """Build discovery from Foundation first, with explicit safe fallbacks.

    This changes only catalog discovery. Execution still requires the provider
    selected by the caller; an unavailable catalog never causes endpoint work
    to fall through to ``gateway_sdk`` or vice versa.
    """

    runners_path = None
    offline = bool(getattr(args, "offline", False))
    catalog_path = getattr(args, "catalog", None)
    if catalog_path:
        registry = build_capability_registry(
            loc_catalog=_load_catalog(catalog_path, offline=True),
            runners_path=runners_path,
        )
        return CapabilityRegistry(
            registry.entries,
            discovery={
                "source": "catalog_file",
                "fallback_used": False,
                "network_used": False,
            },
        )
    if offline:
        registry = build_capability_registry(
            loc_catalog=None,
            runners_path=runners_path,
        )
        return CapabilityRegistry(
            registry.entries,
            discovery={
                "source": "local",
                "fallback_used": False,
                "network_used": False,
                "offline": True,
            },
        )

    client = FoundationDiscoveryClient.from_config(
        base_url=getattr(args, "foundation_url", None),
        timeout_seconds=getattr(args, "discovery_timeout", None),
    )
    foundation_failure: Optional[FoundationDiscoveryError] = None
    if client is not None:
        try:
            if not getattr(args, "resolve_access", False):
                feeds = client.discovery_feeds(
                    capability=getattr(args, "capability", None),
                    offering=getattr(args, "offering", None),
                )
                foundation = registry_from_foundation_discovery_feeds(feeds)
                reviewed_failure: Optional[FoundationDiscoveryError] = None
                try:
                    reviewed_response = client.search(
                        task=getattr(args, "task", None),
                        features=(
                            (getattr(args, "feature"),)
                            if getattr(args, "feature", None)
                            else ()
                        ),
                        transport=getattr(args, "transport", None),
                        access_path=getattr(args, "provider", None),
                        capability=getattr(args, "capability", None),
                        offering=getattr(args, "offering", None),
                    )
                    reviewed = registry_from_foundation(
                        reviewed_response,
                        base_url=client.base_url,
                    )
                    foundation = CapabilityRegistry(
                        (*foundation.entries, *reviewed.entries),
                        discovery={
                            **dict(foundation.discovery),
                            "reviewed_search": {
                                "attempted": True,
                                "available": True,
                                "result_count": len(reviewed.entries),
                            },
                        },
                    )
                except FoundationDiscoveryError as exc:
                    reviewed_failure = exc
                if reviewed_failure is not None:
                    foundation = CapabilityRegistry(
                        foundation.entries,
                        discovery={
                            **dict(foundation.discovery),
                            "reviewed_search": {
                                "attempted": True,
                                "available": False,
                                "fallback_used": True,
                                "fallback_reason": reviewed_failure.reason,
                            },
                        },
                    )
            else:
                response = client.search(
                    task=getattr(args, "task", None),
                    features=(
                        (getattr(args, "feature"),)
                        if getattr(args, "feature", None)
                        else ()
                    ),
                    transport=getattr(args, "transport", None),
                    access_path=getattr(args, "provider", None),
                    capability=getattr(args, "capability", None),
                    offering=getattr(args, "offering", None),
                )
                foundation = registry_from_foundation(
                    response,
                    base_url=client.base_url,
                )
            local = build_capability_registry(
                loc_catalog=None,
                runners_path=runners_path,
            )
            return CapabilityRegistry(
                (*foundation.entries, *local.entries),
                discovery=foundation.discovery,
            )
        except FoundationDiscoveryError as exc:
            foundation_failure = exc

    loc_catalog: Optional[Dict[str, Any]] = None
    loc_failure = False
    try:
        loc_catalog = _load_catalog(None, offline=False)
    except Exception:
        # Catalog reads are optional and read-only. Preserve the stable local
        # registry instead of turning a discovery outage into a CLI outage.
        loc_failure = True
    registry = build_capability_registry(
        loc_catalog=loc_catalog,
        runners_path=runners_path,
    )
    source = "loc" if loc_catalog is not None else "local"
    requested = "foundation"
    reason = (
        foundation_failure.reason
        if foundation_failure is not None
        else ("loc_unavailable" if loc_failure else "foundation_not_configured")
    )
    return CapabilityRegistry(
        registry.entries,
        discovery={
            "source": source,
            "requested_source": requested,
            "fallback_used": True,
            "fallback_reason": reason,
            "network_used": loc_catalog is not None,
        },
    )


def cmd_capabilities(args: argparse.Namespace) -> int:
    """Return the provider-neutral capability manifest."""

    registry = _capability_registry(args)
    manifest = registry.to_manifest()
    manifest = _public_capability_manifest(manifest)
    manifest = {
        **manifest,
        "items": [_capability_cli_item(entry) for entry in registry.entries],
    }
    if args.configured_only:
        manifest = {
            **manifest,
            "items": [
                _capability_cli_item(entry)
                for entry in registry.entries
                if entry.configured
            ],
        }
    payload = {
        "command": "capabilities",
        "ok": True,
        "manifest": manifest,
        "count": len(manifest["items"]),
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: "\n".join(
            [f"capabilities: {item['count']} offering(s)"]
            + [
                f"  - {entry['capability']}/{entry['offering']} "
                f"[{', '.join(entry['providers'])}]"
                for entry in item["manifest"]["items"]
            ]
        ),
    )
    return 0


def _public_capability_manifest(manifest: Mapping[str, Any]) -> Dict[str, Any]:
    public = dict(manifest)
    merge_policy = public.get("merge_policy")
    if isinstance(merge_policy, Mapping):
        filtered = dict(merge_policy)
        filtered["source_order"] = [
            source
            for source in filtered.get("source_order", [])
            if "runner" not in str(source).lower()
        ]
        public["merge_policy"] = filtered
    return public


def cmd_search(args: argparse.Namespace) -> int:
    """Search capabilities by the complete Phase 3 filter surface."""

    registry = _capability_registry(args)
    matches = registry.search(
        task=args.task,
        feature=args.feature,
        transport=args.transport,
        provider=args.provider,
        capability=args.capability,
        offering=args.offering,
        configured_only=args.configured_only,
    )
    items = [_capability_cli_item(entry) for entry in matches]
    resolution: Optional[Dict[str, Any]] = None
    if getattr(args, "resolve_access", False):
        if not args.provider or not args.offering:
            raise CLIUsageError(
                "search --resolve-access requires --provider and --offering"
            )
        foundation_matches = [
            entry
            for entry in matches
            if "foundation" in entry.sources and entry.api_profile_id
        ]
        if len(foundation_matches) != 1:
            raise CLIUsageError(
                "search --resolve-access requires filters selecting exactly one "
                "Foundation API profile"
            )
        client = FoundationDiscoveryClient.from_config(
            base_url=getattr(args, "foundation_url", None),
            timeout_seconds=getattr(args, "discovery_timeout", None),
        )
        if client is None:
            raise CLIUsageError(
                "search --resolve-access requires --foundation-url or "
                f"${FOUNDATION_DISCOVERY_URL_ENV}"
            )
        selected = foundation_matches[0]
        resolved = client.resolve(
            api_profile_id=selected.api_profile_id,
            offering_id=selected.offering,
            access_path=args.provider,
        )
        execution = resolved.execution_configuration()
        if resolved.access.type == "endpoint":
            public_execution: Dict[str, Any] = {
                "base_url": execution["base_url"],
                "base_url_env": execution["base_url_env"],
                "required_envs": [execution["credential_env"]],
            }
        else:
            public_execution = {
                "required_envs": [
                    execution["signer_url_env"],
                    execution["signer_headers_env"],
                ],
                "optional_envs": [
                    execution["discovery_url_env"],
                    execution["orchestrators_env"],
                ],
            }
        resolution = {
            "schema_version": resolved.schema_version,
            "api_profile_id": resolved.api_profile.api_profile_id,
            "offering_id": resolved.offering.offering_id,
            "access_path": resolved.access.type,
            "routing": resolved.routing,
            "availability_note": resolved.availability_note,
            "execution_configuration": public_execution,
        }
    filters = {
        name: value
        for name, value in {
            "task": args.task,
            "feature": args.feature,
            "transport": args.transport,
            "provider": args.provider,
            "capability": args.capability,
            "offering": args.offering,
            "configured_only": args.configured_only,
            "resolve_access": getattr(args, "resolve_access", False),
        }.items()
        if value not in (None, False, "")
    }
    coverage_summary: Dict[str, int] = {}
    for item in items:
        status = str(item.get("coverage_status") or "")
        if status:
            coverage_summary[status] = coverage_summary.get(status, 0) + 1
    advertised_gaps = _advertised_gap_items(items)
    payload = {
        "command": "search",
        "ok": True,
        "filters": filters,
        "discovery": dict(registry.discovery),
        "items": items,
        "count": len(items),
        "coverage_summary": coverage_summary,
        "advertised_gaps": advertised_gaps,
        "gap_count": len(advertised_gaps),
        **({"resolution": resolution} if resolution is not None else {}),
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: "\n".join(
            [f"search: {item['count']} match(es)"]
            + [
                f"  - {entry['capability']}/{entry['offering']}"
                for entry in item["items"]
            ]
        ),
    )
    return 0


def _capability_cli_item(entry: CapabilityManifestEntry) -> Dict[str, Any]:
    """Add the exact M4 block contract without altering M3 route truthfulness."""

    item = _public_capability_item(entry.to_dict())
    item["connection_type"] = gateway_connection_type_for_entry(entry)
    profile_summary = _interface_profile_summary(item)
    if profile_summary:
        item["interface_profile"] = profile_summary
    if item.get("task_identity") == "text.completion":
        item.update(
            {
                "block_type": "roboflow_livepeer_blocks/livepeer_text_completion@v1",
                "bounded_execution_mode": "single_shot",
                "price_unit": item.get("price_unit") or item.get("expected_price_unit"),
                "price_unit_status": (
                    "observed" if item.get("executable") is True else "expected_unverified"
                ),
                "input_schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["prompt"],
                    "properties": {
                        "prompt": {"type": "string", "maxUtf8Bytes": 256},
                        "offering": {"type": "string"},
                        "max_tokens": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 16,
                            "default": 1,
                        },
                        "temperature": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 2,
                            "default": 0,
                        },
                    },
                },
                "output_schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["text", "result", "usage", "events"],
                    "properties": {
                        "text": {"type": "string"},
                        "result": {"type": "object"},
                        "usage": {"type": "object"},
                        "events": {"type": "array", "items": {"type": "object"}},
                    },
                },
            }
        )
    access = _catalog_access(item)
    item["catalog_access"] = access
    item["coverage_status"] = access["status"]
    return item


def _is_advertised_gap_item(item: Mapping[str, Any]) -> bool:
    sources = {str(source) for source in item.get("sources", [])}
    if not sources.intersection({"foundation", "orchestrator_discovery"}):
        return False
    status = str(item.get("coverage_status") or "")
    return status in {"advertised_gap", "profile_only", "research_failed"}


def _advertised_gap_items(items: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    covered_apps = {
        app
        for item in items
        if str(item.get("coverage_status") or "") in {"typed_block", "profile_only", "research_failed"}
        if (app := _advertised_app_key(item))
    }
    gaps: list[Mapping[str, Any]] = []
    for item in items:
        if not _is_advertised_gap_item(item):
            continue
        if (
            str(item.get("coverage_status") or "") == "advertised_gap"
            and _advertised_app_key(item) in covered_apps
        ):
            continue
        gaps.append(item)
    return gaps


def _advertised_app_key(item: Mapping[str, Any]) -> str:
    profile = item.get("interface_profile")
    if isinstance(profile, Mapping):
        app = str(profile.get("app") or "").strip()
        if app:
            return app
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    for key in ("interface_profile", "research_failed", "gateway_sdk", "capability"):
        nested = metadata.get(key)
        if isinstance(nested, Mapping):
            app = str(
                nested.get("app")
                or nested.get("application")
                or nested.get("advertised_app")
                or ""
            ).strip()
            if app:
                return app
    advertised = str(metadata.get("advertised_app") or "").strip()
    return advertised or str(item.get("capability") or "").strip()


def _interface_profile_summary(item: Mapping[str, Any]) -> Dict[str, Any]:
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    profile = metadata.get("interface_profile")
    if isinstance(profile, Mapping):
        verification = _profile_verification_summary(profile.get("verification"))
        request_path = _profile_request_path(profile)
        request = profile.get("request")
        request = request if isinstance(request, Mapping) else {}
        response = profile.get("response")
        response = response if isinstance(response, Mapping) else {}
        worked_example = profile.get("workedExample")
        network_binding = profile.get("networkBinding")
        network_binding = network_binding if isinstance(network_binding, Mapping) else {}
        extra = network_binding.get("extra")
        extra = extra if isinstance(extra, Mapping) else {}
        result = {
            "record_type": "profile",
            "app": str(profile.get("app") or item.get("capability") or ""),
            "mode": str(profile.get("mode") or ""),
            "apiProfileId": str(
                profile.get("apiProfileId") or item.get("api_profile_id") or ""
            ),
            "offeringId": str(profile.get("offeringId") or item.get("offering") or ""),
            "verification_status": verification["status"],
            "request_content_type": _profile_content_type(profile, "request"),
            "response_content_type": _profile_content_type(profile, "response"),
            "manifest": str(profile.get("manifest") or ""),
        }
        if request_path:
            result["request_path"] = request_path
        if isinstance(request.get("schema"), Mapping):
            result["request_schema"] = dict(request["schema"])
        if isinstance(response.get("schema"), Mapping):
            result["response_schema"] = dict(response["schema"])
        if isinstance(worked_example, Mapping):
            result["worked_example"] = dict(worked_example)
        evidence = _profile_public_evidence(profile.get("provenance"))
        if evidence:
            result["provenance"] = evidence
        caveats = _public_string_list(extra.get("caveats"))
        if caveats:
            result["caveats"] = caveats
        verification_scope = str(extra.get("verificationScope") or "").strip()
        if verification_scope:
            result["verification_scope"] = verification_scope
        latest_probe = _public_latest_probe(extra.get("latestProbe"))
        if latest_probe:
            result["latest_probe"] = latest_probe
        if verification.get("verified"):
            result["verified"] = verification["verified"]
        return result

    failure = metadata.get("research_failed")
    if isinstance(failure, Mapping):
        verification = _profile_verification_summary(failure.get("verification"))
        attempts = failure.get("attempts")
        result = {
            "record_type": "research_failed",
            "app": str(failure.get("app") or item.get("capability") or ""),
            "mode": str(failure.get("mode") or ""),
            "offeringId": str(failure.get("offeringId") or item.get("offering") or ""),
            "verification_status": verification["status"],
            "attempts_count": len(attempts) if isinstance(attempts, list) else 0,
            "manifest": str(failure.get("manifest") or ""),
        }
        public_attempts = _profile_public_evidence(failure.get("attempts"))
        if public_attempts:
            result["attempts"] = public_attempts
        public_provenance = _profile_public_evidence(failure.get("provenance"))
        if public_provenance:
            result["provenance"] = public_provenance
        return result

    api_profile_id = str(item.get("api_profile_id") or "").strip()
    if api_profile_id:
        request_path = _item_request_path(item)
        result = {
            "record_type": "api_profile_only",
            "app": str(item.get("capability") or ""),
            "mode": _profile_mode_from_item(item),
            "apiProfileId": api_profile_id,
            "offeringId": str(item.get("offering") or ""),
            "verification_status": "",
            "request_content_type": _item_request_content_type(item),
            "response_content_type": "",
            "manifest": "",
        }
        if request_path:
            result["request_path"] = request_path
        return result
    return {}


def _profile_public_evidence(value: Any) -> list[Dict[str, str]]:
    if not isinstance(value, list):
        return []
    result: list[Dict[str, str]] = []
    for raw in value:
        if not isinstance(raw, Mapping):
            continue
        item = {
            key: text
            for key in ("method", "summary", "sourcePath", "sourceUrl")
            if (text := str(raw.get(key) or "").strip())
        }
        if item:
            result.append(item)
    return result


def _public_string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for raw in value if (text := str(raw or "").strip())]


def _public_latest_probe(value: Any) -> Dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    allowed = (
        "date",
        "sdkBranch",
        "sdkCommit",
        "maxPriceWei",
        "timeoutSeconds",
        "workflowSha256",
        "inputsSha256",
        "responseSha256",
        "providerStatus",
        "artifactsRetained",
    )
    return {str(key): value[key] for key in allowed if key in value}


def _profile_verification_summary(value: Any) -> Dict[str, str]:
    verification = value if isinstance(value, Mapping) else {}
    status = str(verification.get("status") or "").strip()
    if status == "verified":
        verified = str(verification.get("verified") or "").strip()
        return {"status": "verified", "verified": verified}
    return {"status": "unverified"}


def _profile_content_type(profile: Mapping[str, Any], field: str) -> str:
    body = profile.get(field)
    body = body if isinstance(body, Mapping) else {}
    return str(body.get("contentType") or "").strip()


def _profile_request_path(profile: Mapping[str, Any]) -> str:
    request = profile.get("request")
    request = request if isinstance(request, Mapping) else {}
    return str(request.get("path") or "").strip()


def _profile_mode_from_item(item: Mapping[str, Any]) -> str:
    session_type = str(item.get("session_type") or "").strip().lower()
    if session_type in {"streaming", "persistent"}:
        return "persistent"
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    gateway = metadata.get("gateway_sdk")
    gateway = gateway if isinstance(gateway, Mapping) else {}
    mode = str(gateway.get("expected_execution_mode") or "").replace("_", "-")
    if mode == "persistent":
        return "persistent"
    return "single-shot"


def _item_request_content_type(item: Mapping[str, Any]) -> str:
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    operation = metadata.get("operation")
    operation = operation if isinstance(operation, Mapping) else {}
    if operation.get("contentType") or operation.get("content_type"):
        return str(operation.get("contentType") or operation.get("content_type"))
    gateway = metadata.get("gateway_sdk")
    gateway = gateway if isinstance(gateway, Mapping) else {}
    contract = gateway.get("application_contract")
    contract = contract if isinstance(contract, Mapping) else {}
    return str(contract.get("request_media_type") or "")


def _item_request_path(item: Mapping[str, Any]) -> str:
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    operation = metadata.get("operation")
    operation = operation if isinstance(operation, Mapping) else {}
    if operation.get("requestPath") or operation.get("request_path"):
        return str(operation.get("requestPath") or operation.get("request_path"))
    gateway = metadata.get("gateway_sdk")
    gateway = gateway if isinstance(gateway, Mapping) else {}
    contract = gateway.get("application_contract")
    contract = contract if isinstance(contract, Mapping) else {}
    return str(contract.get("request_path") or "")


def _catalog_access(item: Mapping[str, Any]) -> Dict[str, Any]:
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    block_type = str(
        item.get("block_type")
        or metadata.get("block_type")
        or ""
    ).strip()
    api_profile_id = str(item.get("api_profile_id") or "").strip()
    sources = {str(source) for source in item.get("sources", [])}
    profile = _interface_profile_summary(item)
    profile_record_type = str(profile.get("record_type") or "") if profile else ""
    verification_status = str(
        profile.get("verification_status") if profile_record_type == "profile" else ""
    )
    typed = _typed_block_coverage(item, block_type=block_type)
    if typed is not None:
        executable, reason = _typed_block_executability(item, typed)
        access = {
            "status": "typed_block",
            "executable": executable,
            "block_type": typed["block_type"],
            "profile_available": profile_record_type == "profile",
            "verification_status": verification_status,
            "reason": reason,
            "driver_id": typed["driver_id"],
        }
        diagnostic = typed.get("diagnostic")
        if isinstance(diagnostic, Mapping):
            access["error_code"] = str(diagnostic.get("code") or reason)
            access.update(
                {key: str(diagnostic.get(key) or "") for key in ("summary", "suggested_fix")}
            )
        return access
    if profile and profile_record_type == "research_failed":
        failure_verification = str(profile.get("verification_status") or "unverified")
        return {
            "status": "research_failed",
            "executable": False,
            "block_type": "",
            "profile_available": False,
            "verification_status": failure_verification,
            "reason": "interface_profile_research_failed",
            "attempts": int(profile.get("attempts_count") or 0),
        }
    if profile_record_type == "profile":
        executable, block_type, reason = _generic_gateway_access(item)
        return {
            "status": "profile_only",
            "executable": executable,
            "block_type": block_type,
            "profile_available": True,
            "verification_status": verification_status,
            "reason": reason,
        }
    if api_profile_id:
        return {
            "status": "api_profile_only",
            "executable": False,
            "block_type": "",
            "profile_available": False,
            "verification_status": "",
            "reason": "api_profile_record_not_packaged",
            "api_profile_id": api_profile_id,
        }
    if sources.intersection({"foundation", "orchestrator_discovery"}):
        return {
            "status": "advertised_gap",
            "executable": False,
            "block_type": "",
            "profile_available": False,
            "verification_status": "",
            "reason": "no_installed_typed_block_or_interface_profile",
        }
    return {
        "status": "provider_offering",
        "executable": bool(item.get("configured")),
        "block_type": "",
        "profile_available": False,
        "verification_status": "",
        "reason": "provider_catalog_entry_without_profile",
    }


def _typed_block_coverage(
    item: Mapping[str, Any],
    *,
    block_type: str,
) -> Optional[Dict[str, Any]]:
    index = livepeer_capability_block_index()
    capability = str(item.get("capability") or "").strip()
    candidates = [capability]
    candidates.extend(str(task or "").strip() for task in item.get("tasks", []))
    for candidate in candidates:
        typed = index.get(candidate)
        if typed is not None:
            livepeer = typed.get("livepeer")
            livepeer = livepeer if isinstance(livepeer, Mapping) else {}
            return {
                "block_type": str(typed.get("block_type") or block_type),
                "driver_id": str(livepeer.get("driver_id") or ""),
                "providers": tuple(str(item) for item in livepeer.get("providers", [])),
                "executability": (
                    livepeer.get("executability")
                    if isinstance(livepeer.get("executability"), Mapping)
                    else {}
                ),
                "diagnostic": livepeer.get("diagnostic"),
            }
    if not block_type:
        return None
    return {
        "block_type": block_type,
        "driver_id": "",
        "providers": tuple(str(provider) for provider in item.get("providers", [])),
        "executability": {},
    }


def _typed_block_executability(
    item: Mapping[str, Any],
    typed: Mapping[str, Any],
) -> tuple[bool, str]:
    diagnostic = typed.get("diagnostic")
    if isinstance(diagnostic, Mapping) and diagnostic.get("code"):
        return False, str(diagnostic["code"])
    item_executable = item.get("executable")
    if item_executable is False:
        return False, str(item.get("executable_reason") or "catalog_route_not_executable")
    provider_availability = item.get("provider_availability")
    provider_availability = (
        provider_availability if isinstance(provider_availability, Mapping) else {}
    )
    item_providers = tuple(str(provider) for provider in item.get("providers", []))
    typed_providers = tuple(str(provider) for provider in typed.get("providers", ()))
    candidates = tuple(provider for provider in typed_providers if provider in item_providers)
    if not candidates:
        candidates = typed_providers or item_providers
    executability = typed.get("executability")
    executability = executability if isinstance(executability, Mapping) else {}
    provider_supported = False
    unsupported_reason = "no_provider_binding_for_catalog_entry"
    for provider in candidates:
        status = executability.get(provider)
        status = status if isinstance(status, Mapping) else {}
        if status.get("executable") is True:
            provider_supported = True
            break
        if status.get("reason"):
            unsupported_reason = str(status["reason"])
    if not provider_supported and executability:
        return False, unsupported_reason
    profile_blocker = _unverified_profile_executability_reason(item)
    if profile_blocker:
        return False, profile_blocker
    if not bool(item.get("configured")):
        return False, "provider_not_configured"
    if provider_availability and not any(
        bool(provider_availability.get(provider)) for provider in candidates
    ):
        return False, "provider_not_configured"
    return True, "installed_typed_block"


def _unverified_profile_executability_reason(item: Mapping[str, Any]) -> str:
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    profile = metadata.get("interface_profile")
    if not isinstance(profile, Mapping):
        return ""
    verification = profile.get("verification")
    verification = verification if isinstance(verification, Mapping) else {}
    if str(verification.get("status") or "").strip() == "verified":
        return ""

    network_binding = profile.get("networkBinding")
    network_binding = network_binding if isinstance(network_binding, Mapping) else {}
    extra = network_binding.get("extra")
    extra = extra if isinstance(extra, Mapping) else {}
    latest = extra.get("latestProbe")
    latest = latest if isinstance(latest, Mapping) else {}
    values = {
        str(network_binding.get("pricingStatus") or "").strip(),
        str(extra.get("probeStatus") or "").strip(),
        str(latest.get("outcome") or "").strip(),
        str(latest.get("priceInfo") or "").strip(),
    }
    if values.intersection({"price_metadata_missing", "missing"}):
        return "missing_price_info"
    configured_status = str(latest.get("configuredDiscoveryStatus") or "").strip()
    if configured_status == "not_routable_by_sdk":
        return "discovery_unroutable"
    if "route_contract_unresolved" in values:
        return "route_contract_unresolved"
    if "failed_provider_transport" in values:
        return "provider_transport_failed"
    return "unverified_profile"


def _generic_gateway_access(item: Mapping[str, Any]) -> tuple[bool, str, str]:
    if not _generic_gateway_profile_supported(item):
        return False, "", "profile_not_supported_by_generic_gateway_call"
    provider_availability = item.get("provider_availability")
    provider_availability = (
        provider_availability if isinstance(provider_availability, Mapping) else {}
    )
    if GATEWAY_SDK_PROVIDER not in {str(provider) for provider in item.get("providers", [])}:
        return False, "", "gateway_sdk_access_not_advertised"
    if not bool(item.get("configured")) or not bool(
        provider_availability.get(GATEWAY_SDK_PROVIDER)
    ):
        return (
            False,
            "roboflow_livepeer_blocks/livepeer_gateway_call@v1",
            "gateway_sdk_not_configured",
        )
    return (
        True,
        "roboflow_livepeer_blocks/livepeer_gateway_call@v1",
        "interface_profile_available_for_generic_gateway_call",
    )


def _generic_gateway_profile_supported(item: Mapping[str, Any]) -> bool:
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    gateway = metadata.get("gateway_sdk")
    gateway = gateway if isinstance(gateway, Mapping) else {}
    capability_meta = metadata.get("capability")
    capability_meta = capability_meta if isinstance(capability_meta, Mapping) else {}
    operation = metadata.get("operation")
    operation = operation if isinstance(operation, Mapping) else {}
    contract = gateway.get("application_contract")
    contract = contract if isinstance(contract, Mapping) else {}

    mode_values = {
        str(item.get("expected_execution_mode") or ""),
        str(gateway.get("expected_execution_mode") or ""),
        str(capability_meta.get("execution_mode") or ""),
        str(metadata.get("interaction_mode") or ""),
        str(item.get("session_type") or ""),
    }
    mode_tokens = {
        value.strip().lower().replace("_", "-")
        for value in mode_values
        if value.strip()
    }
    if mode_tokens.intersection({"persistent", "streaming", "websocket"}):
        return False
    transports = {
        str(transport).strip().lower()
        for transport in item.get("transports", [])
        if str(transport).strip()
    }
    if transports.intersection({"websocket", "sse", "trickle"}):
        return False
    content_types = {
        str(operation.get("contentType") or operation.get("content_type") or ""),
        str(contract.get("request_media_type") or ""),
        str(item.get("content_type") or ""),
    }
    content_types = {value.lower() for value in content_types if value.strip()}
    if content_types and not any("json" in value for value in content_types):
        return False
    return bool(
        mode_tokens.intersection({"single-shot", "single-shot-json", "single-shot@v1"})
        or transports.intersection({"http-json", "gateway-sdk-json"})
    )


def _public_capability_item(item: Mapping[str, Any]) -> Dict[str, Any]:
    """Drop precise legacy route fields from public capability output."""

    public = dict(item)
    public.pop("runner_app", None)
    public["sources"] = [
        source
        for source in public.get("sources", [])
        if "runner" not in str(source).lower()
    ]
    public["metadata"] = _strip_public_legacy_strings(public.get("metadata", {}))
    return public


def _strip_public_legacy_strings(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: Dict[str, Any] = {}
        for key, nested in value.items():
            if _drop_public_legacy_key(str(key)):
                continue
            stripped = _strip_public_legacy_strings(nested)
            result[str(key)] = stripped
        return result
    if isinstance(value, list):
        return [
            _strip_public_legacy_strings(item)
            for item in value
        ]
    return value


def _drop_public_legacy_key(key: str) -> bool:
    normalized = key.replace("-", "_").lower()
    return normalized in {
        "runner_url",
        "runner_urls",
        "runner_endpoint",
        "runner_endpoints",
        "runner_app_source",
        "sdk_path",
        "sdkpath",
    }


# ======================================================================================
# installed block catalog
# ======================================================================================


def cmd_blocks(args: argparse.Namespace) -> int:
    """Emit the generated installed Roboflow block catalog."""

    document = catalog_document(
        origin=getattr(args, "origin", None),
        task=getattr(args, "task", None),
        search=getattr(args, "search", None),
    )
    payload = {
        "command": "blocks",
        "ok": True,
        **document,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: "\n".join(
            str(block["discriminator"]) for block in item["blocks"]
        ),
    )
    return 0


def cmd_describe_block(args: argparse.Namespace) -> int:
    """Emit the generated catalog record for one installed block."""

    block = describe_installed_block(args.block_type)
    profile_catalog = _describe_block_profile_catalog(block)
    if profile_catalog["count"] or profile_catalog["research_failed_count"]:
        block = {**block, "interface_profile_catalog": profile_catalog}
    payload = {
        "command": "describe-block",
        "ok": True,
        "block": block,
    }
    _emit_describe_block(payload, as_json=args.json)
    return 0


def _describe_block_profile_catalog(block: Mapping[str, Any]) -> Dict[str, Any]:
    registry = build_capability_registry(
        runners_path=None,
        include_block_metadata=False,
    )
    profile_items = [
        _capability_cli_item(entry)
        for entry in registry.entries
        if isinstance(entry.metadata, Mapping)
        and (
            isinstance(entry.metadata.get("interface_profile"), Mapping)
            or isinstance(entry.metadata.get("research_failed"), Mapping)
        )
    ]
    discriminator = str(block.get("discriminator") or "")
    if discriminator != "roboflow_livepeer_blocks/livepeer_gateway_call@v1":
        profile_items = [
            item
            for item in profile_items
            if _profile_matches_described_block(item, block)
        ]
    summaries = [
        {
            key: value
            for key, value in dict(item.get("interface_profile") or {}).items()
            if key
            in {
                "record_type",
                "app",
                "mode",
                "apiProfileId",
                "offeringId",
                "verification_status",
                "verified",
                "request_content_type",
                "request_path",
                "response_content_type",
                "attempts_count",
                "manifest",
            }
        }
        for item in profile_items
    ]
    verified_count = sum(
        1
        for item in summaries
        if item.get("record_type") == "profile"
        and item.get("verification_status") == "verified"
    )
    unverified_count = sum(
        1
        for item in summaries
        if item.get("record_type") == "profile"
        and item.get("verification_status") == "unverified"
    )
    research_failed_count = sum(
        1 for item in summaries if item.get("record_type") == "research_failed"
    )
    return {
        "count": len(summaries),
        "verified_count": verified_count,
        "unverified_count": unverified_count,
        "research_failed_count": research_failed_count,
        "items": summaries,
    }


def _profile_matches_described_block(
    item: Mapping[str, Any],
    block: Mapping[str, Any],
) -> bool:
    livepeer = block.get("livepeer")
    livepeer = livepeer if isinstance(livepeer, Mapping) else {}
    capability_id = str(livepeer.get("capability_id") or "").strip()
    driver_id = str(livepeer.get("driver_id") or "").strip()
    block_type = str(block.get("discriminator") or "").strip()
    candidates = {
        str(item.get("capability") or ""),
        str(item.get("block_type") or ""),
    }
    candidates.update(str(task) for task in item.get("tasks", []))
    metadata = item.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    candidates.add(str(metadata.get("block_type") or ""))
    if block_type and block_type in candidates:
        return True
    return bool(capability_id and capability_id in candidates) or bool(
        driver_id and driver_id in candidates
    )


# ======================================================================================
# workflow authoring / build
# ======================================================================================


def _golden_index_entries() -> List[Dict[str, str]]:
    """Return the canonical, validated golden catalog through its public API."""

    from .goldens import list_golden_workflows

    return [
        {
            "id": spec.pattern_id,
            "path": str(asset_path(spec.workflow_path, required=True)),
            "collection": "example-workflows",
        }
        for spec in list_golden_workflows()
    ]


def _load_build_source(source: str, packs_root: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    candidate = Path(source).expanduser()
    if candidate.is_file():
        raw = json.loads(candidate.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("workflow source must contain a JSON object")
        return raw, {"kind": "path", "id": source, "path": str(candidate.resolve())}

    indexed = [entry for entry in _golden_index_entries() if entry["id"] == source]
    if len(indexed) > 1:
        collections = ", ".join(entry["collection"] for entry in indexed)
        raise ValueError(
            f"golden workflow id {source!r} is ambiguous across: {collections}"
        )
    if indexed:
        path = Path(indexed[0]["path"])
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"golden workflow {source!r} must contain a JSON object")
        return raw, {"kind": "golden", **indexed[0]}

    try:
        pack = load_pack(source, packs_root=packs_root)
    except PackError as exc:
        available = [entry["id"] for entry in _golden_index_entries()]
        suffix = f"; available golden ids: {', '.join(available)}" if available else ""
        raise ValueError(f"unknown workflow source {source!r}{suffix}: {exc}") from exc
    return dict(pack.workflow), {
        "kind": "pack",
        "id": pack.pack_id,
        "path": str(pack.workflow_path),
    }


def cmd_build(args: argparse.Namespace) -> int:
    """Materialize a validated workflow from a golden, pack, or JSON source."""

    output = Path(args.output).expanduser()
    source_map_output = (
        Path(args.source_map_output).expanduser()
        if args.source_map_output
        else output.with_name(f"{output.stem}.sourcemap.json")
    )
    golden_ids = {entry["id"] for entry in _golden_index_entries()}
    guarded_outputs = (
        (output, source_map_output)
        if args.source in golden_ids
        else (output,)
    )
    occupied = [path for path in guarded_outputs if path.exists()]
    if occupied and not args.force:
        raise ValueError(
            "output already exists; pass --force to replace it: "
            + ", ".join(str(path) for path in occupied)
        )
    if args.source in golden_ids:
        from .goldens import materialize_golden_workflow

        build = materialize_golden_workflow(
            args.source,
            output,
            source_map_path=source_map_output,
        )
        payload = {
            "command": "build",
            "ok": True,
            "source": {
                "kind": "golden",
                "id": args.source,
                "path": build.spec.workflow_path,
            },
            "workflow_path": str(build.output_path),
            "sourcemap_path": str(build.source_map_path),
            "sha256": build.sha256,
            "step_count": len(build.workflow.get("steps", []) or []),
        }
        _emit(
            payload,
            as_json=args.json,
            render=lambda item: (
                f"build {item['source']['id']}: wrote {item['step_count']} step(s) "
                f"to {item['workflow_path']}"
            ),
        )
        return 0

    workflow, source = _load_build_source(args.source, args.packs_root)
    from roboflow_livepeer_blocks.authoring import WorkflowBuilder

    builder = WorkflowBuilder.from_dict(workflow)
    written = builder.write_json(output)
    payload = {
        "command": "build",
        "ok": True,
        "source": source,
        "workflow_path": str(written.resolve()),
        "step_count": len(workflow.get("steps", []) or []),
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"build {item['source']['id']}: wrote {item['step_count']} step(s) "
            f"to {item['workflow_path']}"
        ),
    )
    return 0


# ======================================================================================
# durable session inspection
# ======================================================================================


def cmd_status(args: argparse.Namespace) -> int:
    session_dir = resolve_session_dir(args.session, args.sessions_root)
    status = read_status(session_dir)
    payload = {
        "command": "status",
        "ok": True,
        "session_dir": str(session_dir),
        "status": status,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"status {item['status'].get('session_id')}: "
            f"{str(item['status'].get('state') or 'unknown').upper()}"
        ),
    )
    return 0


def cmd_events(args: argparse.Namespace) -> int:
    if args.tail is not None and args.tail < 0:
        raise ValueError("--tail must be zero or greater")
    if args.timeout is not None and args.timeout < 0:
        raise ValueError("--timeout must be zero or greater")
    if args.poll_interval <= 0:
        raise ValueError("--poll-interval must be greater than zero")
    if args.follow:
        sequence = 0
        session_id: Optional[str] = None
        try:
            session_dir = resolve_session_dir(args.session, args.sessions_root)
            raw_session_id = read_status(session_dir).get("session_id")
            session_id = str(raw_session_id) if raw_session_id else None
            for event in follow_events(
                session_dir,
                poll_interval=args.poll_interval,
                timeout=args.timeout,
            ):
                sequence += 1
                if args.json:
                    sys.stdout.write(
                        json.dumps(
                            event_record(
                                sequence=sequence,
                                event=event,
                                session_id=session_id,
                            ),
                            default=str,
                        )
                        + "\n"
                    )
                    sys.stdout.flush()
                else:
                    sys.stdout.write(json.dumps(event, default=str) + "\n")
                    sys.stdout.flush()
        except SessionAccessError as exc:
            if not args.json:
                raise
            sequence += 1
            sys.stdout.write(
                json.dumps(
                    event_record(
                        sequence=sequence,
                        session_id=session_id,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                )
                + "\n"
            )
            sys.stdout.flush()
            return 1
        return 0

    session_dir = resolve_session_dir(args.session, args.sessions_root)
    events = read_events(session_dir)
    if args.tail is not None:
        events = events[-args.tail :] if args.tail else []
    payload = {
        "command": "events",
        "ok": True,
        "session_dir": str(session_dir),
        "count": len(events),
        "events": events,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: "\n".join(
            [f"events: {item['count']} record(s)"]
            + [json.dumps(event, default=str) for event in item["events"]]
        ),
    )
    return 0


def cmd_artifacts_list(args: argparse.Namespace) -> int:
    session_dir = resolve_session_dir(args.session, args.sessions_root)
    rows = artifact_rows(session_dir)
    payload = {
        "command": "artifacts",
        "operation": "list",
        "ok": True,
        "session_dir": str(session_dir),
        "count": len(rows),
        "artifacts": rows,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: "\n".join(
            [f"artifacts: {item['count']} record(s)"]
            + [
                f"  - {row.get('artifact_id')}: {row.get('kind')} {row.get('uri')}"
                for row in item["artifacts"]
            ]
        ),
    )
    return 0


def cmd_artifacts_get(args: argparse.Namespace) -> int:
    session_dir = resolve_session_dir(args.session, args.sessions_root)
    row = find_artifact(session_dir, args.artifact)
    source = verify_artifact(session_dir, row)
    output = copy_artifact(source, args.output) if args.output else None
    payload = {
        "command": "artifacts",
        "operation": "get",
        "ok": True,
        "session_dir": str(session_dir),
        "artifact": row,
        "verified": True,
        "source_path": str(source),
        "output_path": str(output) if output else None,
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"artifact {item['artifact'].get('artifact_id')}: checksum verified -> "
            f"{item['output_path'] or item['source_path']}"
        ),
    )
    return 0


# ======================================================================================
# direct one-shot capability helpers
# ======================================================================================


def cmd_transcribe(args: argparse.Namespace) -> int:
    audio = Path(args.audio).expanduser()
    if not audio.is_file():
        raise ValueError(f"audio input is not a file: {audio}")
    if args.provider == GATEWAY_SDK_PROVIDER:
        validate_livepeer_runtime_options(
            provider=args.provider,
            max_price_wei=args.max_price_wei,
            allow_unpriced_gateway_spend=args.allow_unpriced_gateway_spend,
        )
        if not gateway_configuration_fields_present(os.environ):
            cost = prepayment_run_cost()
            payload = {
                "command": "transcribe",
                "ok": False,
                "provider": GATEWAY_SDK_PROVIDER,
                "stage": "provider_configuration",
                "error_code": "provider_credentials_missing",
                "remediation": (
                    "Set LIVEPEER_GATEWAY_TOKEN, or set LIVEPEER_GATEWAY_SIGNER_URL "
                    "with LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON, then retry the same command."
                ),
                "cost": cost,
                "error": "gateway SDK credentials are not configured",
            }
            _emit(
                payload,
                as_json=args.json,
                render=lambda item: (
                    "transcribe (gateway_sdk): FAILED "
                    f"[{item['error_code']}] {item['remediation']}"
                ),
            )
            return 1
    capability_input: Dict[str, Any] = {"audio_path": str(audio.resolve())}
    if args.capability:
        capability_input["capability"] = args.capability
    if args.offering:
        capability_input["offering"] = args.offering
    if args.max_total_units is not None:
        capability_input["max_total_units"] = args.max_total_units
    result = execute_livepeer_capability(
        AudioTranscriptionDriver(),
        capability_input,
        provider=args.provider,
        max_price_wei=args.max_price_wei,
        allow_unpriced_gateway_spend=args.allow_unpriced_gateway_spend,
        timeout_seconds=args.timeout_seconds,
    )
    ok = result.get("status") == "completed"
    data = result.get("data") if isinstance(result.get("data"), Mapping) else {}
    error_code = str(data.get("code") or "transcription_failed") if not ok else None
    stage = data.get("failure_stage") if not ok else "completed"
    cost = cost_from_capability_result(result)
    payload = {
        "command": "transcribe",
        "ok": ok,
        "provider": args.provider,
        "max_total_units": args.max_total_units,
        "max_price_wei": getattr(args, "max_price_wei", None),
        "allow_unpriced_gateway_spend": args.allow_unpriced_gateway_spend,
        "timeout_seconds": getattr(args, "timeout_seconds", None),
        "input": str(audio.resolve()),
        "capability_result": result,
        "cost": cost,
        "stage": stage,
        "error_code": error_code,
        "error": None if ok else "gateway transcription failed",
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"transcribe ({item['provider']}): "
            f"{'OK' if item['ok'] else 'FAILED'}"
        ),
    )
    return 0 if ok else 1


def cmd_analyze(args: argparse.Namespace) -> int:
    image = Path(args.image).expanduser()
    if not image.is_file():
        raise ValueError(f"image input is not a file: {image}")
    capability_input: Dict[str, Any] = {
        "image_path": str(image.resolve()),
        "meeting_context_prompt": args.prompt,
        "max_total_units": args.max_total_units,
    }
    if args.capability:
        capability_input["capability"] = args.capability
    if args.offering:
        capability_input["offering"] = args.offering
    result = execute_livepeer_capability(
        ImageAnalysisDriver(),
        capability_input,
        provider=args.provider,
        max_price_wei=args.max_price_wei,
        allow_unpriced_gateway_spend=args.allow_unpriced_gateway_spend,
        timeout_seconds=args.timeout_seconds,
    )
    ok = result.get("status") == "completed"
    payload = {
        "command": "analyze",
        "ok": ok,
        "provider": args.provider,
        "allow_unpriced_gateway_spend": args.allow_unpriced_gateway_spend,
        "max_total_units": args.max_total_units,
        "input": str(image.resolve()),
        "capability_result": result,
        "error": None if ok else str(result.get("data", {}).get("error") or "analysis failed"),
    }
    _emit(
        payload,
        as_json=args.json,
        render=lambda item: (
            f"analyze ({item['provider']}): "
            f"{'OK' if item['ok'] else 'FAILED'}"
        ),
    )
    return 0 if ok else 1


# ======================================================================================
# parser
# ======================================================================================


class CLIUsageError(ValueError):
    """An argparse usage error that the entry point can encode as JSON."""


class AgentArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CLIUsageError(message)


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise argparse.ArgumentTypeError("must be a finite number greater than zero")
    return parsed


def _nonnegative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError(
            "must be a finite number greater than or equal to zero"
        )
    return parsed


def _add_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")


def _add_common(parser: argparse.ArgumentParser) -> None:
    _add_json(parser)
    parser.add_argument(
        "--packs-root",
        default=DEFAULT_PACKS_ROOT,
        help=f"root directory holding packs by id (default: {DEFAULT_PACKS_ROOT})",
    )


def _add_foundation_discovery_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--foundation-url",
        default=None,
        help=(
            "Foundation Discovery API base URL "
            f"(default: ${FOUNDATION_DISCOVERY_URL_ENV}; LOC/local fallback)"
        ),
    )
    parser.add_argument(
        "--discovery-timeout",
        type=float,
        default=None,
        help="Foundation discovery request timeout in seconds (maximum: 30)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the top-level ``livepeer-roboflow`` argument parser."""

    parser = AgentArgumentParser(
        prog="livepeer-roboflow",
        description="Livepeer task blocks for stock Roboflow workflows.",
    )
    parser.add_argument(
        "--env-file",
        default=None,
        help="dotenv path loaded before command execution without overriding process env",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    # capability discovery
    p_capabilities = sub.add_parser(
        "capabilities",
        help="emit the normalized capability/offering manifest",
    )
    p_capabilities.add_argument("--catalog", default=None, help="optional LOC catalog JSON")
    p_capabilities.add_argument(
        "--offline",
        action="store_true",
        help="skip live LOC discovery even when endpoint credentials are configured",
    )
    p_capabilities.add_argument(
        "--configured-only",
        action="store_true",
        help="show only offerings configured in this environment",
    )
    _add_foundation_discovery_options(p_capabilities)
    _add_json(p_capabilities)
    p_capabilities.set_defaults(func=cmd_capabilities)

    p_search = sub.add_parser("search", help="search the capability registry")
    for option in ("task", "feature", "transport", "provider", "capability", "offering"):
        p_search.add_argument(f"--{option}", default=None)
    p_search.add_argument("--catalog", default=None, help="optional LOC catalog JSON")
    p_search.add_argument(
        "--offline",
        action="store_true",
        help="skip live LOC discovery even when endpoint credentials are configured",
    )
    p_search.add_argument("--configured-only", action="store_true")
    p_search.add_argument(
        "--resolve-access",
        action="store_true",
        help=(
            "resolve one exact Foundation offering/provider selection and emit "
            "non-secret kit execution configuration"
        ),
    )
    _add_foundation_discovery_options(p_search)
    _add_json(p_search)
    p_search.set_defaults(func=cmd_search)

    p_blocks = sub.add_parser(
        "blocks",
        help="emit the generated installed Roboflow block catalog",
    )
    p_blocks.add_argument("--origin", default=None, help="filter by block origin")
    p_blocks.add_argument("--task", default=None, help="filter by task/capability")
    p_blocks.add_argument("--search", default=None, help="filter by free-text term")
    _add_json(p_blocks)
    p_blocks.set_defaults(func=cmd_blocks)

    p_describe_block = sub.add_parser(
        "describe-block",
        help="describe one installed Roboflow block by discriminator or deprecated alias",
    )
    p_describe_block.add_argument("block_type", help="canonical discriminator or alias")
    _add_json(p_describe_block)
    p_describe_block.set_defaults(func=cmd_describe_block)

    # build / validate
    p_build = sub.add_parser(
        "build",
        help="materialize a workflow from a golden id, pack id, or JSON path",
    )
    p_build.add_argument("source", help="golden id, pack id, or workflow JSON path")
    p_build.add_argument("--output", required=True, help="destination workflow JSON path")
    p_build.add_argument(
        "--source-map-output",
        default=None,
        help="golden provenance path (default: <output-stem>.sourcemap.json)",
    )
    p_build.add_argument("--force", action="store_true", help="replace an existing output")
    _add_common(p_build)
    p_build.set_defaults(func=cmd_build)

    p_validate = sub.add_parser("validate", help="static checks for a pack (no network)")
    p_validate.add_argument("pack", help="workflow JSON, pack id, or pack directory")
    p_validate.add_argument(
        "--provider",
        choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        default=None,
        help="finite-workflow provider configuration (defaults to the authored value)",
    )
    p_validate.add_argument(
        "--max-cost-usd",
        type=_nonnegative_float,
        default=None,
        help=(
            "enforced cost ceiling for providers that support it; gateway_sdk rejects "
            "this flag"
        ),
    )
    p_validate.add_argument("--max-price-wei", default=None, metavar="POSITIVE_INTEGER")
    p_validate.add_argument("--timeout-seconds", default=None, metavar="DECIMAL")
    p_validate.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="KEY=JSON_VALUE",
        help="override one declared finite-workflow input",
    )
    _add_common(p_validate)
    p_validate.set_defaults(func=cmd_validate)

    # doctor
    p_doctor = sub.add_parser("doctor", help="global or pack-scoped runtime diagnostics")
    p_doctor.add_argument("pack", nargs="?", default=None, help="optional pack id/directory")
    p_doctor.add_argument("--source", default="auto", help="media source (default: auto)")
    p_doctor.add_argument(
        "--provider",
        choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        default=None,
        help=(
            "explicit execution provider; endpoint resolves live LOC routes, "
            "gateway_sdk reports SDK availability and configuration state"
        ),
    )
    p_doctor.add_argument(
        "--sessions-root",
        default=DEFAULT_SESSIONS_ROOT,
        help=f"artifact/search sink root (default: {DEFAULT_SESSIONS_ROOT})",
    )
    p_doctor.add_argument(
        "--timeout", type=float, default=5.0, help="probe timeout seconds (default: 5)"
    )
    p_doctor.add_argument(
        "--network-discovery",
        action="store_true",
        help=(
            "explicitly allow read-only gateway_sdk discovery; never performs "
            "an application or paid operation"
        ),
    )
    p_doctor.add_argument(
        "--gateway-application",
        default=None,
        help="optional safe application filter for explicit gateway_sdk discovery",
    )
    p_doctor.add_argument(
        "--gateway-route-observation-output",
        default=None,
        help=(
            "write the sanitized exact fresh read-only gateway route observation; "
            "requires gateway_sdk network discovery plus an exact application"
        ),
    )
    p_doctor.add_argument(
        "--gateway-route-discovery-failure-output",
        default=None,
        help=(
            "optional distinct sanitized failure artifact path; defaults to "
            "<gateway-route-observation-output>.failure.json"
        ),
    )
    p_doctor.add_argument(
        "--mediamtx-binary",
        default=None,
        help="explicit MediaMTX binary used for Tier-3 source preflight",
    )
    _add_common(p_doctor)
    p_doctor.set_defaults(func=cmd_doctor)

    # resolve-source
    p_resolve = sub.add_parser(
        "resolve-source",
        help="optional source preflight and normalization",
    )
    p_resolve.add_argument("source", help="file/device/network/sidecar/listener source URI")
    p_resolve.add_argument(
        "--session-dir",
        default="artifacts/source-resolution",
        help="temporary adapter state directory",
    )
    p_resolve.add_argument(
        "--session-id",
        default="source_resolution",
        help="diagnostic session identifier",
    )
    p_resolve.add_argument(
        "--mediamtx-binary",
        default=None,
        help="explicit MediaMTX binary for OBS/browser/mediamtx sources",
    )
    p_resolve.add_argument(
        "--preflight-only",
        action="store_true",
        help="check requirements without starting the adapter",
    )
    p_resolve.add_argument(
        "--materialize",
        action="store_true",
        help="retain a finite platform media artifact; live platform URLs are refused",
    )
    p_resolve.add_argument(
        "--max-download-bytes",
        type=_positive_int,
        default=None,
        metavar="BYTES",
        help="hard byte ceiling for --materialize finite platform downloads",
    )
    p_resolve.add_argument(
        "--max-duration-seconds",
        type=_positive_int,
        default=None,
        metavar="SECONDS",
        help="hard duration ceiling for --materialize finite platform downloads",
    )
    _add_common(p_resolve)
    p_resolve.set_defaults(func=cmd_resolve_source)

    # run
    p_run = sub.add_parser("run", help="execute a workflow or pack")
    p_run.add_argument("pack", nargs="?", help="pack id or directory path")
    p_run.add_argument(
        "--workflow",
        default=None,
        help="portable Roboflow workflow JSON path (mutually exclusive with PACK)",
    )
    p_run.add_argument(
        "--max-price-wei",
        default=None,
        metavar="POSITIVE_INTEGER",
        help=(
            "optional exact command-wide native spend ceiling for gateway_sdk; "
            "enforced when SDK spend controls are available"
        ),
    )
    p_run.add_argument(
        "--allow-unpriced-gateway-spend",
        action="store_true",
        help=(
            "explicitly allow gateway_sdk applications without price metadata; priced "
            "authorizations still count toward --max-price-wei, but unpriced "
            "authorizations cannot be constrained by that ceiling"
        ),
    )
    p_run.add_argument(
        "--timeout-seconds",
        default=None,
        metavar="DECIMAL",
        help="optional Livepeer operation timeout in (0, 3600] seconds (default: 5)",
    )
    p_run.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="KEY=JSON_VALUE",
        help="workflow input override; repeat for multiple inputs",
    )
    p_run.add_argument(
        "--provider",
        choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
        default=None,
        help="Livepeer provider for workflows that contain Livepeer blocks",
    )
    _add_common(p_run)
    p_run.set_defaults(func=cmd_run)

    p_stream = sub.add_parser(
        "stream",
        help="execute a stock Roboflow InferencePipeline workflow",
        description=(
            "Execute a portable workflow with stock Roboflow InferencePipeline "
            "video execution."
        ),
    )
    p_stream.add_argument(
        "--workflow",
        required=True,
        metavar="PATH",
        help="portable Roboflow workflow JSON path",
    )
    p_stream.add_argument(
        "--source",
        required=True,
        metavar="SOURCE",
        help="stock InferencePipeline video source reference",
    )
    p_stream.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="KEY=JSON_VALUE",
        help="workflow parameter override; repeat for multiple inputs",
    )
    p_stream.add_argument(
        "--max-fps",
        type=_positive_float,
        default=None,
        metavar="POSITIVE_DECIMAL",
        help="optional stock pipeline frame-rate limit",
    )
    p_stream.add_argument(
        "--provider",
        default=None,
        metavar="endpoint|gateway_sdk",
        help="Livepeer provider for workflows that contain Livepeer blocks",
    )
    p_stream.add_argument(
        "--max-price-wei",
        default=None,
        metavar="POSITIVE_INTEGER",
        help="optional cumulative gateway_sdk native spend ceiling",
    )
    p_stream.add_argument(
        "--allow-unpriced-gateway-spend",
        action="store_true",
        help="explicitly allow gateway_sdk applications without price metadata",
    )
    p_stream.add_argument(
        "--operation-timeout-seconds",
        default=None,
        metavar="POSITIVE_DECIMAL",
        help="Livepeer operation timeout in (0, 3600] seconds (default: 5)",
    )
    _add_json(p_stream)
    p_stream.set_defaults(func=cmd_stream)

    p_resume = sub.add_parser("resume", help="resume a suspended workflow")
    p_resume.add_argument("token", help="checkpoint path from agent_input_required")
    p_resume.add_argument(
        "--input",
        required=True,
        metavar="JSON_OR_@FILE",
        help="agent response JSON or @file containing JSON",
    )
    _add_common(p_resume)
    p_resume.set_defaults(func=cmd_resume)

    # durable session reads
    p_status = sub.add_parser("status", help="read a durable session status")
    p_status.add_argument("session", help="session id or directory")
    p_status.add_argument("--sessions-root", default=DEFAULT_SESSIONS_ROOT)
    _add_json(p_status)
    p_status.set_defaults(func=cmd_status)

    p_events = sub.add_parser("events", help="snapshot, tail, or follow session events")
    p_events.add_argument("session", help="session id or directory")
    p_events.add_argument("--sessions-root", default=DEFAULT_SESSIONS_ROOT)
    event_mode = p_events.add_mutually_exclusive_group()
    event_mode.add_argument("--tail", type=int, default=None, metavar="N")
    event_mode.add_argument("--follow", action="store_true")
    p_events.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="stop following after this many seconds",
    )
    p_events.add_argument("--poll-interval", type=float, default=0.25)
    _add_json(p_events)
    p_events.set_defaults(func=cmd_events)

    p_artifacts = sub.add_parser("artifacts", help="list or retrieve session artifacts")
    artifact_sub = p_artifacts.add_subparsers(dest="artifacts_command", metavar="<operation>")
    p_artifacts_list = artifact_sub.add_parser("list", help="list manifest artifacts")
    p_artifacts_list.add_argument("session", help="session id or directory")
    p_artifacts_list.add_argument("--sessions-root", default=DEFAULT_SESSIONS_ROOT)
    _add_json(p_artifacts_list)
    p_artifacts_list.set_defaults(func=cmd_artifacts_list)
    p_artifacts_get = artifact_sub.add_parser(
        "get",
        help="verify and retrieve one manifest artifact",
    )
    p_artifacts_get.add_argument("session", help="session id or directory")
    p_artifacts_get.add_argument(
        "artifact",
        help="artifact id, artifact URI, or manifest filename",
    )
    p_artifacts_get.add_argument("--sessions-root", default=DEFAULT_SESSIONS_ROOT)
    p_artifacts_get.add_argument("--output", default=None, help="copy to this path/directory")
    _add_json(p_artifacts_get)
    p_artifacts_get.set_defaults(func=cmd_artifacts_get)

    # direct one-shot helpers
    for verb, positional, function in (
        ("transcribe", "audio", cmd_transcribe),
        ("analyze", "image", cmd_analyze),
    ):
        direct = sub.add_parser(verb, help=f"run one {verb} capability call")
        direct.add_argument(positional, help=f"local {positional} file")
        direct.add_argument(
            "--provider",
            required=True,
            choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER),
            help="provider is explicit; no cross-provider fallback",
        )
        direct.add_argument("--capability", default=None)
        direct.add_argument("--offering", default=None)
        direct.add_argument(
            "--max-total-units",
            type=_positive_int,
            default=1 if verb == "analyze" else None,
            help=(
                "hard provider work-unit cap for the complete helper call"
                + (" (paid image understanding requires exactly 1)" if verb == "analyze" else "")
            ),
        )
        direct.add_argument(
            "--max-price-wei",
            default=None,
            metavar="INTEGER",
            help=(
                "optional gateway_sdk command-wide cumulative native spend ceiling"
            ),
        )
        direct.add_argument(
            "--allow-unpriced-gateway-spend",
            action="store_true",
            help=(
                "explicitly allow gateway_sdk applications without price metadata; "
                "unpriced authorizations are outside --max-price-wei"
            ),
        )
        direct.add_argument(
            "--timeout-seconds",
            default=None,
            metavar="DECIMAL",
            help="optional command timeout in seconds (default 5; maximum 3600)",
        )
        if verb == "analyze":
            direct.add_argument("--prompt", default="", help="optional context prompt")
        _add_json(direct)
        direct.set_defaults(func=function)

    # eject
    p_eject = sub.add_parser("eject", help="write an editable workflow.json + source map")
    p_eject.add_argument("pack", help="pack id or directory path")
    p_eject.add_argument(
        "--output",
        default=None,
        help="output workflow path (default: ./<pack>-workflow.json)",
    )
    _add_common(p_eject)
    p_eject.set_defaults(func=cmd_eject)

    # list
    p_list = sub.add_parser("list", help="list available packs and templates")
    _add_common(p_list)
    p_list.set_defaults(func=cmd_list)

    # version
    p_version = sub.add_parser("version", help="print platform versions")
    _add_common(p_version)
    p_version.set_defaults(func=cmd_version)

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point. Returns a process exit code (0 ok / 1 failure / 2 usage).

    Finite JSON commands execute behind an output boundary.  Stock workflow
    dependencies may install logging handlers which retain the pre-redirection
    stdout object, so logging is disabled as well as Python stdout/stderr being
    isolated.  Only the parsed product envelope is copied to public stdout.
    Streaming ``events --follow`` and ``stream --json`` retain their explicitly
    versioned JSON Lines contracts.
    """

    actual_argv = list(sys.argv[1:] if argv is None else argv)
    json_requested = "--json" in actual_argv
    streaming_json = _requested_streaming_json(actual_argv)
    if not json_requested or streaming_json:
        try:
            return _main(actual_argv)
        except _StreamOutputClosed:
            return 0

    public_stdout = sys.stdout
    captured_stdout = io.StringIO()
    captured_stderr = io.StringIO()
    previous_logging_disable = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with contextlib.redirect_stdout(captured_stdout), contextlib.redirect_stderr(
            captured_stderr
        ):
            exit_code = _main(actual_argv)
    finally:
        logging.disable(previous_logging_disable)

    try:
        document = json.loads(captured_stdout.getvalue())
        if (
            not isinstance(document, dict)
            or document.get("schema_version") != CLI_SCHEMA_VERSION
        ):
            raise ValueError("not a livepeer CLI envelope")
    except (TypeError, ValueError, json.JSONDecodeError):
        result = (
            {"cost": unknown_run_cost()}
            if _requested_command(actual_argv) == "run"
            else {}
        )
        document = envelope(
            command=_requested_command(actual_argv),
            ok=False,
            result=result,
            error="command failed",
            compatibility={"error_code": "command_failed"},
            secret_values=_configured_secret_values(),
        )
        exit_code = 1
    public_stdout.write(json.dumps(document, indent=2) + "\n")
    public_stdout.flush()
    return exit_code


def _main(actual_argv: Sequence[str]) -> int:
    """Run one parsed command; JSON output is isolated by :func:`main`."""

    actual_argv = list(actual_argv)
    json_requested = "--json" in actual_argv
    parser = build_parser()
    try:
        args = parser.parse_args(actual_argv)
        if getattr(args, "env_file", None):
            from .entrypoint import load_project_dotenv

            load_project_dotenv(args.env_file)
        if not getattr(args, "command", None):
            raise CLIUsageError("a command is required")
        if not hasattr(args, "func"):
            raise CLIUsageError(f"{args.command} requires an operation")
        func: Callable[[argparse.Namespace], int] = args.func
        return func(args)
    except FiniteWorkflowError as exc:
        if json_requested:
            if _requested_command(actual_argv) == "stream":
                safe_result = dict(exc.safe_result)
                failure_guidance = (
                    capability_diagnostic(exc.code, summary=exc.summary) or {}
                )
                failure_guidance.pop("code", None)
                safe_result.update(failure_guidance)
                _emit_stream_terminal_error(
                    code=exc.code,
                    summary=exc.summary,
                    result=safe_result,
                )
                return 1
            safe_result = dict(exc.safe_result)
            if _requested_command(actual_argv) == "run" and "cost" not in safe_result:
                safe_result["cost"] = prepayment_run_cost()
            failure_guidance = capability_diagnostic(exc.code, summary=exc.summary) or {}
            failure_guidance.pop("code", None)
            safe_result.update(failure_guidance)
            failure_compatibility = {"error_code": exc.code, **failure_guidance}
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error=exc.summary,
                        compatibility=failure_compatibility,
                        secret_values=_configured_secret_values(),
                    ),
                    indent=2,
                )
                + "\n"
            )
        else:
            sys.stderr.write(f"{parser.prog}: {exc.code}: {exc.summary}\n")
        return 1
    except CLIUsageError as exc:
        if json_requested:
            if _requested_command(actual_argv) == "stream":
                _emit_stream_terminal_error(
                    code="usage_error",
                    summary=f"usage: {exc}",
                )
                return 2
            safe_result = (
                {"cost": prepayment_run_cost()}
                if _requested_command(actual_argv) == "run"
                else {}
            )
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error=f"usage: {exc}",
                        secret_values=_configured_secret_values(),
                    ),
                    indent=2,
                )
                + "\n"
            )
        else:
            parser.print_usage(sys.stderr)
            sys.stderr.write(f"{parser.prog}: error: {exc}\n")
        return 2
    except (PackError, SessionAccessError, OSError, ValueError, LookupError) as exc:
        if json_requested:
            if _requested_command(actual_argv) == "stream":
                safe_code, safe_summary = _unexpected_cli_error(exc)
                safe_guidance = _unexpected_cli_error_guidance(safe_code)
                _emit_stream_terminal_error(
                    code=safe_code,
                    summary=safe_summary,
                    result=safe_guidance,
                )
                return 1
            safe_result = (
                {"cost": unknown_run_cost()}
                if _requested_command(actual_argv) == "run"
                else {}
            )
            safe_code, safe_summary = _unexpected_cli_error(exc)
            safe_guidance = _unexpected_cli_error_guidance(safe_code)
            safe_result.update(safe_guidance)
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error=safe_summary,
                        compatibility={"error_code": safe_code, **safe_guidance},
                        secret_values=_configured_secret_values(),
                    ),
                    indent=2,
                )
                + "\n"
            )
        else:
            sys.stderr.write(f"{parser.prog}: {type(exc).__name__}: {exc}\n")
        return 1
    except Exception as exc:  # noqa: BLE001 - never leak traceback/secrets to an agent
        if json_requested:
            if _requested_command(actual_argv) == "stream":
                safe_code, safe_summary = _unexpected_cli_error(exc)
                safe_guidance = _unexpected_cli_error_guidance(safe_code)
                _emit_stream_terminal_error(
                    code=safe_code,
                    summary=safe_summary,
                    result=safe_guidance,
                )
                return 1
            safe_result = (
                {"cost": unknown_run_cost()}
                if _requested_command(actual_argv) == "run"
                else {}
            )
            safe_code, safe_summary = _unexpected_cli_error(exc)
            safe_guidance = _unexpected_cli_error_guidance(safe_code)
            safe_result.update(safe_guidance)
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error=safe_summary,
                        compatibility={"error_code": safe_code, **safe_guidance},
                        secret_values=_configured_secret_values(),
                    ),
                    indent=2,
                )
                + "\n"
            )
        else:
            sys.stderr.write(f"{parser.prog}: {type(exc).__name__}: {exc}\n")
        return 1


def _unexpected_cli_error(exc: BaseException) -> tuple[str, str]:
    plugin_loading = _workflows_plugin_loading_error(exc)
    if plugin_loading is not None:
        return plugin_loading
    if isinstance(exc, PackError):
        code = "pack_invalid"
    elif isinstance(exc, SessionAccessError):
        code = "session_access_failed"
    elif isinstance(exc, OSError):
        code = "file_access_failed"
    elif isinstance(exc, ValueError):
        code = "invalid_value"
    elif isinstance(exc, LookupError):
        code = "lookup_failed"
    else:
        code = "unexpected_cli_exception"
    return code, f"{type(exc).__name__}: {exc}"


def _unexpected_cli_error_guidance(code: str) -> dict[str, str]:
    if code == "workflows_plugin_import_failed":
        return {
            "suggested_fix": (
                "Install the workflow plugin module and make it importable, or "
                "remove it from WORKFLOWS_PLUGINS."
            )
        }
    return {}


def _workflows_plugin_loading_error(exc: BaseException) -> tuple[str, str] | None:
    if type(exc).__name__ != "PluginLoadingError":
        return None
    message = str(getattr(exc, "public_message", None) or exc)
    module = _plugin_name_from_loading_message(message)
    hint = "Install the workflow plugin module and make it importable."
    if module:
        return (
            "workflows_plugin_import_failed",
            f"workflow plugin {module!r} could not be imported. {hint}",
        )
    return "workflows_plugin_import_failed", f"{message} {hint}"


def _plugin_name_from_loading_message(message: str) -> str:
    match = re.search(r"workflow plugin `([^`]+)`", message)
    if match:
        return match.group(1)
    return ""


def _requested_command(argv: Sequence[str]) -> str:
    for value in argv:
        if value and not value.startswith("-"):
            return value
    return "usage"


def _requested_streaming_json(argv: Sequence[str]) -> bool:
    command = _requested_command(argv)
    return (command == "events" and "--follow" in argv) or command == "stream"


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "main",
    "build_parser",
    "cmd_analyze",
    "cmd_artifacts_get",
    "cmd_artifacts_list",
    "cmd_build",
    "cmd_capabilities",
    "cmd_blocks",
    "cmd_describe_block",
    "cmd_validate",
    "cmd_doctor",
    "cmd_events",
    "cmd_resolve_source",
    "cmd_run",
    "cmd_search",
    "cmd_status",
    "cmd_stream",
    "cmd_transcribe",
    "cmd_eject",
    "cmd_list",
    "cmd_version",
    "CLI_SCHEMA_VERSION",
    "CLI_EVENT_SCHEMA_VERSION",
    "PLUGIN_NAMESPACE",
    "DEFAULT_SESSIONS_ROOT",
]
