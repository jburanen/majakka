"""An env file, such as the .env next to a compose file: KEY=value lines, comments and blank lines.

A change rewrites only the line of that variable, so comments and order stay as they were.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .compose import ComposeError, check_env

MAX_SIZE = 256 * 1024
_LINE = re.compile(r"^\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_.]*)\s*=(?P<value>.*)$")
# Names of variables whose values are not shown on the page.
_SECRET = re.compile(r"PASS|SECRET|TOKEN|KEY|CREDENTIAL|PRIVATE|AUTH|SALT|COOKIE", re.IGNORECASE)


def is_secret(key: str) -> bool:
    return bool(_SECRET.search(key))


def masked(key: str, value: str | None) -> str:
    """The value as the page shows it: hidden for variables that look like secrets."""
    if value is None:
        return ""
    return "•" * min(len(value), 12) if value and is_secret(key) else value


@dataclass(slots=True)
class Variable:
    key: str
    value: str
    line: int  # from 0


def _unquote(raw: str) -> str:
    raw = raw.strip()
    if raw[:1] == "'":  # literal up to the next single quote; a comment may follow
        end = raw.find("'", 1)
        return raw[1:end] if end > 0 else raw[1:]
    if raw[:1] == '"':
        match = re.match(r'"((?:[^"\\]|\\.)*)"', raw)
        inner = match[1] if match else raw[1:]
        return re.sub(r"\\(.)", r"\1", inner)
    # An unquoted value ends at " #", as compose reads it.
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def _quote(value: str) -> str:
    if value and re.fullmatch(r"[A-Za-z0-9_./:@+,-]*", value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


class EnvFile:
    def __init__(self, text: str) -> None:
        if len(text.encode()) > MAX_SIZE:
            raise ComposeError(f"The file is larger than {MAX_SIZE // 1024} KiB.")
        self.lines = text.splitlines()
        self._newline = not text or text.endswith("\n")

    @property
    def variables(self) -> list[Variable]:
        found: dict[str, Variable] = {}
        for i, line in enumerate(self.lines):
            if match := _LINE.match(line):
                found[match["key"]] = Variable(match["key"], _unquote(match["value"]), i)
        return list(found.values())  # the last one counts, as for compose

    def get(self, key: str) -> str | None:
        return next((v.value for v in self.variables if v.key == key), None)

    def set(self, key: str, value: str) -> None:
        key, value = check_env(key, value)
        line = f"{key}={_quote(value)}"
        for v in self.variables:
            if v.key == key:
                self.lines[v.line] = line
                return
        self.lines.append(line)

    def remove(self, key: str) -> None:
        if self.get(key) is None:
            raise ComposeError(f"There is no variable {key[:80]!r} in the file. Reload the page.")
        # Every line that sets it, or it would come back from an earlier one.
        self.lines = [
            line for line in self.lines if not ((m := _LINE.match(line)) and m["key"] == key)
        ]

    def dump(self) -> str:
        text = "\n".join(self.lines)
        return f"{text}\n" if text and self._newline else text
