"""Phase 6 advertised-capability skill coverage."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, get_args

import pytest

from livepeer_roboflow import cli


ROOT = Path(__file__).resolve().parents[1]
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
QWEN_PLUGIN_BLOCK = "qwen_profile_plugin/qwen_profile_completion@v1"


def _output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def _availability_section() -> str:
    skill = SKILL.read_text(encoding="utf-8")
    _, _, after_heading = skill.partition("## Availability Loop")
    section, _, _ = after_heading.partition("## Authoring Notes")
    assert section.strip()
    return section


def _external_profile_plugin_source() -> str:
    cookbook = AUTHORING_COOKBOOK.read_text(encoding="utf-8")
    _, _, section = cookbook.partition("## External Profile Plugin")
    match = re.search(r"```python\n(.*?)\n```", section, flags=re.DOTALL)
    assert match is not None
    source = match.group(1)
    return source.replace("# qwen_profile_plugin/__init__.py\n", "", 1)


def test_phase6_skill_teaches_ordered_availability_loop_without_static_catalogs() -> None:
    skill = SKILL.read_text(encoding="utf-8")
    packaged = PLUGIN_SKILL.read_text(encoding="utf-8")
    section = _availability_section()

    assert packaged == skill
    ordered_needles = [
        "Discover the catalog and gap list",
        "Prefer a typed block when one exists",
        "If no typed block fits but a supported profile exists",
        "author it in an\n   external `WORKFLOWS_PLUGINS` package",
    ]
    positions = [section.index(needle) for needle in ordered_needles]
    assert positions == sorted(positions)
    for command in (
        "livepeer-roboflow search --offline --json",
        "livepeer-roboflow blocks --origin livepeer --search text-completion --json",
        f"livepeer-roboflow describe-block {LIVEPEER_TEXT} --json",
        f"livepeer-roboflow search --offline --offering {QWEN_OFFERING} --json",
        f"livepeer-roboflow describe-block {GATEWAY_CALL} --json",
        f"livepeer-roboflow describe-block {QWEN_PLUGIN_BLOCK} --json",
    ):
        assert command in section
    for forbidden in ("ledger", "tier", "milestone", "decision"):
        assert re.search(rf"\b{re.escape(forbidden)}\b", skill.lower()) is None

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


def test_external_profile_plugin_example_registers_block_via_workflows_plugins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    package = tmp_path / "qwen_profile_plugin"
    package.mkdir()
    (package / "__init__.py").write_text(
        _external_profile_plugin_source(),
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "qwen_profile_plugin")

    from inference.core.workflows.execution_engine.introspection import blocks_loader

    blocks_loader.clear_caches()
    try:
        rc = cli.main(["blocks", "--search", "qwen-profile", "--json"])
        blocks = _output(capsys)
        assert rc == 0
        [block] = [
            item
            for item in blocks["result"]["blocks"]
            if item["discriminator"] == QWEN_PLUGIN_BLOCK
        ]
        assert block["source"] == "qwen_profile_plugin"
        assert block["origin"] == "qwen_profile_plugin"
        assert block["purpose"] == "Typed wrapper for the cataloged Qwen profile."

        rc = cli.main(["describe-block", QWEN_PLUGIN_BLOCK, "--json"])
        described = _output(capsys)
        assert rc == 0
        manifest = described["result"]["block"]
        assert manifest["input_schema"]["required"] == ["prompt"]
        assert manifest["input_defaults"] == {"max_tokens": 2}
        assert manifest["output_schema"]["required"] == [
            "text",
            "data",
            "provider_metadata",
        ]
    finally:
        blocks_loader.clear_caches()
