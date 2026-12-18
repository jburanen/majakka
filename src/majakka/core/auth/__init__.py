"""Authentication and role-based access control (core).

Login methods:
  * ``local``: users defined in Majakka (fallback / break-glass)
  * ``ldap``: generic LDAP or Active Directory (presets), username + password
  * ``oidc``: OpenID Connect (redirect)
  * ``saml``: SAML 2.0 (redirect; needs the optional ``saml`` extra)

RBAC: every authenticated user gets one global :class:`Role`. External users
get theirs from group membership through a :class:`RoleMapping`; when groups
map to several roles, the highest one wins.
"""

from majakka.core.auth.models import Identity, Principal, Role, RoleMapping

__all__ = ["Identity", "Principal", "Role", "RoleMapping"]
