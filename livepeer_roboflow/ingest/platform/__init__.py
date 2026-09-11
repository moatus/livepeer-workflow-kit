"""Platform page source adapter and sanitized resolution models."""

from .adapter import PlatformUrlAdapter
from .models import (
    MediaCandidate,
    PlatformResolutionOutcome,
)

__all__ = [
    "MediaCandidate",
    "PlatformResolutionOutcome",
    "PlatformUrlAdapter",
]
