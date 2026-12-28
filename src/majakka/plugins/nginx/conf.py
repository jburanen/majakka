"""Reads the configuration of nginx: its directives, and where in the text they are, so that one can
be added or removed while the rest of a file, with its comments and layout, stays as it is."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field


class ConfError(ValueError):
    """Not a configuration that can be read."""


@dataclass(slots=True)
class Directive:
    name: str
    args: list[str]
    start: int  # of its name
    end: int  # after its ";" or "}"
    body: int = -1  # after its "{", or -1 without a block
    block: list[Directive] = field(default_factory=list)
    spans: list[tuple[int, int]] = field(default_factory=list)  # where each argument is

    def all(self, name: str) -> list[Directive]:
        return [d for d in self.block if d.name == name]

    def first(self, name: str) -> str:
        """The first argument of this directive in the block, or an empty text."""
        return next((d.args[0] for d in self.all(name) if d.args), "")


_ESCAPED = {'"': '"', "'": "'", "\\": "\\", "t": "\t", "r": "\r", "n": "\n"}


def _plain(text: str) -> str:
    """As nginx reads it: a backslash before anything else stays, such as in a pattern."""
    return re.sub(r"\\([\"'\\trn])", lambda m: _ESCAPED[m[1]], text)


def word(value: str) -> str:
    """An argument as it is written in a file: the other way round."""
    said = re.sub(r"\\(?=[\"'\\trn]|$)", r"\\\\", value)
    # A bracket is only a part of a word in ${name}.
    bare = re.sub(r"\$\{\w+\}", "", value)
    if value and not re.search(r"[\s;{}\"']|^#", bare):
        return said
    said = said.replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    return f'"{said}"'


def _tokens(text: str) -> Iterator[tuple[str, str, int, int]]:
    """Each as (kind, value, start, end): a "word", or one of ";", "{" and "}"."""
    at, size = 0, len(text)
    while at < size:
        char = text[at]
        if char.isspace():
            at += 1
        elif char == "#":
            end = text.find("\n", at)
            at = size if end < 0 else end
        elif char in ";{}":
            yield char, char, at, at + 1
            at += 1
        elif char in "\"'":
            start = at
            at += 1
            while at < size and text[at] != char:
                at += 2 if text[at] == "\\" else 1
            if at >= size:
                raise ConfError("a quote is not closed")
            at += 1
            yield "word", _plain(text[start + 1 : at - 1]), start, at
        else:
            start = at
            while at < size and not text[at].isspace() and text[at] not in ";{}":
                if text[at] == "\\":
                    at += 1
                elif text[at] == "$" and text[at + 1 : at + 2] == "{":  # ${name}
                    at = text.find("}", at)
                    if at < 0:
                        raise ConfError("a variable is not closed")
                at += 1
            yield "word", _plain(text[start:at]), start, min(at, size)


def words(text: str) -> list[str]:
    """The arguments that a user entered for one directive. Raises ConfError."""
    found = list(_tokens(text))
    if any(kind != "word" for kind, *_ in found) or "#" in re.sub(r"\S#", "", text):
        raise ConfError("a value cannot have ; { } or # outside of quotes")
    return [value for _, value, _, _ in found]


def parse(text: str) -> list[Directive]:
    """The directives of a file, each with those in its block. Raises ConfError."""
    top = Directive("", [], 0, 0)
    inside = [top]
    said: list[tuple[str, int, int]] = []
    for kind, value, start, end in _tokens(text):
        if kind == "word":
            said.append((value, start, end))
            continue
        if kind == "}":
            if said or len(inside) == 1:
                raise ConfError('a "}" is in the wrong place')
            inside.pop().end = end
            continue
        if not said:
            raise ConfError(f'a "{kind}" is in the wrong place')
        found = Directive(said[0][0], [w for w, _, _ in said[1:]], said[0][1], end)
        found.spans = [(a, b) for _, a, b in said[1:]]
        said = []
        inside[-1].block.append(found)
        if kind == "{":
            if "_by_lua" in found.name:
                raise ConfError("it has code in Lua")
            found.body = end
            inside.append(found)
    if said or len(inside) > 1:
        raise ConfError("it ends in the middle of a directive")
    return top.block


def servers(directives: list[Directive]) -> list[Directive]:
    """The server blocks for HTTP, of a file with sites or of nginx.conf itself."""
    found = []
    for d in directives:
        if d.name == "server" and d.body >= 0:
            found.append(d)
        elif d.name == "http":
            found += servers(d.block)
    return found
