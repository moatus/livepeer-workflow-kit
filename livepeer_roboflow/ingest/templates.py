"""Declarative YAML source adapters with shell-free placeholder expansion."""

from __future__ import annotations

import os
import shutil
import signal
import string
import subprocess
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, urlparse

import yaml

from .models import AdapterRequirements, AudioTap, PreflightResult, SourceContext, SourcePlan

_TOP_LEVEL_KEYS = {
    "id",
    "tier",
    "schemes",
    "command",
    "requirements",
    "video_uri",
    "audio_tap",
    "placeholders",
}
_BASE_PLACEHOLDERS = {
    "uri",
    "scheme",
    "host",
    "port",
    "path",
    "session_id",
    "session_dir",
    "output_dir",
}
_MAX_TEMPLATE_BYTES = 64 * 1024
_ALLOWED_EXECUTABLES = {"ffmpeg", "gst-launch-1.0"}
_FORBIDDEN_TEXT = ("\x00", "\n", "\r", "$(", "`")


class TemplateValidationError(ValueError):
    """Raised when a declarative adapter is unsafe or malformed."""


def _field_names(value: str) -> set[str]:
    fields: set[str] = set()
    for _, name, format_spec, conversion in string.Formatter().parse(value):
        if name is None:
            continue
        if not name.isidentifier():
            raise TemplateValidationError(
                f"placeholder must be a simple identifier, got {name!r}"
            )
        if format_spec or conversion:
            raise TemplateValidationError("format specifications and conversions are not allowed")
        fields.add(name)
    return fields


def _validate_template_value(value: Any, allowed: set[str], location: str) -> None:
    if not isinstance(value, str):
        raise TemplateValidationError(f"{location} must be a string")
    unknown = _field_names(value) - allowed
    if unknown:
        raise TemplateValidationError(
            f"{location} uses undeclared placeholders: {sorted(unknown)}"
        )
    if any(token in value for token in _FORBIDDEN_TEXT):
        raise TemplateValidationError(f"{location} contains forbidden command syntax")
    if ".." in Path(value).parts:
        raise TemplateValidationError(f"{location} contains path traversal")


