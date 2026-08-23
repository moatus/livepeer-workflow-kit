import importlib
import os
import sys
from typing import get_args

import pytest

from tests.support.paths import repo_root as find_repo_root


def test_workflows_plugins_can_load_livepeer_block(monkeypatch):
    monkeypatch.setenv("WORKFLOWS_PLUGINS", "roboflow_livepeer_blocks")

    plugin_names = os.environ["WORKFLOWS_PLUGINS"].split(",")
    modules = [importlib.import_module(name) for name in plugin_names]
    blocks = [block for module in modules for block in module.load_blocks()]

    assert [block.__name__ for block in blocks] == [
        "LivepeerAudioASRV1",
        "LivepeerAudioStemSeparationV1",
        "LivepeerAudioTranscribeV1",
        "LivepeerGatewayCallV1",
        "LivepeerImageBackgroundRemovalV1",
        "LivepeerImageScreenUnderstandingV1",
        "LivepeerImageUpscaleV1",
        "LivepeerLocalMediaTrimV1",
        "LivepeerTextToImageV1",
        "LivepeerTextToSpeechV1",
        "LivepeerTextCompletionV1",
    ]
    assert blocks[0].get_manifest().__name__ == "LivepeerAudioASRManifest"


def test_reference_loader_can_discover_plugin(monkeypatch):
    repo_root = find_repo_root(__file__)
    roboflow_reference = repo_root / "references" / "roboflow-inference"
    inserted_reference = str(roboflow_reference) not in sys.path
    if inserted_reference:
        sys.path.insert(0, str(roboflow_reference))
    module_prefixes = (
        "inference",
        "roboflow_livepeer_blocks",
    )
    previous_modules = {
        name: module
        for name, module in sys.modules.items()
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in module_prefixes)
    }
    for name in list(previous_modules):
        sys.modules.pop(name, None)

    try:
        try:
            from inference.core.workflows.execution_engine.introspection.blocks_loader import (
                load_blocks_from_plugin,
                load_initializers_from_plugin,
            )
        except ModuleNotFoundError:
            pytest.skip("stock inference blocks_loader is not installed")
        monkeypatch.setenv("WORKFLOWS_PLUGINS", "roboflow_livepeer_blocks")

        blocks = load_blocks_from_plugin("roboflow_livepeer_blocks")
        initializers = load_initializers_from_plugin("roboflow_livepeer_blocks")

        assert len(blocks) == 11
        assert blocks[0].block_class.__name__ == "LivepeerAudioASRV1"
        assert blocks[1].block_class.__name__ == "LivepeerAudioStemSeparationV1"
        assert blocks[2].block_class.__name__ == "LivepeerAudioTranscribeV1"
        assert blocks[3].block_class.__name__ == "LivepeerGatewayCallV1"
        assert blocks[4].block_class.__name__ == "LivepeerImageBackgroundRemovalV1"
        assert blocks[5].block_class.__name__ == "LivepeerImageScreenUnderstandingV1"
        assert blocks[6].block_class.__name__ == "LivepeerImageUpscaleV1"
        assert blocks[7].block_class.__name__ == "LivepeerLocalMediaTrimV1"
        assert blocks[8].block_class.__name__ == "LivepeerTextToImageV1"
        assert blocks[9].block_class.__name__ == "LivepeerTextToSpeechV1"
        assert blocks[10].block_class.__name__ == "LivepeerTextCompletionV1"
        assert any(key.endswith(".api_key") for key in initializers.keys())
        assert any(key.endswith(".base_url") for key in initializers.keys())
        assert not any(key.endswith(".runner_url") for key in initializers.keys())
        assert not any(key.endswith(".local_audio_ingest_url") for key in initializers.keys())
        assert not any(key.endswith(".vdo_signaling_server_url") for key in initializers.keys())
        assert not any(key.endswith(".vision_backend") for key in initializers.keys())
        assert not any(key.endswith(".florence2_runner_url") for key in initializers.keys())
    finally:
        for name in list(sys.modules):
            if any(name == prefix or name.startswith(f"{prefix}.") for prefix in module_prefixes):
                sys.modules.pop(name, None)
        sys.modules.update(previous_modules)
        if inserted_reference:
            sys.path.remove(str(roboflow_reference))


def test_registered_manifest_type_literals_are_globally_unique() -> None:
    """Roboflow builds a discriminated union over every literal in ``type``."""

    from roboflow_livepeer_blocks import load_blocks

    owners: dict[str, str] = {}
    duplicates: dict[str, list[str]] = {}
    for block in load_blocks():
        manifest = block.get_manifest()
        field = manifest.model_fields["type"]
        for literal in get_args(field.annotation):
            if not isinstance(literal, str):
                continue
            owner = owners.get(literal)
            if owner is not None:
                duplicates.setdefault(literal, [owner]).append(block.__name__)
            else:
                owners[literal] = block.__name__

    assert not duplicates, f"duplicate Roboflow type discriminators: {duplicates}"
