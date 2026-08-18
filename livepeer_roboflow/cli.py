"""The ``livepeer-roboflow`` agent API and operator CLI.

This is the operator/agent surface for the Livepeer + Roboflow platform (BUILD_PLAN §9 and
the spec "Validate, Doctor, Run" / "Agent Authoring Model"). It deliberately splits *static*
validation (``validate``) from *runtime* diagnostics (``doctor``):

* ``validate <pack>``   — static checks; no network. Manifest validates, workflow parses,
  plugin blocks import (best-effort — degrades to ``skipped`` when ``inference`` is
  unavailable), every step ``type`` is a registered block, every required capability task is
  present in ``runners.toml``, and template expansion is deterministic.
* ``doctor <pack>``     — runtime diagnostics against live runners/sources via the
  :class:`~livepeer_roboflow.capabilities.CapabilityBroker`. Emits agent-actionable entries
  ``{ok, step, capability, runner_url, message, suggested_fix}``.
* ``resolve-source``    — resolve and lifecycle-check any registered ingest URI, returning
  the normalized ``{video_uri, audio_tap, timebase}`` plan.
* ``run <pack>``        — create a session and execute it under the
  :class:`~livepeer_roboflow.session_runtime.SessionRuntime`, printing the product contract
  ``{session_id, state, events, artifacts, search, status}``.
* ``eject <pack>``      — write the fully-expanded editable ``workflow.json`` + source map.
* ``list``              — list available packs and graph templates.
* ``version``           — print the platform + session-runtime versions.

Finite subcommands accept ``--json`` and emit the versioned ``livepeer.cli.v1``
envelope.  ``events --follow --json`` emits versioned NDJSON records.  Exit
codes are stable: ``0`` success, ``1`` operational failure, ``2`` usage error.
``main(argv=None) -> int`` is the single entry point used by both
``python -m livepeer_roboflow`` and the ``livepeer-roboflow`` console script.
"""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import replace
import hashlib
import io
import json
import logging
import math
import os
import shutil
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from . import SESSION_RUNTIME_VERSION, __version__
from .block_catalog import catalog_document, describe_installed_block
from .capabilities import (
    ENDPOINT_PROVIDER,
    FOUNDATION_DISCOVERY_URL_ENV,
    GATEWAY_SDK_PROVIDER,
    RUNNER_PROVIDER,
    VISION_SCREEN_TASK,
    CapabilityBroker,
    CapabilityManifestEntry,
    CapabilityRegistry,
    EndpointProvider,
    ExistingClientEndpointTransport,
    FoundationDiscoveryClient,
    FoundationDiscoveryError,
    GatewaySDKProvider,
    gateway_configuration_fields_present,
    gateway_sdk_doctor,
    LivepeerCapabilityClient,
    RunnerProvider,
    build_capability_registry,
    load_runners_toml,
    registry_from_foundation,
)
from .capabilities.discovery import DEFAULT_RUNNERS_TOML
from .capabilities.discovery import AUDIO_STREAM_TASK
from .cli_contract import CLI_EVENT_SCHEMA_VERSION, CLI_SCHEMA_VERSION, envelope, event_record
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
from .ingest import default_registry
from .inference_environment import configure_workflow_only_inference
from .finite_workflow import (
    FiniteWorkflowError,
    GATEWAY_M5_REVIEWED_APPLICATION,
    GATEWAY_ROUTE_DISCOVERY_FAILURE_SCHEMA_VERSION,
    GATEWAY_ROUTE_DISCOVERY_PRODUCER,
    GATEWAY_ROUTE_OBSERVATION_SCHEMA_VERSION,
    create_gateway_text_completion_adapter,
    create_recorded_local_text_completion_adapter,
    cost_from_capability_result,
    load_gateway_route_observation,
    load_finite_workflow,
    parse_gateway_timeout_seconds,
    parse_max_price_wei,
    parse_typed_workflow_inputs,
    prepayment_run_cost,
    run_finite_workflow,
    unknown_run_cost,
    validate_installed_stock_graph,
    validate_gateway_route_discovery_failure,
    validate_finite_workflow,
    validate_public_workflow,
)
from .packs import DEFAULT_PACKS_ROOT, PackError, list_packs, load_pack
from .resources import asset_path
from .session_runtime import SessionRuntime
from .session_runtime.timebase import MediaTimebase
from .templates import TEMPLATES, eject_workflow
from .workflow_executor import (
    load_workflow_json,
    run_workflow,
    workflow_contains_livepeer_block,
)

# Plugin namespace + step-type prefix used by the meeting-memory workflow blocks.
PLUGIN_NAMESPACE = "roboflow_livepeer_blocks"

# Default location for runtime session output.
DEFAULT_SESSIONS_ROOT = "artifacts/sessions"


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

    # 4) Broker-bound tasks must exist in runners.toml. Provider-bound tasks
    # are validated structurally here and resolved live by ``doctor``.
    try:
        config = load_runners_toml(args.runners_toml)
        broker = CapabilityBroker(config)
        known_tasks = set(broker.tasks())
        refs = _required_capability_refs(pack)
        broker_required = [
            str(getattr(ref, "task"))
            for ref in refs
            if getattr(ref, "binding", "broker") == "broker"
        ]
        provider_required = [
            ref for ref in refs if getattr(ref, "binding", "broker") == "provider"
        ]
        missing = [task for task in broker_required if task not in known_tasks]
        invalid_provider = [
            str(getattr(ref, "task", ""))
            for ref in provider_required
            if (
                (
                    not str(getattr(ref, "provider_capability", "") or "").strip()
                    and str(getattr(ref, "task", ""))
                    != "vision.screen_understanding"
                )
                or not str(getattr(ref, "interaction_mode", "") or "").strip()
            )
        ]
        if missing or invalid_provider:
            add(
                "capabilities_resolvable",
                False,
                (
                    (
                        f"required broker task(s) absent from {args.runners_toml}: "
                        f"{', '.join(missing)}. "
                    )
                    if missing
                    else ""
                )
                + (
                    "provider-bound task(s) lack provider_capability/interaction_mode: "
                    f"{', '.join(invalid_provider)}."
                    if invalid_provider
                    else ""
                ),
                detail={
                    "broker_required": broker_required,
                    "provider_required": [
                        str(getattr(ref, "task")) for ref in provider_required
                    ],
                    "known": sorted(known_tasks),
                },
            )
        else:
            add(
                "capabilities_resolvable",
                True,
                (
                    f"{len(broker_required)} broker task(s) are present in "
                    f"{args.runners_toml}; {len(provider_required)} provider task(s) "
                    "have explicit discovery contracts."
                ),
                detail={
                    "broker_required": broker_required,
                    "provider_required": [
                        str(getattr(ref, "task")) for ref in provider_required
                    ],
                },
            )
    except FileNotFoundError:
        add("capabilities_resolvable", False, f"runners config '{args.runners_toml}' not found.")
    except Exception as exc:  # noqa: BLE001 - bad toml shouldn't crash validate
        add("capabilities_resolvable", False, f"could not load '{args.runners_toml}': {exc}")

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


