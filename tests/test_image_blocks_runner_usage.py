"""Block-boundary regression: the emitted workflow ``usage`` must carry the full
single-image proof that ``_workflow_vision_usage`` reads.

Real stock Florence self-hosted output reports only coarse
``{'images','operations','provider','work_units'}`` usage with no SHA/dimensions.
These tests invoke the real block ``run()`` with a temp image (the encoder is
stubbed with Pillow because OpenCV is absent in this env) and an injected
capability adapter, and assert the *emitted* usage — not a recipe fake.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict

import pytest

from livepeer_roboflow.auto_clipper.recorded import runner_vision_provenance
from livepeer_roboflow.capabilities import (
    CapabilityManifestEntry,
    CapabilityProviderError,
    CapabilityRegistry,
    EndpointProvider,
    HandlerEndpointTransport,
    RunnerProvider,
    VisionCapabilityAdapter,
)
from roboflow_livepeer_blocks.image_blocks import LivepeerImageScreenUnderstandingV1

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _real_adapter(provider: str, handler: Any) -> VisionCapabilityAdapter:
    """A real VisionCapabilityAdapter wired to a real provider over a handler.

    Exercises the genuine provider -> normalize/_failed_result envelope shape,
    so failure tests use real return shapes rather than hand-built dicts.
    """

    transport = HandlerEndpointTransport({"analyze_image": handler})
    impl = RunnerProvider(transport) if provider == "runner" else EndpointProvider(transport)
    entry = CapabilityManifestEntry(
        capability="florence-2",
        offering="florence-2-large",
        tasks=("vision", "analyze-image"),
        transports=("http-json",),
        providers=(provider,),
        sources=("workflow-block",),
        endpoint="http://florence2-runner:8080",
        provider_availability={provider: True},
    )
    return VisionCapabilityAdapter(
        registry=CapabilityRegistry([entry]),
        providers={provider: impl},
    )


def _run_block_with_adapter(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    provider: str,
    adapter: VisionCapabilityAdapter,
) -> Any:
    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(_pil_write_image),
    )
    backend = "livepeer_remote" if provider == "endpoint" else "remote"
    block = LivepeerImageScreenUnderstandingV1(
        vision_backend=backend,
        vision_capability="florence-2",
        vision_offering="florence-2-large",
        capability_adapter=adapter,
    )
    return block.run(
        image=object(),
        output_dir=str(tmp_path),
        provider=provider,
        analysis_mode="image_understanding",
        max_total_units=1,
    )


def _pil_write_image(image: Any, directory: Path, index: int, *, bound_for_paid: bool) -> Path:
    from PIL import Image

    path = Path(directory) / f"frame-{index:06d}.jpg"
    Image.new("RGB", (320, 180), (123, 45, 67)).save(path, format="JPEG", quality=85)
    return path


class _SelfHostedAdapter:
    """Returns the coarse self-hosted usage the real Florence runner emits."""

    def call(self, payload: Dict[str, Any], *, provider: str, capability: str, offering: str, session: Any) -> Dict[str, Any]:
        assert Path(payload["image_path"]).is_file()
        return {
            "data": {
                "caption": "a scene",
                "model_input_kind": "image",
                "video_uploaded_to_model": False,
            },
            "usage": {
                "images": 1,
                "operations": 1,
                "provider": "self_hosted_runner",
                "work_units": 1,
            },
            "events": [],
            "artifacts": [],
            "status": "completed",
        }


class _PaidAdapter:
    """Returns a paid endpoint result with real job/payment/cost usage fields."""

    def call(self, payload: Dict[str, Any], *, provider: str, capability: str, offering: str, session: Any) -> Dict[str, Any]:
        return {
            "data": {"caption": "a scene"},
            "usage": {
                "actual_units": 1,
                "max_total_units": 1,
                "jobs_opened": 1,
                "job_ids": ["job-1"],
                "work_ids": ["work-1"],
                "cost_usd": 0.02,
                "usage_metadata_present": True,
                "payment_metadata_present": True,
            },
            "events": [],
            "artifacts": [],
            "status": "completed",
        }


def test_runner_block_emits_full_single_image_usage_proof(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(_pil_write_image),
    )
    block = LivepeerImageScreenUnderstandingV1(
        vision_backend="remote",
        vision_capability="florence-2",
        vision_offering="florence-2-large",
        capability_adapter=_SelfHostedAdapter(),
    )
    results = block.run(
        image=object(),
        session_id="sess",
        output_dir=str(tmp_path),
        provider="runner",
        analysis_mode="image_understanding",
        max_total_units=1,
        livepeer_capability="florence-2",
        livepeer_offering="florence-2-large",
    )

    usage = results[0]["usage"]
    # Authoritative model-input proof computed from the exact written file.
    assert _HEX64.match(usage["model_input_sha256"])
    assert 0 < usage["model_input_bytes"] <= 1024 * 1024
    assert usage["model_input_width"] == 320
    assert usage["model_input_height"] == 180
    assert usage["model_input_frame_index"] == 0
    assert usage["model_input_kind"] == "image"
    assert usage["video_uploaded_to_model"] is False
    # Normalized non-paid bounded-op fields.
    assert usage["actual_units"] == 1
    assert usage["max_total_units"] == 1
    assert usage["jobs_opened"] == 0
    assert usage["job_ids"] == []
    assert usage["work_ids"] == []
    assert usage["cost_usd"] == 0.0
    assert usage["capability"] == "florence-2"
    assert usage["offering"] == "florence-2-large"
    # Result data is enriched too.
    assert _HEX64.match(results[0]["result"]["data"]["model_input_sha256"])


def test_runner_block_usage_satisfies_recipe_vision_proof(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The emitted block usage must let the recipe's fail-closed vision proof pass
    # for a frame of matching dimensions (no recipe fake involved).
    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(_pil_write_image),
    )
    block = LivepeerImageScreenUnderstandingV1(
        vision_backend="remote",
        vision_capability="florence-2",
        vision_offering="florence-2-large",
        capability_adapter=_SelfHostedAdapter(),
    )
    usage = block.run(
        image=object(),
        output_dir=str(tmp_path),
        provider="runner",
        analysis_mode="image_understanding",
        max_total_units=1,
    )[0]["usage"]

    # The recipe consumes the usage row (as _workflow_vision_usage would surface
    # it) against the extracted frame's own metadata.
    frame_meta = {
        "sha256": "sha256:" + "a" * 64,  # distinct from re-encoded model input
        "width": 320,
        "height": 180,
        "bytes": 9_000,
    }
    stamped = runner_vision_provenance(usage, frame_meta)
    assert stamped["provider"] == "runner"
    assert stamped["recorded"] is False
    assert stamped["extracted_frame_sha256"] == "sha256:" + "a" * 64
    assert stamped["model_input_sha256"] == usage["model_input_sha256"]
    assert stamped["model_input_sha256"] != "a" * 64  # the two hashes differ


def test_paid_block_preserves_paid_fields_and_backfills_proof(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        LivepeerImageScreenUnderstandingV1,
        "_write_image",
        staticmethod(_pil_write_image),
    )
    block = LivepeerImageScreenUnderstandingV1(
        vision_backend="livepeer_remote",
        vision_capability="qwen2-vl",
        vision_offering="qwen2-vl-7b",
        capability_adapter=_PaidAdapter(),
    )
    usage = block.run(
        image=object(),
        output_dir=str(tmp_path),
        provider="endpoint",
        analysis_mode="image_understanding",
        max_total_units=1,
    )[0]["usage"]

    # Real paid values preserved, never overwritten.
    assert usage["jobs_opened"] == 1
    assert usage["job_ids"] == ["job-1"]
    assert usage["work_ids"] == ["work-1"]
    assert usage["cost_usd"] == 0.02
    assert usage["actual_units"] == 1
    assert usage["payment_metadata_present"] is True
    # Model-input provenance backfilled from the exact written file.
    assert _HEX64.match(usage["model_input_sha256"])
    assert usage["model_input_width"] == 320
    assert usage["model_input_height"] == 180
    assert usage["model_input_kind"] == "image"
    assert usage["capability"] == "qwen2-vl"
    assert usage["offering"] == "qwen2-vl-7b"


# --------------------------------------------------------------------------------------
# Fail-closed: a failed/error/invalid remote capability result must halt the block
# before any local model-input proof is attached (adversarial finding).
# --------------------------------------------------------------------------------------


def _raise(exc: Exception):
    def _handler(*, invocation: Any, entry: Any) -> Any:
        raise exc

    return _handler


@pytest.mark.parametrize("provider", ["runner", "endpoint"])
@pytest.mark.parametrize(
    "handler",
    [
        _raise(ConnectionError("connection refused")),
        _raise(TimeoutError("read timed out")),
        _raise(RuntimeError("HTTP 502 Bad Gateway")),
        lambda *, invocation, entry: {"status": "failed", "data": {"error": "runner error"}, "usage": {}},
        lambda *, invocation, entry: {},  # empty result: no evidence
        lambda *, invocation, entry: {"error": "boom"},  # error payload, no evidence
        lambda *, invocation, entry: {  # malformed success envelope: empty data+usage
            "status": "completed",
            "provider": "runner",
            "data": {},
            "usage": {},
        },
    ],
    ids=["unreachable", "timeout", "http-failure", "status-failed", "empty", "error", "no-evidence"],
)
def test_failed_capability_result_halts_before_proof(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str, handler: Any
) -> None:
    adapter = _real_adapter(provider, handler)
    with pytest.raises(CapabilityProviderError):
        _run_block_with_adapter(monkeypatch, tmp_path, provider=provider, adapter=adapter)
    # No enriched/normalized usage artifact should have been produced on disk
    # beyond the extracted frame; the block raised before returning results.
    assert not (tmp_path / "vision-frames" / "frame-000000.jpg").with_suffix(".usage.json").exists()


@pytest.mark.parametrize("provider", ["runner", "endpoint"])
def test_valid_real_provider_path_succeeds_without_paid_synthesis(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, provider: str
) -> None:
    if provider == "runner":
        body = {
            "data": {"caption": "a scene"},
            "usage": {"images": 1, "operations": 1, "provider": "self_hosted_runner", "work_units": 1},
        }
    else:
        body = {
            "data": {"caption": "a scene"},
            "usage": {
                "actual_units": 1,
                "max_total_units": 1,
                "jobs_opened": 1,
                "job_ids": ["job-1"],
                "work_ids": ["work-1"],
                "cost_usd": 0.02,
            },
        }
    adapter = _real_adapter(provider, lambda *, invocation, entry: body)
    results = _run_block_with_adapter(monkeypatch, tmp_path, provider=provider, adapter=adapter)
    usage = results[0]["usage"]
    assert _HEX64.match(usage["model_input_sha256"])
    if provider == "runner":
        # No paid metadata is synthesized for the non-paid runner path.
        assert usage["actual_units"] == 1
        assert usage["cost_usd"] == 0.0
        assert usage["job_ids"] == [] and usage["work_ids"] == []
    else:
        # Real paid values are preserved, not synthesized.
        assert usage["job_ids"] == ["job-1"]
        assert usage["cost_usd"] == 0.02
