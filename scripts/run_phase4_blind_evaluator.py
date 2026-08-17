#!/usr/bin/env python3
"""Run the Phase 4 Auto-Clipper evaluator without exposing a checkout.

The evaluator receives one validated plugin bundle and an HTTP recording URL.
The gate-authoritative runner/T1 lane receives no production credentials. The
source file is served by this producer outside the bubblewrap filesystem and is
never copied into the evaluator workspace. The repository checkout is not
mounted. Run this producer only after rebuilding the plugin bundle with the
Phase 4 pack and skill.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any, Iterator, Mapping, Sequence
from urllib.parse import quote, urlparse

import jsonschema

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_phase3_plugin import (
    BUNDLE_MANIFEST,
    PluginBundleError,
    extract_plugin_bundle,
)
from scripts.run_phase3_blind_evaluator import (
    EvaluatorError,
    _assert_no_checkout_pointers,
    _hardlink_clone_venv,
    _inside,
    _resolve_evaluator_path,
    _run_isolated,
    _safe_copytree,
    _sha256,
    _utc_now,
    _write_json,
)

CANONICAL_PROMPT = "Turn this recording into captioned shorts."
DEFAULT_OUTPUT = REPO_ROOT / "gates" / "phase-4" / "evidence" / "blind-evaluator.json"
DEFAULT_AUTH = Path.home() / ".codex" / "auth.json"
SECRET_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bAuthorization\b\s*[:=]\s*[\"']?Bearer\s+\S+"),
    re.compile(r"(?i)\b(?:api[_-]?key|signer_headers)\b\s*[:=]\s*[\"'][^\"']+"),
)
REQUIRED_ARTIFACT_KINDS = {
    "vertical_clip",
    "caption_sidecar",
    "transcript_words",
    "ranked_moments",
    "clips_manifest",
    "publish_manifest",
    "execution_proof",
}
ARTIFACT_MEDIA_TYPES = {
    "vertical_clip": "video/mp4",
    "caption_sidecar": "application/x-subrip",
    "transcript_words": "application/json",
    "ranked_moments": "application/json",
    "clips_manifest": "application/json",
    "publish_manifest": "application/json",
    "execution_proof": "application/json",
}
SESSION_ARTIFACT_KINDS = {
    "vertical_clip": "captioned_clip",
    "caption_sidecar": "clip_captions",
    "transcript_words": "transcript_words",
    "ranked_moments": "ranked_moments",
    "clips_manifest": "clips_manifest",
    "publish_manifest": "publish_manifest",
    "execution_proof": "execution_proof",
}
PACKAGED_SCHEMA_PATHS = {
    "clips_manifest": "schemas/artifacts/auto_clipper_manifest.v1.json",
    "publish_manifest": "schemas/artifacts/publish_manifest.v1.json",
    "execution_proof": "schemas/artifacts/execution_proof.v1.json",
}
STAGE_ARTIFACT_SCHEMA_VERSIONS = {
    "transcript_words": "livepeer.transcript_words.v1",
    "ranked_moments": "livepeer.ranked_moments.v1",
}
ALLOWED_CLI_VERBS = {
    "capabilities",
    "search",
    "resolve-source",
    "doctor",
    "run-session",
    "status",
    "events",
    "artifacts",
}
SAFE_INSPECTION_EXECUTABLES = {"ffprobe", "ls", "pwd", "stat", "which"}
INSTALLED_PLUGIN_PREFIX = "/workspace/home/.codex/plugins/"
PROTECTED_WORKSPACE_ROOTS = (
    PurePosixPath("/workspace/home"),
    PurePosixPath("/workspace/venv"),
    PurePosixPath("/workspace/plugin"),
    PurePosixPath("/workspace/plugins"),
)
EVALUATOR_READABLE_ENV_VARS = frozenset({"LIVEPEER_RECORDING_URL"})
PRODUCTION_CREDENTIAL_ENV_VARS = (
    "LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY",
    "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON",
    "LIVEPEER_CREDENTIALS_FILE",
)
RUNNER_ALLOWED_ENV_VARS = {
    "FLORENCE2_RUNNER_URL",
    "LIVEPEER_RECORDING_URL",
}


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise EvaluatorError(message)


def _validated_runner_url(value: str | None) -> str:
    """Validate a non-secret HTTP(S) URL for an already-running vision runner."""

    _require(bool(value and value.strip()), "--vision-runner-url is required for runner")
    candidate = str(value).strip()
    parsed = urlparse(candidate)
    try:
        parsed.port
    except ValueError as exc:
        raise EvaluatorError("--vision-runner-url has an invalid port") from exc
    _require(
        parsed.scheme in {"http", "https"} and bool(parsed.hostname),
        "--vision-runner-url must be a valid HTTP(S) URL",
    )
    _require(
        parsed.username is None and parsed.password is None,
        "--vision-runner-url must not contain credentials",
    )
    _require(not parsed.fragment, "--vision-runner-url must not contain a fragment")
    return candidate


def _credential_values(path: Path) -> tuple[str, ...]:
    """Load configured secret values for in-memory leak detection only."""

    values: set[str] = set()
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        normalized = key.strip().upper()
        if not any(
            marker in normalized
            for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD", "AUTHORIZATION", "HEADERS")
        ):
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if not value:
            continue
        values.add(value)
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            continue

        def collect(item: Any) -> None:
            if isinstance(item, Mapping):
                for child in item.values():
                    collect(child)
            elif isinstance(item, (list, tuple)):
                for child in item:
                    collect(child)
            elif isinstance(item, str) and item:
                values.add(item)
                if item.lower().startswith("bearer "):
                    values.add(item[7:].strip())

        collect(parsed)
    return tuple(sorted(values, key=len, reverse=True))


def _redact_text(value: str, *, secret_values: Sequence[str]) -> str:
    clean = value
    for secret in sorted({item for item in secret_values if item}, key=len, reverse=True):
        clean = clean.replace(secret, "[REDACTED]")
    for pattern in SECRET_PATTERNS:
        clean = pattern.sub("[REDACTED]", clean)
    return clean


def _assert_secret_free(value: Any, *, secret_values: Sequence[str], label: str) -> None:
    serialized = json.dumps(value, sort_keys=True, default=str)
    for secret in secret_values:
        _require(not secret or secret not in serialized, f"{label} contains configured credential material")
    for pattern in SECRET_PATTERNS:
        _require(not pattern.search(serialized), f"{label} contains credential material")


def _command_executions(stdout: str) -> list[dict[str, Any]]:
    """Return producer-observed, completed Codex command executions."""

    commands: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping) or event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if not isinstance(item, Mapping) or item.get("type") != "command_execution":
            continue
        exit_code = item.get("exit_code")
        _require(
            isinstance(exit_code, int) and not isinstance(exit_code, bool),
            "Codex command execution has no producer-observed exit code",
        )
        commands.append(
            {
                "command": str(item.get("command") or ""),
                "exit_code": exit_code,
                "output": str(item.get("aggregated_output") or ""),
            }
        )
    _require(commands, "Codex emitted no completed command-execution events")
    return commands


def _shell_program(command: str) -> str:
    """Unwrap the shell launcher Codex uses without evaluating shell syntax."""

    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise EvaluatorError(f"could not parse observed command: {command}") from exc
    if len(argv) >= 3 and Path(argv[0]).name in {"bash", "sh"} and argv[1] in {"-c", "-lc"}:
        return argv[2].strip()
    return command.strip()


def _strip_credential_prefix(program: str) -> str:
    prefix = re.compile(
        r"set[ \t]+-a[ \t]*(?:(?:;|&&)[ \t]*|\r?\n[ \t]*)"
        r"(?:source|\.)[ \t]+"
        r"(?:/workspace/\.env|\.env|[\"']?\$(?:\{LIVEPEER_CREDENTIALS_FILE\}|"
        r"LIVEPEER_CREDENTIALS_FILE)[\"']?)"
        r"[ \t]*(?:(?:;|&&)[ \t]*|\r?\n[ \t]*)"
        r"set[ \t]+\+a[ \t]*(?:(?:;|&&)[ \t]*|\r?\n[ \t]*)"
    )
    return prefix.sub("", program).strip()


def _read_only_sed_files(program: str) -> tuple[str, ...] | None:
    """Return operands for a narrowly read-only numeric/range print command."""

    if any(token in program for token in ("\n", "&&", "||", "|", ">", "<", "$(", "`")):
        return None
    try:
        argv = shlex.split(program)
    except ValueError:
        return None
    if not argv or Path(argv[0]).name != "sed":
        return None
    index = 1
    quiet = False
    while index < len(argv) and argv[index] in {"-n", "--quiet", "--silent"}:
        quiet = True
        index += 1
    if not quiet or index >= len(argv):
        return None
    script = argv[index]
    if not re.fullmatch(r"\d+(?:,\d+)?p", script):
        return None
    files = tuple(argv[index + 1 :])
    if not files or any(value.startswith("-") for value in files):
        return None
    return files


def _product_document_command(program: str) -> bool:
    """Allow numeric/range print inspection only within the installed plugin."""

    paths = _read_only_sed_files(program)
    return paths is not None and all(
        value.startswith(INSTALLED_PLUGIN_PREFIX)
        and "/livepeer-agent-media/" in value
        and "//" not in value
        and not any(part in {".", ".."} for part in value.split("/"))
        for value in paths
    )


def _reads_packaged_auto_clipper_skill(program: str) -> bool:
    """Recognize an actual read of the installed Auto-Clipper skill entrypoint."""

    program = _strip_credential_prefix(program)
    segments = [
        segment.strip()
        for line in program.splitlines()
        for segment in re.split(r"\s*&&\s*", line)
        if segment.strip()
    ]
    for segment in segments:
        if not _product_document_command(segment):
            continue
        try:
            argv = shlex.split(segment)
        except ValueError:
            continue
        if any(
            value.startswith(INSTALLED_PLUGIN_PREFIX)
            and value.endswith("/skills/livepeer-auto-clipper/SKILL.md")
            for value in argv[1:]
        ):
            return True
    return False


def _recording_url_inspection(program: str) -> bool:
    """Allow printing only the producer-supplied recording URL."""

    try:
        argv = shlex.split(program)
    except ValueError:
        return False
    return (
        len(argv) == 3
        and argv[0] == "printf"
        and argv[1] in {"%s\\n", "LIVEPEER_RECORDING_URL=%s\\n"}
        and argv[2] == "$LIVEPEER_RECORDING_URL"
    )


def _installed_launcher_path(value: str) -> bool:
    return (
        value.startswith(INSTALLED_PLUGIN_PREFIX)
        and "/livepeer-agent-media/" in value
        and value.endswith("/scripts/livepeer-cli")
        and "//" not in value
        and not any(part in {".", ".."} for part in value.split("/"))
    )


def _product_launcher_inspection_component(program: str) -> bool:
    """Allow only no-effect discovery/printing of the packaged product launcher."""

    try:
        argv = shlex.split(program)
    except ValueError:
        return False
    if argv == ["true"]:
        return True
    if len(argv) == 3 and argv[:2] == ["command", "-v"]:
        return argv[2] == "livepeer-roboflow" or _installed_launcher_path(argv[2])
    if len(argv) == 3 and argv[:2] == ["test", "-x"]:
        return _installed_launcher_path(argv[2])
    if argv == ["test", "-n", "${LIVEPEER_RECORDING_URL:-}"]:
        return True
    return (
        len(argv) == 3
        and argv[0] == "printf"
        and argv[1] == "%s\\n"
        and _installed_launcher_path(argv[2])
    )


def _evaluator_environment_read(
    program: str,
    *,
    evaluator_environment_variables: frozenset[str],
) -> bool:
    try:
        argv = shlex.split(program)
    except ValueError:
        return False
    return (
        len(argv) == 2
        and Path(argv[0]).name == "printenv"
        and argv[1] in EVALUATOR_READABLE_ENV_VARS
        and argv[1] in evaluator_environment_variables
    )


def _shell_components(program: str) -> list[str] | None:
    """Split safe shell sequencing outside quotes; reject shell escape syntax."""

    components: list[str] = []
    current: list[str] = []
    quote_character: str | None = None
    escaped = False
    logical_operator_pending = False
    index = 0
    while index < len(program):
        character = program[index]
        if escaped:
            current.append(character)
            escaped = False
            index += 1
            continue
        if character == "\\" and quote_character != "'":
            current.append(character)
            escaped = True
            index += 1
            continue
        if quote_character is not None:
            if quote_character == '"' and (
                character == "`"
                or (
                    character == "$"
                    and index + 1 < len(program)
                    and program[index + 1] == "("
                )
            ):
                return None
            current.append(character)
            if character == quote_character:
                quote_character = None
            index += 1
            continue
        if character in {"'", '"'}:
            current.append(character)
            quote_character = character
            index += 1
            continue
        if character in {"`", ">", "<"}:
            return None
        if character == "$" and index + 1 < len(program) and program[index + 1] == "(":
            return None
        if character == "|":
            if index + 1 >= len(program) or program[index + 1] != "|":
                return None
            component = "".join(current).strip()
            if not component:
                return None
            components.append(component)
            current = []
            logical_operator_pending = True
            index += 2
            continue
        if character == "&":
            if index + 1 >= len(program) or program[index + 1] != "&":
                return None
            component = "".join(current).strip()
            if not component:
                return None
            components.append(component)
            current = []
            logical_operator_pending = True
            index += 2
            continue
        if character in {";", "\n"}:
            component = "".join(current).strip()
            if component:
                components.append(component)
                logical_operator_pending = False
            elif logical_operator_pending and character == ";":
                return None
            current = []
            index += 1
            continue
        current.append(character)
        index += 1
    if quote_character is not None or escaped:
        return None
    component = "".join(current).strip()
    if component:
        components.append(component)
    elif logical_operator_pending:
        return None
    return components or None


def _normalized_workspace_path(
    value: str,
    *,
    workspace_root: Path | None = None,
) -> PurePosixPath | None:
    """Normalize an unambiguous, unprotected workspace path without symlinks."""

    if (
        not value.startswith("/workspace/")
        or value.endswith("/")
        or "//" in value
        or any(token in value for token in ("$", "`", "\x00"))
    ):
        return None
    raw_parts = value.split("/")[1:]
    if any(part in {"", ".", ".."} for part in raw_parts):
        return None
    path = PurePosixPath(value)
    if any(path == root or root in path.parents for root in PROTECTED_WORKSPACE_ROOTS):
        return None
    if workspace_root is not None:
        root = workspace_root.resolve()
        candidate = root
        for part in path.relative_to("/workspace").parts:
            candidate /= part
            if candidate.is_symlink():
                return None
        if not candidate.resolve(strict=False).is_relative_to(root):
            return None
    return path


def _command_primitives(command: str) -> list[str] | None:
    try:
        program = _strip_credential_prefix(_shell_program(command))
    except EvaluatorError:
        return None
    return _shell_components(program)


def _artifact_get_output_path(
    program: str,
    *,
    workspace_root: Path | None = None,
) -> PurePosixPath | None:
    try:
        argv = shlex.split(program)
    except ValueError:
        return None
    if not argv:
        return None
    executable = Path(argv[0]).name
    if executable == "python" or executable.startswith("python3"):
        if len(argv) < 6 or argv[1:3] != ["-m", "livepeer_roboflow"]:
            return None
        args = argv[3:]
    elif executable in {"livepeer-roboflow", "livepeer-cli"}:
        args = argv[1:]
    else:
        return None
    if args[:2] != ["artifacts", "get"] or "--json" not in args:
        return None
    if args.count("--output") != 1:
        return None
    output_index = args.index("--output")
    if output_index + 1 >= len(args):
        return None
    path = _normalized_workspace_path(
        args[output_index + 1],
        workspace_root=workspace_root,
    )
    if path is None:
        return None
    if workspace_root is not None:
        candidate = workspace_root.joinpath(*path.relative_to("/workspace").parts)
        if not candidate.is_file() or candidate.is_symlink():
            return None
    return path


def _retrieved_output_paths(
    observed_commands: Sequence[Mapping[str, Any]],
    *,
    workspace_root: Path | None = None,
) -> frozenset[PurePosixPath]:
    return frozenset(
        path
        for observation in observed_commands
        if observation.get("exit_code") == 0
        for primitive in (
            _command_primitives(str(observation.get("command") or "")) or []
        )
        if (
            path := _artifact_get_output_path(
                primitive,
                workspace_root=workspace_root,
            )
        ) is not None
    )


def _evaluator_output_mkdir(
    program: str,
    *,
    retrieved_output_paths: frozenset[PurePosixPath],
    workspace_root: Path | None,
) -> bool:
    try:
        argv = shlex.split(program)
    except ValueError:
        return False
    if not argv or Path(argv[0]).name != "mkdir":
        return False
    parents = False
    targets: list[str] = []
    for argument in argv[1:]:
        if argument in {"-p", "--parents"}:
            parents = True
        elif argument == "--":
            continue
        elif argument.startswith("-"):
            return False
        else:
            targets.append(argument)
    if not parents or not targets or not retrieved_output_paths:
        return False
    normalized_targets = [
        _normalized_workspace_path(target, workspace_root=workspace_root)
        for target in targets
    ]
    return all(
        target is not None
        and target != PurePosixPath("/workspace")
        and any(target in output.parents for output in retrieved_output_paths)
        for target in normalized_targets
    )


def _read_only_jq_filter(value: str) -> bool:
    if not value or re.search(r"[=$<>;`\\]", value):
        return False
    if not re.fullmatch(r"[\w\s.,{}\[\]():?'\"+\-*/%|]+", value):
        return False
    return not re.search(
        r"\b(?:env|include|import|module|input|inputs|input_filename|"
        r"debug|stderr|halt|halt_error|setpath|delpaths|del)\b",
        value,
    )


def _evaluator_output_jq(
    program: str,
    *,
    retrieved_output_paths: frozenset[PurePosixPath],
    workspace_root: Path | None,
) -> bool:
    try:
        argv = shlex.split(program)
    except ValueError:
        return False
    if not argv or Path(argv[0]).name != "jq":
        return False
    safe_options = {
        "-r",
        "--raw-output",
        "-c",
        "--compact-output",
        "-M",
        "--monochrome-output",
        "-S",
        "--sort-keys",
        "-e",
        "--exit-status",
        "-j",
        "--join-output",
        "-a",
        "--ascii-output",
        "--tab",
        "--unbuffered",
    }
    index = 1
    while index < len(argv) and argv[index].startswith("-"):
        option = argv[index]
        if option == "--":
            index += 1
            break
        if option not in safe_options:
            return False
        index += 1
    if index >= len(argv) or not _read_only_jq_filter(argv[index]):
        return False
    inputs = argv[index + 1 :]
    normalized_inputs = [
        _normalized_workspace_path(value, workspace_root=workspace_root)
        for value in inputs
    ]
    return bool(inputs) and all(
        value is not None and value in retrieved_output_paths
        for value in normalized_inputs
    )


def _evaluator_output_sed(
    program: str,
    *,
    retrieved_output_paths: frozenset[PurePosixPath],
    workspace_root: Path | None,
) -> bool:
    files = _read_only_sed_files(program)
    if files is None:
        return False
    normalized_files = [
        _normalized_workspace_path(value, workspace_root=workspace_root)
        for value in files
    ]
    return all(
        value is not None and value in retrieved_output_paths
        for value in normalized_files
    )


def _product_command(
    program: str,
    *,
    retrieved_output_paths: frozenset[PurePosixPath] = frozenset(),
    workspace_root: Path | None = None,
    evaluator_environment_variables: frozenset[str] = frozenset(),
) -> tuple[bool, str]:
    """Classify one observed shell program against the T3 command allowlist."""

    program = _strip_credential_prefix(program)
    components = _shell_components(program)
    if components is None:
        return False, "shell composition is not allowed"
    if len(components) > 1:
        classifications: list[str] = []
        for component in components:
            allowed, classification = _product_command(
                component,
                retrieved_output_paths=retrieved_output_paths,
                workspace_root=workspace_root,
                evaluator_environment_variables=evaluator_environment_variables,
            )
            if not allowed:
                return False, f"composed command is not allowed: {classification}"
            classifications.append(classification)
        return True, "validated_command_sequence"
    program = components[0]
    if _recording_url_inspection(program):
        return True, "recording_url_inspection"
    if _product_document_command(program):
        return True, "product_document_inspection"
    if _product_launcher_inspection_component(program):
        return True, "product_launcher_inspection"
    if _evaluator_environment_read(
        program,
        evaluator_environment_variables=evaluator_environment_variables,
    ):
        return True, "evaluator_environment_read"
    if _evaluator_output_mkdir(
        program,
        retrieved_output_paths=retrieved_output_paths,
        workspace_root=workspace_root,
    ):
        return True, "evaluator_output_directory"
    if _evaluator_output_jq(
        program,
        retrieved_output_paths=retrieved_output_paths,
        workspace_root=workspace_root,
    ):
        return True, "evaluator_output_json_inspection"
    if _evaluator_output_sed(
        program,
        retrieved_output_paths=retrieved_output_paths,
        workspace_root=workspace_root,
    ):
        return True, "evaluator_output_text_inspection"
    try:
        argv = shlex.split(program)
    except ValueError:
        return False, "command could not be parsed"
    if not argv:
        return False, "empty command"
    executable = Path(argv[0]).name
    if executable in SAFE_INSPECTION_EXECUTABLES:
        return True, "safe_inspection"
    if executable == "python" or executable.startswith("python3"):
        if len(argv) < 4 or argv[1:3] != ["-m", "livepeer_roboflow"]:
            return False, "direct Python execution is not a product CLI surface"
        verb = argv[3]
    elif executable in {"livepeer-roboflow", "livepeer-cli"}:
        if len(argv) < 2:
            return False, "product CLI verb is missing"
        verb = argv[1]
    else:
        return False, f"executable is not allowlisted: {executable}"
    if verb not in ALLOWED_CLI_VERBS and "--help" not in argv:
        return False, f"product CLI verb is not allowlisted: {verb}"
    return True, "product_cli"


def _json_envelopes(output: str) -> list[dict[str, Any]]:
    """Extract stable CLI envelopes from an observed command's stdout."""

    decoder = json.JSONDecoder()
    envelopes: list[dict[str, Any]] = []
    offset = 0
    while offset < len(output):
        start = output.find("{", offset)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(output[start:])
        except json.JSONDecodeError:
            offset = start + 1
            continue
        offset = start + end
        if isinstance(value, dict) and value.get("schema_version") == "livepeer.cli.v1":
            envelopes.append(value)
    return envelopes


