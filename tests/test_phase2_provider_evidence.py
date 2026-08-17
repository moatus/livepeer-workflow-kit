from __future__ import annotations

import asyncio
import json
import importlib.util
import copy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Sequence

import pytest

import scripts.evidence_trust as trust
import scripts.run_phase2_provider_evidence as producer
from scripts.evidence_trust import EvidenceTrustError, file_sha256
from scripts.run_phase2_provider_evidence import (
    ENVELOPE_FIELDS,
    _catalog_evidence,
    _live_gateway_call,
    _no_compatible_vision_evidence,
    _provider_evidence,
)
from livepeer_roboflow.capabilities import (
    CapabilityInvocation,
    GatewaySDKProvider,
    GatewaySDKSessionTransport,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass
class _M2OfflineSession:
    session_id: str
    app_url: str
    runner_url: str
    control_url: str
    runner: Any = None
    status: str = "active"
    close_calls: int = 0

    async def aclose(self) -> None:
        self.close_calls += 1
        self.status = "closed"


@dataclass(frozen=True)
class _M2OfflinePrice:
    price: int = 1
    currency: str = "wei"
    unit: str = "fixed"


@dataclass(frozen=True)
class _M2OfflineRunner:
    url: str = "https://runner.invalid/session"
    app: str = "livepeer/vision"
    runner_id: str = "offline-runner"
    mode: str = "persistent"
    orchestrator_url: str = "https://orchestrator.invalid"
    raw: Mapping[str, Any] = field(default_factory=dict)
    price_info: _M2OfflinePrice = _M2OfflinePrice()


@dataclass(frozen=True)
class _M2OfflineCallResult:
    data: Mapping[str, Any]
    runner_url: str
    runner: Any = None
    session_id: str = ""
    payment_session: Any = None
    content: bytes | None = None
    content_type: str = ""


class _M2OfflineCursor:
    def __init__(self, candidates: Sequence[Any]) -> None:
        self.candidates = tuple(candidates)
        self.rejections: list[Any] = []


class _M2OfflineSDK:
    LiveRunnerCallResult = _M2OfflineCallResult
    LiveRunnerInstance = _M2OfflineRunner
    LiveRunnerSession = _M2OfflineSession

    def __init__(self, raw: Mapping[str, Any]) -> None:
        self.raw = dict(raw)
        self.selector_calls: list[dict[str, Any]] = []
        self.runner_calls: list[dict[str, Any]] = []
        self.call_error: Exception | None = None
        self.fail_on_call_number: int | None = None

    async def runner_selector(self, **kwargs: Any) -> _M2OfflineCursor:
        self.selector_calls.append(dict(kwargs))
        return _M2OfflineCursor((_M2OfflineRunner(app=str(kwargs["app"])),))

    async def call_runner(self, **kwargs: Any) -> _M2OfflineCallResult:
        self.runner_calls.append(dict(kwargs))
        if self.call_error is not None and (
            self.fail_on_call_number is None
            or len(self.runner_calls) == self.fail_on_call_number
        ):
            raise self.call_error
        runner = kwargs.get("runner")
        if runner is not None:
            return _M2OfflineCallResult(
                data={
                    "session_id": "phase2-offline-session",
                    "app_url": "https://runner.invalid/app",
                    "control_url": (
                        "https://runner.invalid/session/phase2-offline-session"
                    ),
                },
                runner_url=runner.url,
                runner=runner,
                session_id="phase2-offline-session",
            )
        return _M2OfflineCallResult(
            data=dict(self.raw),
            runner_url=str(kwargs.get("runner_url") or ""),
        )


class _M2ObservedGatewayTransport:
    """Test-only lifecycle observer for the restored Phase 2 producer."""

    def __init__(self, inner: GatewaySDKSessionTransport) -> None:
        self.inner = inner
        self.reserve_attempted = False
        self.reserve_completed = False
        self.call_attempted = False
        self.call_completed = False
        self.close_attempted = False
        self.close_completed = False

    async def execute(self, **kwargs: Any) -> Any:
        self.reserve_attempted = True
        self.call_attempted = True
        try:
            result = await self.inner.execute(**kwargs)
        except Exception as exc:
            metadata = getattr(exc, "provider_metadata", {})
            cleanup = metadata.get("cleanup") if isinstance(metadata, Mapping) else {}
            mode = metadata.get("execution_mode") if isinstance(metadata, Mapping) else ""
            self.reserve_completed = mode == "reserved_session"
            self.close_attempted = bool(
                isinstance(cleanup, Mapping) and cleanup.get("attempted")
            )
            self.close_completed = bool(
                isinstance(cleanup, Mapping) and cleanup.get("state") == "closed"
            )
            raise
        self.call_completed = True
        self.reserve_completed = result.execution_mode == "reserved_session"
        self.close_attempted = bool(result.cleanup.get("attempted"))
        self.close_completed = result.cleanup.get("state") == "closed"
        return result


class _M2Phase2FixtureProvider(GatewaySDKProvider):
    """Adapt only the historical Phase 2 fixture's pre-M2 budget shape."""

    async def aexecute(
        self,
        invocation: CapabilityInvocation,
        entry: Any,
    ) -> dict[str, Any]:
        budget = dict(invocation.options.get("budget") or {})
        if "max_price_wei" not in budget:
            discovered = Decimal(str(entry.price_per_work_unit_wei or 1))
            budget.update(
                {
                    "max_price_wei": str(discovered * Decimal("1.012")),
                    "expected_units": 1,
                }
            )
            invocation = replace(
                invocation,
                options={**dict(invocation.options), "budget": budget},
            )
        return await super().aexecute(invocation, entry)


def _m2_offline_gateway_parity() -> dict[str, Any]:
    secret = "phase2-offline-secret"
    raw = {
        "status": "success",
        "data": {"caption": "offline parity"},
        "events": [{"event_type": "vision.completed"}],
        "artifacts": [{"kind": "result", "uri": "artifact://offline"}],
        "usage": {"actual_units": 1, "budget": {"max_total_units": 1}},
        "session": {"session_id": "phase2-offline-session"},
    }
    sdk = _M2OfflineSDK(raw)
    entry = producer.CapabilityManifestEntry(
        capability="livepeer:image-understanding",
        offering="offline-image-understanding",
        tasks=("vision",),
        transports=("http-json",),
        providers=("endpoint", "gateway_sdk"),
        sources=("phase2-offline-contract",),
        runner_app="livepeer/vision",
        configured=True,
        provider_availability={"endpoint": True, "gateway_sdk": True},
        metadata={"gateway_sdk": {"execution_mode": "reserved_session"}},
    )
    registry = producer.CapabilityRegistry((entry,))
    endpoint = producer.LivepeerCapabilityClient(
        registry=registry,
        providers={
            "endpoint": producer.EndpointProvider(
                producer.HandlerEndpointTransport(
                    {"analyze_image": lambda *, invocation, entry: dict(raw)}
                )
            )
        },
    ).analyze_image(
        {"image_path": "offline.png"},
        provider="endpoint",
        offering=entry.offering,
    )
    gateway = producer.LivepeerCapabilityClient(
        registry=registry,
        providers={
            "gateway_sdk": GatewaySDKProvider(
                producer.GatewaySDKConfig(
                    signer_url="https://signer.invalid",
                    signer_headers={"Authorization": f"Bearer {secret}"},
                ),
                transport=GatewaySDKSessionTransport(sdk=sdk),
            )
        },
    ).analyze_image(
        {"image_path": "offline.png"},
        provider="gateway_sdk",
        offering=entry.offering,
        options={
            "budget": {
                "max_price_wei": "1.012",
                "expected_units": 1,
                "max_total_units": 1,
            }
        },
    )
    semantic_keys = ("status", "data", "events", "artifacts", "usage")
    return {
        "endpoint": endpoint,
        "gateway": gateway,
        "schema_equal": set(endpoint) == set(gateway) == ENVELOPE_FIELDS,
        "semantic_equal": all(endpoint[key] == gateway[key] for key in semantic_keys),
        "reserve_contract": bool(
            sdk.selector_calls
            and len(sdk.runner_calls) == 2
            and gateway.get("provider_metadata", {}).get("cleanup", {}).get(
                "close_call_count"
            )
            == 1
        ),
        "secret_redacted": secret not in json.dumps(gateway),
    }


@pytest.fixture(autouse=True)
def _m2_phase2_fixture_adaptation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        producer, "_ObservedGatewayTransport", _M2ObservedGatewayTransport
    )
    monkeypatch.setattr(producer, "GatewaySDKProvider", _M2Phase2FixtureProvider)


