"""Parts of a configuration that any server or location can use: each is a file of its own, which
they include. A change to it counts for all of them at once.

A kind of component is one ``Kind`` in KINDS. The rest of the plugin takes everything from there:
the forms, the files, the choices on the pages of servers and locations, and what is replaced there.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from majakka.core.plugins import FieldType, InputField

from .conf import Directive, word

ACCESS = "access"
CODES = {
    "301": "301: moved for good",
    "302": "302: moved for now",
    "307": "307: for now, and a form is sent again",
    "308": "308: for good, and a form is sent again",
}
_TO = re.compile(r"https?://(?:\$host|[A-Za-z0-9.\[\]:-]+)(?:/[A-Za-z0-9._~:/?#\[\]@!&()*+,=%-]*)?")


class _Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Redirect(_Spec):
    to: str
    code: str = "301"
    keep_path: bool = True


class BodySize(_Spec):
    size: int = 1  # MB; 0: no limit


class Headers(_Spec):
    hsts: int = 0  # days
    nosniff: bool = True
    frames: Literal["", "SAMEORIGIN", "DENY"] = "SAMEORIGIN"
    referrer: Literal["", "strict-origin-when-cross-origin", "same-origin", "no-referrer"] = ""


class Proxy(_Spec):
    websockets: bool = True
    pass_login: bool = True
    timeout: int = 60
    buffering: bool = True


@dataclass(frozen=True, slots=True)
class Kind:
    id: str  # also the folder of its files
    title: str
    what: str  # it does, for the user
    # Whether a directive in a server or location does the same: the component comes in its place.
    owns: Callable[[Directive], bool]
    spec: type[BaseModel] | None = None  # None: it has pages of its own
    fields: Callable[[Any], list[InputField]] = lambda _: []
    check: Callable[[dict[str, str]], BaseModel] | None = None
    lines: Callable[[Any], list[str]] = lambda _: []
    says: Callable[[Any], str] = lambda _: ""


def _named(*names: str) -> Callable[[Directive], bool]:
    return lambda d: d.name in names and d.body < 0


def number(value: str, name: str, least: int, most: int) -> int:
    if not value.strip().isdecimal() or not least <= int(value) <= most:
        raise ValueError(f"{name}: a number from {least} to {most}.")
    return int(value)


def _yes(given: dict[str, str], name: str) -> bool:
    return given.get(name) == "true"


# ---------------------------------------------------------------- redirects
def check_to(value: str) -> str:
    value = value.strip()
    if not _TO.fullmatch(value) or len(value) > 1000:
        raise ValueError("Send to: an address such as https://www.example.com or https://$host.")
    return value


def check_code(value: str) -> str:
    if value not in CODES:
        raise ValueError("Choose the kind of redirect.")
    return value


def redirect_args(to: str, code: str, keep_path: bool) -> list[str]:
    return [code, to.rstrip("/") + "$request_uri" if keep_path else to]


def is_redirect(d: Directive) -> bool:
    """A "return" that sends the visitor on, and does not only answer."""
    return d.name == "return" and (len(d.args) == 1) != (d.args[:1] and d.args[0] in CODES)


def redirect_fields(now: Redirect | None) -> list[InputField]:
    return [
        InputField(
            name="to",
            label="Send to",
            required=True,
            placeholder="https://www.example.com",
            help="$host is the name that the visitor asked for.",
            default=now.to if now else None,
        ),
        InputField(
            name="code",
            label="Kind of redirect",
            type=FieldType.SELECT,
            choices=CODES,
            default=now.code if now else "301",
        ),
        InputField(
            name="keep_path",
            label="Keep the path and the query of the visitor",
            type=FieldType.BOOL,
            default=now.keep_path if now else True,
        ),
    ]


def check_redirect(given: dict[str, str]) -> Redirect:
    return Redirect(
        to=check_to(given.get("to", "")),
        code=check_code(given.get("code", "")),
        keep_path=_yes(given, "keep_path"),
    )


def read_redirect(d: Directive) -> Redirect:
    code, to = d.args if len(d.args) > 1 else ("302", d.args[0])
    keep = to.endswith("$request_uri")
    return Redirect(to=to.removesuffix("$request_uri"), code=code, keep_path=keep)


# ---------------------------------------------------------------- the others
def _body_fields(now: BodySize | None) -> list[InputField]:
    return [
        InputField(
            name="size",
            label="Largest request (MB)",
            type=FieldType.NUMBER,
            min=0,
            max=100_000,
            required=True,
            help="Such as an upload. 0 for no limit.",
            default=now.size if now else 1,
        )
    ]


def _header_fields(now: Headers | None) -> list[InputField]:
    now = now or Headers()
    return [
        InputField(
            name="hsts",
            label="Only HTTPS from now on (days)",
            type=FieldType.NUMBER,
            min=0,
            max=730,
            help="Browsers then refuse HTTP for so long (HSTS). 0 to leave it out.",
            default=now.hsts,
        ),
        InputField(
            name="frames",
            label="Show it in a frame",
            type=FieldType.SELECT,
            choices={"": "Not set", "SAMEORIGIN": "Only on the same site", "DENY": "Never"},
            default=now.frames,
        ),
        InputField(
            name="referrer",
            label="Tell other sites where a visitor comes from",
            type=FieldType.SELECT,
            choices={
                "": "Not set",
                "strict-origin-when-cross-origin": "Only the name of the site",
                "same-origin": "Only the same site",
                "no-referrer": "Never",
            },
            default=now.referrer,
        ),
        InputField(
            name="nosniff",
            label="Browsers do not guess the type of a file",
            type=FieldType.BOOL,
            default=now.nosniff,
        ),
    ]


def _header_lines(h: Headers) -> list[str]:
    found = {
        "Strict-Transport-Security": f"max-age={h.hsts * 86400}" if h.hsts else "",
        "X-Content-Type-Options": "nosniff" if h.nosniff else "",
        "X-Frame-Options": h.frames,
        "Referrer-Policy": h.referrer,
    }
    lines = [f'add_header {name} "{value}" always;' for name, value in found.items() if value]
    if not lines:
        raise ValueError("Choose at least one header.")
    return lines


def _proxy_fields(now: Proxy | None) -> list[InputField]:
    now = now or Proxy()
    return [
        InputField(
            name="timeout",
            label="Wait for an answer (seconds)",
            type=FieldType.NUMBER,
            min=1,
            max=86_400,
            default=now.timeout,
        ),
        InputField(
            name="websockets", label="WebSockets", type=FieldType.BOOL, default=now.websockets
        ),
        InputField(
            name="pass_login",
            label="Send sign-ins on to the server",
            type=FieldType.BOOL,
            default=now.pass_login,
        ),
        InputField(
            name="buffering",
            label="Collect answers before sending them on",
            type=FieldType.BOOL,
            default=now.buffering,
        ),
    ]


def _proxy_lines(p: Proxy) -> list[str]:
    return [
        "proxy_http_version 1.1;",
        "proxy_set_header Host $host;",
        "proxy_set_header X-Real-IP $remote_addr;",
        "proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
        "proxy_set_header X-Forwarded-Proto $scheme;",
        *(["proxy_set_header Upgrade $http_upgrade;"] if p.websockets else []),
        *(['proxy_set_header Connection "upgrade";'] if p.websockets else []),
        *([] if p.pass_login else ['proxy_set_header Authorization "";']),
        f"proxy_read_timeout {p.timeout}s;",
        f"proxy_send_timeout {p.timeout}s;",
        *([] if p.buffering else ["proxy_buffering off;"]),
    ]


def _proxy_says(p: Proxy) -> str:
    said = [f"waits {p.timeout} seconds", *(["WebSockets"] if p.websockets else [])]
    said += [] if p.pass_login else ["keeps sign-ins to itself"]
    return ", ".join([*said, *([] if p.buffering else ["sends answers on at once"])])


def _headers_says(h: Headers) -> str:
    return ", ".join(line.split()[1] for line in _header_lines(h))


KINDS = {
    k.id: k
    for k in (
        Kind(
            ACCESS,
            "Access list",
            "Who gets in, by address or password",
            _named("allow", "deny", "satisfy", "auth_basic", "auth_basic_user_file"),
        ),
        Kind(
            "redirect",
            "Redirect",
            "Sends everyone who comes there on to another address",
            is_redirect,
            Redirect,
            redirect_fields,
            check_redirect,
            lambda r: [f"return {' '.join(map(word, redirect_args(r.to, r.code, r.keep_path)))};"],
            lambda r: f"{r.code} to {r.to}" + (" and the path" if r.keep_path else ""),
        ),
        Kind(
            "body_size",
            "Body size",
            "The largest request that a visitor can send, such as an upload",
            _named("client_max_body_size"),
            BodySize,
            _body_fields,
            lambda g: BodySize(size=number(g.get("size", ""), "Largest request", 0, 100_000)),
            lambda b: [f"client_max_body_size {b.size}{'m' if b.size else ''};"],
            lambda b: f"Up to {b.size} MB" if b.size else "No limit",
        ),
        Kind(
            "headers",
            "Response headers",
            "What browsers are told about security",
            _named("add_header"),
            Headers,
            _header_fields,
            lambda g: Headers.model_validate(
                {
                    "hsts": number(g.get("hsts") or "0", "Days", 0, 730),
                    "nosniff": _yes(g, "nosniff"),
                    "frames": g.get("frames", ""),
                    "referrer": g.get("referrer", ""),
                }
            ),
            _header_lines,
            _headers_says,
        ),
        Kind(
            "proxy",
            "Proxy settings",
            "How nginx talks to a server that it forwards to",
            _named(
                "proxy_http_version",
                "proxy_set_header",
                "proxy_read_timeout",
                "proxy_send_timeout",
                "proxy_buffering",
            ),
            Proxy,
            _proxy_fields,
            lambda g: Proxy(
                websockets=_yes(g, "websockets"),
                pass_login=_yes(g, "pass_login"),
                buffering=_yes(g, "buffering"),
                timeout=number(g.get("timeout", ""), "Seconds", 1, 86_400),
            ),
            _proxy_lines,
            _proxy_says,
        ),
    )
}
