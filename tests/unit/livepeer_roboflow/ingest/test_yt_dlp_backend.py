from __future__ import annotations

import ast
import json
import traceback
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from livepeer_roboflow.ingest import MediaSelectionPolicy, SourceResolutionError
from livepeer_roboflow.ingest.platform.adapter import PlatformUrlAdapter
from livepeer_roboflow.ingest.platform.yt_dlp_backend import (
    YtDlpPlatformResolverBackend,
)
from tests.support.paths import repo_root


class FakeYtDlpModule(ModuleType):
    def __init__(
        self,
        *,
        metadata: dict[str, Any],
        download_info: dict[str, Any] | None = None,
        failure: Exception | None = None,
        process_failure: Exception | None = None,
        progress_statuses: list[dict[str, Any]] | None = None,
        artifact_bytes: bytes = b"fake-media",
    ) -> None:
        super().__init__("yt_dlp")
        self.version = SimpleNamespace(__version__="2026.8.19")
        self.metadata = metadata
        self.download_info = download_info
        self.failure = failure
        self.process_failure = process_failure
        self.progress_statuses = progress_statuses or []
        self.artifact_bytes = artifact_bytes
        self.options: list[dict[str, Any]] = []
        self.extract_calls: list[tuple[str, bool, bool | None]] = []
        self.process_calls: list[tuple[bool]] = []
        self.globals = SimpleNamespace(
            plugin_dirs=SimpleNamespace(value=["ambient-plugin-dir"])
        )

        module = self

        class YoutubeDL:
            def __init__(self, options: dict[str, Any]) -> None:
                self.options = options
                module.options.append(options)

            def __enter__(self) -> "YoutubeDL":
                return self

            def __exit__(self, *_: Any) -> None:
                return None

            def extract_info(
                self,
                uri: str,
                *,
                download: bool = False,
                process: bool | None = None,
                **_kwargs: Any,
            ) -> dict[str, Any]:
                module.extract_calls.append((uri, download, process))
                if module.failure is not None:
                    raise module.failure
                assert download is False
                return dict(module.metadata)

            def process_ie_result(
                self,
                info: dict[str, Any],
                *,
                download: bool = False,
                **_kwargs: Any,
            ) -> dict[str, Any]:
                module.process_calls.append((download,))
                if module.failure is not None:
                    raise module.failure
                if module.process_failure is not None:
                    raise module.process_failure
                for hook in self.options.get("progress_hooks", []):
                    for status in module.progress_statuses:
                        hook(dict(status))
                result = dict(module.download_info or info)
                if not download:
                    return result
                owned_dir = Path(self.options["paths"]["home"])
                owned_dir.mkdir(parents=True, exist_ok=True)
                artifact = owned_dir / "resolved.mp4"
                artifact.write_bytes(module.artifact_bytes)
                result["filepath"] = str(artifact)
                return result

        self.YoutubeDL = YoutubeDL


def finite_info(**overrides: Any) -> dict[str, Any]:
    info: dict[str, Any] = {
        "id": "public-video",
        "title": "Public title",
        "duration": 42,
        "is_live": False,
        "live_status": "not_live",
        "protocol": "https",
        "ext": "mp4",
        "width": 1280,
        "height": 720,
        "vcodec": "h264",
        "acodec": "aac",
    }
    info.update(overrides)
    return info


def live_info(**overrides: Any) -> dict[str, Any]:
    info: dict[str, Any] = {
        "id": "public-live",
        "title": "Public live title",
        "duration": None,
        "is_live": True,
        "live_status": "is_live",
        "protocol": "m3u8_native",
        "ext": "mp4",
        "width": 1280,
        "height": 720,
        "vcodec": "h264",
        "acodec": "aac",
        "url": "https://cdn.example/live/index.m3u8?token=backend-secret",
        "http_headers": {
            "Authorization": "Bearer backend-secret",
            "User-Agent": "livepeer-test",
        },
    }
    info.update(overrides)
    return info


