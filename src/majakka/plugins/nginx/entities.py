"""The servers of a site and the locations in them: what the forms show of each, and what they
change in the file. All of it is text in and text out, see edit.py."""

from __future__ import annotations

import re

from majakka.core.plugins import FieldType, InputField

from . import edit, model
from .components import KINDS, Redirect, check_redirect, is_redirect, read_redirect, redirect_args
from .components import redirect_fields as redirect_inputs
from .conf import Directive, parse, servers, word, words
from .model import CERTS
from .state import ACME_PATH, MARK, State, included

OWN = "own"  # in a choice: what is there now, which is no component
MATCH = {
    "": "Address starts with",
    "=": "Address is exactly",
    "^~": "Address starts with, before any pattern",
    "~": "Address matches a pattern",
    "~*": "Address matches a pattern, in any case",
}
SERVER_DOES = {
    "": "What its locations say",
    "redirect": "Sends everyone on (redirect)",
}
DOES = {
    "static": "Shows files",
    "proxy": "Forwards to another server",
    "redirect": "Sends visitors on (redirect)",
    "answer": "Only answers with a code",
    "other": "Something else: leave it as it is",
}
MISSING = {
    OWN: "Leave it as it is",
    "404": "Not found",
    "index": "index.html of the site (single-page app)",
}
_FLAGS = {"ssl", "http2", "quic", "default_server", "reuseport", "proxy_protocol"}
_LISTEN = re.compile(r"(?:(?:[0-9.]+|\*|\[[0-9a-fA-F:.]*\]|[a-z0-9.-]+):)?[0-9]{1,5}")
_NAMES = re.compile(r"[^\s;{}\"'$]{1,250}")
_UPSTREAM = re.compile(r"https?://[A-Za-z0-9._\[\]:-]+(?:/[A-Za-z0-9._~/@&=%+-]*)?")

# What can be set one by one, and whether it can be there more than once. Not what makes nginx
# write or run files, read others, or load code: nginx starts as root.
_ONCE = """
absolute_redirect autoindex autoindex_exact_size autoindex_localtime charset
chunked_transfer_encoding client_body_buffer_size client_body_timeout client_header_timeout
client_max_body_size default_type etag expires gunzip gzip gzip_comp_level gzip_min_length
gzip_proxied gzip_static gzip_types gzip_vary http2 if_modified_since index keepalive_requests
keepalive_timeout large_client_header_buffers limit_rate limit_rate_after log_not_found
merge_slashes port_in_redirect proxy_buffer_size proxy_buffering proxy_buffers
proxy_connect_timeout proxy_http_version proxy_intercept_errors proxy_max_temp_file_size
proxy_read_timeout proxy_redirect proxy_request_buffering proxy_send_timeout proxy_ssl_name
proxy_ssl_server_name proxy_ssl_verify real_ip_header real_ip_recursive recursive_error_pages
send_timeout sendfile server_name_in_redirect server_tokens ssl_ciphers ssl_ecdh_curve
ssl_prefer_server_ciphers ssl_protocols ssl_session_cache ssl_session_tickets ssl_session_timeout
ssl_stapling ssl_stapling_verify sub_filter_once tcp_nodelay tcp_nopush try_files
underscores_in_headers
"""
_MORE = """
add_header error_page limit_conn limit_req proxy_cookie_domain proxy_cookie_path
proxy_hide_header proxy_pass_header proxy_set_header rewrite set set_real_ip_from sub_filter
"""
SETTINGS = dict.fromkeys(_ONCE.split(), False) | dict.fromkeys(_MORE.split(), True)


# ---------------------------------------------------------------- what is there
def server_title(d: Directive) -> str:
    names = [n for x in d.all("server_name") for n in x.args if n not in ("", "_")]
    if not names:
        return "any other name"
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")


def location_title(d: Directive) -> str:
    return " ".join(d.args)


def is_acme(d: Directive) -> bool:
    return d.name == "location" and d.args[-1:] == [ACME_PATH]


def listens(d: Directive) -> str:
    return ", ".join(" ".join(x.args) for x in d.all("listen")) or "80"


