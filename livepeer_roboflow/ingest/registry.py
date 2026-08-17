"""Source adapter registry, resolver, doctor, and lifecycle owner."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Iterable, Optional

from ..session_runtime.timebase import MediaTimebase
from .adapters import (
    BUILTIN_ADAPTER_TYPES,
    CommandAdapter,
    FfmpegFanoutAdapter,
    MediaMtxAdapter,
    MicrophoneAdapter,
    ScreenAdapter,
    SourceAdapter,
)
from .models import DoctorResult, SourceContext, SourcePlan, SourceResolutionError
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

    def open_audio_tap(self) -> Any:
        opener = getattr(self.adapter, "open_audio_tap", None)
        if not callable(opener):
            raise RuntimeError(
                f"adapter {self.adapter.adapter_id!r} has no runtime-readable audio tap"
            )
        return opener()

    @property
    def media_pts_tracker(self) -> Any:
        return getattr(self.adapter, "media_pts_tracker", None)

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
        )
        self._closed = False

    def open_audio_tap(self) -> Any:
        return self.branch.open_audio_tap()

    @property
    def media_pts_tracker(self) -> Any:
        return self.branch.media_pts_tracker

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
        return tuple(adapter for adapter in self._adapters if adapter.matches(uri))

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
        timebase: Optional[MediaTimebase | dict[str, Any]] = None,
    ) -> ResolvedSource:
        if isinstance(timebase, MediaTimebase):
            timebase_dict = timebase.as_dict()
        elif isinstance(timebase, dict):
            timebase_dict = dict(timebase)
        else:
            timebase_dict = MediaTimebase.now().as_dict()
        context = SourceContext(
            session_id=session_id,
            session_dir=Path(session_dir),
            timebase=timebase_dict,
        )
        candidates = self.matching(uri)
        if not candidates:
            raise SourceResolutionError(f"no source adapter matches {uri!r}")
        failures: list[str] = []
        for adapter in candidates:
            result = adapter.preflight(uri, context)
            if not result.ok:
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
        raise SourceResolutionError(
            f"no matching adapter passed preflight for {uri!r}: {'; '.join(failures)}"
        )

    def doctor(self, uri: Optional[str] = None) -> DoctorResult:
        rows: list[dict[str, Any]] = []
        for adapter in self._adapters:
            if uri is not None and not adapter.matches(uri):
                continue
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
    return SourceAdapterRegistry(adapters)


def resolve_source(
    uri: str,
    *,
    session_id: str,
    session_dir: Path,
    registry: Optional[SourceAdapterRegistry] = None,
    timebase: Optional[MediaTimebase | dict[str, Any]] = None,
) -> ResolvedSource:
    return (registry or default_registry()).resolve_source(
        uri,
        session_id=session_id,
        session_dir=session_dir,
        timebase=timebase,
    )


__all__ = [
    "ChainedResolvedSource",
    "ResolvedSource",
    "SourceAdapterRegistry",
    "default_registry",
    "resolve_source",
]
