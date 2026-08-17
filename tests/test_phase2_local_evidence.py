from __future__ import annotations

import hashlib
import io
import json
import struct
import tarfile
from pathlib import Path

import pytest

from scripts.run_phase2_local_evidence import (
    _audio_markers,
    _release_checksum,
    _tcp_client_uri,
    main,
)


def test_tcp_consumer_uri_removes_only_listener_flag() -> None:
    assert (
        _tcp_client_uri("tcp://127.0.0.1:1234?listen=1&timeout=5")
        == "tcp://127.0.0.1:1234?timeout=5"
    )


def test_audio_marker_detector_reads_real_pcm_windows(tmp_path: Path) -> None:
    sample_rate = 16_000
    samples = [0] * (sample_rate * 2)
    for start in (4_000, 20_000):
        for index in range(start, start + 1_600):
            samples[index] = 12_000 if index % 2 else -12_000
    pcm = tmp_path / "markers.pcm"
    pcm.write_bytes(b"".join(struct.pack("<h", sample) for sample in samples))
    count, markers = _audio_markers(pcm, sample_rate=sample_rate)
    assert count == len(samples)
    assert markers == [4_000, 20_000]


def test_release_checksum_binds_active_binary_to_verified_archive(
    tmp_path: Path,
) -> None:
    binary_bytes = b"phase2-mediamtx-fixture"
    binary = tmp_path / "mediamtx"
    binary.write_bytes(binary_bytes)
    archive = tmp_path / "mediamtx_v1.2.3_linux_amd64.tar.gz"
    info = tarfile.TarInfo("mediamtx")
    info.size = len(binary_bytes)
    with tarfile.open(archive, "w:gz") as bundle:
        bundle.addfile(info, io.BytesIO(binary_bytes))
    archive_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    (tmp_path / "selected.sha256").write_text(
        f"{archive_sha} *{archive.name}\n",
        encoding="utf-8",
    )
    result = _release_checksum(binary)
    assert result["checksum_verified"] is True
    assert result["release_archive_sha256"] == archive_sha
    assert result["binary_sha256"] == hashlib.sha256(binary_bytes).hexdigest()


def test_missing_binary_fails_as_single_json_document(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MEDIAMTX_BINARY", raising=False)
    assert main([]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False
    assert "never downloads MediaMTX" in output["error"]
    assert output["workflow_runtime_parity"]["produced"] is False