def _small_image_proof(
    job_id: str = "job-single",
    *,
    provider: str = "endpoint",
) -> dict[str, object]:
    return {
        "schema_version": "livepeer.paid_vision_t2.v1",
        "paid": True,
        "real_network": True,
        "provider": provider,
        "capability": "openai:vision",
        "offering": "generic-vision-v1",
        "catalog_selection": {
            "catalog_compatibility_verified": True,
            "catalog_selection_method": "livepeer_modules.choose_image_understanding",
            "interaction_mode": "http-reqresp@v0",
            "accepts_image_input": True,
            "image_generation": False,
            "text_only": False,
            "selected_capability": "openai:vision",
            "selected_offering": "generic-vision-v1",
        },
        "operation": "caption",
        "input_kind": "small_image",
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "input_count": 1,
        "operation_count": 1,
        "job_count": 1,
        "job_ids": [job_id],
        "actual_units": 1,
        "max_total_units": 1,
        "input": {
            "sha256": "a" * 64,
            "bytes": 4096,
            "width": 240,
            "height": 240,
        },
    }


def test_catalog_evidence_preserves_recorded_loc_and_local_offerings() -> None:
    raw = json.loads(
        (
            REPO_ROOT
            / "tests"
            / "fixtures"
            / "loc-capabilities-2026-07-19.sanitized.json"
        ).read_text(encoding="utf-8")
    )
    evidence = _catalog_evidence(
        raw=raw,
        status_code=200,
        environ={},
    )
    assert evidence["status"] == "passed"
    assert evidence["loc"]["offering_count"] == 16
    assert len(evidence["loc"]["response_sha256"]) == 64
    assert evidence["loc"]["response_sha256"] == producer._sha256_json(
        evidence["loc"]["raw_catalog"]
    )
    assert evidence["loc"]["provenance"] == {
        "source": "loc",
        "discovery": "dynamic",
        "unfiltered": True,
        "pagination_advertised": False,
        "raw_item_count": len(raw["items"]),
    }
    assert set(evidence["loc"]["offering_ids"]).issubset(
        evidence["merged"]["offering_ids"]
    )
    assert evidence["merged"]["conflict_policy_tested"] is True
    assert set(evidence["merged"]["capability_families"]) == {
        "transcription",
        "vision",
        "chat",
        "image-generation",
        "embeddings",
        "tts",
        "transcode",
    }