def backend_for(module: FakeYtDlpModule) -> YtDlpPlatformResolverBackend:
    return YtDlpPlatformResolverBackend(
        module_loader=lambda: module,
        binary_resolver=lambda binary: f"/usr/bin/{binary}",
    )


def test_backend_uses_product_owned_python_api_options(tmp_path: Path) -> None:
    module = FakeYtDlpModule(metadata=finite_info())
    backend = backend_for(module)
    policy = MediaSelectionPolicy(
        mode="finite",
        require_video=True,
        require_audio=True,
        max_height=720,
        max_download_bytes=10_000,
        max_duration_seconds=60,
    )

    resolved = backend.resolve(
        "https://www.youtube.com/watch?v=public-video&token=query-secret",
        policy=policy,
        session_dir=tmp_path,
    )

    assert backend.available is True
    assert backend.version == "2026.8.19"
    assert module.extract_calls == [
        (
            "https://www.youtube.com/watch?v=public-video&token=query-secret",
            False,
            False,
        )
    ]
    assert module.process_calls == [(True,)]
    assert module.globals.plugin_dirs.value == []
    assert len(module.options) == 1
    options = module.options[0]
    assert options["ignoreconfig"] is True
    assert options["quiet"] is True
    assert options["noprogress"] is True
    assert options["no_color"] is True
    assert options["no_warnings"] is True
    assert options["noplaylist"] is True
    assert options["cachedir"] is False
    assert options["warn_when_outdated"] is False
    assert options["geo_bypass"] is False
    assert "geo_bypass_country" not in options
    assert "geo_bypass_ip_block" not in options
    assert options["socket_timeout"] == 10
    assert options["retries"] == 2
    assert options["fragment_retries"] == 2
    assert options["extractor_retries"] == 1
    assert options["max_filesize"] == 10_000
    assert options["format"] == "bestvideo[height<=720]+bestaudio/best[height<=720]"
    assert options["writethumbnail"] is False
    assert options["writesubtitles"] is False
    assert options["writeinfojson"] is False
    assert Path(options["paths"]["home"]).is_relative_to(tmp_path.resolve())
    assert Path(options["paths"]["temp"]).is_relative_to(tmp_path.resolve())
    assert len(options["progress_hooks"]) == 1

    assert resolved.local_artifact_path is not None
    assert resolved.local_artifact_path.is_file()
    projection = resolved.outcome.as_dict()
    encoded = json.dumps(projection, sort_keys=True)
    assert projection["selected"]["candidate_id"] == "selected-1"
    assert projection["metadata"]["title"] == "Public title"
    assert "query-secret" not in encoded
    resolved.close()
    resolved.close()
    assert not resolved.local_artifact_path.exists()


def test_backend_candidate_uses_downloaded_result_without_second_extraction(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=finite_info(width=1920, height=1080, ext="webm"),
        download_info=finite_info(width=640, height=360, ext="mp4"),
    )
    backend = backend_for(module)

    resolved = backend.resolve(
        "https://www.youtube.com/watch?v=public-video",
        policy=MediaSelectionPolicy(mode="finite"),
        session_dir=tmp_path,
    )

    assert module.extract_calls == [
        ("https://www.youtube.com/watch?v=public-video", False, False)
    ]
    assert module.process_calls == [(True,)]
    projection = resolved.outcome.as_dict()
    assert projection["selected"]["width"] == 640
    assert projection["selected"]["height"] == 360
    assert projection["selected"]["container"] == "mp4"
    resolved.close()


