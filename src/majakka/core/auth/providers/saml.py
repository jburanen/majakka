"""SAML 2.0 login (SP-initiated, HTTP-Redirect to the IdP, HTTP-POST back).

Uses python3-saml, which needs the native xmlsec1 library. It is an optional
extra (``pip install majakka[saml]``); the Docker image includes it. Without
it, SAML shows as unavailable in the web UI.
"""

from __future__ import annotations

import importlib.util
import time
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel

from majakka.core.auth.models import Identity
from majakka.core.auth.providers.base import Preset, ProviderSpec, ProviderType, setting

AVAILABLE = importlib.util.find_spec("onelogin") is not None

BINDING_REDIRECT = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-Redirect"
BINDING_POST = "urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST"


class SamlConfig(BaseModel):
    authentik_host: str = setting(
        "",
        title="Authentik host[:port]",
        help="Where Authentik runs. Majakka builds the metadata URL and the blueprint from it.",
        placeholder="authentik.example.lan or authentik.example.lan:9443",
        only_presets=("authentik",),
    )
    idp_metadata_url: str = setting(
        "",
        title="IdP metadata URL",
        help="If set, the IdP entity ID, SSO URL and certificate are read from it on save.",
        hide_presets=("authentik",),
    )
    idp_entity_id: str = setting("", title="IdP entity ID")
    idp_sso_url: str = setting("", title="IdP single sign-on URL")
    idp_x509_cert: str = setting(
        "",
        title="IdP signing certificate",
        help="PEM, without the BEGIN/END lines is fine.",
        widget="textarea",
    )
    want_assertions_signed: bool = setting(True, title="Require signed assertions")
    allow_unsolicited: bool = setting(
        False,
        title="Allow sign-in that did not start at Majakka",
        help="For identity providers that start it themselves, such as from a list of apps. Less "
        "safe: someone could make another person's browser sign in with the wrong account.",
    )
    sign_requests: bool = setting(False, title="Sign authentication requests")
    sp_x509_cert: str = setting(
        "", title="SP certificate", help="Only needed to sign requests.", widget="textarea"
    )
    sp_private_key: str = setting("", title="SP private key", secret=True, widget="textarea")
    username_attribute: str = setting(
        "", title="Username attribute", help="Empty = the assertion's NameID."
    )
    display_name_attribute: str = setting(
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name", title="Display name attribute"
    )
    email_attribute: str = setting(
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        title="Email attribute",
    )
    groups_attribute: str = setting(
        "http://schemas.xmlsoap.org/claims/Group",
        title="Groups attribute",
        help="Attribute listing the user's groups, used for role mapping.",
    )
    button_label: str = setting("", title="Login button label", help="Empty = provider name.")


GENERIC = Preset(
    "generic",
    "Generic SAML 2.0",
    "Keycloak, AD FS and other SAML 2.0 identity providers. Give the IdP this "
    "provider's metadata URL (shown after saving).",
)
AUTHENTIK = Preset(
    "authentik",
    "Authentik",
    "Enter the Authentik host, leave the IdP fields empty, and save. Majakka then offers a "
    "blueprint that creates the SAML provider and application in Authentik; after importing "
    "it, save this form again so Majakka reads Authentik's metadata. Authentik's default "
    "SAML property mappings send the username and groups attributes set below.",
    {
        "username_attribute": "http://schemas.goauthentik.io/2021/02/saml/username",
        "display_name_attribute": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
        "email_attribute": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "groups_attribute": "http://schemas.xmlsoap.org/claims/Group",
    },
    assist="blueprint",
)
ENTRA_ID = Preset(
    "entra_id",
    "Microsoft Entra ID",
    "Create an Enterprise application with SAML single sign-on, then paste its App "
    "Federation Metadata URL (https://login.microsoftonline.com/<tenant id>/"
    "federationmetadata/2007-06/federationmetadata.xml?appid=<app id>). Add a group claim "
    "to the app; Entra sends group object IDs, so map those IDs to roles. After saving, "
    "set the app's Identifier to this provider's entity ID and its Reply URL to the ACS URL.",
    {
        "username_attribute": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/name",
        "display_name_attribute": "http://schemas.microsoft.com/identity/claims/displayname",
        "email_attribute": "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "groups_attribute": "http://schemas.microsoft.com/ws/2008/06/identity/claims/groups",
    },
)