def test_catalog_gate_accepts_complete_thirteen_offering_catalog_and_tampering_fails() -> None:
    raw = json.loads(
        (
            REPO_ROOT
            / "tests"
            / "fixtures"
            / "loc-capabilities-2026-07-19.sanitized.json"
        ).read_text(encoding="utf-8")
    )
    raw["items"] = [
        item for item in raw["items"] if item["name"] != "openai:vision"
    ]
    transcription = next(
        item
        for item in raw["items"]
        if item["name"] == "openai:audio-transcriptions"
    )
    transcription["offerings"] = [
        item
        for item in transcription["offerings"]
        if item["id"] == "whisper-large-v3"
    ]
    evidence = _catalog_evidence(raw=raw, status_code=200, environ={})
    gate = _gate_module()

    assert evidence["loc"]["offering_count"] == 13
    assert gate._validate_catalog(evidence) == []

    for mutate, expected in (
        (
            lambda value: value["loc"].__setitem__("offering_count", 16),
            "declared LOC offerings do not match the raw catalog",
        ),
        (
            lambda value: value["loc"].__setitem__("response_sha256", "0" * 64),
            "LOC catalog response checksum does not match the raw document",
        ),
        (
            lambda value: value["loc"]["provenance"].__setitem__(
                "unfiltered", False
            ),
            "LOC evidence lacks unfiltered dynamic catalog provenance",
        ),
    ):
        tampered = copy.deepcopy(evidence)
        mutate(tampered)
        assert expected in gate._validate_catalog(tampered)

    tampered = copy.deepcopy(evidence)
    tampered["loc"]["raw_catalog"]["items"][0]["offerings"][0]["id"] = "changed"
    failures = gate._validate_catalog(tampered)
    assert "LOC catalog response checksum does not match the raw document" in failures
    assert "declared LOC offerings do not match the raw catalog" in failures


