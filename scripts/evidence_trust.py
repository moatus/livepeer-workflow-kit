"""Shared fail-closed helpers for paid evidence producers and adapters."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SECRET_VALUE_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"glpat-[A-Za-z0-9_-]{20,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{12,}=*"),
    re.compile(
        r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
    ),
)
SENSITIVE_KEY_NAMES = {
    "apikey",
    "authorization",
    "credential",
    "credentials",
    "password",
    "privatekey",
    "secret",
    "signerheaders",
    "signerheadersjson",
    "token",
    "xapikey",
}
SENSITIVE_KEY_SUFFIXES = (
    "apikey",
    "credential",
    "credentials",
    "password",
    "privatekey",
    "secret",
    "token",
)
REDACTION_SENTINELS = frozenset({"REDACTED", "[REDACTED]"})
_CAMEL_ACRONYM_BOUNDARY = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_WORD_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")


class EvidenceTrustError(ValueError):
    """Evidence failed a trust-boundary check."""


@dataclass(frozen=True)
class JsonSnapshot:
    """One regular-file JSON value and the hash of those exact parsed bytes."""

    path: Path
    value: Any
    sha256: str
    size: int
    device: int
    inode: int


def canonical_json_sha256(value: Any) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json_snapshot(path: Path, label: str) -> JsonSnapshot:
    """Read, parse, and hash one stable regular-file inode without path reopens."""

    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_flags |= getattr(os, "O_NOFOLLOW", 0)
    directory_flags |= getattr(os, "O_CLOEXEC", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    file_flags |= getattr(os, "O_CLOEXEC", 0)
    directory_fd: int | None = None
    file_fd: int | None = None
    try:
        directory_fd = os.open(path.parent, directory_flags)
        file_fd = os.open(path.name, file_flags, dir_fd=directory_fd)
        before = os.fstat(file_fd)
        if not stat.S_ISREG(before.st_mode):
            raise EvidenceTrustError(
                f"{label} must be a regular non-symlink file: {path}"
            )
        chunks: list[bytes] = []
        while True:
            chunk = os.read(file_fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        payload = b"".join(chunks)
        after = os.fstat(file_fd)
        stable_fields = (
            "st_dev",
            "st_ino",
            "st_size",
            "st_mtime_ns",
            "st_ctime_ns",
        )
        if (
            any(getattr(before, field) != getattr(after, field) for field in stable_fields)
            or len(payload) != after.st_size
        ):
            raise EvidenceTrustError(f"{label} changed while it was being read: {path}")
        try:
            value = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvidenceTrustError(f"{label} is not valid UTF-8 JSON: {path}") from exc
        return JsonSnapshot(
            path=path,
            value=value,
            sha256=hashlib.sha256(payload).hexdigest(),
            size=len(payload),
            device=after.st_dev,
            inode=after.st_ino,
        )
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise EvidenceTrustError(
                f"{label} must be a regular non-symlink file: {path}"
            ) from exc
        raise EvidenceTrustError(f"{label} is unavailable: {path}") from exc
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if directory_fd is not None:
            os.close(directory_fd)


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and bool(SHA256_RE.fullmatch(value))


def parse_timestamp(value: Any, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise EvidenceTrustError(f"{label} is missing")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EvidenceTrustError(f"{label} is not ISO-8601") from exc
    if parsed.tzinfo is None:
        raise EvidenceTrustError(f"{label} must include a timezone")
    return parsed


def confirmation_before_network(
    confirmation: Mapping[str, Any],
    *,
    producer_started_at: str,
    now: datetime | None = None,
) -> None:
    if (
        confirmation.get("scope") != "Cloudspe/LOC test account"
        or confirmation.get("method") != "human_account_policy_review"
        or confirmation.get("contains_secret") is not False
        or confirmation.get("recorded_before_network") is not True
    ):
        raise EvidenceTrustError("hard-spend-cap confirmation contract is incomplete")
    confirmed = parse_timestamp(confirmation.get("confirmed_at"), "confirmed_at")
    started = parse_timestamp(producer_started_at, "producer_started_at")
    current = now or datetime.now(timezone.utc)
    if confirmed > current:
        raise EvidenceTrustError("hard-spend-cap confirmation cannot be in the future")
    if confirmed > started:
        raise EvidenceTrustError(
            "hard-spend-cap confirmation must precede every producer network call"
        )


def _canonical_key_parts(value: Any) -> tuple[str, ...]:
    text = str(value).strip()
    text = _CAMEL_ACRONYM_BOUNDARY.sub(r"\1 \2", text)
    text = _CAMEL_WORD_BOUNDARY.sub(r"\1 \2", text)
    return tuple(
        part.lower()
        for part in re.split(r"[^A-Za-z0-9]+", text)
        if part
    )


def _is_sensitive_key(value: Any) -> bool:
    canonical = "".join(_canonical_key_parts(value))
    return canonical in SENSITIVE_KEY_NAMES or canonical.endswith(
        SENSITIVE_KEY_SUFFIXES
    )


def _is_empty_or_redacted(value: Any) -> bool:
    if value is None or value is False or value == "":
        return True
    if isinstance(value, str):
        return value in REDACTION_SENTINELS
    if isinstance(value, (Mapping, list, tuple, set, frozenset)):
        return len(value) == 0
    return False


def assert_secret_free(value: Any, label: str) -> None:
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, Mapping):
            for key, nested in current.items():
                if _is_sensitive_key(key) and not _is_empty_or_redacted(nested):
                    raise EvidenceTrustError(
                        f"{label} contains credential-shaped material under {key!r}"
                    )
                pending.append(nested)
        elif isinstance(current, (list, tuple)):
            pending.extend(current)
        elif isinstance(current, str):
            for pattern in SECRET_VALUE_PATTERNS:
                if pattern.search(current):
                    raise EvidenceTrustError(
                        f"{label} contains credential-shaped material"
                    )


def _temporary_name(target_name: str) -> str:
    return f".{target_name}.{secrets.token_hex(16)}.tmp"


def secure_atomic_write_json(
    path: Path,
    value: Mapping[str, Any],
    *,
    replace_existing: bool,
) -> None:
    """Write JSON without following target/temp symlinks or racing no-overwrite.

    The no-overwrite path uses an atomic hard-link publication from an
    unpredictable ``O_EXCL|O_NOFOLLOW`` temporary inode. Directory and file
    data are fsynced before success is reported.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_flags |= getattr(os, "O_NOFOLLOW", 0)
    directory_fd = os.open(path.parent, directory_flags)
    temporary_name = _temporary_name(path.name)
    temporary_fd: int | None = None
    temporary_created = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        flags |= getattr(os, "O_NOFOLLOW", 0)
        temporary_fd = os.open(
            temporary_name,
            flags,
            0o600,
            dir_fd=directory_fd,
        )
        temporary_created = True
        payload = (
            json.dumps(dict(value), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        offset = 0
        while offset < len(payload):
            offset += os.write(temporary_fd, payload[offset:])
        os.fsync(temporary_fd)
        os.close(temporary_fd)
        temporary_fd = None
        if replace_existing:
            os.replace(
                temporary_name,
                path.name,
                src_dir_fd=directory_fd,
                dst_dir_fd=directory_fd,
            )
            temporary_created = False
        else:
            try:
                os.link(
                    temporary_name,
                    path.name,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                    follow_symlinks=False,
                )
            except FileExistsError as exc:
                raise EvidenceTrustError(
                    f"output already exists: {path}; pass --replace-existing only after review"
                ) from exc
            os.unlink(temporary_name, dir_fd=directory_fd)
            temporary_created = False
        os.fsync(directory_fd)
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.EEXIST}:
            raise EvidenceTrustError(
                f"refused symlink or existing output while writing {path}"
            ) from exc
        raise
    finally:
        if temporary_fd is not None:
            os.close(temporary_fd)
        if temporary_created:
            try:
                os.unlink(temporary_name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        os.close(directory_fd)


def unverifiable_loc_receipt(*, lifecycle_sha256: str) -> dict[str, Any]:
    if not is_sha256(lifecycle_sha256):
        raise EvidenceTrustError("lifecycle hash is invalid")
    return {
        "schema_version": "livepeer.loc.provider_receipt.v1",
        "verification_status": "unavailable",
        "verified": False,
        "lifecycle_sha256": lifecycle_sha256,
        "reason_code": "loc_transport_no_verifiable_lifecycle_receipt",
        "required_external_material": [
            "provider-issued canonical lifecycle receipt bytes",
            "provider signature over those canonical bytes",
            "authenticated signer key/id binding",
            "replay-resistant job/work/request identifiers and settlement result",
        ],
    }


def provider_receipt_failures(value: Any, label: str) -> list[str]:
    """Reject all current LOC receipts until a normative verifier is available."""

    receipt = value if isinstance(value, Mapping) else {}
    failures: list[str] = []
    if receipt.get("schema_version") != "livepeer.loc.provider_receipt.v1":
        failures.append(f"{label}: provider receipt schema is missing")
    if not is_sha256(receipt.get("lifecycle_sha256")):
        failures.append(f"{label}: provider receipt lifecycle hash is missing")
    # LOC has not published canonical signed bytes or an authenticated signer
    # binding. A JSON boolean must never substitute for that verifier.
    failures.append(
        f"{label}: no supported cryptographic or independent LOC receipt verifier exists"
    )
    return failures
