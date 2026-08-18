#!/usr/bin/env python3
"""Build and validate the single installable Phase 3 plugin artifact.

The resulting ZIP contains one Codex plugin directory and exactly one current
kit wheel under ``wheels/``.  Every payload file is covered by the deterministic
``bundle-manifest.json``.  ZIP members are sorted and use fixed timestamps so
assembling the same plugin tree and wheel produces identical bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLUGIN = REPO_ROOT / "plugins" / "livepeer-agent-media"
DEFAULT_CANONICAL_SKILLS = REPO_ROOT / "skills"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "dist" / "phase3-plugin"
BUNDLE_SCHEMA = "livepeer.plugin_bundle.v1"
BUNDLE_MANIFEST = "bundle-manifest.json"
FIXED_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


class PluginBundleError(RuntimeError):
    """The plugin artifact does not satisfy the Phase 3 bundle contract."""


@dataclass(frozen=True)
class PluginBundle:
    archive: Path
    plugin_name: str
    plugin_version: str
    wheel_name: str
    wheel_sha256: str
    manifest_sha256: str


@dataclass(frozen=True)
class ExtractedPluginBundle:
    root: Path
    plugin: Path
    wheel: Path
    metadata: Mapping[str, Any]


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise PluginBundleError(message)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_bytes(value: Mapping[str, Any]) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _plugin_manifest(plugin: Path) -> tuple[Path, dict[str, Any]]:
    path = plugin / ".codex-plugin" / "plugin.json"
    _require(path.is_file(), f"plugin manifest is missing: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise PluginBundleError(f"plugin manifest is invalid: {exc}") from exc
    _require(isinstance(value, dict), "plugin manifest must be an object")
    _require(value.get("name") == plugin.name, "plugin folder and manifest name differ")
    _require(isinstance(value.get("version"), str) and value["version"], "plugin version is missing")
    return path, value


def _copy_plugin(source: Path, destination: Path) -> None:
    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored = {"__pycache__", ".pytest_cache"} & set(names)
        if Path(directory).resolve() == source.resolve() and "wheels" in names:
            ignored.add("wheels")
        ignored.update(name for name in names if name.endswith((".pyc", ".pyo")))
        return ignored

    shutil.copytree(source, destination, symlinks=False, ignore=_ignore)


def _payload_hashes(plugin: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for path in sorted(item for item in plugin.rglob("*") if item.is_file()):
        relative = path.relative_to(plugin).as_posix()
        if relative == BUNDLE_MANIFEST:
            continue
        files[relative] = _sha256(path)
    return files


def validate_packaged_skill_sources(
    plugin: Path,
    canonical_skills: Path = DEFAULT_CANONICAL_SKILLS,
) -> None:
    """Require every packaged skill file to match its canonical source byte-for-byte."""

    packaged_root = plugin.resolve() / "skills"
    canonical_root = canonical_skills.resolve()
    _require(packaged_root.is_dir(), f"plugin skills directory is missing: {packaged_root}")
    _require(canonical_root.is_dir(), f"canonical skills directory is missing: {canonical_root}")
    packaged_names = {
        path.parent.name
        for path in packaged_root.glob("*/SKILL.md")
        if path.is_file()
    }
    canonical_names = {
        path.parent.name
        for path in canonical_root.glob("*/SKILL.md")
        if path.is_file()
    }
    _require(
        packaged_names == canonical_names,
        "packaged and canonical skill sets differ: "
        f"packaged={sorted(packaged_names)} canonical={sorted(canonical_names)}",
    )
    for name in sorted(canonical_names):
        packaged = packaged_root / name
        canonical = canonical_root / name

        def files(root: Path) -> dict[str, Path]:
            return {
                path.relative_to(root).as_posix(): path
                for path in root.rglob("*")
                if path.is_file()
                and "__pycache__" not in path.parts
                and path.suffix not in {".pyc", ".pyo"}
            }

        packaged_files = files(packaged)
        canonical_files = files(canonical)
        _require(
            set(packaged_files) == set(canonical_files),
            f"packaged skill file set differs from canonical source: {name}",
        )
        for relative in sorted(canonical_files):
            _require(
                _sha256(packaged_files[relative]) == _sha256(canonical_files[relative]),
                f"packaged skill differs from canonical source: {name}/{relative}",
            )


def _write_reproducible_zip(plugin: Path, archive: Path) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    temporary = archive.with_name(archive.name + ".tmp")
    if temporary.exists():
        temporary.unlink()
    with zipfile.ZipFile(
        temporary,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=9,
    ) as output:
        for path in sorted(item for item in plugin.rglob("*") if item.is_file()):
            relative = PurePosixPath(plugin.name) / path.relative_to(plugin).as_posix()
            info = zipfile.ZipInfo(relative.as_posix(), FIXED_ZIP_TIMESTAMP)
            info.create_system = 3
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (stat.S_IMODE(path.stat().st_mode) | stat.S_IFREG) << 16
            with path.open("rb") as stream:
                output.writestr(info, stream.read(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    temporary.replace(archive)


def assemble_plugin_bundle(
    *,
    plugin: Path,
    wheel: Path,
    output_dir: Path,
) -> PluginBundle:
    """Assemble a reproducible plugin ZIP from an existing plugin and wheel."""

    plugin = plugin.resolve()
    wheel = wheel.resolve()
    _require(plugin.is_dir(), f"plugin directory does not exist: {plugin}")
    _require(wheel.is_file() and wheel.suffix == ".whl", f"wheel is invalid: {wheel}")
    manifest_path, manifest = _plugin_manifest(plugin)
    output_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="phase3-plugin-stage-") as raw:
        staged = Path(raw) / plugin.name
        _copy_plugin(plugin, staged)
        wheels = staged / "wheels"
        wheels.mkdir()
        staged_wheel = wheels / wheel.name
        shutil.copy2(wheel, staged_wheel)
        payload = _payload_hashes(staged)
        bundle_manifest = {
            "schema_version": BUNDLE_SCHEMA,
            "plugin": {
                "name": plugin.name,
                "version": manifest["version"],
                "manifest": ".codex-plugin/plugin.json",
                "manifest_sha256": _sha256(manifest_path),
            },
            "wheel": {
                "path": f"wheels/{wheel.name}",
                "sha256": _sha256(wheel),
            },
            "files": payload,
        }
        (staged / BUNDLE_MANIFEST).write_bytes(_json_bytes(bundle_manifest))
        archive = output_dir / f"{plugin.name}-plugin-{manifest['version']}.zip"
        _write_reproducible_zip(staged, archive)

    with tempfile.TemporaryDirectory(prefix="phase3-plugin-validate-") as raw:
        validated = extract_plugin_bundle(archive, Path(raw))
        return PluginBundle(
            archive=archive,
            plugin_name=validated.plugin.name,
            plugin_version=str(validated.metadata["plugin"]["version"]),
            wheel_name=validated.wheel.name,
            wheel_sha256=str(validated.metadata["wheel"]["sha256"]),
            manifest_sha256=str(validated.metadata["plugin"]["manifest_sha256"]),
        )


def _safe_members(archive: zipfile.ZipFile) -> tuple[str, list[zipfile.ZipInfo]]:
    infos = archive.infolist()
    _require(infos, "plugin bundle is empty")
    names = [info.filename for info in infos]
    _require(len(names) == len(set(names)), "plugin bundle contains duplicate members")
    roots: set[str] = set()
    for info in infos:
        raw = info.filename
        _require("\\" not in raw, f"bundle member uses a backslash path: {raw}")
        path = PurePosixPath(raw)
        _require(not path.is_absolute(), f"bundle member is absolute: {raw}")
        _require(path.parts and all(part not in ("", ".", "..") for part in path.parts), f"unsafe bundle member: {raw}")
        roots.add(path.parts[0])
        mode = info.external_attr >> 16
        _require(not stat.S_ISLNK(mode), f"bundle member is a symlink: {raw}")
    _require(len(roots) == 1, f"plugin bundle must have one top-level directory: {sorted(roots)}")
    return next(iter(roots)), infos


def extract_plugin_bundle(archive_path: Path, destination: Path) -> ExtractedPluginBundle:
    """Securely extract and validate an authoritative plugin bundle."""

    archive_path = archive_path.resolve()
    destination = destination.resolve()
    _require(archive_path.is_file(), f"plugin bundle does not exist: {archive_path}")
    _require(not destination.exists() or not any(destination.iterdir()), "bundle destination must be empty")
    destination.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path) as archive:
        root_name, infos = _safe_members(archive)
        for info in infos:
            relative = PurePosixPath(info.filename)
            target = destination.joinpath(*relative.parts)
            resolved = target.resolve()
            try:
                resolved.relative_to(destination)
            except ValueError as exc:
                raise PluginBundleError(f"bundle member escapes destination: {info.filename}") from exc
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)
            mode = stat.S_IMODE(info.external_attr >> 16)
            if mode:
                os.chmod(target, mode)

    plugin = destination / root_name
    manifest_path = plugin / BUNDLE_MANIFEST
    _require(manifest_path.is_file(), f"bundle is missing {BUNDLE_MANIFEST}")
    try:
        metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise PluginBundleError(f"bundle manifest is invalid: {exc}") from exc
    _require(isinstance(metadata, dict), "bundle manifest must be an object")
    _require(metadata.get("schema_version") == BUNDLE_SCHEMA, "bundle manifest schema is invalid")
    plugin_metadata = metadata.get("plugin")
    wheel_metadata = metadata.get("wheel")
    file_hashes = metadata.get("files")
    _require(isinstance(plugin_metadata, dict), "bundle plugin metadata is missing")
    _require(isinstance(wheel_metadata, dict), "bundle wheel metadata is missing")
    _require(isinstance(file_hashes, dict), "bundle file hashes are missing")
    _require(plugin_metadata.get("name") == root_name, "bundle root and plugin name differ")

    actual_files = {
        path.relative_to(plugin).as_posix()
        for path in plugin.rglob("*")
        if path.is_file() and path != manifest_path
    }
    expected_files = set(file_hashes)
    _require(actual_files == expected_files, "bundle payload does not match its file manifest")
    for relative, expected in file_hashes.items():
        _require(
            isinstance(relative, str) and isinstance(expected, str),
            "bundle file hash entries must be strings",
        )
        _require(_sha256(plugin / relative) == expected, f"bundle file hash mismatch: {relative}")

    wheel_paths = sorted(path for path in plugin.rglob("*.whl") if path.is_file())
    _require(len(wheel_paths) == 1, f"bundle must contain exactly one wheel, found {len(wheel_paths)}")
    wheel = wheel_paths[0]
    _require(wheel.parent == plugin / "wheels", "bundle wheel must be directly under wheels/")
    _require(wheel.relative_to(plugin).as_posix() == wheel_metadata.get("path"), "bundle wheel path differs from manifest")
    _require(_sha256(wheel) == wheel_metadata.get("sha256"), "bundle wheel hash differs from manifest")

    codex_manifest, codex_metadata = _plugin_manifest(plugin)
    _require(codex_metadata.get("version") == plugin_metadata.get("version"), "plugin versions differ")
    _require(
        codex_manifest.relative_to(plugin).as_posix() == plugin_metadata.get("manifest"),
        "plugin manifest path differs from bundle metadata",
    )
    _require(_sha256(codex_manifest) == plugin_metadata.get("manifest_sha256"), "plugin manifest hash differs")
    return ExtractedPluginBundle(root=destination, plugin=plugin, wheel=wheel, metadata=metadata)


def _build_wheel(output_dir: Path) -> Path:
    environment = os.environ.copy()
    environment["SOURCE_DATE_EPOCH"] = "315532800"
    environment["PYTHONHASHSEED"] = "0"
    environment["PIP_NO_INDEX"] = "1"
    candidates = [
        environment.get("LIVEPEER_BUILD_PYTHON", ""),
        sys.executable,
        shutil.which("python3.12") or "",
        shutil.which("python3") or "",
    ]
    builder_python = ""
    for candidate in dict.fromkeys(value for value in candidates if value):
        available = subprocess.run(
            [candidate, "-c", "import setuptools.build_meta"],
            cwd=REPO_ROOT,
            env=environment,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        if available.returncode == 0:
            builder_python = candidate
            break
    _require(
        bool(builder_python),
        "wheel build requires a local Python with setuptools.build_meta",
    )
    with tempfile.TemporaryDirectory(prefix="phase3-wheel-source-") as raw:
        source_root = Path(raw) / "source"

        def _ignore(_directory: str, names: list[str]) -> set[str]:
            ignored = {
                ".git",
                ".mypy_cache",
                ".pytest_cache",
                "__pycache__",
                "build",
                "dist",
                ".env",
            } & set(names)
            ignored.update(name for name in names if name.endswith((".pyc", ".pyo")))
            return ignored

        shutil.copytree(REPO_ROOT, source_root, symlinks=False, ignore=_ignore)
        completed = subprocess.run(
            [
                builder_python,
                "-m",
                "pip",
                "wheel",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                "--wheel-dir",
                str(output_dir),
                ".",
            ],
            cwd=source_root,
            env=environment,
            text=True,
            capture_output=True,
            timeout=300,
            check=False,
        )
    _require(completed.returncode == 0, f"wheel build failed: {completed.stderr[-1200:]}")
    wheels = sorted(output_dir.glob("*.whl"))
    _require(len(wheels) == 1, f"expected one built wheel, found {len(wheels)}")
    return wheels[0]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", type=Path, default=DEFAULT_PLUGIN)
    parser.add_argument("--wheel", type=Path, help="use an existing kit wheel instead of building")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        validate_packaged_skill_sources(args.plugin)
        if args.wheel is not None:
            result = assemble_plugin_bundle(
                plugin=args.plugin,
                wheel=args.wheel,
                output_dir=args.output_dir,
            )
        else:
            with tempfile.TemporaryDirectory(prefix="phase3-wheel-") as raw:
                wheel = _build_wheel(Path(raw))
                result = assemble_plugin_bundle(
                    plugin=args.plugin,
                    wheel=wheel,
                    output_dir=args.output_dir,
                )
        print(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": BUNDLE_SCHEMA,
                    "archive": str(result.archive.resolve()),
                    "archive_sha256": _sha256(result.archive),
                    "plugin": result.plugin_name,
                    "plugin_version": result.plugin_version,
                    "wheel": result.wheel_name,
                    "wheel_sha256": result.wheel_sha256,
                    "plugin_manifest_sha256": result.manifest_sha256,
                },
                sort_keys=True,
            )
        )
        return 0
    except PluginBundleError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
