"""Generic single-shot Gateway application call driver."""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
from dataclasses import dataclass
import time
from typing import Any, Mapping, Protocol


GATEWAY_CALL_CAPABILITY = "gateway.call"
GATEWAY_CALL_PROFILE = "livepeer.gateway-call.single-shot-json@v1"
GATEWAY_CALL_DEFAULT_CONTENT_TYPE = "application/json"
GATEWAY_CALL_MAX_PAYLOAD_BYTES = 1_000_000


class GatewayCallProtocolError(ValueError):
    """Stable, body-free failure at the generic Gateway call boundary."""

    def __init__(self, code: str, summary: str) -> None:
        super().__init__(summary)
        self.code = code
        self.summary = summary


@dataclass(frozen=True)
class PreparedGatewayCall:
    app: str
    payload: dict[str, Any]
    request_content_type: str
    request_path: str
    payload_bytes: bytes
    timeout_seconds: float


class GatewayCallApplicationClient(Protocol):
    async def call_json(
        self,
        *,
        app: str,
        payload: Mapping[str, Any],
        content_type: str,
        request_path: str,
        timeout_seconds: float,
    ) -> Mapping[str, Any]: ...


class GenericGatewayCallDriver:
    """Passthrough driver for one advertised single-shot Gateway JSON app."""

    driver_id = "gateway.call.single-shot-json@v1"

    async def prepare(
        self, inputs: Mapping[str, Any], *, deadline: float
    ) -> PreparedGatewayCall:
        app = _non_empty_string(
            inputs.get("app"),
            field="app",
            code="gateway_app_invalid",
            max_length=256,
        )
        payload = _json_object(inputs.get("payload"))
        payload_bytes = _canonical_payload_bytes(payload)
        if len(payload_bytes) > GATEWAY_CALL_MAX_PAYLOAD_BYTES:
            raise GatewayCallProtocolError(
                "gateway_payload_too_large",
                "generic gateway call payload exceeds the offline safety bound",
            )
        content_type = _json_request_content_type(
            inputs.get("content_type", GATEWAY_CALL_DEFAULT_CONTENT_TYPE)
        )
        request_path = _request_path(inputs.get("request_path"))
        timeout_seconds = _timeout_seconds(inputs.get("timeout_seconds"), deadline)
        return PreparedGatewayCall(
            app=app,
            payload=payload,
            request_content_type=content_type,
            request_path=request_path,
            payload_bytes=payload_bytes,
            timeout_seconds=timeout_seconds,
        )

    async def invoke(
        self,
        application: GatewayCallApplicationClient,
        prepared: PreparedGatewayCall,
    ) -> Mapping[str, Any]:
        raw = await application.call_json(
            app=prepared.app,
            payload=prepared.payload,
            content_type=prepared.request_content_type,
            request_path=prepared.request_path,
            timeout_seconds=prepared.timeout_seconds,
        )
        if not isinstance(raw, Mapping):
            raise GatewayCallProtocolError(
                "gateway_response_malformed",
                "generic gateway call application returned a non-object carrier",
            )
        return {"raw": dict(raw), "request": prepared}

    def normalize(self, result: Mapping[str, Any]) -> Mapping[str, Any]:
        raw = result.get("raw")
        prepared = result.get("request")
        if not isinstance(raw, Mapping) or not isinstance(prepared, PreparedGatewayCall):
            raise GatewayCallProtocolError(
                "gateway_response_malformed",
                "generic gateway call returned a malformed response envelope",
            )
        response_content_type = _response_content_type(raw)
        parsed = raw.get("data")
        raw_content = raw.get("content")
        if isinstance(parsed, Mapping):
            data = _json_response_object(parsed)
            content = ""
            response_bytes = _canonical_payload_bytes(data)
            content_encoding = None
        else:
            data = {}
            content, response_bytes, content_encoding = _decode_content(raw_content)
        metadata: dict[str, Any] = {
            "driver_id": self.driver_id,
            "application": prepared.app,
            "protocol": GATEWAY_CALL_PROFILE,
            "request_bounds": {
                "content_type": prepared.request_content_type,
                "request_path": prepared.request_path or "/",
                "payload_bytes": len(prepared.payload_bytes),
                "timeout_seconds": prepared.timeout_seconds,
            },
            "response_content_type": response_content_type,
            "response_sha256": hashlib.sha256(response_bytes).hexdigest(),
            "operation_count": 1,
        }
        if content_encoding is not None:
            metadata["content_encoding"] = content_encoding
        return {
            "status": "completed",
            "data": {
                "data": data,
                "content": content,
                "content_type": response_content_type,
            },
            "usage": {},
            "events": [],
            "provider_metadata": metadata,
        }


