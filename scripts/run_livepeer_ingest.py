#!/usr/bin/env python3
"""Run the unified Livepeer ingest service: VDO/WebRTC bridge plus RTMP."""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterable

import uvicorn

from roboflow_livepeer_blocks.vdo_signaling_bridge import (
    DEFAULT_VDO_BRIDGE_CERT_HOSTS,
    app,
    ensure_vdo_bridge_certificate,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run unified VDO/WebRTC and RTMP ingest.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--vdo-port", type=int, default=9443)
    parser.add_argument("--rtmp-port", type=int, default=1935)
    parser.add_argument("--rtmp-config", default="/etc/nginx/livepeer-rtmp.conf")
    parser.add_argument(
        "--cert-dir",
        default=str(Path(".livepeer") / "certs" / "vdo-signaling-bridge"),
    )
    parser.add_argument(
        "--cert-host",
        action="append",
        default=[],
        help="Additional certificate SAN host or IP. May be provided multiple times.",
    )
    args = parser.parse_args()

    rtmp = _start_nginx_rtmp(config_path=args.rtmp_config, rtmp_port=args.rtmp_port)
    try:
        cert_dir = Path(args.cert_dir).resolve()
        cert_hosts = list(DEFAULT_VDO_BRIDGE_CERT_HOSTS) + list(args.cert_host)
        cert_path, key_path = ensure_vdo_bridge_certificate(
            cert_path=cert_dir / "bridge.crt",
            key_path=cert_dir / "bridge.key",
            hosts=cert_hosts,
        )
        uvicorn.run(
            app,
            host=args.host,
            port=args.vdo_port,
            ssl_certfile=str(cert_path),
            ssl_keyfile=str(key_path),
        )
    finally:
        _terminate_processes([rtmp])
    return 0


def _start_nginx_rtmp(*, config_path: str, rtmp_port: int) -> subprocess.Popen[bytes]:
    config = Path(config_path)
    if not config.exists():
        raise FileNotFoundError(f"RTMP config not found: {config}")
    env = os.environ.copy()
    env["LIVEPEER_RTMP_PORT"] = str(rtmp_port)
    return subprocess.Popen(
        ["nginx", "-c", str(config), "-g", "daemon off;"],
        env=env,
        start_new_session=True,
    )


def _terminate_processes(processes: Iterable[subprocess.Popen[bytes]]) -> None:
    for process in processes:
        if process.poll() is not None:
            continue
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
            continue
        except Exception:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        except Exception:
            pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        time.sleep(0.1)
        raise SystemExit(130)
