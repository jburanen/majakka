"""Discover LDAP / Active Directory settings from DNS and the RootDSE.

Given a domain (``example.lan``) the domain controllers come from the DNS SRV
records AD publishes. Given a server URI (``ldap://ldap.example.lan``) that
server is used as is. Either way the server's RootDSE, which AD lets anyone
read, supplies the base DN and whether StartTLS is offered. Finally LDAPS is
tried with the form's certificate settings.

Nothing here is authenticated: DNS answers and the RootDSE could be spoofed.
The results only pre-fill the form for the admin to review, and certificate
verification stays on.
"""

from __future__ import annotations

import re
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from ldap3 import BASE, NONE, Connection, Server, Tls
from ldap3.core.exceptions import LDAPException

# Root DSE attributes worth reading (AD returns them anonymously).
ROOT_DSE_ATTRIBUTES = [
    "defaultNamingContext",
    "namingContexts",
    "dnsHostName",
    "supportedExtension",
    "supportedCapabilities",
    "domainFunctionality",
    "isGlobalCatalogReady",
    "vendorName",
]
STARTTLS_OID = "1.3.6.1.4.1.1466.20037"
AD_CAPABILITY_OID = "1.2.840.113556.1.4.800"  # LDAP_CAP_ACTIVE_DIRECTORY_OID
# msDS-Behavior-Version -> Windows Server release.
AD_LEVELS = {
    "0": "2000",
    "1": "2003 interim",
    "2": "2003",
    "3": "2008",
    "4": "2008 R2",
    "5": "2012",
    "6": "2012 R2",
    "7": "2016",
    "10": "2025",
}
MAX_SERVERS = 5  # keep the failover list short

_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*$")

RootDse = dict[str, list[str]]
SrvRecord = tuple[int, int, int, str]  # priority, weight, port, host
SrvLookup = Callable[[str, float], list[SrvRecord]]
RootDseReader = Callable[[str, bool, str, int], RootDse]


@dataclass
class DiscoveryReport:
    ok: bool = False
    steps: list[str] = field(default_factory=list)
    values: dict[str, Any] = field(default_factory=dict)


class DiscoveryError(ValueError):
    pass


# ---------------------------------------------------------------- real probes
def dns_srv_lookup(name: str, timeout: float) -> list[SrvRecord]:
    """SRV records for ``name``; empty when there are none."""
    import dns.exception
    import dns.resolver

    resolver = dns.resolver.Resolver()
    resolver.lifetime = timeout
    try:
        answer = resolver.resolve(name, "SRV")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except dns.exception.DNSException as exc:
        raise DiscoveryError(f"DNS lookup of {name} failed: {exc}") from exc
    return [
        (int(r.priority), int(r.weight), int(r.port), str(r.target).rstrip(".")) for r in answer
    ]


def ldap_root_dse(uri: str, verify_tls: bool, ca_cert_file: str, timeout: int) -> RootDse:
    """Read the RootDSE anonymously. Raises LDAPException when that fails."""
    tls = Tls(
        validate=ssl.CERT_REQUIRED if verify_tls else ssl.CERT_NONE,
        ca_certs_file=ca_cert_file or None,
    )
    server = Server(
        uri,
        use_ssl=uri.lower().startswith("ldaps://"),
        tls=tls,
        get_info=NONE,
        connect_timeout=timeout,
    )
    conn = Connection(server, receive_timeout=timeout, read_only=True, raise_exceptions=True)
    try:
        conn.open()
        conn.bind()  # anonymous
        conn.search("", "(objectClass=*)", BASE, attributes=ROOT_DSE_ATTRIBUTES)
        entries = [e for e in conn.response or [] if e.get("type") == "searchResEntry"]
        if not entries:
            raise LDAPException("the server returned no RootDSE")
        attrs = dict(entries[0].get("attributes", {}))
    finally:
        conn.unbind()
    out: RootDse = {}
    for key, value in attrs.items():
        values = value if isinstance(value, list) else [value]
        out[key] = [str(v) for v in values if v not in (None, "")]
    return out


# ---------------------------------------------------------------- discovery
def domain_to_dn(domain: str) -> str:
    return ",".join(f"DC={part}" for part in domain.split("."))


def _ordered(records: list[SrvRecord]) -> list[str]:
    """Hosts by priority (low first), then weight (high first), deduplicated."""
    hosts: list[str] = []
    for _prio, _weight, _port, target in sorted(records, key=lambda r: (r[0], -r[1], r[3])):
        host = target.rstrip(".").lower()  # "." means "no service here"
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def _host_of(uri: str) -> str:
    return urlparse(uri).hostname or ""


