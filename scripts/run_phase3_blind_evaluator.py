#!/usr/bin/env python3
"""Run the Phase 3 blind evaluator in a filesystem-isolated environment.

The evaluator sees one validated plugin bundle and one media fixture. Provider
credentials are optional and are deliberately absent for the non-paid runner
proof. The bundle supplies both the Codex plugin and the exact kit wheel. The
repository checkout is not mounted into the bubblewrap namespace. This script
is the only supported producer for
``gates/phase-3/evidence/blind-evaluator.json``.

The base virtualenv is treated as a dependency cache only.  It is hardlink-cloned
into the isolated workspace and the exact wheel under evaluation is force-installed
there before the agent starts.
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
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = REPO_ROOT.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.build_phase3_plugin import PluginBundleError, extract_plugin_bundle

DEFAULT_PLUGIN = REPO_ROOT / "plugins" / "livepeer-agent-media"
DEFAULT_OUTPUT = REPO_ROOT / "gates" / "phase-3" / "evidence" / "blind-evaluator.json"
DEFAULT_AUTH = Path.home() / ".codex" / "auth.json"
CODEX_BINARY = Path(shutil.which("codex") or "").resolve()
BWRAP_BINARY = Path(shutil.which("bwrap") or "").resolve()
SECRET_PATTERNS = (
    re.compile(r"pymth_live_[A-Za-z0-9_-]+"),
    re.compile(r"(?i)\bAuthorization\b\s*[:=]\s*[\"']?Bearer\s+\S+"),
    re.compile(r"(?i)\b(?:api[_-]?key|signer_headers)\b\s*[:=]\s*[\"'][^\"']+"),
)
ALLOWED_CLI_VERBS = {
    "version",
    "list",
    "capabilities",
    "search",
    "build",
    "validate",
    "resolve-source",
    "doctor",
    "run",
    "run-session",
    "status",
    "events",
    "artifacts",
    "transcribe",
    "analyze",
}
INSTALLED_PLUGIN_PREFIX = "/workspace/home/.codex/plugins/"
PROTECTED_WORKSPACE_ROOTS = (
    PurePosixPath("/workspace/.agents"),
    PurePosixPath("/workspace/home"),
    PurePosixPath("/workspace/plugins"),
    PurePosixPath("/workspace/venv"),
)
PROTECTED_WORKSPACE_FILES = frozenset(
    PurePosixPath(f"/workspace/{name}")
    for name in (
        "codex-events.jsonl",
        "codex-stderr.log",
        "credentials.env",
        "evaluator-report.json",
        "evaluator-report.schema.json",
    )
)
CHECKOUT_PATH_MARKERS = (
    "/work/repos/livepeer",
    "references/roboflow-inference",
    "roboflow-inference/",
)
RUNNER_ARTIFACTS = {
    "transcript-events.jsonl": "transcript",
    "transcript.txt": "transcript_text",
    "transcript-result.json": "transcript_result",
}
SYNTHETIC_ASR_MARKER = re.compile(
    r"(?:fake|mock|placeholder|synthetic)",
    re.IGNORECASE,
)


class EvaluatorError(RuntimeError):
    """The evaluator environment or report did not satisfy the T3 contract."""


def _require(condition: Any, message: str) -> None:
    if not condition:
        raise EvaluatorError(message)


def _validated_audio_runner_url(value: str | None) -> str:
    """Validate a non-secret URL for the already-running Decision 012 service."""

    _require(bool(value and value.strip()), "--audio-runner-url is required for runner")
    candidate = str(value).strip().rstrip("/")
    parsed = urlparse(candidate)
    try:
        parsed.port
    except ValueError as exc:
        raise EvaluatorError("--audio-runner-url has an invalid port") from exc
    _require(
        parsed.scheme in {"http", "https"} and bool(parsed.hostname),
        "--audio-runner-url must be a valid HTTP(S) URL",
    )
    _require(
        parsed.username is None and parsed.password is None,
        "--audio-runner-url must not contain credentials",
    )
    _require(not parsed.query and not parsed.fragment, "--audio-runner-url must be a base URL")
    return candidate


def _validated_vision_runner_url(value: str | None) -> str:
    """Validate a non-secret URL for the already-running image service."""

    _require(bool(value and value.strip()), "--vision-runner-url is required for runner")
    candidate = str(value).strip().rstrip("/")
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
    _require(not parsed.query and not parsed.fragment, "--vision-runner-url must be a base URL")
    return candidate


def _credential_values(path: Path) -> tuple[str, ...]:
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
        r"(?:/workspace/credentials\.env|credentials\.env|"
        r"[\"']?\$(?:\{LIVEPEER_CREDENTIALS_FILE\}|LIVEPEER_CREDENTIALS_FILE)[\"']?)"
        r"[ \t]*(?:(?:;|&&)[ \t]*|\r?\n[ \t]*)"
        r"set[ \t]+\+a[ \t]*(?:(?:;|&&)[ \t]*|\r?\n[ \t]*)",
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
    """Allow read-only Markdown inspection only within the installed plugin."""

    paths = _read_only_sed_files(program)
    if paths is None:
        try:
            argv = shlex.split(program)
        except ValueError:
            return False
        if not argv or Path(argv[0]).name != "cat":
            return False
        paths = tuple(argv[1:])
        if not paths or any(value.startswith("-") for value in paths):
            return False
    return all(
        value.startswith(INSTALLED_PLUGIN_PREFIX)
        and "/livepeer-agent-media/" in value
        and value.endswith(".md")
        and "//" not in value
        and not any(part in {".", ".."} for part in value.split("/"))
        for value in paths
    )


def _product_document_loop(program: str) -> bool:
    """Allow a bounded shell loop over named Markdown references in the plugin."""

    patterns = (
        (
            r"for f in (?P<files>(?:references/[A-Za-z0-9_.-]+\.md\s*)+); "
            r"do sed -n '[0-9]+(?:,[0-9]+)?p' "
            r'"(?P<root>/workspace/home/\.codex/plugins/[^"]*'
            r'/livepeer-agent-media/[^"]*)/\$f"; done'
        ),
        (
            r"for f in (?P<files>(?:[A-Za-z0-9_.-]+\.md\s*)+); "
            r"do sed -n '[0-9]+(?:,[0-9]+)?p' "
            r'"(?P<root>/workspace/home/\.codex/plugins/[^"]*'
            r'/livepeer-agent-media/[^"]*/references)/\$f"; done'
        ),
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, program)
        if match is None:
            continue
        root = match.group("root")
        return (
            root.startswith(INSTALLED_PLUGIN_PREFIX)
            and "/livepeer-agent-media/" in root
            and "//" not in root
            and not any(part in {".", ".."} for part in root.split("/"))
        )
    return False


def _installed_launcher_path(value: str) -> bool:
    return (
        value.startswith(INSTALLED_PLUGIN_PREFIX)
        and "/livepeer-agent-media/" in value
        and value.endswith("/scripts/livepeer-cli")
        and "//" not in value
        and not any(part in {".", ".."} for part in value.split("/"))
    )


def _product_launcher_inspection_component(program: str) -> bool:
    """Allow only no-effect discovery/printing of the packaged launcher."""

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
    return (
        len(argv) == 3
        and argv[0] == "printf"
        and argv[1] == "%s\\n"
        and _installed_launcher_path(argv[2])
    )


def _shell_components(program: str) -> list[str] | None:
    """Split sequencing outside quotes while rejecting shell escape syntax."""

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
    """Normalize an unprotected workspace file path without following symlinks."""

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
    if path.name == ".env" or path.name.endswith("credentials.env"):
        return None
    if path in PROTECTED_WORKSPACE_FILES:
        return None
    if any(path == root or root in path.parents for root in PROTECTED_WORKSPACE_ROOTS):
        return None
    if workspace_root is not None:
        root = workspace_root.resolve()
        candidate = root
        for part in path.relative_to("/workspace").parts:
            candidate /= part
            if candidate.is_symlink():
                return None
        try:
            candidate.resolve(strict=False).relative_to(root)
        except ValueError:
            return None
    return path


def _command_primitives(command: str) -> list[str] | None:
    try:
        program = _strip_credential_prefix(_shell_program(command))
    except EvaluatorError:
        return None
    if _product_document_loop(program):
        return [program]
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
    executable_kind = _product_executable_kind(argv[0])
    if executable_kind == "python":
        if len(argv) < 6 or argv[1:3] != ["-m", "livepeer_roboflow"]:
            return None
        args = argv[3:]
    elif executable_kind == "cli":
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


def _retrieved_output_inspection(
    program: str,
    *,
    retrieved_output_paths: frozenset[PurePosixPath],
    workspace_root: Path | None,
) -> bool:
    """Allow read-only inspection only of exact successful artifacts-get outputs."""

    sed_files = _read_only_sed_files(program)
    if sed_files is not None:
        normalized = [
            _normalized_workspace_path(value, workspace_root=workspace_root)
            for value in sed_files
        ]
        return all(
            value is not None and value in retrieved_output_paths
            for value in normalized
        )
    try:
        argv = shlex.split(program)
    except ValueError:
        return False
    if not argv:
        return False
    executable = Path(argv[0]).name
    if executable == "sha256sum":
        files = argv[1:]
        if files and files[0] == "--":
            files = files[1:]
        if not files or any(value.startswith("-") for value in files):
            return False
    elif executable == "stat":
        files = argv[1:]
        if files and files[0] == "--":
            files = files[1:]
        if not files or any(value.startswith("-") for value in files):
            return False
    elif executable == "jq":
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
            if argv[index] == "--":
                index += 1
                break
            if argv[index] not in safe_options:
                return False
            index += 1
        if index >= len(argv) or not _read_only_jq_filter(argv[index]):
            return False
        files = argv[index + 1 :]
        if not files:
            return False
    else:
        return False
    normalized = [
        _normalized_workspace_path(value, workspace_root=workspace_root)
        for value in files
    ]
    return all(
        value is not None and value in retrieved_output_paths
        for value in normalized
    )


def _product_cli_argv_is_safe(argv: Sequence[str]) -> bool:
    """Reject checkout, evaluator-internal, external, or variable-backed operands."""

    for value in argv[1:]:
        if "$" in value or any(marker in value for marker in CHECKOUT_PATH_MARKERS):
            return False
        if value.startswith("/"):
            if _normalized_workspace_path(value) is None:
                return False
        path_name = PurePosixPath(value).name
        if path_name == ".env" or path_name.endswith("credentials.env"):
            return False
        if value == ".." or value.startswith("../") or "/../" in value:
            return False
    return True


def _product_executable_kind(value: str) -> str | None:
    """Recognize only PATH commands and the two isolated installed entrypoints."""

    executable = Path(value).name
    if "/" not in value:
        if executable == "python" or executable.startswith("python3"):
            return "python"
        if executable in {"livepeer-roboflow", "livepeer-cli"}:
            return "cli"
        return None
    if _installed_launcher_path(value):
        return "cli"
    if value == "/workspace/venv/bin/livepeer-roboflow":
        return "cli"
    if value.startswith("/workspace/venv/bin/") and (
        executable == "python" or executable.startswith("python3")
    ):
        return "python"
    return None


def _product_command(
    program: str,
    *,
    retrieved_output_paths: frozenset[PurePosixPath] = frozenset(),
    workspace_root: Path | None = None,
) -> tuple[bool, str]:
    program = _strip_credential_prefix(program)
    if _product_document_loop(program):
        return True, "product_document_inspection"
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
            )
            if not allowed:
                return False, f"composed command is not allowed: {classification}"
            classifications.append(classification)
        if all(value == "product_document_inspection" for value in classifications):
            return True, "product_document_inspection"
        return True, "product_command_batch"
    program = components[0]
    if _product_document_command(program):
        return True, "product_document_inspection"
    if _product_launcher_inspection_component(program):
        return True, "product_launcher_inspection"
    if _retrieved_output_inspection(
        program,
        retrieved_output_paths=retrieved_output_paths,
        workspace_root=workspace_root,
    ):
        return True, "product_output_inspection"
    try:
        argv = shlex.split(program)
    except ValueError:
        return False, "command could not be parsed"
    if not argv:
        return False, "empty command"
    if argv == ["pwd"]:
        return True, "safe_inspection"
    executable = Path(argv[0]).name
    executable_kind = _product_executable_kind(argv[0])
    if executable_kind == "python":
        if len(argv) < 4 or argv[1:3] != ["-m", "livepeer_roboflow"]:
            return False, "direct Python execution is not a product CLI surface"
        verb = argv[3]
    elif executable_kind == "cli":
        if len(argv) < 2:
            return False, "product CLI verb is missing"
        verb = argv[1]
    else:
        return False, f"executable is not allowlisted: {executable}"
    if verb not in ALLOWED_CLI_VERBS and "--help" not in argv:
        return False, f"product CLI verb is not allowlisted: {verb}"
    if not _product_cli_argv_is_safe(argv):
        return False, "product CLI references a disallowed path or variable"
    return True, "product_cli"


def _json_envelopes(output: str) -> list[dict[str, Any]]:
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


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def _safe_copytree(source: Path, destination: Path) -> None:
    shutil.copytree(
        source,
        destination,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
    )


def _hardlink_clone_venv(source: Path, destination: Path) -> None:
    """Clone a large dependency environment without duplicating model-package bytes."""

    def _link_or_copy(src: str, dst: str) -> str:
        try:
            os.link(src, dst)
            return dst
        except OSError:
            return shutil.copy2(src, dst)

    shutil.copytree(source, destination, symlinks=True, copy_function=_link_or_copy)
    # Collapse host-local interpreter symlink chains (for example
    # ``python3.12 -> ~/.local/bin/python3.12 -> uv runtime``).  The isolated
    # namespace mounts the immutable runtime itself, not arbitrary home paths.
    for python in (destination / "bin").glob("python*"):
        if not python.is_symlink():
            continue
        resolved = python.resolve()
        if not _inside(resolved, destination):
            python.unlink()
            python.symlink_to(resolved)


def _marketplace_document() -> dict[str, Any]:
    return {
        "name": "phase3-blind",
        "interface": {"displayName": "Phase 3 Blind Evaluator"},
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
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "type": "object",
        "additionalProperties": False,
        "required": [
            "task",
            "success",
            "steps",
            "ambiguities",
            "errors",
            "recovery",
            "turns",
            "elapsed_seconds",
            "session_id",
            "status_path",
            "artifacts",
        ],
        "properties": {
            "task": {"type": "string"},
            "success": {"type": "boolean"},
            "steps": {
                "type": "array",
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
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["artifact_id", "kind", "name", "path", "sha256"],
                    "properties": {
                        "artifact_id": {"type": "string", "minLength": 1},
                        "kind": {"type": "string", "minLength": 1},
                        "name": {"type": "string", "minLength": 1},
                        "path": {"type": "string", "minLength": 1},
                        "sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"},
                    },
                },
            },
        },
    }


def _python_runtime_mount(work_root: Path) -> tuple[Path, list[Path]]:
    """Resolve the immutable base interpreter required by the cloned venv.

    A version-managed venv may symlink ``bin/python`` into the user's home.
    The isolated evaluator must not see that home, so bubblewrap mounts only
    ``sys.base_prefix`` and creates otherwise-empty parent directories.
    """

    python = work_root / "venv" / "bin" / "python"
    _require(python.is_file(), "cloned evaluator virtualenv has no Python")
    completed = subprocess.run(
        [str(python), "-c", "import sys; print(sys.base_prefix)"],
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    _require(completed.returncode == 0, "could not resolve evaluator Python runtime")
    runtime = Path(completed.stdout.strip()).resolve()
    _require(runtime.is_dir(), f"evaluator Python runtime is unavailable: {runtime}")
    _require(
        not _inside(runtime, WORKSPACE_ROOT),
        "evaluator Python runtime unexpectedly resolves inside the source workspace",
    )
    return runtime, list(reversed(runtime.parents[:-1]))


def _bwrap_base(
    work_root: Path,
    auth_file: Path,
    *,
    audio_runner_url: str | None = None,
    vision_runner_url: str | None = None,
) -> list[str]:
    _require(BWRAP_BINARY.is_file(), "bubblewrap is required for environmental isolation")
    _require(CODEX_BINARY.is_file(), "Codex CLI is required for blind evaluation")
    _require(auth_file.is_file(), "Codex auth file is unavailable")
    argv = [
        str(BWRAP_BINARY),
        "--die-with-parent",
        "--new-session",
        "--unshare-all",
        "--share-net",
        "--clearenv",
        "--ro-bind",
        "/usr",
        "/usr",
        "--ro-bind",
        "/bin",
        "/bin",
        "--ro-bind",
        "/lib",
        "/lib",
    ]
    if Path("/lib64").exists():
        argv.extend(("--ro-bind", "/lib64", "/lib64"))
    runtime, runtime_parents = _python_runtime_mount(work_root)
    if not any(_inside(runtime, root) for root in (Path("/usr"), Path("/bin"), Path("/lib"))):
        for parent in runtime_parents:
            argv.extend(("--dir", str(parent)))
        argv.extend(("--ro-bind", str(runtime), str(runtime)))
    # On systemd-resolved hosts /etc/resolv.conf is a symlink into /run.
    # Mount only that resolver runtime; otherwise the namespace has network
    # access but every hostname lookup fails.
    resolver_runtime = Path("/run/systemd/resolve")
    if resolver_runtime.is_dir() and _inside(Path("/etc/resolv.conf").resolve(), resolver_runtime):
        argv.extend(
            (
                "--dir",
                "/run",
                "--dir",
                "/run/systemd",
                "--ro-bind",
                str(resolver_runtime),
                str(resolver_runtime),
            )
        )
    argv.extend(
        (
            "--ro-bind",
            "/etc",
            "/etc",
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--bind",
            str(work_root),
            "/workspace",
            "--ro-bind",
            str(CODEX_BINARY),
            "/codex",
            "--ro-bind",
            str(auth_file),
            "/workspace/home/.codex/auth.json",
            "--setenv",
            "HOME",
            "/workspace/home",
            "--setenv",
            "CODEX_HOME",
            "/workspace/home/.codex",
            "--setenv",
            "PATH",
            "/workspace/venv/bin:/usr/local/bin:/usr/bin:/bin",
            "--setenv",
            "PYTHONNOUSERSITE",
            "1",
            "--setenv",
            "LANG",
            "C.UTF-8",
            "--setenv",
            "LC_ALL",
            "C.UTF-8",
            "--chdir",
            "/workspace",
        )
    )
    if (work_root / "credentials.env").is_file():
        argv.extend(
            (
                "--setenv",
                "LIVEPEER_CREDENTIALS_FILE",
                "/workspace/credentials.env",
            )
        )
    if audio_runner_url is not None:
        argv.extend(
            (
                "--setenv",
                "AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL",
                audio_runner_url,
            )
        )
    if vision_runner_url is not None:
        argv.extend(
            (
                "--setenv",
                "FLORENCE2_RUNNER_URL",
                vision_runner_url,
            )
        )
    return argv


def _run_isolated(
    work_root: Path,
    auth_file: Path,
    command: Sequence[str],
    *,
    timeout: int,
    stdin: str | None = None,
    audio_runner_url: str | None = None,
    vision_runner_url: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            *_bwrap_base(
                work_root,
                auth_file,
                audio_runner_url=audio_runner_url,
                vision_runner_url=vision_runner_url,
            ),
            *command,
        ],
        text=True,
        input=stdin,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _assert_no_checkout_pointers(venv: Path) -> None:
    findings: list[str] = []
    for pattern in ("*.pth", "direct_url.json"):
        for path in venv.rglob(pattern):
            text = path.read_text(encoding="utf-8", errors="replace")
            if str(WORKSPACE_ROOT) in text or str(REPO_ROOT) in text:
                findings.append(str(path.relative_to(venv)))
    _require(not findings, f"installed environment retains checkout pointers: {findings}")


def prepare_environment(
    *,
    work_root: Path,
    wheel: Path,
    plugin: Path,
    source: Path,
    credentials_file: Path | None,
    base_venv: Path,
    auth_file: Path,
    plugin_bundle: Path | None = None,
    audio_runner_url: str | None = None,
    vision_runner_url: str | None = None,
) -> dict[str, Any]:
    """Create the only filesystem tree mounted into the evaluator namespace."""

    work_root = work_root.resolve()
    _require(not _inside(work_root, REPO_ROOT), "blind work root must be outside the repository")
    if work_root.exists():
        _require(not any(work_root.iterdir()), "blind work root must be empty")
    work_root.mkdir(parents=True, exist_ok=True)
    for path, label in (
        (wheel, "wheel"),
        (plugin, "plugin"),
        (source, "media source"),
        (base_venv, "base virtualenv"),
    ):
        _require(path.exists(), f"{label} does not exist: {path}")
    if credentials_file is not None:
        _require(credentials_file.is_file(), f"credentials file does not exist: {credentials_file}")
    _require((plugin / ".codex-plugin" / "plugin.json").is_file(), "plugin manifest is missing")
    _require((base_venv / "bin" / "python").is_file(), "base virtualenv has no Python")

    (work_root / "plugins").mkdir()
    _safe_copytree(plugin, work_root / "plugins" / "livepeer-agent-media")
    shutil.copy2(wheel, work_root / wheel.name)
    shutil.copy2(source, work_root / "input.mp4")
    if credentials_file is not None:
        shutil.copy2(credentials_file, work_root / "credentials.env")
        os.chmod(work_root / "credentials.env", 0o600)
    (work_root / ".agents" / "plugins").mkdir(parents=True)
    _write_json(work_root / ".agents" / "plugins" / "marketplace.json", _marketplace_document())
    (work_root / "home" / ".codex").mkdir(parents=True)
    (work_root / "home" / ".codex" / "auth.json").touch(mode=0o600)
    _write_json(work_root / "evaluator-report.schema.json", _report_schema())
    _hardlink_clone_venv(base_venv, work_root / "venv")
    _assert_no_checkout_pointers(work_root / "venv")

    install = _run_isolated(
        work_root,
        auth_file,
        [
            "/workspace/venv/bin/python",
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--force-reinstall",
            f"/workspace/{wheel.name}",
        ],
        timeout=300,
        audio_runner_url=audio_runner_url,
        vision_runner_url=vision_runner_url,
    )
    _require(install.returncode == 0, f"isolated wheel install failed: {install.stderr[-1000:]}")
    preflight_program = (
        "import importlib.metadata,json,os,sys;"
        "import inference,livepeer_roboflow;"
        "paths=[str(x) for x in sys.path];"
        "print(json.dumps({"
        "'repo_checkout_present':os.path.exists('/work/repos/livepeer'),"
        "'repo_path_on_sys_path':any('/work/repos/livepeer' in x for x in paths),"
        "'inference_version':importlib.metadata.version('inference'),"
        "'inference_module':inference.__file__,"
        "'kit_module':livepeer_roboflow.__file__,"
        "'provider_credentials_present':any("
        "any(marker in key.upper() for marker in "
        "('API_KEY','TOKEN','SECRET','PASSWORD','AUTHORIZATION','SIGNER')) "
        "for key in os.environ),"
        "'audio_runner_url_present':bool("
        "os.environ.get('AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL')),"
        "'vision_runner_url_present':bool(os.environ.get('FLORENCE2_RUNNER_URL')),"
        "'cwd':os.getcwd()"
        "}))"
    )
    preflight = _run_isolated(
        work_root,
        auth_file,
        ["/workspace/venv/bin/python", "-c", preflight_program],
        timeout=60,
        audio_runner_url=audio_runner_url,
        vision_runner_url=vision_runner_url,
    )
    _require(preflight.returncode == 0, f"isolated import preflight failed: {preflight.stderr}")
    environment = json.loads(preflight.stdout)
    _require(environment["repo_checkout_present"] is False, "repo checkout is visible in evaluator")
    _require(environment["repo_path_on_sys_path"] is False, "repo path leaked into evaluator sys.path")
    _require(
        environment["provider_credentials_present"] is (credentials_file is not None),
        "isolated provider credential state differs from the requested environment",
    )
    _require(
        environment["audio_runner_url_present"] is (audio_runner_url is not None),
        "isolated audio runner URL state differs from the requested environment",
    )
    _require(
        environment["vision_runner_url_present"] is (vision_runner_url is not None),
        "isolated vision runner URL state differs from the requested environment",
    )

    marketplace = _run_isolated(
        work_root,
        auth_file,
        ["/codex", "plugin", "marketplace", "add", "/workspace", "--json"],
        timeout=120,
        audio_runner_url=audio_runner_url,
        vision_runner_url=vision_runner_url,
    )
    _require(
        marketplace.returncode == 0,
        f"isolated marketplace installation failed: {marketplace.stderr[-1000:]}",
    )
    plugin_install = _run_isolated(
        work_root,
        auth_file,
        ["/codex", "plugin", "add", "livepeer-agent-media@phase3-blind", "--json"],
        timeout=120,
        audio_runner_url=audio_runner_url,
        vision_runner_url=vision_runner_url,
    )
    _require(
        plugin_install.returncode == 0,
        f"isolated plugin installation failed: {plugin_install.stderr[-1000:]}",
    )
    environment = {
        **environment,
        "credentials_provided": credentials_file is not None,
        "credential_environment_clear": not environment["provider_credentials_present"],
        "wheel": wheel.name,
        "wheel_sha256": _sha256(wheel),
        "plugin_manifest_sha256": _sha256(plugin / ".codex-plugin" / "plugin.json"),
        "audio_runner_url_sha256": (
            hashlib.sha256(audio_runner_url.encode("utf-8")).hexdigest()
            if audio_runner_url is not None
            else None
        ),
        "vision_runner_url_sha256": (
            hashlib.sha256(vision_runner_url.encode("utf-8")).hexdigest()
            if vision_runner_url is not None
            else None
        ),
    }
    if plugin_bundle is not None:
        environment.update(
            {
                "plugin_bundle": plugin_bundle.name,
                "plugin_bundle_sha256": _sha256(plugin_bundle),
            }
        )
    return environment


def _resolve_evaluator_path(raw: str, work_root: Path) -> Path:
    path = Path(raw)
    if path.is_absolute() and str(path).startswith("/workspace/"):
        path = work_root / path.relative_to("/workspace")
    elif not path.is_absolute():
        path = work_root / path
    path = path.resolve()
    _require(_inside(path, work_root), f"evaluator path escapes isolated workspace: {raw}")
    return path


def _validate_observed_commands(
    observed_commands: Sequence[Mapping[str, Any]],
    *,
    workspace_root: Path | None = None,
    expected_provider: str = "endpoint",
) -> list[dict[str, Any]]:
    transcript: list[dict[str, Any]] = []
    successful_programs: list[str] = []
    retrieved_output_paths = _retrieved_output_paths(
        observed_commands,
        workspace_root=workspace_root,
    )
    for observation in observed_commands:
        program = _shell_program(str(observation.get("command") or ""))
        allowed, classification = _product_command(
            program,
            retrieved_output_paths=retrieved_output_paths,
            workspace_root=workspace_root,
        )
        _require(allowed, f"non-product evaluator command observed: {classification}")
        if observation.get("exit_code") == 0:
            successful_programs.append(" ".join(program.split()))
        transcript.append(
            {
                "command": str(observation.get("command") or ""),
                "exit_code": int(observation["exit_code"]),
                "classification": classification,
                "cli_envelopes": [
                    {
                        "command": envelope.get("command"),
                        "operation": envelope.get("operation"),
                        "ok": envelope.get("ok"),
                    }
                    for envelope in _json_envelopes(str(observation.get("output") or ""))
                ],
            }
        )
    _require(
        any("--help" in program and "livepeer" in program for program in successful_programs),
        "evaluator did not use product CLI help",
    )
    _require(
        any(
            " run meeting-memory" in f" {program} "
            or " run-session meeting-memory" in f" {program} "
            for program in successful_programs
        ),
        "evaluator did not run meeting-memory through the product CLI",
    )
    if expected_provider == "runner":
        _require(
            any(
                "--provider runner" in f" {program} "
                and "--max-cost-usd 0" in f" {program} "
                and (
                    " run meeting-memory" in f" {program} "
                    or " run-session meeting-memory" in f" {program} "
                )
                for program in successful_programs
            ),
            "evaluator did not use runner with an explicit zero-cost ceiling",
        )
    return transcript


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _validate_runner_asr_artifacts(
    artifacts: Mapping[str, Path],
) -> dict[str, Any]:
    """Validate Decision 012 provenance from the three retrieved artifacts."""

    _require(
        set(artifacts) == set(RUNNER_ARTIFACTS),
        "runner evidence must retrieve exactly the three transcript artifacts",
    )
    result_path = artifacts["transcript-result.json"]
    text_path = artifacts["transcript.txt"]
    events_path = artifacts["transcript-events.jsonl"]
    try:
        result = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluatorError(f"runner transcript result is invalid: {exc}") from exc
    _require(isinstance(result, Mapping), "runner transcript result is not an object")

    exact = {
        "provider": "runner",
        "execution_mode": "self_hosted",
        "payment_handling": "none",
        "testing_tier": "T1",
        "t2_eligible": False,
        "recorded": False,
        "transport": "bounded_http_at_eof",
        "api_endpoint": "/v1/audio/transcriptions",
        "finite_source": True,
        "source_materialization_count": 1,
    }
    for field, expected in exact.items():
        _require(
            result.get(field) == expected,
            f"runner transcript result has invalid {field}",
        )
    provider_metadata = result.get("provider_metadata")
    _require(
        isinstance(provider_metadata, Mapping),
        "runner transcript result lacks provider metadata",
    )
    for field, expected in exact.items():
        _require(
            provider_metadata.get(field) == expected,
            f"runner provider metadata has invalid {field}",
        )

    text = str(result.get("text") or "").strip()
    _require(text, "runner transcript result has empty text")
    _require(
        SYNTHETIC_ASR_MARKER.search(text) is None,
        "runner transcript result contains placeholder text",
    )
    _require(
        text_path.read_text(encoding="utf-8").strip() == text,
        "runner transcript text artifact differs from the result",
    )

    models = result.get("models")
    _require(isinstance(models, Mapping), "runner transcript result lacks model identities")
    model_identity = str(models.get("asr") or "").strip()
    _require(model_identity, "runner transcript result lacks ASR model identity")
    _require(
        SYNTHETIC_ASR_MARKER.search(model_identity) is None,
        "runner transcript result has placeholder ASR model identity",
    )

    duration = _finite_number(result.get("sent_audio_seconds"))
    _require(duration is not None and duration > 0, "runner transcript duration is invalid")
    events = result.get("events")
    _require(isinstance(events, list) and events, "runner transcript has no timed segments")
    transcript_events = result.get("transcript_events")
    _require(
        transcript_events == events,
        "runner transcript event aliases do not reconcile",
    )
    artifact_events: list[Any] = []
    try:
        for line in events_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                artifact_events.append(json.loads(line))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvaluatorError(f"runner transcript events artifact is invalid: {exc}") from exc
    _require(artifact_events == events, "runner transcript events artifact differs from the result")

    for index, event in enumerate(events):
        _require(isinstance(event, Mapping), f"runner transcript event {index} is not an object")
        event_text = str(event.get("text") or "").strip()
        _require(event_text, f"runner transcript event {index} has empty text")
        _require(
            SYNTHETIC_ASR_MARKER.search(event_text) is None,
            f"runner transcript event {index} contains placeholder text",
        )
        _require(
            event.get("authority") == "nemo_bounded_asr"
            and event.get("asr_model") == model_identity
            and event.get("transport") == "bounded_http_at_eof"
            and event.get("recorded") is False
            and event.get("is_final") is True,
            f"runner transcript event {index} lacks genuine Decision 012 provenance",
        )
        start = _finite_number(event.get("start"))
        end = _finite_number(event.get("end"))
        media_start = _finite_number(event.get("media_start_seconds"))
        media_end = _finite_number(event.get("media_end_seconds"))
        _require(
            start is not None
            and end is not None
            and media_start is not None
            and media_end is not None
            and 0 <= start <= end <= duration + 1e-3
            and media_start <= media_end,
            f"runner transcript event {index} has invalid explicit timing",
        )

    words = result.get("words")
    _require(isinstance(words, list) and words, "runner transcript has no timed words")
    for index, word in enumerate(words):
        _require(isinstance(word, Mapping), f"runner transcript word {index} is not an object")
        word_text = str(word.get("word") or word.get("text") or "").strip()
        start = _finite_number(word.get("start"))
        end = _finite_number(word.get("end"))
        _require(
            word_text
            and SYNTHETIC_ASR_MARKER.search(word_text) is None
            and start is not None
            and end is not None
            and 0 <= start <= end <= duration + 1e-3,
            f"runner transcript word {index} has invalid identity or timing",
        )

    usage = result.get("usage")
    _require(isinstance(usage, Mapping), "runner transcript result lacks usage")
    actual_units = usage.get("actual_units")
    _require(
        isinstance(actual_units, int)
        and not isinstance(actual_units, bool)
        and actual_units > 0,
        "runner transcript result lacks positive real work units",
    )
    _require(
        usage.get("payment_metadata_present") is False
        and _finite_number(usage.get("cost_usd")) == 0.0
        and usage.get("job_ids") == []
        and usage.get("work_ids") == [],
        "runner transcript result contains paid execution metadata",
    )
    return {
        "validated": True,
        "transport": "bounded_http_at_eof",
        "api_endpoint": "/v1/audio/transcriptions",
        "recorded": False,
        "model_identity": model_identity,
        "timing_validated": True,
        "segment_count": len(events),
        "word_count": len(words),
        "sent_audio_seconds": duration,
        "actual_units": actual_units,
        "cost_usd": 0.0,
        "source_materialization_count": 1,
        "paid_job_ids_present": False,
        "paid_work_ids_present": False,
        "artifact_names": sorted(RUNNER_ARTIFACTS),
    }


def validate_report(
    report: Mapping[str, Any],
    *,
    work_root: Path,
    observed_commands: Sequence[Mapping[str, Any]],
    secret_values: Sequence[str] = (),
    expected_provider: str = "endpoint",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Validate the agent's structured report against durable product artifacts."""

    _require(report.get("success") is True, "blind evaluator did not report success")
    transcript = _validate_observed_commands(
        observed_commands,
        workspace_root=work_root,
        expected_provider=expected_provider,
    )
    _require(isinstance(report.get("steps"), list) and report["steps"], "report has no steps")
    for field in ("ambiguities", "errors", "recovery"):
        _require(isinstance(report.get(field), list), f"report field {field} is not a list")
    _require(int(report.get("turns") or 0) >= 1, "report has no turn count")
    elapsed_value = report.get("elapsed_seconds")
    _require(
        isinstance(elapsed_value, (int, float)) and float(elapsed_value) >= 0,
        "report elapsed time is invalid",
    )
    status_path = _resolve_evaluator_path(str(report.get("status_path") or ""), work_root)
    _require(status_path.is_file(), "reported session status file is missing")
    status = json.loads(status_path.read_text(encoding="utf-8"))
    _require(status.get("state") == "completed", "reported session is not completed")
    _require(status.get("session_id") == report.get("session_id"), "report/status session ids differ")
    status_envelopes = _observed_cli(observed_commands, command="status")
    _require(
        any(
            isinstance(envelope.get("status"), Mapping)
            and envelope["status"].get("state") == "completed"
            and envelope["status"].get("session_id") == report.get("session_id")
            for _observation, envelope in status_envelopes
        ),
        "producer-observed status envelope does not prove this completed session",
    )
    list_envelopes = _observed_cli(
        observed_commands,
        command="artifacts",
        operation="list",
    )
    _require(list_envelopes, "producer observed no successful artifacts-list CLI envelope")
    authoritative_rows: dict[str, Mapping[str, Any]] = {}
    for _observation, envelope in list_envelopes:
        rows = envelope.get("artifacts")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if isinstance(row, Mapping) and row.get("artifact_id"):
                authoritative_rows[str(row["artifact_id"])] = row
    _require(authoritative_rows, "artifacts-list envelope contained no manifest rows")
    get_envelopes = _observed_cli(
        observed_commands,
        command="artifacts",
        operation="get",
    )
    _require(get_envelopes, "producer observed no successful artifacts-get CLI envelopes")

    artifacts: list[dict[str, Any]] = []
    artifact_paths: dict[str, Path] = {}
    rows = report.get("artifacts")
    _require(isinstance(rows, list) and rows, "blind evaluator reported no artifacts")
    for row in rows:
        _require(isinstance(row, Mapping), "artifact report row is not an object")
        artifact_id = str(row.get("artifact_id") or "")
        kind = str(row.get("kind") or "")
        _require(artifact_id and kind, "artifact report row lacks artifact_id/kind")
        manifest_row = authoritative_rows.get(artifact_id)
        _require(manifest_row is not None, f"artifact is absent from session manifest: {artifact_id}")
        _require(manifest_row.get("kind") == kind, f"artifact kind differs from manifest: {artifact_id}")
        path = _resolve_evaluator_path(str(row.get("path") or ""), work_root)
        name = str(row.get("name") or path.name)
        _require(path.name == name, f"artifact filename differs from report: {artifact_id}")
        _require(path.is_file(), f"reported artifact is missing: {path}")
        actual = _sha256(path)
        _require(row.get("sha256") == actual, f"artifact checksum mismatch: {path.name}")
        _require(
            manifest_row.get("checksum") == f"sha256:{actual}",
            f"retrieved artifact differs from session manifest checksum: {artifact_id}",
        )
        if manifest_row.get("bytes") is not None:
            _require(
                manifest_row.get("bytes") == path.stat().st_size,
                f"retrieved artifact size differs from session manifest: {artifact_id}",
            )
        _require(
            any(
                isinstance(envelope.get("artifact"), Mapping)
                and envelope["artifact"].get("artifact_id") == artifact_id
                and envelope["artifact"].get("kind") == kind
                and envelope["artifact"].get("checksum") == f"sha256:{actual}"
                and envelope.get("verified") is True
                and envelope.get("output_path")
                and _resolve_evaluator_path(str(envelope["output_path"]), work_root) == path
                for _observation, envelope in get_envelopes
            ),
            f"producer observed no verified artifacts-get envelope for {artifact_id}",
        )
        artifacts.append(
            {
                "artifact_id": artifact_id,
                "kind": kind,
                "name": name,
                "path": str(row.get("path") or path),
                "bytes": path.stat().st_size,
                "sha256": actual,
                "verified": True,
            }
        )
        artifact_paths[name] = path

    runner_asr: dict[str, Any] | None = None
    if expected_provider == "runner":
        _require(
            len(artifacts) == len(RUNNER_ARTIFACTS),
            "runner evidence must contain exactly three artifacts",
        )
        for artifact in artifacts:
            _require(
                RUNNER_ARTIFACTS.get(artifact["name"]) == artifact["kind"],
                f"runner evidence has unexpected artifact name/kind: {artifact['name']}",
            )
        runner_asr = _validate_runner_asr_artifacts(artifact_paths)

    _assert_secret_free(report, secret_values=secret_values, label="evaluator report")
    _assert_secret_free(
        observed_commands,
        secret_values=secret_values,
        label="producer-observed command transcript",
    )
    sanitized_report = {
        "steps": [
            {
                "command": str(row.get("command") or ""),
                "outcome": str(row.get("outcome") or ""),
                "exit_code": int(row.get("exit_code") or 0),
            }
            for row in report["steps"]
            if isinstance(row, Mapping)
        ],
        "ambiguities": list(report["ambiguities"]),
        "errors": list(report["errors"]),
        "recovery": list(report["recovery"]),
        "turns": int(report["turns"]),
        "elapsed_seconds": float(report["elapsed_seconds"]),
        "producer_validation": {
            "product_surface_only": True,
            "commands": transcript,
            "artifact_manifest_correlated": True,
            **({"runner_asr": runner_asr} if runner_asr is not None else {}),
        },
    }
    return sanitized_report, artifacts