class YamlTemplateAdapter:
    """Tier-2 argv adapter loaded from a validated YAML definition."""

    def __init__(
        self,
        definition: dict[str, Any],
        *,
        source_path: Optional[Path] = None,
        process_factory: Callable[..., subprocess.Popen[Any]] = subprocess.Popen,
        binary_resolver: Callable[[str], Optional[str]] = shutil.which,
    ) -> None:
        self.definition = validate_template_definition(definition)
        self.source_path = source_path
        self.adapter_id = str(self.definition["id"])
        self.tier = int(self.definition["tier"])
        self._process_factory = process_factory
        self._binary_resolver = binary_resolver
        self._process: Optional[subprocess.Popen[Any]] = None

    def matches(self, uri: str) -> bool:
        return urlparse(uri).scheme.lower() in self.definition["schemes"]

    def requirements(self) -> AdapterRequirements:
        raw = self.definition.get("requirements") or {}
        return AdapterRequirements(
            binaries=tuple(raw.get("binaries") or ()),
            network=tuple(raw.get("network") or ()),
            listeners=tuple(raw.get("listeners") or ()),
        )

    def _values(self, uri: str, context: SourceContext) -> dict[str, str]:
        parsed = urlparse(uri)
        values = {
            "uri": uri,
            "scheme": parsed.scheme,
            "host": parsed.hostname or "",
            "port": str(parsed.port or ""),
            "path": parsed.path,
            "session_id": context.session_id,
            "session_dir": str(context.session_dir),
            "output_dir": str(context.session_dir / "ingest"),
        }
        query = parse_qs(parsed.query, keep_blank_values=True)
        for placeholder in self.definition.get("placeholders") or []:
            query_key = placeholder.removeprefix("query_")
            values[placeholder] = (query.get(query_key) or [""])[0]
        return values

    def _expand(self, value: str, values: dict[str, str]) -> str:
        expanded = value.format_map(values)
        if any(token in expanded for token in _FORBIDDEN_TEXT):
            raise TemplateValidationError("expanded template contains forbidden command syntax")
        if ".." in Path(expanded).parts:
            raise TemplateValidationError("expanded template contains path traversal")
        return expanded

    def preflight(self, uri: str, context: Optional[SourceContext] = None) -> PreflightResult:
        if not self.matches(uri):
            return PreflightResult(False, self.adapter_id, error="source scheme does not match")
        binary_checks = []
        for binary in self.requirements().binaries:
            resolved = self._binary_resolver(binary)
            binary_checks.append(
                {"check": "binary", "binary": binary, "path": resolved, "ok": bool(resolved)}
            )
        ok = all(check["ok"] for check in binary_checks)
        return PreflightResult(
            ok,
            self.adapter_id,
            checks=tuple(binary_checks),
            error=None if ok else "one or more required binaries are unavailable",
            actions=tuple(
                f"install {check['binary']}" for check in binary_checks if not check["ok"]
            ),
        )

    def start(self, uri: str, context: SourceContext) -> SourcePlan:
        ready = self.preflight(uri, context)
        if not ready.ok:
            raise FileNotFoundError(ready.error)
        values = self._values(uri, context)
        output_dir = Path(values["output_dir"])
        output_dir.mkdir(parents=True, exist_ok=True)
        argv = [self._expand(token, values) for token in self.definition["command"]]
        resolved = self._binary_resolver(argv[0])
        if resolved:
            argv[0] = resolved
        self._process = self._process_factory(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
            start_new_session=True,
        )
        video_template = self.definition.get("video_uri")
        video_uri = self._expand(video_template, values) if video_template else None
        if video_uri and not urlparse(video_uri).scheme:
            target = Path(video_uri).expanduser().resolve()
            root = output_dir.resolve()
            if target != root and root not in target.parents:
                self.stop()
                raise TemplateValidationError("video_uri escapes the session ingest directory")
        audio_definition = self.definition.get("audio_tap")
        audio_tap = None
        if audio_definition:
            audio_tap = AudioTap(
                uri=self._expand(audio_definition["uri"], values),
                transport=audio_definition.get("transport", "network"),
                format=audio_definition.get("format", "pcm_s16le"),
                sample_rate=int(audio_definition.get("sample_rate", 16_000)),
                channels=int(audio_definition.get("channels", 1)),
            )
        return SourcePlan(
            adapter_id=self.adapter_id,
            tier=self.tier,  # type: ignore[arg-type]
            source_uri=uri,
            video_uri=video_uri,
            audio_tap=audio_tap,
            timebase=dict(context.timebase),
            metadata={
                "template_path": str(self.source_path) if self.source_path else None,
                "argv": argv,
                "managed_process": True,
            },
        )

    def stop(self) -> None:
        process = self._process
        self._process = None
        if process is None or process.poll() is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=3)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)


