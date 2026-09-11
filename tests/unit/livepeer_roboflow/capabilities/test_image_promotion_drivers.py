"""Typed image promotion drivers and capability bundle declarations."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.capabilities.gateway_call import GenericGatewayCallDriver
from livepeer_roboflow.capabilities.image_analysis import (
    IMAGE_ANALYSIS_REQUEST_PATH,
    IMAGE_ANALYSIS_TASK,
    ImageAnalysisDriver,
)
from livepeer_roboflow.capabilities.bundles import (
    GATEWAY_JSON_APPLICATION_CLIENT,
    CapabilityBundle,
    InterfaceProfileDeclaration,
    capability_bundle_for_block,
    capability_bundles,
    validate_bundle_profile_declarations,
)
from livepeer_roboflow.capabilities.image_promotions import (
    IMAGE_BACKGROUND_REMOVAL_APPLICATION,
    IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
    IMAGE_BACKGROUND_REMOVAL_PROFILE,
    IMAGE_TEXT_TO_IMAGE_APPLICATION,
    IMAGE_TEXT_TO_IMAGE_CAPABILITY,
    IMAGE_TEXT_TO_IMAGE_PROFILE,
    IMAGE_UPSCALE_APPLICATION,
    IMAGE_UPSCALE_CAPABILITY,
    IMAGE_UPSCALE_PROFILE,
    BackgroundRemovalDriver,
    ImageUpscaleDriver,
    TextToImageDriver,
)
from livepeer_roboflow.finite_workflow import FiniteWorkflowError
import livepeer_roboflow.runtime as runtime_module
from tests.support.fakes import FakeGatewaySDK
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
IMAGE_BACKGROUND_BLOCK = (
    "roboflow_livepeer_blocks/livepeer_image_background_removal@v1"
)
IMAGE_UPSCALE_BLOCK = "roboflow_livepeer_blocks/livepeer_image_upscale@v1"
IMAGE_TEXT_TO_IMAGE_BLOCK = "roboflow_livepeer_blocks/livepeer_text_to_image@v1"
IMAGE_SCREEN_BLOCK = (
    "roboflow_livepeer_blocks/livepeer_image_screen_understanding@v1"
)
GENERIC_GATEWAY_CALL_BLOCK = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
GATEWAY_ENV = {
    "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
    "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{"Authorization":"Bearer fixture"}',
}


def _runtime_with_sdk(
    monkeypatch: pytest.MonkeyPatch,
    sdk: FakeGatewaySDK,
    *,
    extra_bundles: tuple[CapabilityBundle, ...] = (),
) -> Any:
    monkeypatch.setattr(runtime_module, "load_gateway_sdk", lambda: sdk)
    return runtime_module.create_livepeer_runtime(
        provider="gateway_sdk",
        max_price_wei=None,
        timeout_seconds=30,
        environ=GATEWAY_ENV,
        extra_bundles=extra_bundles,
    )


def _image_file(tmp_path: Path) -> Path:
    path = tmp_path / "input.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    return path


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def _success_case(name: str, tmp_path: Path) -> tuple[Any, dict[str, Any], str, str]:
    image = _image_file(tmp_path)
    if name == "background":
        return (
            BackgroundRemovalDriver(),
            {"image_path": str(image), "output_format": "png"},
            IMAGE_BACKGROUND_REMOVAL_APPLICATION,
            IMAGE_BACKGROUND_REMOVAL_PROFILE,
        )
    if name == "upscale":
        return (
            ImageUpscaleDriver(),
            {"image_path": str(image), "scale": 2, "output_format": "png"},
            IMAGE_UPSCALE_APPLICATION,
            IMAGE_UPSCALE_PROFILE,
        )
    if name == "text_to_image":
        return (
            TextToImageDriver(),
            {"prompt": "red dot", "width": 256, "height": 256},
            IMAGE_TEXT_TO_IMAGE_APPLICATION,
            IMAGE_TEXT_TO_IMAGE_PROFILE,
        )
    raise AssertionError(name)


def _success_response(app: str) -> Mapping[str, Any]:
    if app == IMAGE_BACKGROUND_REMOVAL_APPLICATION:
        return {
            "image_base64": _b64(b"transparent-png"),
            "content_type": "image/png",
        }
    if app == IMAGE_UPSCALE_APPLICATION:
        return {
            "image_url": "https://example.invalid/upscaled.png",
            "content_type": "image/png",
            "width": 2,
            "height": 2,
        }
    if app == IMAGE_TEXT_TO_IMAGE_APPLICATION:
        return {
            "images": [
                {
                    "url": "https://example.invalid/flux.png",
                    "content_type": "image/png",
                }
            ]
        }
    raise AssertionError(app)


@pytest.mark.parametrize("name", ["background", "upscale"])
def test_image_promotion_drivers_succeed_through_fake_gateway_sdk(
    name: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, profile = _success_case(name, tmp_path)
    sdk = FakeGatewaySDK({app: _success_response(app)})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    metadata = result["provider_metadata"]
    assert result["status"] == "completed"
    assert metadata["provider"] == "gateway_sdk"
    assert metadata["driver_id"] == driver.driver_id
    assert metadata["application"] == app
    assert metadata["protocol"] == profile
    assert metadata["cost"]["native"]["authorized_wei"] == "0"
    assert len(metadata["response_sha256"]) == 64
    assert sdk.selector_calls[0]["app"] == app
    assert sdk.call_runner_calls[0]["payload"] != {}
    assert json.dumps(sdk.call_runner_calls[0]["payload"]).find(str(tmp_path)) == -1

    data = result["data"]
    if name == "background":
        assert data["image_base64"] == _b64(b"transparent-png")
        assert data["artifact"]["sha256"] == hashlib.sha256(
            b"transparent-png"
        ).hexdigest()
    elif name == "upscale":
        assert data["image_url"] == "https://example.invalid/upscaled.png"
        assert data["artifact"]["width"] == 2
    else:
        assert data["image_urls"] == ["https://example.invalid/flux.png"]
        assert data["artifacts"] == [
            {
                "kind": "image",
                "url": "https://example.invalid/flux.png",
                "content_type": "image/png",
            }
        ]


def test_image_background_removal_accepts_byte_image_response_and_hashes_raw_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    image = b"\x89PNG\r\n\x1a\noutput"
    sdk = FakeGatewaySDK(
        {
            IMAGE_BACKGROUND_REMOVAL_APPLICATION: SimpleNamespace(
                data={},
                content=image,
                content_type="image/png",
            )
        }
    )
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute(
                BackgroundRemovalDriver(),
                {"image_base64": _b64(b"input"), "media_type": "image/png"},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["image_base64"] == _b64(image)
    assert result["data"]["content_type"] == "image/png"
    assert result["provider_metadata"]["response_sha256"] == (
        hashlib.sha256(image).hexdigest()
    )
    assert result["provider_metadata"]["content_encoding"] == "base64"


@pytest.mark.parametrize("app", ["florence-2", "moatus/florence-2-large"])
def test_screen_understanding_succeeds_through_fake_gateway_sdk(
    app: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeGatewaySDK(
        {
            app: {
                "response": "screen text",
                "model": "florence-2-large",
                "results": [{"prompt": "<OCR>", "response": "screen text"}],
                "usage": {"images": 1, "work_units": 1},
            }
        }
    )
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute_capability(
                IMAGE_ANALYSIS_TASK,
                {
                    "image_path": str(_image_file(tmp_path)),
                    "tasks": ["<OCR>"],
                    "offering": app,
                    "max_total_units": 1,
                },
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["status"] == "completed"
    assert result["data"]["response"] == "screen text"
    assert result["provider_metadata"]["driver_id"] == ImageAnalysisDriver.driver_id
    assert result["provider_metadata"]["application"] == app
    assert sdk.selector_calls[0]["app"] == app
    request = sdk.call_runner_calls[0]
    assert request["runner_url"] == f"https://runner.invalid{IMAGE_ANALYSIS_REQUEST_PATH}"
    assert request["payload"]["prompt"] == "<OCR>"
    assert request["payload"]["image"].startswith("data:image/png;base64,")
    assert str(tmp_path) not in json.dumps(request["payload"])


def test_screen_understanding_rejects_unknown_gateway_offering_before_sdk_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeGatewaySDK({"florence-2": {"response": "unused"}})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(
                runtime.execute_capability(
                    IMAGE_ANALYSIS_TASK,
                    {
                        "image_path": str(_image_file(tmp_path)),
                        "tasks": ["<CAPTION>"],
                        "offering": "unknown/vision-app",
                        "max_total_units": 1,
                    },
                )
            )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == "capability_profile_missing"
    assert sdk.selector_calls == []
    assert sdk.call_runner_calls == []


@pytest.mark.parametrize(
    ("name", "bad_response", "expected_code"),
    [
        ("background", {}, "image_background_removal_response_malformed"),
        ("upscale", {"image_url": "file:///tmp/out.png"}, "image_upscale_response_malformed"),
    ],
)
def test_image_promotion_drivers_fail_closed_on_malformed_response(
    name: str,
    bad_response: Mapping[str, Any],
    expected_code: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver, inputs, app, _profile = _success_case(name, tmp_path)
    sdk = FakeGatewaySDK({app: bad_response})
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        with pytest.raises(FiniteWorkflowError) as exc_info:
            runtime_module.run_async_sync(runtime.execute(driver, inputs))
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert exc_info.value.code == expected_code
    assert sdk.call_runner_calls, "driver reached only the fake SDK"


@pytest.mark.parametrize(
    "app",
    [
        IMAGE_BACKGROUND_REMOVAL_APPLICATION,
        IMAGE_UPSCALE_APPLICATION,
    ],
)
def test_generic_gateway_call_remains_usable_for_promoted_image_apps(
    app: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sdk = FakeGatewaySDK(
        {app: lambda payload, runner_app: {"ok": True, "app": runner_app, "echo": payload}}
    )
    runtime = _runtime_with_sdk(monkeypatch, sdk)

    try:
        result = runtime_module.run_async_sync(
            runtime.execute(
                GenericGatewayCallDriver(),
                {"app": app, "payload": {"ping": True}},
            )
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    assert result["data"]["data"] == {"ok": True, "app": app, "echo": {"ping": True}}
    assert result["provider_metadata"]["driver_id"] == "gateway.call.single-shot-json@v1"
    assert sdk.selector_calls[0]["app"] == app


@pytest.mark.parametrize(
    ("block_type", "capability", "driver_id", "app", "profile"),
    [
        (
            IMAGE_BACKGROUND_BLOCK,
            IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
            BackgroundRemovalDriver.driver_id,
            IMAGE_BACKGROUND_REMOVAL_APPLICATION,
            IMAGE_BACKGROUND_REMOVAL_PROFILE,
        ),
        (
            IMAGE_UPSCALE_BLOCK,
            IMAGE_UPSCALE_CAPABILITY,
            ImageUpscaleDriver.driver_id,
            IMAGE_UPSCALE_APPLICATION,
            IMAGE_UPSCALE_PROFILE,
        ),
        (
            IMAGE_TEXT_TO_IMAGE_BLOCK,
            IMAGE_TEXT_TO_IMAGE_CAPABILITY,
            TextToImageDriver.driver_id,
            IMAGE_TEXT_TO_IMAGE_APPLICATION,
            IMAGE_TEXT_TO_IMAGE_PROFILE,
        ),
    ],
)
def test_image_typed_blocks_have_catalog_manifests_and_profile_cross_links(
    block_type: str,
    capability: str,
    driver_id: str,
    app: str,
    profile: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", block_type, "--json"])
    output = json.loads(capsys.readouterr().out)
    block = output["result"]["block"]

    assert rc == 0
    assert block["discriminator"] == block_type
    assert block["livepeer"]["capability_id"] == capability
    assert block["livepeer"]["driver_id"] == driver_id
    expected_provider = (
        "endpoint" if capability == IMAGE_TEXT_TO_IMAGE_CAPABILITY else "gateway_sdk"
    )
    assert block["livepeer"]["providers"] == [expected_provider]
    assert block["livepeer"]["interface_profiles"][0]["manifest"]
    assert block["livepeer"]["executability"][expected_provider] == {
        "executable": True,
        "reason": "provider_binding_available",
    }
    assert "provider_metadata" in block["output_schema"]["properties"]
    profile_catalog = block["interface_profile_catalog"]
    assert profile_catalog["verified_count"] == 0
    assert profile_catalog["unverified_count"] == 1
    item = profile_catalog["items"][0]
    assert item["record_type"] == "profile"
    assert item["app"] == app
    assert item["mode"] == "single-shot"
    assert item["apiProfileId"] == profile
    assert item["offeringId"] == app
    assert item["verification_status"] == "unverified"
    assert item["request_content_type"] == "application/json"
    assert item["response_content_type"] == "application/json"


def test_builtin_bundle_profile_declarations_match_packaged_manifests() -> None:
    validate_bundle_profile_declarations(ROOT / "capability-manifests")


def test_compatible_background_removal_app_is_added_by_bundle_declaration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from roboflow_livepeer_blocks.image_promotions import (
        LivepeerImageBackgroundRemovalV1,
    )

    profile = InterfaceProfileDeclaration(
        manifest="fixture-rembg-compatible.interface-profile.json",
        app="fixture-rembg-compatible",
        api_profile_id=IMAGE_BACKGROUND_REMOVAL_PROFILE,
        offering_id="fixture-rembg-compatible",
    )
    bundle = CapabilityBundle(
        capability_id=IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
        driver_id=BackgroundRemovalDriver.driver_id,
        block_type=IMAGE_BACKGROUND_BLOCK,
        providers=("gateway_sdk",),
        profiles=(profile,),
        default_profile_app=profile.app,
        application_client_binding=GATEWAY_JSON_APPLICATION_CLIENT,
    )
    sdk = FakeGatewaySDK(
        {
            profile.app: {
                "image_base64": _b64(b"fixture-compatible-output"),
                "content_type": "image/png",
            }
        }
    )
    effective = capability_bundle_for_block(
        IMAGE_BACKGROUND_BLOCK,
        extra_bundles=(bundle,),
    )
    assert effective is not None
    assert effective.capability_id == IMAGE_BACKGROUND_REMOVAL_CAPABILITY
    assert effective.default_profile() == profile

    runtime = _runtime_with_sdk(monkeypatch, sdk, extra_bundles=(bundle,))

    try:
        block_result = LivepeerImageBackgroundRemovalV1(livepeer_runtime=runtime).run(
            image_path=str(_image_file(tmp_path)),
            output_format="png",
        )
    finally:
        runtime_module.close_runtime_sync(runtime)

    result = block_result["result"]
    metadata = result["provider_metadata"]
    assert result["status"] == "completed"
    assert metadata["application"] == profile.app
    assert metadata["protocol"] == IMAGE_BACKGROUND_REMOVAL_PROFILE
    assert sdk.selector_calls[0]["app"] == profile.app
    assert sdk.call_runner_calls[0]["payload"]["format"] == "png"


def test_incompatible_duplicate_capability_bundle_fails_clearly() -> None:
    bad = CapabilityBundle(
        capability_id=IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
        driver_id=ImageUpscaleDriver.driver_id,
        block_type=IMAGE_UPSCALE_BLOCK,
        providers=("gateway_sdk",),
    )

    with pytest.raises(ValueError, match="duplicate capability bundle"):
        capability_bundles((bad,))


def test_duplicate_block_type_and_profile_app_fail_clearly() -> None:
    duplicate_block = CapabilityBundle(
        capability_id="image.fixture.other",
        driver_id="image.fixture.other@v1",
        block_type=IMAGE_BACKGROUND_BLOCK,
        providers=("gateway_sdk",),
    )
    duplicate_profile_app = CapabilityBundle(
        capability_id=IMAGE_BACKGROUND_REMOVAL_CAPABILITY,
        driver_id=BackgroundRemovalDriver.driver_id,
        block_type=IMAGE_BACKGROUND_BLOCK,
        providers=("gateway_sdk",),
        profiles=(
            InterfaceProfileDeclaration(
                manifest="fixture-rembg-compatible.interface-profile.json",
                app=IMAGE_BACKGROUND_REMOVAL_APPLICATION,
                api_profile_id=IMAGE_BACKGROUND_REMOVAL_PROFILE,
            ),
        ),
    )

    with pytest.raises(ValueError, match="duplicate block_type"):
        capability_bundles((duplicate_block,))
    with pytest.raises(ValueError, match="duplicate profile app"):
        capability_bundles((duplicate_profile_app,))


def test_image_catalog_access_is_false_until_profiles_verify(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["capabilities", "--offline", "--json"])
    output = json.loads(capsys.readouterr().out)
    by_app = {
        item["interface_profile"]["app"]: item
        for item in output["result"]["manifest"]["items"]
        if item.get("interface_profile", {}).get("app")
        in {
            IMAGE_BACKGROUND_REMOVAL_APPLICATION,
            IMAGE_UPSCALE_APPLICATION,
            IMAGE_TEXT_TO_IMAGE_APPLICATION,
        }
    }

    assert rc == 0
    assert set(by_app) == {
        IMAGE_BACKGROUND_REMOVAL_APPLICATION,
        IMAGE_UPSCALE_APPLICATION,
        IMAGE_TEXT_TO_IMAGE_APPLICATION,
    }
    assert by_app[IMAGE_BACKGROUND_REMOVAL_APPLICATION]["catalog_access"][
        "executable"
    ] is False
    assert by_app[IMAGE_BACKGROUND_REMOVAL_APPLICATION]["catalog_access"][
        "reason"
    ] == "provider_transport_failed"
    assert by_app[IMAGE_UPSCALE_APPLICATION]["catalog_access"]["executable"] is False
    assert by_app[IMAGE_UPSCALE_APPLICATION]["catalog_access"]["reason"] == (
        "discovery_unroutable"
    )
    assert by_app[IMAGE_TEXT_TO_IMAGE_APPLICATION]["catalog_access"][
        "executable"
    ] is False
    assert by_app[IMAGE_TEXT_TO_IMAGE_APPLICATION]["catalog_access"]["reason"] == (
        "unverified_profile"
    )


def test_screen_understanding_gateway_profiles_are_visible_and_executable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["describe-block", IMAGE_SCREEN_BLOCK, "--json"])
    output = json.loads(capsys.readouterr().out)
    gateway_status = output["result"]["block"]["livepeer"]["executability"][
        "gateway_sdk"
    ]

    assert rc == 0
    assert gateway_status == {
        "executable": True,
        "reason": "provider_binding_available",
    }
    block = output["result"]["block"]
    assert [
        profile["app"] for profile in block["livepeer"]["interface_profiles"]
    ] == ["florence-2", "moatus/florence-2-large"]
    assert {
        item["app"]: item["request_path"]
        for item in block["interface_profile_catalog"]["items"]
    } == {
        "florence-2": IMAGE_ANALYSIS_REQUEST_PATH,
        "moatus/florence-2-large": IMAGE_ANALYSIS_REQUEST_PATH,
    }


def test_image_profiles_keep_live_smoke_unverified_until_success() -> None:
    expected = {
        "rembg-bg-remove.interface-profile.json": "failed_provider_transport",
        "real-esrgan-upscale.interface-profile.json": "discovery_unroutable",
    }
    for filename, outcome in expected.items():
        record = json.loads((ROOT / "capability-manifests" / filename).read_text())
        extra = record["networkBinding"]["extra"]
        latest_probe = extra["latestProbe"]
        assert record["verification"] == {"status": "unverified"}
        assert record["sweep"]["networkUsed"] is True
        if filename.startswith("rembg-"):
            assert "sanitized read-only gateway_sdk doctor" in record["sweep"][
                "source"
            ]
        else:
            assert "live sweep 2026-08-19T18:15Z" in record["sweep"]["source"]
        assert latest_probe["date"] == "2026-08-20"
        assert latest_probe["outcome"] == outcome
        expected_spend = "unknown" if filename.startswith("rembg-") else "0"
        assert latest_probe["authorizedWei"] == expected_spend
        assert latest_probe["paidWei"] == expected_spend
        assert any(
            item["method"] == "probe" and "Phase 5" in item["summary"]
            for item in record["provenance"]
        )


def test_image_promotion_does_not_add_app_specific_runtime_transport_or_cli_branches() -> None:
    app_ids = {
        IMAGE_BACKGROUND_REMOVAL_APPLICATION,
        IMAGE_UPSCALE_APPLICATION,
        IMAGE_TEXT_TO_IMAGE_APPLICATION,
    }
    scanned = (
        ROOT / "livepeer_roboflow/runtime.py",
        ROOT / "livepeer_roboflow/capabilities/adapters.py",
        ROOT / "livepeer_roboflow/cli.py",
    )
    for path in scanned:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.If, ast.Match)):
                continue
            text = ast.get_source_segment(path.read_text(encoding="utf-8"), node) or ""
            assert not any(app in text for app in app_ids), (path, text)
