"""Strict client for the public Livepeer Foundation Discovery API.

The Foundation service is a catalog and resolution surface, not an execution
provider. This module validates its reviewed search contract and converts the
result into the kit's existing provider-neutral capability registry.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .registry import CapabilityManifestEntry, CapabilityRegistry

FOUNDATION_DISCOVERY_URL_ENV = "LIVEPEER_FOUNDATION_DISCOVERY_URL"
FOUNDATION_DISCOVERY_TIMEOUT_ENV = (
    "LIVEPEER_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS"
)
FOUNDATION_ORCHESTRATOR_TLS_VERIFY_ENV = (
    "LIVEPEER_ORCHESTRATOR_DISCOVERY_TLS_VERIFY"
)
FOUNDATION_SEARCH_SCHEMA_VERSION = "livepeer.discovery.search.v1"
FOUNDATION_RESOLVE_SCHEMA_VERSION = "livepeer.discovery.resolve.v1"
DEFAULT_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS = 5.0
DEFAULT_ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS = 1.5
DEFAULT_ORCHESTRATOR_DISCOVERY_TLS_VERIFY = False
MAX_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS = 30.0
OPEN_CLEARINGHOUSE_API_KEY_ENV = "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY"
OPEN_CLEARINGHOUSE_URL_ENV = "LIVEPEER_OPEN_CLEARINGHOUSE_URL"

_DISCOVERY_SERVICE_TYPES = {
    "legacy",
    "registry",
    "live-runner",
    "live-video-to-video",
}

_AVAILABILITY_STATES = {
    "provider_confirmed",
    "recently_observed",
    "advertised",
    "observed",
    "not_observed",
    "stale",
    "unknown",
}
_ACCESS_PATHS = {"endpoint", "gateway_sdk"}
_RESOURCE_KINDS = {
    "markdown",
    "openapi",
    "asyncapi",
    "agent_skill",
    "mcp_resource",
}
_PRICING_STATES = {
    "authoritative",
    "resolved_at_request_time",
    "observed",
    "not_observed",
    "stale",
    "unknown",
}
_ENV_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")
MAX_ORCHESTRATOR_DISCOVERY_DOCUMENTS = 5


@dataclass(frozen=True)
class FoundationDiscoveryFeeds:
    """Deployed materialized discovery feeds plus optional orch documents."""

    capabilities: Mapping[str, Any]
    raw: Tuple[Mapping[str, Any], ...]
    orchestrator_documents: Tuple[Mapping[str, Any], ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)


class FoundationDiscoveryError(RuntimeError):
    """Base class for safe, agent-actionable discovery failures."""

    reason = "foundation_discovery_error"


class FoundationDiscoveryUnavailable(FoundationDiscoveryError):
    """The configured public service could not be reached successfully."""

    reason = "foundation_unavailable"


class FoundationDiscoveryInvalidResponse(FoundationDiscoveryError):
    """The service returned data outside its versioned public contract."""

    reason = "foundation_invalid_response"


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _require_timestamp(value: str, *, field_name: str) -> str:
    text = str(value).strip()
    if not text:
        raise ValueError(f"{field_name} must not be empty")
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be an ISO-8601 timestamp") from exc
    return text


class FoundationProvenance(_StrictModel):
    source: str = Field(min_length=1)
    reviewed_at: str = Field(alias="reviewedAt")
    review_status: str = Field(alias="reviewStatus", min_length=1)

    @field_validator("reviewed_at")
    @classmethod
    def validate_reviewed_at(cls, value: str) -> str:
        return _require_timestamp(value, field_name="reviewedAt")


class FoundationAvailability(_StrictModel):
    status: str = Field(min_length=1)
    observed_at: Optional[str] = Field(default=None, alias="observedAt")
    source: str = Field(min_length=1)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if value not in _AVAILABILITY_STATES:
            raise ValueError(f"unsupported availability status {value!r}")
        return value

    @field_validator("observed_at")
    @classmethod
    def validate_observed_at(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_timestamp(value, field_name="observedAt")


class FoundationGuide(_StrictModel):
    url: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_type: str = Field(alias="contentType", min_length=1)


class FoundationResource(_StrictModel):
    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    url: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_type: str = Field(alias="contentType", min_length=1)

    @field_validator("kind")
    @classmethod
    def validate_kind(cls, value: str) -> str:
        if value not in _RESOURCE_KINDS:
            raise ValueError(f"unsupported resource kind {value!r}")
        return value


class FoundationOperation(_StrictModel):
    method: str = Field(min_length=1)
    path: str = Field(min_length=1)
    content_type: str = Field(alias="contentType", min_length=1)


class FoundationWorkUnit(_StrictModel):
    name: str = Field(min_length=1)
    description: str = ""
    usage_field: str = Field(default="", alias="usageField")


class FoundationAPIProfile(_StrictModel):
    api_profile_id: str = Field(alias="apiProfileId", min_length=1)
    name: str = Field(min_length=1)
    description: str
    tasks: List[str]
    features: List[str]
    transport: str = Field(min_length=1)
    session_type: str = Field(alias="sessionType", min_length=1)
    operation: FoundationOperation
    authentication: str = Field(min_length=1)
    error_behavior: str = Field(alias="errorBehavior", min_length=1)
    usage: FoundationWorkUnit
    guide: FoundationGuide
    resources: List[FoundationResource] = Field(min_length=4)
    provenance: FoundationProvenance


class FoundationAccessAvailability(_StrictModel):
    status: str = Field(min_length=1)
    observed_at: Optional[str] = Field(default=None, alias="observedAt")
    source: str = Field(min_length=1)
    stale: bool
    route_count: int = Field(alias="routeCount", ge=0)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if value not in _AVAILABILITY_STATES:
            raise ValueError(f"unsupported availability status {value!r}")
        return value

    @field_validator("observed_at")
    @classmethod
    def validate_observed_at(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_timestamp(value, field_name="observedAt")


class FoundationAccessPricing(_StrictModel):
    status: str = Field(min_length=1)
    work_unit: str = Field(default="", alias="workUnit")
    price_per_unit_wei: str = Field(default="", alias="pricePerUnitWei")
    observed_at: Optional[str] = Field(default=None, alias="observedAt")
    source: str = Field(min_length=1)

    @field_validator("status")
    @classmethod
    def validate_status(cls, value: str) -> str:
        if value not in _PRICING_STATES:
            raise ValueError(f"unsupported pricing status {value!r}")
        return value

    @field_validator("price_per_unit_wei")
    @classmethod
    def validate_price_per_unit_wei(cls, value: str) -> str:
        if value and not value.isdecimal():
            raise ValueError("pricePerUnitWei must contain only decimal digits")
        return value

    @field_validator("observed_at")
    @classmethod
    def validate_observed_at(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _require_timestamp(value, field_name="observedAt")


class FoundationAccessPath(_StrictModel):
    type: str = Field(min_length=1)
    authentication: str = Field(min_length=1)
    payment_handling: str = Field(alias="paymentHandling", min_length=1)
    configuration: Dict[str, str]
    availability: FoundationAccessAvailability
    pricing: List[FoundationAccessPricing]

    @field_validator("type")
    @classmethod
    def validate_type(cls, value: str) -> str:
        if value not in _ACCESS_PATHS:
            raise ValueError(f"unsupported access path {value!r}")
        return value


class FoundationNetworkBinding(_StrictModel):
    api_profile_id: str = Field(alias="apiProfileId", min_length=1)
    capability_id: str = Field(alias="capabilityId", min_length=1)
    offering_id: str = Field(alias="offeringId", min_length=1)
    interaction_mode: str = Field(alias="interactionMode", min_length=1)
    work_unit: FoundationWorkUnit = Field(alias="workUnit")
    price_per_unit_wei: str = Field(default="", alias="pricePerUnitWei")
    pricing_status: str = Field(alias="pricingStatus", min_length=1)
    constraints: Dict[str, Any]
    extra: Dict[str, Any]


class FoundationOffering(_StrictModel):
    offering_id: str = Field(alias="offeringId", min_length=1)
    name: str = Field(min_length=1)
    model: str
    tasks: List[str]
    features: List[str]
    api_profile_ids: List[str] = Field(alias="apiProfileIds")
    network_bindings: List[FoundationNetworkBinding] = Field(
        alias="networkBindings"
    )
    access_paths: List[FoundationAccessPath] = Field(alias="accessPaths")
    availability: FoundationAvailability
    provenance: FoundationProvenance


class FoundationSearchResult(_StrictModel):
    name: str = Field(min_length=1)
    tasks: List[str]
    features: List[str]
    interface: FoundationAPIProfile
    offering: FoundationOffering
    network_binding: FoundationNetworkBinding = Field(alias="networkBinding")


class FoundationCatalogMeta(_StrictModel):
    version: str = Field(min_length=1)
    updated_at: str = Field(alias="updatedAt")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("updated_at")
    @classmethod
    def validate_updated_at(cls, value: str) -> str:
        return _require_timestamp(value, field_name="catalog.updatedAt")


class FoundationSearchResponse(_StrictModel):
    schema_version: str = Field(alias="schemaVersion")
    catalog: FoundationCatalogMeta
    results: List[FoundationSearchResult]

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: str) -> str:
        if value != FOUNDATION_SEARCH_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported Foundation search schema version {value!r}"
            )
        return value


class FoundationResolveResponse(_StrictModel):
    """Validated provider configuration returned by ``POST /v1/resolve``."""

    schema_version: str = Field(alias="schemaVersion")
    catalog: FoundationCatalogMeta
    api_profile: FoundationAPIProfile = Field(alias="interface")
    offering: FoundationOffering
    network_binding: FoundationNetworkBinding = Field(alias="networkBinding")
    access: FoundationAccessPath
    constraints: Dict[str, Any] = Field(default_factory=dict)
    routing: str = Field(min_length=1)
    availability_note: str = Field(alias="availabilityNote", min_length=1)

    @field_validator("schema_version")
    @classmethod
    def validate_schema_version(cls, value: str) -> str:
        if value != FOUNDATION_RESOLVE_SCHEMA_VERSION:
            raise ValueError(
                f"unsupported Foundation resolve schema version {value!r}"
            )
        return value

    def execution_configuration(self) -> Dict[str, str]:
        """Return only non-secret configuration names understood by the kit.

        Discovery never supplies credential values. Legacy Foundation variable
        names are intentionally normalized to the canonical provider contract
        instead of making discovery appear configured when execution is not.
        """

        return _execution_configuration(self.access)


def _normalize_base_url(value: str) -> str:
    parsed = urlsplit(str(value).strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(
            "Foundation discovery URL must be an absolute http(s) URL"
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(
            "Foundation discovery URL must not contain credentials, query, or fragment"
        )
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _normalize_timeout(value: Any) -> float:
    try:
        timeout = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("Foundation discovery timeout must be numeric") from exc
    if timeout <= 0 or timeout > MAX_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS:
        raise ValueError(
            "Foundation discovery timeout must be greater than zero and at most "
            f"{MAX_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS:g} seconds"
        )
    return timeout


def _env_bool(value: Any, *, default: bool) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return default
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"{FOUNDATION_ORCHESTRATOR_TLS_VERIFY_ENV} must be true or false"
    )


class FoundationDiscoveryClient:
    """Bounded client for public catalog search and provider resolution."""

    def __init__(
        self,
        *,
        base_url: str,
        timeout_seconds: float = DEFAULT_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS,
        orchestrator_tls_verify: bool = DEFAULT_ORCHESTRATOR_DISCOVERY_TLS_VERIFY,
        client: Optional[Any] = None,
    ) -> None:
        self.base_url = _normalize_base_url(base_url)
        self.timeout_seconds = _normalize_timeout(timeout_seconds)
        self.orchestrator_tls_verify = bool(orchestrator_tls_verify)
        self._client = client

    @classmethod
    def from_config(
        cls,
        *,
        base_url: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        environ: Optional[Mapping[str, str]] = None,
        client: Optional[Any] = None,
    ) -> Optional["FoundationDiscoveryClient"]:
        env = os.environ if environ is None else environ
        configured_url = str(
            base_url
            if base_url is not None
            else env.get(FOUNDATION_DISCOVERY_URL_ENV, "")
        ).strip()
        if not configured_url:
            return None
        configured_timeout: Any = timeout_seconds
        if configured_timeout is None:
            configured_timeout = env.get(
                FOUNDATION_DISCOVERY_TIMEOUT_ENV,
                DEFAULT_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS,
            )
        return cls(
            base_url=configured_url,
            timeout_seconds=_normalize_timeout(configured_timeout),
            orchestrator_tls_verify=_env_bool(
                env.get(FOUNDATION_ORCHESTRATOR_TLS_VERIFY_ENV),
                default=DEFAULT_ORCHESTRATOR_DISCOVERY_TLS_VERIFY,
            ),
            client=client,
        )

    def discovery_feeds(
        self,
        *,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
        service_type: Optional[str] = None,
    ) -> FoundationDiscoveryFeeds:
        """Fetch the deployed materialized discovery feed pair.

        This is intentionally separate from the reviewed ``/v1/search`` API:
        Phase 2 catalog discovery needs the live raw dataset even when no
        reviewed interface profile has been published for an app.
        """

        capabilities_payload = self.discovery_capabilities(
            service_type=service_type
        )
        del offering
        raw_filters = tuple(
            value for value in (str(capability or "").strip(),) if value
        )
        raw_payload = self.discovery_raw(
            capabilities=raw_filters,
            service_type=service_type,
        )
        documents, orch_metadata = self.orchestrator_discovery_documents(
            raw_payload
        )
        return FoundationDiscoveryFeeds(
            capabilities=capabilities_payload,
            raw=raw_payload,
            orchestrator_documents=documents,
            metadata={
                "feed_paths": [
                    "/v1/discovery/capabilities",
                    "/v1/discovery/raw",
                ],
                "orchestrator_discovery": orch_metadata,
            },
        )

    def discovery_capabilities(
        self,
        *,
        service_type: Optional[str] = None,
    ) -> Mapping[str, Any]:
        params = _service_type_params(service_type)
        raw = self._get_json(
            f"{self.base_url}/v1/discovery/capabilities",
            params=params,
            failure_subject="Foundation discovery capabilities",
        )
        return _validate_discovery_capabilities_payload(raw)

    def discovery_raw(
        self,
        *,
        capabilities: Sequence[str] = (),
        service_type: Optional[str] = None,
    ) -> Tuple[Mapping[str, Any], ...]:
        params = [("caps", str(capability)) for capability in capabilities if str(capability)]
        params.extend(_service_type_params(service_type))
        raw = self._get_json(
            f"{self.base_url}/v1/discovery/raw",
            params=params,
            failure_subject="Foundation discovery raw",
        )
        return _validate_discovery_raw_payload(raw)

    def orchestrator_discovery_documents(
        self,
        raw_payload: Sequence[Mapping[str, Any]],
    ) -> tuple[Tuple[Mapping[str, Any], ...], Mapping[str, Any]]:
        addresses = _raw_orchestrator_addresses(raw_payload)
        documents: list[Mapping[str, Any]] = []
        errors = 0
        for address in addresses[:MAX_ORCHESTRATOR_DISCOVERY_DOCUMENTS]:
            url = _orchestrator_discovery_url(address)
            if not url:
                continue
            try:
                raw = self._get_json(
                    url,
                    params=(),
                    failure_subject="orchestrator discovery",
                    timeout_seconds=min(
                        self.timeout_seconds,
                        DEFAULT_ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS,
                    ),
                    verify_tls=self.orchestrator_tls_verify,
                )
                documents.extend(_validate_orchestrator_discovery_document(raw))
            except FoundationDiscoveryError:
                errors += 1
        metadata = {
            "attempted": min(
                len(addresses),
                MAX_ORCHESTRATOR_DISCOVERY_DOCUMENTS,
            ),
            "documents": len(documents),
            "errors": errors,
            "truncated": len(addresses) > MAX_ORCHESTRATOR_DISCOVERY_DOCUMENTS,
            "timeout_seconds": min(
                self.timeout_seconds,
                DEFAULT_ORCHESTRATOR_DISCOVERY_TIMEOUT_SECONDS,
            ),
            "tls_verify": self.orchestrator_tls_verify,
        }
        return tuple(documents), metadata

    def _get_json(
        self,
        url: str,
        *,
        params: Sequence[tuple[str, str]],
        failure_subject: str,
        timeout_seconds: Optional[float] = None,
        verify_tls: bool = True,
    ) -> Any:
        owns_client = self._client is None
        client = self._client or httpx.Client(verify=verify_tls)
        request_timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        try:
            try:
                response = client.get(
                    url,
                    params=list(params),
                    headers={"Accept": "application/json"},
                    timeout=request_timeout,
                )
            except Exception as exc:
                raise FoundationDiscoveryUnavailable(
                    f"{failure_subject} request failed ({type(exc).__name__})"
                ) from exc
            status_code = int(getattr(response, "status_code", 0))
            if status_code < 200 or status_code >= 300:
                raise FoundationDiscoveryUnavailable(
                    f"{failure_subject} returned HTTP {status_code}"
                )
            try:
                return response.json()
            except Exception as exc:
                raise FoundationDiscoveryInvalidResponse(
                    f"{failure_subject} returned non-JSON data"
                ) from exc
        finally:
            if owns_client:
                client.close()

    def search(
        self,
        *,
        task: Optional[str] = None,
        features: Sequence[str] = (),
        transport: Optional[str] = None,
        access_path: Optional[str] = None,
        capability: Optional[str] = None,
        offering: Optional[str] = None,
    ) -> FoundationSearchResponse:
        params: list[tuple[str, str]] = []
        for name, value in (
            ("task", task),
            ("transport", transport),
            ("access_path", access_path),
            ("capability", capability),
            ("offering", offering),
        ):
            if value:
                params.append((name, str(value)))
        params.extend(
            ("feature", str(feature))
            for feature in features
            if str(feature).strip()
        )

        owns_client = self._client is None
        client = self._client or httpx.Client()
        try:
            try:
                response = client.get(
                    f"{self.base_url}/v1/search",
                    params=params,
                    headers={"Accept": "application/json"},
                    timeout=self.timeout_seconds,
                )
            except Exception as exc:
                raise FoundationDiscoveryUnavailable(
                    f"Foundation discovery request failed ({type(exc).__name__})"
                ) from exc
            status_code = int(getattr(response, "status_code", 0))
            if status_code < 200 or status_code >= 300:
                raise FoundationDiscoveryUnavailable(
                    f"Foundation discovery returned HTTP {status_code}"
                )
            try:
                raw = response.json()
            except Exception as exc:
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation discovery returned non-JSON data"
                ) from exc
            try:
                return FoundationSearchResponse.model_validate(raw)
            except ValidationError as exc:
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation discovery response failed schema validation"
                ) from exc
        finally:
            if owns_client:
                client.close()

    def resolve(
        self,
        *,
        api_profile_id: str,
        offering_id: str,
        access_path: str,
        constraints: Optional[Mapping[str, Any]] = None,
    ) -> FoundationResolveResponse:
        """Resolve one reviewed selection without accepting secret material."""

        profile = str(api_profile_id or "").strip()
        offering = str(offering_id or "").strip()
        access = str(access_path or "").strip()
        if not profile or not offering or access not in _ACCESS_PATHS:
            raise ValueError(
                "api_profile_id, offering_id, and a supported access_path are required"
            )
        request_body = {
            "apiProfileId": profile,
            "offeringId": offering,
            "accessPath": access,
            "constraints": dict(constraints or {}),
        }
        owns_client = self._client is None
        client = self._client or httpx.Client()
        try:
            try:
                response = client.post(
                    f"{self.base_url}/v1/resolve",
                    json=request_body,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/json",
                    },
                    timeout=self.timeout_seconds,
                )
            except Exception as exc:
                raise FoundationDiscoveryUnavailable(
                    f"Foundation resolution request failed ({type(exc).__name__})"
                ) from exc
            status_code = int(getattr(response, "status_code", 0))
            if status_code < 200 or status_code >= 300:
                raise FoundationDiscoveryUnavailable(
                    f"Foundation resolution returned HTTP {status_code}"
                )
            try:
                raw = response.json()
            except Exception as exc:
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation resolution returned non-JSON data"
                ) from exc
            try:
                resolved = FoundationResolveResponse.model_validate(raw)
            except ValidationError as exc:
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation resolution response failed schema validation"
                ) from exc
            if (
                resolved.api_profile.api_profile_id != profile
                or resolved.offering.offering_id != offering
                or resolved.access.type != access
                or resolved.network_binding.api_profile_id != profile
                or resolved.network_binding.offering_id != offering
            ):
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation resolution response does not match the requested selection"
                )
            if resolved.routing != "delegated_to_provider":
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation resolution attempted to replace provider routing"
                )
            # Force validation of the non-secret execution mapping before the
            # response can reach a provider integration.
            resolved.execution_configuration()
            return resolved
        finally:
            if owns_client:
                client.close()


def _unique(values: Iterable[str]) -> Tuple[str, ...]:
    seen: set[str] = set()
    output: list[str] = []
    for raw in values:
        value = str(raw).strip()
        if value and value not in seen:
            seen.add(value)
            output.append(value)
    return tuple(output)


def _service_type_params(service_type: Optional[str]) -> list[tuple[str, str]]:
    service = str(service_type or "").strip()
    if not service:
        return []
    if service not in {"legacy", "registry"}:
        raise FoundationDiscoveryInvalidResponse(
            "Foundation discovery service_type must be legacy or registry"
        )
    return [("serviceType", service)]


def _validate_discovery_capabilities_payload(raw: Any) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise FoundationDiscoveryInvalidResponse(
            "Foundation discovery capabilities response must be an object"
        )
    capabilities = raw.get("capabilities")
    entries = raw.get("entries", [])
    if not isinstance(capabilities, list) or not all(
        isinstance(item, str) and item.strip() for item in capabilities
    ):
        raise FoundationDiscoveryInvalidResponse(
            "Foundation discovery capabilities response has invalid capabilities"
        )
    if not isinstance(entries, list):
        raise FoundationDiscoveryInvalidResponse(
            "Foundation discovery capabilities response has invalid entries"
        )
    public_entries: list[Mapping[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise FoundationDiscoveryInvalidResponse(
                "Foundation discovery capability entry must be an object"
            )
        capability = str(entry.get("capability") or "").strip()
        service_type = str(entry.get("serviceType") or "").strip()
        offering_ids = entry.get("offeringIds", [])
        if not capability:
            raise FoundationDiscoveryInvalidResponse(
                "Foundation discovery capability entry requires capability"
            )
        if service_type and service_type not in _DISCOVERY_SERVICE_TYPES:
            raise FoundationDiscoveryInvalidResponse(
                "Foundation discovery capability entry has invalid serviceType"
            )
        if not isinstance(offering_ids, list) or not all(
            isinstance(item, str) and item.strip() for item in offering_ids
        ):
            raise FoundationDiscoveryInvalidResponse(
                "Foundation discovery capability entry has invalid offeringIds"
            )
        public_entries.append(
            {
                "serviceType": service_type,
                "capability": capability,
                "offeringIds": list(_unique(offering_ids)),
            }
        )
    return {
        "capabilities": list(_unique(capabilities)),
        "entries": public_entries,
    }


def _validate_discovery_raw_payload(raw: Any) -> Tuple[Mapping[str, Any], ...]:
    if not isinstance(raw, list):
        raise FoundationDiscoveryInvalidResponse(
            "Foundation discovery raw response must be an array"
        )
    rows: list[Mapping[str, Any]] = []
    for row in raw:
        if not isinstance(row, Mapping):
            raise FoundationDiscoveryInvalidResponse(
                "Foundation discovery raw row must be an object"
            )
        address = str(row.get("address") or "").strip()
        capabilities = row.get("capabilities")
        if not address or not isinstance(capabilities, list) or not all(
            isinstance(item, str) and item.strip() for item in capabilities
        ):
            raise FoundationDiscoveryInvalidResponse(
                "Foundation discovery raw row requires address and capabilities"
            )
        rows.append(
            {
                "address": address,
                "score": row.get("score"),
                "capabilities": list(_unique(capabilities)),
            }
        )
    return tuple(rows)


def _validate_orchestrator_discovery_document(
    raw: Any,
) -> Tuple[Mapping[str, Any], ...]:
    if isinstance(raw, Mapping):
        items = raw.get("items") or raw.get("data") or raw.get("entries")
        if isinstance(raw.get("runners"), list):
            items = [raw]
    elif isinstance(raw, list):
        items = raw
    else:
        raise FoundationDiscoveryInvalidResponse(
            "orchestrator discovery response must be an object or array"
        )
    if not isinstance(items, list):
        raise FoundationDiscoveryInvalidResponse(
            "orchestrator discovery response has invalid entries"
        )
    documents: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        runners = item.get("runners")
        if not isinstance(runners, list):
            continue
        public_runners = []
        for runner in runners:
            if not isinstance(runner, Mapping):
                continue
            app = str(runner.get("app") or "").strip()
            url = str(runner.get("url") or "").strip()
            if not app or not url:
                continue
            price_info = runner.get("price_info")
            public_runners.append(
                {
                    "url": url,
                    "app": app,
                    "runner_id": str(runner.get("runner_id") or "").strip(),
                    "mode": str(runner.get("mode") or "").strip(),
                    "capacity": runner.get("capacity"),
                    "price_info": (
                        dict(price_info)
                        if isinstance(price_info, Mapping)
                        else {}
                    ),
                }
            )
        if public_runners:
            documents.append(
                {
                    "address": str(item.get("address") or "").strip(),
                    "runners": public_runners,
                }
            )
    return tuple(documents)


def _raw_orchestrator_addresses(
    raw_payload: Sequence[Mapping[str, Any]],
) -> Tuple[str, ...]:
    scores: dict[str, float] = {}
    for row in raw_payload:
        if not isinstance(row, Mapping):
            continue
        address = str(row.get("address") or "").strip()
        if not address:
            continue
        try:
            score = float(row.get("score"))
        except (TypeError, ValueError):
            score = float("-inf")
        if score != score:
            score = float("-inf")
        if address not in scores or score > scores[address]:
            scores[address] = score
    return tuple(
        address
        for address, _score in sorted(
            scores.items(),
            key=lambda item: (-item[1], item[0]),
        )
    )


def _orchestrator_discovery_url(address: str) -> str:
    parsed = urlsplit(str(address).strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    path = parsed.path.rstrip("/")
    path = f"{path}/discovery" if path else "/discovery"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _environment_name(value: Any, *, field_name: str) -> str:
    name = str(value or "").strip()
    if not _ENV_NAME_PATTERN.fullmatch(name):
        raise FoundationDiscoveryInvalidResponse(
            f"Foundation {field_name} must name an environment variable"
        )
    return name


def _execution_configuration(path: FoundationAccessPath) -> Dict[str, str]:
    """Normalize public access metadata to the kit's provider contract."""

    raw = path.configuration
    if path.type == "endpoint":
        base_url = str(raw.get("baseUrl") or "").strip()
        if base_url:
            try:
                base_url = _normalize_base_url(base_url)
            except ValueError as exc:
                raise FoundationDiscoveryInvalidResponse(
                    "Foundation endpoint baseUrl is unsafe"
                ) from exc
        # Validate a declared variable even though the kit intentionally uses
        # its canonical name. This rejects a credential value disguised as an
        # environment-variable reference.
        if raw.get("credentialEnv"):
            _environment_name(
                raw["credentialEnv"],
                field_name="endpoint credentialEnv",
            )
        return {
            "base_url": base_url,
            "base_url_env": OPEN_CLEARINGHOUSE_URL_ENV,
            "credential_env": OPEN_CLEARINGHOUSE_API_KEY_ENV,
        }
    if path.type == "gateway_sdk":
        for key in (
            "tokenEnv",
            "signerUrlEnv",
            "signerHeadersEnv",
            "discoveryUrlEnv",
            "discoveryHeadersEnv",
            "orchestratorsEnv",
        ):
            if raw.get(key):
                _environment_name(raw[key], field_name=f"gateway_sdk {key}")
        return {
            "token_env": "LIVEPEER_GATEWAY_TOKEN",
            "signer_url_env": "LIVEPEER_GATEWAY_SIGNER_URL",
            "signer_headers_env": "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
            "discovery_url_env": "LIVEPEER_GATEWAY_DISCOVERY_URL",
            "discovery_headers_env": "LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON",
            "orchestrators_env": "LIVEPEER_GATEWAY_ORCHESTRATORS",
        }
    raise FoundationDiscoveryInvalidResponse(
        f"unsupported Foundation access path {path.type!r}"
    )