def discover(
    target: str,
    *,
    verify_tls: bool = True,
    ca_cert_file: str = "",
    timeout: int = 10,
    srv_lookup: SrvLookup = dns_srv_lookup,
    root_dse: RootDseReader = ldap_root_dse,
) -> DiscoveryReport:
    """Work out server URIs, encryption and base DN for ``target``.

    ``target`` is a DNS domain or an ``ldap://`` / ``ldaps://`` URI.
    Blocking: run it in a worker thread.
    """
    report = DiscoveryReport()
    target = target.strip()
    domain = ""

    # 1. Which servers?
    if "://" in target:
        scheme = target.split("://", 1)[0].lower()
        host = _host_of(target)
        if scheme not in ("ldap", "ldaps") or not host:
            report.steps.append("Enter a domain (example.lan) or an ldap:// or ldaps:// URI.")
            return report
        hosts = [host]
        report.steps.append(f"Using the server {host}.")
    else:
        domain = target.lower().rstrip(".")
        if not _DOMAIN_RE.match(domain):
            report.steps.append("Enter a domain (example.lan) or an ldap:// or ldaps:// URI.")
            return report
        try:
            records = srv_lookup(f"_ldap._tcp.dc._msdcs.{domain}", timeout)
            source = "Active Directory domain controller"
            if not records:
                records = srv_lookup(f"_ldap._tcp.{domain}", timeout)
                source = "LDAP"
        except DiscoveryError as exc:
            report.steps.append(str(exc))
            return report
        hosts = _ordered(records)[:MAX_SERVERS]
        if not hosts:
            report.steps.append(
                f"No {domain} LDAP servers found in DNS (_ldap._tcp.dc._msdcs.{domain}). "
                "Check that the Majakka container uses DNS servers that know the domain, "
                "or enter a server URI instead."
            )
            return report
        report.steps.append(f"DNS lists {len(hosts)} {source} server(s): {', '.join(hosts)}.")

    # 2. Read the RootDSE from the first server that answers.
    dse: RootDse | None = None
    dse_host = ""
    for host in hosts:
        for uri in (f"ldap://{host}", f"ldaps://{host}"):
            try:
                dse = root_dse(uri, verify_tls, ca_cert_file, timeout)
                dse_host = host
                break
            except LDAPException as exc:
                report.steps.append(f"Could not read the RootDSE at {uri}: {exc}")
        if dse is not None:
            break

    def first(name: str) -> str:
        values = (dse or {}).get(name) or []
        return values[0] if values else ""

    base_dn = ""
    if dse is not None:
        base_dn = first("defaultNamingContext") or first("namingContexts")
        if AD_CAPABILITY_OID in (dse.get("supportedCapabilities") or []):
            level = AD_LEVELS.get(first("domainFunctionality"), first("domainFunctionality"))
            gc = " It is a global catalog." if first("isGlobalCatalogReady") == "TRUE" else ""
            report.steps.append(
                f"{first('dnsHostName') or dse_host} is an Active Directory domain controller "
                f"(domain functional level {level or 'unknown'}).{gc}"
            )
        elif first("vendorName"):
            report.steps.append(f"{dse_host} runs {first('vendorName')}.")
    if base_dn:
        report.steps.append(f"Base DN from the server: {base_dn}.")
    elif domain:
        base_dn = domain_to_dn(domain)
        report.steps.append(f"Base DN guessed from the domain name: {base_dn}.")
    else:
        report.steps.append("The base DN could not be read; enter it yourself.")

    # 3. Encryption: LDAPS if it connects with these certificate settings,
    #    otherwise StartTLS if the server offers it.
    probe = dse_host or hosts[0]
    ldaps_ok = False
    try:
        root_dse(f"ldaps://{probe}", verify_tls, ca_cert_file, timeout)
        ldaps_ok = True
        report.steps.append(f"LDAPS (636) works on {probe} and its certificate is trusted.")
    except LDAPException as exc:
        report.steps.append(f"LDAPS (636) on {probe} did not work: {exc}")
    starttls = dse is not None and STARTTLS_OID in (dse.get("supportedExtension") or [])

    if ldaps_ok:
        encryption, scheme = "ldaps", "ldaps"
    elif starttls:
        encryption, scheme = "starttls", "ldap"
        report.steps.append(
            "Using StartTLS (389), which the server offers. Use Test connection to check "
            "its certificate."
        )
    else:
        encryption, scheme = "", "ldaps"
        report.steps.append(
            "No working encryption found. Give the server a TLS certificate, or set "
            "'CA certificate file' if it uses a private CA, then discover again."
        )

    report.values = {"servers": [f"{scheme}://{h}" for h in hosts]}
    if encryption:
        report.values["encryption"] = encryption
    if base_dn:
        report.values["base_dn"] = base_dn
    report.ok = dse is not None and bool(encryption)
    report.steps.append(
        "Review the filled-in values, add the service account, then use Test connection."
    )
    return report
