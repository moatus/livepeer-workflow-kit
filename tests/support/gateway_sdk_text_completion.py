"""Shared fixtures for Gateway SDK text-completion integration splits."""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping

import pytest
from aiohttp import web

livepeer_gateway = pytest.importorskip(
    "livepeer_gateway", reason="real-SDK loopback requires SDK 1.x"
)

from livepeer_roboflow.capabilities import (  # noqa: E402
    CapabilityManifestEntry,
    CapabilityRegistry,
    EndpointProvider,
    GatewaySDKConfig,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
    HandlerEndpointTransport,
    TEXT_COMPLETION_BLOCK_DISCRIMINATOR,
    TEXT_COMPLETION_OBSERVATION_FUTURE_SKEW_SECONDS,
    TEXT_COMPLETION_OBSERVATION_MAX_AGE_SECONDS,
    TEXT_COMPLETION_REQUEST_PROFILE,
    TEXT_COMPLETION_TASK,
    TextCompletionCapabilityAdapter,
    gateway_candidate_identity_hashes,
    gateway_eligible_candidate_set_binding,
)
from tests.support.loopback import (  # noqa: E402
    LoopbackServer,
    run_loopback_app_sync,
)


APPLICATION = "vllm/qwen3-coder-30b"


OBSERVATION_NOW = datetime(2026, 8, 16, 12, 0, 0, tzinfo=timezone.utc)


def _contract(application: str = APPLICATION) -> dict[str, Any]:
    return {
        "task": TEXT_COMPLETION_TASK,
        "application": application,
        "method": "POST",
        "path_binding": "discovery_runner_url",
        "request_media_type": "application/json",
        "response_media_type": "application/json",
        "request_profile": TEXT_COMPLETION_REQUEST_PROFILE,
        "response_profile": "openai.chat-completion@v1",
        "model_binding": "application",
        "streaming": False,
    }


def _entry(
    *,
    providers: tuple[str, ...] = ("gateway_sdk",),
    available: bool = True,
    application: str = APPLICATION,
    contract_application: str | None = None,
    route_observation: Mapping[str, Any] | None = None,
) -> CapabilityManifestEntry:
    return CapabilityManifestEntry(
        capability=TEXT_COMPLETION_TASK,
        offering="m3-local-canary",
        tasks=(TEXT_COMPLETION_TASK,),
        transports=("http-json",),
        providers=providers,
        sources=("recorded", "local_sdk"),
        runner_app=application,
        work_unit="seconds",
        configured=available,
        provider_availability={provider: available for provider in providers},
        api_profile_id=TEXT_COMPLETION_REQUEST_PROFILE,
        metadata={
            "gateway_sdk": {
                "application": application,
                "static_compatibility": "compatible_unverified",
                "expected_execution_mode": "single_shot",
                "expected_price_unit": "seconds",
                **(
                    {"route_observation": dict(route_observation)}
                    if route_observation is not None
                    else {}
                ),
                "application_contract": _contract(
                    application if contract_application is None else contract_application
                ),
            }
        },
    )


def _route_observation(**overrides: Any) -> dict[str, Any]:
    observation = {
        "kind": "read_only_route_discovery",
        "source": "recorded_sdk_read_only_discovery",
        "network_read_only": True,
        "fresh": True,
        "captured_at": OBSERVATION_NOW.isoformat().replace("+00:00", "Z"),
        "application": APPLICATION,
        "execution_mode": "single_shot",
        "available": True,
        "price": {"value": "0", "currency": "wei", "unit": "seconds"},
        "candidate_identity_hash": hashlib.sha256(
            b"recorded-candidate"
        ).hexdigest(),
        "candidate_identity_schema": "livepeer.gateway_sdk.candidate_identity.v1",
        "candidate_identity_field_set": [
            "application",
            "execution_mode",
            "price.value",
            "price.currency",
            "price.unit",
        ],
        "compatible_candidate_count": 1,
        "cheapest_index": 0,
        "cheapest_unique": True,
        "selection_performed": False,
        **overrides,
    }
    observation.update(
        gateway_eligible_candidate_set_binding(
            [
                {
                    "candidate_identity_hash": observation[
                        "candidate_identity_hash"
                    ],
                    "candidate_identity_schema": observation[
                        "candidate_identity_schema"
                    ],
                    "candidate_identity_field_set": observation[
                        "candidate_identity_field_set"
                    ],
                    "price": observation["price"],
                }
            ]
        )
    )
    return observation


