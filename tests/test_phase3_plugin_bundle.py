from __future__ import annotations

import hashlib
import json
import stat
import zipfile
from pathlib import Path

import pytest

from scripts.build_phase3_plugin import (
    BUNDLE_MANIFEST,
    BUNDLE_SCHEMA,
    DEFAULT_PLUGIN,
    PluginBundleError,
    REPO_ROOT,
    _build_wheel,
    assemble_plugin_bundle,
    extract_plugin_bundle,
    validate_packaged_skill_sources,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plugin_fixture(root: Path) -> Path:
    plugin = root / "livepeer-agent-media"
    (plugin / ".codex-plugin").mkdir(parents=True)
    (plugin / "scripts").mkdir()
    (plugin / "skills" / "livepeer-workflow-construction").mkdir(parents=True)
    (plugin / ".codex-plugin" / "plugin.json").write_text(
        json.dumps({"name": plugin.name, "version": "0.3.0"}),
        encoding="utf-8",
    )
    launcher = plugin / "scripts" / "livepeer-cli"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o755)
    (plugin / "skills" / "livepeer-workflow-construction" / "SKILL.md").write_text(
        "---\nname: livepeer-workflow-construction\n---\n",
        encoding="utf-8",
    )
    return plugin


def test_bundle_is_reproducible_complete_and_preserves_executable_mode(tmp_path: Path) -> None:
    plugin = _plugin_fixture(tmp_path / "source")
    wheel = tmp_path / "kit-0.1.0-py3-none-any.whl"
    wheel.write_bytes(b"test wheel bytes")
    one = assemble_plugin_bundle(plugin=plugin, wheel=wheel, output_dir=tmp_path / "one")
    two = assemble_plugin_bundle(plugin=plugin, wheel=wheel, output_dir=tmp_path / "two")

    assert one.archive.read_bytes() == two.archive.read_bytes()
    assert one.wheel_sha256 == _sha256(wheel)

    extracted = extract_plugin_bundle(one.archive, tmp_path / "extracted")
    assert extracted.wheel.relative_to(extracted.plugin).as_posix() == f"wheels/{wheel.name}"
    assert stat.S_IMODE((extracted.plugin / "scripts" / "livepeer-cli").stat().st_mode) == 0o755
    assert extracted.metadata["schema_version"] == BUNDLE_SCHEMA
    assert "timestamp" not in json.dumps(extracted.metadata).lower()
    assert set(extracted.metadata["files"]) == {
        ".codex-plugin/plugin.json",
        "scripts/livepeer-cli",
        "skills/livepeer-workflow-construction/SKILL.md",
        f"wheels/{wheel.name}",
    }

    with zipfile.ZipFile(one.archive) as archive:
        assert archive.namelist() == sorted(archive.namelist())
        assert archive.getinfo(f"{plugin.name}/scripts/livepeer-cli").date_time == (
            1980,
            1,
            1,
            0,
            0,
            0,
        )
        assert archive.getinfo(f"{plugin.name}/{BUNDLE_MANIFEST}")


def test_source_wheels_are_replaced_by_exactly_one_selected_wheel(tmp_path: Path) -> None:
    plugin = _plugin_fixture(tmp_path / "source")
    (plugin / "wheels").mkdir()
    (plugin / "wheels" / "stale.whl").write_bytes(b"stale")
    wheel = tmp_path / "current.whl"
    wheel.write_bytes(b"current")

    result = assemble_plugin_bundle(plugin=plugin, wheel=wheel, output_dir=tmp_path / "dist")
    extracted = extract_plugin_bundle(result.archive, tmp_path / "extracted")

    assert [path.name for path in extracted.plugin.rglob("*.whl")] == ["current.whl"]


def test_packaged_skills_must_match_canonical_sources(tmp_path: Path) -> None:
    plugin = _plugin_fixture(tmp_path / "source")
    canonical = tmp_path / "canonical"
    skill = canonical / "livepeer-workflow-construction"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: livepeer-workflow-construction\n---\n",
        encoding="utf-8",
    )
    validate_packaged_skill_sources(plugin, canonical)

    (plugin / "skills" / "livepeer-workflow-construction" / "SKILL.md").write_text(
        "stale\n",
        encoding="utf-8",
    )
    with pytest.raises(PluginBundleError, match="differs from canonical source"):
        validate_packaged_skill_sources(plugin, canonical)


def test_real_plugin_skills_match_canonical_sources() -> None:
    validate_packaged_skill_sources(DEFAULT_PLUGIN)


