"""LDAP and Active Directory login (username + password).

Flow: service bind -> find the user with the user filter (exactly one match)
-> bind as that user with the supplied password -> collect group names.

ldap3 is synchronous, so all calls run in a worker thread.
"""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ldap3 import (
    NONE,
    SUBTREE,
    SYNC,
    Connection,
    Server,
    Tls,
)
from ldap3.core.exceptions import LDAPBindError, LDAPException
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import parse_dn
from pydantic import BaseModel, field_validator

from majakka.core.auth.models import Identity
from majakka.core.auth.providers.base import Preset, ProviderSpec, ProviderType, setting


class LdapConfig(BaseModel):
    servers: list[str] = setting(
        title="Server URIs",
        help="One per line, tried in order, e.g. ldaps://dc01.example.lan",
        widget="lines",
        placeholder="ldaps://dc01.example.lan",
    )
    encryption: Literal["ldaps", "starttls", "none"] = setting(
        "ldaps",
        title="Encryption",
        help="LDAPS (port 636) or StartTLS (port 389). 'none' sends passwords in clear text.",
    )
    verify_tls: bool = setting(True, title="Verify server certificate")
    ca_cert_file: str = setting(
        "",
        title="CA certificate file",
        help="PEM file path inside the container, e.g. /config/ldap-ca.pem. "
        "Empty uses the system trust store.",
    )
    timeout: int = setting(10, title="Timeout (seconds)")
    bind_dn: str = setting(
        "",
        title="Service account DN",
        help="Account used to search for users. Empty = anonymous search.",
        placeholder="CN=svc-majakka,OU=Service Accounts,DC=example,DC=lan",
    )
    bind_password: str = setting("", title="Service account password", secret=True)
    base_dn: str = setting(title="Base DN", placeholder="DC=example,DC=lan")
    user_search_base: str = setting("", title="User search base", help="Empty = Base DN.")
    user_filter: str = setting(
        title="User filter",
        help="{username} is replaced with the escaped login name.",
    )
    username_attribute: str = setting(title="Username attribute")
    display_name_attribute: str = setting("displayName", title="Display name attribute")
    email_attribute: str = setting("mail", title="Email attribute")
    group_mode: Literal["search", "memberof"] = setting(
        "search",
        title="Group lookup",
        help="'search' runs the group filter; 'memberof' reads the user's memberOf attribute.",
    )
    group_search_base: str = setting("", title="Group search base", help="Empty = Base DN.")
    group_filter: str = setting(
        "",
        title="Group filter",
        help="Used with 'search'. {user_dn} and {username} are replaced (escaped).",
    )
    group_name_attribute: str = setting("cn", title="Group name attribute")

    @field_validator("servers")
    @classmethod
    def _servers(cls, v: list[str]) -> list[str]:
        v = [s.strip() for s in v if s.strip()]
        if not v:
            raise ValueError("at least one server URI is required")
        for s in v:
            if not s.lower().startswith(("ldap://", "ldaps://")):
                raise ValueError(f"{s!r} must start with ldap:// or ldaps://")
        return v


GENERIC = Preset(
    "generic",
    "Generic LDAP",
    "OpenLDAP, 389 Directory Server, FreeIPA, LLDAP and similar (inetOrgPerson + groupOfNames).",
    {
        "encryption": "starttls",
        "user_filter": "(&(objectClass=inetOrgPerson)(uid={username}))",
        "username_attribute": "uid",
        "display_name_attribute": "cn",
        "email_attribute": "mail",
        "group_mode": "search",
        "group_filter": "(&(|(objectClass=groupOfNames)(objectClass=groupOfUniqueNames))"
        "(|(member={user_dn})(uniqueMember={user_dn})))",
        "group_name_attribute": "cn",
    },
    assist="discovery",
)