def _return(d: Directive) -> Directive | None:
    return next(iter(d.all("return")), None)


def does(d: Directive) -> str:
    if d.first("proxy_pass"):
        return "proxy"
    if found := _return(d):
        return "redirect" if is_redirect(found) else "answer"
    if any(x.name.endswith("_pass") or x.name in ("stub_status", "empty_gif") for x in d.block):
        return "other"
    return "other" if "redirect" in included(d) else "static"


def says(d: Directive) -> str:
    """What visitors get there, in short."""
    if is_acme(d):
        return "Answers Let's Encrypt"
    if part := included(d).get("redirect"):
        return f"Redirects with {part}"
    kind = does(d)
    if kind == "proxy":
        return "Forwards to " + re.sub(r"//[^/@]*@", "//", d.first("proxy_pass"))
    found = _return(d)
    if kind == "redirect" and found:
        return f"Redirects to {found.args[-1]}"
    if kind == "answer" and found:
        return f"Answers {found.args[0]}"
    if kind == "other":
        by = next((x for x in d.block if x.name.endswith("_pass")), None)
        return f"Passes on to {by.args[0]}" if by and by.args else "Something else"
    folder = d.first("alias") or d.first("root")
    if d.name == "server" and not folder:
        return "What its locations say"
    return f"Files in {folder}" if folder else "Files of the server"


def chosen(d: Directive, kind: str) -> str:
    """The component of this kind, "own" for rules that are no component, or an empty text."""
    if name := included(d).get(kind):
        return name
    return OWN if any(KINDS[kind].owns(x) for x in d.block) else ""


def used(d: Directive) -> list[tuple[str, str]]:
    return [(kind, name) for kind in KINDS if (name := chosen(d, kind))]


def certificate(d: Directive) -> str:
    """The name that certbot has for it, "own" for another one, or an empty text."""
    path = d.first("ssl_certificate")
    found = re.fullmatch(rf"{CERTS}/([^/]+)/fullchain\.pem", path)
    return found[1] if found else OWN if path else ""


# ---------------------------------------------------------------- the forms
def _domains(d: Directive | None) -> str:
    return ", ".join(n for x in (d.all("server_name") if d else []) for n in x.args)


def server_fields(d: Directive | None, state: State) -> list[InputField]:
    now = certificate(d) if d else ""
    certs = {"": "None: only HTTP"}
    if d and now == OWN:
        certs[OWN] = f"As it is now: {d.first('ssl_certificate')}"
    names = [c.lineage for c in state.certificates if c.lineage]
    certs |= {n: n for n in [*names, *([now] if now not in ("", OWN) else [])]}
    found = next((x for x in d.all("return") if is_redirect(x)), None) if d else None
    return [
        InputField(
            name="domains",
            label="Domains",
            placeholder="www.example.com, example.com",
            help="Empty: any name that no other server has.",
            max_length=5000,
            default=_domains(d),
        ),
        InputField(
            name="listen",
            label="Listens on",
            required=True,
            placeholder="80, [::]:80, 443 ssl",
            help="Ports, with commas between them. Add ssl for HTTPS.",
            default=listens(d) if d else "80",
        ),
        InputField(
            name="certificate",
            label="Certificate for HTTPS",
            type=FieldType.SELECT,
            choices=certs,
            default=now,
        ),
        InputField(
            name="does",
            label="Visitors get",
            type=FieldType.SELECT,
            choices=SERVER_DOES,
            default="redirect" if found else "",
        ),
        InputField(
            name="root",
            label="Folder with files",
            when={"does": ""},
            placeholder=f"{state.www}/example" if state.www else "",
            help="For its locations that have none of their own.",
            max_length=250,
            default=d.first("root") if d else None,
        ),
        *_redirect_fields(found),
    ]


def _redirect_fields(found: Directive | None) -> list[InputField]:
    now: Redirect | None = read_redirect(found) if found else None
    when = {"does": "redirect"}
    fields = []
    for f in redirect_inputs(None):
        value = getattr(now, f.name) if now else f.default
        if f.choices and value not in f.choices:
            value = f.default
        fields.append(f.model_copy(update={"when": when, "default": value}))
    return fields


