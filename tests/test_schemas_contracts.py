"""Contract tests for the platform schema models (``livepeer_roboflow.schemas``).

These assert the durable, portable contracts described in
``LIVEPEER_ROBOFLOW_CENTRIC_BLOCK_ARCHITECTURE.md`` and ``BUILD_PLAN.md`` §2:

* every pydantic model round-trips (``model_validate(model.model_dump()) == model``),
* ``export_jsonschema.write_all`` writes JSON Schema files into a tmp tree, and
* the spec's literal example payloads for ``DescriptorEnvelope``, ``MediaDescriptor``,
  ``PCM16Descriptor``, ``FrameBatchDescriptor``, ``Event``, ``ArtifactManifest``,
  ``SearchIndex``/``SearchDocument``, and ``PackManifest`` validate against the models.

They run inside the workbench image (pydantic available); no runners or network needed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from livepeer_roboflow.schemas import (
    SCHEMA_VERSIONS,
    ArtifactEntry,
    ArtifactManifest,
    CapabilityMetadata,
    CapabilityRef,
    DescriptorEnvelope,
    Event,
    FrameBatchDescriptor,
    FrameRef,
    MediaAudioTrack,
    MediaDescriptor,
    MediaVideoTrack,
    PackManifest,
    PCM16Descriptor,
    Provenance,
    SearchDocument,
    SearchIndex,
    SourceRef,
    Timebase,
)
from livepeer_roboflow.schemas import export_jsonschema


REPO_ROOT = Path(__file__).resolve().parents[1]
PACK_MANIFEST_PATH = REPO_ROOT / "workflow-packs" / "meeting-memory" / "pack.yaml"


# ---------------------------------------------------------------------------
# Spec example payloads (lifted verbatim from the architecture spec).
# ---------------------------------------------------------------------------

DESCRIPTOR_ENVELOPE_EXAMPLE = {
    "schema_version": "livepeer.descriptor.v1",
    "descriptor_id": "desc_01J",
    "session_id": "sess_01J",
    "step_id": "screen_capture",
    "kind": "livepeer.frame_batch",
    "timebase": {"kind": "media", "start_seconds": 12.0, "end_seconds": 16.0},
    "uri": "artifact://sess_01J/frames/batch_0001",
    "mime_type": "application/json",
    "checksum": "sha256:abc",
    "provenance": {
        "source_descriptor_id": "desc_01J",
        "producer": "livepeer_screen_slide_capture@1.0.0",
    },
    "metadata": {},
}

MEDIA_DESCRIPTOR_EXAMPLE = {
    "schema_version": "livepeer.media_descriptor.v1",
    "descriptor_id": "desc_media",
    "session_id": "sess_123",
    "source_type": "vdo_ninja",
    "source_ref": "stream_x",
    "audio": {
        "uri": "stream://sess_123/audio/main",
        "codec": "pcm16",
        "sample_rate": 16000,
        "channels": 1,
    },
    "video": {"uri": "stream://sess_123/video/main", "width": 1280, "height": 720},
    "timebase": {"kind": "media"},
    "metadata": {},
}

PCM16_DESCRIPTOR_EXAMPLE = {
    "schema_version": "livepeer.pcm16_descriptor.v1",
    "descriptor_id": "desc_pcm",
    "session_id": "sess_123",
    "uri": "stream://sess_123/audio/pcm16",
    "sample_rate": 16000,
    "channels": 1,
    "frame_duration_seconds": 0.08,
    "source_descriptor_id": "desc_media",
}

FRAME_BATCH_DESCRIPTOR_EXAMPLE = {
    "schema_version": "livepeer.frame_batch_descriptor.v1",
    "descriptor_id": "desc_frames",
    "session_id": "sess_123",
    "uri": "artifact://sess_123/frames/batch_0001.json",
    "frames": [
        {
            "frame_id": "frame_000001",
            "uri": "artifact://sess_123/frames/frame_000001.jpg",
            "timestamp_seconds": 12.0,
            "width": 1280,
            "height": 720,
            "checksum": "sha256:def",
        }
    ],
}

EVENT_EXAMPLE = {
    "schema_version": "livepeer.event.v1",
    "event_id": "evt_01J",
    "session_id": "sess_123",
    "event_type": "meeting.transcript.segment",
    "producer_step_id": "stream_transcription",
    "created_at": "2026-06-14T00:00:15.000Z",
    "media_start_seconds": 12.4,
    "media_end_seconds": 18.2,
    "confidence": 0.93,
    "dedupe_key": "sess_123:transcript:12.4:18.2:speaker_1",
    "source_refs": [{"descriptor_id": "desc_pcm", "uri": "stream://sess_123/audio/pcm16"}],
    "artifact_refs": [],
    "causal_event_ids": [],
    "payload": {"speaker": "speaker_1", "text": "Let's review the deployment plan."},
}

ARTIFACT_MANIFEST_EXAMPLE = {
    "schema_version": "livepeer.artifact_manifest.v1",
    "session_id": "sess_123",
    "root_uri": "artifact://sess_123",
    "status_uri": "artifact://sess_123/status.json",
    "events_uri": "artifact://sess_123/events.jsonl",
    "workflow_result_uri": "artifact://sess_123/workflow-result.json",
    "artifacts": [
        {
            "artifact_id": "art_transcript_001",
            "kind": "transcript",
            "uri": "artifact://sess_123/transcripts/transcript.json",
            "mime_type": "application/json",
            "checksum": "sha256:abc",
            "created_by_step_id": "transcript_events",
            "retention_policy": "default",
        }
    ],
}

SEARCH_INDEX_EXAMPLE = {
    "schema_version": "livepeer.search_index.v1",
    "session_id": "sess_123",
    "index_id": "idx_default",
    "uri": "memory://sess_123/search/default",
    "indexed_event_count": 120,
    "indexed_artifact_count": 18,
    "embedding_model": "capability:text.embed",
    "metadata": {},
}

SEARCH_DOCUMENT_EXAMPLE = {
    "schema_version": "livepeer.search_document.v1",
    "doc_id": "doc_001",
    "session_id": "sess_123",
    "kind": "transcript",
    "text": "Let's review the deployment plan.",
    "media_start_seconds": 12.4,
    "media_end_seconds": 18.2,
    "source_event_id": "evt_01J",
    "metadata": {},
}

CAPABILITY_METADATA_EXAMPLE = {
    "task": "vision.screen_understanding",
    "version": "1.0.0",
    "transports": ["http"],
    "auth": {"type": "bearer"},
    "health_url": "https://runner.example/healthz",
    "readiness": {"model_loaded": True},
    "pricing": {"unit": "image", "price_usd": 0.0005},
    "latency_class": "interactive",
    "region": "us-east",
    "model_constraints": {"supports_batch": False, "max_image_pixels": 4194304},
    "fallback_policy": {
        "allowed": True,
        "compatible_tasks": ["vision.image_captioning"],
    },
}


# ---------------------------------------------------------------------------
# Round-trip: every model -> dump -> validate -> equal.
# ---------------------------------------------------------------------------


def _round_trip(model):
    """Dump a model and re-validate it; assert structural + JSON equality."""

    cls = type(model)
    reloaded = cls.model_validate(model.model_dump())
    assert reloaded == model
    # JSON round-trip (by alias, since PackInput/PackOutput alias ``schema``).
    json_text = model.model_dump_json(by_alias=True)
    via_json = cls.model_validate(json.loads(json_text))
    assert via_json.model_dump() == model.model_dump()
    return reloaded


def test_envelope_models_round_trip():
    timebase = Timebase(kind="media", start_seconds=12.0, end_seconds=16.0)
    _round_trip(timebase)
    _round_trip(Provenance(source_descriptor_id="desc_x", producer="block@1.0.0"))
    _round_trip(SourceRef(descriptor_id="desc_x", uri="stream://s/audio"))
    envelope = DescriptorEnvelope.model_validate(DESCRIPTOR_ENVELOPE_EXAMPLE)
    _round_trip(envelope)


def test_descriptor_models_round_trip():
    _round_trip(MediaAudioTrack())
    _round_trip(MediaVideoTrack(uri="stream://s/video", width=1280, height=720))
    _round_trip(MediaDescriptor.model_validate(MEDIA_DESCRIPTOR_EXAMPLE))
    _round_trip(PCM16Descriptor.model_validate(PCM16_DESCRIPTOR_EXAMPLE))
    _round_trip(FrameRef(frame_id="f1", uri="artifact://s/f1.jpg", timestamp_seconds=1.0))
    _round_trip(FrameBatchDescriptor.model_validate(FRAME_BATCH_DESCRIPTOR_EXAMPLE))


def test_event_and_artifact_models_round_trip():
    _round_trip(Event.model_validate(EVENT_EXAMPLE))
    _round_trip(
        ArtifactEntry(
            artifact_id="art_1",
            kind="transcript",
            uri="artifact://s/t.json",
        )
    )
    _round_trip(ArtifactManifest.model_validate(ARTIFACT_MANIFEST_EXAMPLE))


def test_search_models_round_trip():
    _round_trip(SearchDocument.model_validate(SEARCH_DOCUMENT_EXAMPLE))
    _round_trip(SearchIndex.model_validate(SEARCH_INDEX_EXAMPLE))


def test_capability_models_round_trip():
    _round_trip(CapabilityRef(task="vision.screen_understanding", version="^1.0", transport="http"))
    _round_trip(CapabilityMetadata.model_validate(CAPABILITY_METADATA_EXAMPLE))


def test_pack_manifest_round_trips_from_spec_example():
    # The spec's pack.yaml example, expressed as a dict (yaml.safe_load equivalent).
    spec_pack = {
        "pack_id": "meeting-memory",
        "version": "0.1.0",
        "workflow": "workflow.json",
        "inputs": {
            "source": {"schema": "livepeer.input.media_source.v1", "required": True},
            "duration_seconds": {"type": "integer", "default": 60},
        },
        "outputs": {
            "events": {"schema": "livepeer.event.v1"},
            "artifacts": {"schema": "livepeer.artifact_manifest.v1"},
            "search": {"schema": "livepeer.search_index.v1"},
        },
        "capabilities": {
            "required": [
                {"task": "audio.transcribe.stream", "version": "^1.0", "transport": "websocket"},
                {"task": "vision.screen_understanding", "version": "^1.0", "transport": "http"},
            ],
            "optional": [
                {"task": "text.summarize", "version": "^1.0"},
                {"task": "text.embed", "version": "^1.0"},
            ],
        },
        "runtime": {
            "bounded": True,
            "default_duration_seconds": 60,
            "max_duration_seconds": 3600,
            "timebase": "media",
            "heartbeat_seconds": 5,
            "retry_policy": "standard-streaming",
            "budget": {"max_cost_usd": 2.00, "max_gpu_seconds": 600},
        },
        "artifacts": {"retention_days": 30, "default_sink": "local", "signed_urls": False},
        "search": {
            "enabled": True,
            "index_events": True,
            "index_transcript": True,
            "index_visual_context": True,
        },
        "compatibility": {"roboflow_blocks": "^0.1", "livepeer_session_runtime": "^0.1"},
        "tests": {
            "golden_fixtures": ["fixtures/meeting-60s"],
            "acceptance": [
                "events-jsonl-valid",
                "artifact-manifest-valid",
                "search-index-valid",
            ],
        },
    }
    manifest = PackManifest.model_validate(spec_pack)
    assert manifest.pack_id == "meeting-memory"
    assert manifest.inputs["source"].schema_ == "livepeer.input.media_source.v1"
    assert manifest.inputs["source"].required is True
    assert manifest.outputs["events"].schema_ == "livepeer.event.v1"
    assert manifest.runtime.budget.max_cost_usd == 2.0
    assert manifest.runtime.budget.max_gpu_seconds == 600
    assert [c.task for c in manifest.capabilities.required] == [
        "audio.transcribe.stream",
        "vision.screen_understanding",
    ]
    assert [c.task for c in manifest.capabilities.optional] == [
        "text.summarize",
        "text.embed",
    ]
    assert manifest.search.enabled is True
    # Round-trips with aliases preserved (``schema`` not ``schema_``).
    reloaded = PackManifest.model_validate(manifest.model_dump(by_alias=True))
    assert reloaded == manifest
    dumped = manifest.model_dump(by_alias=True)
    assert dumped["inputs"]["source"]["schema"] == "livepeer.input.media_source.v1"


def test_pack_manifest_validates_registered_runtime_recipe_shape():
    manifest = PackManifest.model_validate(
        {
            "pack_id": "auto-clipper",
            "runtime": {
                "recipe": {
                    "name": "auto-clipper",
                    "version": "v1",
                    "settings": {
                        "max_clips": 3,
                        "min_clip_seconds": 15,
                        "max_clip_seconds": 60,
                        "aspect_ratio": "9:16",
                        "ranking_max_total_units": 1,
                    },
                }
            },
        }
    )

    assert manifest.runtime.recipe is not None
    assert manifest.runtime.recipe.name == "auto-clipper"
    assert manifest.runtime.recipe.settings["max_clips"] == 3


# ---------------------------------------------------------------------------
# Schema-version literals + spec example validation.
# ---------------------------------------------------------------------------


def test_schema_version_literals_match_registry():
    # Build with required fields and assert the literal defaults agree with SCHEMA_VERSIONS.
    envelope = DescriptorEnvelope(
        descriptor_id="d", session_id="s", step_id="x", kind="k"
    )
    assert envelope.schema_version == SCHEMA_VERSIONS["descriptor"]
    media = MediaDescriptor(descriptor_id="d", session_id="s", source_type="vdo_ninja")
    assert media.schema_version == SCHEMA_VERSIONS["media_descriptor"]
    pcm = PCM16Descriptor(descriptor_id="d", session_id="s")
    assert pcm.schema_version == SCHEMA_VERSIONS["pcm16_descriptor"]
    frames = FrameBatchDescriptor(descriptor_id="d", session_id="s")
    assert frames.schema_version == SCHEMA_VERSIONS["frame_batch_descriptor"]
    event = Event(
        event_id="e", session_id="s", event_type="t", created_at="2026-06-14T00:00:00Z"
    )
    assert event.schema_version == SCHEMA_VERSIONS["event"]
    manifest = ArtifactManifest(session_id="s", root_uri="artifact://s")
    assert manifest.schema_version == SCHEMA_VERSIONS["artifact_manifest"]
    index = SearchIndex(session_id="s", index_id="idx_default")
    assert index.schema_version == SCHEMA_VERSIONS["search_index"]
    doc = SearchDocument(doc_id="d", session_id="s", kind="transcript")
    assert doc.schema_version == SCHEMA_VERSIONS["search_document"]


@pytest.mark.parametrize(
    "model_cls, payload, version_field",
    [
        (DescriptorEnvelope, DESCRIPTOR_ENVELOPE_EXAMPLE, "livepeer.descriptor.v1"),
        (MediaDescriptor, MEDIA_DESCRIPTOR_EXAMPLE, "livepeer.media_descriptor.v1"),
        (PCM16Descriptor, PCM16_DESCRIPTOR_EXAMPLE, "livepeer.pcm16_descriptor.v1"),
        (
            FrameBatchDescriptor,
            FRAME_BATCH_DESCRIPTOR_EXAMPLE,
            "livepeer.frame_batch_descriptor.v1",
        ),
        (Event, EVENT_EXAMPLE, "livepeer.event.v1"),
        (ArtifactManifest, ARTIFACT_MANIFEST_EXAMPLE, "livepeer.artifact_manifest.v1"),
        (SearchIndex, SEARCH_INDEX_EXAMPLE, "livepeer.search_index.v1"),
        (SearchDocument, SEARCH_DOCUMENT_EXAMPLE, "livepeer.search_document.v1"),
    ],
)
def test_spec_example_payloads_validate(model_cls, payload, version_field):
    model = model_cls.model_validate(payload)
    assert model.schema_version == version_field
    # The reserialized model still validates (deep round-trip through the example).
    assert model_cls.model_validate(model.model_dump()) == model


def test_event_example_carries_durable_fields():
    event = Event.model_validate(EVENT_EXAMPLE)
    assert event.event_id and event.session_id and event.producer_step_id
    assert event.media_start_seconds == 12.4 and event.media_end_seconds == 18.2
    assert event.dedupe_key == "sess_123:transcript:12.4:18.2:speaker_1"
    assert event.source_refs and event.source_refs[0].descriptor_id == "desc_pcm"
    assert event.payload["speaker"] == "speaker_1"


def test_artifact_manifest_example_maps_runtime_owned_uris():
    manifest = ArtifactManifest.model_validate(ARTIFACT_MANIFEST_EXAMPLE)
    assert manifest.root_uri == "artifact://sess_123"
    assert manifest.events_uri.endswith("events.jsonl")
    assert manifest.workflow_result_uri.endswith("workflow-result.json")
    assert manifest.artifacts[0].kind == "transcript"
    assert manifest.artifacts[0].uri.startswith("artifact://sess_123/")


# ---------------------------------------------------------------------------
# JSON Schema export.
# ---------------------------------------------------------------------------


def test_write_all_emits_jsonschema_files_to_tmp(tmp_path):
    out_dir = tmp_path / "schemas"
    written = export_jsonschema.write_all(out_dir)

    assert written, "write_all returned no paths"
    # Every declared model maps to a file under the right subdirectory.
    for subdir, name in export_jsonschema._MODELS:
        target = out_dir / subdir / f"{name}.json"
        assert target.is_file(), f"missing exported schema {target}"
        # Each file is valid JSON Schema with a title/properties.
        data = json.loads(target.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        assert "properties" in data or "$ref" in data or "anyOf" in data

    # Expected subdirectories per BUILD_PLAN §1 are all present.
    expected_subdirs = {
        "descriptors",
        "events",
        "artifacts",
        "search",
        "capabilities",
        "packs",
    }
    present = {p.name for p in out_dir.iterdir() if p.is_dir()}
    assert expected_subdirs.issubset(present)


def test_write_all_pack_schema_uses_alias():
    """The exported PackManifest schema must expose ``schema`` (the alias), not ``schema_``."""

    pack_schema = PackManifest.model_json_schema(by_alias=True)
    defs = pack_schema.get("$defs", {})
    pack_input = defs.get("PackInput", {})
    assert "schema" in pack_input.get("properties", {})
    assert "schema_" not in pack_input.get("properties", {})


def test_write_all_is_deterministic(tmp_path):
    first = export_jsonschema.write_all(tmp_path / "a")
    second = export_jsonschema.write_all(tmp_path / "b")
    assert len(first) == len(second)
    for a_path, b_path in zip(sorted(first), sorted(second)):
        a_text = Path(a_path).read_text(encoding="utf-8")
        b_text = Path(b_path).read_text(encoding="utf-8")
        assert a_text == b_text


def test_shipped_pack_manifest_validates():
    """The real meeting-memory pack.yaml round-trips through PackManifest."""

    import yaml

    if not PACK_MANIFEST_PATH.is_file():
        pytest.skip(f"pack manifest not present at {PACK_MANIFEST_PATH}")
    data = yaml.safe_load(PACK_MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest = PackManifest.model_validate(data)
    assert manifest.pack_id == "meeting-memory"
    assert manifest.workflow == "workflow.json"
    required = {c.task for c in manifest.capabilities.required}
    assert {"audio.transcribe.stream", "vision.screen_understanding"} == required
