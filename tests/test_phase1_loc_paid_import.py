from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import scripts.evidence_trust as trust
from roboflow_livepeer_blocks.providers import (
    CapabilityCatalog,
    image_understanding_selection_metadata,
)
from scripts.confirm_phase1_spend_cap import ACKNOWLEDGEMENT, confirmation_record
from scripts.evidence_trust import (
    EvidenceTrustError,
    assert_secret_free,
    canonical_json_sha256,
    file_sha256,
    secure_atomic_write_json,
    unverifiable_loc_receipt,
)
from scripts.import_phase1_loc_paid_evidence import (
    FUTURE_SKEW_SECONDS,
    ImportEvidenceError,
    _load_source,
    _reject_future_timestamp,
    build_phase1_evidence,
)
from scripts.run_phase2_provider_evidence import (
    _attach_endpoint_catalog_provenance,
    _catalog_evidence,
    _load_live_gateway_continuation,
    _provider_evidence,
)
import scripts.run_phase2_provider_evidence as phase2_producer

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import_phase1_loc_paid_evidence.py"
CATALOG_FIXTURE = (
    ROOT / "tests" / "fixtures" / "loc-capabilities-2026-07-19.sanitized.json"
)
CONFIRMED_AT = "2026-07-27T19:59:00Z"
PRODUCER_STARTED_AT = "2026-07-27T19:59:30Z"
CATALOG_AT = "2026-07-27T19:59:45Z"
STARTED_AT = "2026-07-27T20:00:00Z"
COMPLETED_AT = "2026-07-27T20:00:01Z"


