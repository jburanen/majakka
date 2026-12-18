"""Authentik blueprints for the OIDC and SAML login methods."""

from __future__ import annotations

from typing import Any

import yaml

from majakka.core.auth.providers import authentik
from majakka.core.auth.providers.oidc import OidcConfig

BASE_URL = "https://majakka.example.lan/"


class _Tag:
    def __init__(self, tag: str, value: Any) -> None:
        self.tag, self.value = tag, value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Tag) and (self.tag, self.value) == (other.tag, other.value)

    def __repr__(self) -> str:
        return f"{self.tag} {self.value!r}"


class _Loader(yaml.SafeLoader):
    """Keeps Authentik's custom tags (!Find, !KeyOf) as plain values."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> _Tag:
    if isinstance(node, yaml.SequenceNode):
        return _Tag("!" + suffix, loader.construct_sequence(node, deep=True))
    assert isinstance(node, yaml.ScalarNode)
    return _Tag("!" + suffix, loader.construct_scalar(node))


_Loader.add_multi_constructor("!", _tag)


def _load(text: str) -> dict[str, Any]:
    return yaml.load(text, Loader=_Loader)  # a SafeLoader subclass


def _entries(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {e["model"]: e for e in doc["entries"]}


def _cfg(**kw: str) -> OidcConfig:
    return OidcConfig.model_validate(
        {
            "discovery_url": "https://auth.example.lan/application/o/lab-majakka/"
            ".well-known/openid-configuration",
            "client_id": "majakka",
            **kw,
        }
    )


def test_oidc_blueprint() -> None:
    doc = _load(authentik.oidc_blueprint(_cfg(), BASE_URL, 7))
    assert doc["version"] == 1
    e = _entries(doc)
    provider = e["authentik_providers_oauth2.oauth2provider"]
    attrs = provider["attrs"]
    assert provider["id"] == "provider"
    assert attrs["client_type"] == "confidential"
    assert attrs["client_id"] == "majakka"
    assert "client_secret" not in attrs  # Authentik generates it; no secrets in the file
    assert attrs["redirect_uris"] == [
        {"matching_mode": "strict", "url": "https://majakka.example.lan/auth/oidc/7/callback"}
    ]
    assert attrs["authorization_flow"] == _Tag(
        "!Find", ["authentik_flows.flow", ["slug", authentik.AUTHORIZATION_FLOW]]
    )
    assert attrs["invalidation_flow"].value[1] == ["slug", authentik.INVALIDATION_FLOW]
    scopes = [m.value[1][1] for m in attrs["property_mappings"]]
    assert "goauthentik.io/providers/oauth2/scope-profile" in scopes  # carries groups

    app = e["authentik_core.application"]
    assert app["identifiers"] == {"slug": "lab-majakka"}  # from the discovery URL
    assert app["attrs"]["provider"] == _Tag("!KeyOf", "provider")
    assert app["attrs"]["meta_launch_url"] == "https://majakka.example.lan/auth/oidc/7/login"


def test_oidc_slug_falls_back() -> None:
    cfg = _cfg(discovery_url="https://idp.example.lan/.well-known/openid-configuration")
    assert authentik.oidc_slug(cfg) == "majakka"


def test_values_are_quoted() -> None:
    cfg = _cfg(client_id='odd: "id" # not a comment')
    doc = _load(authentik.oidc_blueprint(cfg, BASE_URL, 1))
    attrs = _entries(doc)["authentik_providers_oauth2.oauth2provider"]["attrs"]
    assert attrs["client_id"] == 'odd: "id" # not a comment'


def test_saml_blueprint() -> None:
    e = _entries(_load(authentik.saml_blueprint(BASE_URL, 3)))
    attrs = e["authentik_providers_saml.samlprovider"]["attrs"]
    assert attrs["acs_url"] == "https://majakka.example.lan/auth/saml/3/acs"
    assert attrs["audience"] == "https://majakka.example.lan/auth/saml/3/metadata"
    assert attrs["sp_binding"] == "post"
    assert attrs["sign_assertion"] is True
    mappings = {m.value[1][1] for m in attrs["property_mappings"]}
    assert "goauthentik.io/providers/saml/groups" in mappings
    assert "goauthentik.io/providers/saml/username" in mappings
    assert e["authentik_core.application"]["identifiers"] == {"slug": authentik.SAML_SLUG}


def test_supports_only_the_authentik_preset() -> None:
    assert authentik.supports("oidc", "authentik")
    assert authentik.supports("saml", "authentik")
    assert not authentik.supports("oidc", "generic")
    assert not authentik.supports("ldap", "authentik")


def test_base_url_from_host() -> None:
    assert authentik.base_url("Authentik.example.lan") == "https://authentik.example.lan"
    padded = authentik.base_url(" authentik.example.lan:9443/ ")
    assert padded == "https://authentik.example.lan:9443"
    assert authentik.base_url("http://192.0.2.10:9000") == "http://192.0.2.10:9000"
    for bad in ("", "https://authentik.example.lan/path", "host:99999", "ftp://host", "a b"):
        try:
            authentik.base_url(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


def test_apply_host_builds_the_idp_url() -> None:
    oidc = authentik.apply_host("oidc", "authentik", {"authentik_host": "auth.example.lan"})
    assert oidc["discovery_url"] == (
        "https://auth.example.lan/application/o/majakka/.well-known/openid-configuration"
    )
    saml = authentik.apply_host("saml", "authentik", {"authentik_host": "auth.example.lan:9443"})
    assert saml["idp_metadata_url"] == (
        "https://auth.example.lan:9443/application/saml/majakka-saml/metadata/"
    )
    generic = {"discovery_url": "https://idp.example.lan/x"}
    assert authentik.apply_host("oidc", "generic", generic) is generic
    try:
        authentik.apply_host("oidc", "authentik", {"authentik_host": " "})
    except ValueError as exc:
        assert "Authentik host" in str(exc)
    else:
        raise AssertionError("missing host accepted")
