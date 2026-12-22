"""Shared by the Claude Code hooks: finding the project and ruff."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

PROJECT = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path(__file__).resolve().parents[2])


def ruff() -> list[str] | None:
    """The command that runs ruff: from the project's .venv, the PATH, or this Python."""
    for exe in (PROJECT / ".venv" / "bin" / "ruff", PROJECT / ".venv" / "Scripts" / "ruff.exe"):
        if exe.is_file():
            return [str(exe)]
    found = shutil.which("ruff")
    if found:
        return [found]
    probe = subprocess.run(
        [sys.executable, "-m", "ruff", "--version"], capture_output=True, check=False
    )
    if probe.returncode == 0:
        return [sys.executable, "-m", "ruff"]
    return None


def pre_commit() -> list[str] | None:
    """The command that runs pre-commit, if it is installed."""
    found = shutil.which("pre-commit")
    if found:
        return [found]
    probe = subprocess.run(
        [sys.executable, "-m", "pre_commit", "--version"], capture_output=True, check=False
    )
    if probe.returncode == 0:
        return [sys.executable, "-m", "pre_commit"]
    return None