def _normalized_access_path(path: FoundationAccessPath) -> Dict[str, Any]:
    execution = _execution_configuration(path)
    if path.type == "endpoint":
        configuration: Dict[str, Any] = {
            "base_url": execution["base_url"],
            "base_url_env": execution["base_url_env"],
            "required_envs": [execution["credential_env"]],
        }
    else:
        configuration = {
            "preferred_envs": [execution["token_env"]],
            "decomposed_required_envs": [
                execution["signer_url_env"], execution["signer_headers_env"]
            ],
            "optional_envs": [
                execution["discovery_url_env"],
                execution["discovery_headers_env"],
                execution["orchestrators_env"],
            ],
        }
    return {
        "type": path.type,
        "authentication": path.authentication,
        "paymentHandling": path.payment_handling,
        "configuration": configuration,
    }


def registry_from_foundation(
    response: FoundationSearchResponse,
    *,
    base_url: str,
    environ: Optional[Mapping[str, str]] = None,
) -> CapabilityRegistry:
    """Normalize a validated response without changing its provider paths."""

    env = os.environ if environ is None else environ
    entries: list[CapabilityManifestEntry] = []
    for result in response.results:
        profile = result.interface
        offering = result.offering
        binding = result.network_binding
        if profile.api_profile_id != binding.api_profile_id:
            raise FoundationDiscoveryInvalidResponse(
                "Foundation result has mismatched API profile binding"
            )
        if offering.offering_id != binding.offering_id:
            raise FoundationDiscoveryInvalidResponse(
                "Foundation result has mismatched offering binding"
            )
        if profile.api_profile_id not in offering.api_profile_ids:
            raise FoundationDiscoveryInvalidResponse(
                "Foundation offering does not declare the selected API profile"
            )
        if not any(
            candidate.api_profile_id == profile.api_profile_id
            and candidate.capability_id == binding.capability_id
            and candidate.offering_id == binding.offering_id
            for candidate in offering.network_bindings
        ):
            raise FoundationDiscoveryInvalidResponse(
                "Foundation offering does not contain the selected network binding"
            )

        access_paths = _unique(path.type for path in offering.access_paths)
        if not access_paths:
            raise FoundationDiscoveryInvalidResponse(
                "Foundation result has no supported access path"
            )
        availability = {
            "status": offering.availability.status,
            "observed_at": offering.availability.observed_at,
            "source": offering.availability.source,
        }
        provider_availability = {
            path.type: _access_path_configured(path, env)
            for path in offering.access_paths
        }
        guide = profile.guide.model_dump(by_alias=True)
        guide["url"] = urljoin(f"{base_url.rstrip('/')}/", profile.guide.url)
        entries.append(
            CapabilityManifestEntry(
                capability=binding.capability_id,
                offering=binding.offering_id,
                tasks=_unique((*result.tasks, *profile.tasks, *offering.tasks)),
                features=_unique(
                    (*result.features, *profile.features, *offering.features)
                ),
                transports=(profile.transport,),
                providers=access_paths,
                sources=("foundation",),
                runner_app=str(binding.extra.get("runner_app") or ""),
                work_unit=binding.work_unit.name,
                price_per_work_unit_wei=binding.price_per_unit_wei,
                version=profile.api_profile_id,
                configured=any(provider_availability.values()),
                provider_availability=provider_availability,
                api_profile_id=profile.api_profile_id,
                session_type=profile.session_type,
                access_paths=tuple(
                    _normalized_access_path(path)
                    for path in offering.access_paths
                ),
                availability=availability,
                guide=guide,
                provenance={
                    "catalog": response.catalog.model_dump(by_alias=True),
                    "interface": profile.provenance.model_dump(by_alias=True),
                    "offering": offering.provenance.model_dump(by_alias=True),
                },
                metadata={
                    "name": result.name,
                    "interaction_mode": binding.interaction_mode,
                    "pricing_status": binding.pricing_status,
                    "work_unit": binding.work_unit.model_dump(by_alias=True),
                    "constraints": dict(binding.constraints),
                    "extra": dict(binding.extra),
                    "operation": profile.operation.model_dump(by_alias=True),
                    "authentication": profile.authentication,
                    "error_behavior": profile.error_behavior,
                    "model": offering.model,
                },
            )
        )
    return CapabilityRegistry(
        entries,
        discovery={
            "schema_version": response.schema_version,
            "source": "foundation",
            "fallback_used": False,
            "catalog": response.catalog.model_dump(by_alias=True),
        },
    )


