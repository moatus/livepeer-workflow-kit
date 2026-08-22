"""Stable machine-output contract shared by the agent-grade CLI commands.

The CLI is the current agent API and a future MCP server will be a mechanical
wrapper around it.  Keep the contract deliberately small: finite JSON commands
return one :data:`CLI_SCHEMA_VERSION` envelope, while streaming event output
uses one :data:`CLI_EVENT_SCHEMA_VERSION` record per line.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Mapping, Optional, Sequence

CLI_SCHEMA_VERSION = "livepeer.cli.v1"
CLI_EVENT_SCHEMA_VERSION = "livepeer.cli.event.v1"

_SAFE_TOKEN_NUMERIC_KEYS = {
    ("completion", "tokens"),
    ("input", "tokens"),
    ("max", "completion", "tokens"),
    ("max", "tokens"),
    ("max", "tokens", "default"),
    ("max", "tokens", "max"),
    ("max", "tokens", "min"),
    ("min", "tokens"),
    ("output", "tokens"),
    ("prompt", "tokens"),
    ("total", "tokens"),
}
_SAFE_CONTAINER_KEYS = {("request", "bounds"), ("token", "usage")}
_SAFE_HASH_KEYS = {("raw", "sha", "256")}
_SAFE_SEMANTIC_KEYS = (
    _SAFE_TOKEN_NUMERIC_KEYS | _SAFE_CONTAINER_KEYS | _SAFE_HASH_KEYS
)
_SAFE_DIAGNOSTIC_KEYS = {
    ("configuration", "fields", "present"),
    ("discovery", "endpoint", "present"),
    ("discovery", "header", "count"),
    ("signer", "endpoint", "present"),
    ("signer", "header", "count"),
}
_SAFE_BOOLEAN_KEYS = {
    ("dry", "run", "without", "credentials"),
}
_TOKEN_OWNERS = {
    "access",
    "api",
    "auth",
    "authentication",
    "bearer",
    "composite",
    "discovery",
    "gateway",
    "orchestrator",
    "payment",
    "refresh",
    "sdk",
    "session",
    "signer",
}
_CREDENTIAL_KEY_STEMS = _TOKEN_OWNERS | {
    "client",
    "delegation",
    "encryption",
    "identity",
    "node",
    "private",
    "secret",
    "service",
    "signing",
    "user",
    "webhook",
    "x",
}
_HEADER_OWNERS = _TOKEN_OWNERS - {"composite", "gateway", "orchestrator", "sdk"}
_COMPACT_CREDENTIAL_SUFFIXES = tuple(
    owner + suffix
    for owner in _TOKEN_OWNERS
    for suffix in ("token", "tokens")
) + tuple(
    owner + suffix
    for owner in _HEADER_OWNERS | {"authorization"}
    for suffix in ("header", "headers", "headerjson", "headersjson")
) + (
    "apikey",
    "apikeys",
    "signingkey",
    "signingkeys",
    "secretkey",
    "secretkeys",
    "encryptionkey",
    "encryptionkeys",
    "privatekey",
    "privatekeys",
    "clientsecret",
    "clientsecrets",
    "paymentenvelope",
    "authorization",
    "password",
    "passphrase",
    "passphrases",
    "credentials",
)
_ACRONYM_BOUNDARY = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_BOUNDARY = re.compile(r"([a-z0-9])([A-Z])")
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_INLINE_ASSIGNMENT_PATTERN = re.compile(
    r"(?P<key>\b[A-Za-z][A-Za-z0-9]*(?:[_.-][A-Za-z0-9]+){0,5})"
    r"(?P<separator>\s*[:=]\s*)"
    r"(?P<value>[^\s,;}\]]+)"
)
_TOKEN_SCHEMA_PATTERN = re.compile(r"integer:[0-9]+\.\.[0-9]+")
_SHA256_PATTERN = re.compile(r"[0-9a-fA-F]{64}")


def redact(value: Any, *, secret_values: Sequence[str] = ()) -> Any:
    """Recursively redact credentials and known secret values.

    Errors are included because exception strings from HTTP/client libraries
    sometimes echo request headers.
    """

    if isinstance(value, Mapping):
        return {
            str(key): (
                "[REDACTED]"
                if _is_secret_key(str(key), item)
                else redact(item, secret_values=secret_values)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact(item, secret_values=secret_values) for item in value]
    if isinstance(value, str):
        text = _BEARER_PATTERN.sub("Bearer [REDACTED]", value)
        text = _INLINE_ASSIGNMENT_PATTERN.sub(_redact_inline_assignment, text)
        for secret in secret_values:
            if secret:
                text = text.replace(str(secret), "[REDACTED]")
        return text
    return value


def _is_secret_key(key: str, value: Any = None) -> bool:
    parts = _semantic_key_parts(key)
    if parts in _SAFE_BOOLEAN_KEYS:
        return type(value) is not bool
    if parts in {("resume", "path"), ("resume", "token")}:
        return False
    if parts in _SAFE_DIAGNOSTIC_KEYS:
        return False
    if not parts:
        return False
    compact = "".join(parts)
    safe_parts = _canonical_safe_parts(parts, compact)
    if safe_parts is not None:
        return not _is_safe_semantic_value(safe_parts, value)
    if compact in {"jwt", "jwts"}:
        return True
    if compact.endswith(("token", "tokens", "secret", "secrets")):
        return True
    for suffix in ("key", "keys"):
        if compact.endswith(suffix):
            stem = compact[: -len(suffix)]
            if any(stem.endswith(owner) for owner in _CREDENTIAL_KEY_STEMS):
                return True
    if compact in {"token", "tokens", "cookie", "cookies", "setcookie"}:
        return True
    if compact.endswith(_COMPACT_CREDENTIAL_SUFFIXES):
        return True
    if parts[-1] in {"credential", "credentials", "password", "passwords", "passwd"}:
        return True
    if parts[-1] in {"passphrase", "passphrases"}:
        return True
    if parts[-1] in {"secret", "secrets"}:
        return True
    if parts[-1] in {"authorization", "cookie", "cookies"}:
        return True
    if len(parts) >= 2 and parts[-2:] in {
        ("api", "key"),
        ("encryption", "key"),
        ("private", "key"),
        ("secret", "key"),
        ("signing", "key"),
        ("client", "secret"),
        ("payment", "envelope"),
        ("set", "cookie"),
    }:
        return True
    if len(parts) >= 3 and parts[-1] == "json" and parts[-2] in {"header", "headers"}:
        return parts[-3] in _HEADER_OWNERS | {"authorization"}
    if parts[-1] in {"token", "tokens"}:
        return True
    if parts[-1] in {"header", "headers"}:
        return len(parts) >= 2 and parts[-2] in _HEADER_OWNERS | {"authorization"}
    return False


def _is_safe_semantic_value(parts: tuple[str, ...], value: Any) -> bool:
    """Allow token counters/schema containers only when their value has that shape."""

    if parts in _SAFE_HASH_KEYS:
        return isinstance(value, str) and bool(_SHA256_PATTERN.fullmatch(value))
    if parts in _SAFE_CONTAINER_KEYS:
        return isinstance(value, Mapping)
    if parts == ("max", "tokens", "schema"):
        return isinstance(value, Mapping) and _is_integer_schema(value)
    if parts[-2:] == ("token", "count"):
        return type(value) is int and value >= 0
    if parts not in _SAFE_TOKEN_NUMERIC_KEYS:
        return False
    if type(value) is int:
        return value >= 0
    if isinstance(value, str):
        return bool(_TOKEN_SCHEMA_PATTERN.fullmatch(value))
    if isinstance(value, Mapping):
        return _is_integer_schema(value) or _is_non_secret_schema(value)
    return False


def _canonical_safe_parts(
    parts: tuple[str, ...], compact: str
) -> tuple[str, ...] | None:
    """Map fused legitimate counter/schema/hash names onto the strict allowlist."""

    if parts in _SAFE_SEMANTIC_KEYS or parts[-2:] == ("token", "count"):
        return parts
    compact_map = {
        "completiontokens": ("completion", "tokens"),
        "inputtokens": ("input", "tokens"),
        "maxcompletiontokens": ("max", "completion", "tokens"),
        "maxtokens": ("max", "tokens"),
        "maxtokensdefault": ("max", "tokens", "default"),
        "maxtokensmax": ("max", "tokens", "max"),
        "maxtokensmin": ("max", "tokens", "min"),
        "maxtokensschema": ("max", "tokens", "schema"),
        "mintokens": ("min", "tokens"),
        "outputtokens": ("output", "tokens"),
        "profilebounds": ("request", "bounds"),
        "prompttokens": ("prompt", "tokens"),
        "rawsha256": ("raw", "sha", "256"),
        "requestbounds": ("request", "bounds"),
        "tokenusage": ("token", "usage"),
        "totaltokens": ("total", "tokens"),
    }
    mapped = compact_map.get(compact)
    if mapped is not None:
        return mapped
    if compact.endswith("tokencount"):
        prefix = compact[: -len("tokencount")]
        return (*(part for part in (prefix,) if part), "token", "count")
    return None


def _is_integer_schema(value: Mapping[Any, Any]) -> bool:
    allowed = {"type", "minimum", "maximum", "default"}
    if not value or any(str(key) not in allowed for key in value):
        return False
    if value.get("type") != "integer":
        return False
    numeric = [value.get(key) for key in ("minimum", "maximum", "default") if key in value]
    return all(type(item) is int and item >= 0 for item in numeric)


def _is_non_secret_schema(value: Mapping[Any, Any]) -> bool:
    try:
        return redact(dict(value)) == dict(value)
    except Exception:  # pragma: no cover - defensive shape check
        return False


def _redact_inline_assignment(match: re.Match[str]) -> str:
    raw_value = match.group("value")
    semantic_value: Any = raw_value
    if re.fullmatch(r"-?[0-9]+", raw_value):
        semantic_value = int(raw_value)
    if not _is_secret_key(match.group("key"), semantic_value):
        return match.group(0)
    return f'{match.group("key")}{match.group("separator")}[REDACTED]'


def _semantic_key_parts(key: str) -> tuple[str, ...]:
    """Normalize separators and case/acronym transitions for key classification."""

    separated = _ACRONYM_BOUNDARY.sub(r"\1_\2", str(key))
    separated = _CAMEL_BOUNDARY.sub(r"\1_\2", separated)
    return tuple(
        part.lower()
        for part in re.findall(r"[A-Za-z]+|[0-9]+", separated)
        if part
    )


def envelope(
    *,
    command: str,
    ok: bool,
    result: Optional[Mapping[str, Any]] = None,
    error: Optional[str] = None,
    compatibility: Optional[Mapping[str, Any]] = None,
    secret_values: Sequence[str] = (),
) -> Dict[str, Any]:
    """Build a versioned finite-command envelope.

    Existing top-level result fields are retained additively during the v1
    transition.  New consumers should read ``result``.
    """

    safe_result = redact(dict(result or {}), secret_values=secret_values)
    safe_error = redact(error, secret_values=secret_values) if error else None
    payload: Dict[str, Any] = {
        "schema_version": CLI_SCHEMA_VERSION,
        "command": command,
        "ok": bool(ok),
        "result": safe_result,
        "error": safe_error,
    }
    for key, value in redact(
        dict(compatibility or result or {}),
        secret_values=secret_values,
    ).items():
        if key not in {"schema_version", "command", "ok", "result", "error"}:
            payload[key] = value
    return payload


def event_record(
    *,
    sequence: int,
    event: Optional[Mapping[str, Any]] = None,
    session_id: Optional[str] = None,
    error: Optional[str] = None,
) -> Dict[str, Any]:
    """Build one versioned NDJSON event-follow record."""

    return {
        "schema_version": CLI_EVENT_SCHEMA_VERSION,
        "command": "events",
        "ok": error is None,
        "sequence": sequence,
        "session_id": session_id,
        "event": redact(dict(event)) if event is not None else None,
        "error": redact(error) if error else None,
    }


__all__ = [
    "CLI_SCHEMA_VERSION",
    "CLI_EVENT_SCHEMA_VERSION",
    "envelope",
    "event_record",
    "redact",
]
