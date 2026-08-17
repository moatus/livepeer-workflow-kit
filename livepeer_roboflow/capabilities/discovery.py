"""Capability discovery: parse ``runners.toml``, resolve task bindings, probe runners.

This module turns the repo-level ``runners.toml`` (and any ``*_RUNNER_URL`` environment
overrides) into concrete :class:`CapabilityBinding` records, and probes the bound runners
for health/readiness via httpx. The probe results are deliberately *structured* — a missing
or unreachable runner never raises; it returns a :class:`CapabilityProbe` whose
``suggested_fix`` is agent-actionable, matching the spec's ``doctor`` error shape
``{ok, step, capability, runner_url, message, suggested_fix}``.

See ``BUILD_PLAN.md`` §4 and the spec's "Capability Discovery And Binding" /
"Validate, Doctor, Run" sections.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Union
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..resources import asset_path

# Environment variables that override the toml ``url`` for the two real runners. These
# match ``roboflow_livepeer_blocks.config`` so the platform and the blocks agree on the
# same endpoints.
AUDIO_RUNNER_URL_ENV = "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL"
FLORENCE2_RUNNER_URL_ENV = "FLORENCE2_RUNNER_URL"

# Task names used throughout the meeting-memory pack.
AUDIO_STREAM_TASK = "audio.transcribe.stream"
VISION_SCREEN_TASK = "vision.screen_understanding"

# Derived-path suffixes used when an env override only supplies a base ``url``.
_AUDIO_HEALTH_PATH = "/healthz"
_AUDIO_READINESS_PATH = "/openai:audio-transcriptions/options"
_AUDIO_WS_PATH = "/v1/audio/transcriptions/stream"
_AUDIO_BOUNDED_PATH = "/v1/audio/transcriptions"
_VISION_HEALTH_PATH = "/healthz"

DEFAULT_RUNNERS_TOML = str(asset_path("runners.toml"))


def _strip_trailing_slash(url: str) -> str:
    return url[:-1] if url.endswith("/") and len(url) > 1 else url


def _join_url(base_url: str, path: str) -> str:
    """Join ``base_url`` with an absolute ``path``, preserving scheme/host/port.

    ``path`` is treated as a server-absolute path (it replaces any existing path on the
    base). Unlike ``urllib.parse.urljoin`` this keeps a port and never collapses the host.
    """

    base = _strip_trailing_slash(base_url)
    if not path:
        return base
    parts = urlsplit(base)
    if not parts.scheme or not parts.netloc:
        # ``base`` is not a full URL (e.g. empty); fall back to naive concatenation.
        if not path.startswith("/"):
            path = "/" + path
        return base + path
    if not path.startswith("/"):
        path = "/" + path
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def load_runners_toml(path: Union[str, Path] = DEFAULT_RUNNERS_TOML) -> Dict[str, Any]:
    """Parse a ``runners.toml`` file and return its top-level mapping.

    The returned dict is the raw parsed structure, e.g.
    ``{"capabilities": {"audio.transcribe.stream": {...}, ...}}``. Environment overrides
    are NOT applied here; :class:`CapabilityBroker.resolve` applies them per task so that
    the same parsed config can be inspected verbatim.
    """

    toml_path = Path(path)
    with toml_path.open("rb") as handle:
        return tomllib.load(handle)


@dataclass(frozen=True)
class CapabilityBinding:
    """A resolved task -> runner binding (the concrete endpoint a pack will call)."""

    task: str
    url: str
    transport: str = "http"
    version: str = "1.0"
    health_url: Optional[str] = None
    readiness_url: Optional[str] = None
    ws_path: Optional[str] = None
    bounded_path: Optional[str] = None
    analyze_path: Optional[str] = None
    capability: Optional[str] = None
    offering: Optional[str] = None
    optional: bool = False

    @property
    def configured(self) -> bool:
        """True when this binding has a non-empty runner URL."""

        return bool(self.url and self.url.strip())

    @property
    def ws_url(self) -> Optional[str]:
        """Full WebSocket URL (``ws(s)://.../stream``) if a ``ws_path`` is bound."""

        if not self.configured or not self.ws_path:
            return None
        http_url = _join_url(self.url, self.ws_path)
        if http_url.startswith("https://"):
            return "wss://" + http_url[len("https://"):]
        if http_url.startswith("http://"):
            return "ws://" + http_url[len("http://"):]
        return http_url

    @property
    def analyze_url(self) -> Optional[str]:
        """Full HTTP analyze URL if an ``analyze_path`` is bound."""

        if not self.configured or not self.analyze_path:
            return None
        return _join_url(self.url, self.analyze_path)

    @property
    def bounded_url(self) -> Optional[str]:
        """Full HTTP URL for a bounded multipart capability request."""

        if not self.configured or not self.bounded_path:
            return None
        return _join_url(self.url, self.bounded_path)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task": self.task,
            "url": self.url,
            "transport": self.transport,
            "version": self.version,
            "health_url": self.health_url,
            "readiness_url": self.readiness_url,
            "ws_path": self.ws_path,
            "bounded_path": self.bounded_path,
            "analyze_path": self.analyze_path,
            "capability": self.capability,
            "offering": self.offering,
            "optional": self.optional,
        }


