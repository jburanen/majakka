"""Versions: every functional change is numbered and described."""

from __future__ import annotations

import re
from pathlib import Path

from majakka import __version__


def test_changelog_describes_this_version() -> None:
    changelog = (Path(__file__).parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
    newest = re.search(r"^## \[([^\]]+)\]", changelog, re.MULTILINE)
    assert newest and newest[1] == __version__
