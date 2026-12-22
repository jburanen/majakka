"""Claude Code SessionStart hook: tells Claude what is missing from this clone's setup for
contributing (the pre-commit hooks, ruff, the blocklist), so it can tell the user. It says
nothing when everything is in place."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from common import PROJECT, pre_commit, ruff


def _hook_installed() -> bool:
    found = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks/pre-commit"],
        cwd=PROJECT,
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode:
        return True  # not a git checkout: nothing to say
    return (PROJECT / found.stdout.strip()).is_file()


def main() -> None:
    missing = []
    if not _hook_installed():
        missing.append(
            "The git pre-commit hooks are not installed in this clone, so commits are not "
            "checked for secrets, private names or ruff problems. Before the first commit, "
            "tell the user and offer to run `pre-commit install`"
            + (' (after `pip install -e ".[dev]"`).' if pre_commit() is None else ".")
        )
    if ruff() is None and pre_commit() is None:
        missing.append(
            'ruff is not installed: suggest `pip install -e ".[dev]"` in a virtual '
            "environment, which brings ruff, mypy, pytest and pre-commit."
        )
    if not (PROJECT / ".git-blocklist").is_file():
        missing.append(
            "There is no .git-blocklist, so the private-string hook cannot stop private "
            "hostnames or addresses. Suggest copying .git-blocklist.example to .git-blocklist "
            "and listing them. Do not read or print that file."
        )
    if missing:
        text = "Setup of this clone for contributing to Majakka:\n- " + "\n- ".join(missing)
        print(
            json.dumps(
                {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
            )
        )


if __name__ == "__main__":
    main()
