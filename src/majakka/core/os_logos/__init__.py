"""The logos of operating systems that core knows. README.md says where they are from.

Those of OS types from plugins come with the plugin: ``OSTypeSpec.logo``.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

# The start of the name of the OS, as /etc/os-release or Windows gives it.
_LOGOS = {
    "windows": "windows",
    "ubuntu": "ubuntu",
    "debian": "debian",
    "red hat": "redhat",
    "rocky": "rockylinux",
    "almalinux": "almalinux",
    "centos": "centos",
    "fedora": "fedora",
    "opensuse": "opensuse",
    "suse": "suse",
    "sles": "suse",
    "arch": "archlinux",
    "alpine": "alpinelinux",
    "raspbian": "raspberrypi",
    "linux mint": "linuxmint",
    "kali": "kalilinux",
    "nixos": "nixos",
    "linux": "linux",
}


def logo_for(os: str) -> str:
    """The shapes of the logo, on a 24x24 grid, or "" if core has none for this OS."""
    name = os.lower()
    return next((_read(file) for start, file in _LOGOS.items() if name.startswith(start)), "")


@cache
def _read(name: str) -> str:
    text = (Path(__file__).parent / f"{name}.svg").read_text(encoding="utf-8")
    found = re.search(r"<svg[^>]*>(.*)</svg>", text, re.DOTALL)
    assert found is not None
    return found[1]
