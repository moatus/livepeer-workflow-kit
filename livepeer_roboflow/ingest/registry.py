"""Optional source adapter registry and preflight helpers."""

from __future__ import annotations

import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from .adapters import (
    BUILTIN_ADAPTER_TYPES,
    CommandAdapter,
    FfmpegFanoutAdapter,
    MediaSourceAdapter,
    MediaMtxAdapter,
    MicrophoneAdapter,
    ScreenAdapter,
    SourceAdapter,
    _public_source_uri,
)
from .models import (
    DoctorResult,
    MediaSelectionPolicy,
    MediaSession,
    SourceContext,
    SourcePlan,
    SourceResolutionError,
)
from .platform import PlatformUrlAdapter
from .templates import TemplateValidationError, load_template_adapter


class ResolvedSource:
    """Started source plus deterministic adapter cleanup."""

    def __init__(self, adapter: SourceAdapter, plan: SourcePlan) -> None:
        self.adapter = adapter
        self.plan = plan
        self._closed = False

    def stop(self) -> None:
        if not self._closed:
            self.adapter.stop()
            self._closed = True

    def __enter__(self) -> SourcePlan:
        return self.plan

    def __exit__(self, *_: Any) -> None:
        self.stop()


class ChainedResolvedSource:
    """Own an original adapter and a local fanout branch as one lifecycle."""

    def __init__(self, upstream: ResolvedSource, branch: ResolvedSource) -> None:
        self.upstream = upstream
        self.branch = branch
        self.adapter = branch.adapter
        metadata = dict(branch.plan.metadata)
        metadata["upstream_adapter_id"] = upstream.plan.adapter_id
        metadata["upstream_source_plan"] = upstream.plan.as_dict()
        self.plan = SourcePlan(
            adapter_id=branch.plan.adapter_id,
            tier=branch.plan.tier,
            source_uri=upstream.plan.source_uri,
            video_uri=branch.plan.video_uri,
            audio_tap=branch.plan.audio_tap,
            timebase=dict(branch.plan.timebase),
            listener=upstream.plan.listener,
            metadata=metadata,
            timeline=branch.plan.timeline,
            video_port=branch.plan.video_port,
            audio_port=branch.plan.audio_port,
        )
        self._closed = False

    def stop(self) -> None:
        if self._closed:
            return
        try:
            self.branch.stop()
        finally:
            self.upstream.stop()
            self._closed = True