def _missing(d: Directive | None) -> str:
    tries = d.all("try_files") if d else []
    if d is None or (tries and tries[0].args[-1:] == ["=404"]):
        return "404"
    return "index" if tries and tries[0].args[-1:] == ["/index.html"] else OWN


def location_fields(d: Directive | None) -> list[InputField]:
    match, path = d.args if d and len(d.args) == 2 else ("", d.args[0] if d and d.args else "/")
    kind = does(d) if d else "static"
    found = _return(d) if d else None
    choices = DOES if d else {k: v for k, v in DOES.items() if k != "other"}
    alias = d.first("alias") if d else ""
    answer = found.args[0] if found and kind == "answer" else "404"
    return [
        InputField(
            name="match",
            label="For visitors whose",
            type=FieldType.SELECT,
            choices=MATCH,
            default=match if match in MATCH else "",
        ),
        InputField(name="address", label="Address", required=True, max_length=500, default=path),
        InputField(
            name="does", label="They get", type=FieldType.SELECT, choices=choices, default=kind
        ),
        InputField(
            name="folder",
            label="Folder",
            when={"does": "static"},
            help="Empty: that of the server.",
            max_length=250,
            default=alias or (d.first("root") if d else ""),
        ),
        InputField(
            name="folder_is",
            label="The address in that folder",
            type=FieldType.SELECT,
            when={"does": "static"},
            choices={
                "root": "Is added to it: /a/x is a/x in there",
                "alias": "Is replaced by it: /a/x is x in there",
            },
            default="alias" if alias else "root",
        ),
        InputField(
            name="missing",
            label="For a file that is not there",
            type=FieldType.SELECT,
            when={"does": "static"},
            choices=MISSING if d else {k: v for k, v in MISSING.items() if k != OWN},
            default=_missing(d),
        ),
        InputField(
            name="upstream",
            label="Forward to",
            when={"does": "proxy"},
            placeholder="http://192.0.2.10:8080",
            help="In a container, 127.0.0.1 is the container itself.",
            max_length=500,
            default=re.sub(r"//[^/@]*@", f"//{edit.HIDDEN}@", d.first("proxy_pass")) if d else None,
        ),
        InputField(
            name="answer",
            label="Code",
            type=FieldType.NUMBER,
            when={"does": "answer"},
            min=200,
            max=599,
            default=int(answer) if answer.isdecimal() and 200 <= int(answer) <= 599 else 404,
        ),
        *_redirect_fields(found if kind == "redirect" else None),
    ]


def component_fields(d: Directive, state: State) -> list[InputField]:
    fields = []
    for kind in KINDS.values():
        now = chosen(d, kind.id)
        none = "Not set" if d.name == "server" else "As the server"
        choices = {"": "Everyone" if none == "Not set" and kind.id == "access" else none}
        if now == OWN:
            own = [x for x in d.block if kind.owns(x)]
            said = f"{own[0].name} {edit.value(own[0])}" if len(own) == 1 else f"{len(own)} rules"
            choices[OWN] = f"Its own: {said}"[:120]
        names = state.names(kind.id)
        choices |= {n: n for n in [*names, *([now] if now not in ("", OWN, *names) else [])]}
        fields.append(
            InputField(
                name=f"use_{kind.id}",
                label=kind.title,
                type=FieldType.SELECT,
                choices=choices,
                default=now,
                help=kind.what + ".",
            )
        )
    return fields


# ---------------------------------------------------------------- saving
def check_listen(value: str) -> list[list[str]]:
    found = []
    for part in filter(None, (x.strip() for x in value.split(","))):
        first, *flags = part.split()
        port = first.rsplit(":", 1)[-1]
        if not _LISTEN.fullmatch(first) or not 1 <= int(port) <= 65535:
            raise ValueError(f"Listens on: {first[:60]!r} is not a port, such as 80 or [::]:80.")
        if wrong := [f for f in flags if f not in _FLAGS and not re.fullmatch(r"\w+=\w+", f)]:
            raise ValueError(f"Listens on: {wrong[0][:40]!r} is unknown. Use commas between ports.")
        found.append([first, *flags])
    if not found:
        raise ValueError("Listens on: enter at least one port.")
    return found