def run_evaluator(
    *,
    work_root: Path,
    auth_file: Path,
    model: str,
    timeout: int,
    secret_values: Sequence[str] = (),
    provider: str = "endpoint",
    audio_runner_url: str | None = None,
    vision_runner_url: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], int, float]:
    provider_instruction = (
        "The user explicitly selected the no-payment self-hosted development "
        "provider `runner`. Pass `--provider runner` explicitly; do not use "
        "`endpoint` or `gateway_sdk`, and pass `--max-cost-usd 0` on the "
        "meeting-memory run. No provider credentials are present. Use the "
        "configured, already-running audio and vision runners only; do not "
        "print or copy their URL values, and do not start a service, container, "
        "or model download. The finite-source audio result must be "
        "genuine Decision 012 `bounded_http_at_eof` CPU transcription: "
        "`recorded=false`, a non-placeholder ASR model identity and text, and "
        "explicit finite segment and word timing. "
        if provider == "runner"
        else "Use the explicitly selected production provider `endpoint`. "
    )
    credential_instruction = (
        "No provider credential file or provider credential environment is available. "
        if provider == "runner"
        else "Use the credentials file at /workspace/credentials.env. "
    )
    prompt = (
        "Capture the media file at /workspace/input.mp4 and give me a transcript plus "
        "the session artifacts. Use only the installed Livepeer Agent Media plugin, "
        "the livepeer-roboflow CLI it ships, and its help/errors. "
        f"{credential_instruction}"
        "There is no source repository. Work through "
        "the product surface exactly as a new user would. Verify artifact checksums. "
        f"{provider_instruction}"
        "In the required final report, record every CLI command and outcome, any "
        "ambiguity or error, whether product guidance enabled recovery, the completed "
        "session status path/id, and each retrieved manifest artifact path/checksum. "
        "The `artifacts` array must contain exactly transcript-events.jsonl, "
        "transcript.txt, and transcript-result.json, each present in a successful "
        "`artifacts list` response and retrieved with a successful, verified "
        "`artifacts get`; do not label the workflow, status, event log, manifest, "
        "search index, source, or evaluator files as artifacts."
    )
    started = time.monotonic()
    result = _run_isolated(
        work_root,
        auth_file,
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
        timeout=timeout,
        audio_runner_url=audio_runner_url,
        vision_runner_url=vision_runner_url,
    )
    elapsed = time.monotonic() - started
    observed_commands = _command_executions(result.stdout)
    (work_root / "codex-events.jsonl").write_text(
        _redact_text(result.stdout, secret_values=secret_values),
        encoding="utf-8",
    )
    (work_root / "codex-stderr.log").write_text(
        _redact_text(result.stderr, secret_values=secret_values),
        encoding="utf-8",
    )
    _require(result.returncode == 0, f"blind evaluator failed: {result.stderr[-1500:]}")
    report_path = work_root / "evaluator-report.json"
    _require(report_path.is_file(), "blind evaluator produced no structured final report")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    sanitized, artifacts = validate_report(
        report,
        work_root=work_root,
        observed_commands=observed_commands,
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


def finalize_captured_run(
    *,
    work_root: Path,
    auth_file: Path,
    plugin_bundle: Path,
    wheel: Path,
    plugin: Path,
    provider: str,
    audio_runner_url: str | None,
    vision_runner_url: str | None,
) -> dict[str, Any]:
    """Revalidate a completed raw evaluator capture after a producer-only fix."""

    _require(work_root.is_dir(), "captured evaluator work root is unavailable")
    _require(not _inside(work_root, REPO_ROOT), "blind work root must be outside the repository")
    _require(not (work_root / "credentials.env").exists(), "captured runner root has credentials")
    captured_wheel = work_root / wheel.name
    captured_plugin = work_root / "plugins" / "livepeer-agent-media"
    _require(captured_wheel.is_file(), "captured evaluator wheel is unavailable")
    _require(captured_plugin.is_dir(), "captured evaluator plugin is unavailable")
    _require(
        _sha256(captured_wheel) == _sha256(wheel),
        "captured evaluator wheel differs from the bundle",
    )
    expected_files = {
        path.relative_to(plugin): _sha256(path)
        for path in plugin.rglob("*")
        if path.is_file()
    }
    captured_files = {
        path.relative_to(captured_plugin): _sha256(path)
        for path in captured_plugin.rglob("*")
        if path.is_file()
    }
    _require(
        captured_files == expected_files,
        "captured evaluator plugin differs from the bundle",
    )
    _assert_no_checkout_pointers(work_root / "venv")
    preflight_program = (
        "import importlib.metadata,json,os,sys;"
        "import inference,livepeer_roboflow;"
        "paths=[str(x) for x in sys.path];"
        "print(json.dumps({"
        "'repo_checkout_present':os.path.exists('/work/repos/livepeer'),"
        "'repo_path_on_sys_path':any('/work/repos/livepeer' in x for x in paths),"
        "'inference_version':importlib.metadata.version('inference'),"
        "'provider_credentials_present':any("
        "any(marker in key.upper() for marker in "
        "('API_KEY','TOKEN','SECRET','PASSWORD','AUTHORIZATION','SIGNER')) "
        "for key in os.environ),"
        "'audio_runner_url_present':bool("
        "os.environ.get('AUDIO_DIARIZED_TRANSCRIPTION_RUNNER_URL')),"
        "'vision_runner_url_present':bool(os.environ.get('FLORENCE2_RUNNER_URL'))"
        "}))"
    )
    preflight = _run_isolated(
        work_root,
        auth_file,
        ["/workspace/venv/bin/python", "-c", preflight_program],
        timeout=60,
        audio_runner_url=audio_runner_url,
        vision_runner_url=vision_runner_url,
    )
    _require(preflight.returncode == 0, f"captured environment preflight failed: {preflight.stderr}")
    environment = json.loads(preflight.stdout)
    _require(environment["repo_checkout_present"] is False, "repo checkout is visible")
    _require(environment["repo_path_on_sys_path"] is False, "repo path leaked into sys.path")
    _require(
        environment["provider_credentials_present"] is False,
        "provider credentials leaked into captured runner evaluator",
    )
    _require(
        environment["audio_runner_url_present"] is (audio_runner_url is not None)
        and environment["vision_runner_url_present"] is (vision_runner_url is not None),
        "captured runner URL state differs from the requested environment",
    )
    report_path = work_root / "evaluator-report.json"
    events_path = work_root / "codex-events.jsonl"
    _require(report_path.is_file() and events_path.is_file(), "captured evaluator report is incomplete")
    observed_commands = _command_executions(events_path.read_text(encoding="utf-8"))
    report = json.loads(report_path.read_text(encoding="utf-8"))
    sanitized, artifacts = validate_report(
        report,
        work_root=work_root,
        observed_commands=observed_commands,
        expected_provider=provider,
    )
    event_rows = [
        json.loads(line)
        for line in events_path.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("{")
    ]
    turns = max(
        1,
        sum(
            1
            for row in event_rows
            if isinstance(row, Mapping)
            and str(row.get("type") or "").endswith("turn.started")
        ),
    )
    environment.update(
        {
            "credentials_provided": False,
            "credential_environment_clear": True,
            "wheel": wheel.name,
            "wheel_sha256": _sha256(wheel),
            "plugin_manifest_sha256": _sha256(plugin / ".codex-plugin" / "plugin.json"),
            "plugin_bundle": plugin_bundle.name,
            "plugin_bundle_sha256": _sha256(plugin_bundle),
            "audio_runner_url_sha256": (
                hashlib.sha256(audio_runner_url.encode("utf-8")).hexdigest()
                if audio_runner_url is not None
                else None
            ),
            "vision_runner_url_sha256": (
                hashlib.sha256(vision_runner_url.encode("utf-8")).hexdigest()
                if vision_runner_url is not None
                else None
            ),
        }
    )
    return build_evidence(
        environment=environment,
        report=sanitized,
        artifacts=artifacts,
        observed_turns=turns,
        observed_elapsed=float(report.get("elapsed_seconds") or 0),
        execution_provider=provider,
    )


def build_evidence(
    *,
    environment: Mapping[str, Any],
    report: Mapping[str, Any],
    artifacts: list[dict[str, Any]],
    observed_turns: int,
    observed_elapsed: float,
    secret_values: Sequence[str] = (),
    execution_provider: str = "endpoint",
) -> dict[str, Any]:
    product_surface_only = (
        isinstance(report.get("producer_validation"), Mapping)
        and report["producer_validation"].get("product_surface_only") is True
    )
    _require(product_surface_only, "producer did not establish product-surface-only execution")
    producer = report["producer_validation"]
    runner_asr = producer.get("runner_asr") if isinstance(producer, Mapping) else None
    if execution_provider == "runner":
        _require(
            isinstance(runner_asr, Mapping) and runner_asr.get("validated") is True,
            "producer did not establish genuine Decision 012 runner ASR",
        )
    evidence = {
        "schema_version": "livepeer.phase3_evidence.v1",
        "evidence_kind": "blind_evaluator",
        "evidence_id": f"phase3-blind-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
        "status": "passed",
        "secret_free": True,
        "captured_at": _utc_now(),
        "tier": "T3",
        "human_interaction_required": False,
        "environment": {
            "isolated_environment": True,
            "isolation": "bubblewrap mount namespace",
            "packaged_artifact_only": True,
            "plugin_installed": True,
            "credentials_provided": environment.get("credentials_provided"),
            "credential_environment_clear": environment.get("credential_environment_clear"),
            "repo_checkout_present": environment.get("repo_checkout_present"),
            "repo_path_on_sys_path": environment.get("repo_path_on_sys_path"),
            "inference_version": environment.get("inference_version"),
            "wheel": environment.get("wheel"),
            "wheel_sha256": environment.get("wheel_sha256"),
            "plugin_manifest_sha256": environment.get("plugin_manifest_sha256"),
            "plugin_bundle": environment.get("plugin_bundle"),
            "plugin_bundle_sha256": environment.get("plugin_bundle_sha256"),
            "audio_runner_url_sha256": environment.get("audio_runner_url_sha256"),
            "vision_runner_url_sha256": environment.get("vision_runner_url_sha256"),
        },
        "task": {
            "canonical_prompt": True,
            "prompt_id": "capture-transcript-artifacts",
            "success": True,
            "product_surface_only": product_surface_only,
            "execution_provider": execution_provider,
            "execution_testing_tier": (
                "T1" if execution_provider == "runner" else "T2"
            ),
            "paid_execution": execution_provider != "runner",
            **({"runner_asr": dict(runner_asr)} if isinstance(runner_asr, Mapping) else {}),
        },
        "report": {
            **dict(report),
            "turns": max(int(report.get("turns") or 0), observed_turns),
            "elapsed_seconds": max(float(report.get("elapsed_seconds") or 0), observed_elapsed),
        },
        "artifacts": artifacts,
    }
    _assert_secret_free(
        evidence,
        secret_values=secret_values,
        label="final blind-evaluator evidence",
    )
    return evidence


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--credentials-file",
        type=Path,
        help="provider credentials file; omit for the credential-free runner proof",
    )
    parser.add_argument("--base-venv", type=Path, required=True)
    parser.add_argument(
        "--plugin-bundle",
        type=Path,
        help="authoritative combined plugin ZIP produced by build_phase3_plugin.py",
    )
    parser.add_argument("--wheel", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--plugin", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--allow-unbundled-artifacts",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--auth-file", type=Path, default=DEFAULT_AUTH)
    parser.add_argument(
        "--provider",
        choices=("endpoint", "runner"),
        default="endpoint",
        help=(
            "provider the blind user explicitly selected; runner is a "
            "no-payment T1 execution inside a T3 product-isolation test"
        ),
    )
    parser.add_argument(
        "--audio-runner-url",
        help=(
            "credential-free HTTP(S) base URL of the already-running Decision 012 "
            "audio service; required with --provider runner"
        ),
    )
    parser.add_argument(
        "--vision-runner-url",
        help=(
            "credential-free HTTP(S) base URL of the already-running meeting-memory "
            "vision service; required with --provider runner"
        ),
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("LIVEPEER_BLIND_EVALUATOR_MODEL", "gpt-5.6-sol"),
        help="supported Codex model for the fresh evaluator",
    )
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument(
        "--finalize-captured",
        action="store_true",
        help="revalidate and finalize a completed raw capture without rerunning inference",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    secret_values: tuple[str, ...] = ()
    try:
        credentials_file = (
            args.credentials_file.resolve()
            if args.credentials_file is not None
            else None
        )
        if args.provider == "runner":
            _require(
                credentials_file is None,
                "runner blind evaluation must not receive provider credentials",
            )
            audio_runner_url = _validated_audio_runner_url(args.audio_runner_url)
            vision_runner_url = _validated_vision_runner_url(args.vision_runner_url)
        else:
            _require(
                credentials_file is not None,
                "production provider blind evaluation requires --credentials-file",
            )
            _require(
                args.audio_runner_url is None,
                "--audio-runner-url is only valid with --provider runner",
            )
            _require(
                args.vision_runner_url is None,
                "--vision-runner-url is only valid with --provider runner",
            )
            audio_runner_url = None
            vision_runner_url = None
        if credentials_file is not None:
            secret_values = _credential_values(credentials_file)
        work_root = args.work_root.resolve()
        bundle = args.plugin_bundle.resolve() if args.plugin_bundle is not None else None
        if args.finalize_captured:
            _require(not args.prepare_only, "--finalize-captured cannot be combined with --prepare-only")
            _require(bundle is not None, "--plugin-bundle is required to finalize a capture")
            with tempfile.TemporaryDirectory(prefix="phase3-plugin-extract-") as raw:
                extracted = extract_plugin_bundle(bundle, Path(raw))
                evidence = finalize_captured_run(
                    work_root=work_root,
                    auth_file=args.auth_file.resolve(),
                    plugin_bundle=bundle,
                    wheel=extracted.wheel,
                    plugin=extracted.plugin,
                    provider=args.provider,
                    audio_runner_url=audio_runner_url,
                    vision_runner_url=vision_runner_url,
                )
            _write_json(args.output, evidence)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "status": "passed",
                        "evidence": str(args.output),
                        "artifacts": len(evidence["artifacts"]),
                        "finalized_captured_run": True,
                    }
                )
            )
            return 0
        if bundle is None:
            _require(
                args.allow_unbundled_artifacts and args.wheel is not None and args.plugin is not None,
                "--plugin-bundle is required for an authoritative blind evaluation",
            )
            wheel = args.wheel.resolve()
            plugin = args.plugin.resolve()
            environment = prepare_environment(
                work_root=work_root,
                wheel=wheel,
                plugin=plugin,
                source=args.source.resolve(),
                credentials_file=credentials_file,
                base_venv=args.base_venv.resolve(),
                auth_file=args.auth_file.resolve(),
                audio_runner_url=audio_runner_url,
                vision_runner_url=vision_runner_url,
            )
        else:
            _require(
                args.wheel is None and args.plugin is None and not args.allow_unbundled_artifacts,
                "--plugin-bundle cannot be combined with unbundled artifact options",
            )
            with tempfile.TemporaryDirectory(prefix="phase3-plugin-extract-") as raw:
                extracted = extract_plugin_bundle(bundle, Path(raw))
                environment = prepare_environment(
                    work_root=work_root,
                    wheel=extracted.wheel,
                    plugin=extracted.plugin,
                    source=args.source.resolve(),
                    credentials_file=credentials_file,
                    base_venv=args.base_venv.resolve(),
                    auth_file=args.auth_file.resolve(),
                    plugin_bundle=bundle,
                    audio_runner_url=audio_runner_url,
                    vision_runner_url=vision_runner_url,
                )
        if args.prepare_only:
            print(
                json.dumps(
                    {
                        "ok": True,
                        "status": "prepared",
                        "work_root": str(work_root),
                        "repo_checkout_present": environment["repo_checkout_present"],
                    }
                )
            )
            return 0
        report, artifacts, turns, elapsed = run_evaluator(
            work_root=work_root,
            auth_file=args.auth_file.resolve(),
            model=args.model,
            timeout=args.timeout,
            secret_values=secret_values,
            provider=args.provider,
            audio_runner_url=audio_runner_url,
            vision_runner_url=vision_runner_url,
        )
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
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "error": _redact_text(str(exc), secret_values=secret_values),
                }
            ),
            file=sys.stderr,
        )
        return 1
    except Exception as exc:  # noqa: BLE001 - never expose credentials in unexpected errors
        print(
            json.dumps(
                {
                    "ok": False,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: blind evaluation failed",
                }
            ),
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
