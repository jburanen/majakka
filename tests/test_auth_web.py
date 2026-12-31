"""End-to-end: first-run wizard, sign-in, RBAC, settings pages."""

from __future__ import annotations

import re
from html import unescape
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from ldap3 import MOCK_SYNC, Server

from conftest import ADMIN_PASSWORD, BASE, READER_PASSWORD, SERVICE_DN, csrf_from, login
from majakka.config import Settings
from majakka.core.auth.models import Role, RoleMapping
from majakka.core.auth.providers import ProviderType
from majakka.core.auth.providers.ldap import (
    ACTIVE_DIRECTORY,
    GENERIC,
    LdapAuthenticator,
    LdapConfig,
)
from majakka.core.auth.providers.ldap_discovery import DiscoveryReport
from majakka.core.auth.providers.oidc import AUTHENTIK as OIDC_AUTHENTIK
from majakka.core.auth.service import AuthError, AuthService, LocalAuthMode


def _auth(client: TestClient) -> AuthService:
    return client.app.state.runtime.auth  # type: ignore[attr-defined,no-any-return]


def _post(client: TestClient, path: str, form_page: str, data: dict[str, Any]) -> Any:
    return client.post(
        path, data={**data, "csrf": csrf_from(client, form_page)}, follow_redirects=False
    )


# ------------------------------------------------------------------ first-run wizard


def test_first_run_wizard(fresh_client: TestClient) -> None:
    c = fresh_client
    assert c.get("/", follow_redirects=False).headers["location"] == "/setup"
    assert c.get("/api/hosts").status_code == 503
    assert c.get("/api/health").status_code == 200
    assert c.get("/setup/admin", follow_redirects=False).headers["location"] == "/setup"

    r = _post(c, "/setup", "/setup", {"token": "wrong"})
    assert r.headers["location"] == "/setup"
    r = _post(c, "/setup", "/setup", {"token": "test-setup-token"})
    assert r.headers["location"] == "/setup/admin"

    weak = _post(
        c,
        "/setup/admin",
        "/setup/admin",
        {"username": "admin", "password": "short", "password_confirm": "short"},
    )
    assert weak.status_code == 400 and "at least 12" in weak.text
    ok = _post(
        c,
        "/setup/admin",
        "/setup/admin",
        {"username": "Admin", "password": ADMIN_PASSWORD, "password_confirm": ADMIN_PASSWORD},
    )
    assert ok.headers["location"] == "/setup/method"

    method = c.get("/setup/method").text
    assert method.index("type=ldap") < method.index("type=oidc")
    providers = c.get("/setup/method?type=ldap").text
    assert "Set up with discovery" in providers and "Generic LDAP" in providers
    assert "local accounts only" in method
    form = c.get("/setup/provider?type=ldap&preset=active_directory&advanced=1").text
    assert "sAMAccountName" in form  # AD preset values prefilled

    done = _post(c, "/setup/finish", "/setup/finish", {})
    assert done.headers["location"] == "/login"
    assert _auth(c).setup_complete
    login(c, "admin", ADMIN_PASSWORD)  # username was lower-cased
    users = c.portal.call(_auth(c).list_local_users)  # type: ignore[union-attr]
    assert users[0].break_glass and users[0].role == Role.ADMINISTRATOR
    # The wizard is closed for good.
    assert c.get("/setup", follow_redirects=False).headers["location"] == "/"


# ------------------------------------------------------------------ RBAC


def test_api_requires_sign_in(setup_client: TestClient) -> None:
    assert setup_client.get("/api/hosts").status_code == 401
    r = setup_client.get("/settings/auth", follow_redirects=False)
    assert r.headers["location"].startswith("/login?next=/settings/auth")


def test_read_only_user(reader_client: TestClient) -> None:
    c = reader_client
    assert c.get("/api/hosts").status_code == 200
    assert c.get("/api/auth/me").json()["role"] == "read-only"
    assert c.post("/api/hosts/refresh").status_code == 403
    assert c.post("/api/jobs", json={"kind": "patch.check", "hosts": ["t1"]}).status_code == 403
    assert c.get("/settings/auth").status_code == 403


def test_administrator(client: TestClient) -> None:
    assert client.post("/api/hosts/refresh").status_code == 200
    assert client.get("/settings/auth").status_code == 200
    # The "use an identity provider" nudge shows while only local accounts exist.
    assert "set up LDAP / Active Directory, OIDC or SAML" in client.get("/").text


