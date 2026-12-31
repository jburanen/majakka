"""The tooling for contributors stays consistent."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_pre_commit_runs_the_same_ruff_as_ci() -> None:
    pinned = re.search(r'"ruff==([\d.]+)"', (ROOT / "pyproject.toml").read_text())
    hook = re.search(
        r"ruff-pre-commit\s+rev:\s*v([\d.]+)", (ROOT / ".pre-commit-config.yaml").read_text()
    )
    assert pinned and hook, "pin ruff exactly in pyproject.toml and .pre-commit-config.yaml"
    assert pinned[1] == hook[1], "update both: pyproject.toml and .pre-commit-config.yaml"


def test_the_claude_hooks_exist() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
    for groups in settings["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                name = hook["command"].split()[-1]
                assert (ROOT / "scripts" / "claude_hooks" / f"{name}.py").is_file(), name


def test_every_plugin_has_a_label() -> None:
    labels = yaml.safe_load((ROOT / ".github" / "labeler.yml").read_text(encoding="utf-8"))
    folders = [p.parent for p in (ROOT / "src" / "majakka" / "plugins").glob("*/__init__.py")]
    assert labels == {
        f"plugin:{folder.name}": [
            {"changed-files": [{"any-glob-to-any-file": f"src/majakka/plugins/{folder.name}/**"}]}
        ]
        for folder in folders
    }, "give each plugin folder a label in .github/labeler.yml"