def test_no_compatible_blocker_reconciles_to_same_catalog_capture(
    tmp_path: Path,
) -> None:
    raw = {
        "items": [
            {
                "name": "openai:chat-completions",
                "work_unit": "tokens",
                "offerings": [
                    {
                        "id": "text-only",
                        "work_unit": "tokens",
                        "price_per_work_unit_wei": "1",
                        "extra": {"interaction_mode": "http-reqresp@v0"},
                    }
                ],
            }
        ]
    }
    catalog = _catalog_evidence(
        raw=raw,
        status_code=200,
        environ={},
        observed_at="2026-07-27T20:00:00Z",
    )
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(
        json.dumps(catalog, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    provider_evidence = _no_compatible_vision_evidence(
        raw_catalog=raw,
        catalog_evidence=catalog,
        catalog_file_sha256=file_sha256(catalog_path),
    )
    gate = _gate_module()

    assert gate._validate_provider_parity(provider_evidence) == []
    assert gate._validate_provider_catalog_reconciliation(
        provider_evidence,
        catalog,
        catalog_file_sha256=file_sha256(catalog_path),
    ) == []
    blocker = provider_evidence["blocker"]
    assert blocker["catalog_evidence_id"] == catalog["evidence_id"]
    assert blocker["catalog_evidence_sha256"] == file_sha256(catalog_path)
    assert blocker["catalog_sha256"] == catalog["loc"]["response_sha256"]
    assert blocker["requested_task"] == "image_understanding"
    assert blocker["compatible_offering_count"] == 0
    assert blocker["paid_call_attempted"] is False
    assert blocker["observed_at"] == catalog["loc"]["observed_at"]

    tampered = copy.deepcopy(provider_evidence)
    tampered["blocker"]["catalog_sha256"] = "0" * 64
    assert gate._validate_provider_catalog_reconciliation(
        tampered,
        catalog,
        catalog_file_sha256=file_sha256(catalog_path),
    )


def test_no_paid_preflight_fetches_once_and_exits_before_inference(
    monkeypatch,
    tmp_path: Path,
) -> None:
    raw = {
        "items": [
            {
                "name": "openai:chat-completions",
                "work_unit": "tokens",
                "offerings": [
                    {
                        "id": "text-only",
                        "work_unit": "tokens",
                        "price_per_work_unit_wei": "1",
                        "extra": {"interaction_mode": "http-reqresp@v0"},
                    }
                ],
            }
        ]
    }
    fetches: list[tuple[str, str]] = []

    def fetch(base_url: str, api_key: str):
        fetches.append((base_url, api_key))
        return 200, raw

    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(producer, "_fetch_catalog", fetch)
    monkeypatch.setattr(
        producer,
        "_paid_endpoint_vision",
        lambda **_: (_ for _ in ()).throw(AssertionError("paid call attempted")),
    )
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL", "https://loc.test")
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "secret")
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_phase2_provider_evidence.py",
            "--no-paid-catalog-preflight",
        ],
    )

    assert producer.main() == 1
    assert fetches == [("https://loc.test", "secret")]
    catalog = json.loads(
        (tmp_path / "loc-capability-catalog.json").read_text(encoding="utf-8")
    )
    provider_evidence = json.loads(
        (tmp_path / "capability-provider-parity.json").read_text(encoding="utf-8")
    )
    assert _gate_module()._validate_provider_catalog_reconciliation(
        provider_evidence,
        catalog,
        catalog_file_sha256=file_sha256(
            tmp_path / "loc-capability-catalog.json"
        ),
    ) == []
    assert provider_evidence["endpoint"]["provider_receipt_authenticity"] == {
        "verification_status": "unavailable",
        "verified": False,
        "reason_code": "no_provider_call_attempted",
    }


