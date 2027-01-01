"""What users enter about proxy hosts, access lists and certificates, as the API wants it.

Only the values: no connections, and nothing of Majakka. Passwords and keys pass through here on
their way to Nginx Proxy Manager, and are never in a message.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

MAX_DOMAINS = 100
MAX_CONFIG = 20_000  # characters of the configuration for nginx that a field can have
NEW = "new"  # in place of the id of a certificate: ask Let's Encrypt for one
HTTP = "none"  # in place of a DNS provider: Let's Encrypt looks at the website

_LABEL = r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?"
_DOMAIN = re.compile(rf"(\*\.)?{_LABEL}(\.{_LABEL})*", re.ASCII)
_SERVER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,252}", re.ASCII)
_PATH = re.compile(r"/[^\s\x00-\x1f\x7f;{}\"'#\\]*")
# A location of nginx: a path, maybe after a modifier such as ~ for a pattern.
_LOCATION = re.compile(r"((=|~\*?|\^~) +)?[^\s\x00-\x1f\x7f;{}\"'#\\]+")
_LOCATION_KEYS = (
    "id",
    "path",
    "forward_scheme",
    "forward_host",
    "forward_port",
    "forward_path",
    "advanced_config",
    "access_list_id",
)

# The switches of a proxy host: the name in the API, and what it is called.
SWITCHES = {
    "allow_websocket_upgrade": "WebSockets",
    "block_exploits": "Block common exploits",
    "caching_enabled": "Cache assets",
}
SSL_SWITCHES = {
    "ssl_forced": "Send HTTP on to HTTPS",
    "http2_support": "HTTP/2",
    "hsts_enabled": "HSTS",
    "hsts_subdomains": "HSTS for subdomains too",
}


class Wrong(ValueError):
    """What is wrong, by the name of the field."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(" ".join(fields.values()))
        self.fields = fields


def _number(value: Any) -> int:
    return int(value or 0)


def _on(params: Mapping[str, str], name: str) -> bool:
    return params.get(name) == "true"


def _lines(text: str) -> str:
    """As it is stored: browsers send line breaks as CR LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


# ------------------------------------------------------------------ parts
def domains(text: str) -> list[str]:
    found = list(dict.fromkeys(d for d in re.split(r"[\s,;]+", text.lower()) if d))
    if not found:
        raise ValueError("Enter at least one domain.")
    if len(found) > MAX_DOMAINS:
        raise ValueError(f"At most {MAX_DOMAINS} domains.")
    for d in found:
        if len(d) > 253 or not _DOMAIN.fullmatch(d):
            raise ValueError(f"{d[:80]!r} is not a domain, such as www.example.com.")
    return found


def server(text: str) -> str:
    """A name or an address, without a port."""
    text = text.strip()
    try:
        return str(ipaddress.ip_address(text.strip("[]")))
    except ValueError:
        pass
    if not _SERVER.fullmatch(text):
        raise ValueError("Enter a name or an address, such as 192.0.2.10, without http:// or port.")
    return text


def destination(text: str) -> str:
    """The same, maybe with a path after it, as Nginx Proxy Manager allows."""
    host, slash, rest = text.strip().partition("/")
    if slash and not _PATH.fullmatch(f"/{rest}"):
        raise ValueError("Enter a name or an address, such as 192.0.2.10.")
    return server(host) + slash + rest


def port(text: str) -> int:
    text = text.strip()
    if not (text.isascii() and text.isdecimal() and len(text) < 6 and 0 < int(text) < 65536):
        raise ValueError("Enter a port from 1 to 65535.")
    return int(text)


def _bracketed(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def address_of(item: Mapping[str, Any]) -> str:
    """Where a proxy host or a location goes, such as http://192.0.2.10:8080/app."""
    host, slash, rest = str(item.get("forward_host") or "").partition("/")
    path = str(item.get("forward_path") or "") or (f"/{rest}" if slash else "")
    scheme = item.get("forward_scheme") or "http"
    return f"{scheme}://{_bracketed(host)}:{_number(item.get('forward_port'))}{path}"


def _location(path: str, to: str) -> dict[str, Any]:
    if not _LOCATION.fullmatch(path) or path in ("=", "~", "~*", "^~"):
        raise ValueError(f"{path[:80]!r} is not a path, such as /api.")
    wrong = f"{path[:80]}: enter where it goes, such as http://192.0.2.10:8080."
    try:
        at = urlsplit(to)
        host, number = at.hostname or "", at.port
        host = server(host)
    except ValueError:
        raise ValueError(wrong) from None
    if at.scheme not in ("http", "https") or at.username is not None or at.query or at.fragment:
        raise ValueError(wrong)
    if at.path and not _PATH.fullmatch(at.path):
        raise ValueError(wrong)
    return {
        "path": path,
        "forward_scheme": at.scheme,
        "forward_host": host + at.path,
        "forward_port": number or (443 if at.scheme == "https" else 80),
    }