def test_backend_materialization_cleanup_is_driven_by_adapter_stop(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(metadata=finite_info())
    adapter = PlatformUrlAdapter(backend_for(module))
    context = SimpleNamespace(
        source_policy=MediaSelectionPolicy(mode="finite"),
        session_dir=tmp_path,
        timebase={},
    )

    plan = adapter.start("https://www.youtube.com/watch?v=public-video", context)
    artifact = Path(str(plan.video_uri))

    assert artifact.is_file()
    adapter.stop()
    adapter.stop()
    assert not artifact.exists()


@pytest.mark.parametrize(
    ("policy", "metadata"),
    [
        (
            MediaSelectionPolicy(mode="finite", max_duration_seconds=60),
            finite_info(duration=None),
        ),
        (
            MediaSelectionPolicy(mode="finite", max_duration_seconds=60),
            finite_info(duration=61),
        ),
    ],
)
def test_backend_bounds_fail_closed_before_download(
    tmp_path: Path,
    policy: MediaSelectionPolicy,
    metadata: dict[str, Any],
) -> None:
    module = FakeYtDlpModule(metadata=metadata)
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=policy,
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_download_limit_exceeded"
    assert module.extract_calls == [
        ("https://www.youtube.com/watch?v=public-video", False, False)
    ]
    assert module.process_calls == []
    assert not list(tmp_path.rglob("resolved.mp4"))


def test_backend_bounded_materialization_does_not_require_unprocessed_filesize(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(metadata=finite_info())
    backend = backend_for(module)

    resolved = backend.resolve(
        "https://www.youtube.com/watch?v=public-video",
        policy=MediaSelectionPolicy(mode="finite", max_download_bytes=100),
        session_dir=tmp_path,
    )

    assert module.process_calls == [(True,)]
    assert resolved.local_artifact_path is not None
    assert resolved.local_artifact_path.read_bytes() == b"fake-media"
    resolved.close()


def test_backend_progress_hook_fails_closed_and_cleans_partial(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=finite_info(),
        progress_statuses=[{"downloaded_bytes": 101, "total_bytes": None}],
    )
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="finite", max_download_bytes=100),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_download_limit_exceeded"
    assert not any(tmp_path.iterdir())


def test_backend_progress_hook_enforces_cumulative_multifile_cap(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=finite_info(),
        progress_statuses=[
            {"filename": "video.f137.mp4", "downloaded_bytes": 60, "total_bytes": 60},
            {"filename": "audio.f140.m4a", "downloaded_bytes": 50, "total_bytes": 50},
        ],
    )
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="finite", max_download_bytes=100),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_download_limit_exceeded"
    assert not any(tmp_path.iterdir())


def test_backend_post_download_size_verification_fails_closed_and_cleans_artifact(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=finite_info(),
        artifact_bytes=b"x" * 101,
    )
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="finite", max_download_bytes=100),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_download_limit_exceeded"
    assert module.process_calls == [(True,)]
    assert not any(tmp_path.iterdir())


def test_backend_rejects_missing_required_tracks(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(metadata=finite_info(acodec="none"))
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="finite", require_audio=True),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_no_compatible_rendition"


