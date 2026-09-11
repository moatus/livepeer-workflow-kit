"""Shared paid-job transport for Livepeer Open Clearinghouse endpoints."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional
from urllib.parse import urljoin


SDK_IDENTITY = "roboflow-livepeer-blocks-poc/0.1.0"
WORK_UNITS_HEADERS = ("Livepeer-Work-Units", "X-Livepeer-Work-Units")


@dataclass(frozen=True)
class PaidJobResult:
    body: Any
    actual_units: int
    job_id: Optional[str]
    work_id: Optional[str]
    raw_responses: Dict[str, Any]


def json_or_text(response: Any) -> Any:
    try:
        return response.json()
    except Exception:
        content = getattr(response, "content", None)
        if isinstance(content, bytes):
            return content
        return response.text


def response_snapshot(response: Any) -> Dict[str, Any]:
    headers = {
        str(key): value
        for key, value in dict(response.headers).items()
        if str(key).lower()
        not in {
            "authorization",
            "livepeer-payment",
            "livepeer-settlement",
            "proxy-authenticate",
            "set-cookie",
            "www-authenticate",
            "x-api-key",
        }
    }
    body = json_or_text(response)
    if isinstance(body, bytes):
        body = {
            "binary_bytes": len(body),
            "binary_sha256": hashlib.sha256(body).hexdigest(),
        }
    return {
        "status_code": response.status_code,
        "headers": headers,
        "body": body,
    }


def response_snapshot_sha256(snapshot: Dict[str, Any]) -> str:
    """Hash a redacted response snapshot without persisting its raw fields."""

    encoded = json.dumps(
        snapshot,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _public_open_job_snapshot(response: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    public_body = {
        key: value
        for key, value in body.items()
        if key not in {"payment_envelope", "broker_headers", "authorization"}
    }
    snapshot = response_snapshot(response)
    snapshot["body"] = public_body
    return snapshot


def append_path(base_url: str, path_or_url: str) -> str:
    if path_or_url.startswith("http://") or path_or_url.startswith("https://"):
        return path_or_url
    return urljoin(f"{base_url.rstrip('/')}/", path_or_url.lstrip("/"))


def _raise_for_status(response: Any) -> None:
    callback = getattr(response, "raise_for_status", None)
    if callable(callback):
        callback()
        return
    if int(response.status_code) >= 400:
        raise RuntimeError(
            f"HTTP request failed with status {response.status_code}: "
            f"{json_or_text(response)}"
        )


def _get_header(headers: Any, names: tuple[str, ...]) -> Optional[str]:
    for name in names:
        value = headers.get(name)
        if value is not None:
            return value
        value = headers.get(name.lower())
        if value is not None:
            return value
    return None


def extract_actual_units(response: Any) -> int:
    actual_units = _get_header(response.headers, WORK_UNITS_HEADERS)
    if not actual_units:
        trailing_headers = getattr(response, "trailing_headers", None)
        if trailing_headers is not None:
            actual_units = _get_header(trailing_headers, WORK_UNITS_HEADERS)
    if actual_units is None:
        raise RuntimeError("Broker response missing Livepeer-Work-Units header")
    try:
        parsed = int(actual_units)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            f"Invalid work units header value: {actual_units!r}"
        ) from exc
    if parsed < 0:
        raise RuntimeError(f"Invalid work units header value: {actual_units!r}")
    return parsed


def execute_paid_job(
    *,
    http_client: Any,
    base_url: str,
    api_key: str,
    capability: str,
    offering: str,
    estimated_units: int,
    max_total_units: int,
    broker_call: Callable[[str, Dict[str, str]], Any],
    on_open: Optional[Callable[[Dict[str, Any]], None]] = None,
    timeout_seconds: float | None = None,
) -> PaidJobResult:
    """Open, execute, and settle one bounded handoff job.

    ``broker_call`` owns only the capability-specific request body. Settlement
    remains centralized and happens before any broker error or malformed usage
    header is surfaced.
    """

    if estimated_units <= 0:
        raise ValueError("estimated_units must be greater than zero")
    if max_total_units <= 0:
        raise ValueError("max_total_units must be greater than zero")
    if estimated_units > max_total_units:
        raise ValueError("estimated_units cannot exceed max_total_units")

    clearinghouse_headers = {
        "X-API-Key": api_key,
        "Livepeer-Open-Clearinghouse-SDK": SDK_IDENTITY,
    }
    open_response = http_client.post(
        f"{base_url.rstrip('/')}/v1/jobs",
        headers=clearinghouse_headers,
        json={
            "capability": capability,
            "offering": offering,
            "estimated_units": estimated_units,
            "max_total_units": max_total_units,
        },
        **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
    )
    _raise_for_status(open_response)
    open_body = open_response.json()
    if not isinstance(open_body, dict):
        raise RuntimeError("Open Clearinghouse job response must be a JSON object")
    broker_url = str(open_body.get("broker_url") or "").rstrip("/")
    settle_endpoint = str(open_body.get("settle_endpoint") or "")
    if not broker_url or not settle_endpoint or "payment_envelope" not in open_body:
        raise RuntimeError(
            "Open Clearinghouse job response is missing broker_url, "
            "payment_envelope, or settle_endpoint"
        )

    payment_envelope = open_body["payment_envelope"]
    payment_header = (
        json.dumps(payment_envelope)
        if isinstance(payment_envelope, (dict, list))
        else str(payment_envelope)
    )
    request_id = str(uuid.uuid4())
    open_metadata = {
        "job_id": open_body.get("job_id") or open_body.get("id"),
        "work_id": open_body.get("work_id"),
        "capability": capability,
        "offering": offering,
        "estimated_units": estimated_units,
        "max_total_units": max_total_units,
        "settle_endpoint": settle_endpoint,
        "request_id": request_id,
    }
    broker_headers = {
        "Livepeer-Capability": capability,
        "Livepeer-Offering": offering,
        "Livepeer-Payment": payment_header,
        "Livepeer-Mode": str(open_body.get("mode", "")),
        "Livepeer-Spec-Version": "0.1",
        "Livepeer-Request-Id": request_id,
    }
    try:
        if on_open is not None:
            on_open(dict(open_metadata))
        broker_response = broker_call(broker_url, broker_headers)
    except BaseException:
        try:
            settle_response = http_client.post(
                append_path(base_url, settle_endpoint),
                headers=clearinghouse_headers,
                json={"actual_units": 0},
                **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
            )
            _raise_for_status(settle_response)
        except BaseException:
            # Preserve the callback/broker exception. A settlement failure is
            # secondary and must not obscure the operation that left the job
            # without a usable broker response.
            pass
        raise
    broker_body = json_or_text(broker_response)

    settle_actual_units = 0
    settle_error: Optional[Exception] = None
    try:
        settle_actual_units = extract_actual_units(broker_response)
    except RuntimeError as error:
        settle_error = error
        if broker_response.status_code >= 400:
            settle_error = None

    settle_response = http_client.post(
        append_path(base_url, settle_endpoint),
        headers=clearinghouse_headers,
        json={"actual_units": settle_actual_units},
        **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
    )
    _raise_for_status(settle_response)
    if broker_response.status_code >= 400:
        raise RuntimeError(
            f"Broker request failed with status {broker_response.status_code}: "
            f"{broker_body}"
        )
    if settle_error is not None:
        raise settle_error
    if settle_actual_units > max_total_units:
        raise RuntimeError("capability provider exceeded max_total_units")

    return PaidJobResult(
        body=broker_body,
        actual_units=settle_actual_units,
        job_id=open_body.get("job_id") or open_body.get("id"),
        work_id=open_body.get("work_id"),
        raw_responses={
            "open_job": _public_open_job_snapshot(open_response, open_body),
            "broker": response_snapshot(broker_response),
            "settle": response_snapshot(settle_response),
            "request_id": request_id,
        },
    )


__all__ = [
    "PaidJobResult",
    "execute_paid_job",
    "extract_actual_units",
    "json_or_text",
    "response_snapshot",
    "response_snapshot_sha256",
]
