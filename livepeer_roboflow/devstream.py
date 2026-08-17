"""Dev test-infra helper: ensure a live VDO.Ninja stream on ``wss://localhost:9443``.

This module is **development / test infrastructure only**. It exists so that an
operator (or the human-in-the-loop E2E orchestrator) can stand up a live media stream
for ``livepeer-roboflow run meeting-memory --source auto`` without hand-assembling the
publisher command. It deliberately does **not** — and must not — start any model
runners: the runners are remote, orchestrator-hosted appliances consumed by URL (see
``CLAUDE.md`` and ``BUILD_PLAN.md`` §0). This helper only concerns the *source* side of
the session (the VDO signaling bridge + a raspberry_ninja publisher).

What it provides:

* :func:`status_ok` — a cheap boolean probe of the bridge ``/statusz`` endpoint.
* :func:`bridge_status` — the parsed ``/statusz`` JSON (or ``None`` when unreachable).
* :func:`print_instructions` — copy-pasteable commands to start the bridge + publisher.
* :func:`ensure_dev_stream` — check the bridge, report whether a publisher is needed, and
  (when ``--start`` is requested via :func:`main`) print the exact publisher command.
* a ``main()`` so ``python -m livepeer_roboflow.devstream`` is runnable.

Two pieces are required for a live dev stream; this module documents both but only
*probes* the first:

1. The **VDO signaling bridge** (self-signed TLS) on ``wss://localhost:9443`` /
   ``https://localhost:9443/statusz``. Start it once::

       docker compose up -d vdo-signaling-bridge

2. A **raspberry_ninja publisher** that joins the bridge and publishes A/V to a stream
   id. Synthetic A/V (``--test``) or a real file (``--filesrc <file>``)::

       python3 references/raspberry_ninja/publish.py \
           --server wss://localhost:9443 \
           --streamid devmeeting \
           --test \
           --password ''

   (Encryption disabled — ``--password ''`` — to match the empty-password capture path
   the blocks use.) Use ``--filesrc artifacts/devstream/meeting-slide.mp4`` instead of
   ``--test`` to publish a real audio+slide clip.

``--source auto`` in the CLI resolves to the newest live bridge stream by polling
``GET https://localhost:9443/statusz`` (TLS verification disabled for the self-signed
cert), which is exactly what :func:`status_ok` does here.

Import-light by design: only stdlib + ``httpx`` are imported at module load; ``ssl`` and
``subprocess`` are imported lazily inside the functions that use them.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit, urlunsplit

import httpx

#: Default VDO signaling bridge WebSocket URL (self-signed TLS).
DEFAULT_SIGNALING = "wss://localhost:9443"
#: Default dev stream id published by the raspberry_ninja publisher.
DEFAULT_STREAM_ID = "devmeeting"
#: Path (relative to the repo root) of the raspberry_ninja publisher script.
PUBLISHER_SCRIPT = "references/raspberry_ninja/publish.py"
#: Path of the bridge status route appended to the derived https origin.
STATUSZ_PATH = "/statusz"


def statusz_url(signaling: str = DEFAULT_SIGNALING) -> str:
    """Return the ``https://host:port/statusz`` URL derived from a signaling URL.

    The bridge serves both the WebSocket signaling endpoint and an HTTP(S) status route
    on the same host/port. ``ws://`` -> ``http://`` and ``wss://`` -> ``https://``; any
    path on the input is replaced with ``/statusz``.
    """

    parts = urlsplit(signaling.strip())
    scheme = parts.scheme.lower()
    if scheme in ("wss", "https"):
        http_scheme = "https"
    elif scheme in ("ws", "http"):
        http_scheme = "http"
    else:
        # Bare host[:port] with no scheme — assume TLS (the bridge default).
        reparsed = urlsplit("wss://" + signaling.strip())
        return urlunsplit(("https", reparsed.netloc, STATUSZ_PATH, "", ""))
    netloc = parts.netloc or parts.path  # tolerate "host:port" with no //
    return urlunsplit((http_scheme, netloc, STATUSZ_PATH, "", ""))


def bridge_status(
    signaling: str = DEFAULT_SIGNALING,
    *,
    timeout: float = 5.0,
    client: Optional[httpx.Client] = None,
) -> Optional[Dict[str, Any]]:
    """GET the bridge ``/statusz`` and return its parsed JSON, or ``None``.

    Returns ``None`` when the bridge is unreachable, returns a non-2xx status, or the
    body is not JSON. TLS verification is disabled because the dev bridge uses a
    self-signed certificate. Never raises; pass ``client`` to inject a fake transport.
    """

    url = statusz_url(signaling)
    try:
        if client is not None:
            response = client.get(url, timeout=timeout)
        else:
            import ssl  # lazy: only needed for a real request

            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            with httpx.Client(verify=ctx, timeout=timeout) as owned:
                response = owned.get(url)
    except httpx.HTTPError:
        return None
    except Exception:  # pragma: no cover - defensive: never raise from a probe
        return None

    if response.status_code < 200 or response.status_code >= 300:
        return None
    try:
        body = response.json()
    except (ValueError, UnicodeDecodeError, httpx.HTTPError):
        return None
    return body if isinstance(body, dict) else {"raw": body}


def status_ok(
    signaling: str = DEFAULT_SIGNALING,
    *,
    timeout: float = 5.0,
    client: Optional[httpx.Client] = None,
) -> bool:
    """Return ``True`` when the bridge ``/statusz`` endpoint answers with 2xx JSON."""

    return bridge_status(signaling, timeout=timeout, client=client) is not None


def list_streams(status: Optional[Dict[str, Any]]) -> List[str]:
    """Extract published stream ids from a parsed ``/statusz`` body (best-effort).

    The bridge status shape varies; this tolerantly pulls stream ids from common keys
    (``streams``, ``rooms``, ``publishers``) whether they are a list of ids, a list of
    objects with a ``streamid``/``id`` field, or a mapping keyed by stream id.
    """

    if not status:
        return []
    ids: List[str] = []
    for key in ("streams", "rooms", "publishers", "active_streams"):
        value = status.get(key)
        if isinstance(value, dict):
            ids.extend(str(k) for k in value.keys())
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    ids.append(item)
                elif isinstance(item, dict):
                    sid = item.get("streamid") or item.get("stream_id") or item.get("id")
                    if sid:
                        ids.append(str(sid))
    # De-duplicate while preserving order.
    seen: set[str] = set()
    unique: List[str] = []
    for sid in ids:
        if sid not in seen:
            seen.add(sid)
            unique.append(sid)
    return unique


def publisher_command(
    signaling: str = DEFAULT_SIGNALING,
    stream_id: str = DEFAULT_STREAM_ID,
    source_file: Optional[str] = None,
) -> List[str]:
    """Build the raspberry_ninja publisher argv (documentation / runnable command).

    Uses synthetic A/V (``--test``) unless ``source_file`` is given, in which case it
    publishes that file via ``--filesrc``. Encryption is disabled (``--password ''``) to
    match the empty-password capture path the capture blocks use.
    """

    cmd: List[str] = [
        sys.executable or "python3",
        PUBLISHER_SCRIPT,
        "--server",
        signaling,
        "--streamid",
        stream_id,
    ]
    if source_file:
        cmd += ["--filesrc", source_file]
    else:
        cmd += ["--test"]
    cmd += ["--password", ""]
    return cmd


def bridge_command() -> List[str]:
    """Return the docker compose command that starts the VDO signaling bridge."""

    return ["docker", "compose", "up", "-d", "vdo-signaling-bridge"]


def print_instructions(
    signaling: str = DEFAULT_SIGNALING,
    stream_id: str = DEFAULT_STREAM_ID,
    source_file: Optional[str] = None,
    *,
    file: Any = None,
) -> None:
    """Print copy-pasteable steps to bring up a live dev stream.

    Documents the two required pieces (bridge + publisher) and the ``--source auto``
    resolution rule. Does not start anything. Writes to ``file`` (defaults to stdout).
    """

    out = file if file is not None else sys.stdout
    bridge = " ".join(bridge_command())
    publish = " ".join(_quote(arg) for arg in publisher_command(signaling, stream_id, source_file))
    lines = [
        "Dev stream setup (source side only — model runners are remote and NOT started here):",
        "",
        "1) Start the VDO signaling bridge (self-signed TLS on :9443):",
        f"     {bridge}",
        "",
        "2) Publish A/V to the bridge with raspberry_ninja:",
        f"     {publish}",
        "",
        f"   ('--test' = synthetic A/V; pass a real file via --filesrc <path>.)",
        f"   Status endpoint: {statusz_url(signaling)}",
        "",
        "3) Run the pack against the REMOTE runners:",
        f"     livepeer-roboflow run meeting-memory --source auto --duration 30 \\",
        f"         --signaling-server {signaling}",
        "",
        "   '--source auto' resolves to the newest live bridge stream "
        f"(polls {statusz_url(signaling)}).",
    ]
    out.write("\n".join(lines) + "\n")


def _quote(arg: str) -> str:
    """Minimal shell-quoting for printed commands (empty string -> ``''``)."""

    if arg == "":
        return "''"
    if any(ch.isspace() for ch in arg):
        return "'" + arg.replace("'", "'\\''") + "'"
    return arg


def ensure_dev_stream(
    signaling: str = DEFAULT_SIGNALING,
    stream_id: str = DEFAULT_STREAM_ID,
    source_file: Optional[str] = None,
    *,
    timeout: float = 5.0,
    client: Optional[httpx.Client] = None,
) -> Dict[str, Any]:
    """Inspect the dev stream prerequisites and report what (if anything) is missing.

    This is a *diagnostic* helper, not a process supervisor: it probes the bridge and
    reports state. It never starts the bridge or publisher (and never starts model
    runners). Use :func:`print_instructions` or :func:`main` with ``--start`` to obtain
    the exact commands to run.

    Returns a dict::

        {
          "ok": bool,                       # bridge reachable AND a stream is published
          "signaling": str,
          "stream_id": str,
          "statusz_url": str,
          "bridge_reachable": bool,
          "streams": [str, ...],            # published stream ids seen on the bridge
          "stream_present": bool,           # requested stream_id is among them
          "publisher_command": [str, ...],  # how to publish if none is live
          "bridge_command": [str, ...],     # how to start the bridge if unreachable
          "message": str,
        }
    """

    status = bridge_status(signaling, timeout=timeout, client=client)
    bridge_reachable = status is not None
    streams = list_streams(status)
    stream_present = stream_id in streams
    # When the bridge cannot enumerate streams but is reachable, treat any live stream
    # as usable for ``--source auto`` (newest stream resolution happens in the CLI).
    has_any_stream = bool(streams)

    if not bridge_reachable:
        message = (
            f"VDO signaling bridge is not reachable at {statusz_url(signaling)}. "
            f"Start it with: {' '.join(bridge_command())}"
        )
        ok = False
    elif stream_present:
        message = f"Bridge reachable and stream '{stream_id}' is live."
        ok = True
    elif has_any_stream:
        message = (
            f"Bridge reachable; stream '{stream_id}' is not published, but other streams "
            f"are live ({', '.join(streams)}). '--source auto' will use the newest."
        )
        ok = True
    else:
        message = (
            f"Bridge reachable but no streams are published. Publish one with: "
            f"{' '.join(_quote(a) for a in publisher_command(signaling, stream_id, source_file))}"
        )
        ok = False

    return {
        "ok": ok,
        "signaling": signaling,
        "stream_id": stream_id,
        "statusz_url": statusz_url(signaling),
        "bridge_reachable": bridge_reachable,
        "streams": streams,
        "stream_present": stream_present,
        "publisher_command": publisher_command(signaling, stream_id, source_file),
        "bridge_command": bridge_command(),
        "message": message,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="livepeer_roboflow.devstream",
        description=(
            "Dev test-infra helper for a live VDO.Ninja stream on wss://localhost:9443. "
            "Probes the signaling bridge and prints publisher instructions. Never starts "
            "model runners."
        ),
    )
    parser.add_argument(
        "--signaling",
        default=DEFAULT_SIGNALING,
        help=f"signaling server URL (default: {DEFAULT_SIGNALING})",
    )
    parser.add_argument(
        "--stream-id",
        default=DEFAULT_STREAM_ID,
        help=f"stream id to publish/look for (default: {DEFAULT_STREAM_ID})",
    )
    parser.add_argument(
        "--source-file",
        default=None,
        help="optional media file to publish (--filesrc); default is synthetic --test A/V",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit the ensure_dev_stream() report as JSON",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="probe timeout in seconds (default: 5)",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point for ``python -m livepeer_roboflow.devstream``.

    Probes the bridge and prints either a JSON report (``--json``) or human-readable
    instructions. Returns 0 when a live dev stream is usable, 1 otherwise. It never starts
    the bridge, the publisher, or any model runner.
    """

    parser = _build_parser()
    args = parser.parse_args(argv)

    report = ensure_dev_stream(
        signaling=args.signaling,
        stream_id=args.stream_id,
        source_file=args.source_file,
        timeout=args.timeout,
    )

    if args.json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        sys.stdout.write(report["message"] + "\n\n")
        print_instructions(args.signaling, args.stream_id, args.source_file)

    return 0 if report["ok"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "DEFAULT_SIGNALING",
    "DEFAULT_STREAM_ID",
    "PUBLISHER_SCRIPT",
    "STATUSZ_PATH",
    "statusz_url",
    "bridge_status",
    "status_ok",
    "list_streams",
    "publisher_command",
    "bridge_command",
    "print_instructions",
    "ensure_dev_stream",
    "main",
]
