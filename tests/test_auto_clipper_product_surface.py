from __future__ import annotations

import hashlib
import json
from pathlib import Path

from livepeer_roboflow.goldens import get_golden_workflow, validate_portable_workflow


REPO_ROOT = Path(__file__).resolve().parents[1]
CANONICAL_SKILL = REPO_ROOT / "skills" / "livepeer-auto-clipper"
PLUGIN_SKILL = (
    REPO_ROOT
    / "plugins"
    / "livepeer-agent-media"
    / "skills"
    / "livepeer-auto-clipper"
)
PACK_WORKFLOW = REPO_ROOT / "workflow-packs" / "auto-clipper" / "workflow.json"
GOLDEN_WORKFLOW = REPO_ROOT / "example-workflows" / "auto-clipper-context.json"


def test_auto_clipper_golden_is_checksum_pinned_portable_and_canonical() -> None:
    spec = get_golden_workflow("auto-clipper-context")
    workflow = json.loads(GOLDEN_WORKFLOW.read_text(encoding="utf-8"))

    assert spec.canonical_source == "workflow-packs/auto-clipper/workflow.json"
    assert spec.sha256 == hashlib.sha256(GOLDEN_WORKFLOW.read_bytes()).hexdigest()
    assert GOLDEN_WORKFLOW.read_bytes() == PACK_WORKFLOW.read_bytes()
    validate_portable_workflow(workflow)


def test_auto_clipper_skill_and_plugin_copy_are_byte_identical() -> None:
    canonical = {
        path.relative_to(CANONICAL_SKILL).as_posix(): path.read_bytes()
        for path in CANONICAL_SKILL.rglob("*")
        if path.is_file()
    }
    packaged = {
        path.relative_to(PLUGIN_SKILL).as_posix(): path.read_bytes()
        for path in PLUGIN_SKILL.rglob("*")
        if path.is_file()
    }

    assert canonical
    assert packaged == canonical
    assert set(canonical) == {
        "SKILL.md",
        "agents/openai.yaml",
        "references/outputs.md",
        "references/publishing.md",
        "references/recovery.md",
    }


def test_skill_uses_only_the_installed_cli_and_requires_publish_approval() -> None:
    text = (CANONICAL_SKILL / "SKILL.md").read_text(encoding="utf-8")

    assert "name: livepeer-auto-clipper" in text
    assert "livepeer-roboflow run-session auto-clipper" in text
    assert "--provider endpoint" in text
    assert "verified checksum" in text
    assert "explicit human approval" in text
    assert "source checkout" in text
    assert "scripts/run_" not in text