ACTIVE_DIRECTORY = Preset(
    "active_directory",
    "Active Directory",
    "Microsoft AD / Samba AD. Sign in with sAMAccountName or UPN; "
    "disabled accounts are refused; nested groups are included.",
    {
        "encryption": "ldaps",
        "user_filter": "(&(objectCategory=person)(objectClass=user)"
        "(|(sAMAccountName={username})(userPrincipalName={username}))"
        "(!(userAccountControl:1.2.840.113556.1.4.803:=2)))",
        "username_attribute": "sAMAccountName",
        "display_name_attribute": "displayName",
        "email_attribute": "mail",
        "group_mode": "search",
        # LDAP_MATCHING_RULE_IN_CHAIN: resolves nested group membership server-side.
        "group_filter": "(&(objectClass=group)(member:1.2.840.113556.1.4.1941:={user_dn}))",
        "group_name_attribute": "cn",
    },
    assist="discovery",
)

SPEC = ProviderSpec(
    type=ProviderType.LDAP,
    label="LDAP / Active Directory",
    description="Users sign in with their directory username and password.",
    config_model=LdapConfig,
    presets=(ACTIVE_DIRECTORY, GENERIC),
    interactive=True,
)


def _first(entry_attrs: dict[str, object], name: str) -> str:
    value = entry_attrs.get(name)
    if isinstance(value, list):
        return str(value[0]) if value else ""
    return str(value) if value else ""


def _cn(dn: str) -> str:
    try:
        return str(parse_dn(dn)[0][1])
    except (LDAPException, IndexError, ValueError):
        return ""


@dataclass
class TestReport:
    ok: bool = False
    steps: list[str] = field(default_factory=list)
    identity: Identity | None = None


