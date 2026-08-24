"""Stock ``InferencePipeline`` registered-block and package boundary coverage."""


from __future__ import annotations

import ast
import base64
import inspect
from pathlib import Path
import subprocess
import sys
from typing import Any
import zipfile

from livepeer_roboflow.block_catalog import (
    describe_installed_block,
    livepeer_runtime_init_parameters,
)
from livepeer_roboflow.inference_environment import (
    DEFAULT_WORKFLOWS_PLUGIN,
    configure_workflow_only_inference,
)
from roboflow_livepeer_blocks import load_blocks
from tests.support.paths import repo_root
from tests.support.stock_pipeline import (
    EXPECTED_BOUNDED_MEDIA_FIELDS,
    LIVEPEER_AUDIO,
    LIVEPEER_AUDIO_ASR,
    LIVEPEER_AUDIO_STEM,
    LIVEPEER_GATEWAY_CALL,
    LIVEPEER_IMAGE,
    LIVEPEER_AUDIO_TTS,
    LIVEPEER_IMAGE_BACKGROUND,
    LIVEPEER_IMAGE_UPSCALE,
    LIVEPEER_LOCAL_MEDIA_TRIM,
    LIVEPEER_TEXT,
    LIVEPEER_TEXT_TO_IMAGE,
    PIPELINE_INPUT_MATRIX,
    CloseCountingRuntime,
    _default_livepeer_block_discriminators,
    _import_from_names,
    _package_name_for_path,
    _terminate_and_join_pipeline,
)

ROOT = repo_root(__file__)


