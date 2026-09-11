"""Packaged skill contracts governed by SPEC 006 section 2.2 and AGENTS.md skill guidance."""

from __future__ import annotations

import json
import re
from typing import Any, get_args

import pytest

from livepeer_roboflow import cli
from livepeer_roboflow.ingest import SOURCE_ERROR_CODES
from tests.support.paths import repo_root


ROOT = repo_root(__file__)
README = ROOT / "README.md"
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
SOURCE_ADAPTERS = (
    ROOT
    / "skills"
    / "livepeer-workflow-construction"
    / "references"
    / "source-adapters.md"
)
CLI_CONTRACT = (
    ROOT
    / "skills"
    / "livepeer-workflow-construction"
    / "references"
    / "cli-contract.md"
)
RECOVERY = (
    ROOT
    / "skills"
    / "livepeer-workflow-construction"
    / "references"
    / "recovery.md"
)
LIVEPEER_TEXT = "roboflow_livepeer_blocks/livepeer_text_completion@v1"
GATEWAY_CALL = "roboflow_livepeer_blocks/livepeer_gateway_call@v1"
QWEN_OFFERING = "vllm-qwen3-coder-30b-sdk-canary"
QWEN_APP = "vllm/qwen3-coder-30b"
PLATFORM_INSTALL_ACTION = "Install the platform extra: roboflow-livepeer-blocks[platform]"


def _output(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    return json.loads(capsys.readouterr().out)


def _availability_section() -> str:
    skill = SKILL.read_text(encoding="utf-8")
    _, _, after_heading = skill.partition("## Availability Loop")
    section, _, _ = after_heading.partition("## Handoff")
    assert section.strip()
    return section


def _skill_source_docs() -> str:
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in (SKILL, SOURCE_ADAPTERS, CLI_CONTRACT, RECOVERY)
    )


def _json_code_blocks(text: str) -> list[Any]:
    blocks: list[Any] = []
    for raw in re.findall(
        r"^[ \t]*```json\n(.*?)\n[ \t]*```",
        text,
        flags=re.DOTALL | re.MULTILINE,
    ):
        blocks.append(json.loads(raw))
    return blocks


def _json_keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        keys = set(value)
        for item in value.values():
            keys.update(_json_keys(item))
        return keys
    if isinstance(value, list):
        keys: set[str] = set()
        for item in value:
            keys.update(_json_keys(item))
        return keys
    return set()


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


def test_skill_reconciles_installed_blocks_with_both_live_network_inventories() -> None:
    skill = SKILL.read_text(encoding="utf-8")

    for term in (
        "installed block",
        "semantic capability",
        "live offering/application",
    ):
        assert term in skill
    for command_or_endpoint in (
        "livepeer-roboflow blocks --origin livepeer --json",
        "livepeer-roboflow describe-block BLOCK_TYPE --json",
        "livepeer-roboflow search --offline --json",
        "https://signer.pymthouse.com/discover-orchestrators",
        "LIVEPEER_GATEWAY_SIGNER_URL=https://signer.pymthouse.com",
        "https://loc.cloudspe.com/portal/#/catalog",
        "${LIVEPEER_OPEN_CLEARINGHOUSE_URL:-https://loc.cloudspe.com}/v1/capabilities",
        'X-API-Key: ${LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY:?not configured}',
        "livepeer-roboflow capabilities --json",
    ):
        assert command_or_endpoint in skill
    for status in (
        "**advertised**",
        "**locally supported**",
        "**configured**",
        "**routable now**",
    ):
        assert status in skill
    for report_field in (
        "network source/provider",
        "offering/model",
        "price and work unit",
        "matching installed block discriminator",
        "local semantic capability",
        "gap reason",
    ):
        assert report_field in skill
    assert "use its authenticated API rather than scraping the portal" in skill
    assert "catalog entry does not prove a\nroute is available" in skill
    assert "Never label a live offering unsupported merely because it is absent from" in skill


def test_authoring_cookbook_distinguishes_provider_migration_and_endpoint_price_safety() -> None:
    cookbook = AUTHORING_COOKBOOK.read_text(encoding="utf-8")

    for needle in (
        "Provider/access-path migration for an existing operation",
        "This is not a new semantic operation",
        "`CapabilityBundle.application_client_binding` is bundle-wide",
        "`InterfaceProfileDeclaration.providers`; this tuple is the runtime selection\n"
        "authority",
        "`networkBinding.extra.publicProviders` for catalog display\nonly",
        "Never infer an executable provider from that `extra` field",
        "neither provider can\nexecute the other's profile",
        "`max_total_units` bounds the work units",
        "does not by itself cap the current wei price",
        "`--max-price-wei` is the Gateway SDK native authorization ceiling",
        "exact integer\n  `price_per_work_unit_wei`",
        "rounded portal label",
        "catalog price\n  preflight is evidence rather than enforcement",
        "Re-read immediately before\n  opening the job",
        "actual settled units",
    ):
        assert needle in cookbook


