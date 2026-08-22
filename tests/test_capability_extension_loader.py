"""Focused coverage for additive WORKFLOWS_PLUGINS capability declarations."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Literal, Mapping, Type

import pytest
from pydantic import ConfigDict

from livepeer_roboflow.block_catalog import (
    list_installed_blocks,
    livepeer_runtime_init_parameters,
    workflow_needs_livepeer_runtime,
)
from livepeer_roboflow.finite_workflow import validate_public_workflow
from livepeer_roboflow.capabilities import (
    CapabilityBundle,
    InterfaceProfileDeclaration,
    build_capability_registry,
    capability_bundles,
)
from livepeer_roboflow.extensions import (
    LivepeerCapabilities,
    load_installed_livepeer_capabilities,
)
from livepeer_roboflow.runtime import (
    CancellationState,
    LivepeerRuntime,
    RunLimits,
    run_async_sync,
    runtime_driver_binding,
)

from inference.core.workflows.execution_engine.entities.base import OutputDefinition
from inference.core.workflows.execution_engine.entities.types import STRING_KIND
from inference.core.workflows.prototypes.block import (
    BlockResult,
    WorkflowBlock,
    WorkflowBlockManifest,
)


class _EchoDriver:
    driver_id = "test.extension.echo@v1"

    async def prepare(
        self,
        inputs: Mapping[str, Any],
        *,
        deadline: float,
    ) -> Mapping[str, Any]:
        assert deadline > time.monotonic()
        return dict(inputs)

    async def invoke(
        self,
        application: Any,
        prepared: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        return await application.invoke(prepared)

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"status": "completed", "data": dict(result)}


class _EchoApplication:
    async def invoke(self, prepared: Mapping[str, Any]) -> Mapping[str, Any]:
        return {"echo": prepared["value"]}


class ExtensionEchoManifest(WorkflowBlockManifest):
    model_config = ConfigDict(
        json_schema_extra={
            "name": "Extension Echo",
            "version": "v1",
            "short_description": "Echo through an installed extension bundle.",
            "block_type": "model",
        }
    )

    type: Literal["test_livepeer_extension/echo@v1"]
    value: str

    @classmethod
    def describe_outputs(cls) -> list[OutputDefinition]:
        return [OutputDefinition(name="echo", kind=[STRING_KIND])]


class ExtensionEchoBlock(WorkflowBlock):
    def __init__(self, livepeer_runtime: Any = None) -> None:
        self._runtime = livepeer_runtime

    @classmethod
    def get_init_parameters(cls) -> list[str]:
        return ["livepeer_runtime"]

    @classmethod
    def get_manifest(cls) -> Type[WorkflowBlockManifest]:
        return ExtensionEchoManifest

    def run(self, value: str) -> BlockResult:
        return {"echo": value}


def _bundle(
    capability_id: str,
    *,
    block_type: str | None = None,
    driver_id: str | None = None,
) -> CapabilityBundle:
    return CapabilityBundle(
        capability_id=capability_id,
        driver_id=driver_id or f"test.extension.{capability_id}@v1",
        block_type=block_type or f"test_livepeer_extension/{capability_id}@v1",
        providers=("endpoint",),
        driver_factory=lambda _profile: _EchoDriver(),
    )


def _install_plugin(
    monkeypatch: Any,
    name: str,
    declaration: LivepeerCapabilities,
    calls: list[str],
    *,
    blocks: tuple[type[WorkflowBlock], ...] = (),
) -> None:
    module = ModuleType(name)
    module.load_blocks = lambda: list(blocks)  # type: ignore[attr-defined]

    def load_livepeer_capabilities() -> LivepeerCapabilities:
        calls.append(name)
        return declaration

    module.load_livepeer_capabilities = load_livepeer_capabilities  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, name, module)


def test_loader_uses_workflows_plugins_order_deduplicates_and_calls_hooks_once(
    monkeypatch: Any,
) -> None:
    calls: list[str] = []
    first = _bundle("loader_first")
    second = _bundle("loader_second")
    _install_plugin(
        monkeypatch,
        "test_capability_extension_first",
        LivepeerCapabilities(bundles=(first,)),
        calls,
    )
    _install_plugin(
        monkeypatch,
        "test_capability_extension_second",
        LivepeerCapabilities(bundles=(second,)),
        calls,
    )
    no_hook = ModuleType("test_capability_extension_no_hook")
    no_hook.load_blocks = lambda: []  # type: ignore[attr-defined]
    monkeypatch.setitem(
        sys.modules,
        "test_capability_extension_no_hook",
        no_hook,
    )
    monkeypatch.setenv(
        "WORKFLOWS_PLUGINS",
        "test_capability_extension_second,test_capability_extension_no_hook,"
        "test_capability_extension_first,"
        "test_capability_extension_second",
    )

    loaded = load_installed_livepeer_capabilities()
    loaded_again = load_installed_livepeer_capabilities()

    assert loaded.bundles == (second, first)
    assert loaded_again == loaded
    assert calls == [
        "test_capability_extension_second",
        "test_capability_extension_first",
    ]
    assert [
        bundle.capability_id
        for bundle in capability_bundles()
        if bundle.capability_id.startswith("loader_")
    ] == ["loader_second", "loader_first"]


def test_installed_bundle_reaches_validation_runtime_and_catalog(
    monkeypatch: Any,
) -> None:
    calls: list[str] = []
    bundle = _bundle(
        "extension.echo",
        block_type="test_livepeer_extension/echo@v1",
        driver_id=_EchoDriver.driver_id,
    )
    _install_plugin(
        monkeypatch,
        "test_capability_extension_integration",
        LivepeerCapabilities(bundles=(bundle,)),
        calls,
        blocks=(ExtensionEchoBlock,),
    )
    monkeypatch.setenv(
        "WORKFLOWS_PLUGINS", "test_capability_extension_integration"
    )

    workflow = {
        "version": "1.0",
        "inputs": [],
        "steps": [
            {
                "type": "test_livepeer_extension/echo@v1",
                "name": "echo",
                "value": "hello",
            }
        ],
        "outputs": [
            {
                "type": "JsonField",
                "name": "echo",
                "selector": "$steps.echo.echo",
            }
        ],
    }
    assert workflow_needs_livepeer_runtime(workflow) is True
    runtime_marker = object()
    init_parameters = livepeer_runtime_init_parameters(runtime_marker)
    assert init_parameters["livepeer_runtime"] is runtime_marker
    assert (
        init_parameters[
            "test_capability_extension_integration.livepeer_runtime"
        ]
        is runtime_marker
    )
    validate_public_workflow(workflow, require_stock_parser=True)
    binding = runtime_driver_binding("extension.echo")
    assert binding is not None
    assert binding.driver_id == _EchoDriver.driver_id

    runtime = LivepeerRuntime(
        provider="endpoint",
        limits=RunLimits(
            deadline=time.monotonic() + 5,
            cancellation=CancellationState(),
        ),
        text_client=object(),
        audio_transcription_client=object(),
        image_analysis_client=object(),
        application_clients={_EchoDriver.driver_id: _EchoApplication()},
    )
    result = run_async_sync(
        runtime.execute_capability("extension.echo", {"value": "hello"})
    )
    assert result["data"] == {"echo": "hello"}

    catalog = list_installed_blocks()
    entry = next(
        item
        for item in catalog
        if item["discriminator"] == "test_livepeer_extension/echo@v1"
    )
    assert entry["origin"] == "livepeer"
    assert entry["livepeer"]["capability_id"] == "extension.echo"
    assert entry["livepeer"]["driver_id"] == _EchoDriver.driver_id
    assert calls == ["test_capability_extension_integration"]


def test_extension_manifest_root_is_merged_into_capability_registry(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    manifests = tmp_path / "extension-manifests"
    manifests.mkdir()
    (manifests / "extension-echo.json").write_text(
        json.dumps(
            {
                "schema_version": "livepeer.capability_metadata.v1",
                "version": "1.0",
                "title": "Extension echo",
                "description": "Test extension manifest.",
                "task": "extension.echo",
                "capability_id": "extension.echo",
                "offering_id": "extension-echo",
                "api_profile_id": "extension.echo@v1",
                "block_type": "test_livepeer_extension/echo@v1",
                "provider_neutral": True,
                "readiness": {
                    "mode": "gateway_sdk",
                    "credentials_required_for_execution": True,
                    "dry_run_without_credentials": False,
                    "endpoint_authority": "sdk_discovery_application_binding",
                },
                "auth": {"type": "sdk"},
                "features": ["echo"],
                "transports": ["http-json"],
                "gateway_sdk": {"application": "extension/echo"},
            }
        ),
        encoding="utf-8",
    )
    empty_core_root = tmp_path / "empty-core-manifests"
    empty_core_root.mkdir()
    _install_plugin(
        monkeypatch,
        "test_capability_extension_manifests",
        LivepeerCapabilities(manifest_roots=(manifests,)),
        calls,
    )

    registry = build_capability_registry(
        environ={"WORKFLOWS_PLUGINS": "test_capability_extension_manifests"},
        capability_manifests_path=empty_core_root,
        include_block_metadata=False,
        endpoint_configured=False,
        gateway_configured=False,
    )

    entries = registry.search(capability="extension.echo")
    assert len(entries) == 1
    assert entries[0].offering == "extension-echo"
    assert entries[0].provenance["manifest"] == "extension-echo.json"
    assert calls == ["test_capability_extension_manifests"]


def test_extension_bundle_manifest_mismatch_fails_at_load(
    monkeypatch: Any,
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    manifests = tmp_path / "extension-manifests"
    manifests.mkdir()
    (manifests / "extension-echo.interface-profile.json").write_text(
        json.dumps(
            {
                "schemaVersion": "livepeer.interface_profile.v1",
                "recordType": "profile",
                "app": "extension/echo",
                "mode": "single-shot",
                "apiProfileId": "extension.echo@v1",
                "offeringId": "extension/echo",
                "request": {
                    "contentType": "application/json",
                    "path": "/v1/echo",
                    "schema": {"type": "object"},
                },
                "response": {
                    "contentType": "application/json",
                    "schema": {"type": "object"},
                },
                "workedExample": {
                    "request": {
                        "contentType": "application/json",
                        "path": "/v1/echo",
                        "payload": {"value": "hello"},
                    },
                    "response": {
                        "contentType": "application/json",
                        "payload": {"echo": "hello"},
                    },
                },
                "networkBinding": {
                    "apiProfileId": "extension.echo@v1",
                    "capabilityId": "extension.echo",
                    "offeringId": "extension/echo",
                    "interactionMode": "single-shot",
                    "connectionType": "buffered_http",
                    "workUnit": {"name": "request"},
                    "pricingStatus": "unverified",
                    "constraints": {},
                    "extra": {},
                },
                "tasks": ["extension.echo"],
                "features": ["echo"],
                "provenance": [{"method": "convention", "summary": "test fixture"}],
                "verification": {"status": "unverified"},
                "sweep": {
                    "date": "2026-08-21",
                    "source": "unit test fixture",
                    "networkUsed": False,
                },
            }
        ),
        encoding="utf-8",
    )
    bundle = CapabilityBundle(
        capability_id="extension.echo",
        driver_id=_EchoDriver.driver_id,
        block_type="test_livepeer_extension/echo@v1",
        providers=("gateway_sdk",),
        profiles=(
            InterfaceProfileDeclaration(
                manifest="extension-echo.interface-profile.json",
                app="extension/echo",
                api_profile_id="extension.echo@v1",
                offering_id="extension/echo",
                connection_type="multipart_http",
            ),
        ),
        driver_factory=lambda _profile: _EchoDriver(),
    )
    _install_plugin(
        monkeypatch,
        "test_capability_extension_manifest_mismatch",
        LivepeerCapabilities(bundles=(bundle,), manifest_roots=(manifests,)),
        calls,
    )
    monkeypatch.setenv(
        "WORKFLOWS_PLUGINS", "test_capability_extension_manifest_mismatch"
    )

    with pytest.raises(ValueError) as error:
        load_installed_livepeer_capabilities()

    message = str(error.value)
    assert "test_capability_extension_manifest_mismatch" in message
    assert "extension.echo" in message
    assert "extension-echo.interface-profile.json" in message
    assert "connection_type" in message
    assert calls == ["test_capability_extension_manifest_mismatch"]


def test_incompatible_extension_bundle_fails_through_bundle_validation(
    monkeypatch: Any,
) -> None:
    calls: list[str] = []
    conflicting = _bundle(
        "extension.conflict",
        block_type="roboflow_livepeer_blocks/livepeer_text_completion@v1",
    )
    _install_plugin(
        monkeypatch,
        "test_capability_extension_conflict",
        LivepeerCapabilities(bundles=(conflicting,)),
        calls,
    )
    monkeypatch.setenv(
        "WORKFLOWS_PLUGINS", "test_capability_extension_conflict"
    )

    with pytest.raises(ValueError, match="duplicate block_type"):
        load_installed_livepeer_capabilities()

    assert calls == ["test_capability_extension_conflict"]
