"""Platform page URL adapter for finite materialization and live media sessions."""

from __future__ import annotations

import shutil
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from ..adapters import (
    FfmpegFanoutAdapter,
    MediaSourceError,
    MissingMediaTrackError,
    _public_source_uri,
)
from ..models import (
    AdapterRequirements,
    AudioFrame,
    AudioPort,
    AudioTap,
    FrameTimestampMapper,
    MediaSelectionPolicy,
    MediaSession,
    MediaStatus,
    PreflightResult,
    SourceContext,
    SourcePlan,
    SourceResolutionError,
    TimedVideoFrame,
    VideoFrameTiming,
    VideoPort,
)
from .models import PlatformResolverBackend, PrivatePlatformResolvedSource
from .urls import platform_for_uri

_INSTALL_PLATFORM_EXTRA = "Install the platform extra: roboflow-livepeer-blocks[platform]"
_DEFAULT_BACKEND = object()
_PLATFORM_BINARY_NAMES = ("ffmpeg", "ffprobe")


class PlatformUrlAdapter:
    """Resolve documented public platform page URLs into existing media paths."""

    adapter_id = "platform-url"
    tier = 1
    terminal_match = True
    session_owns_cleanup = True

    def __init__(
        self,
        backend: PlatformResolverBackend | None | object = _DEFAULT_BACKEND,
        *,
        binary_resolver: Any = shutil.which,
        media_adapter_factory: Callable[[MediaSelectionPolicy], FfmpegFanoutAdapter]
        | None = None,
    ) -> None:
        self._backend = backend
        self._binary_resolver = binary_resolver
        self._media_adapter_factory = media_adapter_factory or _default_media_adapter
        self._resolved: list[PrivatePlatformResolvedSource] = []

    def matches(self, uri: str) -> bool:
        return platform_for_uri(uri) is not None

    def requirements(self) -> AdapterRequirements:
        return AdapterRequirements(binaries=_PLATFORM_BINARY_NAMES)

    def preflight(
        self, uri: str, context: SourceContext | None = None
    ) -> PreflightResult:
        del context
        platform = platform_for_uri(uri)
        if platform is None:
            return PreflightResult(
                False,
                self.adapter_id,
                checks=({"check": "platform_url", "ok": False},),
                error="unsupported platform URL",
                error_code="source_unsupported",
            )
        backend = self._backend_or_none()
        backend_available = backend is not None and backend.available
        version = backend.version if backend is not None else None
        raw_backend_id = getattr(backend, "backend_id", None)
        backend_id = str(raw_backend_id) if version and raw_backend_id else None
        support_checks = _backend_support_checks(backend) if version else ()
        missing_components = tuple(
            str(check.get("binary"))
            for check in support_checks
            if check.get("check") == "binary" and not check.get("ok")
        )
        actions = _missing_component_actions(missing_components)
        if not actions and not backend_available:
            actions = (_INSTALL_PLATFORM_EXTRA,)
        return PreflightResult(
            backend_available,
            self.adapter_id,
            checks=(
                {
                    "check": "platform_url",
                    "ok": True,
                    "platform": platform,
                    "uri": _public_source_uri(uri),
                },
                {
                    "check": "resolver_backend",
                    "ok": backend_available,
                    "extra": "platform",
                    "backend": backend_id,
                    "version": version,
                },
                *support_checks,
            ),
            error=None
            if backend_available
            else "platform resolver support dependencies are unavailable"
            if missing_components
            else "platform resolver backend is unavailable",
            actions=() if backend_available else actions,
            error_code=None if backend_available else "source_resolver_unavailable",
            suggested_fix=None if backend_available else actions[0] if actions else None,
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        resolved = self._resolve(uri, context)
        if resolved.local_artifact_path is None:
            resolved.close()
            raise SourceResolutionError(
                "platform live sources must be opened as media sessions",
                code="source_open_failed",
            )
        self._resolved.append(resolved)
        artifact = str(Path(resolved.local_artifact_path).resolve())
        return SourcePlan(
            adapter_id=self.adapter_id,
            tier=1,
            source_uri=_public_source_uri(uri),
            video_uri=artifact,
            audio_tap=AudioTap(artifact, "demux"),
            timebase=dict(context.timebase),
            metadata={
                "platform_resolution": resolved.outcome.as_dict(),
            },
        )

    def open(self, uri: str, context: SourceContext) -> MediaSession:
        resolved = self._resolve(uri, context)
        public_uri = _public_source_uri(uri)
        if resolved.media_session is None and resolved.local_artifact_path is not None:
            policy = context.source_policy or MediaSelectionPolicy()
            try:
                resolved.media_session = self._media_adapter_factory(policy).open(
                    str(resolved.local_artifact_path),
                    context,
                    public_uri=public_uri,
                )
            except MissingMediaTrackError:
                resolved.close()
                raise SourceResolutionError(
                    "platform source has no compatible materialized media rendition",
                    code="source_no_compatible_rendition",
                ) from None
            except SourceResolutionError:
                resolved.close()
                raise
            except Exception:
                resolved.close()
                raise SourceResolutionError(
                    "platform materialized media could not be opened",
                    code="source_open_failed",
                ) from None
        elif (
            resolved.media_session is None
            and resolved.outcome.mode == "live"
            and resolved.direct_media_uri is not None
        ):
            policy = context.source_policy or MediaSelectionPolicy()
            try:
                resolved.media_session = self._media_adapter_factory(policy).open(
                    resolved.direct_media_uri,
                    context,
                    request_headers=resolved.request_headers,
                    public_uri=public_uri,
                )
            except MissingMediaTrackError:
                resolved.close()
                raise SourceResolutionError(
                    "platform source has no compatible live media rendition",
                    code="source_no_compatible_rendition",
                ) from None
            except RuntimeError as exc:
                resolved.close()
                if "PyAV is required" in str(exc):
                    raise SourceResolutionError(
                        "PyAV is required for synchronized platform media",
                        code="source_resolver_unavailable",
                    ) from None
                raise SourceResolutionError(
                    "platform live media could not be opened",
                    code="source_open_failed",
                ) from None
            except SourceResolutionError:
                resolved.close()
                raise
            except Exception:
                resolved.close()
                raise SourceResolutionError(
                    "platform live media could not be opened",
                    code="source_open_failed",
                ) from None
        if resolved.media_session is None:
            resolved.close()
            raise SourceResolutionError(
                "platform live source did not resolve a private media session",
                code="source_open_failed",
            )
        self._resolved.append(resolved)
        if resolved.outcome.mode == "live":
            backend = self._backend_or_none()
            assert backend is not None
            policy = context.source_policy or MediaSelectionPolicy()
            return _RefreshablePlatformMediaSession(
                resolved,
                source_uri=uri,
                public_uri=public_uri,
                context=context,
                policy=policy,
                backend=backend,
                media_adapter_factory=self._media_adapter_factory,
                on_resolved_replaced=self._replace_resolved,
                on_close=self._forget_resolved,
            )
        return _ResolvedPlatformMediaSession(resolved, on_close=self._forget_resolved)

    def stop(self) -> None:
        while self._resolved:
            self._resolved.pop().close()

    def _forget_resolved(self, resolved: PrivatePlatformResolvedSource) -> None:
        try:
            self._resolved.remove(resolved)
        except ValueError:
            pass

    def _replace_resolved(
        self,
        old: PrivatePlatformResolvedSource,
        new: PrivatePlatformResolvedSource,
    ) -> None:
        try:
            index = self._resolved.index(old)
        except ValueError:
            self._resolved.append(new)
        else:
            self._resolved[index] = new

    def _resolve(
        self, uri: str, context: SourceContext
    ) -> PrivatePlatformResolvedSource:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise SourceResolutionError(
                ready.error or "platform resolver backend is unavailable",
                code=ready.error_code or "source_resolver_unavailable",
            )
        backend = self._backend_or_none()
        assert backend is not None
        policy = context.source_policy or MediaSelectionPolicy()
        try:
            return backend.resolve(
                uri,
                policy=policy,
                session_dir=context.session_dir,
            )
        except SourceResolutionError:
            raise
        except Exception:
            raise SourceResolutionError(
                "platform source resolution failed",
                code="source_resolution_failed",
            ) from None

    def _backend_or_none(self) -> PlatformResolverBackend | None:
        if self._backend is _DEFAULT_BACKEND:
            self._backend = _make_default_backend(self._binary_resolver)
        return self._backend if self._backend is not _DEFAULT_BACKEND else None


class _ResolvedPlatformMediaSession:
    def __init__(
        self,
        resolved: PrivatePlatformResolvedSource,
        *,
        on_close: Callable[[PrivatePlatformResolvedSource], None],
    ) -> None:
        if resolved.media_session is None:
            raise ValueError("resolved platform source has no media session")
        self._resolved = resolved
        self._session = resolved.media_session
        self._on_close = on_close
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
            await self._resolved.aclose()
        finally:
            self._on_close(self._resolved)

    async def __aenter__(self) -> "_ResolvedPlatformMediaSession":
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()


class _RefreshablePlatformMediaSession:
    """One-shot live re-resolution wrapper for private platform acquisitions."""

    def __init__(
        self,
        resolved: PrivatePlatformResolvedSource,
        *,
        source_uri: str,
        public_uri: str,
        context: SourceContext,
        policy: MediaSelectionPolicy,
        backend: PlatformResolverBackend,
        media_adapter_factory: Callable[[MediaSelectionPolicy], FfmpegFanoutAdapter],
        on_resolved_replaced: Callable[
            [PrivatePlatformResolvedSource, PrivatePlatformResolvedSource], None
        ],
        on_close: Callable[[PrivatePlatformResolvedSource], None],
    ) -> None:
        if resolved.media_session is None:
            raise ValueError("resolved platform source has no media session")
        self._resolved = resolved
        self._session = resolved.media_session
        self._source_uri = source_uri
        self._public_uri = public_uri
        self._context = context
        self._policy = policy
        self._backend = backend
        self._media_adapter_factory = media_adapter_factory
        self._on_resolved_replaced = on_resolved_replaced
        self._on_close = on_close
        self.timeline = self._session.timeline
        self._closed = False
        self._refresh_attempted = False
        self._refresh_in_progress = False
        self._refresh_failed = False
        self._discontinuity_id = 0
        self._max_reported_discontinuity_id = 0
        self._session_discontinuity_bases: dict[int, int] = {id(self._session): 0}
        self._active_session_readers: dict[tuple[int, str], int] = {}
        self._video_backlog: list[TimedVideoFrame] = []
        self._audio_backlog: list[AudioFrame] = []
        self._video_sequence = 0
        self._audio_sequence = 0
        self._state_lock = threading.RLock()
        self._refresh_condition = threading.Condition(self._state_lock)
        self._status_condition = threading.Condition(threading.RLock())
        self._statuses: list[MediaStatus] = []
        self._drained_sessions: set[int] = set()
        self._status_terminal = False
        self._mapper = _RefreshFrameTimestampMapper()
        self.video = (
            _RefreshableVideoPort(self) if self._session.video is not None else None
        )
        self.audio = (
            _RefreshableAudioPort(self) if self._session.audio is not None else None
        )
        self._append_started_status(resolved)

    @property
    def status(self) -> Any:
        async def _iter() -> Any:
            index = 0
            while True:
                item = await _to_thread(self._next_status, index)
                if item is None:
                    return
                index += 1
                yield item

        return _iter()

    async def aclose(self) -> None:
        resolved: PrivatePlatformResolvedSource | None = None
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            resolved = self._resolved
        try:
            await resolved.aclose()
            await self._drain_child_statuses(resolved.media_session)
        finally:
            self._append_status(
                "media.closed",
                message="platform media session closed",
                metadata={"reason": "closed"},
                terminal=True,
            )
            self._on_close(resolved)

    async def __aenter__(self) -> "_RefreshablePlatformMediaSession":
        await self._session.__aenter__()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.aclose()

    def current_video_port(self) -> VideoPort | None:
        with self._state_lock:
            return self._session.video

    def current_audio_port(self) -> AudioPort | None:
        with self._state_lock:
            return self._session.audio

    def current_session(self) -> MediaSession:
        with self._state_lock:
            return self._session

    def acquire_session_port(
        self,
        kind: str,
    ) -> tuple[MediaSession, VideoPort | AudioPort | None]:
        with self._state_lock:
            session = self._session
            port = session.video if kind == "video" else session.audio
            if port is not None:
                key = (id(session), kind)
                self._active_session_readers[key] = (
                    self._active_session_readers.get(key, 0) + 1
                )
            return session, port

    def release_session_port(self, session: MediaSession, kind: str) -> None:
        with self._state_lock:
            key = (id(session), kind)
            count = self._active_session_readers.get(key, 0)
            if count <= 1:
                self._active_session_readers.pop(key, None)
            else:
                self._active_session_readers[key] = count - 1
            self._refresh_condition.notify_all()

    def pop_video_backlog(self) -> TimedVideoFrame | None:
        with self._state_lock:
            if not self._video_backlog:
                return None
            return self._video_backlog.pop(0)

    def pop_audio_backlog(self) -> AudioFrame | None:
        with self._state_lock:
            if not self._audio_backlog:
                return None
            return self._audio_backlog.pop(0)

    @property
    def timestamp_mapper(self) -> FrameTimestampMapper:
        return self._mapper

    @property
    def source_id(self) -> str:
        return self._context.source_id

    @property
    def timeline_id(self) -> str:
        return self.timeline.timeline_id

    def current_video_source_properties(self) -> dict[str, Any]:
        port = self.current_video_port()
        return dict(getattr(port, "source_properties", {}) if port is not None else {})

    def rewrite_video_frame(
        self,
        frame: TimedVideoFrame,
        session: MediaSession,
    ) -> TimedVideoFrame:
        with self._state_lock:
            discontinuity_id = (
                self._session_discontinuity_bases.get(id(session), 0)
                + frame.discontinuity_id
            )
            self._max_reported_discontinuity_id = max(
                self._max_reported_discontinuity_id,
                discontinuity_id,
            )
            rewritten = replace(
                frame,
                source_id=self._context.source_id,
                sequence=self._video_sequence,
                discontinuity_id=discontinuity_id,
            )
            self._video_sequence += 1
        self._mapper.record(rewritten)
        return rewritten

    def rewrite_audio_frame(
        self,
        frame: AudioFrame,
        session: MediaSession,
    ) -> AudioFrame:
        with self._state_lock:
            discontinuity_id = (
                self._session_discontinuity_bases.get(id(session), 0)
                + frame.discontinuity_id
            )
            self._max_reported_discontinuity_id = max(
                self._max_reported_discontinuity_id,
                discontinuity_id,
            )
            rewritten = replace(
                frame,
                source_id=self._context.source_id,
                sequence=self._audio_sequence,
                discontinuity_id=discontinuity_id,
            )
            self._audio_sequence += 1
            return rewritten

    async def handle_port_failure(
        self,
        exc: BaseException,
        failed_session: MediaSession,
        failed_kind: str,
    ) -> bool:
        if not self._eligible_port_error(exc):
            return False
        return await self._refresh_after_established_failure(
            failed_session,
            failed_kind,
        )

    def _eligible_port_error(self, exc: BaseException) -> bool:
        return isinstance(exc, MediaSourceError)

    async def _refresh_after_established_failure(
        self,
        failed_session: MediaSession,
        failed_kind: str,
    ) -> bool:
        old_resolved: PrivatePlatformResolvedSource
        old_session: MediaSession | None
        while True:
            with self._state_lock:
                if failed_session is not self._session:
                    return True
                if self._closed or self._refresh_failed:
                    return False
                if not self._refresh_in_progress:
                    if self._refresh_attempted:
                        return False
                    self._refresh_attempted = True
                    self._refresh_in_progress = True
                    old_resolved = self._resolved
                    old_session = old_resolved.media_session
                    break
            if not await _to_thread(self._wait_for_refresh, failed_session):
                return False

        await _to_thread(self._wait_for_session_readers, old_session)
        await self._capture_inactive_old_port_backlog(old_session, failed_kind)
        await self._drain_child_statuses(old_session, suppress_ended=True)
        new_resolved: PrivatePlatformResolvedSource | None = None
        try:
            new_resolved = await _to_thread(
                self._backend.resolve,
                self._source_uri,
                policy=self._policy,
                session_dir=self._context.session_dir,
            )
            new_session = _open_live_media_session(
                new_resolved,
                context=self._context,
                policy=self._policy,
                public_uri=self._public_uri,
                media_adapter_factory=self._media_adapter_factory,
            )
            new_resolved.media_session = new_session
            if new_resolved.outcome.mode != "live":
                raise SourceResolutionError(
                    "platform source refresh did not return live media",
                    code="source_refresh_failed",
                )
        except Exception:
            if new_resolved is not None:
                await self._close_resolved_suppressing(new_resolved)
            close_error = await self._close_resolved_suppressing(old_resolved)
            with self._state_lock:
                self._refresh_failed = True
                self._refresh_in_progress = False
                self._refresh_condition.notify_all()
                discontinuity_id = self._max_reported_discontinuity_id
            self._append_status(
                "media.error",
                discontinuity_id=discontinuity_id,
                message="platform live source refresh failed",
                metadata={
                    "reason": "source_refresh_failed",
                    "code": "source_refresh_failed",
                    **_cleanup_error_metadata(close_error),
                },
                terminal=True,
            )
            return False

        with self._state_lock:
            if self._closed:
                self._refresh_in_progress = False
                self._refresh_condition.notify_all()
                close_replacement = True
            else:
                close_replacement = False
        if close_replacement:
            await self._close_resolved_suppressing(new_resolved)
            return False

        with self._state_lock:
            self._resolved = new_resolved
            self._session = new_session
            self.timeline = new_session.timeline
            previous = self._max_reported_discontinuity_id
            self._discontinuity_id = previous + 1
            self._max_reported_discontinuity_id = self._discontinuity_id
            new_discontinuity = self._discontinuity_id
            self._session_discontinuity_bases[id(new_session)] = new_discontinuity
            self._append_status(
                "media.discontinuity",
                discontinuity_id=new_discontinuity,
                message="platform live source re-resolved",
                metadata={
                    "reason": "source_refresh",
                    "previous_discontinuity_id": previous,
                    "new_discontinuity_id": new_discontinuity,
                    "platform_resolution": new_resolved.outcome.as_dict(),
                },
            )
            self._append_started_status(
                new_resolved,
                discontinuity_id=new_discontinuity,
            )
            self._refresh_in_progress = False
            self._refresh_condition.notify_all()
        self._on_resolved_replaced(old_resolved, new_resolved)
        close_error = await self._close_resolved_suppressing(old_resolved)
        if close_error is not None:
            self._append_status(
                "media.error",
                discontinuity_id=new_discontinuity,
                message="platform replaced source cleanup failed",
                metadata={
                    "reason": "source_cleanup_failed",
                    **_cleanup_error_metadata(close_error),
                },
            )
        return True

    def _wait_for_session_readers(self, session: MediaSession | None) -> None:
        if session is None:
            return
        session_id = id(session)
        with self._state_lock:
            while (
                not self._closed
                and sum(
                    count
                    for (active_session_id, _kind), count in (
                        self._active_session_readers.items()
                    )
                    if active_session_id == session_id
                )
            ):
                self._refresh_condition.wait(timeout=0.05)

    async def _capture_inactive_old_port_backlog(
        self,
        session: MediaSession | None,
        failed_kind: str,
    ) -> None:
        if session is None:
            return
        if (
            failed_kind != "video"
            and self.video is not None
            and session.video is not None
            and not self._has_active_session_reader(session, "video")
        ):
            async for frame in self._drain_video_port(session):
                with self._state_lock:
                    self._video_backlog.append(frame)
        if (
            failed_kind != "audio"
            and self.audio is not None
            and session.audio is not None
            and not self._has_active_session_reader(session, "audio")
        ):
            async for frame in self._drain_audio_port(session):
                with self._state_lock:
                    self._audio_backlog.append(frame)

    def _has_active_session_reader(self, session: MediaSession, kind: str) -> bool:
        with self._state_lock:
            return self._active_session_readers.get((id(session), kind), 0) > 0

    async def _drain_video_port(
        self,
        session: MediaSession,
    ) -> Any:
        port = session.video
        if port is None:
            return
        try:
            async for frame in port.frames():
                yield self.rewrite_video_frame(frame, session)
        except BaseException as exc:
            if not self._eligible_port_error(exc):
                raise

    async def _drain_audio_port(
        self,
        session: MediaSession,
    ) -> Any:
        port = session.audio
        if port is None:
            return
        try:
            async for frame in port.frames():
                yield self.rewrite_audio_frame(frame, session)
        except BaseException as exc:
            if not self._eligible_port_error(exc):
                raise

    async def _close_resolved_suppressing(
        self,
        resolved: PrivatePlatformResolvedSource,
    ) -> BaseException | None:
        try:
            await resolved.aclose()
        except BaseException as exc:
            return exc
        return None

    def _wait_for_refresh(self, failed_session: MediaSession) -> bool:
        with self._state_lock:
            while (
                self._refresh_in_progress
                and failed_session is self._session
                and not self._closed
            ):
                self._refresh_condition.wait(timeout=0.05)
            if self._closed or self._refresh_failed:
                return False
            return failed_session is not self._session

    async def _drain_child_statuses(
        self,
        session: MediaSession | None,
        *,
        suppress_ended: bool = False,
    ) -> None:
        if session is None:
            return
        session_key = id(session)
        with self._state_lock:
            if session_key in self._drained_sessions:
                return
            self._drained_sessions.add(session_key)
        async for status in session.status:
            if status.event_type in {"media.started", "media.closed"}:
                continue
            if suppress_ended and status.event_type == "media.ended":
                continue
            discontinuity_id = self._project_child_discontinuity(
                session,
                status.discontinuity_id
            )
            self._append_status(
                status.event_type,
                discontinuity_id=discontinuity_id,
                start_ns=status.start_ns,
                end_ns=status.end_ns,
                message=status.message,
                metadata=dict(status.metadata),
            )

    def _project_child_discontinuity(
        self,
        session: MediaSession,
        child_discontinuity_id: int,
    ) -> int:
        with self._state_lock:
            discontinuity_id = (
                self._session_discontinuity_bases.get(id(session), 0)
                + child_discontinuity_id
            )
            self._max_reported_discontinuity_id = max(
                self._max_reported_discontinuity_id,
                discontinuity_id,
            )
            return discontinuity_id

    def _append_started_status(
        self,
        resolved: PrivatePlatformResolvedSource,
        *,
        discontinuity_id: int = 0,
    ) -> None:
        session = resolved.media_session
        self._append_status(
            "media.started",
            discontinuity_id=discontinuity_id,
            message="platform live media session opened",
            metadata={
                "adapter_id": "platform-url",
                "upstream": self._public_uri,
                "audio": session.audio is not None if session is not None else False,
                "video": session.video is not None if session is not None else False,
                "platform_resolution": resolved.outcome.as_dict(),
            },
        )

    def _append_status(
        self,
        event_type: str,
        *,
        discontinuity_id: int = 0,
        start_ns: int | None = None,
        end_ns: int | None = None,
        message: str | None = None,
        metadata: dict[str, Any] | None = None,
        terminal: bool = False,
    ) -> None:
        with self._status_condition:
            self._statuses.append(
                MediaStatus(
                    event_type=event_type,  # type: ignore[arg-type]
                    source_id=self._context.source_id,
                    timeline_id=self.timeline.timeline_id,
                    sequence=len(self._statuses),
                    discontinuity_id=discontinuity_id,
                    start_ns=start_ns,
                    end_ns=end_ns,
                    message=message,
                    metadata=dict(metadata or {}),
                )
            )
            if terminal:
                self._status_terminal = True
            self._status_condition.notify_all()

    def _next_status(self, index: int) -> MediaStatus | None:
        with self._status_condition:
            while index >= len(self._statuses) and not self._status_terminal:
                self._status_condition.wait(timeout=0.1)
            if index < len(self._statuses):
                return self._statuses[index]
            return None


class _RefreshFrameTimestampMapper:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frames: dict[int, VideoFrameTiming] = {}

    def record(self, frame: TimedVideoFrame) -> None:
        with self._lock:
            self._frames[frame.sequence] = VideoFrameTiming.from_frame(frame)

    def frame_timing(self, frame_id: int) -> VideoFrameTiming | None:
        with self._lock:
            return self._frames.get(frame_id)

    def map_frame_id(self, frame_id: int) -> VideoFrameTiming | None:
        return self.frame_timing(frame_id)


class _RefreshableVideoPort:
    timestamp_quality = "source_pts"

    def __init__(self, parent: _RefreshablePlatformMediaSession) -> None:
        self._parent = parent
        self.roboflow_reference = self.frames

    @property
    def source_id(self) -> str:
        return self._parent.source_id

    @property
    def timeline_id(self) -> str:
        return self._parent.timeline_id

    @property
    def timestamp_mapper(self) -> FrameTimestampMapper:
        return self._parent.timestamp_mapper

    @property
    def source_properties(self) -> dict[str, Any]:
        return self._parent.current_video_source_properties()

    async def frames(self) -> Any:
        while True:
            while True:
                backlog = self._parent.pop_video_backlog()
                if backlog is None:
                    break
                yield backlog
            session, port = self._parent.acquire_session_port("video")
            if port is None:
                return
            released = False
            try:
                async for frame in port.frames():
                    yield self._parent.rewrite_video_frame(frame, session)
                self._parent.release_session_port(session, "video")
                released = True
                return
            except BaseException as exc:
                self._parent.release_session_port(session, "video")
                released = True
                if await self._parent.handle_port_failure(exc, session, "video"):
                    continue
                raise exc
            finally:
                if not released:
                    self._parent.release_session_port(session, "video")


class _RefreshableAudioPort:
    def __init__(self, parent: _RefreshablePlatformMediaSession) -> None:
        self._parent = parent

    @property
    def source_id(self) -> str:
        return self._parent.source_id

    @property
    def timeline_id(self) -> str:
        return self._parent.timeline_id

    async def frames(self) -> Any:
        while True:
            while True:
                backlog = self._parent.pop_audio_backlog()
                if backlog is None:
                    break
                yield backlog
            session, port = self._parent.acquire_session_port("audio")
            if port is None:
                return
            released = False
            try:
                async for frame in port.frames():
                    yield self._parent.rewrite_audio_frame(frame, session)
                self._parent.release_session_port(session, "audio")
                released = True
                return
            except BaseException as exc:
                self._parent.release_session_port(session, "audio")
                released = True
                if await self._parent.handle_port_failure(exc, session, "audio"):
                    continue
                raise exc
            finally:
                if not released:
                    self._parent.release_session_port(session, "audio")


def _open_live_media_session(
    resolved: PrivatePlatformResolvedSource,
    *,
    context: SourceContext,
    policy: MediaSelectionPolicy,
    public_uri: str,
    media_adapter_factory: Callable[[MediaSelectionPolicy], FfmpegFanoutAdapter],
) -> MediaSession:
    if resolved.outcome.mode != "live" or resolved.direct_media_uri is None:
        resolved.close()
        raise SourceResolutionError(
            "platform source refresh did not return live media",
            code="source_refresh_failed",
        )
    try:
        return media_adapter_factory(policy).open(
            resolved.direct_media_uri,
            context,
            request_headers=resolved.request_headers,
            public_uri=public_uri,
        )
    except SourceResolutionError:
        resolved.close()
        raise
    except Exception:
        resolved.close()
        raise SourceResolutionError(
            "platform live media could not be reopened",
            code="source_refresh_failed",
        ) from None


def _cleanup_error_metadata(error: BaseException | None) -> dict[str, Any]:
    if error is None:
        return {}
    return {
        "cleanup_error_type": type(error).__name__,
        "cleanup_error": "details redacted",
    }


async def _to_thread(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    if kwargs:
        return await _to_thread(lambda: function(*args, **kwargs))
    try:
        import asyncio

        return await asyncio.to_thread(function, *args)
    except AttributeError:
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, function, *args)


def _make_default_backend(
    binary_resolver: Any = shutil.which,
) -> PlatformResolverBackend | None:
    from .yt_dlp_backend import YtDlpPlatformResolverBackend

    return YtDlpPlatformResolverBackend(binary_resolver=binary_resolver)


def _default_media_adapter(policy: MediaSelectionPolicy) -> FfmpegFanoutAdapter:
    return FfmpegFanoutAdapter(
        require_audio=policy.require_audio,
        require_video=policy.require_video,
    )


def _backend_support_checks(
    backend: PlatformResolverBackend | None,
) -> tuple[dict[str, Any], ...]:
    if backend is None:
        return ()
    support_checks = getattr(backend, "support_checks", None)
    if callable(support_checks):
        return tuple(support_checks())
    return ()


def _missing_component_actions(missing_components: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        f"Install {component} and ensure it is on PATH"
        for component in missing_components
    )


__all__ = ["PlatformUrlAdapter"]