def validate_template_definition(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TemplateValidationError("adapter definition must be a mapping")
    unknown = set(value) - _TOP_LEVEL_KEYS
    if unknown:
        raise TemplateValidationError(f"unknown adapter fields: {sorted(unknown)}")
    adapter_id = value.get("id")
    if not isinstance(adapter_id, str) or not adapter_id.strip():
        raise TemplateValidationError("id must be a non-empty string")
    if value.get("tier", 2) != 2:
        raise TemplateValidationError("declarative process adapters must use tier: 2")
    schemes = value.get("schemes")
    if not isinstance(schemes, list) or not schemes or not all(
        isinstance(item, str) and item.isidentifier() for item in schemes
    ):
        raise TemplateValidationError("schemes must be a non-empty list of simple names")
    command = value.get("command")
    if not isinstance(command, list) or not command or not all(
        isinstance(item, str) and item for item in command
    ):
        raise TemplateValidationError("command must be a non-empty argv list, not a shell string")
    if command[0] not in _ALLOWED_EXECUTABLES:
        raise TemplateValidationError(
            f"command executable must be one of {sorted(_ALLOWED_EXECUTABLES)}"
        )
    placeholders = value.get("placeholders") or []
    if not isinstance(placeholders, list) or not all(
        isinstance(item, str)
        and item.startswith("query_")
        and item.removeprefix("query_").isidentifier()
        for item in placeholders
    ):
        raise TemplateValidationError(
            "placeholders must be query_<name> identifiers"
        )
    allowed = _BASE_PLACEHOLDERS | set(placeholders)
    for index, token in enumerate(command):
        _validate_template_value(token, allowed, f"command[{index}]")
    if _field_names(command[0]):
        raise TemplateValidationError("command executable cannot contain placeholders")
    requirements = value.get("requirements") or {}
    if not isinstance(requirements, dict) or set(requirements) - {
        "binaries",
        "network",
        "listeners",
    }:
        raise TemplateValidationError("requirements has unsupported fields")
    binaries = requirements.get("binaries") or []
    if not binaries:
        requirements["binaries"] = [command[0]]
    elif not isinstance(binaries, list) or not all(
        isinstance(item, str) and item for item in binaries
    ):
        raise TemplateValidationError("requirements.binaries must be a string list")
    for key in ("network", "listeners"):
        items = requirements.get(key) or []
        if not isinstance(items, list) or not all(isinstance(item, str) for item in items):
            raise TemplateValidationError(f"requirements.{key} must be a string list")
    video_uri = value.get("video_uri")
    if video_uri is not None:
        _validate_template_value(video_uri, allowed, "video_uri")
    audio_tap = value.get("audio_tap")
    if audio_tap is not None:
        if not isinstance(audio_tap, dict):
            raise TemplateValidationError("audio_tap must be a mapping")
        unknown_audio = set(audio_tap) - {
            "uri",
            "transport",
            "format",
            "sample_rate",
            "channels",
        }
        if unknown_audio or "uri" not in audio_tap:
            raise TemplateValidationError(
                f"invalid audio_tap fields: {sorted(unknown_audio)}"
            )
        _validate_template_value(audio_tap["uri"], allowed, "audio_tap.uri")
        if audio_tap.get("transport", "network") not in {
            "demux",
            "device",
            "pipe",
            "network",
            "listener",
        }:
            raise TemplateValidationError("unsupported audio_tap.transport")
    normalized = dict(value)
    normalized["id"] = adapter_id.strip()
    normalized["tier"] = 2
    normalized["schemes"] = [item.lower() for item in schemes]
    normalized["requirements"] = requirements
    normalized["placeholders"] = placeholders
    return normalized


def load_template_adapter(
    path: Path,
    *,
    process_factory: Callable[..., subprocess.Popen[Any]] = subprocess.Popen,
    binary_resolver: Callable[[str], Optional[str]] = shutil.which,
) -> YamlTemplateAdapter:
    if path.is_symlink():
        raise TemplateValidationError(f"adapter config must not be a symlink: {path}")
    if path.stat().st_size > _MAX_TEMPLATE_BYTES:
        raise TemplateValidationError(
            f"adapter config exceeds {_MAX_TEMPLATE_BYTES} bytes: {path}"
        )
    class _UniqueKeySafeLoader(yaml.SafeLoader):
        pass

    def _mapping(loader: yaml.SafeLoader, node: yaml.Node, deep: bool = False) -> Any:
        result: dict[Any, Any] = {}
        for key_node, value_node in node.value:  # type: ignore[attr-defined]
            key = loader.construct_object(key_node, deep=deep)
            if key in result:
                raise TemplateValidationError(f"duplicate YAML key: {key}")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result

    _UniqueKeySafeLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping
    )
    try:
        payload = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeySafeLoader)
    except yaml.YAMLError as exc:
        raise TemplateValidationError(f"invalid YAML in {path}: {exc}") from exc
    return YamlTemplateAdapter(
        payload,
        source_path=path,
        process_factory=process_factory,
        binary_resolver=binary_resolver,
    )


__all__ = [
    "TemplateValidationError",
    "YamlTemplateAdapter",
    "load_template_adapter",
    "validate_template_definition",
]