SPEC = ProviderSpec(
    type=ProviderType.SAML,
    label="SAML 2.0",
    description="Users are redirected to your identity provider to sign in.",
    config_model=SamlConfig,
    presets=(GENERIC, AUTHENTIK, ENTRA_ID),
    interactive=False,
    available=AVAILABLE,
    unavailable_reason="" if AVAILABLE else "This build lacks the SAML library (majakka[saml]).",
)


def sp_urls(base_url: str, provider_id: int) -> dict[str, str]:
    base = base_url.rstrip("/")
    return {
        "entity_id": f"{base}/auth/saml/{provider_id}/metadata",
        "acs": f"{base}/auth/saml/{provider_id}/acs",
        "metadata": f"{base}/auth/saml/{provider_id}/metadata",
    }


def build_settings(cfg: SamlConfig, sp_key: str, base_url: str, provider_id: int) -> dict[str, Any]:
    urls = sp_urls(base_url, provider_id)
    return {
        "strict": True,
        "debug": False,
        "sp": {
            "entityId": urls["entity_id"],
            "assertionConsumerService": {"url": urls["acs"], "binding": BINDING_POST},
            "NameIDFormat": "urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified",
            "x509cert": cfg.sp_x509_cert,
            "privateKey": sp_key,
        },
        "idp": {
            "entityId": cfg.idp_entity_id,
            "singleSignOnService": {"url": cfg.idp_sso_url, "binding": BINDING_REDIRECT},
            "x509cert": cfg.idp_x509_cert,
        },
        "security": {
            "authnRequestsSigned": cfg.sign_requests,
            "wantAssertionsSigned": cfg.want_assertions_signed,
            "wantMessagesSigned": False,
            "requestedAuthnContext": False,
            "rejectDeprecatedAlgorithm": True,  # signatures with SHA-1
        },
    }


def request_data(
    base_url: str, path: str, query: dict[str, str], post: dict[str, str]
) -> dict[str, Any]:
    """python3-saml's request description, built from the configured public
    base URL so it is correct behind a reverse proxy."""
    u = urlparse(base_url)
    https = u.scheme == "https"
    return {
        "https": "on" if https else "off",
        "http_host": u.hostname or "localhost",
        "server_port": u.port or (443 if https else 80),
        "script_name": path,
        "get_data": query,
        "post_data": post,
    }


def fill_from_metadata(cfg: SamlConfig) -> SamlConfig:
    """Fetch IdP metadata (blocking; run in a thread) and fill the IdP fields."""
    from onelogin.saml2.idp_metadata_parser import OneLogin_Saml2_IdPMetadataParser

    data = OneLogin_Saml2_IdPMetadataParser.parse_remote(
        cfg.idp_metadata_url, timeout=15, required_sso_binding=BINDING_REDIRECT
    )
    idp = data.get("idp", {})
    return cfg.model_copy(
        update={
            "idp_entity_id": idp.get("entityId", cfg.idp_entity_id),
            "idp_sso_url": idp.get("singleSignOnService", {}).get("url", cfg.idp_sso_url),
            "idp_x509_cert": idp.get("x509cert", cfg.idp_x509_cert),
        }
    )


def is_answer(cfg: SamlConfig, asked: str | None, in_response_to: str | None) -> bool:
    """Whether a response answers the request that this browser was sent away with, ``asked``. The
    library lets one pass that names no request, and does not check it without ``asked``."""
    if asked and in_response_to:
        return asked == in_response_to
    return cfg.allow_unsolicited


class UsedAssertions:
    """Each assertion signs someone in once. In memory: they are only valid for minutes."""

    def __init__(self) -> None:
        self._until: dict[tuple[int, str], float] = {}

    def use(self, provider_id: int, assertion_id: str | None, until: float | None) -> bool:
        """False if it was used before, or has no id. ``until``: when it expires, in Unix time."""
        now = time.time()
        self._until = {k: u for k, u in self._until.items() if u > now}
        key = (provider_id, assertion_id or "")
        if not assertion_id or key in self._until:
            return False
        # A while longer, as the clocks of the two may differ.
        self._until[key] = max(until or 0, now) + 600
        return True


def identity_from_assertion(
    cfg: SamlConfig, nameid: str | None, attributes: dict[str, list[str]]
) -> Identity | None:
    def first(name: str) -> str:
        values = attributes.get(name) or []
        return str(values[0]) if values else ""

    username = first(cfg.username_attribute) if cfg.username_attribute else (nameid or "")
    if not username:
        return None
    return Identity(
        username=username,
        display_name=first(cfg.display_name_attribute),
        email=first(cfg.email_attribute),
        groups=[str(g) for g in attributes.get(cfg.groups_attribute, [])],
    )