@dataclass(frozen=True)
class CapabilityProbe:
    """Structured result of probing a bound runner. Never raised — always returned."""

    task: str
    ok: bool
    reachable: bool
    model_loaded: Optional[bool] = None
    status_code: Optional[int] = None
    detail: str = ""
    suggested_fix: str = ""
    runner_url: str = ""
    capability: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task": self.task,
            "ok": self.ok,
            "reachable": self.reachable,
            "model_loaded": self.model_loaded,
            "status_code": self.status_code,
            "detail": self.detail,
            "suggested_fix": self.suggested_fix,
            "runner_url": self.runner_url,
            "capability": self.capability,
        }


# Tasks the broker considers OPTIONAL by contract regardless of the toml ``optional`` flag.
_OPTIONAL_TASKS = frozenset({"text.summarize", "text.embed"})


class UnknownCapabilityError(KeyError):
    """Raised by :meth:`CapabilityBroker.resolve` for a task not present in the config."""


class CapabilityBroker:
    """Resolve and probe capability bindings from a parsed ``runners.toml`` config."""

    def __init__(self, config: Dict[str, Any], *, environ: Optional[Dict[str, str]] = None) -> None:
        self._config = config or {}
        # Inject ``environ`` for tests; default to the real process environment.
        self._environ: Dict[str, str] = dict(os.environ if environ is None else environ)

    @classmethod
    def from_toml(
        cls,
        path: Union[str, Path] = DEFAULT_RUNNERS_TOML,
        *,
        environ: Optional[Dict[str, str]] = None,
    ) -> "CapabilityBroker":
        """Convenience constructor: parse ``path`` then build a broker."""

        return cls(load_runners_toml(path), environ=environ)

    @property
    def capabilities(self) -> Dict[str, Any]:
        caps = self._config.get("capabilities")
        return caps if isinstance(caps, dict) else {}

    def tasks(self) -> list[str]:
        """All task names declared in the config, in file order."""

        return list(self.capabilities.keys())

    def resolve(self, task: str) -> CapabilityBinding:
        """Resolve ``task`` into a concrete :class:`CapabilityBinding`.

        Applies env overrides for the two real runners: when
        ``AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL`` is set it overrides the audio task's
        url AND re-derives its health/readiness/ws endpoints from that base; when
        ``FLORENCE2_RUNNER_URL`` is set it overrides the vision task's url AND re-derives
        its health/readiness endpoints.
        """

        caps = self.capabilities
        if task not in caps:
            raise UnknownCapabilityError(
                f"capability task {task!r} is not present in runners.toml "
                f"(known tasks: {', '.join(caps) or 'none'})"
            )
        raw = caps[task]
        entry: Dict[str, Any] = dict(raw) if isinstance(raw, dict) else {}

        url = str(entry.get("url", "") or "")
        transport = str(entry.get("transport", "http") or "http")
        version = str(entry.get("version", "1.0") or "1.0")
        health_url = entry.get("health_url")
        readiness_url = entry.get("readiness_url")
        ws_path = entry.get("ws_path")
        bounded_path = entry.get("bounded_path")
        analyze_path = entry.get("analyze_path")
        capability = entry.get("capability")
        offering = entry.get("offering")

        if task == AUDIO_STREAM_TASK:
            override = self._environ.get(AUDIO_RUNNER_URL_ENV)
            if override:
                base = _strip_trailing_slash(override.strip())
                url = base
                health_url = _join_url(base, _AUDIO_HEALTH_PATH)
                readiness_url = _join_url(base, _AUDIO_READINESS_PATH)
                ws_path = ws_path or _AUDIO_WS_PATH
                bounded_path = bounded_path or _AUDIO_BOUNDED_PATH
        elif task == VISION_SCREEN_TASK:
            override = self._environ.get(FLORENCE2_RUNNER_URL_ENV)
            if override:
                base = _strip_trailing_slash(override.strip())
                url = base
                health_url = _join_url(base, _VISION_HEALTH_PATH)
                readiness_url = _join_url(base, _VISION_HEALTH_PATH)

        optional = bool(entry.get("optional", False)) or task in _OPTIONAL_TASKS

        return CapabilityBinding(
            task=task,
            url=url,
            transport=transport,
            version=version,
            health_url=str(health_url) if health_url else None,
            readiness_url=str(readiness_url) if readiness_url else None,
            ws_path=str(ws_path) if ws_path else None,
            bounded_path=str(bounded_path) if bounded_path else None,
            analyze_path=str(analyze_path) if analyze_path else None,
            capability=str(capability) if capability else None,
            offering=str(offering) if offering else None,
            optional=optional,
        )

    def probe(
        self,
        task: str,
        *,
        timeout: float = 5.0,
        client: Optional[httpx.Client] = None,
        execution_mode: Optional[str] = None,
    ) -> CapabilityProbe:
        """Probe the runner bound to ``task`` for reachability and model readiness.

        - vision (``vision.screen_understanding``): GET ``health_url`` and read the JSON
          ``model_loaded`` flag.
        - audio (``audio.transcribe.stream``): GET ``readiness_url`` (the OpenAI
          ``options`` route); HTTP 200 means the model is ready.
        - any other task: GET ``health_url`` (falling back to ``readiness_url`` then
          ``url``); a 2xx means reachable.

        A missing/empty url (typically an OPTIONAL capability) returns
        ``ok=False, reachable=False`` with ``suggested_fix='capability not configured'``
        and never raises. Network errors are caught and reported structurally.

        Pass ``client`` (an ``httpx.Client``-compatible object) to inject a fake transport
        for tests. When omitted, a short-lived real client is created and closed.
        """

        binding = self.resolve(task)

        if not binding.configured:
            return CapabilityProbe(
                task=task,
                ok=False,
                reachable=False,
                model_loaded=None,
                status_code=None,
                detail=(
                    "No runner URL is configured for this capability."
                    if binding.optional
                    else f"Capability {task!r} has no runner URL configured."
                ),
                suggested_fix="capability not configured",
                runner_url="",
                capability=binding.capability,
            )

        if task == VISION_SCREEN_TASK:
            return self._probe_vision(binding, timeout=timeout, client=client)
        if task == AUDIO_STREAM_TASK:
            return self._probe_audio(
                binding,
                timeout=timeout,
                client=client,
                execution_mode=execution_mode,
            )
        return self._probe_generic(binding, timeout=timeout, client=client)

    # -- internal probe helpers ------------------------------------------------------

    def _probe_vision(
        self,
        binding: CapabilityBinding,
        *,
        timeout: float,
        client: Optional[httpx.Client],
    ) -> CapabilityProbe:
        probe_url = binding.health_url or binding.readiness_url or binding.url
        response = self._get(probe_url, timeout=timeout, client=client)
        if isinstance(response, _ProbeError):
            return CapabilityProbe(
                task=binding.task,
                ok=False,
                reachable=False,
                model_loaded=None,
                status_code=None,
                detail=f"Vision runner unreachable at {probe_url}: {response.message}",
                suggested_fix=(
                    "Confirm the florence2-runner container is running and "
                    f"{probe_url} is reachable on the configured network."
                ),
                runner_url=binding.url,
                capability=binding.capability,
            )
        status = response.status_code
        if status != 200:
            return CapabilityProbe(
                task=binding.task,
                ok=False,
                reachable=True,
                model_loaded=None,
                status_code=status,
                detail=f"Vision health check returned HTTP {status}.",
                suggested_fix=(
                    "Inspect the florence2-runner container logs; the health endpoint "
                    "did not return 200."
                ),
                runner_url=binding.url,
                capability=binding.capability,
            )
        model_loaded = _extract_model_loaded(response)
        if model_loaded is True:
            return CapabilityProbe(
                task=binding.task,
                ok=True,
                reachable=True,
                model_loaded=True,
                status_code=status,
                detail="Vision runner reachable and model_loaded=true.",
                suggested_fix="",
                runner_url=binding.url,
                capability=binding.capability,
            )
        if model_loaded is False:
            return CapabilityProbe(
                task=binding.task,
                ok=False,
                reachable=True,
                model_loaded=False,
                status_code=status,
                detail="Runner is reachable but model_loaded=false.",
                suggested_fix=(
                    "Wait for startup or check the runner model cache and container logs."
                ),
                runner_url=binding.url,
                capability=binding.capability,
            )
        # Reachable, 200, but no model_loaded flag — treat reachability as readiness.
        return CapabilityProbe(
            task=binding.task,
            ok=True,
            reachable=True,
            model_loaded=None,
            status_code=status,
            detail="Vision runner reachable; health body did not report model_loaded.",
            suggested_fix="",
            runner_url=binding.url,
            capability=binding.capability,
        )

    def _probe_audio(
        self,
        binding: CapabilityBinding,
        *,
        timeout: float,
        client: Optional[httpx.Client],
        execution_mode: Optional[str],
    ) -> CapabilityProbe:
        probe_url = binding.readiness_url or binding.health_url or binding.url
        response = self._get(probe_url, timeout=timeout, client=client)
        if isinstance(response, _ProbeError):
            return CapabilityProbe(
                task=binding.task,
                ok=False,
                reachable=False,
                model_loaded=None,
                status_code=None,
                detail=f"Audio runner unreachable at {probe_url}: {response.message}",
                suggested_fix=(
                    "Confirm the audio-diarized-transcription-runner container is "
                    f"running and {probe_url} is reachable on the configured network."
                ),
                runner_url=binding.url,
                capability=binding.capability,
            )
        status = response.status_code
        if status == 200:
            body = _response_json_object(response)
            if execution_mode == "bounded_http_at_eof":
                endpoints = body.get("endpoints") if isinstance(body, dict) else None
                bounded_endpoint = (
                    endpoints.get("bounded_transcriptions")
                    if isinstance(endpoints, dict)
                    else None
                )
                if bounded_endpoint != "POST /v1/audio/transcriptions":
                    return CapabilityProbe(
                        task=binding.task,
                        ok=False,
                        reachable=True,
                        model_loaded=False,
                        status_code=status,
                        detail=(
                            "Audio runner does not advertise the canonical bounded "
                            "POST /v1/audio/transcriptions endpoint."
                        ),
                        suggested_fix=(
                            "Use the canonical audio-diarized-transcription-runner "
                            "with its bounded OpenAI-compatible endpoint."
                        ),
                        runner_url=binding.url,
                        capability=binding.capability,
                    )
                return CapabilityProbe(
                    task=binding.task,
                    ok=True,
                    reachable=True,
                    model_loaded=True,
                    status_code=status,
                    detail=(
                        "Audio runner advertises bounded EOF transcription at "
                        "POST /v1/audio/transcriptions (finite-source T1 mode)."
                    ),
                    suggested_fix="",
                    runner_url=binding.url,
                    capability=binding.capability,
                )
            streaming = body.get("true_streaming") if isinstance(body, dict) else None
            if isinstance(streaming, dict):
                engine = str(streaming.get("engine") or "").strip().lower()
                enabled = streaming.get("enabled")
                if enabled is False or engine in {"fake", "mock", "placeholder", "synthetic"}:
                    return CapabilityProbe(
                        task=binding.task,
                        ok=False,
                        reachable=True,
                        model_loaded=False,
                        status_code=status,
                        detail=(
                            "Audio runner true-streaming path is synthetic or disabled "
                            f"(engine={engine or '<unset>'!r}, enabled={enabled!r})."
                        ),
                        suggested_fix=(
                            "Use a real streaming provider for live sources, or select "
                            "the explicit finite-source runner bounded EOF mode."
                        ),
                        runner_url=binding.url,
                        capability=binding.capability,
                    )
            return CapabilityProbe(
                task=binding.task,
                ok=True,
                reachable=True,
                model_loaded=True,
                status_code=status,
                detail="Audio transcription readiness route returned 200 (model ready).",
                suggested_fix="",
                runner_url=binding.url,
                capability=binding.capability,
            )
        return CapabilityProbe(
            task=binding.task,
            ok=False,
            reachable=True,
            model_loaded=False,
            status_code=status,
            detail=f"Audio readiness route returned HTTP {status} (model not ready).",
            suggested_fix=(
                "Wait for the audio-diarized-transcription-runner to finish loading its "
                "model, then re-run doctor; check the container logs if it persists."
            ),
            runner_url=binding.url,
            capability=binding.capability,
        )

    def _probe_generic(
        self,
        binding: CapabilityBinding,
        *,
        timeout: float,
        client: Optional[httpx.Client],
    ) -> CapabilityProbe:
        probe_url = binding.health_url or binding.readiness_url or binding.url
        response = self._get(probe_url, timeout=timeout, client=client)
        if isinstance(response, _ProbeError):
            return CapabilityProbe(
                task=binding.task,
                ok=False,
                reachable=False,
                model_loaded=None,
                status_code=None,
                detail=f"Runner unreachable at {probe_url}: {response.message}",
                suggested_fix=(
                    f"Confirm the runner for {binding.task!r} is running and "
                    f"{probe_url} is reachable."
                ),
                runner_url=binding.url,
                capability=binding.capability,
            )
        status = response.status_code
        reachable = True
        ok = 200 <= status < 300
        return CapabilityProbe(
            task=binding.task,
            ok=ok,
            reachable=reachable,
            model_loaded=_extract_model_loaded(response),
            status_code=status,
            detail=(
                f"Runner reachable (HTTP {status})."
                if ok
                else f"Runner health check returned HTTP {status}."
            ),
            suggested_fix=(
                ""
                if ok
                else f"Inspect the runner for {binding.task!r}; health endpoint returned {status}."
            ),
            runner_url=binding.url,
            capability=binding.capability,
        )

    def _get(
        self,
        url: str,
        *,
        timeout: float,
        client: Optional[httpx.Client],
    ) -> Union[httpx.Response, "_ProbeError"]:
        """GET ``url`` with the injected or a short-lived client; never raise."""

        if not url:
            return _ProbeError("no probe URL available")
        try:
            if client is not None:
                return client.get(url, timeout=timeout)
            with httpx.Client(timeout=timeout) as owned:
                return owned.get(url)
        except httpx.HTTPError as exc:  # connection, timeout, transport errors
            return _ProbeError(str(exc) or exc.__class__.__name__)
        except Exception as exc:  # pragma: no cover - defensive: never raise from a probe
            return _ProbeError(f"{exc.__class__.__name__}: {exc}")

    def doctor_entry(self, task: str, probe: CapabilityProbe) -> Dict[str, Any]:
        """Render a probe into the spec's doctor error/status shape.

        Returns ``{ok, step, capability, runner_url, message, suggested_fix}`` where
        ``step`` is the task name (used as the workflow step label by ``doctor``).
        """

        binding_capability = probe.capability
        if binding_capability is None:
            try:
                binding_capability = self.resolve(task).capability
            except UnknownCapabilityError:
                binding_capability = None
        return {
            "ok": probe.ok,
            "step": task,
            "capability": task,
            "runner_url": probe.runner_url,
            "message": probe.detail,
            "suggested_fix": probe.suggested_fix,
        }