def _registered_block_pipeline_workflow(
    discriminator: str,
    tmp_path: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    inputs: list[dict[str, Any]] = [
        {"type": "WorkflowImage", "name": "image"},
        {"type": "WorkflowVideoMetadata", "name": "video_metadata"},
    ]
    parameters: dict[str, Any] = {}

    def parameter(name: str, default: Any) -> str:
        inputs.append(
            {
                "type": "WorkflowParameter",
                "name": name,
                "default_value": default,
            }
        )
        parameters[name] = default
        return f"$inputs.{name}"

    media_path = str(tmp_path / "bounded-media.wav")
    image_base64 = base64.b64encode(b"not-real-image-but-not-executed").decode("ascii")
    audio_base64 = base64.b64encode(b"RIFFnot-real-audio").decode("ascii")
    step: dict[str, Any] = {"type": discriminator, "name": "livepeer"}
    output_selector = "$steps.livepeer.result"

    if discriminator == LIVEPEER_IMAGE:
        step.update({"image": "$inputs.image"})
        output_selector = "$steps.livepeer.status"
    elif discriminator == LIVEPEER_TEXT:
        step.update({"prompt": parameter("prompt", "hello")})
        output_selector = "$steps.livepeer.text"
    elif discriminator == LIVEPEER_GATEWAY_CALL:
        step.update(
            {
                "app": parameter("app", "test/app"),
                "payload": parameter("payload", {"ok": True}),
            }
        )
        output_selector = "$steps.livepeer.content"
    elif discriminator == LIVEPEER_AUDIO:
        step.update({"audio_path": parameter("audio_path", media_path)})
        output_selector = "$steps.livepeer.text"
    elif discriminator == LIVEPEER_AUDIO_ASR:
        step.update(
            {
                "audio_base64": parameter("audio_base64", audio_base64),
                "media_type": parameter("audio_media_type", "audio/wav"),
            }
        )
        output_selector = "$steps.livepeer.text"
    elif discriminator == LIVEPEER_AUDIO_STEM:
        step.update(
            {
                "audio_base64": parameter("stem_audio_base64", audio_base64),
                "media_type": parameter("stem_media_type", "audio/wav"),
            }
        )
        output_selector = "$steps.livepeer.stem_names"
    elif discriminator == LIVEPEER_AUDIO_TTS:
        step.update({"text": parameter("tts_text", "hello")})
        output_selector = "$steps.livepeer.audio_url"
    elif discriminator == LIVEPEER_IMAGE_BACKGROUND:
        step.update(
            {
                "image_base64": parameter("background_image_base64", image_base64),
                "media_type": parameter("background_media_type", "image/png"),
            }
        )
        output_selector = "$steps.livepeer.image_base64"
    elif discriminator == LIVEPEER_IMAGE_UPSCALE:
        step.update(
            {
                "image_base64": parameter("upscale_image_base64", image_base64),
                "media_type": parameter("upscale_media_type", "image/png"),
            }
        )
        output_selector = "$steps.livepeer.image_base64"
    elif discriminator == LIVEPEER_TEXT_TO_IMAGE:
        step.update({"prompt": parameter("image_prompt", "draw a fixture")})
        output_selector = "$steps.livepeer.image_url"
    elif discriminator == LIVEPEER_LOCAL_MEDIA_TRIM:
        step.update(
            {
                "media_path": parameter("trim_media_path", media_path),
                "transcript_chunks": parameter(
                    "trim_chunks",
                    [{"start": 0.0, "end": 1.0, "text": "hello"}],
                ),
                "output_dir": parameter("trim_output_dir", str(tmp_path / "clips")),
            }
        )
        output_selector = "$steps.livepeer.clip_path"
    else:  # pragma: no cover - matrix completeness should prevent this
        raise AssertionError(f"unhandled block discriminator {discriminator}")

    workflow = {
        "version": "1.0",
        "inputs": inputs,
        "steps": [step],
        "outputs": [
            {
                "type": "JsonField",
                "name": "value",
                "selector": output_selector,
            }
        ],
    }
    return workflow, parameters

def test_default_registered_block_pipeline_input_matrix_is_complete() -> None:
    registered = _default_livepeer_block_discriminators()

    assert registered == set(PIPELINE_INPUT_MATRIX)
    for discriminator, required_input in PIPELINE_INPUT_MATRIX.items():
        entry = describe_installed_block(discriminator)
        compatibility = entry["pipeline_compatibility"]
        assert compatibility["stock_inference_pipeline"] is True
        assert compatibility["required_input"] == required_input
        assert compatibility["meaningful_per_frame"] is (
            required_input == "per_frame_image"
        )
        if required_input == "per_frame_image":
            assert compatibility["stock_supplied_inputs"] == ["WorkflowImage"]
            assert compatibility["per_frame_image_fields"] == ["image"]
        else:
            assert compatibility["stock_supplied_inputs"] == []
        if discriminator in EXPECTED_BOUNDED_MEDIA_FIELDS:
            assert compatibility["bounded_media_fields"] == (
                EXPECTED_BOUNDED_MEDIA_FIELDS[discriminator]
            )
            for field in EXPECTED_BOUNDED_MEDIA_FIELDS[discriminator]:
                assert field in compatibility["notes"]
        if discriminator in {
            LIVEPEER_AUDIO_ASR,
            LIVEPEER_AUDIO,
            LIVEPEER_AUDIO_STEM,
        }:
            assert "does not supply a live audio track" in compatibility["notes"]
        if discriminator == LIVEPEER_AUDIO:
            assert "audio_url" not in compatibility["notes"]
            assert "audio_base64" not in compatibility["notes"]


def test_default_registered_blocks_initialize_in_stock_pipeline_host(
    finite_video_source: Path,
    tmp_path: Path,
) -> None:
    configure_workflow_only_inference(plugin=DEFAULT_WORKFLOWS_PLUGIN)
    from inference import InferencePipeline

    runtime = CloseCountingRuntime()
    init_parameters = livepeer_runtime_init_parameters(runtime)

    for discriminator in _default_livepeer_block_discriminators():
        workflow, parameters = _registered_block_pipeline_workflow(
            discriminator,
            tmp_path,
        )
        pipeline = InferencePipeline.init_with_workflow(
            video_reference=str(finite_video_source),
            workflow_specification=workflow,
            image_input_name="image",
            video_metadata_input_name="video_metadata",
            workflows_parameters=parameters,
            workflow_init_parameters=init_parameters,
            on_prediction=lambda _prediction, _frame: None,
            max_fps=30,
            serialize_results=True,
        )
        _terminate_and_join_pipeline(pipeline)

    assert runtime.calls == 0
    assert runtime.close_count == 0


def test_registered_blocks_do_not_own_runtime_provider_or_lifecycle() -> None:
    forbidden = {
        "create_livepeer_runtime",
        "close_runtime_sync",
        "RunLimits",
        "authorized_wei",
        "unpriced_authorization_count",
        "_paid_operations_opened",
        "LivepeerModulesProvider",
        "from_env(",
        ".aclose(",
    }
    for block in load_blocks():
        source = inspect.getsource(block)
        for term in forbidden:
            assert term not in source, f"{block.__name__} contains {term}"


def test_pipeline_integration_imports_no_forbidden_runtime_or_private_modules() -> None:
    relative = "livepeer_roboflow/workflow_pipeline.py"
    source = (ROOT / relative).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=relative)
    forbidden_terms = {
        "SessionRuntime",
        "AVInferencePipelineRunner",
        "InferencePipelineWorkflowRunner",
        "CV2VideoFrameProducer",
        "MediaSession",
        "MediaTimeline",
        "VideoPort",
        "AudioPort",
        "AudioFrame",
        "roboflow-inference",
        "references/roboflow-inference",
    }
    for term in forbidden_terms:
        assert term not in source
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for module in _import_from_names(node, package="livepeer_roboflow"):
                assert not module.startswith("inference.core")
                assert "session_runtime" not in module
                assert not module.startswith("livepeer_roboflow.ingest")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("inference.core")
                assert "session_runtime" not in alias.name
                assert "livepeer_roboflow.ingest" not in alias.name