def _json_object(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise GatewayCallProtocolError(
            "gateway_payload_invalid",
            "generic gateway call payload must be a JSON object",
        )
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        decoded = json.loads(encoded.decode("utf-8"))
    except (TypeError, ValueError, UnicodeError) as exc:
        raise GatewayCallProtocolError(
            "gateway_payload_invalid",
            "generic gateway call payload must be JSON encodable",
        ) from exc
    if not isinstance(decoded, dict):
        raise GatewayCallProtocolError(
            "gateway_payload_invalid",
            "generic gateway call payload must be a JSON object",
        )
    return decoded


def _canonical_payload_bytes(value: Mapping[str, Any]) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _non_empty_string(
    value: Any,
    *,
    field: str,
    code: str,
    max_length: int,
) -> str:
    if not isinstance(value, str):
        raise GatewayCallProtocolError(code, f"{field} must be a non-empty string")
    stripped = value.strip()
    if not stripped or len(stripped) > max_length:
        raise GatewayCallProtocolError(code, f"{field} must be a non-empty string")
    if any(character in stripped for character in "\r\n\t"):
        raise GatewayCallProtocolError(code, f"{field} contains control characters")
    return stripped


def _json_request_content_type(value: Any) -> str:
    if value is None:
        return GATEWAY_CALL_DEFAULT_CONTENT_TYPE
    content_type = _non_empty_string(
        value,
        field="content_type",
        code="gateway_content_type_invalid",
        max_length=128,
    )
    if content_type.lower() != GATEWAY_CALL_DEFAULT_CONTENT_TYPE:
        raise GatewayCallProtocolError(
            "gateway_content_type_unsupported",
            "generic gateway call only supports application/json request payloads",
        )
    return GATEWAY_CALL_DEFAULT_CONTENT_TYPE


_REQUEST_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9._~!$&'()*+,;=:@-]+$")


def validate_gateway_request_path(value: Any) -> str:
    """Validate a Gateway runner-relative request path.

    Returns ``""`` for omitted, empty, or root paths so provider code preserves
    existing root URL behavior.
    """

    if value is None:
        return ""
    if isinstance(value, str) and not value.strip():
        return ""
    path = _non_empty_string(
        value,
        field="request_path",
        code="gateway_request_path_invalid",
        max_length=512,
    )
    if path == "/":
        return ""
    if "://" in path or path.startswith("//"):
        raise GatewayCallProtocolError(
            "gateway_request_path_invalid",
            "request_path must be a path, not an absolute URL",
        )
    if "?" in path or "#" in path:
        raise GatewayCallProtocolError(
            "gateway_request_path_invalid",
            "request_path must not include query or fragment components",
        )
    if "\\" in path or "%" in path:
        raise GatewayCallProtocolError(
            "gateway_request_path_invalid",
            "request_path must not include escapes or backslashes",
        )
    if not path.startswith("/"):
        raise GatewayCallProtocolError(
            "gateway_request_path_invalid",
            "request_path must be empty, '/', or begin with '/'",
        )
    segments = path.split("/")[1:]
    if not segments or any(segment in {"", ".", ".."} for segment in segments):
        raise GatewayCallProtocolError(
            "gateway_request_path_invalid",
            "request_path must contain non-empty non-dot path segments",
        )
    if not all(_REQUEST_PATH_SEGMENT.fullmatch(segment) for segment in segments):
        raise GatewayCallProtocolError(
            "gateway_request_path_invalid",
            "request_path contains unsupported path characters",
        )
    return path


def _request_path(value: Any) -> str:
    return validate_gateway_request_path(value)


def _json_response_object(value: Any) -> dict[str, Any]:
    try:
        return _json_object(value)
    except GatewayCallProtocolError as exc:
        raise GatewayCallProtocolError(
            "gateway_response_malformed",
            "generic gateway call returned a non-JSON-encodable response object",
        ) from exc


def _timeout_seconds(value: Any, deadline: float) -> float:
    remaining = max(0.001, deadline - time.monotonic())
    if value is None:
        return remaining
    if isinstance(value, bool):
        raise GatewayCallProtocolError(
            "gateway_timeout_invalid", "timeout_seconds must be a positive number"
        )
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise GatewayCallProtocolError(
            "gateway_timeout_invalid", "timeout_seconds must be a positive number"
        ) from exc
    if not math.isfinite(parsed) or parsed <= 0:
        raise GatewayCallProtocolError(
            "gateway_timeout_invalid", "timeout_seconds must be a positive number"
        )
    return max(0.001, min(parsed, remaining))


def _response_content_type(raw: Mapping[str, Any]) -> str:
    value = raw.get("content_type")
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(raw.get("data"), Mapping):
        return GATEWAY_CALL_DEFAULT_CONTENT_TYPE
    return "application/octet-stream"


def _decode_content(value: Any) -> tuple[str, bytes, str | None]:
    if value is None:
        return "", b"", None
    if isinstance(value, str):
        encoded = value.encode("utf-8")
        return value, encoded, "utf-8"
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8"), value, "utf-8"
        except UnicodeDecodeError:
            return base64.b64encode(value).decode("ascii"), value, "base64"
    raise GatewayCallProtocolError(
        "gateway_response_malformed",
        "generic gateway call non-JSON response must be bytes or text",
    )


__all__ = [
    "GATEWAY_CALL_CAPABILITY",
    "GATEWAY_CALL_DEFAULT_CONTENT_TYPE",
    "GATEWAY_CALL_PROFILE",
    "GenericGatewayCallDriver",
    "GatewayCallApplicationClient",
    "GatewayCallProtocolError",
    "PreparedGatewayCall",
    "validate_gateway_request_path",
]
