from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any, Mapping

import jsonschema
import pytest

import livepeer_roboflow.runtime as runtime_module
from livepeer_roboflow.capabilities.bundles import (
    CapabilityBundle,
    GATEWAY_ADAPTER_APPLICATION_CLIENT,
    InterfaceProfileDeclaration,
    capability_application_binding,
    capability_bundle_for_application,
)
from livepeer_roboflow.capabilities.registry import (
    GATEWAY_CONNECTION_TYPES,
    resolve_gateway_connection_type,
)
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
from livepeer_roboflow.runtime import (
    CancellationState,
    GatewaySDKAdapterFacade,
    GatewaySDKSpendControls,
    LivepeerRuntime,
    RunLimits,
)
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
GATEWAY_ENV = {
    "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
    "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{"Authorization":"Bearer fixture"}',
}


def _run(awaitable):
    return asyncio.run(awaitable)


def _limits(*, max_price_wei: int | None = None) -> RunLimits:
    return RunLimits(
        deadline=time.monotonic() + 30,
        cancellation=CancellationState(),
        max_price_wei=max_price_wei,
    )


class BranchHTTPSDK:
    def __init__(self) -> None:
        self.selector_calls: list[Mapping[str, Any]] = []
        self.runner_calls: list[Mapping[str, Any]] = []
        self.signer_io_count = 0

    async def runner_selector(
        self,
        *,
        signer_url,
        signer_headers,
        discovery_url,
        discovery_headers,
        app,
        timeout,
        max_price=None,
        payment_authorizer=None,
        orchestrators=None,
    ):
        self.selector_calls.append(
            {
                "app": app,
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        return SimpleNamespace(
            candidates=(
                SimpleNamespace(
                    url="https://runner.invalid", app=app, mode="single-shot"
                ),
            )
        )

    async def call_runner(
        self,
        runner_url="",
        *,
        runner=None,
        payload=None,
        method="POST",
        signer_url=None,
        signer_headers=None,
        timeout=5,
        max_price=None,
        payment_authorizer=None,
        stream=False,
    ):
        self.runner_calls.append(
            {
                "runner_url": runner_url,
                "payload": payload,
                "stream": stream,
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        return SimpleNamespace(
            data={"ok": True}, content=None, content_type="application/json"
        )


class StockHTTPSDK(BranchHTTPSDK):
    async def runner_selector(
        self,
        *,
        signer_url,
        signer_headers,
        discovery_url,
        discovery_headers,
        app,
        timeout,
        orchestrators=None,
    ):
        self.selector_calls.append({"app": app})
        return SimpleNamespace(candidates=())

    async def call_runner(
        self,
        runner_url="",
        *,
        runner=None,
        payload=None,
        method="POST",
        signer_url=None,
        signer_headers=None,
        timeout=5,
        stream=False,
    ):
        self.runner_calls.append({"payload": payload})


class RefusingMultiCandidateSDK(BranchHTTPSDK):
    class PaymentNotAuthorized(Exception):
        pass

    async def runner_selector(
        self,
        *,
        signer_url,
        signer_headers,
        discovery_url,
        discovery_headers,
        app,
        timeout,
        max_price=None,
        payment_authorizer=None,
        orchestrators=None,
    ):
        self.selector_calls.append(
            {
                "app": app,
                "max_price": max_price,
                "payment_authorizer": payment_authorizer,
            }
        )
        return SimpleNamespace(
            candidates=(
                SimpleNamespace(url="https://first.invalid", runner_id="first"),
                SimpleNamespace(url="https://second.invalid", runner_id="second"),
            )
        )

    async def call_runner(
        self,
        *,
        runner=None,
        payload=None,
        method="POST",
        signer_url=None,
        signer_headers=None,
        timeout=5,
        max_price=None,
        payment_authorizer=None,
        stream=False,
        runner_url="",
    ):
        del method, signer_url, signer_headers, timeout, max_price, stream, runner_url
        self.runner_calls.append({"runner": runner, "payload": payload})
        if getattr(runner, "runner_id", "") == "first":
            authorized = await payment_authorizer(SimpleNamespace(max_price_wei=11))
            if authorized is not True:
                raise self.PaymentNotAuthorized("budget refused")
        raise RuntimeError("second candidate must not be attempted")


class FixtureDriver:
    driver_id = "fixture.connection-driver@v1"

    async def prepare(self, inputs, *, deadline):
        return dict(inputs)

    async def invoke(self, application, prepared):
        return await application.execute(payload=prepared)

    def normalize(self, result):
        return dict(result)


def _fixture_bundle(connection_type: str = "buffered_http") -> CapabilityBundle:
    profile = InterfaceProfileDeclaration(
        manifest="fixture.interface-profile.json",
        app="fixture/app",
        api_profile_id="fixture.profile@1",
        connection_type=connection_type,
    )
    return CapabilityBundle(
        capability_id="fixture.capability",
        driver_id=FixtureDriver.driver_id,
        block_type="fixture/livepeer_connection@v1",
        providers=("gateway_sdk",),
        profiles=(profile,),
        application_client_binding=GATEWAY_ADAPTER_APPLICATION_CLIENT,
        driver_factory=lambda _profile: FixtureDriver(),
    )


def test_schema_connection_type_is_optional_closed_and_includes_audited_families():
    schema = json.loads(
        (ROOT / "schemas/capabilities/interface_profile.v1.json").read_text()
    )
    enum = schema["$defs"]["networkBinding"]["properties"]["connectionType"][
        "enum"
    ]
    assert tuple(enum) == GATEWAY_CONNECTION_TYPES
    profile = json.loads(
        (ROOT / "capability-manifests/rembg-bg-remove.interface-profile.json").read_text()
    )
    jsonschema.Draft202012Validator(schema).validate(profile)
    for connection_type in GATEWAY_CONNECTION_TYPES:
        candidate = json.loads(json.dumps(profile))
        candidate["networkBinding"]["connectionType"] = connection_type
        jsonschema.Draft202012Validator(schema).validate(candidate)
    invalid = json.loads(json.dumps(profile))
    invalid["networkBinding"]["connectionType"] = "arbitrary_socket"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.Draft202012Validator(schema).validate(invalid)


def test_legacy_profiles_infer_connection_without_application_name_rules():
    assert resolve_gateway_connection_type(
        None,
        mode="single-shot",
        request_content_type="application/json",
    ) == "buffered_http"
    assert resolve_gateway_connection_type(
        None,
        mode="single-shot",
        request_content_type="multipart/form-data",
    ) == "multipart_http"
    assert resolve_gateway_connection_type(
        None,
        mode="single-shot",
        request_content_type="application/json",
        response_content_type="text/event-stream",
    ) == "http_stream"
    assert resolve_gateway_connection_type(
        None,
        mode="persistent",
        request_content_type="application/json",
    ) == "persistent_websocket"


def test_bundle_application_helpers_resolve_profile_owned_connection():
    bundle = _fixture_bundle("http_stream")
    binding = capability_application_binding(
        bundle.capability_id, extra_bundles=(bundle,)
    )
    assert binding.app == "fixture/app"
    assert binding.connection_type == "http_stream"
    assert (
        capability_bundle_for_application("fixture/app", extra_bundles=(bundle,))
        == bundle
    )


def test_per_surface_status_does_not_require_unselected_scope_support():
    sdk = BranchHTTPSDK()
    facade = GatewaySDKAdapterFacade(
        sdk=sdk,
        limits=_limits(max_price_wei=10),
        environ=GATEWAY_ENV,
    )
    status = facade.status("buffered_http")
    assert status["executable"] is True
    assert status["payment_controls"] is True
    assert facade.status("live_media_session")["executable"] is False
    assert sdk.selector_calls == []
    assert sdk.runner_calls == []


def test_adapter_http_budget_refusal_stops_candidate_iteration():
    sdk = RefusingMultiCandidateSDK()
    facade = GatewaySDKAdapterFacade(
        sdk=sdk,
        limits=_limits(max_price_wei=10),
        environ=GATEWAY_ENV,
    )
    binding = capability_application_binding(
        "fixture.capability", extra_bundles=(_fixture_bundle(),)
    )

    with pytest.raises(FiniteWorkflowError) as failure:
        _run(facade.execute(binding, payload={"hello": "world"}))

    assert failure.value.code == "native_budget_exceeded"
    assert len(sdk.runner_calls) == 1
    assert getattr(sdk.runner_calls[0]["runner"], "runner_id") == "first"


def test_deferred_connection_profile_fails_without_sdk_calls():
    sdk = BranchHTTPSDK()
    facade = GatewaySDKAdapterFacade(
        sdk=sdk,
        limits=_limits(),
        environ=GATEWAY_ENV,
    )
    binding = capability_application_binding(
        "fixture.capability",
        extra_bundles=(_fixture_bundle("byoc_request"),),
    )

    with pytest.raises(FiniteWorkflowError) as failure:
        _run(facade.execute(binding, payload={"hello": "world"}))

    assert failure.value.code == "gateway_connection_unavailable"
    assert "byoc_request" in failure.value.summary
    assert "deferred and not implemented in this kit version" in failure.value.summary
    assert sdk.selector_calls == []
    assert sdk.runner_calls == []


def test_capped_http_without_surface_controls_fails_before_discovery_or_signer():
    sdk = StockHTTPSDK()
    facade = GatewaySDKAdapterFacade(
        sdk=sdk,
        limits=_limits(max_price_wei=10),
        environ=GATEWAY_ENV,
    )
    binding = capability_application_binding(
        "fixture.capability", extra_bundles=(_fixture_bundle(),)
    )
    with pytest.raises(FiniteWorkflowError) as failure:
        _run(facade.execute(binding, payload={"hello": "world"}))
    assert failure.value.code == "gateway_connection_unavailable"
    assert sdk.selector_calls == []
    assert sdk.runner_calls == []
    assert sdk.signer_io_count == 0


def test_external_bundle_executes_through_runtime_configured_buffered_adapter(
    monkeypatch: pytest.MonkeyPatch,
):
    sdk = BranchHTTPSDK()
    monkeypatch.setattr(
        runtime_module,
        "detect_gateway_sdk_spend_controls",
        lambda sdk_override=None: GatewaySDKSpendControls(
            sdk=sdk,
            available=True,
            missing_capabilities=(),
        ),
    )
    bundle = _fixture_bundle()
    runtime = LivepeerRuntime(
        provider="gateway_sdk",
        limits=_limits(),
        text_client=object(),
        audio_transcription_client=object(),
        image_analysis_client=object(),
        environ=GATEWAY_ENV,
        extra_bundles=(bundle,),
    )
    try:
        result = _run(
            runtime.execute_capability(
                bundle.capability_id, {"message": "provider neutral"}
            )
        )
    finally:
        _run(runtime.aclose())

    assert result["data"] == {"ok": True}
    assert sdk.selector_calls[0]["app"] == "fixture/app"
    assert sdk.runner_calls[0]["payload"] == {"message": "provider neutral"}
    assert sdk.runner_calls[0]["stream"] is False
