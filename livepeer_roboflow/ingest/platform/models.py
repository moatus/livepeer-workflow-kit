"""Sanitized platform media resolution models."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import re
import threading
from typing import Any, Callable, Literal, Protocol

from ..models import MediaResolutionMode, MediaSelectionPolicy, MediaSession


@dataclass(frozen=True)
class MediaCandidate:
    """Public-safe summary of one backend-selected media candidate."""

    candidate_id: str
    protocol: str
    container: str | None
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "protocol": self.protocol,
            "container": self.container,
            "width": self.width,
            "height": self.height,
            "has_video": self.has_video,
            "has_audio": self.has_audio,
        }


@dataclass(frozen=True)
class PlatformResolutionOutcome:
    """Public-safe resolution outcome recorded by the platform adapter."""

    mode: Literal["finite", "live"]
    platform: str
    selected: MediaCandidate
    requested_mode: MediaResolutionMode = "auto"
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "platform": self.platform,
            "requested_mode": self.requested_mode,
            "selected": self.selected.as_dict(),
            "metadata": _public_metadata(self.metadata),
        }


class PrivatePlatformResolvedSource:
    """Private resolved state; do not serialize or expose directly."""

    __slots__ = (
        "outcome",
        "local_artifact_path",
        "direct_media_uri",
        "request_headers",
        "media_session",
        "close_callback",
        "_closed",
    )

    def __init__(
        self,
        *,
        outcome: PlatformResolutionOutcome,
        local_artifact_path: Path | None = None,
        direct_media_uri: str | None = None,
        request_headers: dict[str, str] | None = None,
        media_session: MediaSession | None = None,
        close_callback: Callable[[], None] | None = None,
    ) -> None:
        self.outcome = outcome
        self.local_artifact_path = local_artifact_path
        self.direct_media_uri = direct_media_uri
        self.request_headers = dict(request_headers or {})
        self.media_session = media_session
        self.close_callback = close_callback
        self._closed = False

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}("
            f"outcome={self.outcome!r}, "
            f"local_artifact_path=<private>, "
            f"direct_media_uri=<private>, "
            f"request_headers=<private>, "
            f"media_session=<private>, "
            f"close_callback=<private>)"
        )

    def close(self) -> None:
        _run_async_close(self.aclose())

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.media_session is not None:
                await self.media_session.aclose()
        finally:
            if self.close_callback is not None:
                self.close_callback()


class PlatformResolverBackend(Protocol):
    """Internal resolver backend seam."""

    @property
    def available(self) -> bool: ...

    @property
    def version(self) -> str | None: ...

    def resolve(
        self,
        uri: str,
        *,
        policy: MediaSelectionPolicy,
        session_dir: Path,
    ) -> PrivatePlatformResolvedSource: ...


__all__ = [
    "MediaCandidate",
    "PlatformResolutionOutcome",
]


_PUBLIC_METADATA_KEYS = {
    "channel",
    "duration_seconds",
    "is_live",
    "live_status",
    "title",
    "uploader",
}
_SENSITIVE_METADATA_FRAGMENTS = (
    "authorization",
    "cookie",
    "credential",
    "extractor",
    "header",
    "http",
    "query",
    "raw",
    "secret",
    "sig",
    "signature",
    "token",
    "url",
    "yt_dlp",
    "yt-dlp",
)
_SENSITIVE_VALUE_PATTERNS = (
    re.compile(r"https?://", re.IGNORECASE),
    re.compile(r"\bwww\.", re.IGNORECASE),
    re.compile(r"\bauthorization\s*[:=]", re.IGNORECASE),
    re.compile(r"\bbearer\s+[A-Za-z0-9._~+/-]+", re.IGNORECASE),
    re.compile(r"\bcookie\s*[:=]", re.IGNORECASE),
    re.compile(
        r"\b(auth|api[_-]?key|credential|secret|sig|signature|token)\s*=",
        re.IGNORECASE,
    ),
)


def _public_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    public: dict[str, Any] = {}
    for key, value in metadata.items():
        key_text = str(key)
        if key_text not in _PUBLIC_METADATA_KEYS:
            continue
        if not isinstance(value, (str, int, float, bool)) and value is not None:
            continue
        if any(fragment in key_text.lower() for fragment in _SENSITIVE_METADATA_FRAGMENTS):
            continue
        if isinstance(value, str) and _has_sensitive_value_shape(value):
            continue
        public[key_text] = value
    return public


def _has_sensitive_value_shape(value: str) -> bool:
    return any(pattern.search(value) for pattern in _SENSITIVE_VALUE_PATTERNS)


def _run_async_close(awaitable: Any) -> None:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(awaitable)
        return

    failure: list[BaseException] = []

    def runner() -> None:
        try:
            asyncio.run(awaitable)
        except BaseException as exc:
            failure.append(exc)

    thread = threading.Thread(
        target=runner,
        name="platform-resolved-source-close",
        daemon=False,
    )
    thread.start()
    thread.join()
    if failure:
        raise failure[0]
