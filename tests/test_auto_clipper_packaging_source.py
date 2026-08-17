"""Guard that the recorded ``runner`` sources ship inside the wheel package tree.

A repo-less blind evaluator only has the packaged plugin/wheel. The recorded
providers and the bounded frame extractor must therefore live under the
``livepeer_roboflow`` package that ``[tool.setuptools.packages.find]`` collects,
not in a repo-only script.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

import livepeer_roboflow

REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = Path(livepeer_roboflow.__file__).resolve().parent


def test_recorded_and_frame_sources_are_inside_the_package() -> None:
    for relative in (
        "auto_clipper/recorded.py",
        "auto_clipper/media.py",
        "auto_clipper/recipe.py",
    ):
        path = PACKAGE_ROOT / relative
        assert path.is_file(), f"{relative} must ship inside the livepeer_roboflow package"


def test_recorded_module_is_importable_from_installed_package() -> None:
    from livepeer_roboflow.auto_clipper import recorded
    from livepeer_roboflow.auto_clipper.media import extract_preview_frame

    assert recorded.RecordedTranscriber is not None
    assert recorded.RecordedRanker is not None
    assert callable(extract_preview_frame)
    # Module is resolved from within the package tree that setuptools collects.
    assert Path(recorded.__file__).resolve().is_relative_to(PACKAGE_ROOT)


def test_execution_proof_schema_is_packaged() -> None:
    schema_path = REPO_ROOT / "schemas" / "artifacts" / "execution_proof.v1.json"
    assert schema_path.is_file(), "execution_proof schema must ship under schemas/artifacts"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema["properties"]["schema_version"]["default"] == "livepeer.execution_proof.v1"


def test_pyproject_ships_artifact_schemas_via_glob() -> None:
    if sys.version_info < (3, 11):
        import pytest

        pytest.skip("tomllib requires Python 3.11+")
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data_files = pyproject["tool"]["setuptools"]["data-files"]
    artifact_globs = data_files["share/livepeer-agent-media/schemas/artifacts"]
    assert any(pattern.endswith("schemas/artifacts/*.json") for pattern in artifact_globs)


def test_pyproject_collects_the_package_that_contains_recorded() -> None:
    if sys.version_info < (3, 11):  # tomllib is stdlib from 3.11
        import pytest

        pytest.skip("tomllib requires Python 3.11+")
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    includes = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    assert any(pattern.startswith("livepeer_roboflow") for pattern in includes)
