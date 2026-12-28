"""An env file, such as the .env next to a compose file: KEY=value lines, comments and blank lines.

A change rewrites only the line of that variable, so comments and order stay as they were.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from .compose import ComposeError, check_env

MAX_SIZE = 256 * 1024
_LINE = re.compile(r"^\s*(?:export\s+)?(?P<key>[A-Za-z_][A-Za-z0-9_.]*)\s*=(?P<value>.*)$")
# Names of variables whose values are not shown on the page.
_SECRET = re.compile(r"PASS|SECRET|TOKEN|KEY|CREDENTIAL|PRIVATE|AUTH|SALT|COOKIE", re.IGNORECASE)


def is_secret(key: str) -> bool:
    return bool(_SECRET.search(key))


_SETTING = re.compile(
    r"""^(?P<head>\s*(?:-\s*)?["']?(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)["']?\s*[:=]\s*)(?P<value>\S.*)$"""
)
_REFERENCE = re.compile(r"""^["']?\$\{?[A-Za-z_][A-Za-z0-9_]*(?:[:?+-][^}]*)?\}?["']?$""")
HIDDEN = "••••••••"


def is_reference(value: str) -> bool:
    """It only names a variable, such as ${DB_PASSWORD}."""
    return bool(_REFERENCE.match(value.strip()))


def mask_secrets(text: str, values: Iterable[str] = ()) -> str:
    """A file to show on a page: the values of settings whose names look like secrets hidden,
    unless they only name a variable, and anywhere else these ``values``, such as of secret
    variables in .env, which compose puts in the file when it resolves it."""
    lines = []
    for line in text.splitlines():
        match = _SETTING.match(line)
        if match and is_secret(match["key"]) and not _REFERENCE.match(match["value"].strip()):
            line = match["head"] + HIDDEN
        lines.append(line)
    out = "\n".join(lines)
    for value in sorted({v for v in values if len(v) >= 4}, key=len, reverse=True):
        out = out.replace(value, HIDDEN)
    return out


_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def names_in(text: str) -> set[str]:
    """The variables that a compose file uses, but not in comments."""
    found: set[str] = set()
    for line in text.splitlines():
        if not line.lstrip().startswith("#"):
            found.update(re.findall(r"(?<!\$)\$\{?([A-Za-z_][A-Za-z0-9_]*)", line))
    return found


def interpolate(text: str, values: dict[str, str]) -> tuple[str, list[str]]:
    """The file with its variables filled in, as compose does, but with its comments and layout:
    $VAR, ${VAR}, ${VAR:-default}, ${VAR-default}, ${VAR:?error}, ${VAR:+other} and $$ for a
    $. Also the variables that are not set and have no default: they stay as they are written,
    where compose uses an empty value."""
    missing: list[str] = []

    def fill(s: str) -> str:
        out, i = [], 0
        while i < len(s):
            if s[i] != "$" or i + 1 == len(s):
                out.append(s[i])
                i += 1
            elif s[i + 1] == "$":
                out.append("$")
                i += 2
            elif s[i + 1] == "{":
                depth, j = 1, i + 2
                while j < len(s) and depth:
                    depth += {"{": 1, "}": -1}.get(s[j], 0)
                    j += 1
                if depth:  # not closed
                    out.append(s[i:])
                    break
                out.append(_braced(s[i + 2 : j - 1], s[i:j]))
                i = j
            elif match := _NAME.match(s, i + 1):
                name = match[0]
                out.append(values[name] if name in values else _missing(name, s[i : match.end()]))
                i = match.end()
            else:
                out.append("$")
                i += 1
        return "".join(out)

    def _missing(name: str, written: str) -> str:
        if name not in missing:
            missing.append(name)
        return written

    def _braced(inner: str, written: str) -> str:
        match = _NAME.match(inner)
        if not match:
            return written
        name, rest = match[0], inner[match.end() :]
        value = values.get(name)
        if not rest:
            return value if value is not None else _missing(name, written)
        colon = rest.startswith(":")
        op, word = rest[1 if colon else 0 : 2 if colon else 1], rest[2 if colon else 1 :]
        empty = value is None or (colon and value == "")
        if op == "-":
            return fill(word) if empty else str(value)
        if op == "+":
            return "" if empty else fill(word)
        if op == "?":
            return _missing(name, written) if empty else str(value)
        return written

    lines = [line if line.lstrip().startswith("#") else fill(line) for line in text.split("\n")]
    return "\n".join(lines), missing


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