def _set_redirect(text: str, at: str, given: dict[str, str]) -> str:
    r = check_redirect(given)
    now = _return(edit.find(text, at))
    if now and is_redirect(now) and read_redirect(now) == r:
        return text
    return edit.put(text, at, "return", [redirect_args(r.to, r.code, r.keep_path)])


def save_server(text: str, at: str, given: dict[str, str], state: State) -> str:
    d = edit.find(text, at)
    if (domains := given.get("domains", "").strip()) != _domains(d):
        old = {n for x in d.all("server_name") for n in x.args}
        names = [n for n in re.split(r"[\s,]+", domains) if n]
        new = [n for n in names if n not in old]
        if len(names) > model.MAX_DOMAINS or any(not _NAMES.fullmatch(n) for n in new):
            raise ValueError("Domains: names such as www.example.com, with commas between them.")
        if checked := [n for n in new if n != "_" and not n.startswith((".", "~"))]:
            model.check_domains(" ".join(checked))
        text = edit.put(text, at, "server_name", [names] if names else [])
    ports = check_listen(given.get("listen", ""))
    if ", ".join(map(" ".join, ports)) != listens(d):
        text = edit.put(text, at, "listen", ports)
    cert, tls = given.get("certificate", ""), any({"ssl", "quic"} & {*p[1:]} for p in ports)
    if cert != certificate(d):
        if cert and cert not in [c.lineage for c in state.certificates if c.lineage]:
            raise ValueError("This certificate is no longer there. Reload the page.")
        text = _set_certificate(text, at, cert)
    if cert and not tls:
        raise ValueError("Listens on: add ssl to a port for the certificate, such as 443 ssl.")
    if tls and not cert:
        raise ValueError("Choose a certificate for the port with ssl.")
    if given.get("does") == "redirect":
        return _set_redirect(text, at, given)
    text = edit.remove(text, at, is_redirect)
    if (root := given.get("root", "").strip()) != d.first("root"):
        text = edit.put(text, at, "root", [[model.check_root(root)]] if root else [])
    return text


def _set_certificate(text: str, at: str, name: str) -> str:
    for directive, file in (("ssl_certificate", "fullchain"), ("ssl_certificate_key", "privkey")):
        values = [[f"{CERTS}/{name}/{file}.pem"]] if name else []
        text = edit.put(text, at, directive, values)
    return text


def location_args(given: dict[str, str]) -> list[str]:
    match, path = given.get("match", ""), given.get("address", "").strip()
    if match not in MATCH:
        raise ValueError("Choose which addresses it is for.")
    if not path.isprintable() or not path:
        raise ValueError("Address: such as /images/.")
    if match in ("", "=", "^~") and not path.startswith(("/", "@")):
        raise ValueError("Address: it starts with a /, such as /images/.")
    return [match, path] if match else [path]


def save_location(text: str, at: str, given: dict[str, str]) -> str:
    text = edit.put_args(text, at, location_args(given))
    d = edit.find(text, at)
    old, new = does(d), given.get("does", "")
    if new not in DOES:
        raise ValueError("Choose what visitors get.")
    if new == "other":
        return text
    if new != old:
        # A redirect that is a component goes too: the two would be one too many.
        gone = {
            "proxy_pass",
            "return",
            *(["root", "alias", "try_files"] if new != "static" else []),
        }
        text = edit.remove(text, at, lambda x: x.name in gone or _uses(x, "redirect"))
        if old == "other" and any(x.name.endswith("_pass") for x in edit.find(text, at).block):
            raise ValueError("This location has settings of another kind. Remove those first.")
    if new == "redirect":
        return _set_redirect(text, at, given)
    if new == "answer":
        code = given.get("answer", "")
        if not code.isdecimal() or not 200 <= int(code) <= 599:
            raise ValueError("Code: a number from 200 to 599.")
        now = _return(d)
        return text if now and now.args[:1] == [code] else edit.put(text, at, "return", [[code]])
    if new == "proxy":
        to = given.get("upstream", "").strip()
        if edit.HIDDEN in to:
            return text
        if to != d.first("proxy_pass"):
            if not _UPSTREAM.fullmatch(to):
                raise ValueError("Forward to: an address such as http://192.0.2.10:8080.")
            text = edit.put(text, at, "proxy_pass", [[to]])
        return text
    return _save_static(text, at, given)