def test_no_paid_preflight_fails_closed_on_compatible_catalog(
    monkeypatch,
    tmp_path: Path,
) -> None:
    raw = json.loads(
        (
            REPO_ROOT
            / "tests"
            / "fixtures"
            / "loc-capabilities-2026-07-19.sanitized.json"
        ).read_text(encoding="utf-8")
    )
    calls = {"fetch": 0, "endpoint": 0, "gateway": 0}

    def fetch(*_):
        calls["fetch"] += 1
        return 200, raw

    def endpoint(**_):
        calls["endpoint"] += 1
        raise AssertionError("endpoint call attempted")

    def gateway(**_):
        calls["gateway"] += 1
        raise AssertionError("gateway call attempted")

    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(producer, "_fetch_catalog", fetch)
    monkeypatch.setattr(producer, "_paid_endpoint_vision", endpoint)
    monkeypatch.setattr(producer, "_live_gateway_call", gateway)
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL", "https://loc.test")
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "secret")
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_phase2_provider_evidence.py",
            "--no-paid-catalog-preflight",
        ],
    )

    assert producer.main() == 1
    assert calls == {"fetch": 1, "endpoint": 0, "gateway": 0}
    assert list(tmp_path.iterdir()) == []


def test_paid_modes_are_mutually_exclusive_before_network(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        producer,
        "_fetch_catalog",
        lambda *_: (_ for _ in ()).throw(AssertionError("network attempted")),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_phase2_provider_evidence.py",
            "--paid-vision",
            "--live-gateway",
        ],
    )
    with pytest.raises(SystemExit) as raised:
        producer.main()
    assert raised.value.code == 2


def test_phase2_writer_rejects_temp_symlink(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)
    victim = tmp_path / "victim.json"
    victim.write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr(trust, "_temporary_name", lambda _: ".fixed.tmp")
    (tmp_path / ".fixed.tmp").symlink_to(victim)

    with pytest.raises((EvidenceTrustError, OSError), match="symlink|existing"):
        producer._write(
            "loc-capability-catalog.json",
            {"secret_free": True},
            replace_existing=False,
        )
    assert victim.read_text(encoding="utf-8") == "unchanged"
    assert not (tmp_path / "loc-capability-catalog.json").exists()


def test_phase2_writer_concurrent_no_overwrite_has_one_winner(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)

    def write(index: int) -> bool:
        try:
            producer._write(
                "capability-provider-parity.json",
                {"secret_free": True, "winner": index},
                replace_existing=False,
            )
            return True
        except EvidenceTrustError:
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(write, range(8)))
    assert results.count(True) == 1
    written = json.loads(
        (tmp_path / "capability-provider-parity.json").read_text(encoding="utf-8")
    )
    assert written["winner"] in range(8)


@pytest.mark.parametrize(
    ("name", "document"),
    (
        (
            "loc-capability-catalog.json",
            {
                "secret_free": True,
                "loc": {
                    "raw_catalog": {
                        "items": [],
                        "accessToken": "opaque-live-credential-redacted-copy",
                    }
                },
            },
        ),
        (
            "capability-provider-parity.json",
            {
                "secret_free": True,
                "provider": {
                    "credential": "github_pat_abcdefghijklmnopqrstuvwxyz123456"
                },
            },
        ),
    ),
)
def test_phase2_writer_secret_scans_entire_document_before_disk(
    monkeypatch,
    tmp_path: Path,
    name: str,
    document: dict[str, object],
) -> None:
    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)
    with pytest.raises(EvidenceTrustError, match="credential-shaped"):
        producer._write(name, document, replace_existing=False)
    assert not (tmp_path / name).exists()
    assert list(tmp_path.iterdir()) == []


def test_existing_no_overwrite_fails_before_catalog_network(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)
    (tmp_path / "loc-capability-catalog.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        producer,
        "_fetch_catalog",
        lambda *_: (_ for _ in ()).throw(AssertionError("network attempted")),
    )
    monkeypatch.setattr(
        "sys.argv",
        ["run_phase2_provider_evidence.py"],
    )
    with pytest.raises(SystemExit) as raised:
        producer.main()
    assert raised.value.code == 2