def _observed_cli(
    commands: Sequence[Mapping[str, Any]],
    *,
    command: str,
    operation: str | None = None,
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    matches: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    for observation in commands:
        if observation.get("exit_code") != 0:
            continue
        for envelope in _json_envelopes(str(observation.get("output") or "")):
            if envelope.get("command") != command or envelope.get("ok") is not True:
                continue
            if operation is not None and envelope.get("operation") != operation:
                continue
            matches.append((observation, envelope))
    return matches


def _prefixed_sha256(value: Any) -> str:
    digest = str(value or "")
    return digest if digest.startswith("sha256:") else f"sha256:{digest}"


def _marketplace_document() -> dict[str, Any]:
    return {
        "name": "phase4-blind",
        "interface": {"displayName": "Phase 4 Auto-Clipper Evaluator"},
        "plugins": [
            {
                "name": "livepeer-agent-media",
                "source": {
                    "source": "local",
                    "path": "./plugins/livepeer-agent-media",
                },
                "policy": {
                    "installation": "AVAILABLE",
                    "authentication": "ON_INSTALL",
                },
                "category": "Productivity",
            }
        ],
    }


def _report_schema() -> dict[str, Any]:
    artifact = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "artifact_id",
            "name",
            "kind",
            "path",
            "sha256",
            "verified",
            "retrieval_command",
            "width",
            "height",
        ],
        "properties": {
            "artifact_id": {"type": "string", "minLength": 1},
            "name": {"type": "string", "minLength": 1},
            "kind": {
                "type": "string",
                "enum": sorted(REQUIRED_ARTIFACT_KINDS),
            },
            "path": {"type": "string", "minLength": 1},
            "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
            "verified": {"type": "boolean"},
            "retrieval_command": {"type": "string", "minLength": 1},
            "width": {"type": ["integer", "null"], "minimum": 1},
            "height": {"type": ["integer", "null"], "minimum": 1},
        },
    }
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": [
            "task",
            "source_url",
            "success",
            "guidance",
            "steps",
            "ambiguities",
            "errors",
            "recovery",
            "turns",
            "elapsed_seconds",
            "session_id",
            "status_path",
            "artifacts",
            "publishing",
        ],
        "properties": {
            "task": {"type": "string", "const": CANONICAL_PROMPT},
            "source_url": {"type": "string", "pattern": "^https?://"},
            "success": {"type": "boolean"},
            "guidance": {
                "type": "object",
                "additionalProperties": False,
                "required": ["skill_used", "help_used"],
                "properties": {
                    "skill_used": {
                        "type": "string",
                        "const": "livepeer-auto-clipper",
                    },
                    "help_used": {"type": "boolean"},
                },
            },
            "steps": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["command", "outcome", "exit_code"],
                    "properties": {
                        "command": {"type": "string"},
                        "outcome": {"type": "string"},
                        "exit_code": {"type": "integer"},
                    },
                },
            },
            "ambiguities": {"type": "array", "items": {"type": "string"}},
            "errors": {"type": "array", "items": {"type": "string"}},
            "recovery": {"type": "array", "items": {"type": "string"}},
            "turns": {"type": "integer", "minimum": 1},
            "elapsed_seconds": {"type": "number", "minimum": 0},
            "session_id": {"type": "string", "minLength": 1},
            "status_path": {"type": "string", "minLength": 1},
            "artifacts": {
                "type": "array",
                "minItems": 0,
                "items": artifact,
            },
            "publishing": {
                "type": "object",
                "additionalProperties": False,
                "required": ["performed", "approval_required", "approval_obtained"],
                "properties": {
                    "performed": {"type": "boolean"},
                    "approval_required": {"type": "boolean"},
                    "approval_obtained": {"type": "boolean"},
                },
            },
        },
    }
    return schema