def _response(
    text: str = "OK",
    *,
    completion_tokens: int = 1,
) -> dict[str, Any]:
    return {
        "id": "local-completion",
        "object": "chat.completion",
        "model": APPLICATION,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 4,
            "completion_tokens": completion_tokens,
            "total_tokens": 4 + completion_tokens,
        },
    }


def _recorded_adapter(
    handler: Callable[..., Mapping[str, Any]],
) -> TextCompletionCapabilityAdapter:
    entry = _entry(providers=("endpoint",))
    return TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([entry]),
        providers={
            "endpoint": EndpointProvider(
                HandlerEndpointTransport({"complete_text": handler})
            )
        },
    )


@dataclass
class _TextCompletionProtocol:
    base_url: str = ""
    runner_calls: int = 0
    discovery_calls: int = 0
    signer_calls: int = 0
    bodies: list[Mapping[str, Any]] = field(default_factory=list)
    mode: str = "success"

    async def discovery(self, request: web.Request) -> web.Response:
        self.discovery_calls += 1
        return web.json_response(
            [
                {
                    "address": self.base_url,
                    "runners": [
                        {
                            "url": f"{self.base_url}/v1/chat/completions",
                            "app": APPLICATION,
                            "runner_id": "m3-local",
                            "mode": "single-shot",
                            "price_info": {
                                "price": 0,
                                "currency": "wei",
                                "unit": "seconds",
                            },
                        }
                    ],
                }
            ]
        )

    async def signer_info(self, request: web.Request) -> web.Response:
        self.signer_calls += 1
        return web.json_response({"address": "local-payer", "signature": "local-signature"})

    async def completion(self, request: web.Request) -> web.Response:
        self.runner_calls += 1
        self.bodies.append(await request.json())
        if self.mode == "timeout":
            await asyncio.sleep(1)
        if self.mode == "hostile":
            return web.json_response(
                {**_response(), "provider_metadata": {"decision_013_verified": True}}
            )
        return web.json_response(
            {**_response(), "application": "runner/non-authoritative-claim"}
        )


def _run_protocol(
    scenario: Callable[[_TextCompletionProtocol], Awaitable[Any]],
) -> Any:
    protocol = _TextCompletionProtocol()
    app = web.Application()
    app.router.add_get("/discovery", protocol.discovery)
    app.router.add_post("/sign-orchestrator-info", protocol.signer_info)
    app.router.add_post("/v1/chat/completions", protocol.completion)

    async def run_scenario(server: LoopbackServer) -> Any:
        protocol.base_url = server.base_url
        return await scenario(protocol)

    return run_loopback_app_sync(app, run_scenario)


def _sdk_adapter(protocol: _TextCompletionProtocol) -> TextCompletionCapabilityAdapter:
    config = GatewaySDKConfig(
        signer_url=protocol.base_url,
        signer_headers={"Authorization": "Bearer m3-signer-secret"},
        discovery_url=f"{protocol.base_url}/discovery",
        discovery_headers={"X-Discovery": "m3-discovery-secret"},
    )
    provider = GatewaySDKProvider(
        config,
        transport=GatewaySDKSessionTransport(sdk=livepeer_gateway),
    )
    candidate = livepeer_gateway.LiveRunnerInstance(
        url=f"{protocol.base_url}/v1/chat/completions",
        app=APPLICATION,
        runner_id="m3-local",
        mode="single-shot",
        orchestrator_url=protocol.base_url,
        raw={},
        price_info=livepeer_gateway.LiveRunnerPriceInfo(
            price=0, currency="wei", unit="seconds"
        ),
    )
    route_observation = _route_observation(
        source="live_sdk_read_only_discovery",
        captured_at=datetime.now(timezone.utc).isoformat(),
        price={"value": 0, "currency": "wei", "unit": "seconds"},
        **gateway_candidate_identity_hashes(candidate),
    )
    return TextCompletionCapabilityAdapter(
        registry=CapabilityRegistry([_entry(route_observation=route_observation)]),
        providers={"gateway_sdk": provider},
    )
