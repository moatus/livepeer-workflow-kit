"""Offline public platform URL matching owned by the platform package."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse


def platform_for_uri(uri: str) -> str | None:
    parsed = urlparse(str(uri).strip())
    if parsed.scheme not in {"http", "https"}:
        return None
    host = (parsed.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if _is_youtube(parsed, host):
        return "youtube"
    if _is_twitch(parsed, host):
        return "twitch"
    return None


def _is_youtube(parsed: Any, host: str) -> bool:
    path = parsed.path.strip("/")
    if host == "youtu.be":
        return bool(path)
    if host not in {"youtube.com", "music.youtube.com"}:
        return False
    if parsed.path == "/watch":
        return bool(parse_qs(parsed.query).get("v", [""])[0])
    return bool(path) and path.split("/", 1)[0] in {"shorts", "live", "embed"}


def _is_twitch(parsed: Any, host: str) -> bool:
    path = parsed.path.strip("/")
    if host == "clips.twitch.tv":
        return _is_slug_path(path)
    if host != "twitch.tv" or not path:
        return False
    parts = path.split("/")
    if len(parts) == 1:
        return _is_twitch_channel(parts[0])
    if len(parts) == 2 and parts[0].lower() == "videos":
        return parts[1].isdigit()
    if len(parts) == 3 and parts[1].lower() == "clip":
        return _is_twitch_channel(parts[0]) and _is_twitch_slug(parts[2])
    return False


_TWITCH_CHANNEL_RE = re.compile(r"^[A-Za-z0-9_]{1,25}$")
_TWITCH_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_TWITCH_RESERVED_PATHS = {
    "about",
    "clips",
    "directory",
    "downloads",
    "friends",
    "inventory",
    "jobs",
    "login",
    "p",
    "settings",
    "store",
    "subscriptions",
    "team",
    "teams",
    "turbo",
    "videos",
    "wallet",
}


def _is_twitch_channel(value: str) -> bool:
    return (
        bool(_TWITCH_CHANNEL_RE.match(value))
        and value.lower() not in _TWITCH_RESERVED_PATHS
    )


def _is_twitch_slug(value: str) -> bool:
    return bool(_TWITCH_SLUG_RE.match(value))


def _is_slug_path(path: str) -> bool:
    return "/" not in path and _is_twitch_slug(path)


__all__ = ["platform_for_uri"]
