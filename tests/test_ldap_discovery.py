"""LDAP / AD discovery with fake DNS and RootDSE answers."""

from __future__ import annotations

import pytest
from ldap3.core.exceptions import LDAPException, LDAPSocketOpenError

from majakka.core.auth.providers.ldap_discovery import (
    AD_CAPABILITY_OID,
    STARTTLS_OID,
    DiscoveryError,
    RootDse,
    SrvRecord,
    discover,
    domain_to_dn,
)

AD_DSE: RootDse = {
    "defaultNamingContext": ["DC=corp,DC=example,DC=lan"],
    "dnsHostName": ["dc01.corp.example.lan"],
    "supportedCapabilities": [AD_CAPABILITY_OID],
    "supportedExtension": [STARTTLS_OID],
    "domainFunctionality": ["7"],
    "isGlobalCatalogReady": ["TRUE"],
}
DC_SRV = [
    (0, 100, 389, "dc02.corp.example.lan."),
    (0, 200, 389, "dc01.corp.example.lan."),
    (10, 100, 389, "dc-far.corp.example.lan."),
]


def fake_srv(answers: dict[str, list[SrvRecord]]):  # type: ignore[no-untyped-def]
    def lookup(name: str, _timeout: float) -> list[SrvRecord]:
        return answers.get(name, [])

    return lookup


def fake_dse(dse: RootDse, *, ldaps: bool = True, plain: bool = True):  # type: ignore[no-untyped-def]
    def read(uri: str, _verify: bool, _ca: str, _timeout: int) -> RootDse:
        is_ldaps = uri.startswith("ldaps://")
        if (is_ldaps and not ldaps) or (not is_ldaps and not plain):
            raise LDAPSocketOpenError(f"cannot reach {uri}")
        return dse

    return read


def test_domain_to_dn() -> None:
    assert domain_to_dn("corp.example.lan") == "DC=corp,DC=example,DC=lan"


def test_active_directory_with_ldaps() -> None:
    r = discover(
        "Corp.Example.LAN",
        srv_lookup=fake_srv({"_ldap._tcp.dc._msdcs.corp.example.lan": DC_SRV}),
        root_dse=fake_dse(AD_DSE),
    )
    assert r.ok
    # Priority first, then the higher weight.
    assert r.values == {
        "servers": [
            "ldaps://dc01.corp.example.lan",
            "ldaps://dc02.corp.example.lan",
            "ldaps://dc-far.corp.example.lan",
        ],
        "encryption": "ldaps",
        "base_dn": "DC=corp,DC=example,DC=lan",
    }
    text = " ".join(r.steps)
    assert "Active Directory domain controller" in text and "2016" in text
    assert "global catalog" in text


def test_falls_back_to_starttls_when_ldaps_fails() -> None:
    r = discover(
        "corp.example.lan",
        srv_lookup=fake_srv({"_ldap._tcp.dc._msdcs.corp.example.lan": DC_SRV}),
        root_dse=fake_dse(AD_DSE, ldaps=False),
    )
    assert r.ok
    assert r.values["encryption"] == "starttls"
    assert r.values["servers"][0] == "ldap://dc01.corp.example.lan"


def test_no_encryption_is_not_chosen_silently() -> None:
    dse = {**AD_DSE, "supportedExtension": []}
    r = discover(
        "corp.example.lan",
        srv_lookup=fake_srv({"_ldap._tcp.dc._msdcs.corp.example.lan": DC_SRV}),
        root_dse=fake_dse(dse, ldaps=False),
    )
    assert not r.ok
    assert "encryption" not in r.values  # the form keeps its current choice
    assert "No working encryption" in " ".join(r.steps)


def test_generic_ldap_srv_and_naming_context() -> None:
    dse: RootDse = {
        "namingContexts": ["dc=example,dc=lan"],
        "supportedExtension": [STARTTLS_OID],
        "vendorName": ["OpenLDAP"],
    }
    r = discover(
        "example.lan",
        srv_lookup=fake_srv({"_ldap._tcp.example.lan": [(0, 0, 389, "ldap.example.lan.")]}),
        root_dse=fake_dse(dse, ldaps=False),
    )
    assert r.ok
    assert r.values == {
        "servers": ["ldap://ldap.example.lan"],
        "encryption": "starttls",
        "base_dn": "dc=example,dc=lan",
    }


def test_server_uri_skips_dns() -> None:
    def no_dns(_name: str, _timeout: float) -> list[SrvRecord]:
        raise AssertionError("DNS must not be queried for a URI")

    r = discover("ldaps://dc01.example.lan", srv_lookup=no_dns, root_dse=fake_dse(AD_DSE))
    assert r.ok and r.values["servers"] == ["ldaps://dc01.example.lan"]


def test_base_dn_guessed_when_root_dse_unreadable() -> None:
    def unreachable(uri: str, *_args: object) -> RootDse:
        raise LDAPException(f"refused: {uri}")

    r = discover(
        "corp.example.lan",
        srv_lookup=fake_srv({"_ldap._tcp.dc._msdcs.corp.example.lan": DC_SRV}),
        root_dse=unreachable,
    )
    assert not r.ok
    assert r.values["base_dn"] == "DC=corp,DC=example,DC=lan"
    assert "guessed" in " ".join(r.steps)


def test_no_srv_records() -> None:
    r = discover("example.lan", srv_lookup=fake_srv({}), root_dse=fake_dse(AD_DSE))
    assert not r.ok and not r.values
    assert "No example.lan LDAP servers found" in r.steps[0]


def test_dns_failure_is_reported() -> None:
    def broken(name: str, _timeout: float) -> list[SrvRecord]:
        raise DiscoveryError(f"DNS lookup of {name} failed: timeout")

    r = discover("example.lan", srv_lookup=broken, root_dse=fake_dse(AD_DSE))
    assert not r.ok and "timeout" in r.steps[0]


@pytest.mark.parametrize(
    "target", ["", "not a domain", "http://example.lan", "ldap://", "-bad-.lan", "a..b"]
)
def test_rejects_bad_targets(target: str) -> None:
    r = discover(target, srv_lookup=fake_srv({}), root_dse=fake_dse(AD_DSE))
    assert not r.ok and not r.values
    assert "Enter a domain" in r.steps[0]