def registry_from_foundation_discovery_feeds(
    feeds: FoundationDiscoveryFeeds,
    *,
    environ: Optional[Mapping[str, str]] = None,
) -> CapabilityRegistry:
    """Normalize deployed materialized feeds into the catalog registry."""

    registry = CapabilityRegistry.from_foundation_discovery_feeds(
        capabilities_payload=feeds.capabilities,
        raw_payload=feeds.raw,
        orchestrator_documents=feeds.orchestrator_documents,
        environ=environ,
    )
    return CapabilityRegistry(
        registry.entries,
        discovery={
            "source": "foundation",
            "fallback_used": False,
            "network_used": True,
            "feed": dict(feeds.metadata),
        },
    )


def _configured_env_name(
    configuration: Mapping[str, str],
    key: str,
    env: Mapping[str, str],
    fallbacks: Sequence[str] = (),
) -> bool:
    declared = str(configuration.get(key) or "").strip()
    names = (declared, *fallbacks)
    return any(name and bool(env.get(name)) for name in names)


def _access_path_configured(
    path: FoundationAccessPath,
    env: Mapping[str, str],
) -> bool:
    authentication = path.authentication.strip().lower()
    if authentication in {"none", "public", "anonymous"}:
        return True
    if path.type == "endpoint":
        # A legacy catalog may still declare LIVEPEER_API_KEY. Discovery must
        # not report the endpoint ready unless the canonical execution
        # provider can actually use its configured credential.
        return bool(env.get(OPEN_CLEARINGHOUSE_API_KEY_ENV))
    if path.type == "gateway_sdk":
        from .gateway_sdk import gateway_sdk_configured

        return gateway_sdk_configured(env)
    return False


__all__ = [
    "DEFAULT_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS",
    "FOUNDATION_RESOLVE_SCHEMA_VERSION",
    "FOUNDATION_DISCOVERY_TIMEOUT_ENV",
    "FOUNDATION_DISCOVERY_URL_ENV",
    "FOUNDATION_SEARCH_SCHEMA_VERSION",
    "OPEN_CLEARINGHOUSE_API_KEY_ENV",
    "OPEN_CLEARINGHOUSE_URL_ENV",
    "FoundationDiscoveryClient",
    "FoundationDiscoveryError",
    "FoundationDiscoveryFeeds",
    "FoundationDiscoveryInvalidResponse",
    "FoundationDiscoveryUnavailable",
    "FoundationResolveResponse",
    "FoundationSearchResponse",
    "registry_from_foundation",
    "registry_from_foundation_discovery_feeds",
]