def test_phase6_clean_agent_source_routing_contract() -> None:
    readme = README.read_text(encoding="utf-8")
    docs = _skill_source_docs()

    # README criterion: top-level docs route direct HLS to core stream.
    assert "Direct media stays direct" in readme
    assert (
        "livepeer-roboflow stream --workflow video.workflow.json \\\n"
        "    --source https://media.example/live/index.m3u8 \\\n"
        "    --json"
    ) in readme

    # 1. Route a direct HLS URL to core stream from the shipped skill surface.
    assert "Direct media stays direct" in docs
    assert (
        "livepeer-roboflow stream --workflow video.workflow.json --source "
        "https://media.example/live/index.m3u8 --json"
    ) in docs
    assert "direct HLS" in docs
    assert "core `stream`" in docs

    # 2. Route a YouTube VOD page to finite materialization and then a stock host.
    assert "public YouTube VOD page" in docs
    assert (
        'livepeer-roboflow resolve-source "https://www.youtube.com/watch?v=VIDEO_ID" '
        "--materialize --max-download-bytes 500000000 "
        "--max-duration-seconds 600 --json"
    ) in docs
    assert "result.plan.video_uri" in docs
    assert "pass that file to `run` or `stream`" in docs

    # 3. Route a Twitch live page to the optional live-media application.
    assert "Twitch live" in docs
    assert "combined-rendition live" in docs
    assert "YouTube live pages\n  that expose only separate audio/video renditions are a documented V1\n  limitation" in docs
    assert (
        "livepeer-roboflow-live-media https://www.twitch.tv/CHANNEL "
        "video.workflow.json --audio-mode stream --audio-profile PROFILE "
        "--audio-capability CAPABILITY --jsonl-output events.jsonl"
    ) in docs
    assert "optional live-media application" in docs

    # 4. Consume JSON/JSONL output rather than scrape prose.
    for needle in (
        "--json",
        "JSON Lines",
        "written and flushed as callbacks arrive",
        "callback arrival order",
        "`error_code`",
        "`suggested_fix`",
        "do not\nscrape prose",
    ):
        assert needle in docs

    # 5. Recover from source_resolver_unavailable using the exact install action.
    assert "`source_resolver_unavailable`" in docs
    assert PLATFORM_INSTALL_ACTION in docs

    # 6. Keep source policy and credentials out of workflow JSON.
    assert "Source policy is\nruntime/context/CLI behavior" in docs
    for forbidden_phrase in (
        "source policy",
        "credentials",
        "private headers",
        "resolved URLs",
        "provider or account selection",
        "budgets",
        "sessions",
        "evidence fields",
    ):
        assert forbidden_phrase in docs
    assert "workflow JSON" in docs


def test_phase6_skill_source_error_codes_match_core_contract() -> None:
    docs = _skill_source_docs()
    documented_codes = set(re.findall(r"`(source_[a-z_]+)`", docs))

    assert documented_codes == set(SOURCE_ERROR_CODES)


def test_phase6_skill_workflow_json_examples_keep_source_state_external() -> None:
    forbidden_fields = {
        "source_policy",
        "sourcePolicy",
        "acquisition_mode",
        "acquisitionMode",
        "platform",
        "resolver",
        "credential",
        "credentials",
        "cookie",
        "cookies",
        "headers",
        "private_headers",
        "privateHeaders",
        "resolved_url",
        "resolvedUrl",
        "resolved_urls",
        "resolvedUrls",
        "provider",
        "account",
        "backend",
        "budget",
        "budgets",
        "session",
        "sessions",
        "evidence",
        "max_download_bytes",
        "maxDownloadBytes",
        "max_duration_seconds",
        "maxDurationSeconds",
    }
    keys = set()
    for example in _json_code_blocks(SKILL.read_text(encoding="utf-8")):
        keys.update(_json_keys(example))

    assert keys
    assert keys.isdisjoint(forbidden_fields)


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
    assert "Test from an installed wheel or\ntarget directory" in cookbook
    assert "prepare_stream(inputs, deadline=...)" in cookbook
    assert "LivepeerRuntime.open_stream()" in cookbook
    assert "Do not make a Roboflow block run once per audio frame" in cookbook
    assert "SDK signatures" in cookbook
    assert "reserves the same app" in cookbook
    assert "every persistent session is a\nWebSocket" in cookbook
    assert "tests/TEST_FOR_THIS_EXTENSION.py" in cookbook
    assert "Do not automatically run the repository-wide suite" in cookbook
    assert "do not fix unrelated failures" in cookbook
    assert "ordered `TricklePublisher` input" in cookbook
    assert "`TrickleSessionDescriptor`" in cookbook
    assert "acknowledgement-driven input backpressure" in cookbook
    assert "at least one real stock\n`visual.prediction`" in cookbook
    assert "bounded prediction-settle wait" in cookbook
