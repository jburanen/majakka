"""Which commit this Majakka was built from, for the sidebar."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path

_SHA = re.compile(r"([0-9a-f]{7,40})(-dirty)?")


@dataclass(frozen=True)
class Commit:
    sha: str
    dirty: bool  # built with changes that were not committed yet

    @property
    def short(self) -> str:
        return self.sha[:7]


@cache
def build_commit() -> Commit | None:
    """From MAJAKKA_COMMIT, which the Docker image has from its build, such as "1a2b3c4" or
    "1a2b3c4-dirty"; or else from git, when running from a checkout. None if neither knows."""
    given = os.environ.get("MAJAKKA_COMMIT", "").strip().lower()
    if not given:
        given = _from_git()
    found = _SHA.fullmatch(given)
    return Commit(found[1], bool(found[2])) if found else None


def _from_git() -> str:
    here = Path(__file__).resolve().parent
    if not any((p / ".git").exists() for p in here.parents):
        return ""
    try:
        sha = _git(here, "rev-parse", "HEAD")
        changed = _git(here, "status", "--porcelain", "--untracked-files=no")
    except (OSError, subprocess.SubprocessError):
        return ""
    return sha + ("-dirty" if changed else "")


def _git(here: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603 - fixed arguments
        ["git", *args],  # noqa: S607 - git from the PATH
        cwd=here,
        capture_output=True,
        text=True,
        timeout=5,
        check=True,
    )
    return done.stdout.strip()
