"""Claude Code PostToolUse hook: fixes and formats each Python file Claude edits with ruff,
and tells Claude about any problem that ruff cannot fix by itself.

It uses ruff from the project's .venv or the PATH, or else the ruff of the pre-commit hooks,
so that it is the same version as CI. Without either it says once per session how to
install them, and never blocks an edit.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import PROJECT, pre_commit, ruff

SUFFIXES = {".py", ".pyi"}


def _say(**output: object) -> None:
    print(json.dumps(output))


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=PROJECT, capture_output=True, text=True, encoding="utf-8", check=False
    )


def _with_ruff(cmd: list[str], path: str) -> str:
    _run([*cmd, "check", "--fix", "--quiet", path])
    _run([*cmd, "format", "--quiet", path])
    left = _run([*cmd, "check", "--quiet", "--output-format", "concise", path])
    return left.stdout.strip() if left.returncode else ""


def _with_pre_commit(cmd: list[str], path: str) -> str:
    _run([*cmd, "run", "ruff", "--files", path])
    _run([*cmd, "run", "ruff-format", "--files", path])
    left = _run([*cmd, "run", "ruff", "--files", path])
    return left.stdout.strip() if left.returncode else ""


def _missing_once(session: str) -> None:
    marker = Path(tempfile.gettempdir()) / f"majakka-ruff-missing-{session or 'x'}"
    if marker.exists():
        return
    marker.touch()
    _say(
        hookSpecificOutput={
            "hookEventName": "PostToolUse",
            "additionalContext": (
                "The ruff hook of this project could not find ruff or pre-commit, so edited "
                "Python files were not linted. Tell the user, and suggest "
                '`pip install -e ".[dev]"` and `pre-commit install` in a virtual environment. '
                "Until then run `ruff check . && ruff format .` before committing."
            ),
        }
    )


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return
    path = (event.get("tool_input") or {}).get("file_path") or ""
    if Path(path).suffix not in SUFFIXES or not Path(path).is_file():
        return
    try:
        Path(path).resolve().relative_to(PROJECT.resolve())
    except ValueError:
        return  # not a file of this project
    if cmd := ruff():
        left = _with_ruff(cmd, path)
    elif cmd := pre_commit():
        left = _with_pre_commit(cmd, path)
    else:
        _missing_once(str(event.get("session_id", "")))
        return
    if left:
        _say(
            decision="block",
            reason=f"ruff fixed and formatted {path}, but these problems are left:\n{left}",
        )


if __name__ == "__main__":
    main()