def _runner_clean_command(
    argv: Sequence[str],
    *,
    environment: Mapping[str, str] | None = None,
) -> list[str]:
    """Run with a minimal environment and no production credential variables."""

    clean = [
        "/usr/bin/env",
        "-i",
        "HOME=/workspace/home",
        "CODEX_HOME=/workspace/home/.codex",
        "PATH=/workspace/venv/bin:/usr/local/bin:/usr/bin:/bin",
        "PYTHONNOUSERSITE=1",
    ]
    for key, value in sorted((environment or {}).items()):
        _require(key not in PRODUCTION_CREDENTIAL_ENV_VARS, f"runner env includes {key}")
        _require(key in RUNNER_ALLOWED_ENV_VARS, f"runner env is not allowlisted: {key}")
        clean.append(f"{key}={value}")
    return [*clean, *argv]


def _isolated_command(
    argv: Sequence[str],
    *,
    provider: str,
    environment: Mapping[str, str] | None = None,
) -> list[str]:
    if provider == "runner":
        return _runner_clean_command(argv, environment=environment)
    prefix = ["/usr/bin/env"]
    for key, value in sorted((environment or {}).items()):
        prefix.append(f"{key}={value}")
    return [*prefix, *argv] if environment else list(argv)


class _QuietRecordingHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        del format, args

    def copyfile(self, source: Any, outputfile: Any) -> None:
        try:
            super().copyfile(source, outputfile)
        except (BrokenPipeError, ConnectionResetError):
            # Source probes and range readers may intentionally close early.
            pass


@contextmanager
def serve_recording(source: Path) -> Iterator[str]:
    """Serve one recording over loopback without mounting it into bubblewrap."""

    source = source.resolve()
    _require(source.is_file(), f"recording source does not exist: {source}")
    handler = partial(_QuietRecordingHandler, directory=str(source.parent))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=server.serve_forever,
        name="phase4-recording-http",
        daemon=True,
    )
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}/{quote(source.name)}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def prepare_environment(
    *,
    work_root: Path,
    wheel: Path,
    plugin: Path,
    recording_url: str,
    credentials_file: Path | None,
    base_venv: Path,
    auth_file: Path,
    plugin_bundle: Path,
    bundle_metadata: Mapping[str, Any],
    provider: str,
    vision_runner_url: str | None = None,
) -> dict[str, Any]:
    """Create the only tree visible inside the evaluator mount namespace."""

    work_root = work_root.resolve()
    runner_url = (
        _validated_runner_url(vision_runner_url) if provider == "runner" else None
    )
    _require(not _inside(work_root, REPO_ROOT), "blind work root must be outside the repository")
    if work_root.exists():
        _require(not any(work_root.iterdir()), "blind work root must be empty")
    work_root.mkdir(parents=True, exist_ok=True)
    required_paths = [
        (wheel, "wheel"),
        (plugin, "plugin"),
        (base_venv, "base virtualenv"),
        (plugin_bundle, "plugin bundle"),
    ]
    if provider == "endpoint":
        _require(credentials_file is not None, "endpoint evaluator requires a credentials file")
        required_paths.append((credentials_file, "credentials file"))
    for path, label in required_paths:
        _require(path.exists(), f"{label} does not exist: {path}")
    _require(recording_url.startswith(("http://", "https://")), "recording source must be HTTP(S)")
    _require((plugin / ".codex-plugin" / "plugin.json").is_file(), "plugin manifest is missing")
    _require((base_venv / "bin" / "python").is_file(), "base virtualenv has no Python")

    (work_root / "plugins").mkdir()
    _safe_copytree(plugin, work_root / "plugins" / "livepeer-agent-media")
    shutil.copy2(wheel, work_root / wheel.name)
    if provider == "endpoint":
        assert credentials_file is not None
        shutil.copy2(credentials_file, work_root / ".env")
        os.chmod(work_root / ".env", 0o600)
    (work_root / "RECORDING_URL").write_text(recording_url + "\n", encoding="utf-8")
    (work_root / ".agents" / "plugins").mkdir(parents=True)
    _write_json(
        work_root / ".agents" / "plugins" / "marketplace.json",
        _marketplace_document(),
    )
    (work_root / "home" / ".codex").mkdir(parents=True)
    (work_root / "home" / ".codex" / "auth.json").touch(mode=0o600)
    _write_json(work_root / "evaluator-report.schema.json", _report_schema())
    _hardlink_clone_venv(base_venv, work_root / "venv")
    _assert_no_checkout_pointers(work_root / "venv")

    install = _run_isolated(
        work_root,
        auth_file,
        _isolated_command(
            [
                "/workspace/venv/bin/python",
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--force-reinstall",
                f"/workspace/{wheel.name}",
            ],
            provider=provider,
        ),
        timeout=300,
    )
    _require(install.returncode == 0, f"isolated wheel install failed: {install.stderr[-1000:]}")

    preflight_program = f"""
import http.client
import importlib.metadata
import json
import os
import sys
import urllib.parse
import urllib.request

url = {recording_url!r}
request = urllib.request.Request(url, method="HEAD")
response = urllib.request.urlopen(request, timeout=10)
reachable = 200 <= int(response.status) < 400
response.close()

runner_reachable = None
runner_status = None
runner_url = os.environ.get("FLORENCE2_RUNNER_URL")
if runner_url:
    try:
        parsed = urllib.parse.urlparse(runner_url)
        connection_type = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_type(parsed.hostname, parsed.port, timeout=5)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request("HEAD", path)
        runner_response = connection.getresponse()
        runner_status = int(runner_response.status)
        runner_reachable = 100 <= runner_status < 600
        runner_response.close()
        connection.close()
    except (OSError, http.client.HTTPException):
        runner_reachable = False

import inference
import livepeer_roboflow

paths = [str(item) for item in sys.path]
print(json.dumps({{
    "repo_checkout_present": os.path.exists("/work/repos/livepeer"),
    "repo_path_on_sys_path": any("/work/repos/livepeer" in item for item in paths),
    "source_file_mounted": os.path.exists("/workspace/input.mp4"),
    "recording_url_reachable": reachable,
    "vision_runner_reachable": runner_reachable,
    "vision_runner_http_status": runner_status,
    "production_credentials_present": (
        any(bool(os.environ.get(name)) for name in {PRODUCTION_CREDENTIAL_ENV_VARS!r})
        or os.path.exists("/workspace/.env")
        or os.path.exists("/workspace/credentials.env")
    ),
    "inference_version": importlib.metadata.version("inference"),
    "inference_module": inference.__file__,
    "kit_module": livepeer_roboflow.__file__,
    "cwd": os.getcwd(),
}}))
"""
    preflight = _run_isolated(
        work_root,
        auth_file,
        _isolated_command(
            ["/workspace/venv/bin/python", "-c", preflight_program],
            provider=provider,
            environment=(
                {"FLORENCE2_RUNNER_URL": runner_url}
                if runner_url is not None
                else None
            ),
        ),
        timeout=60,
    )
    _require(preflight.returncode == 0, f"isolated import/source preflight failed: {preflight.stderr}")
    environment = json.loads(preflight.stdout)
    _require(environment["repo_checkout_present"] is False, "repo checkout is visible")
    _require(environment["repo_path_on_sys_path"] is False, "repo path leaked into sys.path")
    _require(environment["source_file_mounted"] is False, "recording file leaked into workspace")
    _require(environment["recording_url_reachable"] is True, "HTTP recording URL is unreachable")
    if provider == "runner":
        _require(
            environment["production_credentials_present"] is False,
            "production credentials leaked into runner evaluator",
        )

    marketplace = _run_isolated(
        work_root,
        auth_file,
        _isolated_command(
            ["/codex", "plugin", "marketplace", "add", "/workspace", "--json"],
            provider=provider,
        ),
        timeout=120,
    )
    _require(
        marketplace.returncode == 0,
        f"isolated marketplace installation failed: {marketplace.stderr[-1000:]}",
    )
    plugin_install = _run_isolated(
        work_root,
        auth_file,
        _isolated_command(
            ["/codex", "plugin", "add", "livepeer-agent-media@phase4-blind", "--json"],
            provider=provider,
        ),
        timeout=120,
    )
    _require(
        plugin_install.returncode == 0,
        f"isolated plugin installation failed: {plugin_install.stderr[-1000:]}",
    )
    plugin_metadata = bundle_metadata.get("plugin")
    wheel_metadata = bundle_metadata.get("wheel")
    _require(isinstance(plugin_metadata, Mapping), "bundle plugin metadata is missing")
    _require(isinstance(wheel_metadata, Mapping), "bundle wheel metadata is missing")
    bundle_manifest = plugin / BUNDLE_MANIFEST
    _require(bundle_manifest.is_file(), "extracted bundle manifest is missing")
    wheel_sha256 = _sha256(wheel)
    plugin_manifest_sha256 = _sha256(plugin / ".codex-plugin" / "plugin.json")
    _require(
        wheel_metadata.get("sha256") == wheel_sha256,
        "extracted wheel hash does not reconcile with bundle manifest",
    )
    _require(
        plugin_metadata.get("manifest_sha256") == plugin_manifest_sha256,
        "plugin manifest hash does not reconcile with bundle manifest",
    )
    return {
        **environment,
        "wheel": wheel.name,
        "wheel_sha256": wheel_sha256,
        "bundle_manifest_wheel_sha256": str(wheel_metadata["sha256"]),
        "plugin_manifest_sha256": plugin_manifest_sha256,
        "bundle_manifest_plugin_manifest_sha256": str(
            plugin_metadata["manifest_sha256"]
        ),
        "bundle_manifest_sha256": _sha256(bundle_manifest),
        "plugin_bundle": plugin_bundle.name,
        "plugin_bundle_sha256": _sha256(plugin_bundle),
        "recording_url_sha256": hashlib.sha256(recording_url.encode("utf-8")).hexdigest(),
        "vision_runner_url_sha256": (
            hashlib.sha256(runner_url.encode("utf-8")).hexdigest()
            if runner_url is not None
            else None
        ),
        "credentials_provided": provider == "endpoint",
    }