def test_backend_live_resolution_returns_private_combined_uri_and_headers(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(metadata=live_info())
    backend = backend_for(module)
    policy = MediaSelectionPolicy(mode="live", require_video=True, require_audio=True)

    resolved = backend.resolve(
        "https://www.twitch.tv/channel?token=caller-secret",
        policy=policy,
        session_dir=tmp_path,
    )

    assert module.extract_calls == [
        ("https://www.twitch.tv/channel?token=caller-secret", False, False)
    ]
    assert module.process_calls == [(False,)]
    assert len(module.options) == 1
    assert module.options[0]["format"] == "best[vcodec!=none][acodec!=none]"
    assert resolved.local_artifact_path is None
    assert resolved.direct_media_uri == (
        "https://cdn.example/live/index.m3u8?token=backend-secret"
    )
    assert resolved.request_headers == {
        "Authorization": "Bearer backend-secret",
        "User-Agent": "livepeer-test",
    }
    projection = resolved.outcome.as_dict()
    encoded = json.dumps(projection, sort_keys=True)
    assert projection["mode"] == "live"
    assert projection["selected"]["has_video"] is True
    assert projection["selected"]["has_audio"] is True
    assert projection["metadata"]["title"] == "Public live title"
    for forbidden in (
        "Authorization",
        "Bearer",
        "backend-secret",
        "token=",
        "http_headers",
        "url",
    ):
        assert forbidden not in encoded
    resolved.close()
    assert not any(tmp_path.iterdir())


def test_backend_finite_mode_refuses_live_before_rendition_selection(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(metadata=live_info())
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.twitch.tv/channel?token=caller-secret",
            policy=MediaSelectionPolicy(mode="finite", require_video=True),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_open_failed"
    assert module.extract_calls == [
        ("https://www.twitch.tv/channel?token=caller-secret", False, False)
    ]
    assert module.process_calls == []
    assert not any(tmp_path.iterdir())
    encoded = "".join(
        traceback.format_exception(exc_info.type, exc_info.value, exc_info.tb)
    )
    for forbidden in (
        "https://cdn.example/live",
        "backend-secret",
        "Authorization",
        "User-Agent",
    ):
        assert forbidden not in encoded


def test_backend_live_auto_uses_combined_selector_after_one_metadata_extraction(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(metadata=live_info())
    backend = backend_for(module)

    resolved = backend.resolve(
        "https://www.youtube.com/live/public-live",
        policy=MediaSelectionPolicy(mode="auto", require_audio=True),
        session_dir=tmp_path,
    )

    assert module.extract_calls == [
        ("https://www.youtube.com/live/public-live", False, False)
    ]
    assert module.process_calls == [(False,)]
    assert [options["format"] for options in module.options] == [
        "bestvideo+bestaudio/best",
        "best[vcodec!=none][acodec!=none]",
    ]
    assert resolved.outcome.mode == "live"
    resolved.close()


@pytest.mark.parametrize(
    "selected",
    [
        {
            "requested_formats": [
                live_info(url="https://cdn.example/video.m3u8", acodec="none"),
                live_info(url="https://cdn.example/audio.m3u8", vcodec="none"),
            ]
        },
        {"url": "rtmp://cdn.example/live", "protocol": "rtmp"},
        {"url": None},
        {"acodec": "none"},
    ],
)
def test_backend_live_requires_one_combined_http_rendition_with_required_tracks(
    tmp_path: Path,
    selected: dict[str, Any],
) -> None:
    module = FakeYtDlpModule(metadata=live_info(), download_info=live_info(**selected))
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.twitch.tv/channel",
            policy=MediaSelectionPolicy(mode="live", require_audio=True),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_no_compatible_rendition"
    assert not any(tmp_path.iterdir())


def test_backend_live_process_format_failure_maps_to_no_compatible_rendition(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=live_info(),
        process_failure=RuntimeError(
            "Requested format is not available for https://cdn.example/live/sig/backend-secret/index.m3u8"
        ),
    )
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.twitch.tv/channel",
            policy=MediaSelectionPolicy(mode="live", require_audio=True),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_no_compatible_rendition"
    formatted = "".join(
        traceback.format_exception(exc_info.type, exc_info.value, exc_info.tb)
    )
    assert "backend-secret" not in str(exc_info.value)
    assert "backend-secret" not in formatted
    assert module.process_calls == [(False,)]
    assert not any(tmp_path.iterdir())


def test_backend_live_process_generic_failure_maps_to_resolution_failed(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=live_info(),
        process_failure=RuntimeError(
            "temporary extractor failure Authorization Bearer backend-secret"
        ),
    )
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.twitch.tv/channel",
            policy=MediaSelectionPolicy(mode="live", require_audio=True),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_resolution_failed"
    formatted = "".join(
        traceback.format_exception(exc_info.type, exc_info.value, exc_info.tb)
    )
    assert "backend-secret" not in str(exc_info.value)
    assert "backend-secret" not in formatted
    assert module.process_calls == [(False,)]
    assert not any(tmp_path.iterdir())


def test_backend_ambiguous_auto_fails_closed(
    tmp_path: Path,
) -> None:
    ambiguous = backend_for(
        FakeYtDlpModule(
            metadata=finite_info(is_live=None, live_status=None, duration=None)
        )
    )
    with pytest.raises(SourceResolutionError) as auto_exc:
        ambiguous.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="auto"),
            session_dir=tmp_path,
        )
    assert auto_exc.value.code == "source_resolution_failed"

    absent_status = backend_for(
        FakeYtDlpModule(
            metadata=finite_info(is_live=None, live_status=None, duration=42)
        )
    )
    with pytest.raises(SourceResolutionError) as absent_exc:
        absent_status.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="auto"),
            session_dir=tmp_path,
        )
    assert absent_exc.value.code == "source_resolution_failed"

    contradictory = backend_for(
        FakeYtDlpModule(metadata=finite_info(is_live=True, live_status="not_live"))
    )
    with pytest.raises(SourceResolutionError) as contradictory_exc:
        contradictory.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="auto"),
            session_dir=tmp_path,
        )
    assert contradictory_exc.value.code == "source_resolution_failed"