class LdapAuthenticator:
    """Authenticates against one configured directory.

    ``server_factory`` and ``strategy`` exist for tests (ldap3's mock server).
    """

    def __init__(
        self,
        config: LdapConfig,
        bind_password: str,
        *,
        server_factory: Callable[[str], Server] | None = None,
        strategy: str = SYNC,
    ) -> None:
        self.cfg = config
        self._bind_password = bind_password
        self._server_factory = server_factory or self._make_server
        self._strategy = strategy

    # ------------------------------------------------------------ connection
    def _make_server(self, uri: str) -> Server:
        tls = Tls(
            validate=ssl.CERT_REQUIRED if self.cfg.verify_tls else ssl.CERT_NONE,
            ca_certs_file=self.cfg.ca_cert_file or None,
        )
        return Server(
            uri,
            use_ssl=uri.lower().startswith("ldaps://"),
            tls=tls,
            get_info=NONE,
            connect_timeout=self.cfg.timeout,
        )

    def _connect(self, user: str | None, password: str | None) -> Connection:
        """Open, secure and bind a connection on the first reachable server.

        Only connection problems (unreachable, TLS failure) fail over to the
        next server. A rejected bind raises LDAPBindError at once: retrying it
        on every domain controller would count several failed logins toward
        account lockout.
        """
        last: Exception | None = None
        for uri in self.cfg.servers:
            conn = Connection(
                self._server_factory(uri),
                user=user,
                password=password,
                client_strategy=self._strategy,
                receive_timeout=self.cfg.timeout,
                read_only=True,
                raise_exceptions=False,
            )
            try:
                conn.open()
                if self.cfg.encryption == "starttls" and not conn.start_tls():
                    raise LDAPException(f"StartTLS failed on {uri}: {conn.result}")
            except LDAPException as exc:
                conn.unbind()
                last = exc
                continue
            if not conn.bind():
                description = (conn.result or {}).get("description", "rejected")
                conn.unbind()
                raise LDAPBindError(f"bind rejected ({description})")
            return conn
        raise last or LDAPException("no LDAP servers configured")

    def _service_connection(self) -> Connection:
        return self._connect(self.cfg.bind_dn or None, self._bind_password or None)

    # ------------------------------------------------------------ lookups
    def _find_user(self, conn: Connection, username: str) -> tuple[str, dict[str, object]] | None:
        attrs = [
            self.cfg.username_attribute,
            self.cfg.display_name_attribute,
            self.cfg.email_attribute,
        ]
        if self.cfg.group_mode == "memberof":
            attrs.append("memberOf")
        search_filter = self.cfg.user_filter.replace("{username}", escape_filter_chars(username))
        conn.search(
            self.cfg.user_search_base or self.cfg.base_dn,
            search_filter,
            SUBTREE,
            attributes=[a for a in attrs if a],
            size_limit=2,
        )
        entries = [e for e in conn.response or [] if e.get("type") == "searchResEntry"]
        if len(entries) != 1:
            return None
        return entries[0]["dn"], dict(entries[0].get("attributes", {}))

    def _groups(
        self, conn: Connection, username: str, user_dn: str, attrs: dict[str, object]
    ) -> list[str]:
        groups: list[str] = []
        if self.cfg.group_mode == "memberof":
            raw = attrs.get("memberOf") or []
            for dn in raw if isinstance(raw, list) else [raw]:
                groups += [str(dn), _cn(str(dn))]
            return [g for g in groups if g]
        if not self.cfg.group_filter:
            return []
        search_filter = self.cfg.group_filter.replace(
            "{user_dn}", escape_filter_chars(user_dn)
        ).replace("{username}", escape_filter_chars(username))
        conn.search(
            self.cfg.group_search_base or self.cfg.base_dn,
            search_filter,
            SUBTREE,
            attributes=[self.cfg.group_name_attribute],
        )
        for entry in conn.response or []:
            if entry.get("type") != "searchResEntry":
                continue
            groups.append(entry["dn"])
            name = _first(dict(entry.get("attributes", {})), self.cfg.group_name_attribute)
            groups.append(name or _cn(entry["dn"]))
        return [g for g in groups if g]

    # ------------------------------------------------------------ public API
    def authenticate_sync(self, username: str, password: str) -> Identity | None:
        username = username.strip()
        # An empty password would be an *unauthenticated* simple bind, which
        # many servers accept as success. Never allow it.
        if not username or not password:
            return None
        service = self._service_connection()  # raises if the directory is unusable
        try:
            found = self._find_user(service, username)
            if found is None:
                return None
            user_dn, attrs = found
            try:
                self._connect(user_dn, password).unbind()
            except LDAPBindError:
                return None  # wrong password, locked or expired account
            return Identity(
                username=_first(attrs, self.cfg.username_attribute) or username,
                display_name=_first(attrs, self.cfg.display_name_attribute),
                email=_first(attrs, self.cfg.email_attribute),
                groups=self._groups(service, username, user_dn, attrs),
            )
        finally:
            service.unbind()

    async def authenticate(self, username: str, password: str) -> Identity | None:
        return await asyncio.to_thread(self.authenticate_sync, username, password)

    def test_sync(self, username: str = "") -> TestReport:
        """Check connectivity and, optionally, look up a user (no password needed)."""
        report = TestReport()
        try:
            conn = self._service_connection()
        except LDAPBindError as exc:
            report.steps.append(f"Connected, but the service account bind failed: {exc}")
            return report
        except LDAPException as exc:
            report.steps.append(f"Could not connect: {exc}")
            return report
        try:
            who = self.cfg.bind_dn or "anonymous"
            report.steps.append(f"Connected and bound as {who}.")
            if username:
                found = self._find_user(conn, username)
                if found is None:
                    report.steps.append(f"User {username!r} not found (or not unique).")
                    return report
                user_dn, attrs = found
                groups = self._groups(conn, username, user_dn, attrs)
                report.identity = Identity(
                    username=_first(attrs, self.cfg.username_attribute) or username,
                    display_name=_first(attrs, self.cfg.display_name_attribute),
                    groups=groups,
                )
                names = sorted({g for g in groups if "=" not in g}, key=str.casefold)
                report.steps.append(
                    f"Found {user_dn}. Groups: {', '.join(names) if names else 'none'}."
                )
            report.ok = True
            return report
        finally:
            conn.unbind()

    async def test(self, username: str = "") -> TestReport:
        return await asyncio.to_thread(self.test_sync, username)
