"""Focused proof for the external Moatus capability extension path."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from tests.support.paths import repo_root


ROOT = repo_root(__file__)
PLUGIN_PROJECT = ROOT / "extensions" / "moatus-workflows-plugin"
PLUGIN_MODULE = "moatus_workflows_plugin"
STREAM_BLOCK = (
    "moatus_workflows_plugin/audio_diarized_transcription_stream@v1"
)
BATCH_BLOCK = "moatus_workflows_plugin/audio_diarized_transcribe@v1"


@pytest.fixture(scope="module")
def installed_plugin(tmp_path_factory: pytest.TempPathFactory) -> Path:
    install_root = tmp_path_factory.mktemp("installed-moatus-plugin")
    project = install_root / "project"
    shutil.copytree(PLUGIN_PROJECT, project)
    site = install_root / "site"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-deps",
            "--no-build-isolation",
            "--target",
            str(site),
            str(project),
        ],
        cwd=ROOT,
        check=False,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return site


def _run_installed(site: Path, source: str) -> dict[str, object]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(site), str(ROOT), env.get("PYTHONPATH", "")]
    )
    env["WORKFLOWS_PLUGINS"] = PLUGIN_MODULE
    env["LIVEPEER_GATEWAY_SIGNER_URL"] = "https://signer.invalid"
    env["LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON"] = (
        '{"Authorization":"Bearer offline-fixture"}'
    )
    completed = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(source)],
        cwd=ROOT,
        env=env,
        check=False,
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_installed_external_plugin_is_imported_discovered_and_statically_validated(
    installed_plugin: Path,
) -> None:
    observed = _run_installed(
        installed_plugin,
        f"""
        import importlib.metadata
        import json

        import {PLUGIN_MODULE} as plugin
        from livepeer_roboflow.block_catalog import (
            list_installed_blocks,
            workflow_needs_livepeer_runtime,
        )
        from livepeer_roboflow.capabilities.bundles import (
            validate_bundle_profile_declarations,
        )
        from livepeer_roboflow.capabilities.registry import build_capability_registry
        from livepeer_roboflow.extensions import load_installed_livepeer_capabilities
        from livepeer_roboflow.finite_workflow import validate_public_workflow

        workflow = {{
            "version": "1.0",
            "inputs": [],
            "steps": [{{
                "type": "{STREAM_BLOCK}",
                "name": "transcribe",
                "pcm16_base64": "AAAAAA==",
                "stream_key": "static-fixture",
            }}],
            "outputs": [{{
                "type": "JsonField",
                "name": "text",
                "selector": "$steps.transcribe.text",
            }}],
        }}
        declaration = load_installed_livepeer_capabilities()
        bundles = declaration.bundles
        validate_bundle_profile_declarations(
            declaration.manifest_roots[0], bundles=bundles
        )
        validate_public_workflow(workflow, require_stock_parser=True)
        installed = list_installed_blocks()
        wanted = {{"{STREAM_BLOCK}", "{BATCH_BLOCK}"}}
        discovered = [
            item for item in installed if item["discriminator"] in wanted
        ]
        registry = build_capability_registry(
            include_block_metadata=False,
            endpoint_configured=False,
            gateway_configured=False,
        )
        diarization = registry.search(feature="diarization")
        stream_matches = registry.search(
            capability="audio.diarized_transcription.stream"
        )
        distributions = {{
            distribution.metadata["Name"]
            for distribution in importlib.metadata.distributions(
                path=[{str(installed_plugin)!r}]
            )
        }}
        print(json.dumps({{
            "distribution_installed": "moatus-workflows-plugin-fixture" in distributions,
            "module_file": plugin.__file__,
            "block_types": [item["discriminator"] for item in discovered],
            "block_sources": [item["source"] for item in discovered],
            "bundle_connections": [
                bundle.default_profile().connection_type for bundle in bundles
            ],
            "diarization_capabilities": sorted(
                {{entry.capability for entry in diarization}}
            ),
            "stream_offerings": [entry.offering for entry in stream_matches],
            "verification": [
                json.loads(path.read_text())["verification"]["status"]
                for path in sorted(plugin.capability_manifest_root().glob("*.json"))
            ],
            "validated": True,
            "needs_runtime": workflow_needs_livepeer_runtime(workflow),
        }}, sort_keys=True))
        """,
    )

    assert observed["distribution_installed"] is True
    assert str(installed_plugin) in str(observed["module_file"])
    assert observed["block_types"] == [BATCH_BLOCK, STREAM_BLOCK]
    assert observed["block_sources"] == [PLUGIN_MODULE, PLUGIN_MODULE]
    assert observed["bundle_connections"] == [
        "persistent_websocket",
        "multipart_http",
    ]
    assert observed["diarization_capabilities"] == [
        "audio.diarized_transcription.batch",
        "audio.diarized_transcription.stream",
    ]
    assert observed["stream_offerings"] == [
        "moatus/audio-diarized-transcription-stream",
        "nemo-diarized-asr",
    ]
    assert observed["verification"] == [
        "unverified",
        "unverified",
        "unverified",
    ]
    assert observed["validated"] is True
    assert observed["needs_runtime"] is True


def test_external_block_receives_runtime_selects_profile_adapter_and_executes_fake_sdk(
    installed_plugin: Path,
) -> None:
    observed = _run_installed(
        installed_plugin,
        f"""
        import asyncio
        import base64
        import json
        from types import SimpleNamespace
        import websockets.asyncio.client as websocket_client

        import {PLUGIN_MODULE} as plugin
        import livepeer_roboflow.runtime as runtime_module
        from livepeer_roboflow import workflow_executor
        from livepeer_roboflow.finite_workflow import FiniteWorkflowError

        class FakeSocket:
            def __init__(self):
                self.sent = []
                self.events = [
                    {{"event_type": "session.snapshot", "session_id": "fixture", "duration_seconds": 0}},
                    {{"event_type": "audio.frame.received", "session_id": "fixture", "audio_bytes": 4}},
                    {{"event_type": "speaker.update", "session_id": "fixture", "speaker": "speaker_0"}},
                    {{"event_type": "transcript.segment", "session_id": "fixture", "speaker": "speaker_0", "text": "hello world", "start": 0.0, "end": 0.000125}},
                    {{"event_type": "transcript.session.finished", "session_id": "fixture", "duration_seconds": 0.000125}},
                ]

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, traceback):
                return False

            async def send(self, value):
                self.sent.append(value)

            async def recv(self):
                return json.dumps(self.events.pop(0))

        class FakeConnector:
            def __init__(self):
                self.socket = FakeSocket()
                self.calls = []

            def __call__(self, uri, **kwargs):
                self.calls.append({{"uri": uri, **kwargs}})
                return self.socket

        class FakeSession:
            app_url = "https://runner.invalid/app"

            def __init__(self):
                self.close_count = 0

            async def aclose(self):
                self.close_count += 1

        class FakeSDK:
            def __init__(self):
                self.session = FakeSession()
                self.reserve_calls = []
                self.runner_call_count = 0

            async def reserve_session(
                self,
                *,
                app,
                timeout,
                max_price=None,
                payment_authorizer=None,
                **kwargs,
            ):
                self.reserve_calls.append({{
                    "app": app,
                    "timeout": timeout,
                    "max_price": max_price,
                    "has_authorizer": callable(payment_authorizer),
                }})
                return self.session

            async def runner_selector(self, **kwargs):
                raise AssertionError("persistent and blocked multipart paths do not select runners")

            async def call_runner(self, *, payload=None, stream=False, **kwargs):
                self.runner_call_count += 1
                raise AssertionError("blocked multipart path must not call the SDK")

        sdk = FakeSDK()
        connector = FakeConnector()
        websocket_client.connect = connector
        saved_create = runtime_module.create_livepeer_runtime
        runtime_module.detect_gateway_sdk_spend_controls = lambda sdk_override=None: (
            runtime_module.GatewaySDKSpendControls(
                sdk=sdk,
                available=True,
                missing_capabilities=(),
            )
        )
        gateway_env = {{
            "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
            "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{{"Authorization":"Bearer offline-fixture"}}',
        }}
        workflow = {{
            "version": "1.0",
            "inputs": [],
            "steps": [{{
                "type": "{STREAM_BLOCK}",
                "name": "transcribe",
                "pcm16_base64": base64.b64encode(b"\\x00\\x00\\x01\\x00").decode("ascii"),
                "stream_key": "fixture",
                "frame_bytes": 4,
            }}],
            "outputs": [
                {{"type": "JsonField", "name": "text", "selector": "$steps.transcribe.text"}},
                {{"type": "JsonField", "name": "speakers", "selector": "$steps.transcribe.speakers"}},
            ],
        }}
        runtime = saved_create(
            provider="gateway_sdk",
            max_price_wei=None,
            timeout_seconds="30",
            environ=gateway_env,
        )
        engine = workflow_executor._stock_engine(
            workflow,
            workflow_executor.livepeer_runtime_init_parameters(runtime),
            True,
        )
        try:
            outputs = engine.run(runtime_parameters={{}})
        finally:
            runtime_module.close_runtime_sync(runtime)

        batch_error = None
        reserve_count_before_batch = len(sdk.reserve_calls)
        batch_runtime = saved_create(
            provider="gateway_sdk",
            max_price_wei=None,
            timeout_seconds="30",
            environ=gateway_env,
        )
        try:
            asyncio.run(batch_runtime.execute_capability(
                "audio.diarized_transcription.batch",
                {{
                    "audio_base64": base64.b64encode(b"RIFFfixture").decode("ascii"),
                    "filename": "fixture.wav",
                    "content_type": "audio/wav",
                }},
            ))
        except FiniteWorkflowError as error:
            batch_error = {{"code": error.code, "summary": error.summary}}
        finally:
            asyncio.run(batch_runtime.aclose())

        print(json.dumps({{
            "outputs": outputs,
            "runtime_close_count": runtime.close_count,
            "reserve_calls": sdk.reserve_calls,
            "session_close_count": sdk.session.close_count,
            "connector_calls": connector.calls,
            "sent_binary_frames": sum(isinstance(value, bytes) for value in connector.socket.sent),
            "sent_finish": json.loads(connector.socket.sent[-1]),
            "batch_error": batch_error,
            "batch_reserved": len(sdk.reserve_calls) != reserve_count_before_batch,
            "runner_call_count": sdk.runner_call_count,
        }}, sort_keys=True))
        """,
    )

    assert observed["outputs"] == [
        {"speakers": ["speaker_0"], "text": "hello world"}
    ]
    assert observed["runtime_close_count"] == 1
    assert len(observed["reserve_calls"]) == 1
    assert observed["reserve_calls"][0]["app"] == (
        "moatus/audio-diarized-transcription-stream"
    )
    assert observed["reserve_calls"][0]["has_authorizer"] is True
    assert observed["reserve_calls"][0]["max_price"] is None
    assert 0 < observed["reserve_calls"][0]["timeout"] <= 30
    assert observed["session_close_count"] == 1
    assert observed["connector_calls"][0]["uri"] == (
        "wss://runner.invalid/app/v1/audio/transcriptions/stream"
        "?session_id=fixture&sample_rate=16000"
    )
    assert observed["sent_binary_frames"] == 1
    assert observed["sent_finish"] == {"type": "finish"}
    assert observed["batch_error"] == {
        "code": "audio_multipart_body_not_implemented",
        "summary": (
            "multipart request body construction is not yet implemented for "
            "moatus/audio-diarized-transcription"
        ),
    }
    assert observed["batch_reserved"] is False
    assert observed["runner_call_count"] == 0


def test_nemo_profile_selection_reserves_nemo_and_runs_retained_stream(
    installed_plugin: Path,
) -> None:
    observed = _run_installed(
        installed_plugin,
        f"""
        import asyncio
        import json
        import time
        from types import SimpleNamespace
        import websockets.asyncio.client as websocket_client

        import livepeer_roboflow.runtime as runtime_module
        from livepeer_roboflow.runtime import (
            create_livepeer_runtime,
            create_streaming_capability_driver,
            resolve_streaming_capability_profile,
        )

        CAPABILITY = "audio.diarized_transcription.stream"
        PROFILE = "livepeer.audio-diarized-transcription.websocket@v1"
        APPLICATION = "nemo-diarized-asr"

        class FakeSocket:
            def __init__(self):
                self.sent = []
                self.close_count = 0
                self.events = asyncio.Queue()
                self.events.put_nowait({{
                    "event_type": "session.snapshot",
                    "session_id": "nemo-fixture",
                    "duration_seconds": 0,
                }})

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, traceback):
                self.close_count += 1
                return False

            async def send(self, value):
                self.sent.append(value)
                if isinstance(value, bytes):
                    await self.events.put({{
                        "event_type": "speaker.update",
                        "session_id": "nemo-fixture",
                        "speaker": "speaker_0",
                        "speaker_confidence": 0.98,
                    }})
                    await self.events.put({{
                        "event_type": "transcript.segment",
                        "session_id": "nemo-fixture",
                        "speaker": "speaker_0",
                        "text": "profile selected",
                        "start": 0.0,
                        "end": 0.000125,
                        "is_final": True,
                    }})
                else:
                    assert json.loads(value) == {{"type": "finish"}}
                    await self.events.put({{
                        "event_type": "transcript.session.finished",
                        "session_id": "nemo-fixture",
                        "duration_seconds": 0.000125,
                    }})

            async def recv(self):
                return json.dumps(await self.events.get())

        class FakeConnector:
            def __init__(self):
                self.socket = FakeSocket()
                self.calls = []

            def __call__(self, uri, **kwargs):
                self.calls.append({{"uri": uri, **kwargs}})
                return self.socket

        class FakeSession:
            app_url = "https://runner.invalid/app"

            def __init__(self):
                self.close_count = 0

            async def aclose(self):
                self.close_count += 1

        class FakeSDK:
            def __init__(self):
                self.session = FakeSession()
                self.reserve_calls = []

            async def reserve_session(
                self,
                *,
                app,
                timeout,
                max_price=None,
                payment_authorizer=None,
                **kwargs,
            ):
                self.reserve_calls.append({{
                    "app": app,
                    "timeout": timeout,
                    "max_price": max_price,
                    "has_authorizer": callable(payment_authorizer),
                }})
                return self.session

            async def runner_selector(self, **kwargs):
                raise AssertionError("retained WebSocket selection must reserve the profile app")

            async def call_runner(self, **kwargs):
                raise AssertionError("retained WebSocket selection must not call a runner")

        async def scenario():
            sdk = FakeSDK()
            connector = FakeConnector()
            websocket_client.connect = connector
            runtime_module.detect_gateway_sdk_spend_controls = lambda sdk_override=None: (
                runtime_module.GatewaySDKSpendControls(
                    sdk=sdk,
                    available=True,
                    missing_capabilities=(),
                )
            )
            gateway_env = {{
                "LIVEPEER_GATEWAY_SIGNER_URL": "https://signer.invalid",
                "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": '{{"Authorization":"Bearer offline-fixture"}}',
                "WORKFLOWS_PLUGINS": "{PLUGIN_MODULE}",
            }}
            status = resolve_streaming_capability_profile(
                capability=CAPABILITY,
                profile_id=PROFILE,
                application=APPLICATION,
                provider="gateway_sdk",
                environ=gateway_env,
                sdk=sdk,
            )
            driver = create_streaming_capability_driver(
                capability=CAPABILITY,
                profile_id=PROFILE,
                application=APPLICATION,
                environ=gateway_env,
            )
            validation_errors = []
            base_stream_inputs = {{
                "sample_rate": 16000,
                "channels": 1,
                "sample_format": "pcm_s16le",
                "frame_bytes": 4,
                "operation_timeout_seconds": 1,
            }}
            for invalid in (
                {{"language": "fr"}},
                {{"preset": "general"}},
                {{"max_speakers": 5}},
            ):
                try:
                    await driver.prepare_stream(
                        {{**base_stream_inputs, **invalid}},
                        deadline=time.monotonic() + 5,
                    )
                except Exception as error:
                    validation_errors.append(getattr(error, "code", ""))
            runtime = create_livepeer_runtime(
                provider="gateway_sdk",
                max_price_wei=None,
                timeout_seconds="30",
                allow_unpriced_gateway_spend=True,
                environ=gateway_env,
            )
            stream = await runtime.open_stream(
                driver,
                {{
                    "sample_rate": 16000,
                    "channels": 1,
                    "sample_format": "pcm_s16le",
                    "frame_bytes": 4,
                    "stream_key": "nemo-fixture",
                    "language": "en",
                    "preset": "meeting",
                    "max_speakers": 3,
                    "operation_timeout_seconds": 1,
                }},
            )
            events = stream.events()
            collected = [await events.__anext__()]
            await stream.send(SimpleNamespace(pcm=b"\\x00\\x00\\x01\\x00"))
            await stream.finish()
            collected.extend([event async for event in events])
            await runtime.aclose()
            return {{
                "status": {{
                    "executable": status.executable,
                    "profile_available": status.profile_available,
                    "connector_available": status.connector_available,
                    "application": status.application,
                    "profile_id": status.profile_id,
                }},
                "driver_app": driver.app,
                "validation_errors": validation_errors,
                "reserve_calls": sdk.reserve_calls,
                "session_close_count": sdk.session.close_count,
                "connector_calls": connector.calls,
                "socket_close_count": connector.socket.close_count,
                "sent_binary_frames": sum(
                    isinstance(value, bytes) for value in connector.socket.sent
                ),
                "sent_finish": json.loads(connector.socket.sent[-1]),
                "events": collected,
                "runtime_close_count": runtime.close_count,
            }}

        print(json.dumps(asyncio.run(scenario()), sort_keys=True))
        """,
    )

    assert observed["status"] == {
        "application": "nemo-diarized-asr",
        "connector_available": True,
        "executable": True,
        "profile_available": True,
        "profile_id": "livepeer.audio-diarized-transcription.websocket@v1",
    }
    assert observed["driver_app"] == "nemo-diarized-asr"
    assert observed["validation_errors"] == [
        "audio_stream_language_invalid",
        "audio_stream_preset_invalid",
        "audio_stream_max_speakers_invalid",
    ]
    assert len(observed["reserve_calls"]) == 1
    assert observed["reserve_calls"][0]["app"] == "nemo-diarized-asr"
    assert observed["reserve_calls"][0]["has_authorizer"] is True
    assert observed["reserve_calls"][0]["max_price"] is None
    assert 0 < observed["reserve_calls"][0]["timeout"] <= 30
    assert observed["connector_calls"] == [
        {
            "max_size": 1048576,
            "uri": (
                "wss://runner.invalid/app/v1/audio/transcriptions/stream"
                "?session_id=nemo-fixture&language=en&preset=meeting"
                "&max_speakers=3&sample_rate=16000"
            ),
        }
    ]
    assert observed["sent_binary_frames"] == 1
    assert observed["sent_finish"] == {"type": "finish"}
    assert [event["event_type"] for event in observed["events"]] == [
        "session.snapshot",
        "speaker.update",
        "transcript.segment",
        "transcript.session.finished",
    ]
    assert observed["events"][1]["speaker_confidence"] == 0.98
    assert observed["events"][2]["is_final"] is True
    assert observed["session_close_count"] == 1
    assert observed["socket_close_count"] == 1
    assert observed["runtime_close_count"] == 1


def test_multipart_driver_fails_before_empty_sdk_request(
    installed_plugin: Path,
) -> None:
    observed = _run_installed(
        installed_plugin,
        f"""
        import asyncio
        import json

        from {PLUGIN_MODULE}.drivers import (
            MoatusAudioDiarizedMultipartDriver,
            MoatusAudioProtocolError,
        )

        class Application:
            def __init__(self):
                self.called = False

            async def execute(self, **kwargs):
                self.called = True
                return kwargs

        async def main():
            application = Application()
            driver = MoatusAudioDiarizedMultipartDriver()
            try:
                await driver.invoke(application, {{"audio_base64": "AAAA"}})
            except MoatusAudioProtocolError as error:
                result = {{
                    "code": error.code,
                    "summary": error.summary,
                    "application_called": application.called,
                }}
            else:
                result = {{"application_called": application.called}}
            print(json.dumps(result, sort_keys=True))

        asyncio.run(main())
        """,
    )

    assert observed == {
        "application_called": False,
        "code": "audio_multipart_body_not_implemented",
        "summary": (
            "multipart request body construction is not yet implemented for "
            "moatus/audio-diarized-transcription"
        ),
    }