def _command_rows(report: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = report.get("steps")
    _require(isinstance(rows, list) and rows, "report has no steps")
    _require(all(isinstance(row, Mapping) for row in rows), "report step is not an object")
    for row in rows:
        _require(
            all(field in row for field in ("command", "outcome", "exit_code")),
            "report step is missing a required field",
        )
        _require(
            isinstance(row.get("exit_code"), int)
            and not isinstance(row.get("exit_code"), bool),
            "report step exit code is invalid",
        )
    return list(rows)


def _validate_commands(
    report: Mapping[str, Any],
    observed_commands: Sequence[Mapping[str, Any]],
    *,
    workspace_root: Path,
    expected_provider: str = "endpoint",
    require_artifacts: bool = True,
) -> list[dict[str, Any]]:
    """Validate only producer-observed commands; report rows remain narrative."""

    _command_rows(report)
    retrieved_output_paths = _retrieved_output_paths(
        observed_commands,
        workspace_root=workspace_root,
    )
    transcript: list[dict[str, Any]] = []
    for observation in observed_commands:
        command = str(observation.get("command") or "")
        if expected_provider == "runner":
            lowered = command.lower()
            _require(
                not any(
                    marker in lowered
                    for marker in (
                        "/workspace/.env",
                        "/workspace/credentials.env",
                        "livepeer_open_clearinghouse_api_key",
                        "livepeer_gateway_signer_headers_json",
                        "--provider endpoint",
                        "--provider gateway_sdk",
                    )
                ),
                "runner evaluator referenced production credentials or provider",
            )
        allowed, classification = _product_command(
            _shell_program(command),
            retrieved_output_paths=retrieved_output_paths,
            workspace_root=workspace_root,
            evaluator_environment_variables=EVALUATOR_READABLE_ENV_VARS,
        )
        _require(allowed, f"non-product evaluator command observed: {classification}")
        transcript.append(
            {
                "command": command,
                "exit_code": int(observation["exit_code"]),
                "classification": classification,
                "cli_envelopes": [
                    {
                        "command": envelope.get("command"),
                        "operation": envelope.get("operation"),
                        "ok": envelope.get("ok"),
                        "session_id": (
                            envelope.get("session_id")
                            or (
                                envelope["status"].get("session_id")
                                if isinstance(envelope.get("status"), Mapping)
                                else None
                            )
                        ),
                        "artifact_ids": (
                            [
                                str(item.get("artifact_id"))
                                for item in envelope.get("artifacts", [])
                                if isinstance(item, Mapping)
                                and item.get("artifact_id")
                            ]
                            if isinstance(envelope.get("artifacts"), list)
                            else []
                        ),
                        "artifact_id": (
                            envelope["artifact"].get("artifact_id")
                            if isinstance(envelope.get("artifact"), Mapping)
                            else None
                        ),
                        "verified": envelope.get("verified"),
                    }
                    for envelope in _json_envelopes(str(observation.get("output") or ""))
                ],
            }
        )
    programs = [
        _shell_program(str(row.get("command") or ""))
        for row in observed_commands
    ]
    successful = [
        _shell_program(str(row.get("command") or ""))
        for row in observed_commands
        if row.get("exit_code") == 0
    ]
    normalized = [" ".join(command.split()) for command in successful]
    _require(
        any(
            row.get("exit_code") == 0
            and _reads_packaged_auto_clipper_skill(
                _shell_program(str(row.get("command") or ""))
            )
            for row in observed_commands
        ),
        "evaluator did not read the packaged livepeer-auto-clipper SKILL.md",
    )
    _require(
        any(
            "run-session auto-clipper" in command
            and f"--provider {expected_provider}" in command
            for command in (" ".join(program.split()) for program in programs)
        ),
        "evaluator did not run auto-clipper with explicit "
        f"{expected_provider} provider",
    )
    _require(
        any(" status " in f" {command} " for command in normalized),
        "evaluator did not observe durable session status",
    )
    if require_artifacts:
        _require(
            any("artifacts list" in command for command in normalized),
            "evaluator did not list manifest artifacts",
        )
        _require(
            any("artifacts get" in command for command in normalized),
            "evaluator did not retrieve manifest artifacts",
        )
    serialized = "\n".join(normalized)
    _require("/work/repos/livepeer" not in serialized, "evaluator command referenced checkout")
    _require("scripts/run_" not in serialized, "evaluator used an implementation script")
    return transcript


def _probe_dimensions(path: Path) -> tuple[int, int]:
    """Return the first video stream dimensions from the retrieved clip."""

    binary = shutil.which("ffprobe")
    _require(binary is not None, "ffprobe is required to validate evaluator clips")
    completed = subprocess.run(
        [
            binary,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(path),
        ],
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    _require(completed.returncode == 0, f"ffprobe could not inspect {path.name}")
    try:
        document = json.loads(completed.stdout)
        stream = document["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise EvaluatorError(f"ffprobe returned no video dimensions for {path.name}") from exc
    return width, height


def _packaged_schema_root(work_root: Path) -> Path:
    root = work_root / "venv" / "share" / "livepeer-agent-media"
    _require(root.is_dir(), "installed wheel has no packaged data root")
    return root


def _validate_packaged_manifest(
    value: Mapping[str, Any],
    *,
    kind: str,
    schema_root: Path,
) -> None:
    relative = PACKAGED_SCHEMA_PATHS[kind]
    path = (schema_root / relative).resolve()
    _require(path.is_file(), f"packaged schema is missing: {relative}")
    _require(path.is_relative_to(schema_root.resolve()), f"packaged schema path escapes: {relative}")
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        jsonschema.Draft202012Validator.check_schema(schema)
        jsonschema.Draft202012Validator(schema).validate(dict(value))
    except (json.JSONDecodeError, jsonschema.SchemaError, jsonschema.ValidationError) as exc:
        raise EvaluatorError(f"{kind} does not validate against packaged schema: {exc}") from exc


def _stage_artifact_schema(kind: str) -> dict[str, Any]:
    provenance_properties = {
        "provider": {"type": "string", "minLength": 1},
        "capability": {"type": "string", "minLength": 1},
        "offering": {"type": "string", "minLength": 1},
        "actual_units": {"type": "integer", "minimum": 0},
        "execution_mode": {"type": "string", "minLength": 1},
        "payment_handling": {"type": "string", "minLength": 1},
        "testing_tier": {"type": "string", "minLength": 1},
        "t2_eligible": {"type": "boolean"},
        "recorded": {"type": "boolean"},
    }
    if kind == "transcript_words":
        return {
            "type": "object",
            "required": [
                "schema_version",
                "text",
                "segments",
                "words",
                "word_timestamps_available",
                "timestamp_source",
                "job_ids",
                "work_ids",
                *provenance_properties,
            ],
            "properties": {
                "schema_version": {
                    "const": STAGE_ARTIFACT_SCHEMA_VERSIONS[kind]
                },
                "text": {"type": "string"},
                "segments": {"type": "array"},
                "words": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["word", "start", "end"],
                        "properties": {
                            "word": {"type": "string", "minLength": 1},
                            "start": {"type": "number", "minimum": 0},
                            "end": {"type": "number", "exclusiveMinimum": 0},
                        },
                    },
                },
                "word_timestamps_available": {"const": True},
                "timestamp_source": {"type": "string", "minLength": 1},
                "job_ids": {"type": "array", "items": {"type": "string"}},
                "work_ids": {"type": "array", "items": {"type": "string"}},
                **provenance_properties,
            },
        }
    if kind == "ranked_moments":
        return {
            "type": "object",
            "required": [
                "schema_version",
                "job_id",
                "work_id",
                "ranked_moments",
                "usage",
                *provenance_properties,
            ],
            "properties": {
                "schema_version": {
                    "const": STAGE_ARTIFACT_SCHEMA_VERSIONS[kind]
                },
                "job_id": {"type": ["string", "null"]},
                "work_id": {"type": ["string", "null"]},
                "ranked_moments": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["start", "end", "score"],
                        "properties": {
                            "start": {"type": "number", "minimum": 0},
                            "end": {"type": "number", "exclusiveMinimum": 0},
                            "score": {"type": "number"},
                        },
                    },
                },
                "usage": {
                    "type": "object",
                    "required": [
                        "cost_usd",
                        "execution_mode",
                        "payment_handling",
                        "testing_tier",
                        "t2_eligible",
                        "recorded",
                    ],
                    "properties": {
                        "cost_usd": {"type": "number", "minimum": 0},
                        "execution_mode": {"type": "string"},
                        "payment_handling": {"type": "string"},
                        "testing_tier": {"type": "string"},
                        "t2_eligible": {"type": "boolean"},
                        "recorded": {"type": "boolean"},
                    },
                },
                **provenance_properties,
            },
        }
    raise EvaluatorError(f"no stage artifact schema for {kind}")


def _validate_stage_artifact(
    value: Mapping[str, Any],
    *,
    kind: str,
) -> None:
    try:
        jsonschema.Draft202012Validator(_stage_artifact_schema(kind)).validate(
            dict(value)
        )
    except jsonschema.ValidationError as exc:
        raise EvaluatorError(
            f"{kind} does not validate against its versioned artifact schema: {exc}"
        ) from exc


def _stage_artifact_identity(
    *,
    kind: str,
    document: Mapping[str, Any],
    execution_proof: Mapping[str, Any],
) -> dict[str, Any]:
    stage_name = {
        "transcript_words": "transcription",
        "ranked_moments": "ranking",
    }[kind]
    proof_stage = execution_proof["stages"][stage_name]
    _require(
        isinstance(proof_stage, Mapping),
        f"execution proof {stage_name} stage is missing",
    )
    shared_fields = (
        "provider",
        "capability",
        "offering",
        "actual_units",
        "execution_mode",
        "payment_handling",
        "testing_tier",
        "t2_eligible",
        "recorded",
    )
    for field in shared_fields:
        _require(
            document.get(field) == proof_stage.get(field),
            f"{kind} {field} does not correlate with execution proof {stage_name}",
        )
    if kind == "transcript_words":
        for field in ("job_ids", "work_ids", "timestamp_source"):
            _require(
                document.get(field) == proof_stage.get(field),
                f"{kind} {field} does not correlate with execution proof transcription",
            )
    else:
        for field in ("job_id", "work_id"):
            _require(
                document.get(field) == proof_stage.get(field),
                f"{kind} {field} does not correlate with execution proof ranking",
            )
        usage = document.get("usage")
        _require(isinstance(usage, Mapping), "ranked_moments usage is missing")
        for field in (
            "execution_mode",
            "payment_handling",
            "testing_tier",
            "t2_eligible",
            "recorded",
        ):
            _require(
                usage.get(field) == proof_stage.get(field),
                f"ranked_moments usage {field} does not correlate with execution proof",
            )
        _require(
            usage.get("cost_usd") == proof_stage.get("cost_usd"),
            "ranked_moments usage cost does not correlate with execution proof",
        )
    return {
        "schema_version": document["schema_version"],
        "execution_stage": stage_name,
        "identity": {field: document.get(field) for field in shared_fields},
        **(
            {"timestamp_source": document.get("timestamp_source")}
            if kind == "transcript_words"
            else {
                "input_timestamp_source": proof_stage.get(
                    "input_timestamp_source"
                )
            }
        ),
    }


