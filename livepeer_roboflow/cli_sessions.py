"""Read-only, path-safe access to durable session products for the CLI."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional


class SessionAccessError(RuntimeError):
    """A requested session product is unavailable or unsafe to expose."""


def resolve_session_dir(reference: str, sessions_root: str) -> Path:
    """Resolve an explicit session directory or an id under ``sessions_root``."""

    explicit = Path(reference).expanduser()
    if explicit.is_dir():
        return explicit.resolve(strict=True)

    root = Path(sessions_root).expanduser()
    try:
        root_resolved = root.resolve(strict=True)
    except FileNotFoundError as exc:
        raise SessionAccessError(f"session not found: {reference}") from exc
    candidate = root_resolved / reference
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError:
        resolved = None
    if resolved is not None:
        if not resolved.is_relative_to(root_resolved):
            raise SessionAccessError(f"session reference escapes sessions root: {reference}")
        if not resolved.is_dir():
            raise SessionAccessError(f"session is not a directory: {resolved}")
        return resolved

    # Default runtime directories are timestamp-named, while the CLI returns
    # the runtime-owned ``sess_*`` id.  Resolve that documented id through
    # child status files rather than requiring agents to reverse-engineer the
    # timestamp path.
    matches: List[Path] = []
    for child in root_resolved.iterdir():
        if not child.is_dir():
            continue
        try:
            child_resolved = child.resolve(strict=True)
            if not child_resolved.is_relative_to(root_resolved):
                continue
            status = read_json_object(
                child_resolved / "status.json",
                label="session status",
            )
        except (OSError, SessionAccessError):
            continue
        if status.get("session_id") == reference:
            matches.append(child_resolved)
    if len(matches) > 1:
        raise SessionAccessError(f"session id is ambiguous under {root_resolved}: {reference}")
    if matches:
        return matches[0]
    raise SessionAccessError(f"session not found: {reference}")


def read_json_object(path: Path, *, label: str) -> Dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SessionAccessError(f"{label} not found: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise SessionAccessError(f"could not read {label} at {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise SessionAccessError(f"{label} must be a JSON object: {path}")
    return raw


def read_status(session_dir: Path) -> Dict[str, Any]:
    return read_json_object(session_dir / "status.json", label="session status")


def read_events(session_dir: Path) -> List[Dict[str, Any]]:
    path = session_dir / "events.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError as exc:
        raise SessionAccessError(f"event log not found: {path}") from exc
    except OSError as exc:
        raise SessionAccessError(f"could not read event log at {path}: {exc}") from exc
    events: List[Dict[str, Any]] = []
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SessionAccessError(
                f"invalid JSON in event log {path} at line {line_number}: {exc}"
            ) from exc
        if not isinstance(item, dict):
            raise SessionAccessError(
                f"event log {path} line {line_number} must be an object"
            )
        events.append(item)
    return events


def follow_events(
    session_dir: Path,
    *,
    poll_interval: float = 0.25,
    timeout: Optional[float] = None,
) -> Iterator[Dict[str, Any]]:
    """Yield appended events until the session terminates or timeout expires."""

    event_path = session_dir / "events.jsonl"
    status_path = session_dir / "status.json"
    started = time.monotonic()
    offset = 0
    pending = ""
    terminal = {"completed", "cancelled", "failed", "expired"}

    while True:
        try:
            with event_path.open("r", encoding="utf-8") as handle:
                handle.seek(offset)
                chunk = handle.read()
                offset = handle.tell()
        except FileNotFoundError:
            chunk = ""
        except OSError as exc:
            raise SessionAccessError(f"could not follow event log at {event_path}: {exc}") from exc

        if chunk:
            pending += chunk
            lines = pending.splitlines(keepends=True)
            pending = ""
            for line in lines:
                if not line.endswith(("\n", "\r")):
                    pending = line
                    continue
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    event = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise SessionAccessError(
                        f"invalid JSON appended to event log {event_path}: {exc}"
                    ) from exc
                if not isinstance(event, dict):
                    raise SessionAccessError("appended event must be a JSON object")
                yield event

        state = ""
        if status_path.is_file():
            try:
                state = str(read_status(session_dir).get("state") or "")
            except SessionAccessError:
                state = ""
        if state in terminal:
            # One last iteration has already consumed all currently available bytes.
            break
        if timeout is not None and time.monotonic() - started >= timeout:
            break
        time.sleep(max(0.01, poll_interval))


def read_artifact_manifest(session_dir: Path) -> Dict[str, Any]:
    return read_json_object(
        session_dir / "artifact-manifest.json",
        label="artifact manifest",
    )


def artifact_rows(session_dir: Path) -> List[Dict[str, Any]]:
    manifest = read_artifact_manifest(session_dir)
    rows = manifest.get("artifacts", [])
    if not isinstance(rows, list):
        raise SessionAccessError("artifact manifest 'artifacts' must be a list")
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def find_artifact(session_dir: Path, reference: str) -> Dict[str, Any]:
    matches = [
        row
        for row in artifact_rows(session_dir)
        if reference
        in {
            str(row.get("artifact_id") or ""),
            str(row.get("uri") or ""),
            Path(str(row.get("local_path") or "")).name,
        }
    ]
    if not matches:
        raise SessionAccessError(f"artifact not found in manifest: {reference}")
    if len(matches) > 1:
        raise SessionAccessError(f"artifact reference is ambiguous: {reference}")
    return matches[0]


def safe_artifact_path(session_dir: Path, row: Mapping[str, Any]) -> Path:
    """Resolve a manifest artifact and reject traversal or external paths."""

    raw = str(row.get("local_path") or "")
    if raw:
        candidate = Path(raw).expanduser()
        if not candidate.is_absolute():
            uri = str(row.get("uri") or "")
            prefix = f"artifact://{read_status(session_dir).get('session_id')}/"
            if not uri.startswith(prefix):
                raise SessionAccessError(
                    "relative artifact path requires a session-owned artifact URI"
                )
            candidate = session_dir / uri[len(prefix) :]
    else:
        uri = str(row.get("uri") or "")
        prefix = f"artifact://{read_status(session_dir).get('session_id')}/"
        if not uri.startswith(prefix):
            raise SessionAccessError("artifact has neither a local path nor a session-owned URI")
        candidate = session_dir / uri[len(prefix) :]
    try:
        resolved = candidate.resolve(strict=True)
    except FileNotFoundError as exc:
        raise SessionAccessError(f"artifact file is missing: {candidate}") from exc
    root = session_dir.resolve()
    if not resolved.is_relative_to(root):
        raise SessionAccessError(
            f"artifact path escapes the session directory: {candidate}"
        )
    if not resolved.is_file():
        raise SessionAccessError(f"artifact is not a regular file: {resolved}")
    return resolved


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def verify_artifact(session_dir: Path, row: Mapping[str, Any]) -> Path:
    path = safe_artifact_path(session_dir, row)
    expected = str(row.get("checksum") or "")
    if not expected:
        raise SessionAccessError(
            f"artifact {row.get('artifact_id') or row.get('uri')} has no checksum"
        )
    actual = sha256(path)
    if actual != expected:
        raise SessionAccessError(
            f"artifact checksum mismatch: expected {expected}, got {actual}"
        )
    return path


def copy_artifact(path: Path, output: str) -> Path:
    destination = Path(output).expanduser()
    if destination.exists() and destination.is_dir():
        destination = destination / path.name
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise SessionAccessError(
            f"output already exists; refusing to overwrite: {destination}"
        )
    shutil.copy2(path, destination)
    return destination.resolve()


__all__ = [
    "SessionAccessError",
    "artifact_rows",
    "copy_artifact",
    "find_artifact",
    "follow_events",
    "read_events",
    "read_status",
    "resolve_session_dir",
    "verify_artifact",
]
