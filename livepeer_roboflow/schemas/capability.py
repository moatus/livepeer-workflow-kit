"""Capability discovery/binding contracts.

A ``CapabilityRef`` is what a pack *requires*; ``CapabilityMetadata`` is what a runner/broker
*advertises*. See the spec "Capability Discovery And Binding".
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class CapabilityRef(BaseModel):
    """A capability requirement declared by a pack."""

    model_config = ConfigDict(extra="allow")

    task: str
    version: str = "^1.0"
    transport: Optional[str] = None
    optional: bool = False
    binding: Literal["broker", "provider"] = "broker"
    provider_capability: Optional[str] = None
    interaction_mode: Optional[str] = None
    offering: Optional[str] = None


class CapabilityAuth(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: Optional[str] = None


class CapabilityPricing(BaseModel):
    model_config = ConfigDict(extra="allow")

    unit: Optional[str] = None
    price_usd: Optional[float] = None


class CapabilityFallback(BaseModel):
    model_config = ConfigDict(extra="allow")

    allowed: bool = False
    compatible_tasks: List[str] = Field(default_factory=list)


class CapabilityMetadata(BaseModel):
    """What a runner/broker advertises for a task."""

    model_config = ConfigDict(extra="allow")

    task: str
    version: str = "1.0.0"
    transports: List[str] = Field(default_factory=list)
    auth: CapabilityAuth = Field(default_factory=CapabilityAuth)
    health_url: Optional[str] = None
    readiness: Dict[str, Any] = Field(default_factory=dict)
    pricing: CapabilityPricing = Field(default_factory=CapabilityPricing)
    latency_class: Optional[str] = None
    region: Optional[str] = None
    model_constraints: Dict[str, Any] = Field(default_factory=dict)
    fallback_policy: CapabilityFallback = Field(default_factory=CapabilityFallback)


class CapabilityResult(BaseModel):
    """Provider-neutral result returned by every shared capability adapter."""

    model_config = ConfigDict(extra="forbid")

    capability: str
    offering: str
    provider: Literal["endpoint", "gateway_sdk", "runner"]
    status: str
    data: Dict[str, Any]
    events: List[Dict[str, Any]]
    artifacts: List[Dict[str, Any]]
    usage: Dict[str, Any]
    provider_metadata: Dict[str, Any]
    session: Dict[str, Any]


__all__ = [
    "CapabilityRef",
    "CapabilityAuth",
    "CapabilityPricing",
    "CapabilityFallback",
    "CapabilityMetadata",
    "CapabilityResult",
]