def test_backend_missing_optional_dependency_reports_unavailable() -> None:
    backend = YtDlpPlatformResolverBackend(
        module_loader=lambda: (_ for _ in ()).throw(ModuleNotFoundError("yt_dlp"))
    )

    assert backend.available is False
    assert backend.version is None
    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="finite"),
            session_dir=Path("/tmp/not-used"),
        )
    assert exc_info.value.code == "source_resolver_unavailable"


def test_backend_missing_required_binaries_reports_unavailable(tmp_path: Path) -> None:
    module = FakeYtDlpModule(metadata=finite_info())
    backend = YtDlpPlatformResolverBackend(
        module_loader=lambda: module,
        binary_resolver=lambda _binary: None,
    )

    assert backend.available is False
    assert [check["ok"] for check in backend.support_checks()] == [False, False]
    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video",
            policy=MediaSelectionPolicy(mode="finite", require_audio=True),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_resolver_unavailable"
    assert module.extract_calls == []
    assert not any(tmp_path.iterdir())


def test_backend_exception_text_is_not_projected(
    tmp_path: Path,
) -> None:
    module = FakeYtDlpModule(
        metadata=finite_info(),
        failure=RuntimeError(
            "yt-dlp leaked Authorization Bearer backend-secret token=query-secret"
        ),
    )
    backend = backend_for(module)

    with pytest.raises(SourceResolutionError) as exc_info:
        backend.resolve(
            "https://www.youtube.com/watch?v=public-video&token=query-secret",
            policy=MediaSelectionPolicy(mode="finite"),
            session_dir=tmp_path,
        )

    assert exc_info.value.code == "source_resolution_failed"
    message = str(exc_info.value)
    formatted = "".join(
        traceback.format_exception(
            exc_info.type,
            exc_info.value,
            exc_info.tb,
        )
    )
    for forbidden in (
        "Authorization",
        "Bearer",
        "backend-secret",
        "token=query-secret",
        "yt-dlp leaked",
    ):
        assert forbidden not in message
        assert forbidden not in formatted


def test_only_backend_module_imports_yt_dlp_or_backend_directly() -> None:
    root = repo_root(__file__)
    backend_path = root / "livepeer_roboflow/ingest/platform/yt_dlp_backend.py"
    adapter_path = root / "livepeer_roboflow/ingest/platform/adapter.py"
    for path in sorted((root / "livepeer_roboflow").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(root)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "yt_dlp", relative
            if isinstance(node, ast.ImportFrom):
                assert node.module != "yt_dlp", relative
                if path not in {backend_path, adapter_path}:
                    assert not (node.module or "").endswith(
                        ".platform.yt_dlp_backend"
                    ), relative
                    assert (node.module or "") != ".yt_dlp_backend", relative
