"""Stable public source-resolution error guidance."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from .models import SourceResolutionError

SOURCE_ERROR_CODES = frozenset(
    {
        "source_resolver_unavailable",
        "source_unsupported",
        "source_access_denied",
        "source_drm_unsupported",
        "source_resolution_failed",
        "source_no_compatible_rendition",
        "source_download_limit_exceeded",
        "source_refresh_failed",
        "source_open_failed",
    }
)


def source_error_code(exc: BaseException) -> str:
    if isinstance(exc, SourceResolutionError):
        code = str(exc.code or "source_resolution_failed")
        return code if code in SOURCE_ERROR_CODES else "source_resolution_failed"
    return "source_resolution_failed"


def source_error_code_from_preflight(
    preflight: Sequence[Mapping[str, Any]],
) -> str:
    for row in preflight:
        code = row.get("error_code")
        if code:
            code_text = str(code)
            return (
                code_text if code_text in SOURCE_ERROR_CODES else "source_resolution_failed"
            )
    return "source_unsupported" if not preflight else "source_resolution_failed"


def source_error_suggested_fix(
    code: str | None,
    *,
    actions: Sequence[Any] = (),
    materialize: bool = False,
    fallback: str = "Run doctor with the same URI and install the reported requirements.",
) -> str:
    explicit = "; ".join(dict.fromkeys(str(action) for action in actions if action))
    if explicit:
        return explicit
    code_text = str(code or "source_resolution_failed")
    if materialize and code_text in {"source_open_failed", "source_resolution_failed"}:
        return (
            "Use resolve-source --materialize only for finite platform media; "
            "use the live-media application for live platform sources."
        )
    if code_text == "source_resolver_unavailable":
        return "Install the platform extra: roboflow-livepeer-blocks[platform]"
    if code_text == "source_unsupported":
        return "Use a supported direct media URI, local file, YouTube URL, or Twitch URL."
    if code_text == "source_no_compatible_rendition":
        return (
            "Choose a source with one rendition containing the required audio/video "
            "tracks. For V1 live platform pages, use Twitch live or another "
            "combined-rendition live source; YouTube live pages that expose only "
            "separate audio/video renditions are a documented V1 limitation."
        )
    if code_text == "source_download_limit_exceeded":
        return (
            "Use a smaller finite source or raise --max-download-bytes/"
            "--max-duration-seconds for explicit materialization."
        )
    if code_text == "source_access_denied":
        return "Use public media that this process is authorized to access."
    if code_text == "source_drm_unsupported":
        return "Use media that does not require protected playback."
    if code_text == "source_refresh_failed":
        return "Restart the live-media application so the platform source can be resolved again."
    if code_text == "source_open_failed":
        return "Run doctor with the same URI and verify local media support dependencies."
    return fallback


def normalize_source_error_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    raw_code = normalized.pop("code", None) or normalized.get("error_code")
    if raw_code is None:
        return normalized
    code = str(raw_code)
    if code not in SOURCE_ERROR_CODES:
        return normalized
    normalized["error_code"] = code
    normalized.setdefault("suggested_fix", source_error_suggested_fix(code))
    return normalized


__all__ = [
    "SOURCE_ERROR_CODES",
    "normalize_source_error_payload",
    "source_error_code",
    "source_error_code_from_preflight",
    "source_error_suggested_fix",
]