class SourceAdapterRegistry:
    def __init__(self, adapters: Optional[Iterable[SourceAdapter]] = None) -> None:
        self._adapters: list[SourceAdapter] = []
        for adapter in adapters or ():
            self.register(adapter)

    @property
    def adapters(self) -> tuple[SourceAdapter, ...]:
        return tuple(self._adapters)

    def register(self, adapter: SourceAdapter) -> None:
        if any(existing.adapter_id == adapter.adapter_id for existing in self._adapters):
            raise ValueError(f"duplicate source adapter id: {adapter.adapter_id}")
        self._adapters.append(adapter)

    def matching(self, uri: str) -> tuple[SourceAdapter, ...]:
        candidates: list[SourceAdapter] = []
        for adapter in self._adapters:
            if not adapter.matches(uri):
                continue
            candidates.append(adapter)
            if getattr(adapter, "terminal_match", False):
                break
        return tuple(candidates)

    def preflight(
        self,
        uri: str,
        *,
        context: Optional[SourceContext] = None,
    ) -> tuple[dict[str, Any], ...]:
        return tuple(
            adapter.preflight(uri, context).as_dict() for adapter in self.matching(uri)
        )

    def resolve_source(
        self,
        uri: str,
        *,
        session_id: str,
        session_dir: Path,
        timebase: Optional[Mapping[str, Any] | Any] = None,
        source_policy: MediaSelectionPolicy | None = None,
    ) -> ResolvedSource:
        context = _source_context(
            session_id=session_id,
            session_dir=session_dir,
            timebase=timebase,
            source_policy=source_policy,
        )
        candidates = self.matching(uri)
        if not candidates:
            public_uri = _public_source_uri(uri)
            raise SourceResolutionError(
                f"no source adapter matches {public_uri!r}",
                code="source_unsupported",
            )
        failures: list[str] = []
        failure_codes: list[str] = []
        for adapter in candidates:
            result = adapter.preflight(uri, context)
            if not result.ok:
                if result.error_code:
                    failure_codes.append(result.error_code)
                actions = "; ".join(result.actions)
                failures.append(
                    f"{adapter.adapter_id}: {result.error or 'preflight failed'}"
                    + (f" ({actions})" if actions else "")
                )
                continue
            try:
                return ResolvedSource(adapter, adapter.start(uri, context))
            except Exception:
                adapter.stop()
                raise
        public_uri = _public_source_uri(uri)
        raise SourceResolutionError(
            f"no matching adapter passed preflight for {public_uri!r}: {'; '.join(failures)}",
            code=failure_codes[0] if failure_codes else "source_resolution_failed",
        )

    def open_media_session(
        self,
        uri: str,
        *,
        session_id: str,
        session_dir: Path,
        timebase: Optional[Mapping[str, Any] | Any] = None,
        source_id: str = "source",
        source_policy: MediaSelectionPolicy | None = None,
    ) -> MediaSession:
        context = _source_context(
            session_id=session_id,
            session_dir=session_dir,
            timebase=timebase,
            source_id=source_id,
            source_policy=source_policy,
        )
        candidates = self.matching(uri)
        if not candidates:
            public_uri = _public_source_uri(uri)
            raise SourceResolutionError(
                f"no source adapter matches {public_uri!r}",
                code="source_unsupported",
            )
        failures: list[str] = []
        failure_codes: list[str] = []
        for adapter in candidates:
            if not isinstance(adapter, MediaSourceAdapter):
                failures.append(
                    f"{adapter.adapter_id}: typed media open is not supported"
                )
                continue
            result = adapter.preflight(uri, context)
            if not result.ok:
                if result.error_code:
                    failure_codes.append(result.error_code)
                actions = "; ".join(result.actions)
                failures.append(
                    f"{adapter.adapter_id}: {result.error or 'preflight failed'}"
                    + (f" ({actions})" if actions else "")
                )
                continue
            try:
                session = adapter.open(uri, context)
                if getattr(adapter, "session_owns_cleanup", False):
                    return session
                return _ManagedMediaSession(adapter, session)
            except Exception:
                adapter.stop()
                raise
        public_uri = _public_source_uri(uri)
        raise SourceResolutionError(
            f"no matching adapter opened typed media for {public_uri!r}: {'; '.join(failures)}",
            code=failure_codes[0] if failure_codes else "source_open_failed",
        )

    def doctor(self, uri: Optional[str] = None) -> DoctorResult:
        rows: list[dict[str, Any]] = []
        adapters = self.matching(uri) if uri is not None else tuple(self._adapters)
        for adapter in adapters:
            if uri is None:
                requirements = adapter.requirements()
                checks = [
                    {
                        "check": "binary",
                        "binary": binary,
                        "path": shutil.which(binary),
                        "ok": bool(shutil.which(binary)),
                    }
                    for binary in requirements.binaries
                ]
                ok = all(item["ok"] for item in checks)
                rows.append(
                    {
                        "adapter_id": adapter.adapter_id,
                        "tier": adapter.tier,
                        "ok": ok,
                        "requirements": requirements.as_dict(),
                        "checks": checks,
                    }
                )
            else:
                result = adapter.preflight(uri)
                rows.append(
                    {
                        "adapter_id": adapter.adapter_id,
                        "tier": adapter.tier,
                        **result.as_dict(),
                    }
                )
        return DoctorResult(
            ok=bool(rows) and any(row["ok"] for row in rows) if uri else all(
                row["ok"] for row in rows
            ),
            adapters=tuple(rows),
        )

    def load_templates(self, config_dirs: Iterable[Path]) -> tuple[str, ...]:
        loaded: list[str] = []
        for directory in config_dirs:
            path = Path(directory).expanduser()
            if not path.is_dir():
                continue
            for candidate in sorted((*path.glob("*.yaml"), *path.glob("*.yml"))):
                adapter = load_template_adapter(candidate)
                self.register(adapter)
                loaded.append(adapter.adapter_id)
        return tuple(loaded)