def _save_static(text: str, at: str, given: dict[str, str]) -> str:
    d = edit.find(text, at)
    folder = given.get("folder", "").strip()
    name, other = ("alias", "root") if given.get("folder_is") == "alias" else ("root", "alias")
    now = d.first(name)
    if name == "alias" and folder and d.args[0] not in ("~", "~*"):
        # The rest of the address comes right after an alias. If only one of the two ends with a
        # slash, "/a../" leads out of the folder.
        folder = folder.rstrip("/") + ("/" if d.args[-1].endswith("/") else "")
    if folder != now or d.first(other):
        if folder.rstrip("/") != now.rstrip("/"):
            folder = (model.check_root(folder) if folder else "") + (
                "/" if name == "alias" and folder.endswith("/") else ""
            )
        text = edit.remove(text, at, lambda x: x.name in ("root", "alias"))
        text = edit.put(text, at, name, [[folder]] if folder else [])
    if (missing := given.get("missing", OWN)) != _missing(d) or missing == "404":
        last = {"404": "=404", "index": "/index.html"}.get(missing)
        tries = d.all("try_files")
        if last and not (tries and tries[0].args[-1:] == [last]):
            text = edit.put(text, at, "try_files", [["$uri", "$uri/", last]])
    return text


def _uses(d: Directive, kind: str) -> bool:
    box = Directive("", [], 0, 0, 0, [d])
    return d.name == "include" and kind in included(box)


def save_components(text: str, at: str, given: dict[str, str], state: State) -> str:
    for kind in KINDS.values():
        now, new = chosen(edit.find(text, at), kind.id), given.get(f"use_{kind.id}")
        if new is None or new == now:
            continue
        if new == OWN or (new and new not in state.names(kind.id)):
            raise ValueError(f"{kind.title}: this one is no longer there. Reload the page.")
        text = edit.remove(text, at, lambda d, k=kind: k.owns(d) or _uses(d, k.id))  # type: ignore[misc]
        if new:
            file = model.component_file(kind.id, new, state.base)
            text = edit.insert(text, at, [f"include {file};{MARK}"])
    return text


def settings(d: Directive) -> list[tuple[str, str, Directive]]:
    """The lines that no other field of its form is about: the name, the value as it may be shown,
    and where it is. Also those that a component could take the place of."""
    if d.name == "server":
        above = {"listen", "server_name", "ssl_certificate", "ssl_certificate_key", "root"}
        kept = [x for x in d.block if x.name not in above and not is_redirect(x)]
    else:
        above = {"proxy_pass", "return", "root", "alias"} if does(d) != "other" else set()
        if does(d) == "static" and _missing(d) != OWN:
            above.add("try_files")
        kept = [x for x in d.block if x.name not in above]
    parts = [x for x in kept if x.body < 0 and not any(_uses(x, k) for k in KINDS)]
    return [(x.name, edit.value(x), x) for x in parts]


def save_settings(text: str, at: str, rows: list[tuple[str, str]]) -> tuple[str, dict[int, str]]:
    """``rows``: all that there should be, as a name and a value. What is not changed stays as it
    is, also if it can not be set here. Returns what is wrong too, by the number of the row."""
    left = settings(edit.find(text, at))
    new: list[tuple[int, str, str]] = []
    for n, (name, value) in enumerate(rows):
        same = next((x for x in left if x[:2] == (name, value)), None)
        if same:
            left.remove(same)
        else:
            new.append((n, name, value))
    # One that can be there once is changed where it is, with the remark behind it.
    changed = {name for _, name, _ in new if SETTINGS.get(name) is False}
    gone = {x.start for name, _, x in left if name not in changed}
    if gone:
        text = edit.remove(text, at, lambda d: d.start in gone)
    wrong: dict[int, str] = {}
    for n, name, value in new:
        try:
            text = _save_setting(text, at, name, value)
        except ValueError as exc:
            wrong[n] = str(exc)
    return text, wrong


