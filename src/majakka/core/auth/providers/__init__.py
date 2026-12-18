"""Login-method specs: config models, presets and the code that talks to IdPs."""

from majakka.core.auth.providers import ldap, oidc, saml
from majakka.core.auth.providers.base import Preset, ProviderSpec, ProviderType

SPECS: dict[ProviderType, ProviderSpec] = {
    ProviderType.LDAP: ldap.SPEC,
    ProviderType.OIDC: oidc.SPEC,
    ProviderType.SAML: saml.SPEC,
}

__all__ = ["SPECS", "Preset", "ProviderSpec", "ProviderType"]
