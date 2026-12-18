"""LDAP login against ldap3's in-memory mock directory."""

from __future__ import annotations

import pytest
from ldap3 import MOCK_SYNC, Server

from conftest import BASE, SERVICE_DN
from majakka.core.auth.providers.ldap import GENERIC, LdapAuthenticator, LdapConfig


@pytest.fixture
def server(ldap_server: Server) -> Server:
    return ldap_server


def _auth(server: Server, **overrides: object) -> LdapAuthenticator:
    values = {
        **GENERIC.values,
        "servers": ["ldap://mock"],
        "encryption": "none",
        "base_dn": BASE,
        "bind_dn": SERVICE_DN,
        **overrides,
    }
    cfg = LdapConfig.model_validate(values)
    return LdapAuthenticator(
        cfg, "service-password", server_factory=lambda _uri: server, strategy=MOCK_SYNC
    )


def test_login_with_group_search(server: Server) -> None:
    ident = _auth(server).authenticate_sync("alice", "alice-password-1")
    assert ident is not None
    assert ident.username == "alice"
    assert ident.display_name == "Alice Admin"
    assert {"lab-admins", "staff"} <= set(ident.groups)
    assert f"cn=lab-admins,ou=groups,{BASE}" in ident.groups  # DN form too


def test_login_with_memberof(server: Server) -> None:
    ident = _auth(server, group_mode="memberof").authenticate_sync("alice", "alice-password-1")
    assert ident is not None
    assert "lab-admins" in ident.groups


def test_wrong_and_empty_password_rejected(server: Server) -> None:
    auth = _auth(server)
    assert auth.authenticate_sync("alice", "wrong-password") is None
    # An empty password must never reach the server (unauthenticated bind).
    assert auth.authenticate_sync("alice", "") is None
    assert auth.authenticate_sync("nobody", "whatever-password") is None


def test_filter_injection_is_escaped(server: Server) -> None:
    # Unescaped, "*" would match every user; escaped it matches nobody.
    assert _auth(server).authenticate_sync("*", "alice-password-1") is None
    assert _auth(server).authenticate_sync("alice)(uid=*", "alice-password-1") is None


def test_connection_test_report(server: Server) -> None:
    report = _auth(server).test_sync("bob")
    assert report.ok
    assert report.identity is not None and "staff" in report.identity.groups
    bad = _auth(server, bind_dn="cn=nobody," + BASE).test_sync()
    assert not bad.ok


def test_config_validation() -> None:
    with pytest.raises(ValueError):
        LdapConfig.model_validate(
            {**GENERIC.values, "servers": ["dc01.example.lan"], "base_dn": BASE}
        )
