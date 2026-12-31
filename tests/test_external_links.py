"""Links to other sites: they open in a new tab, and CSS gives them their icon."""

from __future__ import annotations

import re
from pathlib import Path

import majakka.web

WEB = Path(majakka.web.__file__).parent


def test_links_to_other_sites_open_in_a_new_tab() -> None:
    for path in (WEB / "templates").rglob("*.html"):
        for link in re.findall(r'<a\b[^>]*href="https?://[^>]*>', path.read_text("utf-8")):
            assert 'target="_blank"' in link and "noopener" in link, f"{path.name}: {link}"


def test_links_with_only_an_icon_have_a_label() -> None:
    """Without one, they would get the icon of links to other sites too."""
    only_icon = r'<a\b([^>]*target="_blank"[^>]*)>\{\{ (?:link_)?icon\([^)]*\) \}\}</a>'
    for path in (WEB / "templates").rglob("*.html"):
        for attributes in re.findall(only_icon, path.read_text("utf-8")):
            assert "aria-label" in attributes or "aria-hidden" in attributes, path.name