def default_registry(
    *,
    mediamtx_binary_path: Optional[str] = None,
    process_factory: Any = subprocess.Popen,
    binary_resolver: Any = shutil.which,
    mediamtx_url_probe: Any = None,
) -> SourceAdapterRegistry:
    """Return built-ins ordered so MediaMTX can fall back to legacy listener plans."""

    mediamtx_kwargs = {
        "binary_path": mediamtx_binary_path,
        "process_factory": process_factory,
        "binary_resolver": binary_resolver,
    }
    if mediamtx_url_probe is not None:
        mediamtx_kwargs["url_probe"] = mediamtx_url_probe
    adapters: list[SourceAdapter] = [MediaMtxAdapter(**mediamtx_kwargs)]
    for adapter_type in BUILTIN_ADAPTER_TYPES:
        if adapter_type in {
            ScreenAdapter,
            MicrophoneAdapter,
            CommandAdapter,
            FfmpegFanoutAdapter,
        }:
            adapters.append(
                adapter_type(
                    process_factory=process_factory,
                    binary_resolver=binary_resolver,
                )
            )
        else:
            adapters.append(adapter_type())
    # Numeric device references must win over scheme-less file matching.
    adapters.sort(key=lambda adapter: 0 if adapter.adapter_id == "device" else 1)
    http_index = next(
        index for index, adapter in enumerate(adapters) if adapter.adapter_id == "http"
    )
    adapters.insert(http_index, PlatformUrlAdapter(binary_resolver=binary_resolver))
    return SourceAdapterRegistry(adapters)


def resolve_source(
    uri: str,
    *,
    session_id: str,
    session_dir: Path,
    registry: Optional[SourceAdapterRegistry] = None,
    timebase: Optional[Mapping[str, Any] | Any] = None,
    source_policy: MediaSelectionPolicy | None = None,
) -> ResolvedSource:
    return (registry or default_registry()).resolve_source(
        uri,
        session_id=session_id,
        session_dir=session_dir,
        timebase=timebase,
        source_policy=source_policy,
    )


def open_media_session(
    uri: str,
    *,
    session_id: str,
    session_dir: Path,
    registry: Optional[SourceAdapterRegistry] = None,
    timebase: Optional[Mapping[str, Any] | Any] = None,
    source_id: str = "source",
    source_policy: MediaSelectionPolicy | None = None,
) -> MediaSession:
    return (registry or default_registry()).open_media_session(
        uri,
        session_id=session_id,
        session_dir=session_dir,
        timebase=timebase,
        source_id=source_id,
        source_policy=source_policy,
    )


class _ManagedMediaSession:
    """Media session wrapper that owns adapter cleanup."""

    def __init__(self, adapter: SourceAdapter, session: MediaSession) -> None:
        self._adapter = adapter
        self._session = session
        self._closed = False

    @property
    def timeline(self) -> Any:
        return self._session.timeline

    @property
    def video(self) -> Any:
        return self._session.video

    @property
    def audio(self) -> Any:
        return self._session.audio

    @property
    def status(self) -> Any:
        return self._session.status

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            await self._session.aclose()
        finally:
            self._adapter.stop()

    async def __aenter__(self) -> "_ManagedMediaSession":
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()


def _source_context(
    *,
    session_id: str,
    session_dir: Path,
    timebase: Optional[Mapping[str, Any] | Any],
    source_id: str = "source",
    source_policy: MediaSelectionPolicy | None = None,
) -> SourceContext:
    if isinstance(timebase, Mapping):
        timebase_dict = dict(timebase)
    elif hasattr(timebase, "as_dict") and callable(timebase.as_dict):
        timebase_dict = dict(timebase.as_dict())
    else:
        timebase_dict = _default_timebase()
    return SourceContext(
        session_id=session_id,
        session_dir=Path(session_dir),
        timebase=timebase_dict,
        source_id=source_id,
        source_policy=source_policy,
    )


def _utc_now_iso() -> str:
    text = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    return text[:-6] + "Z" if text.endswith("+00:00") else text


def _default_timebase() -> dict[str, Any]:
    now = _utc_now_iso()
    return {
        "kind": "media",
        "session_started_at": now,
        "media_time_zero_wallclock": now,
    }


__all__ = [
    "ChainedResolvedSource",
    "ResolvedSource",
    "SourceAdapterRegistry",
    "default_registry",
    "open_media_session",
    "resolve_source",
]
