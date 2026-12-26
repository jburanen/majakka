"""Guided Authentik setup: answers -> blueprint -> connect."""

from __future__ import annotations

from dataclasses import replace
from html import unescape
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from
from majakka.core.auth.providers import SPECS, ProviderType, oidc, saml
from majakka.core.auth.providers.oidc import OidcConfig
from majakka.core.auth.providers.saml import SamlConfig
from majakka.core.auth.service import AuthError
from majakka.core.auth.urls import parse_origin

FORM = "/settings/auth/authentik"
PUBLIC = "https://majakka.example.lan"
ANSWERS = {
    "public_url": PUBLIC,
    "authentik_host": "auth.example.lan",
    "administrator_groups": "lab-admins",
}


def _auth(c: TestClient) -> Any:
    return c.app.state.runtime.auth  # type: ignore[attr-defined]


def _providers(c: TestClient) -> list[Any]:
    return c.portal.call(_auth(c).list_providers)  # type: ignore[union-attr,no-any-return]


def _post(c: TestClient, path: str, page: str, data: dict[str, str], **headers: str) -> Any:
    return c.post(
        path,
        data={**data, "csrf": csrf_from(c, page)},
        headers=headers,
        follow_redirects=False,
    )


def _answer(c: TestClient, type_: str, form: str = FORM, **changes: str) -> Any:
    return _post(c, form, f"{form}?type={type_}", {**ANSWERS, "type": type_, **changes})


@pytest.fixture
def authentik_up(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """Stand-in for Authentik; SAML counts as available without native xmlsec."""
    state = {"imported": False}

    def check() -> None:
        if not state["imported"]:
            raise ValueError("HTTP 404")

    async def discovery(cfg: OidcConfig) -> None:
        assert cfg.discovery_url.startswith("https://auth.example.lan/application/o/majakka/")
        check()

    def metadata(cfg: SamlConfig) -> SamlConfig:
        assert cfg.idp_metadata_url.startswith("https://auth.example.lan/application/saml/")
        check()
        return cfg.model_copy(
            update={
                "idp_entity_id": "authentik",
                "idp_sso_url": "https://auth.example.lan/sso",
                "idp_x509_cert": "CERT",
            }
        )

    monkeypatch.setattr(oidc, "check_discovery", discovery)
    monkeypatch.setattr(saml, "fill_from_metadata", metadata)
    spec = SPECS[ProviderType.SAML]
    monkeypatch.setitem(SPECS, ProviderType.SAML, replace(spec, available=True))
    return state


def test_saml_from_answers_to_connected(client: TestClient, authentik_up: dict[str, bool]) -> None:
    c = client
    r = _answer(c, "saml")
    rec = _providers(c)[0]
    connect = f"/settings/auth/providers/{rec.id}/connect"
    assert r.status_code == 303 and r.headers["location"] == connect
    assert not rec.enabled and rec.role_mapping["administrator_groups"] == ["lab-admins"]
    page = c.get(connect).text
    assert "docs.goauthentik.io" in page and "https://auth.example.lan/if/admin/" in page
    blueprint = c.get(f"/settings/auth/providers/{rec.id}/authentik-blueprint").text
    assert f"{PUBLIC}/auth/saml/{rec.id}/acs" in blueprint
    assert "continue setup" in c.get("/settings/auth").text

    # Not imported yet: a clear error, and nobody is offered a broken button.
    r = _post(c, connect, connect, {})
    assert r.status_code == 400 and "blueprint import succeeded" in r.text
    assert not _providers(c)[0].enabled

    authentik_up["imported"] = True
    assert _post(c, connect, connect, {}).headers["location"] == "/settings/auth"
    rec = _providers(c)[0]
    assert rec.enabled and rec.config["idp_entity_id"] == "authentik"
    assert rec.config["groups_attribute"] == "http://schemas.xmlsoap.org/claims/Group"
    assert "continue setup" not in c.get("/settings/auth").text


def test_oidc_needs_the_client_secret(client: TestClient, authentik_up: dict[str, bool]) -> None:
    c = client
    authentik_up["imported"] = True
    connect = _answer(c, "oidc").headers["location"]
    assert "Paste the client secret" in _post(c, connect, connect, {"client_secret": ""}).text
    r = _post(c, connect, connect, {"client_secret": "s3cret-from-authentik"})
    assert r.status_code == 303
    rec = _providers(c)[0]
    assert rec.enabled and "s3cret" not in str(rec.config)
    assert _auth(c).secret(rec, "client_secret") == "s3cret-from-authentik"


def test_guided_setup_in_the_wizard(
    fresh_client: TestClient, authentik_up: dict[str, bool]
) -> None:
    c = fresh_client
    assert c.get("/setup/authentik", follow_redirects=False).headers["location"] == "/setup"
    _post(c, "/setup", "/setup", {"token": "test-setup-token"})
    admin = {
        "username": "admin",
        "password": ADMIN_PASSWORD,
        "password_confirm": ADMIN_PASSWORD,
    }
    _post(c, "/setup/admin", "/setup/admin", admin)
    # How to sign in first, then the provider: Authentik steers to the blueprint.
    assert "blueprint" not in c.get("/setup/method").text
    saml_providers = unescape(c.get("/setup/method?type=saml").text)
    assert "/setup/authentik?type=saml" in saml_providers
    assert "/setup/provider?type=saml&preset=authentik&advanced=1" in saml_providers
    assert "/setup/provider?type=saml&preset=entra_id" in saml_providers
    assert c.get("/setup/method?type=nope").status_code == 404
    r = c.get("/setup/authentik/connect", follow_redirects=False)
    assert r.headers["location"] == "/setup/method"

    r = _answer(c, "saml", "/setup/authentik")
    assert r.headers["location"] == "/setup/authentik/connect"
    # "Finish later" leads to a finish page that says what is missing.
    assert "not connected yet" in c.get("/setup/finish").text
    assert f"{PUBLIC}/auth/saml/" in c.get("/setup/authentik-blueprint").text
    authentik_up["imported"] = True
    r = _post(c, "/setup/authentik/connect", "/setup/authentik/connect", {})
    assert r.headers["location"] == "/setup/finish"
    assert "not connected yet" not in c.get("/setup/finish").text


def test_changing_answers_does_not_duplicate(
    client: TestClient, authentik_up: dict[str, bool]
) -> None:
    c = client
    connect = _answer(c, "saml").headers["location"]
    assert 'value="auth.example.lan"' in c.get(f"{FORM}?type=saml").text
    _answer(c, "saml", read_only_groups="staff")
    assert [p.role_mapping["read_only_groups"] for p in _providers(c)] == [["staff"]]
    # Once connected, the same Authentik cannot be added a second time.
    authentik_up["imported"] = True
    _post(c, connect, connect, {})
    again = _answer(c, "saml")
    assert again.status_code == 400 and "already set up" in again.text
    assert len(_providers(c)) == 1


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"public_url": "http://majakka.example.lan"}, "SAML sign-in needs https"),
        ({"public_url": "https://majakka.example.lan/app"}, "without a path"),
        ({"authentik_host": ""}, "enter where Authentik runs"),
        ({"administrator_groups": ""}, "Map at least one group"),
    ],
)
def test_bad_answers_save_nothing(
    client: TestClient, authentik_up: dict[str, bool], changes: dict[str, str], message: str
) -> None:
    r = _answer(client, "saml", **changes)
    assert r.status_code == 400 and message in r.text
    assert _providers(client) == [] and _auth(client).public_url is None


