"""Loopback-only test infrastructure."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from aiohttp import web


@dataclass(frozen=True)
class LoopbackServer:
    app: web.Application
    runner: web.AppRunner
    site: web.TCPSite
    host: str
    port: int
    base_url: str


def install_loopback_egress_guard(
    monkeypatch: pytest.MonkeyPatch,
    *,
    failure_message_prefix: str = "loopback egress guard blocked non-loopback egress",
) -> None:
    real_connect = socket.socket.connect

    def guarded_connect(sock: socket.socket, address: Any) -> Any:
        host = _host_from_socket_address(address)
        if not _is_loopback_ip(host):
            raise AssertionError(f"{failure_message_prefix}: {host}")
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)


async def run_loopback_app(
    app: web.Application,
    scenario: Callable[[LoopbackServer], Awaitable[Any]],
    *,
    host: str = "127.0.0.1",
) -> Any:
    _validate_loopback_host(host)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, 0)
    await site.start()
    try:
        port = _bound_port(site)
        server = LoopbackServer(
            app=app,
            runner=runner,
            site=site,
            host=host,
            port=port,
            base_url=f"http://{host}:{port}",
        )
        return await scenario(server)
    finally:
        await runner.cleanup()


def run_loopback_app_sync(
    app: web.Application,
    scenario: Callable[[LoopbackServer], Awaitable[Any]],
    *,
    host: str = "127.0.0.1",
) -> Any:
    return asyncio.run(run_loopback_app(app, scenario, host=host))


def _bound_port(site: web.TCPSite) -> int:
    server = getattr(site, "_server", None)
    sockets = getattr(server, "sockets", None)
    if not sockets:
        raise RuntimeError("loopback server did not expose a bound socket")
    return int(sockets[0].getsockname()[1])


def _validate_loopback_host(host: str) -> None:
    if not _is_loopback_ip(host):
        raise ValueError(f"loopback server host must be a loopback IP address: {host}")


def _host_from_socket_address(address: Any) -> str:
    if isinstance(address, tuple) and address:
        return str(address[0])
    return ""


def _is_loopback_ip(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