def test_phase6_package_imports_no_deleted_runtime_or_pipeline_modules() -> None:
    forbidden_import_fragments = {
        "livepeer_roboflow.session_runtime",
        "livepeer_roboflow.ingest.pipeline",
        "livepeer_roboflow.ingest.pts",
    }
    scanned = [
        *sorted((ROOT / "livepeer_roboflow").rglob("*.py")),
        *sorted((ROOT / "roboflow_livepeer_blocks").rglob("*.py")),
    ]
    assert scanned

    for path in scanned:
        if "__pycache__" in path.parts:
            continue
        relative = str(path.relative_to(ROOT))
        package_name = _package_name_for_path(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.ImportFrom):
                imported.extend(_import_from_names(node, package=package_name))
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            for name in imported:
                assert not any(
                    fragment in name for fragment in forbidden_import_fragments
                ), f"{relative} imports deleted Phase 6 module {name}"


def test_phase6_has_exactly_two_stock_hosts_and_no_old_pipeline_entrypoint() -> None:
    assert (ROOT / "livepeer_roboflow/workflow_executor.py").is_file()
    assert (ROOT / "livepeer_roboflow/workflow_pipeline.py").is_file()
    assert not (ROOT / "livepeer_roboflow/ingest/pipeline.py").exists()

    package_init = (ROOT / "livepeer_roboflow/ingest/__init__.py").read_text(
        encoding="utf-8"
    )
    for obsolete in (
        "AVInferencePipelineRunner",
        "InferencePipelineWorkflowRunner",
        "RuntimeAudioTranscriptionRunner",
    ):
        assert obsolete not in package_init

    host_imports = {
        "livepeer_roboflow/workflow_executor.py": "ExecutionEngine",
        "livepeer_roboflow/workflow_pipeline.py": "InferencePipeline",
    }
    for relative, expected in host_imports.items():
        source = (ROOT / relative).read_text(encoding="utf-8")
        assert expected in source
    assert "InferencePipeline" not in (
        ROOT / "livepeer_roboflow/workflow_executor.py"
    ).read_text(encoding="utf-8")


