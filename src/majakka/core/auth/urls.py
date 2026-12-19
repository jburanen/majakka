"""Parsing the web addresses an admin types in."""

from __future__ import annotations

import re

_ORIGIN = re.compile(
    r"^(?:(https?)://)?([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?|\[[0-9a-f:]+\])(?::(\d{1,5}))?/?$",
    re.IGNORECASE,
)
_DEFAULT_PORTS = {"http": 80, "https": 443}


def parse_origin(text: str) -> str | None:
    """``scheme://host[:port]`` from ``host``, ``host:port`` or a URL without a
    path; https is assumed. Written the way browsers do (lower case, no default
    port). None if it is anything else."""
    m = _ORIGIN.match(text.strip())
    if m is None:
        return None
    scheme = (m.group(1) or "https").lower()
    port = int(m.group(3)) if m.group(3) else None
    if port is not None and not 0 < port < 65536:
        return None
    suffix = f":{port}" if port and port != _DEFAULT_PORTS[scheme] else ""
    return f"{scheme}://{m.group(2).lower()}{suffix}"
