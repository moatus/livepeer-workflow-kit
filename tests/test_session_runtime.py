"""Unit tests for the Session Runtime Plane (``livepeer_roboflow.session_runtime``).

These tests exercise the runtime contract *without* any live runner or live capture:

- ``Session`` / ``SessionState`` lifecycle transitions and ``status.json`` shape.
- ``SessionRuntime.run`` with an INJECTED fake ``engine_runner`` that returns a canned
  meeting result dict, asserting the runtime-owned persistence is produced and schema-valid:
  ``status.json``, ``events.jsonl``, ``artifact-manifest.json``, ``workflow-result.json``,
  and ``search-index/`` (because the meeting-memory pack has ``search.enabled``).
- ``EventLog`` deduplication on ``dedupe_key``.
- ``BudgetTracker`` limit enforcement (``max_duration`` -> ``exceeded`` with a reason).
- An unbounded session with no stop policy raises ``ValueError``.
- ``MediaTimebase`` media-time -> wallclock mapping.

All file writes go to pytest's ``tmp_path``. A real ``meeting-memory`` :class:`Pack` is
loaded via :func:`load_pack` for its *manifest* (search/budget config); its engine is never
run — a fake ``engine_runner`` stands in for the Roboflow ``ExecutionEngine``.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List

import pytest

from livepeer_roboflow.packs import load_pack
from livepeer_roboflow.capabilities import CapabilityBroker, VISION_SCREEN_TASK
from livepeer_roboflow.schemas import (
    ArtifactManifest,
    Event,
    SearchDocument,
    SearchIndex,
)
from livepeer_roboflow.session_runtime import (
    BudgetExceededError,
    BudgetPolicy,
    BudgetTracker,
    EventLog,
    MediaTimebase,
    Session,
    SessionRuntime,
    SessionState,
    RuntimeRecipeRegistry,
    normalize_result,
)
from livepeer_roboflow.session_runtime.runtime import (
    _engine_init_parameters,
    _pack_input_defaults,
)
from roboflow_livepeer_blocks.block import _resolve_true_streaming_client
from roboflow_livepeer_blocks.true_streaming import NemoTrueStreamingWebSocketClient

# Repo root: tests/ -> repo root.
REPO_ROOT = Path(__file__).resolve().parents[1]
PACKS_ROOT = REPO_ROOT / "workflow-packs"
RUNNERS_TOML = REPO_ROOT / "runners.toml"


# --------------------------------------------------------------------------- helpers


def _fixed_clock(start: datetime | None = None) -> Callable[[], datetime]:
    """Return a deterministic UTC clock callable that advances 1 second per call."""

    moment = start or datetime(2026, 6, 14, 0, 0, 0, tzinfo=timezone.utc)
    state = {"now": moment}

    def _clock() -> datetime:
        current = state["now"]
        # advance so successive timestamps differ (updated_at vs created_at, etc.)
        state["now"] = current + timedelta(seconds=1)
        return current

    return _clock


def _transcript_event(session_hint: str, start: float, end: float, speaker: str, text: str) -> Dict[str, Any]:
    """A ready-made ``livepeer.event.v1`` transcript event dict (as the normalizer block emits)."""

    return {
        "schema_version": "livepeer.event.v1",
        "event_type": "meeting.transcript.segment",
        "media_start_seconds": start,
        "media_end_seconds": end,
        "confidence": 0.91,
        "dedupe_key": f"{session_hint}:transcript:{start}:{end}:{speaker}",
        "payload": {"speaker": speaker, "text": text},
    }


def _visual_event(start: float, end: float, text: str) -> Dict[str, Any]:
    """A ready-made ``livepeer.event.v1`` visual event dict."""

    return {
        "schema_version": "livepeer.event.v1",
        "event_type": "meeting.visual.slide",
        "media_start_seconds": start,
        "media_end_seconds": end,
        "confidence": 0.8,
        "payload": {"slide_text": text, "text": text},
    }


def _make_canned_result(tmp_path: Path) -> Dict[str, Any]:
    """Build the canned meeting result dict + create the artifact tmp files it references.

    The runtime's normalizer (``normalize_result``) reads ``transcript_events`` and
    ``visual_events`` plus a set of ``*_path`` fields. We point those at real files under
    ``tmp_path`` so the artifact store copies them and computes checksums.
    """

    work = tmp_path / "engine-out"
    work.mkdir(parents=True, exist_ok=True)

    transcript_path = work / "transcript_events.jsonl"
    transcript_path.write_text(
        '{"text": "Let us review the deployment plan."}\n'
        '{"text": "The pricing slide is next."}\n',
        encoding="utf-8",
    )
    transcript_text_path = work / "transcript.txt"
    transcript_text_path.write_text(
        "Let us review the deployment plan. The pricing slide is next.\n",
        encoding="utf-8",
    )
    slides_path = work / "slides_manifest.json"
    slides_path.write_text(json.dumps({"slides": [{"index": 0, "text": "Pricing"}]}), encoding="utf-8")
    visual_path = work / "visual_events.jsonl"
    visual_path.write_text('{"slide_text": "Pricing slide"}\n', encoding="utf-8")

    return {
        # 2 transcript events (livepeer.event.v1 shaped) ...
        "transcript_events": [
            _transcript_event("sess_x", 12.4, 18.2, "speaker_1", "Let us review the deployment plan."),
            _transcript_event("sess_x", 18.2, 24.0, "speaker_2", "The pricing slide is next."),
        ],
        # ... and 1 visual event.
        "visual_events": [
            _visual_event(20.0, 24.0, "Pricing slide"),
        ],
        # *_path fields -> real tmp files the runtime persists as artifacts.
        "transcript_events_jsonl_path": str(transcript_path),
        "transcript_text_path": str(transcript_text_path),
        "slides_manifest_path": str(slides_path),
        "visual_events_jsonl_path": str(visual_path),
        # passthrough text fields the workflow exposes (ignored by the normalizer).
        "text": "Let us review the deployment plan. The pricing slide is next.",
        "speaker_count": 2,
    }


def _fake_engine_runner(result: Dict[str, Any]) -> Callable[[Any, Dict[str, Any]], Any]:
    """Return an injected engine_runner that records calls and returns ``[result]``.

    The real ExecutionEngine returns a ``list[dict]`` (one per requested output set), so we
    mirror that. Captured calls let tests assert runtime_parameters were built/redirected.
    """

    calls: List[Dict[str, Any]] = []

    def _runner(workflow_definition: Any, runtime_parameters: Dict[str, Any]) -> Any:
        calls.append(
            {
                "workflow_definition": workflow_definition,
                "runtime_parameters": dict(runtime_parameters),
            }
        )
        return [result]

    _runner.calls = calls  # type: ignore[attr-defined]
    return _runner


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


# --------------------------------------------------------------------- SessionState


def test_session_state_transitions_and_terminal() -> None:
    from livepeer_roboflow.session_runtime.timebase import utc_now_iso

    clock = _fixed_clock()
    # Construct with the same fixed clock so created_at/updated_at are comparable.
    session = Session(
        session_id="sess_test",
        pack_id="meeting-memory",
        created_at=utc_now_iso(clock=clock),
    )

    assert session.state is SessionState.CREATED
    assert not session.is_terminal

    session.transition(SessionState.STARTING, clock=clock)
    assert session.state is SessionState.STARTING
    session.transition(SessionState.RUNNING, clock=clock)
    session.transition(SessionState.DRAINING, clock=clock)
    session.transition(SessionState.COMPLETED, clock=clock)

    assert session.state is SessionState.COMPLETED
    assert session.is_terminal
    # updated_at advanced past created_at.
    assert session.updated_at is not None
    assert session.updated_at >= session.created_at


def test_session_transition_accepts_string_state() -> None:
    session = Session(session_id="sess_test")
    session.transition("running")  # type: ignore[arg-type]
    assert session.state is SessionState.RUNNING
    assert str(session.state) == "running"


def test_session_status_json_written_and_schema_sane(tmp_path: Path) -> None:
    clock = _fixed_clock()
    session = Session(session_id="sess_status", pack_id="meeting-memory")
    session.transition(SessionState.STARTING, clock=clock)
    session.timebase = MediaTimebase.now(clock=clock).as_dict()
    session.heartbeat(clock=clock)
    session.counts = {"events": 3, "artifacts": 2, "search_documents": 3}
    session.budget = {"bounded": True, "exceeded": False, "reason": None}

    status_path = tmp_path / "status.json"
    written = session.write_status(status_path)
    assert written == status_path
    assert status_path.is_file()

    status = json.loads(status_path.read_text(encoding="utf-8"))
    # Required keys per BUILD_PLAN §6 status.json contract.
    for key in (
        "session_id",
        "state",
        "pack_id",
        "created_at",
        "updated_at",
        "heartbeat_at",
        "timebase",
        "budget",
        "counts",
    ):
        assert key in status, f"status.json missing {key!r}"

    assert status["session_id"] == "sess_status"
    assert status["pack_id"] == "meeting-memory"
    assert status["state"] == "starting"
    assert status["counts"]["events"] == 3
    assert status["timebase"]["kind"] == "media"
    assert status["timebase"]["session_started_at"].endswith("Z")


# --------------------------------------------------------- SessionRuntime.run (fake)


def test_runtime_run_produces_all_outputs(tmp_path: Path) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    assert pack.manifest.search.enabled is True

    session_dir = tmp_path / "session"
    result_dict = _make_canned_result(tmp_path)
    runner = _fake_engine_runner(result_dict)

    runtime = SessionRuntime(clock=_fixed_clock())
    result = runtime.run(
        pack,
        {"source": "auto", "signaling_server": ""},
        session_dir=session_dir,
        duration_seconds=30,
        engine_runner=runner,
    )

    # The fake engine was actually invoked, and block output dirs were redirected.
    assert len(runner.calls) == 1  # type: ignore[attr-defined]
    rp = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert rp["duration_seconds"] == 30
    assert rp["output_dir"].endswith("work")
    assert Path(rp["output_dir"]).is_dir()

    # Final state is completed.
    assert result.state == "completed"
    assert result.session_id.startswith("sess_")

    # --- status.json ---
    status_path = Path(result.status_path)
    assert status_path.is_file()
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["state"] == "completed"
    assert status["pack_id"] == "meeting-memory"
    assert status["counts"]["events"] == result.event_count
    assert status["session_id"] == result.session_id

    # --- events.jsonl: 3 events (2 transcript + 1 visual), all schema-valid ---
    events_path = Path(result.events_path)
    assert events_path.is_file()
    raw_events = _read_jsonl(events_path)
    assert 2 <= len(raw_events) <= 3
    assert len(raw_events) == 3
    assert result.event_count == 3

    parsed_events = [Event.model_validate(e) for e in raw_events]
    for ev in parsed_events:
        assert ev.schema_version == "livepeer.event.v1"
        assert ev.session_id == result.session_id
        assert ev.event_id
        assert ev.created_at
    event_types = {ev.event_type for ev in parsed_events}
    assert "meeting.transcript.segment" in event_types
    assert "meeting.visual.slide" in event_types

    # --- artifact-manifest.json: livepeer.artifact_manifest.v1 with artifact:// uris ---
    manifest_path = Path(result.artifact_manifest_path)
    assert manifest_path.is_file()
    manifest = ArtifactManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    assert manifest.schema_version == "livepeer.artifact_manifest.v1"
    assert manifest.session_id == result.session_id
    assert manifest.root_uri == f"artifact://{result.session_id}"
    assert manifest.events_uri == f"artifact://{result.session_id}/events.jsonl"
    assert manifest.status_uri == f"artifact://{result.session_id}/status.json"
    assert manifest.artifacts, "expected at least one artifact entry"
    for entry in manifest.artifacts:
        assert entry.uri.startswith("artifact://"), entry.uri
        assert entry.artifact_id
        assert entry.kind
    # The three *_path fields became three artifact entries with copied files + checksums.
    kinds = {entry.kind for entry in manifest.artifacts}
    assert {"transcript", "slides_manifest", "visual"} <= kinds
    for entry in manifest.artifacts:
        assert entry.checksum and entry.checksum.startswith("sha256:")
        # the copied file lives under the session artifacts dir.
        assert entry.local_path and Path(entry.local_path).is_file()

    # --- workflow-result.json ---
    wf_path = Path(result.workflow_result_path)
    assert wf_path.is_file()
    wf = json.loads(wf_path.read_text(encoding="utf-8"))
    assert "events" in wf and "artifacts" in wf and "raw_result" in wf
    # raw_result preserves the canned engine output.
    assert wf["raw_result"][0]["speaker_count"] == 2

    # --- search-index/ (pack.search.enabled) ---
    assert result.search_index_path is not None
    index_path = Path(result.search_index_path)
    assert index_path.is_file()
    index = SearchIndex.model_validate_json(index_path.read_text(encoding="utf-8"))
    assert index.schema_version == "livepeer.search_index.v1"
    assert index.session_id == result.session_id

    documents_path = index_path.parent / "documents.jsonl"
    assert documents_path.is_file()
    docs = _read_jsonl(documents_path)
    assert len(docs) == result.search_doc_count
    assert result.search_doc_count >= 3  # 2 transcript + 1 visual
    parsed_docs = [SearchDocument.model_validate(d) for d in docs]
    doc_kinds = {d.kind for d in parsed_docs}
    assert "transcript" in doc_kinds
    assert "visual" in doc_kinds


def test_runtime_defaults_auto_vdo_signaling_server_from_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    monkeypatch.setenv("VDO_SIGNALING_SERVER_URL", "wss://bridge.env.test:9443")
    runner = _fake_engine_runner(_make_canned_result(tmp_path))

    runtime = SessionRuntime(clock=_fixed_clock())
    runtime.run(
        pack,
        {"source": "auto", "signaling_server": ""},
        session_dir=tmp_path / "session",
        duration_seconds=15,
        engine_runner=runner,
    )

    rp = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert rp["source"] == "auto"
    assert rp["signaling_server"] == "wss://bridge.env.test:9443"


def test_runtime_preserves_explicit_vdo_signaling_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    monkeypatch.setenv("VDO_SIGNALING_SERVER_URL", "wss://bridge.env.test:9443")
    runner = _fake_engine_runner(_make_canned_result(tmp_path))

    runtime = SessionRuntime(clock=_fixed_clock())
    runtime.run(
        pack,
        {"source": "auto", "signaling_server": "wss://bridge.explicit.test:9443"},
        session_dir=tmp_path / "session",
        duration_seconds=15,
        engine_runner=runner,
    )

    rp = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert rp["signaling_server"] == "wss://bridge.explicit.test:9443"


def test_runtime_does_not_default_non_vdo_signaling_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    monkeypatch.setenv("VDO_SIGNALING_SERVER_URL", "wss://bridge.env.test:9443")
    runner = _fake_engine_runner(_make_canned_result(tmp_path))

    runtime = SessionRuntime(clock=_fixed_clock())
    runtime.run(
        pack,
        {"source": "file:///tmp/sample.mp4", "signaling_server": ""},
        session_dir=tmp_path / "session",
        duration_seconds=15,
        engine_runner=runner,
    )

    rp = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert rp["source"] == "file:///tmp/sample.mp4"
    assert rp["signaling_server"] == ""


def test_runtime_pack_input_defaults_are_generic_and_non_null() -> None:
    pack = load_pack("auto-clipper", packs_root=PACKS_ROOT)

    defaults = _pack_input_defaults(pack)

    assert defaults == {
        "max_clips": 3,
        "min_clip_seconds": 15,
        "max_clip_seconds": 60,
        "aspect_ratio": "9:16",
        "ranking_max_total_units": 512,
        "render_width": 1080,
        "render_height": 1920,
        "render_fps": 30,
        "caption_font_size": 52,
    }
    assert "source" not in defaults


def test_runtime_executes_declared_recipe_through_generic_registry(
    tmp_path: Path,
) -> None:
    pack = load_pack("auto-clipper", packs_root=PACKS_ROOT)
    engine = _fake_engine_runner({})
    observed: Dict[str, Any] = {}
    registry = RuntimeRecipeRegistry()

    def _recipe(context: Any, settings: Dict[str, Any]) -> Any:
        observed["settings"] = dict(settings)
        observed["workflow"] = context.run_workflow(str(tmp_path / "materialized.mp4"))
        outputs = tmp_path / "recipe-outputs"
        outputs.mkdir()
        fields = {
            "execution_proof_json_path": outputs / "execution-proof.json",
            "transcript_words_json_path": outputs / "transcript-words.json",
            "ranked_moments_json_path": outputs / "ranked-moments.json",
            "clips_manifest_path": outputs / "clip-manifest.json",
            "publish_manifest_path": outputs / "publish-manifest.json",
        }
        artifacts = []
        for result_field, path in fields.items():
            path.write_text("{}\n", encoding="utf-8")
            artifacts.append(
                {
                    "kind": result_field.removesuffix("_path"),
                    "path": str(path),
                    "result_field": result_field,
                    "step_id": "fake-recipe",
                }
            )
        return {
            **{name: str(path) for name, path in fields.items()},
            "events": [{"event_type": "publish.ready", "payload": {}}],
            "artifacts": artifacts,
            "search_documents": [{"kind": "clip", "text": "Example clip"}],
        }

    registry.register("auto-clipper", "v1", _recipe)
    result = SessionRuntime(
        clock=_fixed_clock(),
        recipe_registry=registry,
    ).run(
        pack,
        {"source": str(tmp_path / "input.mp4"), "provider": "endpoint"},
        session_dir=tmp_path / "session",
        duration_seconds=15,
        engine_runner=engine,
    )

    assert result.state == "completed"
    assert result.event_count == 1
    assert result.search_doc_count == 1
    assert observed["settings"]["max_clips"] == 3
    assert engine.calls[0]["runtime_parameters"]["video_uri"].endswith(  # type: ignore[attr-defined]
        "materialized.mp4"
    )
    manifest = json.loads(Path(result.artifact_manifest_path).read_text())
    assert all(
        row["missing"] is False and str(row["checksum"]).startswith("sha256:")
        for row in manifest["artifacts"]
    )


def test_runtime_run_without_search_skips_index(tmp_path: Path) -> None:
    """When the pack disables search, no search-index/ is produced."""

    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    # Toggle search off on the in-memory manifest (does not touch disk).
    pack.manifest.search.enabled = False

    session_dir = tmp_path / "session"
    runner = _fake_engine_runner(_make_canned_result(tmp_path))

    runtime = SessionRuntime(clock=_fixed_clock())
    result = runtime.run(
        pack,
        {"source": "auto"},
        session_dir=session_dir,
        duration_seconds=15,
        engine_runner=runner,
    )

    assert result.state == "completed"
    assert result.search_index_path is None
    assert result.search_doc_count == 0
    assert not (session_dir / "search-index").exists()
    # events + artifacts still written.
    assert Path(result.events_path).is_file()
    assert Path(result.artifact_manifest_path).is_file()


def test_runtime_injects_session_and_capability_bindings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LIVEPEER_VISION_BACKEND", "remote")
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    broker = CapabilityBroker.from_toml(
        RUNNERS_TOML,
        environ={
            "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL": "http://audio.local:18080",
            "FLORENCE2_RUNNER_URL": "http://vision.local:18081",
        },
    )
    result_dict = _make_canned_result(tmp_path)
    result_dict["transcript_events"][0]["session_id"] = "foreign_session"
    result_dict["transcript_events"][0]["dedupe_key"] = "foreign:segment:1"
    result_dict["pcm_descriptor"] = {
        "schema_version": "livepeer.pcm16_descriptor.v1",
        "kind": "pcm16_audio_stream",
        "descriptor_id": "desc_foreign",
        "session_id": "foreign_session",
        "step_id": "pcm16",
        "uri": "stream://foreign_session/audio/pcm16",
        "timebase": {"kind": "media"},
        "provenance": {},
        "descriptor_envelope": {
            "schema_version": "livepeer.descriptor.v1",
            "descriptor_id": "desc_foreign",
            "session_id": "foreign_session",
            "step_id": "pcm16",
            "kind": "pcm16_audio_stream",
            "timebase": {"kind": "media"},
            "uri": "stream://foreign_session/audio/pcm16",
            "provenance": {},
            "metadata": {},
        },
    }
    runner = _fake_engine_runner(result_dict)

    runtime = SessionRuntime(clock=_fixed_clock())
    result = runtime.run(
        pack,
        {"source": "auto"},
        session_dir=tmp_path / "session",
        broker=broker,
        duration_seconds=12,
        engine_runner=runner,
    )

    rp = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert rp["session_id"] == result.session_id
    assert rp["livepeer_session"]["session_id"] == result.session_id
    assert rp["livepeer_session"]["artifact_root_uri"] == f"artifact://{result.session_id}"
    assert rp["audio_runner_url"] == "http://audio.local:18080"
    assert rp["runner_url"] == "http://audio.local:18080"
    assert rp["audio_runner_ws_url"] == "ws://audio.local:18080/v1/audio/transcriptions/stream"
    assert rp["audio_runner_bounded_url"] == (
        "http://audio.local:18080/v1/audio/transcriptions"
    )
    assert rp["florence2_runner_url"] == ""
    assert rp["vision_analyze_url"] == ""
    assert rp["vision_backend"] == "livepeer_remote"
    assert rp["capabilities"]["audio.transcribe.stream"]["url"] == "http://audio.local:18080"
    assert VISION_SCREEN_TASK not in rp["capabilities"]

    init_params = _engine_init_parameters(rp)
    assert init_params["runner_url"] == "http://audio.local:18080"
    assert init_params["transcription_backend"] == "local"
    assert "florence2_runner_url" not in init_params
    assert init_params["vision_backend"] == "livepeer_remote"
    assert init_params["livepeer_capability"] == "openai:audio-transcriptions"
    assert "vision_capability" not in init_params
    assert "vision_offering" not in init_params
    for key in (
        "runner_url",
        "transcription_backend",
        "vision_backend",
        "livepeer_capability",
    ):
        assert init_params[f"roboflow_livepeer_blocks.{key}"] == init_params[key]

    client_cls, selected_url, client_kwargs = _resolve_true_streaming_client(
        backend=init_params["transcription_backend"],
        local_client_cls=NemoTrueStreamingWebSocketClient,
        runner_url=init_params["runner_url"],
        api_key=None,
        base_url="https://loc.invalid",
        livepeer_capability=init_params["livepeer_capability"],
        livepeer_offering="nemo-meeting",
        duration_seconds=12,
        livepeer_estimated_runway_units=None,
        livepeer_max_total_units=None,
    )
    assert client_cls is NemoTrueStreamingWebSocketClient
    assert selected_url == "http://audio.local:18080"
    assert client_kwargs == {}

    events = _read_jsonl(Path(result.events_path))
    first = events[0]
    assert first["session_id"] == result.session_id
    assert first["payload"]["source_session_id"] == "foreign_session"
    assert first["dedupe_key"].startswith(f"{result.session_id}:")
    workflow_result = json.loads(
        Path(result.workflow_result_path).read_text(encoding="utf-8")
    )
    pcm = workflow_result["raw_result"][0]["pcm_descriptor"]
    assert pcm["session_id"] == result.session_id
    assert pcm["descriptor_envelope"]["session_id"] == result.session_id


@pytest.mark.parametrize("provider", [None, "endpoint", "gateway_sdk"])
def test_paid_provider_vision_ignores_static_runner_binding(
    tmp_path: Path,
    provider: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LIVEPEER_VISION_BACKEND", raising=False)
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    broker = CapabilityBroker.from_toml(
        RUNNERS_TOML,
        environ={
            "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL": "http://audio.local:18080",
            "FLORENCE2_RUNNER_URL": "http://vision.local:18081",
        },
    )
    runner = _fake_engine_runner(_make_canned_result(tmp_path))
    params: Dict[str, Any] = {
        "source": "auto",
        "model_id": "florence-2-large",
        "vision_livepeer_capability": "florence-2",
        "vision_livepeer_offering": "florence-2-large",
        "florence2_runner_url": "http://vision.local:18081",
    }
    if provider is not None:
        params["provider"] = provider

    SessionRuntime(clock=_fixed_clock()).run(
        pack,
        params,
        session_dir=tmp_path / "session",
        broker=broker,
        duration_seconds=12,
        engine_runner=runner,
    )

    runtime_parameters = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert runtime_parameters["vision_backend"] == "livepeer_remote"
    assert runtime_parameters["florence2_runner_url"] == ""
    assert runtime_parameters["vision_runner_url"] == ""
    assert runtime_parameters["vision_analyze_url"] == ""
    assert runtime_parameters["vision_livepeer_capability"] == ""
    assert runtime_parameters["vision_livepeer_offering"] == ""
    assert "model_id" not in runtime_parameters
    assert VISION_SCREEN_TASK not in runtime_parameters["capability_bindings"]


def test_explicit_runner_provider_uses_broker_bound_vision_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LIVEPEER_VISION_BACKEND", "remote")
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    broker = CapabilityBroker.from_toml(
        RUNNERS_TOML,
        environ={
            "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL": "http://audio.local:18080",
            "FLORENCE2_RUNNER_URL": "http://vision.local:18081",
        },
    )
    runner = _fake_engine_runner(_make_canned_result(tmp_path))

    SessionRuntime(clock=_fixed_clock()).run(
        pack,
        {
            "source": "auto",
            "provider": "runner",
        },
        session_dir=tmp_path / "session",
        broker=broker,
        duration_seconds=12,
        engine_runner=runner,
    )

    runtime_parameters = runner.calls[0]["runtime_parameters"]  # type: ignore[attr-defined]
    assert runtime_parameters["provider"] == "runner"
    assert runtime_parameters["audio_transcription_mode"] == "bounded_http_at_eof"
    assert runtime_parameters["audio_runner_bounded_url"] == (
        "http://audio.local:18080/v1/audio/transcriptions"
    )
    assert runtime_parameters["vision_backend"] == "remote"
    assert runtime_parameters["florence2_runner_url"] == "http://vision.local:18081"
    assert runtime_parameters["vision_analyze_url"] == (
        "http://vision.local:18081/v1/vision/analyze"
    )
    assert runtime_parameters["model_id"] == "florence-2-large"
    assert runtime_parameters["vision_livepeer_capability"] == "florence-2"
    assert runtime_parameters["vision_livepeer_offering"] == "florence-2-large"
    assert runtime_parameters["capability_bindings"][VISION_SCREEN_TASK]["url"] == (
        "http://vision.local:18081"
    )


def test_runtime_does_not_swallow_required_broker_resolution_failure(
    tmp_path: Path,
) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)

    class BrokenBroker:
        def resolve(self, task: str) -> Any:
            raise KeyError(task)

    with pytest.raises(RuntimeError, match="required capability 'audio.transcribe.stream'"):
        SessionRuntime(clock=_fixed_clock()).run(
            pack,
            {"source": "auto"},
            session_dir=tmp_path / "session",
            broker=BrokenBroker(),
            duration_seconds=10,
            engine_runner=_fake_engine_runner(_make_canned_result(tmp_path)),
        )


def test_runtime_missing_required_artifact_fails_status(tmp_path: Path) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    result_dict = _make_canned_result(tmp_path)
    result_dict["transcript_events_jsonl_path"] = str(tmp_path / "missing-transcript.jsonl")

    runtime = SessionRuntime(clock=_fixed_clock())
    with pytest.raises(FileNotFoundError, match="required artifact 'transcript'"):
        runtime.run(
            pack,
            {"source": "auto"},
            session_dir=tmp_path / "session",
            duration_seconds=10,
            engine_runner=_fake_engine_runner(result_dict),
        )

    status = json.loads((tmp_path / "session" / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "failed"
    assert "missing-transcript.jsonl" in status["error"]


def test_runtime_omitted_required_artifact_field_fails(tmp_path: Path) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    result_dict = _make_canned_result(tmp_path)
    result_dict.pop("transcript_events_jsonl_path")

    with pytest.raises(FileNotFoundError, match="required artifact 'transcript'"):
        SessionRuntime(clock=_fixed_clock()).run(
            pack,
            {"source": "auto"},
            session_dir=tmp_path / "session",
            duration_seconds=10,
            engine_runner=_fake_engine_runner(result_dict),
        )

    status = json.loads((tmp_path / "session" / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "failed"


def test_runtime_omitted_degradable_artifacts_complete_degraded(tmp_path: Path) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    result_dict = _make_canned_result(tmp_path)
    result_dict.pop("slides_manifest_path")
    result_dict.pop("visual_events_jsonl_path")

    result = SessionRuntime(clock=_fixed_clock()).run(
        pack,
        {"source": "auto"},
        session_dir=tmp_path / "session",
        duration_seconds=10,
        engine_runner=_fake_engine_runner(result_dict),
    )

    assert result.state == "completed"
    assert result.degraded is True
    assert len(result.degradation_reasons) == 2
    status = json.loads(Path(result.status_path).read_text(encoding="utf-8"))
    assert status["degraded"] is True
    manifest = json.loads(
        Path(result.artifact_manifest_path).read_text(encoding="utf-8")
    )
    assert manifest["degraded"] is True
    missing = [artifact for artifact in manifest["artifacts"] if artifact["missing"]]
    assert {artifact["kind"] for artifact in missing} == {"slides_manifest", "visual"}


def test_runtime_interrupts_blocking_runner_when_duration_budget_expires(
    tmp_path: Path,
) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    pack.manifest.runtime.max_duration_seconds = 0.05
    pack.manifest.runtime.heartbeat_seconds = 0.01
    pack.manifest.runtime.cancellation_grace_seconds = 0.5

    class BlockingRunner:
        def __init__(self) -> None:
            self.started = threading.Event()
            self.cancelled = threading.Event()
            self.stopped = threading.Event()
            self.cancel_reason = ""

        def __call__(self, _workflow: Any, _params: Dict[str, Any]) -> Any:
            self.started.set()
            self.cancelled.wait(timeout=5.0)
            self.stopped.set()
            return [{}]

        def cancel(self, reason: str = "") -> None:
            self.cancel_reason = reason
            self.cancelled.set()

    runner = BlockingRunner()
    with pytest.raises(BudgetExceededError, match="max_duration_seconds"):
        SessionRuntime().run(
            pack,
            {"source": "auto"},
            session_dir=tmp_path / "session",
            duration_seconds=10,
            engine_runner=runner,
        )

    assert runner.started.is_set()
    assert runner.cancelled.is_set()
    assert runner.stopped.is_set()
    assert "max_duration_seconds" in runner.cancel_reason
    status = json.loads((tmp_path / "session" / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "expired"


def test_runtime_enforces_artifact_budget_and_expires(tmp_path: Path) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    pack.manifest.runtime.budget.max_artifact_mb = 0.000001

    runtime = SessionRuntime(clock=_fixed_clock())
    with pytest.raises(BudgetExceededError, match="max_artifact_mb"):
        runtime.run(
            pack,
            {"source": "auto"},
            session_dir=tmp_path / "session",
            duration_seconds=10,
            engine_runner=_fake_engine_runner(_make_canned_result(tmp_path)),
        )

    status = json.loads((tmp_path / "session" / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "expired"
    assert status["budget"]["exceeded"] is True
    assert "max_artifact_mb" in status["budget"]["reason"]


def test_runtime_enforces_usage_reported_cost_before_artifact_drain(
    tmp_path: Path,
) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    pack.manifest.runtime.budget.max_cost_usd = 0.01
    result_dict = _make_canned_result(tmp_path)
    result_dict["usage"] = {"cost_usd": 0.02, "gpu_seconds": 1.5}

    with pytest.raises(BudgetExceededError, match="max_cost_usd"):
        SessionRuntime(clock=_fixed_clock()).run(
            pack,
            {"source": "auto"},
            session_dir=tmp_path / "session",
            duration_seconds=10,
            engine_runner=_fake_engine_runner(result_dict),
        )

    status = json.loads((tmp_path / "session" / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "expired"
    assert status["budget"]["cost_usd"] == 0.02
    assert status["budget"]["gpu_seconds"] == 1.5


def test_runtime_run_failure_records_failed_status(tmp_path: Path) -> None:
    """An engine that raises drives the session to FAILED and records status.json."""

    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    session_dir = tmp_path / "session"

    def _boom(workflow_definition: Any, runtime_parameters: Dict[str, Any]) -> Any:
        raise RuntimeError("engine exploded")

    runtime = SessionRuntime(clock=_fixed_clock())
    with pytest.raises(RuntimeError, match="engine exploded"):
        runtime.run(
            pack,
            {"source": "auto"},
            session_dir=session_dir,
            duration_seconds=10,
            engine_runner=_boom,
        )

    status_path = session_dir / "status.json"
    assert status_path.is_file()
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["state"] == "failed"
    assert "engine exploded" in status.get("error", "")


def test_runtime_run_unbounded_without_stop_policy_raises(tmp_path: Path) -> None:
    """An unbounded session with no stop condition must raise ValueError.

    We use a lightweight fake pack whose runtime has no max_duration and an empty budget,
    and request bounded=False with duration_seconds=None.
    """

    class _FakeBudget:
        max_cost_usd = None
        max_gpu_seconds = None
        max_artifact_mb = None

    class _FakeRuntime:
        bounded = False
        max_duration_seconds = None
        idle_timeout_seconds = None
        budget = _FakeBudget()

    class _FakeSearch:
        enabled = False

    class _FakePack:
        pack_id = "unbounded-fake"
        runtime = _FakeRuntime()
        search = _FakeSearch()
        workflow = {"version": "1.0", "inputs": [], "steps": [], "outputs": []}

    runtime = SessionRuntime(clock=_fixed_clock())
    with pytest.raises(ValueError, match="unbounded session requires a stop policy"):
        runtime.run(
            _FakePack(),
            {"source": "auto"},
            session_dir=tmp_path / "session",
            duration_seconds=None,
            bounded=False,
            engine_runner=_fake_engine_runner({}),
        )

    # The runtime recorded a failed status before re-raising.
    status_path = tmp_path / "session" / "status.json"
    assert status_path.is_file()
    status = json.loads(status_path.read_text(encoding="utf-8"))
    assert status["state"] == "failed"


# ------------------------------------------------------------------- EventLog dedupe


def test_event_log_dedupes_on_dedupe_key(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl")

    event = {
        "schema_version": "livepeer.event.v1",
        "event_id": "evt_1",
        "session_id": "sess_123",
        "event_type": "meeting.transcript.segment",
        "created_at": "2026-06-14T00:00:15.000Z",
        "dedupe_key": "sess_123:transcript:12.4:18.2:speaker_1",
        "payload": {"text": "hello"},
    }
    # Same dedupe_key with a different event_id -> still a duplicate.
    duplicate = dict(event, event_id="evt_2", payload={"text": "hello again"})

    first = log.append(event)
    second = log.append(duplicate)

    assert first is not None
    assert second is None  # duplicate ignored
    assert log.count == 1

    written = _read_jsonl(tmp_path / "events.jsonl")
    assert len(written) == 1
    assert written[0]["event_id"] == "evt_1"


def test_event_log_extend_counts_only_new(tmp_path: Path) -> None:
    log = EventLog(tmp_path / "events.jsonl")
    events = [
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_a",
            "session_id": "sess_1",
            "event_type": "x",
            "created_at": "2026-06-14T00:00:00.000Z",
            "dedupe_key": "k1",
        },
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_b",
            "session_id": "sess_1",
            "event_type": "x",
            "created_at": "2026-06-14T00:00:01.000Z",
            "dedupe_key": "k1",  # duplicate
        },
        {
            "schema_version": "livepeer.event.v1",
            "event_id": "evt_c",
            "session_id": "sess_1",
            "event_type": "x",
            "created_at": "2026-06-14T00:00:02.000Z",
            "dedupe_key": "k2",
        },
    ]
    written = log.extend(events)
    assert written == 2
    assert log.count == 2


def test_normalize_derived_transcript_dedupe_key_is_runtime_owned() -> None:
    session = Session(session_id="sess_runtime")
    normalized = normalize_result(
        session,
        {
            "transcript_events": [
                {
                    "start": 1.0,
                    "end": 2.0,
                    "speaker": "speaker_1",
                    "text": "hello",
                    "dedupe_key": "foreign_session:transcript:1.0:2.0:speaker_1",
                }
            ]
        },
    )

    event = normalized["events"][0]
    assert event["session_id"] == "sess_runtime"
    assert event["dedupe_key"] == "sess_runtime:foreign_session:transcript:1.0:2.0:speaker_1"


def test_normalize_replaces_numeric_runner_created_at_with_runtime_timestamp() -> None:
    session = Session(
        session_id="sess_runtime",
        created_at="2026-06-14T00:00:00.000Z",
    )
    normalized = normalize_result(
        session,
        {
            "transcript_events": [
                {
                    "schema_version": "livepeer.true_streaming_transcript_event.v1",
                    "event_type": "session.snapshot",
                    "created_at": 1785200145.0790365,
                }
            ]
        },
    )

    created_at = normalized["events"][0]["created_at"]
    assert normalized["events"][0]["schema_version"] == "livepeer.event.v1"
    assert isinstance(created_at, str)
    assert created_at.endswith("Z")


def test_normalize_preserves_generic_recipe_outputs_with_runtime_identity() -> None:
    session = Session(session_id="sess_runtime")
    normalized = normalize_result(
        session,
        [
            {
                "events": [
                    {
                        "session_id": "sess_foreign",
                        "event_type": "clip.selected",
                        "dedupe_key": "clip:1",
                        "payload": {"title": "First clip"},
                    }
                ],
                "artifacts": [
                    {
                        "kind": "captioned_clip",
                        "path": "/tmp/clip-1.mp4",
                        "result_field": "clip_1",
                        "mime_type": "video/mp4",
                    }
                ],
                "search_documents": [
                    {
                        "session_id": "sess_foreign",
                        "kind": "clip",
                        "text": "First clip",
                    }
                ],
            },
            {
                "events": [{"event_type": "publish.ready", "payload": {}}],
                "search_documents": [{"kind": "clip", "text": "Second clip"}],
            },
        ],
    )

    assert [event["event_type"] for event in normalized["events"]] == [
        "clip.selected",
        "publish.ready",
    ]
    assert all(event["session_id"] == "sess_runtime" for event in normalized["events"])
    assert normalized["events"][0]["dedupe_key"] == "sess_runtime:clip:1"
    assert normalized["events"][0]["payload"]["source_session_id"] == "sess_foreign"
    assert normalized["artifacts"] == [
        {
            "kind": "captioned_clip",
            "path": "/tmp/clip-1.mp4",
            "result_field": "clip_1",
            "mime_type": "video/mp4",
            "step_id": "runtime_recipe",
        }
    ]
    assert len(normalized["search_documents"]) == 2
    assert all(
        document["session_id"] == "sess_runtime"
        and document["schema_version"] == "livepeer.search_document.v1"
        and document["doc_id"]
        for document in normalized["search_documents"]
    )


# ----------------------------------------------------------- BudgetTracker enforce


def test_budget_tracker_max_duration_exceeded() -> None:
    policy = BudgetPolicy(max_duration_seconds=60.0, bounded=True)
    # Inject a controllable monotonic clock.
    clock_state = {"t": 1000.0}
    tracker = BudgetTracker(policy=policy, _clock=lambda: clock_state["t"]).start()

    # Within budget at t = +30s.
    clock_state["t"] = 1030.0
    exceeded, reason = tracker.check()
    assert exceeded is False
    assert reason is None

    # Past the limit at t = +61s.
    clock_state["t"] = 1061.0
    exceeded, reason = tracker.check()
    assert exceeded is True
    assert reason is not None
    assert "max_duration_seconds" in reason


def test_budget_tracker_cost_and_gpu_limits() -> None:
    policy = BudgetPolicy(max_cost_usd=2.0, max_gpu_seconds=600.0, bounded=True)
    tracker = BudgetTracker(policy=policy).start()

    assert tracker.check()[0] is False

    tracker.add_cost(2.5)
    exceeded, reason = tracker.check()
    assert exceeded is True
    assert "max_cost_usd" in reason

    # A fresh tracker for the gpu limit.
    tracker2 = BudgetTracker(policy=BudgetPolicy(max_gpu_seconds=600.0, bounded=True)).start()
    tracker2.add_gpu_seconds(601.0)
    exceeded2, reason2 = tracker2.check()
    assert exceeded2 is True
    assert "max_gpu_seconds" in reason2


def test_budget_tracker_snapshot_shape() -> None:
    policy = BudgetPolicy(max_cost_usd=2.0, max_gpu_seconds=600.0, bounded=True)
    tracker = BudgetTracker(policy=policy).start()
    snap = tracker.snapshot()
    for key in (
        "bounded",
        "max_cost_usd",
        "max_gpu_seconds",
        "elapsed_seconds",
        "cost_usd",
        "gpu_seconds",
        "exceeded",
        "reason",
    ):
        assert key in snap
    assert snap["bounded"] is True
    assert snap["exceeded"] is False


def test_budget_policy_unbounded_requires_stop_condition() -> None:
    # No limits + unbounded -> error.
    with pytest.raises(ValueError, match="unbounded session requires a stop policy"):
        BudgetPolicy(bounded=False)

    # An unbounded session WITH a max_duration is fine.
    policy = BudgetPolicy(bounded=False, max_duration_seconds=120.0)
    assert policy.bounded is False
    assert policy.max_duration_seconds == 120.0


def test_budget_policy_from_pack_budget_unbounded_no_stop_raises() -> None:
    """The from_pack_budget path also enforces the unbounded stop-policy invariant."""

    with pytest.raises(ValueError, match="unbounded session requires a stop policy"):
        BudgetPolicy.from_pack_budget(
            {"max_cost_usd": None, "max_gpu_seconds": None},
            bounded=False,
            max_duration_seconds=None,
        )


def test_budget_policy_from_pack_budget_reads_meeting_pack(tmp_path: Path) -> None:
    pack = load_pack("meeting-memory", packs_root=PACKS_ROOT)
    policy = BudgetPolicy.from_pack_budget(
        pack.manifest.runtime.budget,
        bounded=pack.manifest.runtime.bounded,
        max_duration_seconds=30,
    )
    assert policy.max_cost_usd == 2.0
    assert policy.max_gpu_seconds == 600.0
    assert policy.max_duration_seconds == 30.0
    assert policy.bounded is True


# --------------------------------------------------------------------- MediaTimebase


def test_media_timebase_mapping() -> None:
    tb = MediaTimebase(
        session_started_at="2026-06-14T00:00:00.000Z",
        media_time_zero_wallclock="2026-06-14T00:00:03.250Z",
    )
    # media_time 0 maps to the zero-wallclock anchor.
    assert tb.media_to_wallclock(0.0) == "2026-06-14T00:00:03.250Z"
    # +12.4s offset.
    assert tb.media_to_wallclock(12.4) == "2026-06-14T00:00:15.650Z"

    as_dict = tb.as_dict()
    assert as_dict["kind"] == "media"
    assert as_dict["session_started_at"] == "2026-06-14T00:00:00.000Z"
    assert as_dict["media_time_zero_wallclock"] == "2026-06-14T00:00:03.250Z"


def test_media_timebase_defaults_zero_to_started_at() -> None:
    tb = MediaTimebase(session_started_at="2026-06-14T01:02:03.000Z")
    # With no explicit media_time_zero, it equals session_started_at.
    assert tb.zero_wallclock == "2026-06-14T01:02:03.000Z"
    assert tb.media_to_wallclock(0.0) == "2026-06-14T01:02:03.000Z"
    assert tb.media_to_wallclock(1.5) == "2026-06-14T01:02:04.500Z"


def test_media_timebase_now_uses_injected_clock() -> None:
    clock = _fixed_clock(datetime(2026, 6, 14, 5, 0, 0, tzinfo=timezone.utc))
    tb = MediaTimebase.now(clock=clock)
    assert tb.kind == "media"
    assert tb.session_started_at == "2026-06-14T05:00:00.000Z"
    assert tb.zero_wallclock == tb.session_started_at
