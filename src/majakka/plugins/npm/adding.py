"""A new proxy host: what a user enters, and what the API of Nginx Proxy Manager gets."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from majakka.core.plugins import FieldType, InputField, Suggest

from .state import Certificate, HostState

AUTO = "auto"  # a certificate that is there for all of the domains
_LABEL = r"[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?"
_DOMAIN = re.compile(rf"(\*\.)?{_LABEL}(\.{_LABEL})*", re.ASCII)
_SERVER = re.compile(r"[a-z0-9_]([a-z0-9_.-]{0,252})", re.ASCII)
_IPV6 = re.compile(r"[0-9a-f:.]+", re.ASCII)
MAX_DOMAINS = 100

FIELDS = [
    InputField(
        name="domains",
        label="Domains",
        required=True,
        placeholder="www.example.com, example.com",
        max_length=5000,
        help="Separated by commas.",
    ),
    InputField(
        name="upstream",
        label="Forward to",
        required=True,
        placeholder="http://192.0.2.10:8080",
        max_length=300,
    ),
    InputField(
        name="certificate",
        label="Certificate",
        placeholder="auto",
        max_length=200,
        suggest=Suggest.PLUGIN,
        help="The name of one that Nginx Proxy Manager has, or auto for one that is for all of the "
        "domains. Empty: only HTTP.",
    ),
    InputField(
        name="redirect",
        label="With a certificate: send HTTP on to HTTPS",
        type=FieldType.BOOL,
        default=True,
    ),
    InputField(
        name="access",
        label="Access list",
        max_length=200,
        help="The name of one that Nginx Proxy Manager has. Empty: everyone gets in.",
    ),
    InputField(name="websockets", label="WebSockets", type=FieldType.BOOL, default=True),
    InputField(
        name="block_exploits", label="Block common exploits", type=FieldType.BOOL, default=False
    ),
]


@dataclass(frozen=True, slots=True)
class Site:
    domains: list[str]
    scheme: str
    host: str
    port: int
    certificate: str
    redirect: bool
    access: str
    websockets: bool
    block_exploits: bool


def check(inputs: dict[str, Any]) -> Site:
    """Raises ValueError with a message for the user."""
    found = [d for d in re.split(r"[\s,;]+", str(inputs.get("domains") or "").lower()) if d]
    if not found:
        raise ValueError("Enter at least one domain.")
    if len(found) > MAX_DOMAINS:
        raise ValueError(f"At most {MAX_DOMAINS} domains.")
    for d in found:
        if len(d) > 253 or not _DOMAIN.fullmatch(d):
            raise ValueError(f"{d[:80]!r} is not a domain, such as www.example.com.")
    text = str(inputs.get("upstream") or "").strip()
    try:
        at = urlsplit(text if "://" in text else f"http://{text}")
        host, port = at.hostname or "", at.port
    except ValueError:
        raise ValueError("Forward to: an address such as http://192.0.2.10:8080.") from None
    known = _IPV6.fullmatch(host) if ":" in host else _SERVER.fullmatch(host)
    if at.scheme not in ("http", "https") or not known or port == 0 or at.username is not None:
        raise ValueError("Forward to: an address such as http://192.0.2.10:8080.")
    if at.path not in ("", "/") or at.query or at.fragment:
        raise ValueError("Forward to: an address without a path.")
    return Site(
        domains=list(dict.fromkeys(found)),
        scheme=at.scheme,
        host=host,
        port=port or (443 if at.scheme == "https" else 80),
        certificate=str(inputs.get("certificate") or "").strip(),
        redirect=inputs.get("redirect", True) is True,
        access=str(inputs.get("access") or "").strip(),
        websockets=inputs.get("websockets", True) is True,
        block_exploits=inputs.get("block_exploits") is True,
    )


def _covers(c: Certificate, domain: str) -> bool:
    names = {n.lower() for n in c.domain_names}
    return domain in names or (
        not domain.startswith("*.") and f"*.{domain.partition('.')[2]}" in names
    )


def _certificate(site: Site, state: HostState, now: datetime) -> int:
    """Its id, or 0 for none."""
    if not site.certificate:
        return 0

    def ends(c: Certificate) -> datetime:
        at = c.expires_on or datetime.max
        return at if at.tzinfo else at.replace(tzinfo=UTC)

    good = sorted((c for c in state.certificates if ends(c) > now), key=ends, reverse=True)
    if site.certificate == AUTO:
        found = [c for c in good if all(_covers(c, d) for d in site.domains)]
        if not found:
            raise ValueError("Nginx Proxy Manager has no certificate for all of these domains.")
        return found[0].id
    wanted = site.certificate.casefold()
    named = [c for c in good if wanted in (c.nice_name.casefold(), c.primary_domain.casefold())]
    if not named:
        raise ValueError(f"There is no certificate {site.certificate} that did not end.")
    return named[0].id


def new_host(
    site: Site, state: HostState, lists: list[dict[str, Any]], now: datetime
) -> dict[str, Any]:
    """What the API gets. Raises ValueError with a message for the user."""
    for p in state.proxy_hosts:
        if both := set(site.domains) & {d.lower() for d in p.domain_names}:
            raise ValueError(f"{min(both)} is a domain of the proxy host {p.id} already.")
    access = 0
    if site.access:
        ids = [
            x["id"]
            for x in lists
            if str(x.get("name", "")).casefold() == site.access.casefold()
            and isinstance(x.get("id"), int)
        ]
        if len(ids) != 1:  # never open to everyone in place of a list that is not found
            many = "more than one access list" if ids else "no access list"
            raise ValueError(f"There is {many} with the name {site.access}.")
        access = ids[0]
    certificate = _certificate(site, state, now)
    return {
        "domain_names": site.domains,
        "forward_scheme": site.scheme,
        "forward_host": site.host,
        "forward_port": site.port,
        "certificate_id": certificate,
        "ssl_forced": bool(certificate) and site.redirect,
        "http2_support": bool(certificate),
        "access_list_id": access,
        "allow_websocket_upgrade": site.websockets,
        "block_exploits": site.block_exploits,
        "caching_enabled": False,
        "advanced_config": "",
        "locations": [],
        "meta": {},
    }


def nginx_problem(made: dict[str, Any]) -> str:
    """What nginx said about the new one, if it refused it: Nginx Proxy Manager keeps it anyway."""
    meta = made.get("meta")
    if not isinstance(meta, dict) or meta.get("nginx_online") is not False:
        return ""
    said = " ".join(str(meta.get("nginx_err") or "").split())
    return said[:300] or "it did not say why."
