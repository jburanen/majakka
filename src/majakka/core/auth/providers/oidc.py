"""OpenID Connect login (authorization code flow with PKCE), via Authlib."""

from __future__ import annotations

from typing import Any

import httpx
from authlib.integrations.starlette_client import OAuth, StarletteOAuth2App
from pydantic import BaseModel, field_validator

from majakka.core.auth.models import Identity
from majakka.core.auth.providers.base import Preset, ProviderSpec, ProviderType, setting


class OidcConfig(BaseModel):
    authentik_host: str = setting(
        "",
        title="Authentik host[:port]",
        help="Where Authentik runs. Majakka builds the discovery URL and the blueprint from it.",
        placeholder="authentik.example.lan or authentik.example.lan:9443",
        only_presets=("authentik",),
    )
    discovery_url: str = setting(
        title="Discovery URL",
        help="The issuer's .well-known/openid-configuration URL.",
        placeholder="https://auth.example.lan/.well-known/openid-configuration",
        hide_presets=("authentik",),
    )
    client_id: str = setting(title="Client ID")
    client_secret: str = setting("", title="Client secret", secret=True)
    scopes: str = setting("openid profile email", title="Scopes")
    username_claim: str = setting("preferred_username", title="Username claim")
    display_name_claim: str = setting("name", title="Display name claim")
    email_claim: str = setting("email", title="Email claim")
    groups_claim: str = setting(
        "groups",
        title="Groups claim",
        help="Claim listing the user's groups, used for role mapping.",
    )
    button_label: str = setting("", title="Login button label", help="Empty = provider name.")

    @field_validator("discovery_url")
    @classmethod
    def _https(cls, v: str) -> str:
        v = v.strip()
        if not v.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return v

    @field_validator("scopes")
    @classmethod
    def _openid(cls, v: str) -> str:
        scopes = v.split()
        if "openid" not in scopes:
            scopes.insert(0, "openid")
        return " ".join(scopes)


GENERIC = Preset("generic", "Generic OIDC", "Any OpenID Connect provider (Keycloak, Zitadel, ...).")
AUTHENTIK = Preset(
    "authentik",
    "Authentik",
    "Enter the Authentik host, leave the client secret empty, and save. Majakka then offers "
    "a blueprint that creates the provider and application in Authentik; after importing "
    "it, copy the client secret from Authentik into this form. The default 'profile' scope "
    "includes the groups claim.",
    {"client_id": "majakka", "scopes": "openid profile email", "groups_claim": "groups"},
    assist="blueprint",
)
ENTRA_ID = Preset(
    "entra_id",
    "Microsoft Entra ID",
    "Discovery URL: https://login.microsoftonline.com/<tenant id>/v2.0/.well-known/"
    "openid-configuration. Enable the groups claim on the app registration; "
    "Entra sends group object IDs, so map those IDs to roles.",
    {
        "scopes": "openid profile email",
        "groups_claim": "groups",
        "username_claim": "preferred_username",
    },
)

SPEC = ProviderSpec(
    type=ProviderType.OIDC,
    label="OpenID Connect (OIDC)",
    description="Users are redirected to your identity provider to sign in.",
    config_model=OidcConfig,
    presets=(GENERIC, AUTHENTIK, ENTRA_ID),
    interactive=False,
)


def client_for(provider_id: int, cfg: OidcConfig, client_secret: str) -> StarletteOAuth2App:
    """A fresh client per request, so edits to the provider apply immediately
    (Authlib caches clients per registry)."""
    oauth = OAuth()
    name = f"oidc{provider_id}"
    oauth.register(
        name=name,
        client_id=cfg.client_id,
        client_secret=client_secret or None,
        server_metadata_url=cfg.discovery_url,
        client_kwargs={"scope": cfg.scopes, "code_challenge_method": "S256"},
    )
    client = oauth.create_client(name)
    assert client is not None
    return client


async def check_discovery(cfg: OidcConfig) -> None:
    """Raise unless the discovery URL serves OpenID Connect metadata."""
    async with httpx.AsyncClient(timeout=15) as http:
        response = await http.get(cfg.discovery_url)
    if response.status_code != 200:
        raise ValueError(f"HTTP {response.status_code}")
    metadata = response.json()
    if not isinstance(metadata, dict) or "authorization_endpoint" not in metadata:
        raise ValueError("not OpenID Connect metadata")


def _claim(claims: dict[str, Any], name: str) -> Any:
    """Read a claim; dotted names reach into nested objects (e.g. realm_access.roles)."""
    value: Any = claims
    for part in name.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def identity_from_claims(cfg: OidcConfig, claims: dict[str, Any]) -> Identity | None:
    username = _claim(claims, cfg.username_claim) or claims.get("sub")
    if not username:
        return None
    groups = _claim(claims, cfg.groups_claim) or []
    if isinstance(groups, str):
        groups = [groups]
    return Identity(
        username=str(username),
        display_name=str(_claim(claims, cfg.display_name_claim) or ""),
        email=str(_claim(claims, cfg.email_claim) or ""),
        groups=[str(g) for g in groups],
    )