def test_open_redirect_and_csrf(setup_client: TestClient) -> None:
    c = setup_client
    token = csrf_from(c, "/login")
    r = c.post(
        "/login",
        data={
            "username": "admin",
            "password": ADMIN_PASSWORD,
            "csrf": token,
            "next": "//evil.example",
        },
        follow_redirects=False,
    )
    assert r.headers["location"] == "/"
    assert c.post("/logout", data={}, follow_redirects=False).status_code == 400  # no CSRF token
    r = _post(c, "/logout", "/", {})
    assert r.headers["location"] == "/login"
    assert c.get("/api/auth/me").status_code == 401


def test_the_page_asked_for_keeps_its_parameters(setup_client: TestClient) -> None:
    c = setup_client
    data = {"username": "admin", "password": "wrong", "next": "/jobs?a=1&b=2"}
    r = _post(c, "/login", "/login", data)
    assert parse_qs(urlsplit(r.headers["location"]).query)["next"] == ["/jobs?a=1&b=2"]


def _me(client: TestClient, cookie: str) -> int:
    """With a copy of a session cookie, as from another browser."""
    client.cookies.clear()
    status = client.get("/api/auth/me", headers={"cookie": cookie}).status_code
    client.cookies.clear()
    return int(status)


def _cookie(client: TestClient) -> str:
    return "; ".join(f"{k}={v}" for k, v in client.cookies.items())


def test_sign_out_ends_the_session_everywhere(client: TestClient) -> None:
    first = _cookie(client)
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    second = _cookie(client)
    _post(client, "/logout", "/", {})
    assert _me(client, second) == 401
    assert _me(client, first) == 200  # another session of the same user
    auth = _auth(client)
    auth._ended.clear()
    client.portal.call(auth.init)  # type: ignore[union-attr]  # as after a restart
    assert _me(client, second) == 401


def test_a_new_password_ends_the_other_sessions(client: TestClient) -> None:
    copy = _cookie(client)
    page = "/settings/auth/users/admin"
    new = {"role": "administrator", "break_glass": "1", "password": "another-long-password"}
    assert _post(client, page, page, new).headers["location"] == "/settings/auth"
    assert client.get("/api/auth/me").status_code == 200  # who changed it stays signed in
    assert _me(client, copy) == 401


def test_disabling_an_account_ends_its_sessions(reader_client: TestClient) -> None:
    c = reader_client
    for disabled in (True, False):
        c.portal.call(  # type: ignore[union-attr]
            lambda d=disabled: _auth(c).update_local_user("reader", disabled=d)
        )
    assert c.get("/api/auth/me").status_code == 401


