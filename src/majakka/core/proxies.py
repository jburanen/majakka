"""Reverse proxies: whose ``X-Forwarded-For`` header tells the client's address.

The address counts for the sign-in lockout and the audit log, so a client must
not be able to make one up by sending the header itself.
"""

from __future__ import annotations

import ipaddress
import os
from enum import StrEnum

from majakka.core.audit import AuditLog
from majakka.core.db import Database
from majakka.log import get_logger

log = get_logger(__name__)

SETTING = "trusted_proxies"
OLD_VARIABLE = "FORWARDED_ALLOW_IPS"  # how this was set before 0.1.5
MAX_PROXIES = 50

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


class ProxyMode(StrEnum):
    PRIVATE = "private"  # any proxy with a private or loopback address
    LISTED = "listed"  # only the listed ones
    NONE = "none"  # ignore the header


class ProxyService:
    def __init__(self, db: Database, audit: AuditLog) -> None:
        self._db = db
        self._audit = audit
        self.mode = ProxyMode.PRIVATE
        self._networks: tuple[Network, ...] = ()

    @property
    def listed(self) -> list[str]:
        return [_text(n) for n in self._networks]

    async def load(self) -> None:
        saved = await self._db.get_setting(SETTING)
        if saved is not None:
            self.mode = ProxyMode(saved["mode"])
            self._networks = tuple(ipaddress.ip_network(p) for p in saved["proxies"])
        elif OLD_VARIABLE in os.environ:
            await self._import_variable(os.environ[OLD_VARIABLE])

    async def _import_variable(self, value: str) -> None:
        """Take over the environment variable, once."""
        entries = [e.strip() for e in value.split(",") if e.strip()]
        if "*" in entries:
            entries = ["0.0.0.0/0", "::/0"]
        valid = []
        for entry in entries:
            try:
                valid.append(_text(_network(entry)))
            except ValueError:
                log.warning("proxies.import_skipped_entry", variable=OLD_VARIABLE)
        # Nothing usable: trust no proxy, as before, rather than any private one.
        await self.save(ProxyMode.LISTED if valid else ProxyMode.NONE, valid)
        log.info("proxies.imported", variable=OLD_VARIABLE, hint="it can be removed now")

    async def save(self, mode: ProxyMode, proxies: list[str]) -> None:
        """Takes effect at once. The list is only used, and kept, in LISTED mode."""
        networks = tuple(dict.fromkeys(_network(p) for p in proxies))
        if mode is not ProxyMode.LISTED:
            networks = ()
        elif not networks:
            raise ValueError("Enter at least one proxy address.")
        elif len(networks) > MAX_PROXIES:
            raise ValueError(f"Enter at most {MAX_PROXIES} proxies. A network counts as one.")
        before = self._describe()
        await self._db.set_setting(SETTING, {"mode": mode, "proxies": [_text(n) for n in networks]})
        self.mode, self._networks = mode, networks
        if self._describe() != before:
            await self._audit.record(
                "settings.changed", "Trusted reverse proxies", old=before, new=self._describe()
            )

    def _describe(self) -> str:
        if self.mode is ProxyMode.LISTED:
            return ", ".join(self.listed)
        return "any private address" if self.mode is ProxyMode.PRIVATE else "none"

    # ------------------------------------------------------------------ per request
    def trusts(self, peer: str) -> bool:
        address = _address(peer)
        if address is None or self.mode is ProxyMode.NONE:
            return False
        if self.mode is ProxyMode.PRIVATE:
            return address.is_private
        return self._is_listed(address)

    def client(self, forwarded_for: str) -> str | None:
        """The client in an ``X-Forwarded-For`` header from a trusted peer.

        Every proxy adds the address it was reached from at the end. So go back
        from there, past the listed proxies; what comes before may be made up.
        """
        found = None
        for entry in reversed(forwarded_for.split(",")):
            address = _address(_without_port(entry.strip()))
            if address is None:
                break
            found = address
            if not self._is_listed(address):
                break
        return str(found) if found else None

    def _is_listed(self, address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        return any(address in n for n in self._networks)


def _network(text: str) -> Network:
    try:
        return ipaddress.ip_network(text.strip())
    except ValueError as exc:
        raise ValueError(
            f"{text.strip()[:60]} is not an IP address or network, such as 192.0.2.10 or "
            "192.0.2.0/24."
        ) from exc


def _text(network: Network) -> str:
    return str(network.network_address if network.num_addresses == 1 else network)


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    return mapped or ip


def _without_port(entry: str) -> str:
    if entry.startswith("["):  # [IPv6]:port
        return entry[1:].partition("]")[0]
    return entry.partition(":")[0] if entry.count(":") == 1 else entry
