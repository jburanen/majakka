"""The documentation keeps up with the code: links, examples, and what the plugin API has."""

from __future__ import annotations

import ast
import dataclasses
import re
import textwrap
from pathlib import Path

import pytest
from pydantic import BaseModel

from majakka.core import plugins as api
from majakka.core.plugins import Plugin, PluginContext, PluginManifest

REPO = Path(__file__).parents[1]
GUIDE = (REPO / "docs" / "plugins.md").read_text(encoding="utf-8")
FENCED = re.compile(r"^( *)```(\w*)\n(.*?)^\1```", re.MULTILINE | re.DOTALL)
PAGES = [
    *REPO.glob("*.md"),
    *(REPO / "docs").glob("*.md"),
    *(REPO / "examples").rglob("README.md"),
    *(REPO / "src").rglob("README.md"),
]


def headings(page: Path, level: str = "#+") -> list[str]:
    text = FENCED.sub("", page.read_text(encoding="utf-8"))
    return re.findall(rf"^{level} (.+)$", text, re.MULTILINE)


def anchor(heading: str) -> str:
    """As GitHub makes them."""
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.relative_to(REPO).as_posix())
def test_links_go_somewhere(page: Path) -> None:
    for link in re.findall(r"\]\(([^)\s]+)\)", FENCED.sub("", page.read_text(encoding="utf-8"))):
        if re.match(r"[a-z]+:", link):
            continue
        path, _, part = link.partition("#")
        there = (page.parent / path).resolve() if path else page
        assert there.exists(), link
        if part and there.suffix == ".md":
            assert part in {anchor(h) for h in headings(there)}, link


def test_the_guide_lists_every_section() -> None:
    contents = GUIDE.partition("\n## ")[0]
    for heading in headings(REPO / "docs" / "plugins.md", "##"):
        assert f"(#{anchor(heading)})" in contents, heading


def test_examples_in_the_guide_are_right() -> None:
    for _, language, code in FENCED.findall(GUIDE):
        if language != "python":
            continue
        for node in ast.walk(ast.parse(textwrap.dedent(code))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            model = getattr(api, node.func.id, None)
            if isinstance(model, type) and issubclass(model, BaseModel):
                given = {k.arg for k in node.keywords if k.arg}
                assert given <= model.model_fields.keys(), (node.func.id, code)


def test_the_guide_has_all_of_the_plugin_api() -> None:
    def said(name: str) -> bool:
        return re.search(rf"\b{re.escape(name)}\b", GUIDE) is not None

    unused = {"config_schema"}
    assert not [n for n in PluginManifest.model_fields if n not in unused and not said(n)]
    assert not [n for n in vars(Plugin) if not n.startswith("_") and not said(n)]
    assert not [f.name for f in dataclasses.fields(PluginContext) if not said(f"ctx.{f.name}")]