def test_phase6_cli_runtime_construction_is_shared_by_hosts() -> None:
    production = [
        path
        for path in (ROOT / "livepeer_roboflow").rglob("*.py")
        if "__pycache__" not in path.parts
    ]
    direct_factory_calls: list[str] = []
    cli_runtime_helper_calls: list[str] = []
    init_parameter_helpers: list[str] = []
    init_parameter_definitions: list[str] = []
    for path in production:
        relative = str(path.relative_to(ROOT))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.FunctionDef)
                and node.name == "livepeer_runtime_init_parameters"
            ):
                init_parameter_definitions.append(relative)
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "create_livepeer_runtime"
                ):
                    direct_factory_calls.append(relative)
                if (
                    isinstance(func, ast.Name)
                    and func.id == "create_cli_livepeer_runtime"
                ):
                    cli_runtime_helper_calls.append(relative)
                if (
                    isinstance(func, ast.Name)
                    and func.id == "livepeer_runtime_init_parameters"
                ):
                    init_parameter_helpers.append(relative)

    assert direct_factory_calls == ["livepeer_roboflow/workflow_executor.py"]
    assert sorted(set(cli_runtime_helper_calls)) == [
        "livepeer_roboflow/cli.py",
        "livepeer_roboflow/workflow_executor.py",
        "livepeer_roboflow/workflow_pipeline.py",
    ]
    assert init_parameter_definitions == ["livepeer_roboflow/block_catalog.py"]
    host_helper_calls = {
        item
        for item in init_parameter_helpers
        if item
        in {
            "livepeer_roboflow/workflow_executor.py",
            "livepeer_roboflow/workflow_pipeline.py",
        }
    }
    assert sorted(host_helper_calls) == [
        "livepeer_roboflow/workflow_executor.py",
        "livepeer_roboflow/workflow_pipeline.py",
    ]


def test_phase6_built_wheel_contains_no_deleted_pipeline_modules(
    tmp_path: Path,
) -> None:
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            ".",
            "-w",
            str(tmp_path),
        ],
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout
    wheels = sorted(tmp_path.glob("roboflow_livepeer_blocks-*.whl"))
    assert len(wheels) == 1
    with zipfile.ZipFile(wheels[0]) as archive:
        names = set(archive.namelist())

    forbidden = {
        "livepeer_roboflow/session_runtime/",
        "livepeer_roboflow/ingest/pipeline.py",
        "livepeer_roboflow/ingest/pts.py",
    }
    for name in names:
        assert not any(name.startswith(item) for item in forbidden)
    assert "livepeer_roboflow/workflow_executor.py" in names
    assert "livepeer_roboflow/workflow_pipeline.py" in names
    assert any(
        name.endswith("skills/livepeer-workflow-construction/SKILL.md")
        for name in names
    )
    assert any(
        name.endswith("example-workflows/stock-pipeline-frame-history.json")
        for name in names
    )


def test_core_packages_import_no_optional_media_application_package() -> None:
    forbidden_import_fragments = {
        "livepeer_roboflow_live_media",
        "livepeer_roboflow.live_media",
        "livepeer_roboflow.media_application",
        "livepeer_roboflow.meeting_application",
        "livepeer_roboflow.media_coordinator",
        "livepeer_roboflow.meeting_coordinator",
        "livepeer_roboflow.coordinator",
    }
    scanned = [
        *sorted((ROOT / "livepeer_roboflow").rglob("*.py")),
        *sorted((ROOT / "roboflow_livepeer_blocks").rglob("*.py")),
    ]
    assert scanned
    assert (ROOT / "livepeer_roboflow_live_media").is_dir()
    assert "livepeer_roboflow_live_media" in forbidden_import_fragments

    for path in scanned:
        if "__pycache__" in path.parts:
            continue
        relative = str(path.relative_to(ROOT))
        package_name = _package_name_for_path(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.ImportFrom):
                imported.extend(_import_from_names(node, package=package_name))
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            for name in imported:
                assert not any(
                    fragment in name for fragment in forbidden_import_fragments
                ), f"{relative} imports optional application package {name}"


