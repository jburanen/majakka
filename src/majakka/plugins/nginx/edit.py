"""Changes one thing in a file of nginx, and leaves the rest of it as it is, with its comments.

A server or location is named by where it is: "1" is the second server of a file, and "1.0" the
first location in that. Each change takes the text and returns the new one, so they can follow each
other. Who calls this first checks that the file is still the one that the user saw.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Sequence

from .conf import ConfError, Directive, parse, servers, word

INDENT = "    "
_SECRET = re.compile(
    r"authoriz|auth(?!_basic|or)|token|secret|passw|api.?key|cookie|credential|session", re.I
)
_NAMED = {
    "proxy_set_header",
    "add_header",
    "set",
    "fastcgi_param",
    "uwsgi_param",
    "grpc_set_header",
}
HIDDEN = "<hidden>"


def locations(block: Directive) -> list[Directive]:
    return [d for d in block.block if d.name == "location" and d.body >= 0]


def find(text: str, at: str) -> Directive:
    """Raises ValueError if it is not there."""
    parts = at.split(".")
    if not all(p.isdecimal() and len(p) < 6 for p in parts):
        raise ValueError("This is no longer there. Reload the page.")
    level = servers(parse(text))
    found = None
    for p in parts:
        if int(p) >= len(level):
            raise ValueError("This is no longer there. Reload the page.")
        found = level[int(p)]
        level = locations(found)
    assert found is not None
    return found


def _line(name: str, args: Sequence[str]) -> str:
    return " ".join([name, *(word(a) for a in args)]) + ";"


def _indent(text: str, at: int) -> str:
    start = text.rfind("\n", 0, at) + 1
    return text[start : start + len(text[start:at]) - len(text[start:at].lstrip())]


def _inner(text: str, block: Directive) -> str:
    """How far what is in a block is indented."""
    for d in block.block:
        if "\n" in text[block.body : d.start]:
            return _indent(text, d.start)
    return _indent(text, block.start) + INDENT


def _cut(text: str, d: Directive) -> tuple[int, int]:
    """All of its line, if there is nothing else on it but a remark of Majakka."""
    start = text.rfind("\n", 0, d.start) + 1
    end = text.find("\n", d.end)
    end = len(text) if end < 0 else end + 1
    alone = not text[start : d.start].strip()
    return (
        (start, end)
        if alone and text[d.end : end].strip() in ("", "# from Majakka")
        else (
            d.start,
            d.end,
        )
    )


def _splice(text: str, changes: Iterable[tuple[int, int, str]]) -> str:
    for start, end, new in sorted(changes, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def insert(text: str, at: str, lines: Sequence[str]) -> str:
    """Directives at the end of those that are there, but before the blocks."""
    if not lines:
        return text
    block = find(text, at)
    pad = _inner(text, block)
    plain = [d for d in block.block if d.body < 0]
    new = "".join(f"\n{pad}{x}" for x in lines)
    where = plain[-1].end if plain else block.body
    rest = text[where : text.find("\n", where) if "\n" in text[where:] else len(text)]
    if not rest.strip() or rest.lstrip().startswith("#"):
        where += len(rest)
    else:  # what comes next is not on the same line: the last of these can end with a comment
        after = text[where:].lstrip(" \t")
        return f"{text[:where]}{new}\n{_indent(text, block.start)}{after}"
    return text[:where] + new + text[where:]


def remove(text: str, at: str, which: Callable[[Directive], bool]) -> str:
    return _splice(text, [(*_cut(text, d), "") for d in find(text, at).block if which(d)])


def put(text: str, at: str, name: str, values: Sequence[Sequence[str]]) -> str:
    """This directive with these values, once for each, in place of what it has now."""
    old = [d for d in find(text, at).block if d.name == name and d.body < 0]
    if [d.args for d in old] == [list(v) for v in values]:
        return text
    if not old:
        return insert(text, at, [_line(name, v) for v in values])
    if not values:
        return remove(text, at, lambda d: d.name == name and d.body < 0)
    changes = [(d.start, d.end, _line(name, v)) for d, v in zip(old, values, strict=False)]
    changes += [(*_cut(text, d), "") for d in old[len(values) :]]
    if more := values[len(old) :]:
        pad, where = _indent(text, old[-1].start), old[-1].end
        end = text.find("\n", where)
        rest = text[where : end if end >= 0 else len(text)]
        if rest.lstrip().startswith("#"):  # a comment stays with what it is about
            where += len(rest)
        changes.append((where, where, "".join(f"\n{pad}{_line(name, v)}" for v in more)))
    return _splice(text, changes)


def put_args(text: str, at: str, args: Sequence[str]) -> str:
    """What a location is for."""
    d = find(text, at)
    if d.args == list(args):
        return text
    return text[: d.spans[0][0]] + " ".join(word(a) for a in args) + text[d.spans[-1][1] :]


def remove_block(text: str, at: str) -> str:
    start, end = _cut(text, find(text, at))
    return text[:start] + text[end:]


def _render(lines: Sequence[str], pad: str) -> str:
    return "".join(f"{pad}{x}\n" if x else "\n" for x in lines)


def add_location(text: str, at: str, args: Sequence[str], lines: Sequence[str] = ()) -> str:
    """After what is in the server or location now."""
    block = find(text, at)
    pad, end = _inner(text, block), block.end - 1
    new = [f"location {' '.join(word(a) for a in args)} {{", *(INDENT + x for x in lines), "}"]
    start = text.rfind("\n", 0, end) + 1
    if not text[start:end].strip():
        return text[:start] + _render(new, pad) + text[start:]
    return text[:end].rstrip() + "\n" + _render(new, pad) + _indent(text, block.start) + text[end:]


def add_server(text: str, lines: Sequence[str], before: str = "") -> str:
    """After the last server, or before one."""
    found = servers(parse(text))
    if before:
        at = find(text, before).start
        pad = _indent(text, at)
        new = _render(["server {", *(INDENT + x for x in lines), "}"], pad)
        return text[:at] + new.removeprefix(pad) + "\n" + pad + text[at:]
    pad = _indent(text, found[-1].start) if found else ""
    new = _render(["server {", *(INDENT + x for x in lines), "}"], pad)
    if not found:
        return text.rstrip("\n") + "\n\n" + new
    end = found[-1].end
    return text[:end] + "\n\n" + new.rstrip("\n") + text[end:]


# ---------------------------------------------------------------- showing it
def _hide(d: Directive) -> list[tuple[int, int]]:
    """Where its secrets are."""
    found = []
    if d.name in _NAMED and len(d.args) > 1 and _SECRET.search(d.args[0]):
        found = [s for a, s in zip(d.args[1:], d.spans[1:], strict=True) if not a.startswith("$")]
    elif d.name == "secure_link_secret":
        found = list(d.spans)
    elif d.name == "if" and _SECRET.search(" ".join(d.args)):
        plain = [(a, s) for a, s in zip(d.args, d.spans, strict=True) if "$" not in a]
        found = [s for a, s in plain if a.strip("()!~*=")]
    return found


def _every(block: Iterable[Directive]) -> Iterable[Directive]:
    for d in block:
        yield d
        yield from _every(d.block)


def shown(text: str) -> str:
    """The file without what looks like a secret. That goes by names, so it can miss some."""
    try:
        hide = [(*s, HIDDEN) for d in _every(parse(text)) for s in _hide(d)]
        text = _splice(text, hide)
    except ConfError:  # hide the rest of each line that names one
        rest = re.compile(rf"((?:{_SECRET.pattern})[^\s;]*).*$", re.I | re.M)
        text = rest.sub(rf"\1 {HIDDEN}", text)
    # What was turned off with a "#".
    line = re.compile(rf"(#.*?\S*(?:{_SECRET.pattern})\S*\s+)(?!\$|{HIDDEN})\S.*$", re.I | re.M)
    text = line.sub(rf"\1{HIDDEN}", text)
    return re.sub(r"//[^/@\s:]*:[^/@\s]*@", f"//{HIDDEN}@", text)


def value(d: Directive) -> str:
    """Its arguments, without secrets."""
    line = d.name + "".join(f" {word(a)}" for a in d.args)
    said = shown(line + (" { }" if d.body >= 0 else ";"))
    return said.removesuffix(" { }" if d.body >= 0 else ";")[len(d.name) :].strip()