def _prepare_public_finite_workflow(
    path: Path,
    args: argparse.Namespace,
    *,
    infer_configuration: bool,
) -> tuple[Any, str, float | str]:
    """Load and validate one finite workflow for both public command verbs."""

    configure_workflow_only_inference(plugin=PLUGIN_NAMESPACE)
    workflow = load_finite_workflow(path)
    inputs = parse_typed_workflow_inputs(workflow, getattr(args, "input", []) or [])
    provider = getattr(args, "provider", None)
    if provider is None and infer_configuration:
        candidate = inputs.get("provider")
        provider = candidate if isinstance(candidate, str) else None
    if provider is None:
        raise FiniteWorkflowError(
            "provider_invalid", "finite workflow validation requires an explicit provider"
        )
    max_cost_usd = getattr(args, "max_cost_usd", None)
    if infer_configuration:
        if provider != GATEWAY_SDK_PROVIDER and max_cost_usd is None:
            max_cost_usd = 0.0 if provider == RUNNER_PROVIDER else None
    max_price_wei = getattr(args, "max_price_wei", None)
    if provider == GATEWAY_SDK_PROVIDER:
        if max_cost_usd is not None:
            raise FiniteWorkflowError(
                "gateway_usd_ceiling_unsupported",
                "gateway_sdk requires the enforceable --max-price-wei native budget",
            )
        if max_price_wei is None:
            raise FiniteWorkflowError(
                "budget_invalid",
                "gateway_sdk finite execution requires --max-price-wei",
            )
        selected_budget: float | str = parse_max_price_wei(max_price_wei)
    else:
        if max_cost_usd is None:
            raise FiniteWorkflowError(
                "budget_invalid", "finite workflow validation requires --max-cost-usd"
            )
        selected_budget = float(max_cost_usd)
    timeout_seconds = getattr(args, "timeout_seconds", None)
    if provider != GATEWAY_SDK_PROVIDER and any(
        value is not None for value in (max_price_wei, timeout_seconds)
    ):
        raise FiniteWorkflowError(
            "provider_incompatible",
            "--max-price-wei and --timeout-seconds are gateway_sdk-only",
        )
    if max_price_wei is not None:
        parse_max_price_wei(max_price_wei)
    if provider == GATEWAY_SDK_PROVIDER:
        parse_gateway_timeout_seconds(
            timeout_seconds if timeout_seconds is not None else "5"
        )
    validated = validate_finite_workflow(
        workflow,
        inputs=inputs,
        provider=provider,
        max_cost_usd=max_cost_usd,
        max_price_wei=max_price_wei,
        require_stock_parser=True,
    )
    return validated, provider, selected_budget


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


# ======================================================================================
# doctor
# ======================================================================================


def _source_involves_vdo(source: str) -> bool:
    """Return True when a ``--source`` value implies the VDO bridge."""

    s = (source or "").strip().lower()
    return (
        s in ("", "auto")
        or s.startswith("vdo")
        or s.startswith("stream_")
        or "vdo" in s
    )