def test_future_cap_confirmation_is_rejected_before_network(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        producer,
        "_fetch_catalog",
        lambda *_: (_ for _ in ()).throw(AssertionError("network attempted")),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_phase2_provider_evidence.py",
            "--paid-vision",
            "--confirmation-reference",
            "OPS-1234 LOC test account cap review",
            "--confirmed-at",
            "2999-01-01T00:00:00Z",
            "--acknowledge",
            "LOC_TEST_ACCOUNT_CAP_IS_CONFIGURED",
        ],
    )
    with pytest.raises(SystemExit) as raised:
        producer.main()
    assert raised.value.code == 2


def test_direct_producer_offline_gateway_parity_is_semantic_and_secret_free() -> None:
    parity = producer._offline_gateway_parity()
    assert parity["schema_equal"] is True
    assert parity["semantic_equal"] is True
    assert parity["reserve_contract"] is True
    assert parity["secret_redacted"] is True
    assert set(parity["endpoint"]) == set(parity["gateway"]) == ENVELOPE_FIELDS
    assert "phase2-offline-secret" not in json.dumps(parity["gateway"])


def test_provider_evidence_keeps_missing_signer_as_explicit_gate_block(
    monkeypatch,
) -> None:
    monkeypatch.delenv("LIVEPEER_GATEWAY_SIGNER_URL", raising=False)
    monkeypatch.delenv("LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON", raising=False)
    evidence = _provider_evidence(
        {
            "real_network": True,
            "paid_usage_observed": True,
            "budget_capped": True,
        }
    )
    assert evidence["status"] == "external_blocked"
    assert evidence["blocker"]["code"] == "loc_provider_receipt_unverifiable"
    assert evidence["blocker"]["gateway_signer_unprovisioned"] is True
    assert evidence["gateway_sdk"]["live_call"]["real_network"] is False
    assert evidence["normalized_parity"]["required_fields"] == sorted(
        ENVELOPE_FIELDS
    )


class _GatewaySession:
    session_id = "gateway-live-session"
    manifest_id = "gateway-live-manifest"
    app_url = "https://runner.test/app"
    status = "active"