@dataclass(frozen=True)
class _ProbeError:
    """Internal sentinel for an unreachable runner (transport/connection failure)."""

    message: str = field(default="")


def _response_json_object(response: httpx.Response) -> Dict[str, Any]:
    try:
        body = response.json()
    except (ValueError, UnicodeDecodeError, httpx.HTTPError):
        return {}
    return body if isinstance(body, dict) else {}


def _extract_model_loaded(response: httpx.Response) -> Optional[bool]:
    """Best-effort read of a ``model_loaded`` boolean from a JSON health body."""

    body = _response_json_object(response)
    if isinstance(body, dict):
        value = body.get("model_loaded")
        if isinstance(value, bool):
            return value
        # Some runners nest readiness under a "readiness" object.
        readiness = body.get("readiness")
        if isinstance(readiness, dict) and isinstance(readiness.get("model_loaded"), bool):
            return bool(readiness["model_loaded"])
    return None


__all__ = [
    "AUDIO_RUNNER_URL_ENV",
    "FLORENCE2_RUNNER_URL_ENV",
    "AUDIO_STREAM_TASK",
    "VISION_SCREEN_TASK",
    "DEFAULT_RUNNERS_TOML",
    "load_runners_toml",
    "CapabilityBinding",
    "CapabilityProbe",
    "CapabilityBroker",
    "UnknownCapabilityError",
]