def location_rows(item: Mapping[str, Any]) -> list[list[str | None]]:
    return [[str(x.get("path") or ""), address_of(x)] for x in item.get("locations") or []]


def locations(rows: Sequence[Sequence[str | None]], now: Sequence[Mapping[str, Any]]) -> list[Any]:
    """Those that were entered. What the drawer does not show of one, such as configuration of its
    own, stays: it is found by its path, or if that is new, by where it goes."""
    left = [{k: x[k] for k in _LOCATION_KEYS if k in x} for x in now]
    entered = [((r[0] or "").strip(), (r[1] or "").strip()) for r in rows]
    by_path = {p for p, _ in entered}
    if len(by_path) != len(entered):
        raise ValueError("Each path can be there once.")
    found = []
    for path, to in entered:
        was = next((x for x in left if x.get("path") == path), None)
        if was is None:
            was = next(
                (x for x in left if address_of(x) == to and x.get("path") not in by_path), None
            )
        if was is not None:
            left.remove(was)
        if was is not None and was.get("path") == path and address_of(was) == to:
            found.append(was)
            continue
        kept = {k: v for k, v in (was or {}).items() if k != "forward_path"}
        found.append(kept | _location(path, to))
    return found


# ------------------------------------------------------------------ proxy hosts
def _proxy_now(item: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a proxy host that the drawer changes, as it is now."""
    return {
        "domain_names": list(item.get("domain_names") or []),
        "forward_scheme": item.get("forward_scheme") or "http",
        "forward_host": str(item.get("forward_host") or ""),
        "forward_port": _number(item.get("forward_port")),
        "certificate_id": _number(item.get("certificate_id")),
        "access_list_id": _number(item.get("access_list_id")),
        **{k: bool(item.get(k)) for k in (*SWITCHES, *SSL_SWITCHES)},
        "advanced_config": str(item.get("advanced_config") or ""),
        "locations": [
            {k: x[k] for k in _LOCATION_KEYS if k in x} for x in item.get("locations") or []
        ],
    }


def proxy_host(
    params: Mapping[str, str],
    rows: Sequence[Sequence[str | None]],
    item: Mapping[str, Any] | None,
    certificates: set[int],
    lists: set[int],
) -> tuple[dict[str, Any], bool]:
    """What to send: all of a new proxy host, or what changed of ``item``; and whether to ask for a
    new certificate after that. Raises Wrong."""
    now = _proxy_now(item or {})
    wrong: dict[str, str] = {}
    new: dict[str, Any] = {}

    def take(name: str, key: str, read: Any, shown: str = "") -> None:
        """``shown``: what was in the field. Left as it was, it is not checked, as Nginx Proxy
        Manager may allow more than this does."""
        text = params.get(name, "")
        try:
            new[key] = now[key] if item and _lines(text) == shown else read(text)
        except ValueError as exc:
            wrong[name] = str(exc)

    def chosen(known: set[int], was: int) -> Any:
        def read(text: str) -> int:
            number = int(text) if text.isascii() and text.isdecimal() and len(text) < 10 else -1
            if number != 0 and number != was and number not in known:
                raise ValueError("Choose one that is still there, or read the host again.")
            return number

        return read

    take("domains", "domain_names", domains, "\n".join(now["domain_names"]))
    take("forward_host", "forward_host", destination, now["forward_host"])
    take("forward_port", "forward_port", port)
    take("access_list", "access_list_id", chosen(lists, now["access_list_id"]))
    request = params.get("certificate") == NEW
    if request:
        new["certificate_id"] = now["certificate_id"]
    else:
        take("certificate", "certificate_id", chosen(certificates, now["certificate_id"]))
    scheme = params.get("forward_scheme", "")
    if scheme not in ("http", "https"):
        wrong["forward_scheme"] = "Choose http or https."
    new["forward_scheme"] = scheme
    for key in SWITCHES:
        new[key] = _on(params, key)
    new |= {key: _on(params, key) for key in SSL_SWITCHES}
    if item is None or any(new.get(k) != now[k] for k in ("certificate_id", *SSL_SWITCHES)):
        # As Nginx Proxy Manager does it: without the one, the next is off.
        secure = bool(new.get("certificate_id"))
        new["http2_support"] = secure and new["http2_support"]
        new["ssl_forced"] = secure and new["ssl_forced"]
        new["hsts_enabled"] = new["ssl_forced"] and new["hsts_enabled"]
        new["hsts_subdomains"] = new["hsts_enabled"] and new["hsts_subdomains"]
    if "advanced_config" in params:
        new["advanced_config"] = _lines(params["advanced_config"])
        if new["advanced_config"] == _lines(now["advanced_config"]):
            new["advanced_config"] = now["advanced_config"]
    elif item is None:
        new["advanced_config"] = ""
    try:
        new["locations"] = locations(rows, now["locations"])
    except ValueError as exc:
        wrong["locations"] = str(exc)
    if request and any(d.startswith("*.") for d in new.get("domain_names", [])):
        wrong["certificate"] = (
            "A certificate for * needs a DNS challenge: request it under Certificates first."
        )
    if wrong:
        raise Wrong(wrong)
    if item is None:
        return new, request
    return {k: v for k, v in new.items() if v != now[k]}, request


def nginx_problem(item: Mapping[str, Any]) -> str:
    """Why nginx does not use this proxy host, if so."""
    meta = item.get("meta")
    if not isinstance(meta, Mapping) or meta.get("nginx_online") is not False:
        return ""
    said = " ".join(str(meta.get("nginx_err") or "").split())
    return said[:300] or "nginx did not say why."


# ------------------------------------------------------------------ access lists
def user_rows(item: Mapping[str, Any]) -> list[list[str | None]]:
    return [[str(x.get("username") or ""), None] for x in item.get("items") or []]


def rule_rows(item: Mapping[str, Any]) -> list[list[str | None]]:
    return [
        [f"{x.get('directive') or 'allow'} {x.get('address') or ''}"]
        for x in item.get("clients") or []
    ]


def _rules(rows: Sequence[Sequence[str | None]]) -> list[dict[str, str]]:
    found = []
    for row in rows:
        words = (row[0] or "").split()
        if len(words) == 1:  # only an address
            words.insert(0, "allow")
        if len(words) != 2 or words[0].lower() not in ("allow", "deny"):
            raise ValueError("Each is allow or deny and an address, such as allow 192.0.2.0/24.")
        address = words[1].lower()
        if address != "all":
            try:
                ipaddress.ip_network(address, strict=False)
            except ValueError:
                raise ValueError(f"{words[1][:60]!r} is not an address or a network.") from None
            if "/" in address and not address.rpartition("/")[2].isdecimal():
                raise ValueError(f"{words[1][:60]}: write the size as a number, such as /24.")
        found.append({"directive": words[0].lower(), "address": address})
    return found


def _users(rows: Sequence[Sequence[str | None]], there: set[str]) -> list[dict[str, str]]:
    found: dict[str, str] = {}
    for name, password in rows:
        name = name or ""
        if not name or ":" in name or not name.isprintable():
            raise ValueError("Each user needs a name, without a colon.")
        if name in found:
            raise ValueError(f"{name[:60]} is there twice.")
        if not password and name not in there:
            raise ValueError(f"Enter a password for {name[:60]}.")
        found[name] = password or ""  # empty: Nginx Proxy Manager keeps the one it has
    return [{"username": n, "password": p} for n, p in found.items()]


def access_list(
    params: Mapping[str, str],
    users: Sequence[Sequence[str | None]],
    rules: Sequence[Sequence[str | None]],
    item: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """What to send: all of a new access list, or what changed of ``item``. Raises Wrong."""
    wrong: dict[str, str] = {}
    new: dict[str, Any] = {
        "name": " ".join(params.get("name", "").split()),
        "satisfy_any": params.get("satisfy") == "any",
        "pass_auth": _on(params, "pass_auth"),
    }
    if not new["name"]:
        wrong["name"] = "Enter a name."
    there = {str(x.get("username")) for x in (item or {}).get("items") or []}
    try:
        new["items"] = _users(users, there)
    except ValueError as exc:
        wrong["users"] = str(exc)
    try:
        new["clients"] = _rules(rules)
    except ValueError as exc:
        wrong["rules"] = str(exc)
    if wrong:
        raise Wrong(wrong)
    if item is None:
        return new
    now = {
        "name": item.get("name"),
        "satisfy_any": bool(item.get("satisfy_any")),
        "pass_auth": bool(item.get("pass_auth")),
        "items": [{"username": x[0], "password": ""} for x in user_rows(item)],
        "clients": [
            {"directive": str(x.get("directive")), "address": str(x.get("address"))}
            for x in item.get("clients") or []
        ],
    }
    return {k: v for k, v in new.items() if v != now[k]}


# ------------------------------------------------------------------ certificates
def certificate_request(
    names: str,
    key_type: str,
    provider: str = HTTP,
    credentials: str = "",
    propagation: int = 0,
) -> dict[str, Any]:
    """Ask Let's Encrypt for one. Raises Wrong."""
    try:
        wanted = domains(names)
    except ValueError as exc:
        raise Wrong({"domains": str(exc)}) from exc
    meta: dict[str, Any] = {
        "key_type": key_type if key_type in ("rsa", "ecdsa") else "ecdsa",
        "dns_challenge": provider != HTTP,
    }
    if provider == HTTP:
        if any(d.startswith("*.") for d in wanted):
            raise Wrong({"domains": "A certificate for * needs a DNS challenge."})
    else:
        if not credentials.strip():
            raise Wrong({"credentials": "Enter what the DNS provider needs."})
        meta |= {"dns_provider": provider, "dns_provider_credentials": credentials}
        if propagation:
            meta["propagation_seconds"] = propagation
    return {"provider": "letsencrypt", "domain_names": wanted, "meta": meta}