def _resolve_run_signaling_server(source: str, signaling_server: str) -> str:
    """Preserve the old VDO auto default for the session-runtime run path."""

    if signaling_server:
        return signaling_server
    if _source_involves_vdo(source):
        return os.environ.get("VDO_SIGNALING_SERVER_URL", "") or ""
    return ""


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
                "runner_url": "",
                "message": pack_error or f"could not load pack '{args.pack}'.",
                "suggested_fix": "Check the pack id/path and that pack.yaml + workflow.json exist.",
            }
        )
        result = {"command": "doctor", "pack": args.pack, "source": args.source, "ok": False, "checks": entries}
        _emit_doctor(result, as_json=args.json)
        return 1
    # Build the capability broker from runners.toml.
    broker: Optional[CapabilityBroker] = None
    try:
        broker = CapabilityBroker(load_runners_toml(args.runners_toml))
    except Exception as exc:  # noqa: BLE001
        entries.append(
            {
                "ok": False,
                "step": "capabilities",
                "capability": "runners.toml",
                "runner_url": args.runners_toml,
                "message": f"could not load capability config '{args.runners_toml}': {exc}",
                "suggested_fix": "Ensure runners.toml exists at the repo root and is valid TOML.",
            }
        )

    # 1) Required capabilities: probe local bindings, or resolve the explicitly
    # selected provider without initiating paid inference.
    if broker is not None:
        if args.provider:
            entries.extend(_doctor_provider_checks(args, pack, broker))
        else:
            for task in _required_capability_tasks(pack):
                try:
                    probe = broker.probe(task, timeout=args.timeout)
                    entries.append(broker.doctor_entry(task, probe))
                except Exception as exc:  # noqa: BLE001 - probe must never crash doctor
                    entries.append(
                        {
                            "ok": False,
                            "step": task,
                            "capability": task,
                            "runner_url": "",
                            "message": f"capability probe raised: {exc}",
                            "suggested_fix": f"Verify '{task}' is bound correctly in runners.toml.",
                        }
                    )

        # Optional capabilities: probe but never fail the aggregate on them.
        for task in _optional_capability_tasks(pack):
            if args.provider == GATEWAY_SDK_PROVIDER:
                diagnostic = gateway_sdk_doctor(
                    os.environ,
                    network_discovery=bool(args.network_discovery),
                    application=args.gateway_application,
                    timeout=args.timeout,
                    target_execution_mode="single_shot",
                    reviewed_application=GATEWAY_M5_REVIEWED_APPLICATION,
                )
                entries.append(
                    _gateway_sdk_doctor_entry(task, diagnostic, optional=True)
                )
                continue
            try:
                probe = broker.probe(task, timeout=args.timeout)
                entry = broker.doctor_entry(task, probe)
            except Exception as exc:  # noqa: BLE001
                entry = {
                    "ok": False,
                    "step": task,
                    "capability": task,
                    "runner_url": "",
                    "message": f"optional capability probe raised: {exc}",
                    "suggested_fix": "",
                }
            entry["optional"] = True
            entries.append(entry)

    # 2) Source preflight through the same adapter registry used by SessionRuntime.
    entries.append(_doctor_source_adapter_check(args))

    # 3) Artifact sink writable (can create the sessions dir).
    entries.append(_doctor_artifact_sink_check(args))

    # 4) Search sink reachable (writable sessions dir is sufficient for the local sink).
    entries.append(_doctor_search_sink_check(args, pack))

    # 5) Budget configured (pack.runtime.budget).
    entries.append(_doctor_budget_check(pack))

    # 6) Secrets present.
    entries.append(_doctor_secrets_check())

    # Aggregate ok = every non-optional, non-advisory entry ok. Advisory entries
    # come from the explicit T1 ``runner`` provider, whose capabilities may be
    # recorded or served by an optional self-hosted binding; they never gate the
    # guided development flow.
    aggregate_ok = all(
        e.get("ok", False)
        for e in entries
        if not e.get("optional") and not e.get("advisory")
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


# Under the T1 ``runner`` provider these capabilities are REAL self-hosted calls
# whose bindings gate the diagnosis. Meeting-memory finite-source audio is also
# real under Decision 012 and is handled contextually in _doctor_provider_checks.
# Everything else is served by a deterministic recorded provider on the bounded
# Auto-Clipper run, so its probe is advisory (Decision 011).
RUNNER_REAL_TASKS = {"vision.screen_understanding"}


def _doctor_provider_checks(
    args: argparse.Namespace,
    pack: Any,
    broker: CapabilityBroker,
) -> List[Dict[str, Any]]:
    """Check an explicit provider without executing a paid capability.

    The endpoint path resolves a real LOC route for every required task.  That
    is the correct preflight boundary for dynamically routed workers: probing
    the static Docker service names in ``runners.toml`` would diagnose the
    wrong execution path.  The signer-backed path validates configuration but
    deliberately leaves reservation/payment to the bounded run.
    """

    refs = _required_capability_refs(pack)
    tasks = _required_capability_tasks(pack)
    if args.provider == RUNNER_PROVIDER:
        # ``runner`` is the explicit, non-paid T1 development provider
        # (Decision 010/011). It never routes through the paid Livepeer data
        # plane. Vision is a REAL self-hosted call and its binding is required:
        # its probe gates the diagnosis. Transcription and ranking are served by
        # deterministic recorded providers, so their probes are advisory and a
        # missing runner binding for them does not fail the guided flow. The
        # bounded run remains the real check.
        entries: List[Dict[str, Any]] = []
        for task in tasks:
            finite_meeting_audio = (
                pack.pack_id == "meeting-memory"
                and task == AUDIO_STREAM_TASK
            )
            required = task in RUNNER_REAL_TASKS or finite_meeting_audio
            advisory = not required
            try:
                if finite_meeting_audio:
                    probe = broker.probe(
                        task,
                        timeout=args.timeout,
                        execution_mode="bounded_http_at_eof",
                    )
                else:
                    probe = broker.probe(task, timeout=args.timeout)
                entry = broker.doctor_entry(task, probe)
                if entry.get("ok"):
                    entry["message"] = (
                        f"self-hosted runner ready: {entry['message']}"
                    )
                elif advisory:
                    entry["message"] = (
                        f"{entry['message']} (advisory: this capability is served by "
                        "a recorded T1 provider on the bounded run)"
                    )
                else:
                    entry["message"] = (
                        f"{entry['message']} "
                        + (
                            "(required: finite meeting-memory runner mode uses one "
                            "real bounded EOF transcription call)"
                            if finite_meeting_audio
                            else "(required: the T1 runner path runs real self-hosted "
                            "vision over one extracted frame)"
                        )
                    )
                entry["provider"] = RUNNER_PROVIDER
                entry["paid"] = False
                entry["t2_eligible"] = False
                entry["advisory"] = advisory
                entries.append(entry)
            except Exception as exc:  # noqa: BLE001 - diagnostic boundary
                entries.append(
                    {
                        "ok": False,
                        "step": task,
                        "capability": task,
                        "runner_url": "",
                        "provider": RUNNER_PROVIDER,
                        "paid": False,
                        "t2_eligible": False,
                        "advisory": advisory,
                        "message": (
                            f"runner probe unavailable: {exc}"
                            + (
                                " (required: the canonical bounded audio endpoint must "
                                "be reachable for finite meeting-memory T1)"
                                if finite_meeting_audio
                                else " (required: real self-hosted vision binding must "
                                "be reachable for the T1 runner Auto-Clipper path)"
                                if required
                                else " (advisory: T1 runner uses a recorded provider "
                                "for this capability)"
                            )
                        ),
                        "suggested_fix": (
                            f"Configure the already-running bounded audio runner for "
                            f"{task!r} via runners.toml or its URL override."
                            if finite_meeting_audio
                            else f"Start the self-hosted vision runner for {task!r} via "
                            "runners.toml or its URL override before the runner run."
                            if required
                            else f"Optionally start a self-hosted runner for {task!r}; "
                            "not required when the recipe records this capability."
                        ),
                    }
                )
        return entries
    if args.provider == ENDPOINT_PROVIDER:
        try:
            from roboflow_livepeer_blocks.providers import LivepeerModulesProvider

            provider = LivepeerModulesProvider.from_env()
            catalog = provider.discover()
        except Exception as exc:  # noqa: BLE001 - doctor reports configuration/discovery
            return [
                {
                    "ok": False,
                    "step": task,
                    "capability": task,
                    "runner_url": "",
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
                    binding = broker.resolve(task)
                    interaction_mode = (
                        "ws-realtime@v0"
                        if task == "audio.transcribe.stream"
                        else "http-reqresp@v0"
                        if task == "vision.screen_understanding"
                        else None
                    )
                    capability = str(binding.capability or "")
                    if task == "vision.screen_understanding":
                        offering = provider.choose_image_understanding()
                    else:
                        offering = catalog.find(
                            capability=capability,
                            offering=binding.offering,
                            interaction_mode=interaction_mode,
                        )
                route = provider.require_route(offering)
                runner_url = str(route.get("worker_url") or "")
                entries.append(
                    {
                        "ok": bool(runner_url),
                        "step": task,
                        "capability": task,
                        "runner_url": runner_url,
                        "message": (
                            "LOC route resolved for "
                            f"{offering.capability}/{offering.offering}; "
                            "paid execution was not started by doctor."
                        ),
                        "suggested_fix": (
                            ""
                            if runner_url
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
                        "runner_url": "",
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
            target_execution_mode="single_shot",
            reviewed_application=GATEWAY_M5_REVIEWED_APPLICATION,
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
        "runner_url": "",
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
            target_execution_mode="single_shot",
            reviewed_application=GATEWAY_M5_REVIEWED_APPLICATION,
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
    template_dirs = (
        asset_path("ingest/templates"),
        Path.home() / ".config" / "livepeer-agent-media" / "ingest",
    )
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
    try:
        broker = CapabilityBroker(load_runners_toml(args.runners_toml))
        capabilities = {"ok": True, "tasks": list(broker.tasks()), "error": None}
    except Exception as exc:  # noqa: BLE001
        capabilities = {
            "ok": False,
            "tasks": [],
            "error": f"{type(exc).__name__}: {exc}",
        }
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
            f"  capabilities: {len(item['capabilities']['tasks'])} configured tasks\n"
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
            "runner_url": args.source,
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
    return {
        "ok": False,
        "step": "source",
        "capability": f"media.source.{selected.get('adapter_id', 'unresolved')}",
        "runner_url": args.source,
        "message": message,
        "suggested_fix": "; ".join(actions) or "Check the URI and adapter requirements.",
        "adapter": selected or None,
    }


def cmd_resolve_source(args: argparse.Namespace) -> int:
    """Resolve a source URI and prove adapter lifecycle without retaining it."""

    registry = default_registry(mediamtx_binary_path=args.mediamtx_binary)
    preflight = list(registry.preflight(args.source))
    payload: Dict[str, Any] = {
        "command": "resolve-source",
        "source": args.source,
        "ok": False,
        "preflight": preflight,
        "plan": None,
        "lifecycle": {
            "started": False,
            "stopped": False,
            "retained": False,
        },
        "error": None,
        "suggested_fix": "",
    }
    passing = [row for row in preflight if row.get("ok") is True]
    if args.preflight_only:
        payload["ok"] = bool(passing)
        if not passing:
            payload["error"] = "no matching source adapter passed preflight"
            actions = [
                action
                for row in preflight
                for action in (row.get("actions") or [])
            ]
            payload["suggested_fix"] = "; ".join(dict.fromkeys(actions))
        _emit_resolve_source(payload, as_json=args.json)
        return 0 if payload["ok"] else 1

    session_dir = Path(args.session_dir)
    session_dir.mkdir(parents=True, exist_ok=True)
    resolved = None
    try:
        resolved = registry.resolve_source(
            args.source,
            session_id=args.session_id,
            session_dir=session_dir,
            timebase=MediaTimebase.now(),
        )
        payload["plan"] = resolved.plan.as_dict()
        payload["lifecycle"]["started"] = True
        payload["ok"] = True
    except Exception as exc:  # noqa: BLE001 - stable diagnostic envelope
        payload["error"] = f"{type(exc).__name__}: {exc}"
        actions = [
            action
            for row in preflight
            for action in (row.get("actions") or [])
        ]
        payload["suggested_fix"] = (
            "; ".join(dict.fromkeys(actions))
            or "Run doctor with the same URI and install the reported requirements."
        )
    finally:
        if resolved is not None:
            resolved.stop()
            payload["lifecycle"]["stopped"] = True
    _emit_resolve_source(payload, as_json=args.json)
    return 0 if payload["ok"] else 1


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
            "runner_url": str(sessions_root),
            "message": f"Artifact sink is writable at {sessions_root}.",
            "suggested_fix": "",
        }
    except OSError as exc:
        return {
            "ok": False,
            "step": "artifacts",
            "capability": "artifact.sink.local",
            "runner_url": str(sessions_root),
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
            "runner_url": "",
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
            "runner_url": str(sessions_root),
            "message": f"Search sink is writable (local) under {sessions_root}.",
            "suggested_fix": "",
        }
    except OSError as exc:
        return {
            "ok": False,
            "step": "search",
            "capability": "search.index.local",
            "runner_url": str(sessions_root),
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
            "runner_url": "",
            "message": f"Budget policy configured ({detail or 'bounded session'}).",
            "suggested_fix": "",
        }
    return {
        "ok": False,
        "step": "budget",
        "capability": "runtime.budget",
        "runner_url": "",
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
        "runner_url": "",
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
    "output_dir",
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


def cmd_run(args: argparse.Namespace) -> int:
    """Run a pack under the session runtime and print the product contract."""

    if getattr(args, "workflow", None):
        return _cmd_run_workflow(args)
    if getattr(args, "recorded_local", False):
        raise CLIUsageError("--recorded-local is only valid with run --workflow")
    if not getattr(args, "pack", None):
        raise CLIUsageError("run requires a pack or --workflow PATH")
    if args.provider is None:
        # Preserve the established pack-only compatibility default. Arbitrary
        # workflow execution below requires an explicit provider.
        args.provider = ENDPOINT_PROVIDER

    try:
        pack = load_pack(args.pack, packs_root=args.packs_root)
    except PackError as exc:
        _emit(
            {"command": args.command, "pack": args.pack, "ok": False, "error": str(exc)},
            as_json=args.json,
            render=lambda p: f"run {p['pack']}: FAILED to load pack: {p['error']}",
        )
        return 1
    if args.max_cost_usd == 0 and args.provider != RUNNER_PROVIDER:
        raise CLIUsageError(
            "--max-cost-usd 0 is only valid with the non-paid runner provider"
        )
    if args.max_cost_usd is not None:
        pack.manifest.runtime.budget.max_cost_usd = args.max_cost_usd
    requested_duration = (
        float(args.duration)
        if args.duration is not None
        else float(pack.manifest.runtime.default_duration_seconds)
    )
    effective_max_fps = float(args.max_fps)
    runner_single_frame_cap = (
        args.provider == RUNNER_PROVIDER and pack.pack_id == "meeting-memory"
    )
    if runner_single_frame_cap:
        # The portable meeting-memory vision block intentionally permits one
        # bounded image-understanding operation for the direct runner path.
        # Keep the stock pipeline below one additional sampling interval for
        # the requested session window so it cannot open a second operation.
        one_frame_max_fps = math.nextafter(1.0 / requested_duration, 0.0)
        effective_max_fps = min(effective_max_fps, one_frame_max_fps)
    input_overrides = _parse_pack_input_overrides(pack, args.input)

    session_dir = Path(args.session_dir) if args.session_dir else _default_session_dir(
        args.sessions_root, None
    )

    # Build the capability broker. Required pack capabilities must never silently fall
    # back to block defaults when discovery configuration is unavailable.
    try:
        broker = CapabilityBroker(load_runners_toml(args.runners_toml))
    except Exception as exc:
        raise ValueError(
            f"could not load capability bindings from {args.runners_toml}: {exc}"
        ) from exc

    params: Dict[str, Any] = {
        "source": args.source,
        "provider": args.provider,
        "duration_seconds": requested_duration,
        "max_fps": effective_max_fps,
        "audio_max_total_units": (
            args.audio_max_total_units
            if args.audio_max_total_units is not None
            else max(1, int(math.ceil(requested_duration))) + 4
        ),
    }
    configured_vision_backend = os.environ.get("LIVEPEER_VISION_BACKEND", "").strip()
    if configured_vision_backend and args.provider == RUNNER_PROVIDER:
        # Direct runner transport is available only under the explicit
        # development provider. Production providers never consume this
        # self-hosted override.
        params["vision_backend"] = configured_vision_backend
    params.update(input_overrides)
    if args.command == "run":
        # Compatibility for pre-adapter callers. The clean run-session surface
        # expresses capture only through --source / resolve-source.
        params["signaling_server"] = _resolve_run_signaling_server(
            args.source,
            getattr(args, "signaling_server", "") or "",
        )

    runtime = SessionRuntime()
    error: Optional[str] = None
    try:
        result = runtime.run(
            pack,
            params,
            session_dir=session_dir,
            broker=broker,
            duration_seconds=requested_duration,
        )
        state = result.state
        contract = _run_contract(result)
    except Exception as exc:  # noqa: BLE001 - runtime re-raises on failure; report it
        error = f"{type(exc).__name__}: {exc}"
        state = "failed"
        # Surface whatever status.json the runtime managed to write.
        status_path = session_dir / "status.json"
        contract = {
            "session_id": _read_session_id(status_path),
            "state": state,
            "events": {"path": str(session_dir / "events.jsonl"), "count": 0},
            "artifacts": {"manifest_path": str(session_dir / "artifact-manifest.json")},
            "search": {"index_path": None, "doc_count": 0},
            "status": str(status_path),
            "error": error,
        }

    budgets = {
        "max_fps": effective_max_fps,
        "audio_max_total_units": params["audio_max_total_units"],
        "max_cost_usd": pack.manifest.runtime.budget.max_cost_usd,
    }
    if effective_max_fps != float(args.max_fps):
        budgets.update(
            {
                "requested_max_fps": float(args.max_fps),
                "runner_single_frame_cap": True,
            }
        )
    payload = {
        "command": args.command,
        "pack": pack.pack_id,
        "provider": args.provider,
        "budgets": budgets,
        "inputs": input_overrides,
        "ok": state == "completed",
        **contract,
    }
    _emit(payload, as_json=args.json, render=_render_run)
    return 0 if state == "completed" else 1


def _finite_workflow_adapter(
    args: argparse.Namespace,
    validated: Any,
) -> Any:
    """Resolve an adapter after all workflow/input/graph checks pass.

    The explicit runner fixture is local, recorded, non-paid, T1-only, and can
    never satisfy production/T2 evidence. Production gateway execution owns
    discovery, budget preflight, and bounded candidate iteration inside this
    one command.
    """

    if getattr(args, "recorded_local", False):
        if args.provider != RUNNER_PROVIDER:
            raise FiniteWorkflowError(
                "recorded_local_provider_mismatch",
                "--recorded-local requires --provider runner",
            )
        return create_recorded_local_text_completion_adapter()
    if args.provider == GATEWAY_SDK_PROVIDER:
        return create_gateway_text_completion_adapter(
            max_price_wei=parse_max_price_wei(args.max_price_wei),
            timeout_seconds=parse_gateway_timeout_seconds(
                args.timeout_seconds if args.timeout_seconds is not None else "5"
            ),
            environ=os.environ,
        )
    raise FiniteWorkflowError(
        "provider_incompatible",
        f"provider {args.provider!r} has no configured text.completion binding",
    )


def _cmd_run_workflow(args: argparse.Namespace) -> int:
    if args.pack:
        raise CLIUsageError("run accepts either PACK or --workflow PATH, not both")
    if args.source != "auto" or args.duration is not None:
        raise CLIUsageError(
            "workflow execution does not accept --source or --duration"
        )
    workflow = load_workflow_json(Path(args.workflow))
    if (
        workflow_contains_livepeer_block(workflow)
        and args.provider == GATEWAY_SDK_PROVIDER
    ):
        if args.max_cost_usd is not None:
            raise FiniteWorkflowError(
                "gateway_usd_ceiling_unsupported",
                "gateway_sdk requires the enforceable --max-price-wei native budget",
            )
    if getattr(args, "recorded_local", False):
        raise CLIUsageError(
            "--recorded-local is not supported by generic workflow execution"
        )
    result = run_workflow(
        workflow,
        input_entries=getattr(args, "input", []) or [],
        provider=args.provider,
        max_price_wei=args.max_price_wei,
        timeout_seconds=args.timeout_seconds,
    )
    payload = {
        "command": "run",
        "workflow": str(Path(args.workflow)),
        "provider": args.provider if result.contains_livepeer_blocks else None,
        "ok": True,
        "state": "completed",
        "outputs": list(result.outputs),
        "contains_livepeer_blocks": result.contains_livepeer_blocks,
        "workflow_sha256": result.workflow_sha256,
        "inputs_sha256": result.inputs_sha256,
    }
    _emit(payload, as_json=args.json, render=_render_workflow_run)
    return 0


def _render_workflow_run(payload: Dict[str, Any]) -> str:
    return (
        f"run {payload['workflow']}: {payload['state'].upper()}\n"
        f"  outputs: {len(payload['outputs'])}\n"
        f"  workflow: {payload['workflow_sha256']}"
    )


def _render_finite_run(payload: Dict[str, Any]) -> str:
    return (
        f"run {payload['workflow']}: {payload['state'].upper()}\n"
        f"  session_id: {payload['session_id']}\n"
        f"  result:     {payload['result_sha256']}\n"
        f"  artifacts:  {payload['artifacts']['manifest_path']}\n"
        f"  status:     {payload['status']}"
    )


def _run_contract(result: Any) -> Dict[str, Any]:
    """Map a :class:`SessionResult` to the spec's product contract dict."""

    return {
        "session_id": result.session_id,
        "state": result.state,
        "degraded": getattr(result, "degraded", False),
        "degradation_reasons": getattr(result, "degradation_reasons", []),
        "events": {"path": result.events_path, "count": result.event_count},
        "artifacts": {"manifest_path": result.artifact_manifest_path},
        "search": {
            "index_path": result.search_index_path,
            "doc_count": result.search_doc_count,
        },
        "status": result.status_path,
        "error": result.error,
    }


def _read_session_id(status_path: Path) -> Optional[str]:
    try:
        data = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data.get("session_id") if isinstance(data, dict) else None


def _render_run(payload: Dict[str, Any]) -> str:
    events = payload.get("events", {})
    artifacts = payload.get("artifacts", {})
    search = payload.get("search", {})
    lines = [
        f"run {payload['pack']}: {payload.get('state', 'unknown').upper()}",
        f"  session_id: {payload.get('session_id')}",
        f"  events:     {events.get('count', 0)} -> {events.get('path')}",
        f"  artifacts:  {artifacts.get('manifest_path')}",
        f"  search:     {search.get('doc_count', 0)} docs -> {search.get('index_path')}",
        f"  status:     {payload.get('status')}",
    ]
    if payload.get("error"):
        lines.append(f"  error:      {payload['error']}")
    return "\n".join(lines)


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
    """Print the platform and session-runtime versions."""

    payload = {
        "command": "version",
        "livepeer_roboflow": __version__,
        "session_runtime": SESSION_RUNTIME_VERSION,
    }

    def render(p: Dict[str, Any]) -> str:
        return (
            f"livepeer_roboflow {p['livepeer_roboflow']} "
            f"(session_runtime {p['session_runtime']})"
        )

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
        from roboflow_livepeer_blocks.providers import LivepeerModulesProvider

        return dict(LivepeerModulesProvider.from_env().discover().raw)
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

    runners_path = args.runners_toml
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
            _with_recorded_local_text_completion(registry.entries),
            discovery={
                "source": "runners.toml",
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
    source = "loc" if loc_catalog is not None else "runners.toml"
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


def _with_recorded_local_text_completion(
    entries: Sequence[CapabilityManifestEntry],
) -> Tuple[CapabilityManifestEntry, ...]:
    """Expose the shipped non-production fixture on offline authoring search."""

    base = next(
        (
            entry
            for entry in entries
            if "text.completion" in entry.tasks
            and entry.api_profile_id == "openai.chat-completions@v1"
        ),
        None,
    )
    if base is None:
        return tuple(entries)
    recorded = replace(
        base,
        offering=f"{base.offering}-recorded-local",
        providers=(RUNNER_PROVIDER,),
        sources=("recorded_local_fixture",),
        configured=True,
        provider_availability={RUNNER_PROVIDER: True},
        access_paths=(),
        metadata={
            **dict(base.metadata),
            "execution_mode": "recorded_local",
            "recorded": True,
            "testing_tier": "T1",
            "t2_eligible": False,
            "payment_operation_performed": False,
            "provider_fallback": False,
        },
    )
    return (*entries, recorded)


def cmd_capabilities(args: argparse.Namespace) -> int:
    """Return the provider-neutral capability manifest."""

    registry = _capability_registry(args)
    manifest = registry.to_manifest()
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
    payload = {
        "command": "search",
        "ok": True,
        "filters": filters,
        "discovery": dict(registry.discovery),
        "items": items,
        "count": len(items),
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

    item = entry.to_dict()
    if item.get("task_identity") != "text.completion":
        return item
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
    return item


# ======================================================================================
# installed block catalog
# ======================================================================================


def cmd_blocks(args: argparse.Namespace) -> int:
    """Emit the generated installed Roboflow block catalog."""

    document = catalog_document()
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
    payload = {
        "command": "describe-block",
        "ok": True,
        "block": block,
    }
    _emit_describe_block(payload, as_json=args.json)
    return 0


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
            "runtime_recipe": dict(build.spec.runtime_recipe),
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


def _direct_capability_client(
    args: argparse.Namespace,
) -> Tuple[LivepeerCapabilityClient, List[Any]]:
    closers: List[Any] = []
    if args.provider == RUNNER_PROVIDER:
        if getattr(args, "command", "") != "analyze":
            raise ValueError("runner provider currently supports direct analyze only")
        if args.max_total_units != 1:
            raise ValueError("runner image analysis requires max_total_units exactly 1")
        from roboflow_livepeer_blocks.florence_client import (
            LivepeerImageUnderstandingClient,
        )

        broker = CapabilityBroker(load_runners_toml(args.runners_toml))
        binding = broker.resolve(VISION_SCREEN_TASK)
        probe = broker.probe(VISION_SCREEN_TASK, timeout=5)
        if not probe.ok or probe.model_loaded is not True:
            raise ValueError(f"runner image analysis is unavailable: {probe.detail}")
        capability = str(binding.capability or VISION_SCREEN_TASK)
        offering = str(binding.offering or "")
        if args.capability and args.capability != capability:
            raise ValueError(
                f"runner capability is {capability!r}, not {args.capability!r}"
            )
        if args.offering and args.offering != offering:
            raise ValueError(
                f"runner offering is {offering!r}, not {args.offering!r}"
            )
        vision = LivepeerImageUnderstandingClient(
            base_url=binding.url,
            capability=capability,
            offering=offering,
            use_livepeer_gateway=False,
            max_total_units=1,
        )
        closers.append(vision)
        provider = RunnerProvider(
            ExistingClientEndpointTransport({"analyze_image": vision})
        )
        registry = CapabilityRegistry(
            (
                CapabilityManifestEntry(
                    capability=capability,
                    offering=offering,
                    tasks=("vision", "analyze-image", VISION_SCREEN_TASK),
                    transports=("http-json",),
                    providers=(RUNNER_PROVIDER,),
                    sources=("runners.toml",),
                    endpoint=binding.url,
                    configured=True,
                    provider_availability={RUNNER_PROVIDER: True},
                    metadata={
                        "execution_mode": "self_hosted",
                        "testing_tier": "T1",
                        "t2_eligible": False,
                    },
                ),
            )
        )
    elif (
        args.provider == GATEWAY_SDK_PROVIDER
        and getattr(args, "command", "") == "transcribe"
    ):
        registry = CapabilityRegistry.from_local_manifests(
            asset_path("capability-manifests"),
            gateway_configured=True,
        )
    else:
        registry = _capability_registry(args)

    if args.provider == RUNNER_PROVIDER:
        pass
    elif args.provider == GATEWAY_SDK_PROVIDER:
        provider = GatewaySDKProvider.from_env()
    elif args.provider == ENDPOINT_PROVIDER:
        api_key = os.environ.get("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY")
        if not api_key:
            raise ValueError(
                "endpoint provider requires LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
            )
        from roboflow_livepeer_blocks.client import LivepeerOpenClearinghouseClient
        from roboflow_livepeer_blocks.config import DEFAULT_OPEN_CLEARINGHOUSE_URL
        from roboflow_livepeer_blocks.florence_client import (
            LivepeerImageUnderstandingClient,
        )
        from roboflow_livepeer_blocks.providers import LivepeerModulesProvider

        base_url = os.environ.get(
            "LIVEPEER_OPEN_CLEARINGHOUSE_URL",
            DEFAULT_OPEN_CLEARINGHOUSE_URL,
        )
        audio = LivepeerOpenClearinghouseClient(api_key=api_key, base_url=base_url)
        modules_provider = LivepeerModulesProvider(
            base_url=base_url,
            api_key=api_key,
        )
        selected_vision = None
        if getattr(args, "command", "") == "analyze":
            selected_vision = modules_provider.choose_image_understanding(
                capability=args.capability,
                offering=args.offering,
            )
            registry = CapabilityRegistry(
                (
                    CapabilityManifestEntry(
                        capability=selected_vision.capability,
                        offering=selected_vision.offering,
                        tasks=("vision", "analyze-image"),
                        transports=("http-json",),
                        providers=(ENDPOINT_PROVIDER,),
                        sources=("loc-live-selection",),
                        configured=True,
                        provider_availability={ENDPOINT_PROVIDER: True},
                    ),
                )
            )
        vision = LivepeerImageUnderstandingClient(
            livepeer_api_key=api_key,
            livepeer_base_url=base_url,
            capability=selected_vision.capability if selected_vision else "",
            offering=selected_vision.offering if selected_vision else "",
            use_livepeer_gateway=True,
            max_total_units=args.max_total_units,
            modules_provider=modules_provider,
        )
        closers.extend((audio, vision))
        provider = EndpointProvider(
            ExistingClientEndpointTransport(
                {
                    "transcribe": audio,
                    "analyze_image": vision,
                }
            ),
            secret_values=(api_key,),
        )
    else:  # pragma: no cover - argparse choices own this invariant
        raise ValueError(f"unsupported provider: {args.provider}")
    return LivepeerCapabilityClient(
        registry=registry,
        providers={args.provider: provider},
    ), closers


def _close_clients(clients: Sequence[Any]) -> None:
    for client in clients:
        closer = getattr(client, "close", None)
        if callable(closer):
            closer()


def cmd_transcribe(args: argparse.Namespace) -> int:
    audio = Path(args.audio).expanduser()
    if not audio.is_file():
        raise ValueError(f"audio input is not a file: {audio}")
    gateway_options: Dict[str, Any] = {}
    if args.provider == GATEWAY_SDK_PROVIDER:
        if args.max_price_wei is None or args.timeout_seconds is None:
            raise CLIUsageError(
                "gateway_sdk transcribe requires --max-price-wei and --timeout-seconds"
            )
        max_price_wei = parse_max_price_wei(args.max_price_wei)
        timeout_seconds = _parse_transcription_timeout(args.timeout_seconds)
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
        gateway_options = {
            "timeout_seconds": timeout_seconds,
            "budget": {"max_price_wei": max_price_wei},
        }
    client, closers = _direct_capability_client(args)
    capability_input: Dict[str, Any] = {"audio_path": str(audio.resolve())}
    if args.max_total_units is not None:
        capability_input["max_total_units"] = args.max_total_units
    try:
        result = client.transcribe(
            capability_input,
            provider=args.provider,
            capability=args.capability,
            offering=args.offering,
            options=(
                gateway_options
                if args.provider == GATEWAY_SDK_PROVIDER
                else {"max_total_units": args.max_total_units}
            ),
        )
    finally:
        _close_clients(closers)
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


def _parse_transcription_timeout(value: Any) -> str:
    raw = str(value or "").strip()
    try:
        parsed = Decimal(raw)
    except InvalidOperation:
        raise CLIUsageError("--timeout-seconds must be a decimal in (0, 3600]") from None
    if (
        not raw
        or not parsed.is_finite()
        or not Decimal(0) < parsed <= Decimal(3600)
        or parsed.as_tuple().exponent < -9
    ):
        raise CLIUsageError("--timeout-seconds must be a decimal in (0, 3600]")
    return raw


def cmd_analyze(args: argparse.Namespace) -> int:
    image = Path(args.image).expanduser()
    if not image.is_file():
        raise ValueError(f"image input is not a file: {image}")
    if args.provider == RUNNER_PROVIDER:
        from PIL import Image
        from roboflow_livepeer_blocks.florence_client import (
            MAX_PAID_IMAGE_BYTES,
            MAX_PAID_IMAGE_SIDE_PIXELS,
        )

        size = image.stat().st_size
        with Image.open(image) as raster:
            width, height = raster.size
            raster.verify()
        if (
            size < 1
            or size > MAX_PAID_IMAGE_BYTES
            or width < 1
            or height < 1
            or width > MAX_PAID_IMAGE_SIDE_PIXELS
            or height > MAX_PAID_IMAGE_SIDE_PIXELS
        ):
            raise ValueError(
                "runner image must be a valid raster no larger than "
                "512 pixels per side and 1 MiB"
            )
    client, closers = _direct_capability_client(args)
    try:
        result = client.analyze_image(
            {
                "image_path": str(image.resolve()),
                "meeting_context_prompt": args.prompt,
            },
            provider=args.provider,
            capability=args.capability,
            offering=args.offering,
            options={"max_total_units": args.max_total_units},
        )
    finally:
        _close_clients(closers)
    ok = result.get("status") == "completed"
    payload = {
        "command": "analyze",
        "ok": ok,
        "provider": args.provider,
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
        description=(
            "Livepeer + Roboflow centric block platform CLI. "
            "input + workflow + session = events + artifacts + search."
        ),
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
        "--runners-toml",
        default=DEFAULT_RUNNERS_TOML,
        help=f"capability config path (default: {DEFAULT_RUNNERS_TOML})",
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
    p_search.add_argument(
        "--runners-toml",
        default=DEFAULT_RUNNERS_TOML,
        help=f"capability config path (default: {DEFAULT_RUNNERS_TOML})",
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
        "--runners-toml",
        default=DEFAULT_RUNNERS_TOML,
        help=f"capability config path (default: {DEFAULT_RUNNERS_TOML})",
    )
    p_validate.add_argument(
        "--provider",
        choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER, RUNNER_PROVIDER),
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
        choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER, RUNNER_PROVIDER),
        default=None,
        help=(
            "explicit execution provider; endpoint resolves live LOC routes, "
            "gateway_sdk reports SDK availability and configuration state, and runner probes an "
            "explicit self-hosted T1 binding"
        ),
    )
    p_doctor.add_argument(
        "--runners-toml",
        default=DEFAULT_RUNNERS_TOML,
        help=f"capability config path (default: {DEFAULT_RUNNERS_TOML})",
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
            "explicitly allow read-only gateway_sdk discovery; never selects a "
            "runner and never performs an application or paid operation"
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
        help="resolve and lifecycle-check an ingest URI",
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
    _add_common(p_resolve)
    p_resolve.set_defaults(func=cmd_resolve_source)

    # run / run-session (same runtime operation, two stable verb names)
    for verb in ("run", "run-session"):
        p_run = sub.add_parser(verb, help="execute a pack under the session runtime")
        p_run.add_argument(
            "pack",
            nargs="?" if verb == "run" else None,
            help="pack id or directory path",
        )
        if verb == "run":
            p_run.add_argument(
                "--workflow",
                default=None,
                help="portable Roboflow workflow JSON path (mutually exclusive with PACK)",
            )
            p_run.add_argument(
                "--recorded-local",
                action="store_true",
                help=(
                    "execute the shipped deterministic text fixture with provider=runner; "
                    "non-paid T0/T1 only and never production/T2 evidence"
                ),
            )
        p_run.add_argument("--source", default="auto", help="media source (default: auto)")
        p_run.add_argument(
            "--duration",
            type=float,
            default=None,
            help="session duration seconds (default: pack runtime default)",
        )
        p_run.add_argument(
            "--max-fps",
            type=_positive_float,
            default=0.2,
            help="hard vision sampling ceiling in frames/second (default: 0.2)",
        )
        p_run.add_argument(
            "--audio-max-total-units",
            type=_positive_int,
            default=None,
            help="hard audio work-unit cap (default: ceil(duration)+4)",
        )
        p_run.add_argument(
            "--max-cost-usd",
            type=_nonnegative_float,
            default=None,
            help=(
                "override an enforced pack/session cost ceiling; rejected for "
                "gateway_sdk finite execution"
            ),
        )
        p_run.add_argument(
            "--max-price-wei",
            default=None,
            metavar="POSITIVE_INTEGER",
            help=(
                "required exact command-wide native authorization budget for "
                "gateway_sdk; enforced at every SDK signer tick"
            ),
        )
        p_run.add_argument(
            "--timeout-seconds",
            default=None,
            metavar="DECIMAL",
            help=(
                "optional Livepeer operation timeout in (0, 3600] "
                "seconds (default: 5)"
            ),
        )
        p_run.add_argument(
            "--input",
            action="append",
            default=[],
            metavar="KEY=JSON_VALUE",
            help=(
                "override one scalar input declared by the selected pack; "
                "repeat for multiple inputs"
            ),
        )
        p_run.add_argument(
            "--provider",
            choices=(ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER, RUNNER_PROVIDER),
            required=verb == "run-session",
            default=None,
            help=(
                "execution provider; required by run-session and never falls "
                "back to another provider"
            ),
        )
        if verb == "run":
            p_run.add_argument(
                "--signaling-server",
                default="",
                help=(
                    "legacy compatibility only; new agents should pass a "
                    "registry-supported --source or call resolve-source"
                ),
            )
        p_run.add_argument(
            "--session-dir",
            default=None,
            help="explicit session output directory (default: artifacts/sessions/<timestamp>)",
        )
        p_run.add_argument(
            "--sessions-root",
            default=DEFAULT_SESSIONS_ROOT,
            help=f"root for default session dirs (default: {DEFAULT_SESSIONS_ROOT})",
        )
        p_run.add_argument(
            "--runners-toml",
            default=DEFAULT_RUNNERS_TOML,
            help=f"capability config path (default: {DEFAULT_RUNNERS_TOML})",
        )
        _add_common(p_run)
        p_run.set_defaults(func=cmd_run)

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
            choices=(
                (ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER, RUNNER_PROVIDER)
                if verb == "analyze"
                else (ENDPOINT_PROVIDER, GATEWAY_SDK_PROVIDER)
            ),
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
        if verb == "transcribe":
            direct.add_argument(
                "--max-price-wei",
                default=None,
                metavar="INTEGER",
                help=(
                    "required gateway_sdk command-wide cumulative native "
                    "authorization budget"
                ),
            )
            direct.add_argument(
                "--timeout-seconds",
                default=None,
                metavar="DECIMAL",
                help=(
                    "required gateway_sdk command timeout, including paced audio "
                    "streaming (maximum 3600)"
                ),
            )
        direct.add_argument("--catalog", default=None, help="optional LOC catalog JSON")
        direct.add_argument(
            "--offline",
            action="store_true",
            help="skip live LOC discovery and use only local capability bindings",
        )
        direct.add_argument(
            "--runners-toml",
            default=DEFAULT_RUNNERS_TOML,
            help=f"capability config path (default: {DEFAULT_RUNNERS_TOML})",
        )
        _add_foundation_discovery_options(direct)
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
    Streaming ``events --follow`` retains its explicitly versioned NDJSON
    contract.
    """

    actual_argv = list(sys.argv[1:] if argv is None else argv)
    json_requested = "--json" in actual_argv
    streaming_events = (
        _requested_command(actual_argv) == "events" and "--follow" in actual_argv
    )
    if not json_requested or streaming_events:
        return _main(actual_argv)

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
        if not getattr(args, "command", None):
            raise CLIUsageError("a command is required")
        if not hasattr(args, "func"):
            raise CLIUsageError(f"{args.command} requires an operation")
        func: Callable[[argparse.Namespace], int] = args.func
        return func(args)
    except FiniteWorkflowError as exc:
        if json_requested:
            safe_result = dict(exc.safe_result)
            if _requested_command(actual_argv) == "run" and "cost" not in safe_result:
                safe_result["cost"] = prepayment_run_cost()
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error=exc.summary,
                        compatibility={"error_code": exc.code},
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
            safe_result = (
                {"cost": unknown_run_cost()}
                if _requested_command(actual_argv) == "run"
                else {}
            )
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error="command failed",
                        compatibility={"error_code": "command_failed"},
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
            safe_result = (
                {"cost": unknown_run_cost()}
                if _requested_command(actual_argv) == "run"
                else {}
            )
            sys.stdout.write(
                json.dumps(
                    envelope(
                        command=_requested_command(actual_argv),
                        ok=False,
                        result=safe_result,
                        error="command failed",
                        compatibility={"error_code": "command_failed"},
                        secret_values=_configured_secret_values(),
                    ),
                    indent=2,
                )
                + "\n"
            )
        else:
            sys.stderr.write(f"{parser.prog}: {type(exc).__name__}: {exc}\n")
        return 1


def _requested_command(argv: Sequence[str]) -> str:
    for value in argv:
        if value and not value.startswith("-"):
            return value
    return "usage"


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
    "cmd_transcribe",
    "cmd_eject",
    "cmd_list",
    "cmd_version",
    "CLI_SCHEMA_VERSION",
    "CLI_EVENT_SCHEMA_VERSION",
    "PLUGIN_NAMESPACE",
    "DEFAULT_SESSIONS_ROOT",
]
