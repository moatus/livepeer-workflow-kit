"""Finite bounded JSON transport for Open Clearinghouse applications."""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

from .finite_workflow import FiniteWorkflowError

try:
    from roboflow_livepeer_blocks.loc_jobs import execute_paid_job
except ModuleNotFoundError:  # pragma: no cover - minimal package import path
    execute_paid_job = None  # type: ignore[assignment]


LOC_BROKER_INGRESS_PATH = "/v1/cap"


class UnconfiguredEndpointPaidJSONClient:
    """Fail-closed placeholder used when endpoint credentials are absent."""

    application = "endpoint/paid-json"

    async def execute(
        self,
        *,
        payload: Mapping[str, Any],
        timeout_seconds: float,
        max_total_units: int,
    ) -> Mapping[str, Any]:
        del payload, timeout_seconds, max_total_units
        raise FiniteWorkflowError(
            "provider_credentials_missing",
            "endpoint JSON execution requires an injected application client",
        )


class EndpointPaidJSONApplicationClient:
    """Profile-fixed, unit-bounded endpoint JSON request/response transport."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        capability: str,
        offering: str,
        http_client: Any,
        owns_client: bool = False,
    ) -> None:
        if not str(api_key or "").strip():
            raise FiniteWorkflowError(
                "provider_credentials_missing",
                "endpoint JSON execution requires an API key",
            )
        if execute_paid_job is None:
            raise FiniteWorkflowError(
                "provider_incompatible",
                "endpoint JSON execution requires the Open Clearinghouse client",
            )
        self.api_key = str(api_key)
        self.base_url = str(base_url).rstrip("/")
        self.capability = str(capability)
        self.offering = str(offering)
        self.application = self.offering
        self._client = http_client
        self._owns_client = bool(owns_client)

    async def execute(
        self,
        *,
        payload: Mapping[str, Any],
        timeout_seconds: float,
        max_total_units: int,
    ) -> Mapping[str, Any]:
        if type(max_total_units) is not int or max_total_units <= 0:
            raise FiniteWorkflowError(
                "provider_request_invalid",
                "endpoint JSON execution requires a positive work-unit bound",
            )

        def broker_call(broker_url: str, broker_headers: dict[str, str]) -> Any:
            return self._client.post(
                f"{broker_url.rstrip('/')}{LOC_BROKER_INGRESS_PATH}",
                headers=broker_headers,
                json=dict(payload),
                timeout=timeout_seconds,
            )

        paid = await asyncio.to_thread(
            execute_paid_job,
            http_client=self._client,
            base_url=self.base_url,
            api_key=self.api_key,
            capability=self.capability,
            offering=self.offering,
            estimated_units=max_total_units,
            max_total_units=max_total_units,
            broker_call=broker_call,
            timeout_seconds=timeout_seconds,
        )
        if not isinstance(paid.body, Mapping):
            raise FiniteWorkflowError(
                "provider_malformed_result",
                "endpoint JSON application returned a non-object response",
            )
        return {
            "data": dict(paid.body),
            "content_type": "application/json",
            "actual_units": paid.actual_units,
            "job_ids": [str(paid.job_id)] if paid.job_id else [],
            "work_ids": [str(paid.work_id)] if paid.work_id else [],
        }

    async def aclose(self) -> None:
        if self._owns_client:
            closer = getattr(self._client, "close", None)
            if callable(closer):
                closer()


__all__ = [
    "EndpointPaidJSONApplicationClient",
    "LOC_BROKER_INGRESS_PATH",
    "UnconfiguredEndpointPaidJSONClient",
]