def _save_setting(text: str, at: str, name: str, value: str) -> str:
    if name not in SETTINGS:
        raise ValueError(f"{name[:40] or 'This'} cannot be set here.")
    if edit.HIDDEN in value:
        raise ValueError("Enter the hidden value again.")
    if not value.isprintable() or not (args := words(value)):
        raise ValueError("Enter a value.")
    if not SETTINGS[name]:
        return edit.put(text, at, name, [args])
    return edit.insert(text, at, [f"{name} {' '.join(map(word, args))};"])


# ---------------------------------------------------------------- HTTPS
def _names(d: Directive) -> list[str]:
    return [n for x in d.all("server_name") for n in x.args if n not in ("", "_")]


def _ports(d: Directive) -> set[str]:
    found = [x.args[0].rsplit(":", 1)[-1] for x in d.all("listen") if x.args]
    return {p if p.isdecimal() else "80" for p in found} or {"80"}


def is_tls(d: Directive) -> bool:
    return any({"ssl", "quic"} & {*x.args} for x in d.all("listen"))


def plain_server(text: str, at: str, port: str) -> str:
    """Where Let's Encrypt comes for this server: it, or one with the same names. ``port``: the one
    in this nginx that visitors reach on port 80. Raises ValueError."""
    d = edit.find(text, at)
    names = {*_names(d)}
    if not names:
        raise ValueError("This server has no name of its own to get a certificate for.")
    if not is_tls(d) and port not in _ports(d):
        raise ValueError("Let's Encrypt only visits port 80, and this server has another port.")
    for n, x in enumerate(servers(parse(text))):
        if port in _ports(x) and not is_tls(x) and names <= {*_names(x)}:
            if any(is_redirect(r) for r in x.all("return")) or "redirect" in included(x):
                raise ValueError(
                    "The server for port 80 sends everyone on, Let's Encrypt too. Let its "
                    "location / do that instead."
                )
            return str(n)
    raise ValueError(
        f"No server in this file listens on port {port} for {', '.join(sorted(names)[:3])}. "
        "Let's Encrypt needs one."
    )


def answer_certbot(text: str, at: str, host: model.Host) -> str:
    """Let this server show the answers of certbot."""
    if any(is_acme(x) for x in edit.find(text, at).block):
        return text
    lines = [x.strip() for x in model.acme_lines(host)[1:-1]]
    return edit.add_location(text, at, ["^~", ACME_PATH], lines)


def turn_on_https(text: str, at: str, name: str, host: model.Host) -> str:
    """With this certificate. A server for HTTP becomes one for HTTPS, with one before it that
    sends visitors on."""
    d = edit.find(text, at)
    if is_tls(d):
        return _set_certificate(text, at, name)
    old, names = [x.args for x in d.all("listen")] or [["80"]], _names(d)
    site = model.Site(name="x", domains=names)
    lines = [words(x.removesuffix(";")) for x in model.listen_lines(site, host, tls=True)]
    text = edit.put(text, at, "listen", [x[1:] for x in lines if x[0] == "listen"])
    text = _set_certificate(text, at, name)
    if any(x[0] == "http2" for x in lines):
        text = edit.put(text, at, "http2", [["on"]])
    for n, x in enumerate(edit.locations(edit.find(text, at))):
        if is_acme(x):
            text = edit.remove_block(text, f"{at}.{n}")
            break
    outside = host.ports.get(443, 443)
    to = "https://$host" + ("" if outside == 443 else f":{outside}")
    first = [
        *(f"listen {' '.join(map(word, x))};" for x in old),
        f"server_name {' '.join(map(word, names))};",
        *model.acme_lines(host),
        "location / {",
        f"    return 301 {to}$request_uri;",
        "}",
    ]
    return edit.add_server(text, first, before=at)
