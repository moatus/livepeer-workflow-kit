"""Capability discovery tests (``livepeer_roboflow.capabilities``).

Covers ``BUILD_PLAN.md`` §4 and the spec "Capability Discovery And Binding":

* parse the repo ``runners.toml``,
* resolve the required audio + vision tasks into concrete bindings,
* probe with a *fake* httpx-style client (no live runners): a healthy vision
  runner (``/healthz`` -> ``model_loaded: true``) and a ready audio runner
  (``options`` -> 200) both probe ``ok``,
* an unconfigured OPTIONAL capability (``text.summarize``) returns ``ok=False``
  without raising,
* a ``FLORENCE2_RUNNER_URL`` env override changes the resolved vision url and
  re-derives its health/readiness endpoints,
* ``doctor_entry`` renders the spec's agent-actionable error/status shape.

Everything runs offline by injecting a fake client into ``probe``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from livepeer_roboflow.capabilities import (
    AUDIO_STREAM_TASK,
    VISION_SCREEN_TASK,
    CapabilityBinding,
    CapabilityBroker,
    CapabilityProbe,
    UnknownCapabilityError,
    load_runners_toml,
)
from livepeer_roboflow.capabilities.discovery import (
    AUDIO_RUNNER_URL_ENV,
    FLORENCE2_RUNNER_URL_ENV,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
RUNNERS_TOML = REPO_ROOT / "runners.toml"


# ---------------------------------------------------------------------------
# Fake httpx-style client (no network). Mirrors the existing FakeHttpClient
# pattern in tests/test_florence_client.py but exposes ``.get`` with a timeout.
# ---------------------------------------------------------------------------


class FakeResponse:
    """A minimal stand-in for ``httpx.Response``."""

    def __init__(self, status_code: int, body: Any = None, *, raise_json: bool = False):
        self.status_code = status_code
        self._body = body
        self._raise_json = raise_json
        self.text = "" if body is None else str(body)

    def json(self) -> Any:
        if self._raise_json:
            raise ValueError("not json")
        return self._body


class FakeClient:
    """Routes GET requests to canned responses keyed by URL.

    ``responses`` maps an exact URL to a ``FakeResponse``. A ``default`` response
    is used for any unmatched URL; if neither matches and ``raise_for`` lists the
    url, an exception is raised to simulate an unreachable runner.
    """

    def __init__(
        self,
        responses: Optional[Dict[str, FakeResponse]] = None,
        *,
        default: Optional[FakeResponse] = None,
        raise_for: Optional[List[str]] = None,
        raise_exc: Optional[BaseException] = None,
    ):
        self.responses = dict(responses or {})
        self.default = default
        self.raise_for = list(raise_for or [])
        self.raise_exc = raise_exc
        self.requests: List[str] = []

    def get(self, url: str, timeout: Any = None) -> FakeResponse:
        self.requests.append(url)
        if url in self.raise_for:
            raise (self.raise_exc or _make_connect_error(url))
        if url in self.responses:
            return self.responses[url]
        if self.default is not None:
            return self.default
        raise AssertionError(f"unexpected probe URL {url!r}; requests={self.requests}")


def _make_connect_error(url: str) -> BaseException:
    """Return an httpx.ConnectError-like exception the probe must catch."""

    import httpx

    return httpx.ConnectError(f"connection refused to {url}")


# ---------------------------------------------------------------------------
# Loading + resolution.
# ---------------------------------------------------------------------------


def _broker(environ: Optional[Dict[str, str]] = None) -> CapabilityBroker:
    return CapabilityBroker.from_toml(RUNNERS_TOML, environ=environ or {})


def test_load_runners_toml_has_capabilities_table():
    config = load_runners_toml(RUNNERS_TOML)
    assert "capabilities" in config
    caps = config["capabilities"]
    assert AUDIO_STREAM_TASK in caps
    assert VISION_SCREEN_TASK in caps
    assert "text.summarize" in caps


def test_broker_tasks_lists_all_declared_tasks():
    broker = _broker()
    tasks = broker.tasks()
    assert AUDIO_STREAM_TASK in tasks
    assert VISION_SCREEN_TASK in tasks
    assert "text.summarize" in tasks


def test_resolve_audio_task_binding():
    binding = _broker().resolve(AUDIO_STREAM_TASK)
    assert isinstance(binding, CapabilityBinding)
    assert binding.task == AUDIO_STREAM_TASK
    assert binding.url == "http://audio-diarized-transcription-runner:8080"
    assert binding.transport == "websocket"
    assert binding.configured is True
    assert binding.readiness_url and binding.readiness_url.endswith(
        "/openai:audio-transcriptions/options"
    )
    assert binding.health_url and binding.health_url.endswith("/healthz")
    assert binding.ws_path == "/v1/audio/transcriptions/stream"
    assert binding.bounded_path == "/v1/audio/transcriptions"
    # ws_url derives wss/ws from the http(s) scheme.
    assert binding.ws_url == "ws://audio-diarized-transcription-runner:8080/v1/audio/transcriptions/stream"
    assert (
        binding.bounded_url
        == "http://audio-diarized-transcription-runner:8080/v1/audio/transcriptions"
    )
    assert binding.capability == "openai:audio-transcriptions"


def test_resolve_vision_task_binding():
    binding = _broker().resolve(VISION_SCREEN_TASK)
    assert binding.task == VISION_SCREEN_TASK
    assert binding.url == "http://florence2-runner:8080"
    assert binding.transport == "http"
    assert binding.health_url == "http://florence2-runner:8080/healthz"
    assert binding.analyze_url == "http://florence2-runner:8080/v1/vision/analyze"
    assert binding.capability == "florence-2"
    assert binding.offering == "florence-2-large"


def test_optional_text_summarize_is_unconfigured_and_optional():
    binding = _broker().resolve("text.summarize")
    assert binding.optional is True
    assert binding.configured is False
    assert binding.ws_url is None
    assert binding.analyze_url is None


def test_resolve_unknown_task_raises():
    with pytest.raises(UnknownCapabilityError):
        _broker().resolve("does.not.exist")


# ---------------------------------------------------------------------------
# Env overrides.
# ---------------------------------------------------------------------------


def test_florence2_env_override_changes_resolved_url():
    base = "http://localhost:8081"
    broker = _broker(environ={FLORENCE2_RUNNER_URL_ENV: base})
    binding = broker.resolve(VISION_SCREEN_TASK)
    assert binding.url == base
    assert binding.health_url == "http://localhost:8081/healthz"
    assert binding.readiness_url == "http://localhost:8081/healthz"
    # Without the override the default service-name url is used.
    default_binding = _broker().resolve(VISION_SCREEN_TASK)
    assert default_binding.url == "http://florence2-runner:8080"
    assert binding.url != default_binding.url


def test_audio_env_override_rederives_endpoints():
    base = "http://localhost:8080/"
    broker = _broker(environ={AUDIO_RUNNER_URL_ENV: base})
    binding = broker.resolve(AUDIO_STREAM_TASK)
    # Trailing slash stripped; health/readiness/ws re-derived from the base.
    assert binding.url == "http://localhost:8080"
    assert binding.health_url == "http://localhost:8080/healthz"
    assert binding.readiness_url == "http://localhost:8080/openai:audio-transcriptions/options"
    assert binding.ws_path == "/v1/audio/transcriptions/stream"
    assert binding.bounded_path == "/v1/audio/transcriptions"


# ---------------------------------------------------------------------------
# Probing with a fake client.
# ---------------------------------------------------------------------------


def test_probe_vision_healthy_model_loaded_true_is_ok():
    broker = _broker()
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    client = FakeClient({health_url: FakeResponse(200, {"model_loaded": True})})
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    assert isinstance(probe, CapabilityProbe)
    assert probe.ok is True
    assert probe.reachable is True
    assert probe.model_loaded is True
    assert probe.status_code == 200
    assert probe.runner_url == "http://florence2-runner:8080"
    assert probe.suggested_fix == ""
    assert client.requests == [health_url]


def test_probe_vision_model_loaded_false_is_not_ok_with_actionable_fix():
    broker = _broker()
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    client = FakeClient({health_url: FakeResponse(200, {"model_loaded": False})})
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    assert probe.ok is False
    assert probe.reachable is True
    assert probe.model_loaded is False
    assert "model_loaded=false" in probe.detail.lower()
    assert probe.suggested_fix  # non-empty, agent-actionable


def test_probe_vision_unreachable_is_structured_not_raised():
    broker = _broker()
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    client = FakeClient(raise_for=[health_url])
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    assert probe.ok is False
    assert probe.reachable is False
    assert probe.status_code is None
    assert "unreachable" in probe.detail.lower()
    assert probe.suggested_fix


def test_probe_vision_non_json_health_body_treated_as_reachable():
    broker = _broker()
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    client = FakeClient({health_url: FakeResponse(200, "OK", raise_json=True)})
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    assert probe.ok is True
    assert probe.reachable is True
    assert probe.model_loaded is None


def test_probe_audio_options_200_is_ok():
    broker = _broker()
    readiness_url = broker.resolve(AUDIO_STREAM_TASK).readiness_url
    client = FakeClient({readiness_url: FakeResponse(200, {"ok": True})})
    probe = broker.probe(AUDIO_STREAM_TASK, client=client)
    assert probe.ok is True
    assert probe.reachable is True
    assert probe.model_loaded is True
    assert probe.status_code == 200
    assert client.requests == [readiness_url]


def test_probe_audio_non_200_is_not_ready():
    broker = _broker()
    readiness_url = broker.resolve(AUDIO_STREAM_TASK).readiness_url
    client = FakeClient({readiness_url: FakeResponse(503, {"status": "loading"})})
    probe = broker.probe(AUDIO_STREAM_TASK, client=client)
    assert probe.ok is False
    assert probe.reachable is True
    assert probe.model_loaded is False
    assert probe.status_code == 503
    assert probe.suggested_fix


def test_probe_audio_rejects_explicit_fake_streaming_engine():
    broker = _broker()
    readiness_url = broker.resolve(AUDIO_STREAM_TASK).readiness_url
    client = FakeClient(
        {
            readiness_url: FakeResponse(
                200,
                {
                    "endpoints": {
                        "bounded_transcriptions": "POST /v1/audio/transcriptions"
                    },
                    "true_streaming": {"enabled": True, "engine": "fake"},
                },
            )
        }
    )

    probe = broker.probe(AUDIO_STREAM_TASK, client=client)

    assert probe.ok is False
    assert probe.reachable is True
    assert probe.model_loaded is False
    assert "synthetic" in probe.detail
    assert "finite-source" in probe.suggested_fix


def test_probe_audio_accepts_fake_streaming_engine_for_explicit_bounded_eof_mode():
    broker = _broker()
    readiness_url = broker.resolve(AUDIO_STREAM_TASK).readiness_url
    client = FakeClient(
        {
            readiness_url: FakeResponse(
                200,
                {
                    "endpoints": {
                        "bounded_transcriptions": "POST /v1/audio/transcriptions"
                    },
                    "true_streaming": {"enabled": True, "engine": "fake"},
                },
            )
        }
    )

    probe = broker.probe(
        AUDIO_STREAM_TASK,
        client=client,
        execution_mode="bounded_http_at_eof",
    )

    assert probe.ok is True
    assert probe.model_loaded is True
    assert "bounded EOF" in probe.detail


def test_probe_audio_bounded_eof_requires_canonical_endpoint_advertisement():
    broker = _broker()
    readiness_url = broker.resolve(AUDIO_STREAM_TASK).readiness_url
    client = FakeClient(
        {
            readiness_url: FakeResponse(
                200,
                {"endpoints": {}, "true_streaming": {"enabled": True, "engine": "fake"}},
            )
        }
    )

    probe = broker.probe(
        AUDIO_STREAM_TASK,
        client=client,
        execution_mode="bounded_http_at_eof",
    )

    assert probe.ok is False
    assert "canonical bounded" in probe.detail


def test_probe_optional_unconfigured_returns_not_ok_without_raising():
    broker = _broker()
    # No client provided AND no URL configured -> must not attempt any network call.
    probe = broker.probe("text.summarize")
    assert probe.ok is False
    assert probe.reachable is False
    assert probe.status_code is None
    assert probe.suggested_fix == "capability not configured"
    # Same for text.embed.
    probe_embed = broker.probe("text.embed")
    assert probe_embed.ok is False
    assert probe_embed.reachable is False


def test_probe_uses_env_overridden_url():
    base = "http://localhost:8081"
    broker = _broker(environ={FLORENCE2_RUNNER_URL_ENV: base})
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    assert health_url == "http://localhost:8081/healthz"
    client = FakeClient({health_url: FakeResponse(200, {"model_loaded": True})})
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    assert probe.ok is True
    assert probe.runner_url == base
    assert client.requests == [health_url]


# ---------------------------------------------------------------------------
# doctor_entry shape.
# ---------------------------------------------------------------------------


def test_doctor_entry_shape_for_healthy_vision():
    broker = _broker()
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    client = FakeClient({health_url: FakeResponse(200, {"model_loaded": True})})
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    entry = broker.doctor_entry(VISION_SCREEN_TASK, probe)
    assert set(entry.keys()) == {
        "ok",
        "step",
        "capability",
        "runner_url",
        "message",
        "suggested_fix",
    }
    assert entry["ok"] is True
    assert entry["step"] == VISION_SCREEN_TASK
    assert entry["capability"] == VISION_SCREEN_TASK
    assert entry["runner_url"] == "http://florence2-runner:8080"
    assert isinstance(entry["message"], str)
    assert isinstance(entry["suggested_fix"], str)


def test_doctor_entry_shape_for_failing_capability_is_actionable():
    broker = _broker()
    health_url = broker.resolve(VISION_SCREEN_TASK).health_url
    client = FakeClient(raise_for=[health_url])
    probe = broker.probe(VISION_SCREEN_TASK, client=client)
    entry = broker.doctor_entry(VISION_SCREEN_TASK, probe)
    assert entry["ok"] is False
    assert entry["step"] == VISION_SCREEN_TASK
    assert entry["suggested_fix"]  # must guide the agent toward a fix
    assert entry["message"]