def test_unknown_names_take_as_long_with_sso(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _save_oidc(client, "authentik")
    checked: list[str | None] = []

    def verify(password_hash: str | None, password: str) -> bool:
        checked.append(password_hash)
        return False

    monkeypatch.setattr("majakka.core.auth.service.verify_password", verify)
    client.portal.call(  # type: ignore[union-attr]
        lambda: _auth(client).login_password("nobody", "x", "198.51.100.7")
    )
    assert checked == [None]


def test_deleted_local_user_loses_session(reader_client: TestClient) -> None:
    c = reader_client
    c.portal.call(_auth(c).delete_local_user, "reader")  # type: ignore[union-attr]
    assert c.get("/api/auth/me").status_code == 401


def test_last_break_glass_admin_is_protected(client: TestClient) -> None:
    auth = _auth(client)
    with pytest.raises(AuthError):
        client.portal.call(auth.delete_local_user, "admin")  # type: ignore[union-attr]
    with pytest.raises(AuthError):
        client.portal.call(lambda: auth.update_local_user("admin", role=Role.READ_ONLY))  # type: ignore[union-attr]


def test_login_throttle(setup_client: TestClient) -> None:
    c = setup_client
    for _ in range(5):
        token = csrf_from(c, "/login")
        c.post("/login", data={"username": "admin", "password": "nope-nope-nope", "csrf": token})
    token = csrf_from(c, "/login")
    r = c.post("/login", data={"username": "admin", "password": ADMIN_PASSWORD, "csrf": token})
    assert "Too many failed attempts" in r.text


# ------------------------------------------------------------------ LDAP via the web UI


@pytest.fixture
def ldap_client(
    client: TestClient, ldap_server: Server, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    """Admin signed in; one LDAP login method backed by the mock directory."""

    def patched(self: AuthService, cfg: LdapConfig, bind_password: str) -> LdapAuthenticator:
        return LdapAuthenticator(
            cfg, bind_password, server_factory=lambda _uri: ldap_server, strategy=MOCK_SYNC
        )

    monkeypatch.setattr(AuthService, "make_ldap_authenticator", patched)
    data = {
        "type": "ldap",
        "preset": "generic",
        "name": "Lab directory",
        "enabled": "on",
        **{k: v for k, v in GENERIC.values.items() if isinstance(v, str)},
        "servers": "ldap://mock",
        "encryption": "none",
        "base_dn": BASE,
        "bind_dn": SERVICE_DN,
        "bind_password": "service-password",
        "read_only_groups": "staff",
        "administrator_groups": "lab-admins",
    }
    r = _post(
        client, "/settings/auth/providers/new", "/settings/auth/providers/new?type=ldap", data
    )
    assert r.status_code == 303, r.text
    return client


def test_provider_secret_is_vaulted(ldap_client: TestClient) -> None:
    c = ldap_client
    rec = c.portal.call(_auth(c).list_providers)[0]  # type: ignore[union-attr]
    assert rec.config["bind_password"] == f"auth.provider.{rec.id}.bind_password"
    assert "service-password" not in str(rec.config)
    page = c.get(f"/settings/auth/providers/{rec.id}").text
    assert "service-password" not in page and "saved: leave empty to keep" in page
    # Saving again without re-entering the password keeps it.
    data = {
        "name": "Lab directory",
        "enabled": "on",
        "servers": "ldap://mock",
        "encryption": "none",
        "base_dn": BASE,
        "bind_dn": SERVICE_DN,
        **{k: v for k, v in GENERIC.values.items() if isinstance(v, str) and k != "encryption"},
        "read_only_groups": "staff",
        "administrator_groups": "lab-admins",
    }
    r = _post(c, f"/settings/auth/providers/{rec.id}", f"/settings/auth/providers/{rec.id}", data)
    assert r.status_code == 303
    assert (
        _auth(c).secret(c.portal.call(_auth(c).get_provider, rec.id), "bind_password")
        == "service-password"
    )  # type: ignore[union-attr]


def test_the_master_key_is_not_for_login_methods(
    ldap_client: TestClient, settings: Settings
) -> None:
    c = ldap_client
    settings.secrets_dir.mkdir()
    (settings.secrets_dir / "majakka_secret_key").write_text("k" * 40, encoding="utf-8")
    rec = c.portal.call(_auth(c).list_providers)[0]  # type: ignore[union-attr]
    path = f"/settings/auth/providers/{rec.id}"
    data = {
        "name": rec.name,
        "enabled": "on",
        **{k: v for k, v in rec.config.items() if isinstance(v, str)},
        "servers": "ldap://mock",
        "read_only_groups": "staff",
        "administrator_groups": "lab-admins",
    }
    for ref in ("majakka_secret_key", "key"):
        data["bind_password"] = f"secret:{ref}"
        assert "the master key cannot be used" in _post(c, path, path, data).text
        tested = _post(c, path, path, {**data, "action": "test", "test_username": "bob"})
        assert "The referenced secret was not found." in tested.text
    now = c.portal.call(_auth(c).get_provider, rec.id)  # type: ignore[union-attr]
    assert now.config["bind_password"] == rec.config["bind_password"]


def test_ldap_test_button(ldap_client: TestClient) -> None:
    c = ldap_client
    rec = c.portal.call(_auth(c).list_providers)[0]  # type: ignore[union-attr]
    data = {
        "action": "test",
        "test_username": "bob",
        "name": rec.name,
        "enabled": "on",
        **{k: v for k, v in rec.config.items() if isinstance(v, str)},
        "servers": "ldap://mock",
        "bind_password": "",
        "read_only_groups": "staff",
        "administrator_groups": "lab-admins",
    }
    page = _post(
        c, f"/settings/auth/providers/{rec.id}", f"/settings/auth/providers/{rec.id}", data
    )
    assert page.status_code == 200
    assert "Resulting role: <strong>read-only</strong>" in page.text


@pytest.mark.parametrize(
    ("username", "password", "role"),
    [
        ("alice", "alice-password-1", "administrator"),  # staff + lab-admins: higher wins
        ("bob", "bob-password-123", "read-only"),
    ],
)
def test_ldap_sign_in_roles(
    ldap_client: TestClient, username: str, password: str, role: str
) -> None:
    c = ldap_client
    _post(c, "/logout", "/", {})
    login(c, username, password)
    me = c.get("/api/auth/me").json()
    assert me["role"] == role and me["provider"] == "Lab directory"


def test_ldap_user_without_groups_is_refused(ldap_client: TestClient) -> None:
    c = ldap_client
    _post(c, "/logout", "/", {})
    token = csrf_from(c, "/login")
    r = c.post("/login", data={"username": "carol", "password": "carol-password-1", "csrf": token})
    assert "not in any group allowed" in r.text


def test_break_glass_only_mode(ldap_client: TestClient) -> None:
    c = ldap_client
    r = _post(c, "/settings/auth/local-mode", "/settings/auth", {"mode": "break_glass_only"})
    assert r.status_code == 303
    assert c.portal.call(_auth(c).local_auth_mode) is LocalAuthMode.BREAK_GLASS_ONLY  # type: ignore[union-attr]
    _post(c, "/logout", "/", {})
    token = csrf_from(c, "/login")
    r = c.post("/login", data={"username": "reader", "password": READER_PASSWORD, "csrf": token})
    assert "restricted to break-glass" in r.text
    login(c, "admin", ADMIN_PASSWORD)  # break-glass still works


def test_other_roles_end_the_sessions_of_a_login_method(ldap_client: TestClient) -> None:
    c = ldap_client
    login(c, "alice", "alice-password-1")
    auth = _auth(c)
    rec = c.portal.call(auth.list_providers)[0]  # type: ignore[union-attr]

    def save(mapping: RoleMapping) -> None:
        c.portal.call(  # type: ignore[union-attr]
            lambda: auth.save_provider(
                rec.id,
                type_=ProviderType.LDAP,
                name=rec.name,
                preset=rec.preset,
                enabled=True,
                config=rec.config,
                new_secrets={},
                mapping=mapping,
            )
        )

    save(RoleMapping.model_validate(rec.role_mapping))
    assert c.get("/api/auth/me").status_code == 200  # nothing changed
    save(RoleMapping(read_only_groups=["lab-admins"]))
    assert c.get("/api/auth/me").status_code == 401


def test_mapping_required(client: TestClient) -> None:
    with pytest.raises(AuthError, match="at least one group"):
        client.portal.call(
            lambda: _auth(client).save_provider(  # type: ignore[union-attr]
                None,
                type_=ProviderType.OIDC,
                name="x",
                preset="generic",
                enabled=True,
                config={
                    "discovery_url": "https://idp.example.lan/.well-known/openid-configuration",
                    "client_id": "majakka",
                },
                new_secrets={},
                mapping=RoleMapping(),
            )
        )


def test_providers_table_lists_types(ldap_client: TestClient) -> None:
    page = ldap_client.get("/settings/auth").text
    assert "Lab directory" in page and "LDAP / Active Directory" in page
    rec = ldap_client.portal.call(_auth(ldap_client).list_providers)[0]  # type: ignore[union-attr]
    _post(ldap_client, f"/settings/auth/providers/{rec.id}/delete", "/settings/auth", {})
    assert not ldap_client.portal.call(_auth(ldap_client).list_providers)  # type: ignore[union-attr]


def test_ldap_discover_button_fills_the_form(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, bool]] = []

    async def fake(
        self: AuthService, target: str, *, verify_tls: bool, ca_cert_file: str, timeout: int
    ) -> DiscoveryReport:
        calls.append((target, verify_tls))
        return DiscoveryReport(
            ok=True,
            steps=["DNS lists 2 Active Directory domain controller server(s)."],
            values={
                "servers": ["ldaps://dc01.example.lan", "ldaps://dc02.example.lan"],
                "encryption": "ldaps",
                "base_dn": "DC=example,DC=lan",
            },
        )

    monkeypatch.setattr(AuthService, "discover_ldap", fake)
    page = "/settings/auth/providers/new?type=ldap&preset=active_directory"
    r = _post(
        client,
        "/settings/auth/providers/new",
        page,
        {
            "action": "discover",
            "type": "ldap",
            "preset": "active_directory",
            "name": "Corp AD",
            "enabled": "on",
            "discover_target": "example.lan",
            # A browser posts every field, including the preset's values.
            **{k: v for k, v in ACTIVE_DIRECTORY.values.items() if isinstance(v, str)},
            "verify_tls": "on",
            "timeout": "10",
        },
    )
    assert r.status_code == 200
    assert calls == [("example.lan", True)]
    assert "ldaps://dc01.example.lan\nldaps://dc02.example.lan" in r.text
    assert 'value="DC=example,DC=lan"' in r.text
    assert "domain controller server(s)" in r.text
    assert 'value="example.lan"' in r.text  # the target stays in the box
    assert "(&amp;(objectCategory=person)" in r.text  # preset values kept
    assert client.portal.call(_auth(client).list_providers) == []  # type: ignore[union-attr]


# ------------------------------------------------------------------ Authentik blueprints


def _save_oidc(client: TestClient, preset: str) -> int:
    rec = client.portal.call(  # type: ignore[union-attr]
        lambda: _auth(client).save_provider(
            None,
            type_=ProviderType.OIDC,
            name="Authentik",
            preset=preset,
            enabled=True,
            config={
                "discovery_url": "https://auth.example.lan/application/o/majakka/"
                ".well-known/openid-configuration",
                "client_id": "majakka",
            },
            new_secrets={},
            mapping=RoleMapping(administrator_groups=["lab-admins"]),
        )
    )
    return int(rec.id)


def test_password_form_is_collapsed_below_sso(client: TestClient) -> None:
    pid = _save_oidc(client, "generic")
    _post(client, "/logout", "/", {})
    page = client.get("/login").text
    section = '<details class="group" id="password-login">'
    button, form = page.index(f"/auth/oidc/{pid}/login"), page.index('name="username"')
    assert button < page.index(section) < form
    assert "autofocus" not in page

    wrong = {"username": "admin", "password": "nope-nope-nope"}
    failed = client.get(_post(client, "/login", "/login", wrong).headers["location"]).text
    assert '<details class="group" id="password-login" open>' in failed
    assert "autofocus" in failed
    login(client, "admin", ADMIN_PASSWORD)


def test_password_form_is_shown_directly_without_sso(ldap_client: TestClient) -> None:
    _post(ldap_client, "/logout", "/", {})
    page = ldap_client.get("/login").text
    assert "password-login" not in page and "autofocus" in page


def test_authentik_blueprint_download(client: TestClient) -> None:
    pid = _save_oidc(client, "authentik")
    page = client.get(f"/settings/auth/providers/{pid}").text
    assert "Download Authentik blueprint" in page and "Back on this page," in page
    r = client.get(f"/settings/auth/providers/{pid}/authentik-blueprint")
    assert r.status_code == 200
    assert "attachment" in r.headers["content-disposition"]
    assert f"/auth/oidc/{pid}/callback" in r.text
    assert "client_secret" not in r.text

    other = _save_oidc(client, "generic")
    other_page = client.get(f"/settings/auth/providers/{other}").text
    assert "Download Authentik blueprint" not in other_page
    assert client.get(f"/settings/auth/providers/{other}/authentik-blueprint").status_code == 404


def test_authentik_blueprint_needs_administrator(reader_client: TestClient) -> None:
    r = reader_client.get("/settings/auth/providers/1/authentik-blueprint", follow_redirects=False)
    assert r.status_code == 403


def test_authentik_blueprint_in_setup(fresh_client: TestClient) -> None:
    c = fresh_client
    r = c.get("/setup/authentik-blueprint", follow_redirects=False)
    assert r.headers["location"] == "/setup"
    _post(c, "/setup", "/setup", {"token": "test-setup-token"})
    _post(
        c,
        "/setup/admin",
        "/setup/admin",
        {"username": "admin", "password": ADMIN_PASSWORD, "password_confirm": ADMIN_PASSWORD},
    )
    page = "/setup/provider?type=oidc&preset=authentik"
    form = c.get(page).text
    assert "offers a blueprint" in form and "Authentik host" in form
    assert "f-discovery_url" not in form  # built from the host instead
    assert "Authentik host" not in c.get("/setup/provider?type=oidc&preset=generic").text
    missing = _post(
        c,
        "/setup/provider",
        page,
        {"type": "oidc", "preset": "authentik", "name": "A", "administrator_groups": "x"},
    )
    assert missing.status_code == 400 and "Authentik host" in missing.text
    r = _post(
        c,
        "/setup/provider",
        page,
        {
            "type": "oidc",
            "preset": "authentik",
            "name": "Authentik",
            "enabled": "on",
            "authentik_host": "auth.example.lan:9443",
            **OIDC_AUTHENTIK.values,
            "administrator_groups": "lab-admins",
        },
    )
    assert r.headers["location"] == "/setup/finish"
    finish = c.get("/setup/finish").text
    assert "Download Authentik blueprint" in finish and "After you finish setup" in finish
    bp = c.get("/setup/authentik-blueprint")
    assert bp.status_code == 200 and "authentik_providers_oauth2.oauth2provider" in bp.text
    assert "/auth/oidc/" in bp.text
    assert "https://auth.example.lan:9443/if/admin/" in finish
    rec = c.portal.call(_auth(c).list_providers)[0]  # type: ignore[union-attr]
    assert rec.config["discovery_url"] == (
        "https://auth.example.lan:9443/application/o/majakka/.well-known/openid-configuration"
    )


# ------------------------------------------------------------------ guided LDAP

LDAP_NEW = "/settings/auth/providers/new"
LDAP_GUIDE = f"{LDAP_NEW}?type=ldap&preset=generic"


def _form_values(html: str) -> dict[str, str]:
    """The hidden fields, as a browser would post them."""
    found = re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', html)
    return {k: unescape(v) for k, v in found}


def test_guided_ldap_from_domain_to_connected(
    client: TestClient, ldap_server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    ok = [False, True]

    async def discover(self: AuthService, target: str, **_: Any) -> DiscoveryReport:
        if not ok.pop(0):
            return DiscoveryReport(steps=["No servers in DNS."])
        values = {"servers": ["ldap://mock"], "encryption": "none", "base_dn": BASE}
        return DiscoveryReport(ok=True, values=values)

    def mock_directory(self: AuthService, cfg: LdapConfig, password: str) -> LdapAuthenticator:
        return LdapAuthenticator(
            cfg, password, server_factory=lambda _uri: ldap_server, strategy=MOCK_SYNC
        )

    monkeypatch.setattr(AuthService, "discover_ldap", discover)
    monkeypatch.setattr(AuthService, "make_ldap_authenticator", mock_directory)
    first = c.get(LDAP_GUIDE).text
    assert "Find your directory" in first and "User filter" not in first
    ask = {**_form_values(first), "action": "discover", "discover_target": "example.lan"}
    failed = c.post(LDAP_NEW, data=ask).text
    assert "No servers in DNS." in failed and "Find your directory" in failed
    page = c.post(LDAP_NEW, data=ask).text
    assert "Found your directory" in page and "ldap://mock" in page

    answers = {
        **_form_values(page),
        "action": "connect",
        "bind_dn": SERVICE_DN,
        "bind_password": "service-password",
        "administrator_groups": "lab-admin",  # typo
        "test_username": "alice",
    }
    typo = c.post(LDAP_NEW, data=answers)
    assert typo.status_code == 400 and "Check the group names" in typo.text
    assert "service-password" not in typo.text
    assert c.portal.call(_auth(c).list_providers) == []  # type: ignore[union-attr]

    # The advanced form takes over with everything entered so far.
    full = c.post(LDAP_NEW, data={**answers, "action": "edit"}).text
    assert "User filter" in full and SERVICE_DN in full and "ldap://mock" in full

    answers["administrator_groups"] = "lab-admins"
    r = c.post(LDAP_NEW, data=answers, follow_redirects=False)
    assert r.status_code == 303
    rec = c.portal.call(_auth(c).list_providers)[0]  # type: ignore[union-attr]
    assert rec.enabled and rec.config["verify_tls"] is True
    assert rec.config["user_filter"] == GENERIC.values["user_filter"]
    _post(c, "/logout", "/", {})
    login(c, "alice", "alice-password-1")