def _write_json(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def _gate(relative: str, name: str) -> Any:
    path = ROOT / relative
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _source_pair(tmp_path: Path) -> tuple[Path, Path]:
    raw_catalog = json.loads(CATALOG_FIXTURE.read_text(encoding="utf-8"))
    catalog = _catalog_evidence(
        raw=raw_catalog,
        status_code=200,
        environ={},
        observed_at=CATALOG_AT,
    )
    catalog["evidence_id"] = "phase2-loc-catalog-fixture"
    catalog_path = _write_json(tmp_path / "loc-capability-catalog.json", catalog)

    selected = CapabilityCatalog(
        provider_name="livepeer-modules",
        raw=raw_catalog,
    ).image_understanding_offerings(
        capability="openai:vision",
        offering="florence-2-large",
    )[0]
    selection = image_understanding_selection_metadata(selected)
    proof = {
        "schema_version": "livepeer.paid_vision_t2.v1",
        "paid": True,
        "real_network": True,
        "provider": "endpoint",
        "capability": selected.capability,
        "offering": selected.offering,
        "operation": "image_understanding",
        "input_kind": "small_image",
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "input_count": 1,
        "operation_count": 1,
        "job_count": 1,
        "job_ids": ["job-fixture"],
        "work_ids": ["work-fixture"],
        "actual_units": 1,
        "max_total_units": 1,
        "payment_metadata_present": True,
        **selection,
        "catalog_selection": dict(selection),
        "input": {
            "sha256": "a" * 64,
            "bytes": 4096,
            "width": 96,
            "height": 96,
        },
    }
    stages = [
        {
            "ordinal": 1,
            "stage": "open_job",
            "http_status": 200,
            "response_sha256": "1" * 64,
        },
        {
            "ordinal": 2,
            "stage": "inference",
            "http_status": 200,
            "response_sha256": "2" * 64,
        },
        {
            "ordinal": 3,
            "stage": "settlement",
            "http_status": 200,
            "response_sha256": "3" * 64,
        },
    ]
    confirmation = confirmation_record(
        acknowledgement=ACKNOWLEDGEMENT,
        reference="OPS-1234 LOC test account cap review",
        confirmed_at=CONFIRMED_AT,
        recorded_before_network=True,
    )
    lifecycle = {
        "schema_version": "livepeer.loc.paid_lifecycle.v1",
        "status": "completed",
        "transport": "roboflow_livepeer_blocks.loc_jobs.execute_paid_job",
        "wrapper_substitution": False,
        "producer_started_at": PRODUCER_STARTED_AT,
        "endpoint_started_at": STARTED_AT,
        "endpoint_completed_at": COMPLETED_AT,
        "request_id": "request-fixture",
        "job_id": "job-fixture",
        "work_id": "work-fixture",
        "actual_units": 1,
        "max_total_units": 1,
        "capability": selected.capability,
        "offering": selected.offering,
        "input_sha256": "a" * 64,
        "input_bytes": 4096,
        "input_width": 96,
        "input_height": 96,
        "spend_cap_confirmation": confirmation,
        "stages": stages,
    }
    lifecycle_sha256 = canonical_json_sha256(lifecycle)
    endpoint = {
        "real_network": True,
        "paid_usage_observed": True,
        "budget_capped": True,
        "status": "completed",
        "started_at": STARTED_AT,
        "completed_at": COMPLETED_AT,
        "capability": selected.capability,
        "offering": selected.offering,
        "actual_units": 1,
        "max_total_units": 1,
        "operation_count": 1,
        "image_count": 1,
        "image_dimensions": [96, 96],
        "image_bytes": 4096,
        "image_bytes_at_most": 1024 * 1024,
        "model_input_kind": "image",
        "video_uploaded_to_model": False,
        "payment_metadata_present": True,
        "input_source": {
            "kind": "producer_generated_bounded_image",
            "producer": "scripts/run_phase2_provider_evidence.py:_paid_endpoint_vision",
            "sha256": "a" * 64,
            "bytes": 4096,
            "width": 96,
            "height": 96,
        },
        "spend_cap_confirmation": confirmation,
        "job_ids": ["job-fixture"],
        "work_ids": ["work-fixture"],
        "request_id": "request-fixture",
        "request_sequence": stages,
        "lifecycle": lifecycle,
        "lifecycle_sha256": lifecycle_sha256,
        "provider_receipt": unverifiable_loc_receipt(
            lifecycle_sha256=lifecycle_sha256
        ),
        "paid_vision_proof": proof,
        "job_open_status": 200,
        "inference_status": 200,
        "settlement_status": 200,
        "normalized_fields": [
            "artifacts",
            "capability",
            "data",
            "events",
            "offering",
            "provider",
            "provider_metadata",
            "session",
            "status",
            "usage",
        ],
    }
    endpoint = _attach_endpoint_catalog_provenance(
        endpoint,
        catalog_document=catalog,
        catalog_path=catalog_path,
    )
    provider = _provider_evidence(
        endpoint,
        environ={},
        run_spend_cap_confirmation=confirmation,
        run_producer_started_at=PRODUCER_STARTED_AT,
    )
    provider["evidence_id"] = "phase2-provider-parity-fixture"
    provider_path = _write_json(tmp_path / "capability-provider-parity.json", provider)
    return provider_path, catalog_path


def _build(tmp_path: Path) -> tuple[dict[str, Any], Path, Path]:
    provider_path, catalog_path = _source_pair(tmp_path)
    evidence = build_phase1_evidence(
        provider_source=_load_source(provider_path),
        catalog_source=_load_source(catalog_path),
    )
    return evidence, provider_path, catalog_path


def _validate_final(
    evidence: dict[str, Any],
    provider_path: Path,
    catalog_path: Path,
) -> list[str]:
    return _gate("gates/phase-1/run.py", "phase1_adversarial")._validate_loc_paid_evidence(
        evidence,
        phase2_provider=json.loads(provider_path.read_text(encoding="utf-8")),
        phase2_catalog=json.loads(catalog_path.read_text(encoding="utf-8")),
        phase2_provider_sha256=file_sha256(provider_path),
        phase2_catalog_sha256=file_sha256(catalog_path),
    )


def test_import_is_deterministic_but_explicitly_not_gate_eligible(
    tmp_path: Path,
) -> None:
    first, provider_path, catalog_path = _build(tmp_path)
    second = build_phase1_evidence(
        provider_source=_load_source(provider_path),
        catalog_source=_load_source(catalog_path),
    )
    assert first == second
    assert first["status"] == "external_blocked"
    assert first["blocker"]["code"] == "loc_provider_receipt_unverifiable"
    assert _validate_final(first, provider_path, catalog_path) == [
        "external blocker: LOC transport has no verifiable provider lifecycle receipt"
    ]


@pytest.mark.parametrize(
    ("target", "mutate", "expected"),
    [
        (
            "provider",
            lambda value: value["endpoint"].pop("lifecycle"),
            "completed lifecycle",
        ),
        (
            "provider",
            lambda value: value["endpoint"]["lifecycle"].__setitem__(
                "job_id",
                "forged-job",
            ),
            "completed lifecycle",
        ),
        (
            "provider",
            lambda value: value["endpoint"]["request_sequence"][1].__setitem__(
                "stage",
                "settlement",
            ),
            "completed lifecycle",
        ),
        (
            "provider",
            lambda value: value["endpoint"]["catalog_provenance"].__setitem__(
                "evidence_id",
                "wrapper-swapped",
            ),
            "catalog provenance",
        ),
        (
            "catalog",
            lambda value: value["loc"].__setitem__("observed_at", "2026-07-26T00:00:00Z"),
            "catalog",
        ),
        (
            "catalog",
            lambda value: value["producer"].__setitem__("path", "wrapper.py"),
            "canonical Phase 2 producer contract",
        ),
        (
            "catalog",
            lambda value: value["producer"].__setitem__("sha256", "0" * 64),
            "canonical Phase 2 producer contract",
        ),
        (
            "catalog",
            lambda value: value["producer"].__setitem__(
                "wrapper_substitution", True
            ),
            "canonical Phase 2 producer contract",
        ),
        (
            "provider",
            lambda value: value["endpoint"]["spend_cap_confirmation"].__setitem__(
                "confirmed_at",
                "2026-07-27T20:00:30Z",
            ),
            "spend-cap",
        ),
        (
            "provider",
            lambda value: value.__setitem__(
                "token",
                "ghp_abcdefghijklmnopqrstuvwxyz123456",
            ),
            "credential-shaped",
        ),
        (
            "provider",
            lambda value: value.__setitem__("ignoredWrapper", "probe"),
            "unexpected wrapper fields",
        ),
        (
            "provider",
            lambda value: value["endpoint"]["paid_vision_proof"].__setitem__(
                "input",
                {
                    "sha256": "f" * 64,
                    "bytes": 4096,
                    "width": 96,
                    "height": 96,
                },
            ),
            "input",
        ),
    ],
)
def test_import_fails_closed_on_exact_adversarial_mutations(
    tmp_path: Path,
    target: str,
    mutate,
    expected: str,
) -> None:
    provider_path, catalog_path = _source_pair(tmp_path)
    path = provider_path if target == "provider" else catalog_path
    value = json.loads(path.read_text(encoding="utf-8"))
    mutate(value)
    _write_json(path, value)
    with pytest.raises(ImportEvidenceError, match=expected):
        build_phase1_evidence(
            provider_source=_load_source(provider_path),
            catalog_source=_load_source(catalog_path),
        )


def test_direct_forged_final_evidence_cannot_turn_green(tmp_path: Path) -> None:
    evidence, provider_path, catalog_path = _build(tmp_path)
    forged = copy.deepcopy(evidence)
    forged["status"] = "passed"
    forged.pop("blocker")
    forged["provider_receipt"]["verification_status"] = "verified"
    forged["provider_receipt"]["verified"] = True
    failures = _validate_final(forged, provider_path, catalog_path)
    assert any("no supported cryptographic" in failure for failure in failures)

    no_source = copy.deepcopy(forged)
    no_source["source_evidence"].pop("input")
    failures = _validate_final(no_source, provider_path, catalog_path)
    assert "bounded input hash has no lifecycle-bound source" in failures

    ignored_wrapper = copy.deepcopy(evidence)
    ignored_wrapper["ignoredWrapper"] = "probe"
    failures = _validate_final(ignored_wrapper, provider_path, catalog_path)
    assert "Phase 1 LOC evidence contains unexpected wrapper fields" in failures


def test_phase1_gate_rejects_substituted_catalog_producer(tmp_path: Path) -> None:
    evidence, provider_path, catalog_path = _build(tmp_path)
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["producer"]["sha256"] = "0" * 64
    _write_json(catalog_path, catalog)

    failures = _validate_final(evidence, provider_path, catalog_path)
    assert "Phase 2 producer/catalog wrapper is stale or substituted" in failures


def test_phase2_direct_receipt_self_attestation_cannot_turn_green(
    tmp_path: Path,
) -> None:
    provider_path, _ = _source_pair(tmp_path)
    provider = json.loads(provider_path.read_text(encoding="utf-8"))
    provider["status"] = "passed"
    provider.pop("blocker")
    provider["endpoint"]["provider_receipt"]["verification_status"] = "verified"
    provider["endpoint"]["provider_receipt"]["verified"] = True
    failures = _gate(
        "gates/phase-2/run.py",
        "phase2_receipt_forgery",
    )._validate_provider_parity(provider)
    assert any("no supported cryptographic" in failure for failure in failures)


def test_subprocess_reports_external_block_and_refuses_overwrite(tmp_path: Path) -> None:
    provider_path, catalog_path = _source_pair(tmp_path)
    output = tmp_path / "phase1-loc-paid.json"
    command = [
        sys.executable,
        str(SCRIPT),
        "--provider-evidence",
        str(provider_path),
        "--catalog-evidence",
        str(catalog_path),
        "--output",
        str(output),
    ]
    environment = dict(os.environ)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["gate_eligible"] is False
    assert result["status"] == "external_blocked"
    original = output.read_bytes()
    repeated = subprocess.run(
        command,
        cwd=tmp_path,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert repeated.returncode == 1
    assert output.read_bytes() == original


def test_secure_writer_rejects_temp_symlink(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "evidence.json"
    victim = tmp_path / "victim.json"
    victim.write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr(trust, "_temporary_name", lambda _: ".fixed.tmp")
    (tmp_path / ".fixed.tmp").symlink_to(victim)
    with pytest.raises((EvidenceTrustError, OSError), match="symlink|existing"):
        secure_atomic_write_json(output, {"ok": True}, replace_existing=False)
    assert victim.read_text(encoding="utf-8") == "unchanged"
    assert not output.exists()


def test_secure_writer_concurrent_no_overwrite_has_one_winner(tmp_path: Path) -> None:
    output = tmp_path / "evidence.json"

    def write(index: int) -> bool:
        try:
            secure_atomic_write_json(
                output,
                {"winner": index},
                replace_existing=False,
            )
            return True
        except EvidenceTrustError:
            return False

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(write, range(8)))
    assert results.count(True) == 1
    assert json.loads(output.read_text(encoding="utf-8"))["winner"] in range(8)


@pytest.mark.parametrize(
    "key",
    (
        "token",
        "access_token",
        "access-token",
        "accessToken",
        "AccessToken",
        "api_key",
        "api-key",
        "apiKey",
        "ApiKey",
        "signer_headers",
        "signer-headers",
        "signerHeaders",
        "SignerHeaders",
        "private_key",
        "private-key",
        "privateKey",
        "PrivateKey",
    ),
)
def test_secret_scan_canonicalizes_sensitive_key_variants(key: str) -> None:
    with pytest.raises(EvidenceTrustError, match="credential-shaped"):
        assert_secret_free(
            {key: "opaque-live-credential-redacted-copy"},
            "adversarial evidence",
        )


@pytest.mark.parametrize(
    "value",
    (
        "opaque-live-credential-redacted-copy",
        "placeholder",
        "redacted",
        "[redacted]",
        " REDACTED ",
        "redacted later",
        "not stored here",
        "OMITTED",
    ),
)
def test_secret_scan_rejects_nonexact_redaction_bypasses(value: str) -> None:
    with pytest.raises(EvidenceTrustError, match="credential-shaped"):
        assert_secret_free({"accessToken": value}, "adversarial evidence")


@pytest.mark.parametrize(
    "value",
    (None, False, "", "REDACTED", "[REDACTED]", {}, []),
)
def test_secret_scan_allows_only_exact_empty_or_redaction_contract(value: Any) -> None:
    assert_secret_free({"privateKey": value}, "redacted evidence")


def test_import_source_snapshot_hashes_exact_parsed_bytes(tmp_path: Path) -> None:
    path = tmp_path / "source.json"
    payload = b'{"evidence_id":"original","value":1}\n'
    path.write_bytes(payload)

    snapshot = _load_source(path)
    assert snapshot.value == {"evidence_id": "original", "value": 1}
    assert snapshot.sha256 == hashlib.sha256(payload).hexdigest()


def test_json_snapshot_rejects_atomic_path_swap_before_returning_mixed_source(
    tmp_path: Path,
    monkeypatch,
) -> None:
    path = tmp_path / "source.json"
    replacement = tmp_path / "replacement.json"
    original_payload = b'{"evidence_id":"original","value":1}\n'
    replacement_payload = b'{"evidence_id":"replacement","value":2}\n'
    path.write_bytes(original_payload)
    replacement.write_bytes(replacement_payload)
    real_read = trust.os.read
    swapped = False

    def swapping_read(fd: int, size: int) -> bytes:
        nonlocal swapped
        chunk = real_read(fd, size)
        if chunk and not swapped:
            swapped = True
            os.replace(replacement, path)
        return chunk

    monkeypatch.setattr(trust.os, "read", swapping_read)
    with pytest.raises(ImportEvidenceError, match="changed while it was being read"):
        _load_source(path)
    assert json.loads(path.read_text(encoding="utf-8"))["evidence_id"] == "replacement"


def test_import_source_snapshot_rejects_symlink(tmp_path: Path) -> None:
    target = _write_json(tmp_path / "target.json", {"evidence_id": "target"})
    link = tmp_path / "source.json"
    link.symlink_to(target)

    with pytest.raises(ImportEvidenceError, match="non-symlink"):
        _load_source(link)


def test_phase1_gate_rejects_symlinked_paid_evidence(
    tmp_path: Path,
    monkeypatch,
) -> None:
    gate = _gate("gates/phase-1/run.py", "phase1_symlink_snapshot")
    gate_dir = tmp_path / "gates" / "phase-1"
    evidence_dir = gate_dir / "evidence"
    target = _write_json(tmp_path / "target.json", {})
    evidence_dir.mkdir(parents=True)
    (evidence_dir / "loc-paid-inference.json").symlink_to(target)
    monkeypatch.setattr(gate, "GATE_DIR", gate_dir)

    checks = gate._evidence_check()
    assert checks[0]["ok"] is False
    assert "non-symlink" in checks[0]["detail"]["failures"][0]


def test_phase1_gate_rejects_atomic_swap_during_paid_evidence_read(
    tmp_path: Path,
    monkeypatch,
) -> None:
    gate = _gate("gates/phase-1/run.py", "phase1_atomic_swap_snapshot")
    gate_dir = tmp_path / "gates" / "phase-1"
    evidence_dir = gate_dir / "evidence"
    path = _write_json(evidence_dir / "loc-paid-inference.json", {"version": 1})
    replacement = _write_json(tmp_path / "replacement.json", {"version": 2})
    monkeypatch.setattr(gate, "GATE_DIR", gate_dir)
    real_read = trust.os.read
    swapped = False

    def swapping_read(fd: int, size: int) -> bytes:
        nonlocal swapped
        chunk = real_read(fd, size)
        if chunk and not swapped:
            swapped = True
            os.replace(replacement, path)
        return chunk

    monkeypatch.setattr(trust.os, "read", swapping_read)
    checks = gate._evidence_check()

    assert checks[0]["ok"] is False
    assert "changed while it was being read" in checks[0]["detail"]["failures"][0]


def test_phase1_gate_snapshots_each_paid_source_once(
    tmp_path: Path,
    monkeypatch,
) -> None:
    gate = _gate("gates/phase-1/run.py", "phase1_single_snapshot")
    repo_root = tmp_path / "repo"
    gate_dir = repo_root / "gates" / "phase-1"
    phase1_evidence = gate_dir / "evidence"
    phase2_evidence = repo_root / "gates" / "phase-2" / "evidence"
    _write_json(phase1_evidence / "loc-paid-inference.json", {})
    _write_json(phase2_evidence / "capability-provider-parity.json", {})
    _write_json(phase2_evidence / "loc-capability-catalog.json", {})
    producer_path = repo_root / "scripts" / "run_phase2_provider_evidence.py"
    producer_path.parent.mkdir(parents=True)
    producer_path.write_text("# fixture\n", encoding="utf-8")
    monkeypatch.setattr(gate, "GATE_DIR", gate_dir)
    monkeypatch.setattr(gate, "REPO_ROOT", repo_root)
    calls: list[Path] = []
    real_snapshot = gate.read_json_snapshot

    def recording_snapshot(path: Path, label: str):
        calls.append(path)
        return real_snapshot(path, label)

    monkeypatch.setattr(gate, "read_json_snapshot", recording_snapshot)
    gate._evidence_check()

    assert calls == [
        phase1_evidence / "loc-paid-inference.json",
        phase2_evidence / "capability-provider-parity.json",
        phase2_evidence / "loc-capability-catalog.json",
    ]


def test_phase2_reconciliation_requires_exact_catalog_file_and_freshness(
    tmp_path: Path,
) -> None:
    provider_path, catalog_path = _source_pair(tmp_path)
    provider = json.loads(provider_path.read_text(encoding="utf-8"))
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    gate = _gate("gates/phase-2/run.py", "phase2_adversarial")
    assert gate._validate_provider_catalog_reconciliation(
        provider,
        catalog,
        catalog_file_sha256=file_sha256(catalog_path),
    ) == []
    assert gate._validate_provider_catalog_reconciliation(
        provider,
        catalog,
        catalog_file_sha256="0" * 64,
    ) == ["paid endpoint proof does not reconcile to the LOC catalog evidence"]

    stale = copy.deepcopy(provider)
    stale["endpoint"]["started_at"] = "2026-07-27T20:10:00Z"
    assert "paid endpoint catalog selection was stale" in (
        gate._validate_provider_catalog_reconciliation(
            stale,
            catalog,
            catalog_file_sha256=file_sha256(catalog_path),
        )
    )


@pytest.mark.parametrize(
    "label",
    (
        "catalog observed_at",
        "endpoint started_at",
        "endpoint completed_at",
        "spend-cap confirmed_at",
    ),
)
def test_importer_rejects_each_future_timestamp_class(label: str) -> None:
    now = datetime(2026, 7, 27, 20, 0, 0, tzinfo=timezone.utc)
    value = now + timedelta(seconds=FUTURE_SKEW_SECONDS + 1)
    with pytest.raises(ImportEvidenceError, match="300 seconds in the future"):
        _reject_future_timestamp(
            value.isoformat().replace("+00:00", "Z"),
            label,
            validation_now=now,
        )


def test_importer_accepts_explicit_small_future_skew_without_recording_clock() -> None:
    now = datetime(2026, 7, 27, 20, 0, 0, tzinfo=timezone.utc)
    value = now + timedelta(seconds=FUTURE_SKEW_SECONDS)
    assert _reject_future_timestamp(
        value.isoformat().replace("+00:00", "Z"),
        "endpoint started_at",
        validation_now=now,
    ) == value


def test_importer_rejects_internally_ordered_future_source_chain(
    tmp_path: Path,
    monkeypatch,
) -> None:
    this_module = sys.modules[__name__]
    monkeypatch.setattr(this_module, "CONFIRMED_AT", "2999-01-01T19:59:00Z")
    monkeypatch.setattr(this_module, "PRODUCER_STARTED_AT", "2999-01-01T19:59:30Z")
    monkeypatch.setattr(this_module, "CATALOG_AT", "2999-01-01T19:59:45Z")
    monkeypatch.setattr(this_module, "STARTED_AT", "2999-01-01T20:00:00Z")
    monkeypatch.setattr(this_module, "COMPLETED_AT", "2999-01-01T20:00:01Z")
    provider_path, catalog_path = _source_pair(tmp_path)

    with pytest.raises(ImportEvidenceError, match="catalog observed_at.*future"):
        build_phase1_evidence(
            provider_source=_load_source(provider_path),
            catalog_source=_load_source(catalog_path),
            validation_now=datetime(
                2026,
                7,
                27,
                20,
                0,
                0,
                tzinfo=timezone.utc,
            ),
        )


def test_live_gateway_continuation_reuses_exact_wrapper_and_rejects_swap(
    tmp_path: Path,
    monkeypatch,
) -> None:
    provider_path, catalog_path = _source_pair(tmp_path)
    monkeypatch.setattr(phase2_producer, "EVIDENCE_DIR", tmp_path)
    now = datetime(2026, 7, 27, 20, 0, 30, tzinfo=timezone.utc)

    endpoint, catalog, raw_catalog, returned_path = _load_live_gateway_continuation(
        now=now
    )
    assert endpoint == json.loads(provider_path.read_text(encoding="utf-8"))["endpoint"]
    assert raw_catalog == catalog["loc"]["raw_catalog"]
    assert returned_path == catalog_path

    with pytest.raises(RuntimeError, match="stale"):
        _load_live_gateway_continuation(
            now=datetime(2026, 7, 27, 21, 0, 0, tzinfo=timezone.utc)
        )

    swapped = json.loads(catalog_path.read_text(encoding="utf-8"))
    swapped["evidence_id"] = "phase2-loc-catalog-wrapper-swapped"
    _write_json(catalog_path, swapped)
    with pytest.raises(RuntimeError, match="wrapper/file/response"):
        _load_live_gateway_continuation(now=now)


def test_live_gateway_continuation_is_structural_and_red_only_at_authenticity(
    tmp_path: Path,
) -> None:
    provider_path, catalog_path = _source_pair(tmp_path)
    original = json.loads(provider_path.read_text(encoding="utf-8"))
    endpoint = original["endpoint"]
    live_call = {
        "attempted": True,
        "captured_at": "2026-07-27T20:00:03Z",
        "real_network": True,
        "signer_credentials_used": True,
        "session_reserved": True,
        "payment_observed": True,
        "capability_executed": True,
        "session_cleaned_up": True,
        "budget_capped": True,
    }
    continued = _provider_evidence(
        endpoint,
        environ={
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": json.dumps(
                {"Authorization": "Bearer test-placeholder-redacted"}
            ),
        },
        live_call=live_call,
        run_spend_cap_confirmation=endpoint["spend_cap_confirmation"],
        run_producer_started_at="2026-07-27T20:00:02Z",
    )
    gate = _gate("gates/phase-2/run.py", "phase2_continuation_structural")
    assert gate._validate_provider_catalog_reconciliation(
        continued,
        json.loads(catalog_path.read_text(encoding="utf-8")),
        catalog_file_sha256=file_sha256(catalog_path),
    ) == []
    assert gate._validate_provider_parity(
        continued,
        allow_unverifiable_receipt=True,
    ) == []
    assert gate._validate_provider_parity(continued) == [
        "endpoint provider: no supported cryptographic or independent LOC receipt "
        "verifier exists"
    ]
