"""A page with a title and some text, for a site that has nothing else yet. The API of Nginx UI
takes no HTML files, so the page is a part of the configuration of its site. That also makes it one
thing to turn on, off, or delete."""

from __future__ import annotations

import html
import re

from .conf import Directive, parse, servers, word

NAME = "@majakka_page"  # the location with the page
MAX_TITLE = 100
MAX_TEXT = 2000
# nginx reads an argument of up to 4096 bytes, with its quotes.
_MAX_BYTES = 3900
_STYLE = (
    ":root{color-scheme:light dark}body{display:grid;place-content:center;min-height:100vh;"
    "margin:0;padding:1.5rem;box-sizing:border-box;font:1.1rem/1.6 system-ui,sans-serif;"
    "text-align:center;background:#f6f8fa;color:#1f2328}main{max-width:36rem;"
    "overflow-wrap:anywhere}h1{line-height:1.2}"
    "@media(prefers-color-scheme:dark){body{background:#0f1720;color:#e6edf3}}"
)
_PAGE = re.compile(r"<main><h1>(.*?)</h1>(.*)</main>", re.DOTALL)


def _escape(text: str) -> str:
    """Also for nginx, where a $ starts a variable."""
    return html.escape(text, quote=False).replace("$", "&#36;").replace("\\", "&#92;")


def _html(title: str, text: str) -> str:
    said = "".join(
        f"<p>{'<br>'.join(_escape(line) for line in part.split(chr(10)))}</p>"
        for part in text.split("\n\n")
        if part
    )
    return (
        "<!doctype html><html><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width'><meta name=robots content=noindex>"
        f"<title>{_escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><main><h1>{_escape(title)}</h1>{said}</main></body></html>"
    )


def check_title(title: str) -> str:
    title = " ".join(title.split())
    if not title or len(title) > MAX_TITLE or not title.isprintable():
        raise ValueError(f"Enter a title of up to {MAX_TITLE} characters.")
    return title


def check_text(title: str, text: str) -> str:
    """Raises ValueError. The title counts too: together they have to fit."""
    lines = [" ".join(x.split()) for x in text.replace("\r\n", "\n").split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")
    if any(not x.isprintable() for x in lines):
        raise ValueError("The text has characters that cannot be shown.")
    if len(text) > MAX_TEXT or len(word(_html(title, text)).encode()) > _MAX_BYTES:
        raise ValueError("The text is too long for one page of nginx. Make it shorter.")
    return text


def lines(title: str, text: str) -> list[str]:
    """For the server of the site. A "return" answers before nginx looks at who gets in, so the
    page is in a location of its own, that only the other one leads to, after that."""
    return [
        "# The placeholder page of this site, which Majakka writes.",
        "location / {",
        f"    try_files /.majakka-placeholder {NAME};",
        "}",
        f"location {NAME} {{",
        "    types { }",
        '    default_type "text/html; charset=utf-8";',
        '    add_header Cache-Control "no-store";',
        f"    return 200 {word(_html(title, text))};",
        "}",
    ]


def _answers(conf: str) -> list[Directive]:
    """The "return" of the page, in each server that has it."""
    return [
        r
        for s in servers(parse(conf))
        for d in s.all("location")
        if d.args == [NAME]
        for r in d.all("return")
        if len(r.args) == 2
    ]


def read(conf: str) -> tuple[str, str] | None:
    """The title and the text, or None without a page, or if someone else changed its HTML."""
    found = _answers(conf)
    page = _PAGE.search(found[0].args[1]) if found else None
    if page is None:
        return None
    parts = re.findall(r"<p>(.*?)</p>", page[2], re.DOTALL)
    title = html.unescape(page[1])
    text = "\n\n".join(html.unescape(p.replace("<br>", "\n")) for p in parts)
    return (title, text) if _html(title, text) == found[0].args[1] else None


def change(conf: str, title: str, text: str) -> str:
    """With another title and text, in every server of the site. Raises ValueError."""
    if read(conf) is None:
        raise ValueError("This site has no placeholder page that Majakka can change.")
    new = word(_html(title, text))
    for r in reversed(_answers(conf)):
        start, end = r.spans[1]
        conf = conf[:start] + new + conf[end:]
    return conf