def _wheel_member(wheel: Path, canonical_relative: str) -> bytes:
    with zipfile.ZipFile(wheel) as archive:
        matches = [
            name
            for name in archive.namelist()
            if name == canonical_relative
            or name.endswith(f"/share/livepeer-agent-media/{canonical_relative}")
        ]
        assert len(matches) == 1, (
            f"expected one packaged wheel member for {canonical_relative!r}, "
            f"found {matches}"
        )
        return archive.read(matches[0])


def test_fresh_plugin_bundle_uses_fresh_wheel_runtime_and_meeting_docs(
    tmp_path: Path,
) -> None:
    wheel = _build_wheel(tmp_path / "wheel")
    bundle = assemble_plugin_bundle(
        plugin=DEFAULT_PLUGIN,
        wheel=wheel,
        output_dir=tmp_path / "bundle",
    )
    fresh = extract_plugin_bundle(bundle.archive, tmp_path / "fresh-extracted")

    canonical_paths = (
        "roboflow_livepeer_blocks/nemo_client.py",
        "livepeer_roboflow/ingest/audio.py",
        "livepeer_roboflow/ingest/pipeline.py",
        "livepeer_roboflow/session_runtime/normalize.py",
        "workflow-packs/meeting-memory/README.md",
        "workflow-packs/meeting-memory/examples/run.md",
        "workflow-packs/highlight-extraction/README.md",
        "workflow-packs/highlight-extraction/examples/run.md",
    )
    for relative in canonical_paths:
        canonical = (REPO_ROOT / relative).read_bytes()
        assert _wheel_member(fresh.wheel, relative) == canonical


def test_fresh_wheel_contains_no_source_absent_package_modules(tmp_path: Path) -> None:
    wheel = _build_wheel(tmp_path / "wheel")
    source_modules = {
        path.relative_to(REPO_ROOT).as_posix()
        for package in ("livepeer_roboflow", "roboflow_livepeer_blocks")
        for path in (REPO_ROOT / package).rglob("*.py")
    }
    with zipfile.ZipFile(wheel) as archive:
        package_members = [
            name
            for name in archive.namelist()
            if name.endswith(".py")
            and (
                name.startswith("livepeer_roboflow/")
                or name.startswith("roboflow_livepeer_blocks/")
            )
        ]
    assert package_members
    assert set(package_members).issubset(source_modules)
    assert not any("auto_clipper" in name for name in package_members)


def test_plugin_bundle_validation_does_not_require_local_dist_artifact(tmp_path: Path) -> None:
    wheel = _build_wheel(tmp_path / "wheel")
    bundle = assemble_plugin_bundle(
        plugin=DEFAULT_PLUGIN,
        wheel=wheel,
        output_dir=tmp_path / "bundle",
    )
    assert bundle.archive.is_file()
    assert str(bundle.archive).startswith(str(tmp_path))
    assert not (
        REPO_ROOT / "dist" / "phase3-plugin" / bundle.archive.name
    ).exists() or bundle.archive != (
        REPO_ROOT / "dist" / "phase3-plugin" / bundle.archive.name
    )


def test_extract_rejects_payload_hash_mismatch(tmp_path: Path) -> None:
    plugin = _plugin_fixture(tmp_path / "source")
    wheel = tmp_path / "current.whl"
    wheel.write_bytes(b"current")
    result = assemble_plugin_bundle(plugin=plugin, wheel=wheel, output_dir=tmp_path / "dist")
    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(result.archive) as source, zipfile.ZipFile(tampered, "w") as output:
        for info in source.infolist():
            value = source.read(info)
            if info.filename.endswith("/wheels/current.whl"):
                value = b"tampered"
            output.writestr(info, value)

    with pytest.raises(PluginBundleError, match="hash mismatch"):
        extract_plugin_bundle(tampered, tmp_path / "extract-tampered")


def test_extract_rejects_path_traversal_and_symlinks(tmp_path: Path) -> None:
    traversal = tmp_path / "traversal.zip"
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("../escape", b"x")
    with pytest.raises(PluginBundleError, match="unsafe"):
        extract_plugin_bundle(traversal, tmp_path / "extract-traversal")

    symlink = tmp_path / "symlink.zip"
    info = zipfile.ZipInfo("livepeer-agent-media/link")
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(symlink, "w") as archive:
        archive.writestr(info, b"/etc/passwd")
    with pytest.raises(PluginBundleError, match="symlink"):
        extract_plugin_bundle(symlink, tmp_path / "extract-symlink")
