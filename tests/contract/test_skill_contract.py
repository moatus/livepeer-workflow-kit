"""Packaged skill contracts governed by SPEC 006 section 2.2 and AGENTS.md skill guidance."""

from __future__ import annotations

import json
import re
from typing import Any, get_args

import pytest

from livepeer_roboflow import cli
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
SKILL = ROOT / "skills" / "livepeer-workflow-construction" / "SKILL.md"
PLUGIN_SKILL = (
    ROOT
    / "plugins"
    / "livepeer-agent-media"
    / "skills"
    / "livepeer-workflow-construction"
    / "SKILL.md"
)
AUTHORING_COOKBOOK = (
    ROOT
    / "skills"
    / "livepeer-workflow-construction"
    / "references"
    / "authoring-cookbook.md"
)
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
QWEN_OFFERING = "vllm-qwen3-coder-30b-sdk-canary"
QWEN_APP = "vllm/qwen3-coder-30b"


def _output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def _availability_section() -> str:
    skill = SKILL.read_text(encoding="utf-8")
    _, _, after_heading = skill.partition("## Availability Loop")
    section, _, _ = after_heading.partition("## Handoff")
    assert section.strip()
    return section


def test_phase6_skill_teaches_ordered_availability_loop_without_static_catalogs() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    packaged = PLUGIN_SKILL.read_text(encoding="utf-8")
    section = _availability_section()

    assert packaged == skill
    for reference in sorted((SKILL.parent / "references").glob("*.md")):
        packaged_reference = PLUGIN_SKILL.parent / "references" / reference.name
        assert packaged_reference.read_text(encoding="utf-8") == reference.read_text(
            encoding="utf-8"
        )
    ordered_needles = [
        "Discover the catalog and gap list",
        "Prefer a typed block when one exists",
        "When a generic profile escape hatch is the right fit",
        "If reusable typed support is requested",
    ]
    positions = [section.index(needle) for needle in ordered_needles]
    assert positions == sorted(positions)
    for command in (
        "livepeer-roboflow search --offline --json",
        "livepeer-roboflow blocks --origin livepeer --search text-completion --json",
        f"livepeer-roboflow describe-block {LIVEPEER_TEXT} --json",
        f"livepeer-roboflow search --offline --offering {QWEN_OFFERING} --json",
        f"livepeer-roboflow describe-block {GATEWAY_CALL} --json",
    ):
        assert command in section
    assert "load_livepeer_capabilities()" in section
    assert "no Workflow Kit fork is required" in section
    assert (
        "livepeer-roboflow run --workflow qwen-generic.workflow.json "
        "--provider gateway_sdk --timeout-seconds 10 --json"
    ) in section
    for forbidden in ("ledger", "tier", "milestone", "decision"):
        for path in [
            SKILL,
            *sorted((SKILL.parent / "references").glob("*.md")),
        ]:
            assert (
                re.search(
                    rf"\b{re.escape(forbidden)}\b",
                    path.read_text(encoding="utf-8").lower(),
                )
                is None
            ), str(path)

    from roboflow_livepeer_blocks import load_blocks

    livepeer_discriminators = set()
    for block in load_blocks():
        field = block.get_manifest().model_fields["type"]
        livepeer_discriminators.update(
            item for item in get_args(field.annotation) if isinstance(item, str)
        )
    mentioned = {
        discriminator
        for discriminator in livepeer_discriminators
        if discriminator in skill
    }
    assert mentioned == {LIVEPEER_TEXT, GATEWAY_CALL}


def test_availability_loop_cli_examples_match_offline_catalog(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc = cli.main(["search", "--offline", "--json"])
    search_all = _output(capsys)
    assert rc == 0
    assert search_all["result"]["coverage_summary"]["typed_block"] >= 1
    assert isinstance(search_all["result"]["advertised_gaps"], list)

    rc = cli.main(
        [
            "search",
            "--offline",
            "--capability",
            "livepeer-example/hello-world",
            "--json",
        ]
    )
    hello = _output(capsys)
    assert rc == 0
    assert hello["result"]["items"][0]["coverage_status"] == "profile_only"

    rc = cli.main(
        ["blocks", "--origin", "livepeer", "--search", "text-completion", "--json"]
    )
    blocks = _output(capsys)
    assert rc == 0
    assert [item["discriminator"] for item in blocks["result"]["blocks"]] == [
        LIVEPEER_TEXT
    ]

    rc = cli.main(["describe-block", LIVEPEER_TEXT, "--json"])
    text_block = _output(capsys)
    assert rc == 0
    assert text_block["result"]["block"]["input_schema"]["required"] == ["prompt"]

    rc = cli.main(["search", "--offline", "--offering", QWEN_OFFERING, "--json"])
    qwen = _output(capsys)
    assert rc == 0
    [qwen_item] = qwen["result"]["items"]
    assert qwen_item["interface_profile"]["app"] == QWEN_APP
    assert qwen_item["interface_profile"]["verification_status"] == "verified"
    assert qwen_item["interface_profile"]["request_path"] == "/v1/chat/completions"

    rc = cli.main(["describe-block", GATEWAY_CALL, "--json"])
    gateway = _output(capsys)
    assert rc == 0
    profile_catalog = gateway["result"]["block"]["interface_profile_catalog"]
    profile = [
        item for item in profile_catalog["items"] if item["app"] == QWEN_APP
    ][0]
    assert profile["request_path"] == "/v1/chat/completions"
    assert profile["verification_status"] == "verified"


def test_external_plugins_use_the_public_capability_hook() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    cookbook = AUTHORING_COOKBOOK.read_text(encoding="utf-8")

    assert "load_livepeer_capabilities()" in skill
    assert "no Workflow Kit fork is required" in skill
    assert "LivepeerCapabilities" in cookbook
    assert "WORKFLOWS_PLUGINS" in cookbook
    assert "`extra_bundles` remains a host/test injection seam" in cookbook


def test_cookbook_requires_provider_neutral_capability_dispatch() -> None:
    cookbook = AUTHORING_COOKBOOK.read_text(encoding="utf-8")

    assert "self._runtime.execute_capability(NEW_CAPABILITY, capability_inputs)" in cookbook
    assert "The block must not\nconstruct a driver or provider" in cookbook


def test_cookbook_documents_complete_bundle_verification_path() -> None:
    cookbook = AUTHORING_COOKBOOK.read_text(encoding="utf-8")

    assert "validate_bundle_profile_declarations" in cookbook
    assert "Run one stock workflow through the installed plugin" in cookbook
    assert "tests/TEST_FOR_THIS_EXTENSION.py" in cookbook
    assert "normal suite" in cookbook
