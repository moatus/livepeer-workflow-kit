"""Offline catalog diagnostics for externally installed Livepeer blocks."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from livepeer_roboflow import block_catalog, cli
from livepeer_roboflow.capabilities.bundles import (
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    CapabilityBundle,
    InterfaceProfileDeclaration,
)
from livepeer_roboflow.capabilities.registry import CapabilityManifestEntry
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    LivepeerRuntime,
    RunLimits,
    RuntimeDriverBinding,
    run_async_sync,
)


EXTERNAL_BLOCK = "external_media/livepeer_caption@v1"
EXTERNAL_CAPABILITY = "external.caption"


class ExternalRuntimeBlock:
    @classmethod
    def get_init_parameters(cls) -> list[str]:
        return ["livepeer_runtime"]


def _external_block() -> Any:
    return SimpleNamespace(
        block_source="external_media",
        manifest_type_identifier=EXTERNAL_BLOCK,
        manifest_type_identifier_aliases=(),
        fully_qualified_block_class_name="external_media.ExternalRuntimeBlock",
        block_class=ExternalRuntimeBlock,
        block_schema={
            "version": "v1",
            "short_description": "External runtime-backed caption block.",
            "capability": {"task": EXTERNAL_CAPABILITY},
            "properties": {
                "type": {"const": EXTERNAL_BLOCK},
                "text": {"type": "string", "default": "caption"},
            },
            "required": ["type"],
        },
        outputs_manifest=[SimpleNamespace(name="text", kind=[])],
    )


def _catalog_entry() -> dict[str, Any]:
    return block_catalog._block_catalog_entry(_external_block())


def _profile() -> InterfaceProfileDeclaration:
    return InterfaceProfileDeclaration(
        manifest="external-caption.interface-profile.json",
        app="external/caption",
        api_profile_id="external.caption.websocket@v1",
        connection_type="persistent_websocket",
    )


def _bundle(
    *,
    profiles: tuple[InterfaceProfileDeclaration, ...] | None = None,
    driver_factory: Any = lambda _profile: object(),
    executability: dict[str, dict[str, Any]] | None = None,
) -> CapabilityBundle:
    return CapabilityBundle(
        capability_id=EXTERNAL_CAPABILITY,
        driver_id="external.caption.driver@v1",
        block_type=EXTERNAL_BLOCK,
        providers=("gateway_sdk",),
        profiles=(_profile(),) if profiles is None else profiles,
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=driver_factory,
        executability=executability or {},
    )


def _binding(bundle: CapabilityBundle) -> RuntimeDriverBinding:
    statuses = bundle.executability or {
        "gateway_sdk": {
            "executable": True,
            "reason": "provider_binding_available",
        }
    }
    return RuntimeDriverBinding(
        capability_id=bundle.capability_id,
        driver_id=bundle.driver_id,
        providers=bundle.providers,
        executability=statuses,
    )


def test_known_external_persistent_profile_selects_reserved_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application = "moatus/audio-diarized-transcription-stream"
    profile = InterfaceProfileDeclaration(
        manifest="moatus-audio-diarized-transcription-stream.interface-profile.json",
        app=application,
        api_profile_id="moatus.audio-diarized-transcription-stream.websocket@v1",
        connection_type="persistent_websocket",
    )
    bundle = _bundle(profiles=(profile,))
    monkeypatch.setattr(
        block_catalog,
        "capability_bundle_for_application",
        lambda app: bundle if app == application else None,
    )

    assert block_catalog.gateway_doctor_mode(application) == "reserved_session"
    assert block_catalog.gateway_doctor_mode("") == "single_shot"
    assert block_catalog.gateway_doctor_mode("unknown/app") == "single_shot"


def test_runtime_request_without_loaded_bundle_is_visible_and_actionable() -> None:
    entry = _catalog_entry()

    assert entry["source"] == "external_media"
    assert entry["origin"] == "livepeer"
    assert entry["livepeer"]["diagnostic"] == {
        "code": "capability_bundle_missing",
        "summary": "Livepeer runtime block has no loaded capability bundle.",
        "suggested_fix": (
            "Install or enable the plugin capability hook, then rerun blocks or "
            "describe-block."
        ),
    }
    assert entry["livepeer"]["executability"]["gateway_sdk"] == {
        "executable": False,
        "reason": "capability_bundle_missing",
    }


def test_loaded_external_bundle_exposes_connection_and_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle(
        executability={
            "gateway_sdk": {
                "executable": False,
                "reason": "gateway_sdk_websocket_unavailable",
                "message": "installed SDK lacks the required WebSocket surface",
            }
        }
    )
    monkeypatch.setattr(
        block_catalog,
        "capability_bundle_for_block",
        lambda block_type: bundle if block_type == EXTERNAL_BLOCK else None,
    )
    monkeypatch.setattr(
        block_catalog,
        "runtime_driver_binding",
        lambda capability_id: _binding(bundle)
        if capability_id == EXTERNAL_CAPABILITY
        else None,
    )

    entry = _catalog_entry()

    livepeer = entry["livepeer"]
    assert livepeer["connection_type"] == "persistent_websocket"
    assert livepeer["interface_profiles"][0]["api_profile_id"]
    assert livepeer["executability"]["gateway_sdk"]["reason"] == (
        "gateway_sdk_websocket_unavailable"
    )
    assert livepeer["diagnostic"]["code"] == "gateway_connection_unavailable"
    assert livepeer["diagnostic"]["suggested_fix"]


@pytest.mark.parametrize(
    ("bundle", "code"),
    [
        (_bundle(profiles=()), "capability_profile_missing"),
        (_bundle(driver_factory=None), "capability_driver_unbound"),
    ],
)
def test_incomplete_external_bundle_has_stable_safe_code(
    monkeypatch: pytest.MonkeyPatch,
    bundle: CapabilityBundle,
    code: str,
) -> None:
    monkeypatch.setattr(block_catalog, "capability_bundle_for_block", lambda _type: bundle)
    monkeypatch.setattr(
        block_catalog,
        "runtime_driver_binding",
        lambda _capability: _binding(bundle),
    )

    entry = _catalog_entry()

    assert entry["livepeer"]["diagnostic"]["code"] == code
    assert entry["livepeer"]["diagnostic"]["summary"]
    assert entry["livepeer"]["diagnostic"]["suggested_fix"]
    assert entry["livepeer"]["executability"]["gateway_sdk"]["reason"] == code


def test_search_item_projects_connection_reason_and_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bundle = _bundle()
    livepeer = {
        **_binding(bundle).catalog_metadata(),
        "connection_type": "persistent_websocket",
        "diagnostic": {
            "code": "gateway_connection_unavailable",
            "summary": "Gateway WebSocket surface is unavailable.",
            "suggested_fix": "Install the required SDK surface.",
        },
    }
    monkeypatch.setattr(
        cli,
        "livepeer_capability_block_index",
        lambda: {
            EXTERNAL_CAPABILITY: {
                "block_type": EXTERNAL_BLOCK,
                "livepeer": livepeer,
            }
        },
    )
    item = cli._capability_cli_item(
        CapabilityManifestEntry(
            capability=EXTERNAL_CAPABILITY,
            offering="external/caption",
            tasks=(EXTERNAL_CAPABILITY,),
            providers=("gateway_sdk",),
            sources=("local_manifest",),
            configured=True,
            provider_availability={"gateway_sdk": True},
            api_profile_id="external.caption.websocket@v1",
            session_type="streaming",
            metadata={
                "interface_profile": {
                    "networkBinding": {
                        "connectionType": "persistent_websocket"
                    }
                }
            },
        )
    )

    assert item["connection_type"] == "persistent_websocket"
    assert item["catalog_access"]["reason"] == "gateway_connection_unavailable"
    assert item["catalog_access"]["error_code"] == "gateway_connection_unavailable"
    assert item["catalog_access"]["summary"]
    assert item["catalog_access"]["suggested_fix"]


def test_cli_failure_envelope_adds_capability_fix(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_args: Any) -> int:
        raise FiniteWorkflowError(
            "gateway_connection_unavailable",
            "gateway connection persistent_websocket is unavailable",
        )

    monkeypatch.setattr(cli, "cmd_blocks", fail)
    rc = cli.main(["blocks", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["error_code"] == "gateway_connection_unavailable"
    assert payload["result"]["summary"] == payload["error"]
    assert payload["result"]["suggested_fix"]


def test_runtime_missing_bundle_uses_catalog_error_vocabulary() -> None:
    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 5,
            cancellation=CancellationState(),
        ),
        text_client=object(),
        audio_transcription_client=object(),
        image_analysis_client=object(),
    )

    with pytest.raises(FiniteWorkflowError) as error:
        run_async_sync(runtime.execute_capability(EXTERNAL_CAPABILITY, {}))

    assert error.value.code == "capability_bundle_missing"
    diagnostic = block_catalog.capability_diagnostic(error.value.code)
    assert diagnostic is not None
    assert diagnostic["suggested_fix"] == (
        "Install or enable the plugin capability hook, then rerun blocks or "
        "describe-block."
    )


def test_cli_plugin_loading_error_has_stable_code_and_install_hint(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class PluginLoadingError(Exception):
        public_message = (
            "It is not possible to load workflow plugin "
            "`missing_workflows_plugin`. Make sure the library providing custom "
            "step is correctly installed in Python environment."
        )

    def fail(_args: Any) -> int:
        raise PluginLoadingError(PluginLoadingError.public_message)

    monkeypatch.setattr(cli, "cmd_blocks", fail)
    rc = cli.main(["blocks", "--json"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 1
    assert payload["error_code"] == "workflows_plugin_import_failed"
    assert "missing_workflows_plugin" in payload["error"]
    assert "Install the workflow plugin module" in payload["result"]["suggested_fix"]