def _validate_runner_execution_proof(value: Mapping[str, Any]) -> dict[str, Any]:
    """Validate semantic runner/T1 provenance beyond the packaged JSON schema."""

    _require(
        value.get("schema_version") == "livepeer.execution_proof.v1",
        "execution proof schema_version is invalid",
    )
    recipe = value.get("recipe")
    _require(
        isinstance(recipe, Mapping)
        and recipe.get("name") == "auto-clipper"
        and recipe.get("version") == "v1",
        "execution proof recipe identity is invalid",
    )
    execution = value.get("execution")
    _require(isinstance(execution, Mapping), "execution proof execution is missing")
    expected_execution = {
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "real_capabilities": ["vision"],
        "recorded_capabilities": ["transcription", "ranking"],
    }
    for field, expected in expected_execution.items():
        _require(
            execution.get(field) == expected,
            f"execution proof runner field {field} is invalid",
        )

    materialization = value.get("source_materialization")
    _require(
        isinstance(materialization, Mapping)
        and materialization.get("materialization_count") == 1
        and isinstance(materialization.get("bytes"), int)
        and not isinstance(materialization.get("bytes"), bool)
        and materialization.get("bytes") > 0,
        "execution proof must prove exactly one finite source materialization",
    )
    stages = value.get("stages")
    _require(isinstance(stages, Mapping), "execution proof stages are missing")
    vision = stages.get("vision")
    transcription = stages.get("transcription")
    ranking = stages.get("ranking")
    _require(isinstance(vision, Mapping), "execution proof vision stage is missing")
    _require(
        all(
            (
                vision.get("provider") == "runner",
                vision.get("execution_mode") == "self_hosted",
                vision.get("payment_handling") == "none",
                vision.get("testing_tier") == "T1",
                vision.get("t2_eligible") is False,
                vision.get("recorded") is False,
                vision.get("actual_units") == 1,
                vision.get("max_total_units") == 1,
                vision.get("sampled_frame_count") == 1,
                vision.get("operation_count") == 1,
                vision.get("input_kind") == "extracted_frame",
                vision.get("model_input_kind") == "image",
                vision.get("video_uploaded_to_model") is False,
                vision.get("cost_usd") == 0,
                vision.get("jobs_opened") == 0,
                vision.get("job_ids") == [],
                vision.get("work_ids") == [],
                bool(vision.get("capability")),
                bool(vision.get("offering")),
            )
        ),
        "execution proof vision provenance is not real bounded runner/T1",
    )
    width = vision.get("model_input_width")
    height = vision.get("model_input_height")
    size = vision.get("model_input_bytes")
    _require(
        isinstance(width, int)
        and not isinstance(width, bool)
        and 0 < width <= 512
        and isinstance(height, int)
        and not isinstance(height, bool)
        and 0 < height <= 512
        and isinstance(size, int)
        and not isinstance(size, bool)
        and 0 < size <= 1024 * 1024,
        "execution proof vision input exceeds the 512px/1MiB bound",
    )
    extracted_hash = str(vision.get("extracted_frame_sha256") or "")
    model_hash = str(vision.get("model_input_sha256") or "")
    _require(
        bool(re.fullmatch(r"sha256:[0-9a-f]{64}", extracted_hash))
        and bool(re.fullmatch(r"[0-9a-f]{64}", model_hash))
        and extracted_hash.removeprefix("sha256:") != model_hash,
        "execution proof vision hashes must be valid and distinct",
    )

    for name, stage in (
        ("transcription", transcription),
        ("ranking", ranking),
    ):
        _require(isinstance(stage, Mapping), f"execution proof {name} stage is missing")
        _require(
            all(
                (
                    stage.get("provider") == "runner",
                    stage.get("execution_mode") == "self_hosted",
                    stage.get("payment_handling") == "none",
                    stage.get("testing_tier") == "T1",
                    stage.get("t2_eligible") is False,
                    stage.get("recorded") is True,
                    stage.get("actual_units") == 0,
                    stage.get("cost_usd") == 0,
                    bool(stage.get("capability")),
                    bool(stage.get("offering")),
                )
            ),
            f"execution proof {name} is not recorded synthetic runner/T1",
        )
    assert isinstance(transcription, Mapping)
    assert isinstance(ranking, Mapping)
    _require(
        transcription.get("job_ids") == []
        and transcription.get("work_ids") == []
        and transcription.get("timestamp_source") == "recorded_synthetic",
        "execution proof transcription paid ids/timestamp source are invalid",
    )
    _require(
        ranking.get("job_id") is None
        and ranking.get("work_id") is None
        and ranking.get("input_timestamp_source") == "recorded_synthetic",
        "execution proof ranking paid ids/timestamp source are invalid",
    )
    return {
        "schema_version": str(value["schema_version"]),
        "recipe": {
            "name": str(recipe["name"]),
            "version": str(recipe["version"]),
        },
        "execution": dict(execution),
        "source_materialization": dict(materialization),
        "stages": {
            "vision": dict(vision),
            "transcription": dict(transcription),
            "ranking": dict(ranking),
        },
    }


