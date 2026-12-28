"""Reads the configuration of nginx: its directives, and where in the text they are, so that one can
be added or removed while the rest of a file, with its comments and layout, stays as it is."""

from __future__ import annotations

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

    def all(self, name: str) -> list[Directive]:
        return [d for d in self.block if d.name == name]

    def first(self, name: str) -> str:
        """The first argument of this directive in the block, or an empty text."""
        return next((d.args[0] for d in self.all(name) if d.args), "")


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
            start, value = at, []
            at += 1
            while at < size and text[at] != char:
                if text[at] == "\\" and at + 1 < size:
                    at += 1
                value.append(text[at])
                at += 1
            if at >= size:
                raise ConfError("a quote is not closed")
            at += 1
            yield "word", "".join(value), start, at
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
            yield "word", text[start:at], start, min(at, size)


def parse(text: str) -> list[Directive]:
    """The directives of a file, each with those in its block. Raises ConfError."""
    top = Directive("", [], 0, 0)
    inside = [top]
    words: list[tuple[str, int]] = []
    for kind, value, start, end in _tokens(text):
        if kind == "word":
            words.append((value, start))
            continue
        if kind == "}":
            if words or len(inside) == 1:
                raise ConfError('a "}" is in the wrong place')
            inside.pop().end = end
            continue
        if not words:
            raise ConfError(f'a "{kind}" is in the wrong place')
        found = Directive(words[0][0], [w for w, _ in words[1:]], words[0][1], end)
        words = []
        inside[-1].block.append(found)
        if kind == "{":
            if "_by_lua" in found.name:
                raise ConfError("it has code in Lua")
            found.body = end
            inside.append(found)
    if words or len(inside) > 1:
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
