#!/usr/bin/env python3
"""Pre-commit guard: keep environment-specific data out of the repository.

Two checks run against every staged file:

1. Forbidden files: real config, env files, keys, and inventories may never be
   committed, even if someone force-adds them past .gitignore.
2. Private strings: every non-comment line of the *untracked* `.git-blocklist`
   file is treated as a case-insensitive literal (or `re:<regex>`) that must
   not appear in any committed file. Put dev hostnames, lab IPs/subnets,
   domain names, and usernames there.

`.git-blocklist` is git-ignored by design: the list of things you want to
hide must itself never be committed. See `.git-blocklist.example`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BLOCKLIST = REPO_ROOT / ".git-blocklist"

FORBIDDEN_FILE_PATTERNS = [
    r"(^|/)\.env$",
    r"(^|/)\.env\.(?!example$)[^/]+$",
    r"(^|/)secrets/(?!README\.md$)",
    r"\.(pem|key|p12|pfx|kdbx|ppk)$",
    r"(^|/)id_(rsa|ed25519|ecdsa)",
    r"(^|/)config/(?!.*\.example\.)[^/]+\.(ya?ml|toml)$",
    r"\.local(\.[^/]+)?$",
    r"(^|/)\.git-blocklist$",
    r"(^|/)deploy/dev-host\.env$",
    r"(^|/)(docker-)?compose(\.override)?\.ya?ml$",
]

# Files allowed to mention forbidden *patterns* (this script, docs, ignore files).
SELF_EXEMPT = {
    "scripts/check_private_strings.py",
    ".git-blocklist.example",
}


def load_blocklist() -> list[re.Pattern[str]]:
    if not BLOCKLIST.exists():
        return []
    patterns: list[re.Pattern[str]] = []
    for raw in BLOCKLIST.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("re:"):
            patterns.append(re.compile(line[3:], re.IGNORECASE))
        else:
            patterns.append(re.compile(re.escape(line), re.IGNORECASE))
    return patterns


def main(argv: list[str]) -> int:
    failures: list[str] = []
    blocklist = load_blocklist()
    if not BLOCKLIST.exists():
        print(
            "warning: .git-blocklist not found; private-string scan skipped. "
            "Copy .git-blocklist.example to .git-blocklist and fill it in.",
            file=sys.stderr,
        )

    for name in argv:
        rel = Path(name).as_posix()
        for pat in FORBIDDEN_FILE_PATTERNS:
            if re.search(pat, rel):
                failures.append(f"{rel}: forbidden file type/location (matches {pat!r})")
                break

        if rel in SELF_EXEMPT or not blocklist:
            continue
        path = REPO_ROOT / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for pat in blocklist:
                if pat.search(line):
                    # Never echo the matched value itself into CI/terminal logs.
                    failures.append(f"{rel}:{lineno}: contains a blocklisted private string")
                    break

    if failures:
        print("Private data guard FAILED:", file=sys.stderr)
        for f in failures:
            print(f"  - {f}", file=sys.stderr)
        print(
            "\nMove environment-specific values into .env / config/*.yaml (untracked) "
            "or use placeholders like example.lan / 192.0.2.x.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