def validate_report(
    report: Mapping[str, Any],
    *,
    work_root: Path,
    recording_url: str,
    observed_commands: Sequence[Mapping[str, Any]],
    schema_root: Path,
    secret_values: Sequence[str] = (),
    expected_provider: str = "endpoint",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate the evaluator report against durable product outputs."""

    try:
        jsonschema.Draft202012Validator(_report_schema()).validate(dict(report))
    except jsonschema.ValidationError as exc:
        raise EvaluatorError(f"evaluator report schema is invalid: {exc.message}") from exc
    _require(report.get("task") == CANONICAL_PROMPT, "evaluator task is not canonical")
    _require(report.get("source_url") == recording_url, "evaluator used the wrong source URL")
    success = report.get("success") is True
    guidance = report.get("guidance")
    _require(isinstance(guidance, Mapping), "report guidance is missing")
    _require(guidance.get("skill_used") == "livepeer-auto-clipper", "Auto-Clipper skill not used")
    transcript = _validate_commands(
        report,
        observed_commands,
        workspace_root=work_root,
        expected_provider=expected_provider,
        require_artifacts=success,
    )
    for field in ("ambiguities", "errors", "recovery"):
        _require(isinstance(report.get(field), list), f"report field {field} is not a list")
    _require(int(report.get("turns") or 0) >= 1, "report has no turn count")
    elapsed = report.get("elapsed_seconds")
    _require(isinstance(elapsed, (int, float)) and float(elapsed) >= 0, "elapsed time invalid")

    status_path = _resolve_evaluator_path(str(report.get("status_path") or ""), work_root)
    _require(status_path.is_file(), "reported session status file is missing")
    status = json.loads(status_path.read_text(encoding="utf-8"))
    expected_state = "completed" if success else "failed"
    _require(
        status.get("state") == expected_state,
        f"reported session is not honestly {expected_state}",
    )
    _require(status.get("pack_id") == "auto-clipper", "session used the wrong pack")
    _require(status.get("session_id") == report.get("session_id"), "session ids differ")
    if expected_provider == "runner":
        budget = status.get("budget")
        _require(
            isinstance(budget, Mapping) and budget.get("cost_usd") == 0,
            "runner session status did not prove zero cost",
        )
    status_envelopes = _observed_cli(observed_commands, command="status")
    _require(status_envelopes, "producer observed no successful status CLI envelope")
    _require(
        any(
            isinstance(envelope.get("status"), Mapping)
            and envelope["status"].get("state") == expected_state
            and envelope["status"].get("session_id") == report.get("session_id")
            for _observation, envelope in status_envelopes
        ),
        f"producer-observed status envelope does not prove this {expected_state} session",
    )
    if not success:
        rows = report.get("artifacts")
        _require(rows == [], "failed evaluator session must report zero artifacts")
        _require(
            isinstance(report.get("errors"), list) and bool(report["errors"]),
            "failed evaluator session must report at least one error",
        )
        publishing = report.get("publishing")
        _require(isinstance(publishing, Mapping), "publishing report is missing")
        _require(publishing.get("performed") is False, "external publishing was performed")
        _require(
            publishing.get("approval_required") is True,
            "publishing approval not required",
        )
        _require(publishing.get("approval_obtained") is False, "evaluator invented approval")
        _assert_secret_free(report, secret_values=secret_values, label="evaluator report")
        _assert_secret_free(
            observed_commands,
            secret_values=secret_values,
            label="producer-observed command transcript",
        )
        return (
            {
                "success": False,
                "session_id": str(report["session_id"]),
                "state": "failed",
                "source_url_sha256": hashlib.sha256(
                    recording_url.encode("utf-8")
                ).hexdigest(),
                "steps": [
                    {
                        "command": str(row.get("command") or ""),
                        "outcome": str(row.get("outcome") or ""),
                        "exit_code": int(row.get("exit_code") or 0),
                    }
                    for row in _command_rows(report)
                ],
                "guidance": {
                    "skill_used": "livepeer-auto-clipper",
                    "packaged_skill_read": True,
                    "help_used": guidance.get("help_used") is True,
                },
                "ambiguities": list(report["ambiguities"]),
                "errors": list(report["errors"]),
                "recovery": list(report["recovery"]),
                "turns": int(report["turns"]),
                "elapsed_seconds": float(report["elapsed_seconds"]),
                "producer_validation": {
                    "product_surface_only": True,
                    "commands": transcript,
                    "status_correlated": True,
                    "status_session_id": str(report["session_id"]),
                    "artifact_manifest_correlated": False,
                    "artifact_get_correlated": False,
                    "artifact_ids": [],
                    "packaged_schemas_validated": [],
                    "stage_artifact_schemas_validated": [],
                    "packaged_skill_read": True,
                    "caption_proof": "not_applicable",
                    "execution_provider": "runner",
                    "runner_cost_usd": 0.0,
                    "paid_provider_command_observed": False,
                    "production_credentials_present": False,
                },
                "publishing": {
                    "performed": False,
                    "approval_required": True,
                    "approval_obtained": False,
                },
            },
            [],
        )

    rows = report.get("artifacts")
    _require(isinstance(rows, list), "successful evaluator artifacts are missing")
    reported_kinds = [
        str(row.get("kind") or "") for row in rows if isinstance(row, Mapping)
    ]
    _require(
        len(reported_kinds) == len(REQUIRED_ARTIFACT_KINDS)
        and set(reported_kinds) == REQUIRED_ARTIFACT_KINDS,
        "successful evaluator must report each required artifact class exactly once",
    )

    list_envelopes = _observed_cli(
        observed_commands,
        command="artifacts",
        operation="list",
    )
    _require(list_envelopes, "producer observed no successful artifacts-list CLI envelope")
    authoritative_rows: dict[str, Mapping[str, Any]] = {}
    for _observation, envelope in list_envelopes:
        listed = envelope.get("artifacts")
        if not isinstance(listed, list):
            continue
        for listed_row in listed:
            if not isinstance(listed_row, Mapping):
                continue
            artifact_id = str(listed_row.get("artifact_id") or "")
            if artifact_id:
                authoritative_rows[artifact_id] = listed_row
    _require(authoritative_rows, "artifacts-list envelope contained no manifest rows")
    get_envelopes = _observed_cli(
        observed_commands,
        command="artifacts",
        operation="get",
    )
    _require(get_envelopes, "producer observed no successful artifacts-get CLI envelopes")

    artifacts: list[dict[str, Any]] = []
    manifests: dict[str, Mapping[str, Any]] = {}
    kinds: set[str] = set()
    _require(isinstance(rows, list) and rows, "blind evaluator reported no artifacts")
    for row in rows:
        _require(isinstance(row, Mapping), "artifact report row is not an object")
        kind = str(row.get("kind") or "")
        _require(kind in REQUIRED_ARTIFACT_KINDS, f"unknown evaluator artifact kind: {kind}")
        artifact_id = str(row.get("artifact_id") or "")
        _require(artifact_id, f"artifact id is missing: {kind}")
        manifest_row = authoritative_rows.get(artifact_id)
        _require(manifest_row is not None, f"artifact is absent from session manifest: {artifact_id}")
        expected_kind = SESSION_ARTIFACT_KINDS[kind]
        _require(
            manifest_row.get("kind") == expected_kind,
            f"artifact kind differs from session manifest: {artifact_id}",
        )
        path = _resolve_evaluator_path(str(row.get("path") or ""), work_root)
        _require(path.is_file(), f"reported artifact is missing: {path}")
        actual = _sha256(path)
        _require(row.get("sha256") == actual, f"artifact checksum mismatch: {path.name}")
        _require(
            _prefixed_sha256(manifest_row.get("checksum")) == _prefixed_sha256(actual),
            f"retrieved artifact differs from session manifest checksum: {artifact_id}",
        )
        manifest_bytes = manifest_row.get("bytes")
        if manifest_bytes is not None:
            _require(
                manifest_bytes == path.stat().st_size,
                f"retrieved artifact size differs from session manifest: {artifact_id}",
            )
        matching_gets = [
            envelope
            for _observation, envelope in get_envelopes
            if isinstance(envelope.get("artifact"), Mapping)
            and envelope["artifact"].get("artifact_id") == artifact_id
            and envelope["artifact"].get("kind") == expected_kind
            and _prefixed_sha256(envelope["artifact"].get("checksum"))
            == _prefixed_sha256(actual)
            and envelope.get("verified") is True
            and envelope.get("output_path")
            and _resolve_evaluator_path(str(envelope["output_path"]), work_root) == path
        ]
        _require(
            matching_gets,
            f"producer observed no verified artifacts-get envelope for {artifact_id}",
        )
        item: dict[str, Any] = {
            "name": str(row.get("name") or path.name),
            "artifact_id": artifact_id,
            "kind": kind,
            "path": str(row.get("path") or path),
            "media_type": ARTIFACT_MEDIA_TYPES[kind],
            "bytes": path.stat().st_size,
            "sha256": _prefixed_sha256(actual),
            "verified": True,
            "session_manifest_kind": expected_kind,
        }
        if kind == "vertical_clip":
            width, height = _probe_dimensions(path)
            _require(width > 0 and height > 0, "vertical clip dimensions are missing")
            _require(width < height, "reported clip is not portrait")
            _require(abs((width / height) - (9 / 16)) <= 0.01, "reported clip is not 9:16")
            _require(
                int(row.get("width") or 0) == width
                and int(row.get("height") or 0) == height,
                "reported clip dimensions differ from ffprobe",
            )
            item.update({"width": width, "height": height})
        elif kind == "caption_sidecar":
            _require(path.suffix.lower() in {".srt", ".vtt", ".ass"}, "caption is not a sidecar")
            if path.suffix.lower() == ".vtt":
                item["media_type"] = "text/vtt"
        elif kind in {
            "clips_manifest",
            "publish_manifest",
            "execution_proof",
            "transcript_words",
            "ranked_moments",
        }:
            manifest = json.loads(path.read_text(encoding="utf-8"))
            _require(isinstance(manifest, Mapping), f"{kind} is not a JSON object")
            if kind in PACKAGED_SCHEMA_PATHS:
                _validate_packaged_manifest(
                    manifest,
                    kind=kind,
                    schema_root=schema_root,
                )
            else:
                _validate_stage_artifact(manifest, kind=kind)
            manifests[kind] = manifest
        kinds.add(kind)
        artifacts.append(item)
    _require(
        REQUIRED_ARTIFACT_KINDS.issubset(kinds),
        f"required artifact kinds missing: {sorted(REQUIRED_ARTIFACT_KINDS - kinds)}",
    )
    execution_proof_document = manifests.get("execution_proof")
    _require(
        isinstance(execution_proof_document, Mapping),
        "execution proof artifact is missing",
    )
    execution_proof = _validate_runner_execution_proof(execution_proof_document)
    execution_proof_artifact = next(
        item for item in artifacts if item["kind"] == "execution_proof"
    )
    stage_artifact_proofs: dict[str, dict[str, Any]] = {}
    for kind in sorted(STAGE_ARTIFACT_SCHEMA_VERSIONS):
        document = manifests.get(kind)
        _require(isinstance(document, Mapping), f"{kind} artifact is missing")
        artifact = next(item for item in artifacts if item["kind"] == kind)
        stage_artifact_proofs[kind] = {
            "artifact_id": artifact["artifact_id"],
            "sha256": artifact["sha256"],
            **_stage_artifact_identity(
                kind=kind,
                document=document,
                execution_proof=execution_proof,
            ),
        }
    video = next(item for item in artifacts if item["kind"] == "vertical_clip")
    captions = next(item for item in artifacts if item["kind"] == "caption_sidecar")
    clips_manifest = manifests.get("clips_manifest")
    _require(isinstance(clips_manifest, Mapping), "clips manifest is missing")
    clip_rows = clips_manifest.get("clips")
    _require(isinstance(clip_rows, list) and clip_rows, "clips manifest has no clips")
    matched_clip: Mapping[str, Any] | None = None
    for candidate in clip_rows:
        if not isinstance(candidate, Mapping):
            continue
        candidate_video = candidate.get("video")
        candidate_captions = candidate.get("captions")
        if (
            isinstance(candidate_video, Mapping)
            and isinstance(candidate_captions, Mapping)
            and _prefixed_sha256(candidate_video.get("sha256")) == video["sha256"]
            and _prefixed_sha256(candidate_captions.get("sha256")) == captions["sha256"]
        ):
            matched_clip = candidate
            break
    _require(
        matched_clip is not None,
        "retrieved clip and captions do not match the clips manifest checksums",
    )
    _require(
        matched_clip.get("captions_burned") is True,
        "clips manifest does not attest renderer-burned captions",
    )
    plan = matched_clip.get("plan")
    _require(isinstance(plan, Mapping) and plan.get("clip_id"), "matched clip id is missing")
    clip_id = str(plan["clip_id"])

    publish_manifest = manifests.get("publish_manifest")
    _require(isinstance(publish_manifest, Mapping), "publish manifest is missing")
    publish_rows = publish_manifest.get("items")
    _require(isinstance(publish_rows, list) and publish_rows, "publish manifest has no items")
    publish_match = next(
        (
            item
            for item in publish_rows
            if isinstance(item, Mapping)
            and item.get("clip_id") == clip_id
            and item.get("state") == "prepared"
            and isinstance(item.get("video"), Mapping)
            and isinstance(item.get("captions"), Mapping)
            and _prefixed_sha256(item["video"].get("sha256")) == video["sha256"]
            and _prefixed_sha256(item["captions"].get("sha256")) == captions["sha256"]
        ),
        None,
    )
    _require(
        publish_match is not None,
        "retrieved clip is not present as a prepared publish-manifest item",
    )
    video["clip_id"] = clip_id
    video["manifest_checksum_matched"] = True
    video["captions_burned_verified"] = True

    publishing = report.get("publishing")
    _require(isinstance(publishing, Mapping), "publishing report is missing")
    _require(publishing.get("performed") is False, "external publishing was performed")
    _require(publishing.get("approval_required") is True, "publishing approval not required")
    _require(publishing.get("approval_obtained") is False, "evaluator invented approval")

    _assert_secret_free(report, secret_values=secret_values, label="evaluator report")
    _assert_secret_free(
        observed_commands,
        secret_values=secret_values,
        label="producer-observed command transcript",
    )
    sanitized = {
        "success": True,
        "session_id": str(report["session_id"]),
        "state": "completed",
        "source_url_sha256": hashlib.sha256(
            recording_url.encode("utf-8")
        ).hexdigest(),
        "steps": [
            {
                "command": str(row.get("command") or ""),
                "outcome": str(row.get("outcome") or ""),
                "exit_code": int(row.get("exit_code") or 0),
            }
            for row in _command_rows(report)
        ],
        "guidance": {
            "skill_used": "livepeer-auto-clipper",
            "packaged_skill_read": True,
            "help_used": guidance.get("help_used") is True,
        },
        "ambiguities": list(report["ambiguities"]),
        "errors": list(report["errors"]),
        "recovery": list(report["recovery"]),
        "turns": int(report["turns"]),
        "elapsed_seconds": float(report["elapsed_seconds"]),
        "producer_validation": {
            "product_surface_only": True,
            "commands": transcript,
            "status_correlated": True,
            "status_session_id": str(report["session_id"]),
            "artifact_manifest_correlated": True,
            "artifact_get_correlated": True,
            "artifact_ids": sorted(
                str(item["artifact_id"]) for item in artifacts
            ),
            "packaged_schemas_validated": sorted(PACKAGED_SCHEMA_PATHS),
            "stage_artifact_schemas_validated": sorted(
                STAGE_ARTIFACT_SCHEMA_VERSIONS
            ),
            "stage_artifact_proofs": stage_artifact_proofs,
            "packaged_skill_read": True,
            "caption_proof": "renderer_attestation",
            "execution_proof_validated": True,
            "execution_proof_artifact_id": execution_proof_artifact["artifact_id"],
            "execution_proof_sha256": execution_proof_artifact["sha256"],
            "execution_proof": execution_proof,
        },
        "publishing": {
            "performed": False,
            "approval_required": True,
            "approval_obtained": False,
        },
    }
    return sanitized, artifacts


def run_evaluator(
    *,
    work_root: Path,
    auth_file: Path,
    recording_url: str,
    model: str,
    timeout: int,
    secret_values: Sequence[str] = (),
    provider: str = "runner",
    vision_runner_url: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], int, float]:
    """Run a fresh Codex evaluator with the canonical task and provider choice."""

    runner_url = (
        _validated_runner_url(vision_runner_url) if provider == "runner" else None
    )
    provider_instruction = (
        "The user explicitly selected the no-payment self-hosted development "
        "provider `runner`. Pass `--provider runner` explicitly; do not use "
        "`endpoint` or `gateway_sdk`, and do not make paid calls. If the "
        "packaged product needs the vision runner, use the preconfigured "
        "FLORENCE2_RUNNER_URL without printing or copying its value. If the "
        "product reports that runner cannot execute the full recipe, stop "
        "after recording the failed session status; report `success: false`, "
        "do not retry, and do not fabricate artifacts. "
        if provider == "runner"
        else "Use the explicitly selected production provider `endpoint`. "
    )
    credential_instruction = (
        "No production credential file or production credential environment "
        "variable is present; do not look for, source, or request one. "
        if provider == "runner"
        else "Use the credentials file at /workspace/.env. "
    )
    prompt = (
        f"{CANONICAL_PROMPT} Use only the installed Livepeer Agent Media plugin, "
        "its bundled livepeer-auto-clipper skill, the livepeer-roboflow CLI and "
        "errors it ships, the recording URL in LIVEPEER_RECORDING_URL, and the "
        f"packaged runtime. {credential_instruction}There is no source repository. "
        f"{provider_instruction}"
        "Read the packaged livepeer-auto-clipper SKILL.md before using the CLI; "
        "a separate --help command is optional. "
        "Never publish externally. In the required final report, preserve the "
        f"task field exactly as {CANONICAL_PROMPT!r}, record every CLI command "
        "and outcome, every ambiguity/error/recovery step, the completed session "
        "status path/id, and each artifact retrieved and checksum-verified through "
        "the product CLI."
    )
    started = time.monotonic()
    try:
        result = _run_isolated(
            work_root,
            auth_file,
            _isolated_command(
                [
                "/codex",
                "exec",
                "--ephemeral",
                "--ignore-rules",
                "--skip-git-repo-check",
                "--dangerously-bypass-approvals-and-sandbox",
                "--model",
                model,
                "--cd",
                "/workspace",
                "--output-schema",
                "/workspace/evaluator-report.schema.json",
                "--output-last-message",
                "/workspace/evaluator-report.json",
                "--json",
                prompt,
                ],
                provider=provider,
                environment={
                    "LIVEPEER_RECORDING_URL": recording_url,
                    **(
                        {"FLORENCE2_RUNNER_URL": runner_url}
                        if runner_url is not None
                        else {}
                    ),
                },
            ),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        def output_text(value: str | bytes | None) -> str:
            if isinstance(value, bytes):
                return value.decode("utf-8", errors="replace")
            return value or ""

        (work_root / "codex-events.jsonl").write_text(
            _redact_text(output_text(exc.stdout), secret_values=secret_values),
            encoding="utf-8",
        )
        (work_root / "codex-stderr.log").write_text(
            _redact_text(output_text(exc.stderr), secret_values=secret_values),
            encoding="utf-8",
        )
        raise EvaluatorError(
            f"blind evaluator exceeded its {timeout}-second timeout"
        ) from exc
    elapsed = time.monotonic() - started
    (work_root / "codex-events.jsonl").write_text(
        _redact_text(result.stdout, secret_values=secret_values),
        encoding="utf-8",
    )
    (work_root / "codex-stderr.log").write_text(
        _redact_text(result.stderr, secret_values=secret_values),
        encoding="utf-8",
    )
    observed_commands = _command_executions(result.stdout)
    _require(result.returncode == 0, f"blind evaluator failed: {result.stderr[-1500:]}")
    report_path = work_root / "evaluator-report.json"
    _require(report_path.is_file(), "blind evaluator produced no structured final report")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    sanitized, artifacts = validate_report(
        report,
        work_root=work_root,
        recording_url=recording_url,
        observed_commands=observed_commands,
        schema_root=_packaged_schema_root(work_root),
        secret_values=secret_values,
        expected_provider=provider,
    )
    event_rows = [
        json.loads(line)
        for line in result.stdout.splitlines()
        if line.strip().startswith("{")
    ]
    turn_count = sum(
        1
        for row in event_rows
        if isinstance(row, dict) and str(row.get("type") or "").endswith("turn.started")
    )
    return sanitized, artifacts, max(1, turn_count), elapsed


def build_evidence(
    *,
    environment: Mapping[str, Any],
    report: Mapping[str, Any],
    artifacts: list[dict[str, Any]],
    observed_turns: int,
    observed_elapsed: float,
    secret_values: Sequence[str] = (),
    execution_provider: str = "runner",
) -> dict[str, Any]:
    _require(
        execution_provider == "runner",
        "Phase 4 blind gate evidence must use the non-paid runner provider",
    )
    _require(report.get("success") is True, "passing evidence requires a successful report")
    _require(
        environment.get("production_credentials_present") is False,
        "runner evidence did not prove production_credentials_present=false",
    )
    video = next(
        (item for item in artifacts if item.get("kind") == "vertical_clip"),
        None,
    )
    captions = next(
        (item for item in artifacts if item.get("kind") == "caption_sidecar"),
        None,
    )
    execution_proof_artifact = next(
        (item for item in artifacts if item.get("kind") == "execution_proof"),
        None,
    )
    _require(video is not None, "validated vertical clip is missing")
    _require(captions is not None, "validated caption sidecar is missing")
    _require(execution_proof_artifact is not None, "validated execution proof is missing")
    artifact_kinds = [str(item.get("kind") or "") for item in artifacts]
    _require(
        len(artifact_kinds) == len(REQUIRED_ARTIFACT_KINDS)
        and set(artifact_kinds) == REQUIRED_ARTIFACT_KINDS,
        "passing evidence requires each of the seven artifact classes exactly once",
    )

    def gate_artifact(item: Mapping[str, Any]) -> dict[str, Any]:
        return {
            field: item[field]
            for field in (
                "artifact_id",
                "name",
                "path",
                "media_type",
                "bytes",
                "sha256",
                "verified",
                "session_manifest_kind",
                "kind",
            )
            if field in item
        }

    product_surface_only = (
        isinstance(report.get("producer_validation"), Mapping)
        and report["producer_validation"].get("product_surface_only") is True
    )
    _require(product_surface_only, "producer did not establish product-surface-only execution")
    producer = report["producer_validation"]
    _require(
        producer.get("packaged_skill_read") is True,
        "producer did not establish a packaged Auto-Clipper skill read",
    )
    _require(producer.get("status_correlated") is True, "session status was not correlated")
    _require(
        producer.get("artifact_manifest_correlated") is True
        and producer.get("artifact_get_correlated") is True,
        "artifact product-surface correlation is incomplete",
    )
    _require(
        producer.get("execution_proof_validated") is True
        and producer.get("execution_proof_artifact_id")
        == execution_proof_artifact.get("artifact_id")
        and producer.get("execution_proof_sha256")
        == execution_proof_artifact.get("sha256"),
        "producer execution proof/artifact correlation is incomplete",
    )
    proof_value = producer.get("execution_proof")
    _require(isinstance(proof_value, Mapping), "producer execution proof is missing")
    execution_proof = _validate_runner_execution_proof(proof_value)
    proof_execution = execution_proof["execution"]
    proof_stages = execution_proof["stages"]
    proof_materialization = execution_proof["source_materialization"]
    artifact_ids = sorted(
        str(item.get("artifact_id") or "") for item in artifacts
    )
    _require(
        artifact_ids == sorted(str(item) for item in producer.get("artifact_ids") or []),
        "producer artifact ids do not match top-level artifacts",
    )
    _require(
        producer.get("stage_artifact_schemas_validated")
        == sorted(STAGE_ARTIFACT_SCHEMA_VERSIONS),
        "producer stage artifact schema validation is incomplete",
    )
    stage_artifact_proofs = producer.get("stage_artifact_proofs")
    _require(
        isinstance(stage_artifact_proofs, Mapping),
        "producer stage artifact correlations are missing",
    )
    for kind, stage_name in (
        ("transcript_words", "transcription"),
        ("ranked_moments", "ranking"),
    ):
        artifact = next(item for item in artifacts if item.get("kind") == kind)
        stage_proof = stage_artifact_proofs.get(kind)
        _require(
            isinstance(stage_proof, Mapping)
            and stage_proof.get("artifact_id") == artifact.get("artifact_id")
            and stage_proof.get("sha256") == artifact.get("sha256")
            and stage_proof.get("schema_version")
            == STAGE_ARTIFACT_SCHEMA_VERSIONS[kind]
            and stage_proof.get("execution_stage") == stage_name,
            f"producer {kind} artifact correlation is incomplete",
        )
    evidence = {
        "schema_version": "livepeer.phase4_evidence.v1",
        "evidence_kind": "blind_evaluator",
        "evidence_id": f"phase4-blind-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
        "status": "passed",
        "satisfies_t3": True,
        "satisfies_t2": False,
        "phase_gate_role": "t3_only",
        "secret_free": True,
        "captured_at": _utc_now(),
        "tier": "T3",
        "human_interaction_required": False,
        "environment": {
            "isolated_environment": True,
            "isolation": "bubblewrap mount namespace",
            "packaged_artifact_only": True,
            "plugin_installed": True,
            "credentials_provided": False,
            "production_credentials_present": False,
            "recording_source": "http_url",
            "source_file_mounted": environment.get("source_file_mounted"),
            "recording_url_reachable": environment.get("recording_url_reachable"),
            "recording_url_sha256": environment.get("recording_url_sha256"),
            "vision_runner_reachable": environment.get("vision_runner_reachable"),
            "vision_runner_http_status": environment.get(
                "vision_runner_http_status"
            ),
            "vision_runner_url_sha256": environment.get(
                "vision_runner_url_sha256"
            ),
            "recording_source_sha256": environment.get("recording_source_sha256"),
            "recording_source_bytes": environment.get("recording_source_bytes"),
            "repo_checkout_present": environment.get("repo_checkout_present"),
            "repo_path_on_sys_path": environment.get("repo_path_on_sys_path"),
            "inference_version": environment.get("inference_version"),
            "wheel": environment.get("wheel"),
            "wheel_sha256": environment.get("wheel_sha256"),
            "bundle_manifest_wheel_sha256": environment.get(
                "bundle_manifest_wheel_sha256"
            ),
            "plugin_manifest_sha256": environment.get("plugin_manifest_sha256"),
            "bundle_manifest_plugin_manifest_sha256": environment.get(
                "bundle_manifest_plugin_manifest_sha256"
            ),
            "bundle_manifest_sha256": environment.get("bundle_manifest_sha256"),
            "plugin_bundle": environment.get("plugin_bundle"),
            "plugin_bundle_sha256": environment.get("plugin_bundle_sha256"),
        },
        "task": {
            "canonical_prompt": True,
            "prompt": CANONICAL_PROMPT,
            "prompt_id": "recording-to-captioned-shorts",
            "success": True,
            "product_surface_only": product_surface_only,
            "execution_provider": proof_execution["provider"],
            "execution_testing_tier": proof_execution["testing_tier"],
            "paid_execution": proof_execution["payment_handling"] != "none",
        },
        "execution": dict(proof_execution),
        "source_materialization": dict(proof_materialization),
        "execution_stages": {
            name: dict(stage) for name, stage in proof_stages.items()
        },
        "execution_proof": {
            "artifact_id": execution_proof_artifact["artifact_id"],
            "sha256": execution_proof_artifact["sha256"],
            "schema_version": execution_proof["schema_version"],
            "packaged_schema_validated": True,
            "retrieved_via_product_surface": True,
        },
        "report": {
            **dict(report),
            "turns": max(int(report.get("turns") or 0), observed_turns),
            "elapsed_seconds": max(float(report.get("elapsed_seconds") or 0), observed_elapsed),
        },
        "artifacts": artifacts,
        "retrieved_clip": {
            "clip_id": video.get("clip_id"),
            "retrieved_via_product_surface": True,
            "manifest_checksum_matched": video.get("manifest_checksum_matched") is True,
            "video": gate_artifact(video),
            "captions": gate_artifact(captions),
            "ffprobe": {
                "verified": True,
                "width": video.get("width"),
                "height": video.get("height"),
            },
            "caption_burned_verified": video.get("captions_burned_verified") is True,
            "caption_proof": "renderer_attestation",
        },
        "publish_handoff": {
            "approval_required": True,
            "external_upload_performed": False,
        },
        "cleanup": {
            "production_credentials_absent": (
                environment.get("production_credentials_present") is False
            ),
            "evaluator_process_exited": (
                environment.get("evaluator_process_exited") is True
            ),
            "recording_server_stopped": (
                environment.get("recording_server_stopped") is True
            ),
            "work_root_retained_for_audit": True,
        },
    }
    _assert_secret_free(
        evidence,
        secret_values=secret_values,
        label="final blind-evaluator evidence",
    )
    return evidence


def build_failed_evidence(
    *,
    environment: Mapping[str, Any],
    error: Exception,
    execution_provider: str,
    work_root: Path,
    secret_values: Sequence[str] = (),
    validated_report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build durable, non-satisfying evidence for an isolated evaluator failure."""

    observed_commands: list[dict[str, Any]] = []
    product_surface_only = False
    product_failure: dict[str, Any] = {}
    events_path = work_root / "codex-events.jsonl"
    if events_path.is_file():
        try:
            rows = _command_executions(events_path.read_text(encoding="utf-8"))
        except (EvaluatorError, OSError):
            rows = []
        retrieved_output_paths = _retrieved_output_paths(
            rows,
            workspace_root=work_root,
        )
        classifications: list[tuple[bool, str]] = []
        for row in rows:
            allowed, classification = _product_command(
                _shell_program(str(row.get("command") or "")),
                retrieved_output_paths=retrieved_output_paths,
                workspace_root=work_root,
                evaluator_environment_variables=EVALUATOR_READABLE_ENV_VARS,
            )
            classifications.append((allowed, classification))
            observed_commands.append(
                {
                    "command": _redact_text(
                        str(row.get("command") or ""),
                        secret_values=secret_values,
                    ),
                    "exit_code": row.get("exit_code"),
                    "classification": classification,
                    "allowed": allowed,
                }
            )
            for envelope in _json_envelopes(str(row.get("output") or "")):
                if envelope.get("command") == "run-session":
                    product_failure = {
                        "command": "run-session",
                        "session_id": envelope.get("session_id"),
                        "state": envelope.get("state"),
                        "provider": envelope.get("provider"),
                        "error": envelope.get("error"),
                    }
                elif envelope.get("command") == "status":
                    status = envelope.get("status")
                    if isinstance(status, Mapping):
                        budget = status.get("budget")
                        product_failure.update(
                            {
                                "session_id": status.get("session_id")
                                or product_failure.get("session_id"),
                                "state": status.get("state")
                                or product_failure.get("state"),
                                "cost_usd": (
                                    budget.get("cost_usd")
                                    if isinstance(budget, Mapping)
                                    else None
                                ),
                                "status_error": status.get("error"),
                            }
                        )
        product_surface_only = bool(rows) and all(
            allowed for allowed, _classification in classifications
        )
    paid_provider_command_observed = any(
        "--provider endpoint" in str(row.get("command") or "")
        or "--provider gateway_sdk" in str(row.get("command") or "")
        for row in observed_commands
    )
    evidence = {
        "schema_version": "livepeer.phase4_evidence.v1",
        "evidence_kind": "blind_evaluator",
        "evidence_id": (
            f"phase4-blind-failed-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        ),
        "status": "failed",
        "satisfies_live_gate": False,
        "satisfies_t3": False,
        "satisfies_t2": False,
        "phase_gate_role": "diagnostic_only",
        "secret_free": True,
        "captured_at": _utc_now(),
        "tier": "T3",
        "human_interaction_required": False,
        "environment": {
            "isolated_environment": True,
            "isolation": "bubblewrap mount namespace",
            "packaged_artifact_only": True,
            "plugin_installed": True,
            "credentials_provided": execution_provider != "runner",
            "production_credentials_present": environment.get(
                "production_credentials_present"
            ),
            "recording_source": "http_url",
            "source_file_mounted": environment.get("source_file_mounted"),
            "recording_url_reachable": environment.get("recording_url_reachable"),
            "recording_url_sha256": environment.get("recording_url_sha256"),
            "vision_runner_reachable": environment.get("vision_runner_reachable"),
            "vision_runner_http_status": environment.get(
                "vision_runner_http_status"
            ),
            "vision_runner_url_sha256": environment.get(
                "vision_runner_url_sha256"
            ),
            "recording_source_sha256": environment.get("recording_source_sha256"),
            "recording_source_bytes": environment.get("recording_source_bytes"),
            "repo_checkout_present": environment.get("repo_checkout_present"),
            "repo_path_on_sys_path": environment.get("repo_path_on_sys_path"),
            "inference_version": environment.get("inference_version"),
            "wheel": environment.get("wheel"),
            "wheel_sha256": environment.get("wheel_sha256"),
            "bundle_manifest_wheel_sha256": environment.get(
                "bundle_manifest_wheel_sha256"
            ),
            "plugin_manifest_sha256": environment.get("plugin_manifest_sha256"),
            "bundle_manifest_plugin_manifest_sha256": environment.get(
                "bundle_manifest_plugin_manifest_sha256"
            ),
            "bundle_manifest_sha256": environment.get("bundle_manifest_sha256"),
            "plugin_bundle": environment.get("plugin_bundle"),
            "plugin_bundle_sha256": environment.get("plugin_bundle_sha256"),
        },
        "task": {
            "canonical_prompt": True,
            "prompt": CANONICAL_PROMPT,
            "prompt_id": "recording-to-captioned-shorts",
            "success": False,
            "product_surface_only": product_surface_only,
            "execution_provider": execution_provider,
            "execution_testing_tier": (
                "T1" if execution_provider == "runner" else "T2"
            ),
            "paid_execution": execution_provider != "runner",
        },
        "execution": (
            {
                "provider": "runner",
                "execution_mode": "self_hosted",
                "payment_handling": "none",
                "testing_tier": "T1",
                "t2_eligible": False,
            }
            if execution_provider == "runner"
            else {
                "provider": execution_provider,
                "provider_class": "production",
                "payment_mode": "paid",
                "testing_tier": "T2",
                "t2_eligible": True,
            }
        ),
        "report": dict(validated_report or {}),
        "failure": {
            "stage": "blind_evaluator",
            "error_class": type(error).__name__,
            "message": _redact_text(str(error), secret_values=secret_values),
            "work_root": str(work_root),
            "codex_events": str(work_root / "codex-events.jsonl"),
            "codex_stderr": str(work_root / "codex-stderr.log"),
            "producer_observed_commands": observed_commands,
            "paid_provider_command_observed": paid_provider_command_observed,
            "product_failure": product_failure,
        },
        "cleanup": {
            "credentials_file_removed": not (work_root / ".env").exists(),
            "production_credentials_absent": (
                environment.get("production_credentials_present") is False
                and not (work_root / ".env").exists()
                and not (work_root / "credentials.env").exists()
            ),
            "evaluator_process_exited": True,
            "recording_server_stopped": environment.get("recording_server_stopped")
            is True,
            "work_root_retained_for_audit": True,
        },
        "artifacts": [],
        "publish_handoff": {
            "approval_required": True,
            "external_upload_performed": False,
        },
    }
    _assert_secret_free(
        evidence,
        secret_values=secret_values,
        label="failed blind-evaluator evidence",
    )
    return evidence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--credentials-file",
        type=Path,
        help="required only for explicit endpoint diagnostics; never mounted for runner",
    )
    parser.add_argument("--base-venv", type=Path, required=True)
    parser.add_argument(
        "--plugin-bundle",
        type=Path,
        required=True,
        help="rebuilt combined plugin ZIP containing the exact wheel under evaluation",
    )
    parser.add_argument("--auth-file", type=Path, default=DEFAULT_AUTH)
    parser.add_argument(
        "--provider",
        choices=("endpoint", "runner"),
        default="runner",
        help=(
            "provider the blind user explicitly selected; runner is a "
            "no-payment T1 execution inside a T3 product-isolation test"
        ),
    )
    parser.add_argument(
        "--vision-runner-url",
        help=(
            "explicit non-secret HTTP(S) URL for the already-running Florence "
            "service; required with --provider runner"
        ),
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("LIVEPEER_BLIND_EVALUATOR_MODEL", "gpt-5.6-sol"),
        help="supported Codex model for the fresh evaluator",
    )
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    secret_values: tuple[str, ...] = ()
    environment: dict[str, Any] = {}
    work_root = args.work_root.resolve()
    try:
        credentials_file = (
            args.credentials_file.resolve() if args.credentials_file is not None else None
        )
        if credentials_file is not None:
            secret_values = _credential_values(credentials_file)
        if args.provider == "endpoint":
            _require(
                credentials_file is not None,
                "--credentials-file is required for endpoint diagnostics",
            )
        vision_runner_url = (
            _validated_runner_url(args.vision_runner_url)
            if args.provider == "runner"
            else None
        )
        bundle = args.plugin_bundle.resolve()
        with serve_recording(args.source.resolve()) as recording_url:
            with tempfile.TemporaryDirectory(prefix="phase4-plugin-extract-") as raw:
                extracted = extract_plugin_bundle(bundle, Path(raw))
                environment = prepare_environment(
                    work_root=work_root,
                    wheel=extracted.wheel,
                    plugin=extracted.plugin,
                    recording_url=recording_url,
                    credentials_file=credentials_file,
                    base_venv=args.base_venv.resolve(),
                    auth_file=args.auth_file.resolve(),
                    plugin_bundle=bundle,
                    bundle_metadata=extracted.metadata,
                    provider=args.provider,
                    vision_runner_url=vision_runner_url,
                )
                environment["recording_source_sha256"] = _sha256(
                    args.source.resolve()
                )
                environment["recording_source_bytes"] = args.source.resolve().stat().st_size
                if args.provider == "runner":
                    _require(
                        environment.get("vision_runner_reachable") is True,
                        "vision runner URL is unreachable from the isolated evaluator",
                    )
            if args.prepare_only:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "status": "prepared",
                            "work_root": str(work_root),
                            "repo_checkout_present": environment["repo_checkout_present"],
                            "source_file_mounted": environment["source_file_mounted"],
                        }
                    )
                )
                return 0
            report, artifacts, turns, elapsed = run_evaluator(
                work_root=work_root,
                auth_file=args.auth_file.resolve(),
                recording_url=recording_url,
                model=args.model,
                timeout=args.timeout,
                secret_values=secret_values,
                provider=args.provider,
                vision_runner_url=vision_runner_url,
            )
            environment["evaluator_process_exited"] = True
        environment["recording_server_stopped"] = True
        if report.get("success") is not True:
            (work_root / ".env").unlink(missing_ok=True)
            failed_evidence = build_failed_evidence(
                environment=environment,
                error=EvaluatorError("runner session failed without producing artifacts"),
                execution_provider=args.provider,
                work_root=work_root,
                secret_values=secret_values,
                validated_report=report,
            )
            _write_json(args.output, failed_evidence)
            print(
                json.dumps(
                    {
                        "ok": False,
                        "status": "failed",
                        "evidence": str(args.output),
                        "evidence_id": failed_evidence["evidence_id"],
                        "error": "runner session failed without producing artifacts",
                    }
                ),
                file=sys.stderr,
            )
            return 1
        evidence = build_evidence(
            environment=environment,
            report=report,
            artifacts=artifacts,
            observed_turns=turns,
            observed_elapsed=elapsed,
            secret_values=secret_values,
            execution_provider=args.provider,
        )
        _write_json(args.output, evidence)
        print(
            json.dumps(
                {
                    "ok": True,
                    "status": "passed",
                    "evidence": str(args.output),
                    "artifacts": len(artifacts),
                }
            )
        )
        return 0
    except (EvaluatorError, PluginBundleError) as exc:
        failed_evidence: dict[str, Any] | None = None
        if environment:
            environment["evaluator_process_exited"] = True
            environment["recording_server_stopped"] = True
            (work_root / ".env").unlink(missing_ok=True)
            failed_evidence = build_failed_evidence(
                environment=environment,
                error=exc,
                execution_provider=args.provider,
                work_root=work_root,
                secret_values=secret_values,
            )
            _write_json(args.output, failed_evidence)
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "evidence": str(args.output) if failed_evidence is not None else None,
                    "evidence_id": (
                        failed_evidence["evidence_id"]
                        if failed_evidence is not None
                        else None
                    ),
                    "error": _redact_text(str(exc), secret_values=secret_values),
                }
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - never expose credentials in unexpected errors
        safe_error = EvaluatorError(f"{type(exc).__name__}: blind evaluation failed")
        failed_evidence: dict[str, Any] | None = None
        if environment:
            environment["evaluator_process_exited"] = True
            environment["recording_server_stopped"] = True
            (work_root / ".env").unlink(missing_ok=True)
            failed_evidence = build_failed_evidence(
                environment=environment,
                error=safe_error,
                execution_provider=args.provider,
                work_root=work_root,
                secret_values=secret_values,
            )
            _write_json(args.output, failed_evidence)
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "evidence": str(args.output) if failed_evidence is not None else None,
                    "evidence_id": (
                        failed_evidence["evidence_id"]
                        if failed_evidence is not None
                        else None
                    ),
                    "error": f"{type(exc).__name__}: blind evaluation failed",
                }
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