def _gate_module():
    path = REPO_ROOT / "gates" / "phase-2" / "run.py"
    spec = importlib.util.spec_from_file_location("phase2_gate_for_provider_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module




def test_provider_gate_rejects_multijob_vision_proof() -> None:
    endpoint = {
        "real_network": True,
        "paid_usage_observed": True,
        "budget_capped": True,
        "actual_units": 1,
        "max_total_units": 1,
        "paid_vision_proof": _small_image_proof(),
    }
    endpoint["paid_vision_proof"]["job_count"] = 2
    endpoint["paid_vision_proof"]["job_ids"] = ["job-one", "job-two"]
    evidence = _provider_evidence(endpoint)
    failures = _gate_module()._validate_provider_parity(evidence)
    assert any("job_count must equal one" in failure for failure in failures)
    assert any("exactly one job id" in failure for failure in failures)


def test_provider_gate_rejects_two_unit_oversize_or_video_payload_proof() -> None:
    proof = _small_image_proof()
    proof["max_total_units"] = 2
    proof["input"]["height"] = 513
    proof["video_uploaded_to_model"] = True
    evidence = _provider_evidence(
        {
            "real_network": True,
            "paid_usage_observed": True,
            "budget_capped": True,
            "actual_units": 1,
            "max_total_units": 2,
            "paid_vision_proof": proof,
        }
    )
    failures = _gate_module()._validate_provider_parity(evidence)
    assert any("exact one-unit cap" in failure for failure in failures)
    assert any("512px/1MiB" in failure for failure in failures)
    assert any("no video upload" in failure for failure in failures)


def test_provider_gate_rejects_text_only_chat_and_image_generation_identities() -> None:
    gate = _gate_module()
    for capability, offering, expected in (
        ("openai:chat-completions", "qwen3", "text-only Qwen/chat"),
        ("openai:image-generation", "flux-schnell", "image-generation identity"),
    ):
        proof = _small_image_proof()
        proof["capability"] = capability
        proof["offering"] = offering
        proof["catalog_selection"]["selected_capability"] = capability
        proof["catalog_selection"]["selected_offering"] = offering
        failures = gate._paid_vision_proof_failures(proof, "endpoint provider")
        assert any(expected in failure for failure in failures)


def test_loc_no_compatible_vision_offering_is_preserved_as_external_blocker() -> None:
    evidence = json.loads(
        (
            REPO_ROOT
            / "gates/phase-2/evidence/capability-provider-parity.example.json"
        ).read_text(encoding="utf-8")
    )
    gate = _gate_module()
    assert gate._validate_provider_parity(evidence) == [
        "provider evidence producer is missing, stale, or substituted",
        "LOC no-compatible-vision blocker evidence is incomplete",
    ]
    check = gate._gateway_live_check(evidence)
    assert check["ok"] is False
    assert check["detail"]["failures"] == [
        "external blocker: LOC catalog exposes no compatible vision offering"
    ]
    assert "paid_vision_proof" not in evidence["endpoint"]
    assert evidence["blocker"]["requested_task"] == "image_understanding"
    assert "requested_capability" not in evidence["blocker"]




def test_live_gateway_cli_persists_failed_evidence(
    monkeypatch,
    tmp_path: Path,
) -> None:
    raw = json.loads(
        (
            REPO_ROOT
            / "tests"
            / "fixtures"
            / "loc-capabilities-2026-07-19.sanitized.json"
        ).read_text(encoding="utf-8")
    )
    monkeypatch.setattr(producer, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(
        producer,
        "_fetch_catalog",
        lambda *_: (_ for _ in ()).throw(
            AssertionError("live-gateway catalog network attempted")
        ),
    )
    endpoint = {
        "real_network": True,
        "paid_usage_observed": True,
        "budget_capped": True,
        "catalog_provenance": {
            "response_sha256": producer._sha256_json(raw),
        },
    }
    catalog_document = {
        "loc": {
            "raw_catalog": raw,
            "response_sha256": producer._sha256_json(raw),
        }
    }
    catalog_path = tmp_path / "loc-capability-catalog.json"
    catalog_path.write_text(
        json.dumps(catalog_document, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        producer,
        "_load_live_gateway_continuation",
        lambda: (endpoint, catalog_document, raw, catalog_path),
    )
    monkeypatch.setattr(
        producer,
        "_live_gateway_call",
        lambda **_: {
            "attempted": True,
            "real_network": False,
            "signer_credentials_used": True,
            "session_reserved": True,
            "payment_observed": False,
            "capability_executed": False,
            "session_cleaned_up": True,
            "budget_capped": False,
            "failure": {
                "stage": "capability_execution",
                "error_type": "RuntimeError",
            },
        },
    )
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_URL", "https://loc.test")
    monkeypatch.setenv("LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY", "endpoint-secret")
    monkeypatch.setenv("LIVEPEER_GATEWAY_SIGNER_URL", "https://signer.test")
    monkeypatch.setenv(
        "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
        json.dumps({"Authorization": "Bearer signer-secret"}),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "run_phase2_provider_evidence.py",
            "--live-gateway",
            "--replace-existing-evidence",
            "--confirmation-reference",
            "OPS-1234 LOC test account cap review",
            "--confirmed-at",
            "2026-07-27T19:59:00Z",
            "--acknowledge",
            "LOC_TEST_ACCOUNT_CAP_IS_CONFIGURED",
        ],
    )

    assert producer.main() == 1
    evidence = json.loads(
        (tmp_path / "capability-provider-parity.json").read_text(encoding="utf-8")
    )
    assert evidence["status"] == "failed"
    assert evidence["blocker"] == {
        "code": "gateway_sdk_live_execution_failed",
        "stage": "capability_execution",
        "error_type": "RuntimeError",
        "endpoint_receipt_verifiable": False,
        "resume_command": (
            "python3 scripts/run_phase2_provider_evidence.py --live-gateway"
        ),
    }
    assert "endpoint-secret" not in json.dumps(evidence)
    assert "signer-secret" not in json.dumps(evidence)
