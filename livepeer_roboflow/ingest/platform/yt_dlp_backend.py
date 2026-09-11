"""yt-dlp platform resolver backend.

The optional ``yt_dlp`` import is deliberately lazy and confined to this
module. Core ingest can import this module without installing the platform
extra; backend availability is decided when the backend is used.
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
import shutil
from pathlib import Path
from types import ModuleType
from typing import Any, Callable
from urllib.parse import urlparse
from uuid import uuid4

from ..models import MediaSelectionPolicy, SourceResolutionError
from .models import (
    MediaCandidate,
    PlatformResolutionOutcome,
    PrivatePlatformResolvedSource,
)
from .urls import platform_for_uri

ModuleLoader = Callable[[], ModuleType]

_REQUIRED_BINARIES = ("ffmpeg", "ffprobe")
# Product-owned ceilings keep resolver operations bounded without exposing
# arbitrary yt-dlp policy fields.
_SOCKET_TIMEOUT_SECONDS = 10
_RETRIES = 2
_FRAGMENT_RETRIES = 2
_EXTRACTOR_RETRIES = 1


class YtDlpPlatformResolverBackend:
    """Resolve public platform pages through yt-dlp's Python API."""

    backend_id = "yt-dlp"

    def __init__(
        self,
        *,
        module_loader: ModuleLoader | None = None,
        binary_resolver: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._module_loader = module_loader or _import_yt_dlp
        self._binary_resolver = binary_resolver
        self._module: ModuleType | None = None
        self._load_failed = False

    @property
    def available(self) -> bool:
        return (
            self._load_module(required=False) is not None
            and not self._missing_binaries()
        )

    @property
    def version(self) -> str | None:
        module = self._load_module(required=False)
        if module is None:
            return None
        version_module = getattr(module, "version", None)
        version = getattr(version_module, "__version__", None) or getattr(
            module, "__version__", None
        )
        return str(version) if version is not None else None

    def support_checks(self) -> tuple[dict[str, Any], ...]:
        checks: list[dict[str, Any]] = []
        for binary in _REQUIRED_BINARIES:
            path = self._binary_resolver(binary)
            checks.append(
                {
                    "check": "binary",
                    "binary": binary,
                    "path": path,
                    "ok": bool(path),
                }
            )
        return tuple(checks)

    def resolve(
        self,
        uri: str,
        *,
        policy: MediaSelectionPolicy,
        session_dir: Path,
    ) -> PrivatePlatformResolvedSource:
        module = self._load_module(required=True)
        if module is None:
            raise SourceResolutionError(
                "platform resolver backend is unavailable",
                code="source_resolver_unavailable",
            )
        missing_binaries = self._missing_binaries()
        if missing_binaries:
            names = ", ".join(missing_binaries)
            raise SourceResolutionError(
                f"platform resolver support dependencies are unavailable: {names}",
                code="source_resolver_unavailable",
            ) from None
        platform = platform_for_uri(uri) or "platform"
        owned_dir = _owned_materialization_dir(session_dir)
        cleanup = _OwnedCleanup(owned_dir)

        try:
            options = _yt_dlp_options(
                policy=policy,
                owned_dir=owned_dir,
                progress_hook=_BoundedProgress(policy.max_download_bytes),
                live=policy.mode == "live",
            )
            with module.YoutubeDL(options) as ydl:
                metadata = self._extract_metadata(ydl, uri)
                if _should_resolve_live(metadata, policy):
                    if policy.mode == "live":
                        live_info = self._select_live(ydl, metadata)
                    else:
                        live_options = _yt_dlp_options(
                            policy=policy,
                            owned_dir=owned_dir,
                            progress_hook=None,
                            live=True,
                        )
                        with module.YoutubeDL(live_options) as live_ydl:
                            live_info = self._select_live(live_ydl, metadata)
                    candidate = _candidate_from_info(live_info)
                    _enforce_required_tracks(candidate, policy)
                    direct_media_uri = _live_direct_media_uri(live_info)
                    outcome = PlatformResolutionOutcome(
                        mode="live",
                        platform=platform,
                        requested_mode=policy.mode,
                        selected=candidate,
                        metadata=_public_metadata_from_info(live_info),
                    )
                    return PrivatePlatformResolvedSource(
                        outcome=outcome,
                        direct_media_uri=direct_media_uri,
                        request_headers=_private_headers_from_info(live_info),
                        close_callback=cleanup.close,
                    )
                _enforce_finite_mode(metadata, policy)
                if not policy.allow_download:
                    raise SourceResolutionError(
                        "finite platform materialization requires downloads to be allowed",
                        code="source_open_failed",
                    )
                _enforce_duration_bound(metadata, policy)
                downloaded = self._download(ydl, metadata)
            _enforce_finite_mode(downloaded, policy)
            _enforce_duration_bound(downloaded, policy)
            candidate = _candidate_from_info(downloaded)
            _enforce_required_tracks(candidate, policy)
            artifact = _materialized_artifact(downloaded, owned_dir)
            _enforce_post_download_size_bound(artifact, policy)
            outcome = PlatformResolutionOutcome(
                mode="finite",
                platform=platform,
                requested_mode=policy.mode,
                selected=candidate,
                metadata=_public_metadata_from_info(downloaded),
            )
            return PrivatePlatformResolvedSource(
                outcome=outcome,
                local_artifact_path=artifact,
                close_callback=cleanup.close,
            )
        except SourceResolutionError:
            cleanup.close()
            raise
        except _DownloadLimitExceeded:
            cleanup.close()
            raise SourceResolutionError(
                "platform source download limit was exceeded",
                code="source_download_limit_exceeded",
            ) from None
        except Exception:
            cleanup.close()
            raise SourceResolutionError(
                "platform source resolution failed",
                code="source_resolution_failed",
            ) from None

    def _extract_metadata(
        self,
        ydl: Any,
        uri: str,
    ) -> dict[str, Any]:
        info = ydl.extract_info(uri, download=False, process=False)
        if not isinstance(info, dict):
            raise SourceResolutionError(
                "platform source metadata could not be resolved",
                code="source_resolution_failed",
            )
        if "entries" in info:
            raise SourceResolutionError(
                "platform playlists are not supported",
                code="source_resolution_failed",
            )
        return info

    def _download(
        self,
        ydl: Any,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        process_ie_result = getattr(ydl, "process_ie_result", None)
        if not callable(process_ie_result):
            raise SourceResolutionError(
                "platform resolver backend embedding API is unavailable",
                code="source_resolver_unavailable",
            )
        info = process_ie_result(metadata, download=True)
        if not isinstance(info, dict):
            raise SourceResolutionError(
                "platform source could not be materialized",
                code="source_open_failed",
            )
        return info

    def _select_live(
        self,
        ydl: Any,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        process_ie_result = getattr(ydl, "process_ie_result", None)
        if not callable(process_ie_result):
            raise SourceResolutionError(
                "platform resolver backend embedding API is unavailable",
                code="source_resolver_unavailable",
            )
        try:
            info = process_ie_result(metadata, download=False)
        except SourceResolutionError:
            raise
        except Exception as exc:
            if _is_no_compatible_rendition_error(exc):
                raise SourceResolutionError(
                    "platform live source has no compatible rendition",
                    code="source_no_compatible_rendition",
                ) from None
            raise SourceResolutionError(
                "platform live source resolution failed",
                code="source_resolution_failed",
            ) from None
        if not isinstance(info, dict):
            raise SourceResolutionError(
                "platform live source could not be selected",
                code="source_no_compatible_rendition",
            )
        _enforce_single_combined_live_rendition(info)
        return info

    def _load_module(self, *, required: bool) -> ModuleType | None:
        if self._module is not None:
            return self._module
        if self._load_failed and not required:
            return None
        try:
            self._module = self._module_loader()
        except ModuleNotFoundError:
            self._load_failed = True
            if required:
                raise SourceResolutionError(
                    "platform resolver backend is unavailable",
                    code="source_resolver_unavailable",
                ) from None
            return None
        _disable_ambient_plugins(self._module)
        return self._module

    def _missing_binaries(self) -> tuple[str, ...]:
        return tuple(
            binary for binary in _REQUIRED_BINARIES if not self._binary_resolver(binary)
        )


@dataclass
class _OwnedCleanup:
    path: Path
    closed: bool = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        shutil.rmtree(self.path, ignore_errors=True)
        try:
            self.path.parent.rmdir()
        except OSError:
            pass


class _DownloadLimitExceeded(RuntimeError):
    pass


class _BoundedProgress:
    def __init__(self, max_bytes: int | None) -> None:
        self._max_bytes = max_bytes
        self._downloaded_by_key: dict[str, int] = {}

    def __call__(self, status: dict[str, Any]) -> None:
        if self._max_bytes is None:
            return
        total = _positive_int(status.get("total_bytes"))
        downloaded = _positive_int(status.get("downloaded_bytes"))
        if total is not None and total > self._max_bytes:
            raise _DownloadLimitExceeded
        if downloaded is not None and downloaded > self._max_bytes:
            raise _DownloadLimitExceeded
        if downloaded is not None:
            key = _progress_key(status)
            previous = self._downloaded_by_key.get(key, 0)
            if downloaded > previous:
                self._downloaded_by_key[key] = downloaded
            if sum(self._downloaded_by_key.values()) > self._max_bytes:
                raise _DownloadLimitExceeded


def _progress_key(status: dict[str, Any]) -> str:
    for key in ("filename", "tmpfilename"):
        value = status.get(key)
        if isinstance(value, str) and value.strip():
            return value
    info = status.get("info_dict")
    if isinstance(info, dict):
        media_id = info.get("id")
        if isinstance(media_id, str) and media_id.strip():
            return media_id
    return "download"


class _SanitizedLogger:
    def debug(self, message: str) -> None:
        del message

    def info(self, message: str) -> None:
        del message

    def warning(self, message: str) -> None:
        del message

    def error(self, message: str) -> None:
        del message


def _import_yt_dlp() -> ModuleType:
    return importlib.import_module("yt_dlp")


def _disable_ambient_plugins(module: ModuleType) -> None:
    # yt-dlp plugin dirs are process-global. We intentionally clear them for the
    # process so embedded resolution ignores ambient user plugins.
    globals_module = getattr(module, "globals", None)
    plugin_dirs = getattr(globals_module, "plugin_dirs", None)
    if hasattr(plugin_dirs, "value"):
        plugin_dirs.value = []


def _owned_materialization_dir(session_dir: Path) -> Path:
    root = Path(session_dir).resolve()
    owned_dir = root / "platform" / f"yt-dlp-{uuid4().hex}"
    owned_dir.mkdir(parents=True, exist_ok=False)
    return owned_dir


def _yt_dlp_options(
    *,
    policy: MediaSelectionPolicy,
    owned_dir: Path,
    progress_hook: Callable[[dict[str, Any]], None] | None,
    live: bool = False,
) -> dict[str, Any]:
    hooks = [progress_hook] if progress_hook is not None else []
    return {
        "cachedir": False,
        "continuedl": False,
        "extractor_retries": _EXTRACTOR_RETRIES,
        "format": _format_selector(policy, live=live),
        "fragment_retries": _FRAGMENT_RETRIES,
        "geo_bypass": False,
        "ignoreconfig": True,
        "logger": _SanitizedLogger(),
        "max_filesize": policy.max_download_bytes,
        "merge_output_format": "mp4",
        "no_color": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "outtmpl": {"default": str(owned_dir / "%(id).80s.%(ext)s")},
        "overwrites": True,
        "paths": {"home": str(owned_dir), "temp": str(owned_dir)},
        "progress_hooks": hooks,
        "quiet": True,
        "restrictfilenames": True,
        "retries": _RETRIES,
        "socket_timeout": _SOCKET_TIMEOUT_SECONDS,
        "updatetime": False,
        "warn_when_outdated": False,
        "writeannotations": False,
        "writeautomaticsub": False,
        "writedescription": False,
        "writeinfojson": False,
        "writesubtitles": False,
        "writethumbnail": False,
    }


def _format_selector(policy: MediaSelectionPolicy, *, live: bool = False) -> str:
    height = (
        f"[height<={policy.max_height}]"
        if policy.max_height is not None and policy.max_height > 0
        else ""
    )
    if live:
        if policy.require_video and policy.require_audio:
            return f"best{height}[vcodec!=none][acodec!=none]"
        if policy.require_video:
            return f"best{height}[vcodec!=none]"
        if policy.require_audio:
            return "best[acodec!=none]"
        return f"best{height}" if height else "best"
    if policy.require_video and policy.require_audio:
        return f"bestvideo{height}+bestaudio/best{height}"
    if policy.require_video:
        return f"bestvideo{height}/best{height}"
    if policy.require_audio:
        return "bestaudio/best"
    return f"best{height}" if height else "best"


def _enforce_finite_mode(
    info: dict[str, Any],
    policy: MediaSelectionPolicy,
) -> None:
    state = _classify_live_state(info)
    if state == "contradictory":
        raise SourceResolutionError(
            "platform source live/finite status is contradictory",
            code="source_resolution_failed",
        )
    if state == "live":
        raise SourceResolutionError(
            "platform source is live; open it as a media session",
            code="source_open_failed",
        )
    if policy.mode == "finite":
        return
    if state == "finite":
        return
    raise SourceResolutionError(
        "platform source live/finite status could not be resolved",
        code="source_resolution_failed",
    )


def _should_resolve_live(
    info: dict[str, Any],
    policy: MediaSelectionPolicy,
) -> bool:
    state = _classify_live_state(info)
    if state == "contradictory":
        raise SourceResolutionError(
            "platform source live/finite status is contradictory",
            code="source_resolution_failed",
        )
    if policy.mode == "finite":
        return False
    if policy.mode == "live":
        if state == "live":
            return True
        raise SourceResolutionError(
            "platform source is not an active live media source",
            code="source_resolution_failed",
        )
    if state == "live":
        return True
    if state == "finite":
        return False
    raise SourceResolutionError(
        "platform source live/finite status could not be resolved",
        code="source_resolution_failed",
    )


def _classify_live_state(info: dict[str, Any]) -> str | None:
    live_status = str(info.get("live_status") or "").lower()
    is_live = info.get("is_live")
    live_status_state: str | None = None
    if live_status in {"is_live", "is_upcoming"}:
        live_status_state = "live"
    elif live_status in {"not_live", "was_live", "post_live"}:
        live_status_state = "finite"

    is_live_state: str | None = None
    if is_live is True:
        is_live_state = "live"
    elif is_live is False:
        is_live_state = "finite"

    states = {state for state in (live_status_state, is_live_state) if state is not None}
    if len(states) > 1:
        return "contradictory"
    return states.pop() if states else None


def _enforce_single_combined_live_rendition(info: dict[str, Any]) -> None:
    selected = _selected_format_dicts(info)
    if len(selected) > 1:
        raise SourceResolutionError(
            "platform live source selected separate audio/video renditions",
            code="source_no_compatible_rendition",
        )


def _enforce_duration_bound(
    info: dict[str, Any],
    policy: MediaSelectionPolicy,
) -> None:
    if policy.max_duration_seconds is None:
        return
    duration = _duration_seconds(info)
    if duration is None or duration > policy.max_duration_seconds:
        raise SourceResolutionError(
            "platform source duration exceeds the requested limit",
            code="source_download_limit_exceeded",
        )


def _enforce_post_download_size_bound(
    artifact: Path,
    policy: MediaSelectionPolicy,
) -> None:
    if policy.max_download_bytes is None:
        return
    try:
        size = artifact.stat().st_size
    except OSError:
        raise SourceResolutionError(
            "platform source materialization could not be verified",
            code="source_download_limit_exceeded",
        ) from None
    if size > policy.max_download_bytes:
        raise SourceResolutionError(
            "platform source download exceeded the requested limit",
            code="source_download_limit_exceeded",
        )


def _enforce_required_tracks(
    candidate: MediaCandidate,
    policy: MediaSelectionPolicy,
) -> None:
    if policy.require_video and not candidate.has_video:
        raise SourceResolutionError(
            "platform source has no compatible video rendition",
            code="source_no_compatible_rendition",
        )
    if policy.require_audio and not candidate.has_audio:
        raise SourceResolutionError(
            "platform source has no compatible audio rendition",
            code="source_no_compatible_rendition",
        )


def _candidate_from_info(info: dict[str, Any]) -> MediaCandidate:
    selected = _selected_format_dicts(info)
    if selected:
        first = selected[0]
        width = _first_int(selected, "width")
        height = _first_int(selected, "height")
        has_video = any(_has_video(item) for item in selected)
        has_audio = any(_has_audio(item) for item in selected)
        protocol = str(first.get("protocol") or info.get("protocol") or "unknown")
        container = _first_text(selected, "ext") or _text(info.get("ext"))
    else:
        width = _positive_int(info.get("width"))
        height = _positive_int(info.get("height"))
        has_video = _has_video(info)
        has_audio = _has_audio(info)
        protocol = str(info.get("protocol") or "unknown")
        container = _text(info.get("ext"))
    return MediaCandidate(
        candidate_id="selected-1",
        protocol=protocol,
        container=container,
        width=width,
        height=height,
        has_video=has_video,
        has_audio=has_audio,
    )


def _live_direct_media_uri(info: dict[str, Any]) -> str:
    selected = _selected_format_dicts(info)
    source = selected[0] if selected else info
    uri = _text(source.get("url"))
    if uri is None:
        raise SourceResolutionError(
            "platform live source did not expose a direct media URI",
            code="source_no_compatible_rendition",
        )
    parsed = urlparse(uri)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise SourceResolutionError(
            "platform live source did not expose an HTTP(S) media URI",
            code="source_no_compatible_rendition",
        )
    return uri


def _private_headers_from_info(info: dict[str, Any]) -> dict[str, str]:
    selected = _selected_format_dicts(info)
    sources = [info, selected[0]] if selected else [info]
    headers: dict[str, str] = {}
    for source in sources:
        raw_headers = source.get("http_headers")
        if not isinstance(raw_headers, dict):
            continue
        for name, value in raw_headers.items():
            if not isinstance(name, str) or value is None:
                continue
            text_value = str(value)
            if _invalid_header_field(name, text_value):
                raise SourceResolutionError(
                    "platform live source returned invalid request headers",
                    code="source_resolution_failed",
                )
            headers[name] = text_value
    return headers


def _invalid_header_field(name: str, value: str) -> bool:
    return (
        not name.strip()
        or ":" in name
        or "\r" in name
        or "\n" in name
        or "\r" in value
        or "\n" in value
    )


def _selected_format_dicts(info: dict[str, Any]) -> list[dict[str, Any]]:
    return _list_dicts(info.get("requested_downloads")) or _list_dicts(
        info.get("requested_formats")
    )


def _public_metadata_from_info(info: dict[str, Any]) -> dict[str, Any]:
    duration = _duration_seconds(info)
    metadata: dict[str, Any] = {
        "title": _text(info.get("title")),
        "channel": _text(info.get("channel")),
        "uploader": _text(info.get("uploader")),
        "is_live": info.get("is_live") if isinstance(info.get("is_live"), bool) else None,
        "live_status": _text(info.get("live_status")),
    }
    if duration is not None:
        metadata["duration_seconds"] = duration
    return {key: value for key, value in metadata.items() if value is not None}


def _artifact_path_from_info(info: Any, owned_dir: Path) -> Path | None:
    if not isinstance(info, dict):
        return None
    for key in ("filepath", "_filename", "filename"):
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            return Path(value)
    for item in _list_dicts(info.get("requested_downloads")):
        value = item.get("filepath") or item.get("_filename") or item.get("filename")
        if isinstance(value, str) and value.strip():
            path = Path(value)
            if path.exists() and _is_relative_to(path.resolve(), owned_dir.resolve()):
                return path
    return None


def _materialized_artifact(info: dict[str, Any], owned_dir: Path) -> Path:
    path = _artifact_path_from_info(info, owned_dir) or _single_materialized_file(
        owned_dir
    )
    if path is None:
        raise SourceResolutionError(
            "platform source could not be materialized",
            code="source_open_failed",
        )
    path = path.resolve()
    if not _is_relative_to(path, owned_dir.resolve()):
        raise SourceResolutionError(
            "platform source escaped the session directory",
            code="source_open_failed",
        )
    if not path.is_file():
        raise SourceResolutionError(
            "platform source materialization did not produce a file",
            code="source_open_failed",
        )
    return path


def _single_materialized_file(owned_dir: Path) -> Path | None:
    ignored_suffixes = (".part", ".temp", ".tmp", ".ytdl")
    files = [
        path
        for path in owned_dir.rglob("*")
        if path.is_file() and not path.name.endswith(ignored_suffixes)
    ]
    if len(files) != 1:
        return None
    return files[0]


def _duration_seconds(info: dict[str, Any]) -> float | None:
    value = info.get("duration")
    if isinstance(value, (int, float)) and value >= 0:
        return float(value)
    return None


def _list_dicts(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _is_no_compatible_rendition_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    no_format_fragments = (
        "requested format is not available",
        "no video formats found",
        "no audio formats found",
        "no compatible formats",
        "format is not available",
    )
    return any(fragment in message for fragment in no_format_fragments)


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value >= 0 and value.is_integer():
        return int(value)
    return None


def _first_int(items: list[dict[str, Any]], key: str) -> int | None:
    for item in items:
        value = _positive_int(item.get(key))
        if value is not None:
            return value
    return None


def _first_text(items: list[dict[str, Any]], key: str) -> str | None:
    for item in items:
        value = _text(item.get(key))
        if value is not None:
            return value
    return None


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _has_video(info: dict[str, Any]) -> bool:
    codec = info.get("vcodec")
    return codec is not None and str(codec).lower() != "none"


def _has_audio(info: dict[str, Any]) -> bool:
    codec = info.get("acodec")
    return codec is not None and str(codec).lower() != "none"


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True

__all__ = ["YtDlpPlatformResolverBackend"]