def test_address_must_match_the_scheme_in_use(
    client: TestClient, authentik_up: dict[str, bool]
) -> None:
    data = {**ANSWERS, "type": "saml"}
    r = _post(client, FORM, FORM, data, origin="http://majakka.example.lan")
    assert r.status_code == 400 and "you have it open at http://majakka.example.lan" in r.text


def test_guided_setup_needs_administrator(reader_client: TestClient) -> None:
    assert reader_client.get(FORM).status_code == 403
    assert reader_client.post(FORM).status_code == 403
    assert reader_client.post("/settings/auth/providers/1/connect").status_code == 403


def test_public_url_overrides_the_configured_one(client: TestClient) -> None:
    c, auth = client, _auth(client)
    assert auth.base_url == "http://localhost:8080"
    assert "data-browser-origin" in c.get(f"{FORM}?type=oidc").text
    c.portal.call(auth.set_public_url, PUBLIC)  # type: ignore[union-attr]
    assert auth.base_url == PUBLIC
    assert "data-browser-origin" not in c.get(f"{FORM}?type=oidc").text
    auth.public_url = None
    c.portal.call(auth.init)  # type: ignore[union-attr]  # as after a restart
    assert auth.base_url == PUBLIC
    with pytest.raises(AuthError):
        c.portal.call(auth.set_public_url, "not a url")  # type: ignore[union-attr]


def test_session_cookie_is_secure_on_the_public_address(setup_client: TestClient) -> None:
    c = setup_client
    c.portal.call(_auth(c).set_public_url, PUBLIC)  # type: ignore[union-attr]
    public = c.get("/login", headers={"host": "majakka.example.lan"})
    assert "; secure" in public.headers["set-cookie"].lower()
    # The direct address still works over http, so nobody is locked out.
    assert "; secure" not in c.get("/login").headers["set-cookie"].lower()


def test_parse_origin() -> None:
    assert parse_origin(" Majakka.example.lan ") == PUBLIC
    assert parse_origin("https://majakka.example.lan:443/") == PUBLIC
    assert parse_origin("http://192.0.2.1:8080") == "http://192.0.2.1:8080"
    for bad in ("", "https://u:p@host", "https://host/x", "javascript:alert(1)"):
        assert parse_origin(bad) is None
