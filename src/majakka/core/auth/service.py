"""Authentication service: setup state, local users, login methods, logins."""

from __future__ import annotations

import asyncio
import os
import re
import secrets as pysecrets
import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from ldap3.core.exceptions import LDAPException
from pydantic import BaseModel
from sqlalchemy import delete, func, select

from majakka.core.auth.models import Identity, Principal, Role, RoleMapping
from majakka.core.auth.passwords import (
    hash_password,
    needs_rehash,
    validate_password,
    verify_password,
)
from majakka.core.auth.providers import SPECS, ProviderSpec, ProviderType, ldap_discovery
from majakka.core.auth.providers.ldap import LdapAuthenticator, LdapConfig
from majakka.core.auth.urls import parse_origin
from majakka.core.db import (
    AuthProviderRecord,
    Database,
    EndedSessionRecord,
    LocalUserRecord,
)
from majakka.core.logbook import AuditLog
from majakka.core.secrets import SecretNotFoundError, SecretStore, check_reference
from majakka.core.system import MAX_SESSION_HOURS, SystemSettings
from majakka.log import get_logger

log = get_logger(__name__)

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._@-]{0,63}$")
MAX_USERNAME = 320  # characters: the longest email address
SECRET_REF_PREFIX = "secret:"  # noqa: S105 - a prefix, not a password


class LocalAuthMode(StrEnum):
    ENABLED = "enabled"  # every local user can sign in
    BREAK_GLASS_ONLY = "break_glass_only"  # only accounts flagged break-glass


class AuthError(ValueError):
    """A user-facing validation error."""


@dataclass
class LoginResult:
    principal: Principal | None = None
    error: str = "Invalid username or password."


class LoginThrottle:
    """In-memory brake on password guessing, per username and per client."""

    def __init__(self, max_failures: int = 5, window: float = 300, lockout: float = 300) -> None:
        self.max_failures, self.window, self.lockout = max_failures, window, lockout
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}
        self._cleaned = time.monotonic()

    def _keys(self, username: str, client: str) -> list[str]:
        return [f"u:{username.casefold()}", f"c:{client}"]

    def locked(self, username: str, client: str) -> bool:
        now = time.monotonic()
        return any(self._locked_until.get(k, 0) > now for k in self._keys(username, client))

    def _clean(self, now: float) -> None:
        """Forget what no longer counts: anyone can make up names."""
        if now - self._cleaned < self.window:
            return
        self._cleaned = now
        for k in [k for k, q in self._failures.items() if not q or q[-1] < now - self.window]:
            del self._failures[k]
        for k in [k for k, until in self._locked_until.items() if until <= now]:
            del self._locked_until[k]

    def failure(self, username: str, client: str) -> None:
        now = time.monotonic()
        self._clean(now)
        for k in self._keys(username, client):
            q = self._failures[k]
            q.append(now)
            while q and q[0] < now - self.window:
                q.popleft()
            if len(q) >= self.max_failures:
                self._locked_until[k] = now + self.lockout
                q.clear()

    def success(self, username: str, client: str) -> None:
        for k in self._keys(username, client)[:1]:
            self._failures.pop(k, None)


class AuthService:
    def __init__(
        self,
        db: Database,
        secrets: SecretStore,
        audit: AuditLog,
        base_url: str,
        system: SystemSettings,
    ) -> None:
        self.db = db
        self.secrets = secrets
        self.audit = audit
        self._configured_url = base_url.rstrip("/")
        self.public_url: str | None = None  # saved in the web UI
        self.system = system
        self.throttle = LoginThrottle()
        self.setup_token: str | None = None
        self._setup_complete = False
        self._ended: dict[str, float] = {}  # EndedSessionRecord, by id
        # Called after each sign-in, see Profiles.learn().
        self.on_login: Callable[[Principal], Awaitable[None]] | None = None

    # ------------------------------------------------------------------ setup
    async def init(self) -> None:
        self._setup_complete = bool(await self.get_setting("setup_complete", False))
        self.public_url = await self.get_setting("public_url")
        async with self.db.session() as s:
            ended = (await s.execute(select(EndedSessionRecord))).scalars()
            self._ended = {r.id: r.until for r in ended}
        if not self._setup_complete:
            self.setup_token = os.environ.get("MAJAKKA_SETUP_TOKEN") or pysecrets.token_urlsafe(18)
            # Printed on purpose: whoever can read the container logs owns the
            # server anyway, and this stops a stranger from claiming the
            # first-run wizard on a freshly exposed instance.
            log.warning(
                "setup.required",
                url=f"{self.base_url}/setup",
                setup_token=self.setup_token,
            )

    @property
    def base_url(self) -> str:
        """Where browsers reach Majakka: redirect and ACS URLs, blueprints and
        cookies use it. The address saved in the web UI beats MAJAKKA_BASE_URL."""
        return self.public_url or self._configured_url

    async def set_public_url(self, url: str) -> None:
        origin = parse_origin(url)
        if origin is None:
            raise AuthError(
                "Majakka's address: enter the address people open in their browser, without a "
                "path, such as https://majakka.example.lan"
            )
        if origin == self.base_url:
            return
        old = self.base_url
        await self.set_setting("public_url", origin)
        self.public_url = origin
        log.info("auth.public_url_changed", url=origin)
        await self.audit.record("settings.edit", "Majakka's address", old=old, new=origin)

    @property
    def setup_complete(self) -> bool:
        return self._setup_complete

    def check_setup_token(self, token: str) -> bool:
        return bool(self.setup_token) and pysecrets.compare_digest(
            token.strip().encode(), (self.setup_token or "").encode()
        )

    async def complete_setup(self) -> None:
        if not await self.list_local_users():
            raise AuthError("Create the local administrator first.")
        await self.set_setting("setup_complete", True)
        self._setup_complete = True
        self.setup_token = None
        log.info("setup.completed")
        await self.audit.record("setup.finish")

    # ------------------------------------------------------------------ settings
    async def get_setting(self, key: str, default: Any = None) -> Any:
        return await self.db.get_setting(key, default)

    async def set_setting(self, key: str, value: Any) -> None:
        await self.db.set_setting(key, value)

    async def local_auth_mode(self) -> LocalAuthMode:
        return LocalAuthMode(await self.get_setting("local_auth_mode", LocalAuthMode.ENABLED))

    async def set_local_auth_mode(self, mode: LocalAuthMode) -> None:
        if mode is LocalAuthMode.BREAK_GLASS_ONLY and not await self.has_external_provider():
            raise AuthError(
                "Enable an LDAP, OIDC or SAML login method before restricting local login."
            )
        old = await self.local_auth_mode()
        await self.set_setting("local_auth_mode", mode.value)
        if mode is not old:
            await self.audit.record("settings.edit", "Local sign-in", old=old.value, new=mode.value)

    # ------------------------------------------------------------------ local users
    async def list_local_users(self) -> list[LocalUserRecord]:
        async with self.db.session() as s:
            return list(
                (
                    await s.execute(select(LocalUserRecord).order_by(LocalUserRecord.username))
                ).scalars()
            )

    async def get_local_user(self, username: str) -> LocalUserRecord | None:
        async with self.db.session() as s:
            return await s.get(LocalUserRecord, username.strip().lower())

    async def create_local_user(
        self,
        username: str,
        password: str,
        role: Role,
        *,
        display_name: str = "",
        break_glass: bool = False,
    ) -> LocalUserRecord:
        username = username.strip().lower()
        if not USERNAME_RE.match(username):
            raise AuthError("Usernames use lowercase letters, digits and . _ @ - (max 64).")
        if error := validate_password(password):
            raise AuthError(error)
        if role is Role.NONE:
            raise AuthError("Choose a role.")
        if await self.get_local_user(username):
            raise AuthError(f"User {username!r} already exists.")
        rec = LocalUserRecord(
            username=username,
            display_name=display_name.strip(),
            password_hash=hash_password(password),
            role=int(role),
            break_glass=break_glass,
        )
        async with self.db.session() as s:
            s.add(rec)
            await s.commit()
        log.info("auth.local_user_created", username=username, role=role.label)
        await self.audit.record("user.add", username, role=role.label, break_glass=break_glass)
        return rec

    async def update_local_user(
        self,
        username: str,
        *,
        role: Role | None = None,
        disabled: bool | None = None,
        break_glass: bool | None = None,
        password: str | None = None,
    ) -> None:
        changes: dict[str, Any] = {}
        async with self.db.session() as s:
            rec = await s.get(LocalUserRecord, username)
            if rec is None:
                raise AuthError("No such user.")
            if password:
                if error := validate_password(password):
                    raise AuthError(error)
                rec.password_hash = hash_password(password)
                rec.sessions_since = time.time()
                changes["password"] = "changed"  # noqa: S105 - never the value
            if role is not None and role != rec.role:
                changes["role"] = role.label
                rec.role = int(role)
            if disabled is not None and disabled != rec.disabled:
                changes["disabled"] = disabled
                rec.disabled = disabled
                rec.sessions_since = time.time()
            if break_glass is not None and break_glass != rec.break_glass:
                changes["break_glass"] = break_glass
                rec.break_glass = break_glass
            await s.flush()
            await self._ensure_admin_remains(s)
            await s.commit()
        if changes:
            await self.audit.record("user.edit", username, **changes)

    async def delete_local_user(self, username: str) -> None:
        async with self.db.session() as s:
            rec = await s.get(LocalUserRecord, username)
            if rec is None:
                return
            await s.delete(rec)
            await s.flush()
            await self._ensure_admin_remains(s)
            await s.commit()
        log.info("auth.local_user_deleted", username=username)
        await self.audit.record("user.delete", username)

    async def _ensure_admin_remains(self, s: Any) -> None:
        """Keep one enabled administrator break-glass account, so a broken IdP
        or directory can never lock everyone out."""
        count = await s.scalar(
            select(func.count())
            .select_from(LocalUserRecord)
            .where(
                LocalUserRecord.break_glass.is_(True),
                LocalUserRecord.disabled.is_(False),
                LocalUserRecord.role >= int(Role.ADMINISTRATOR),
            )
        )
        if not count:
            await s.rollback()
            raise AuthError("At least one enabled administrator break-glass account must remain.")

    # ------------------------------------------------------------------ providers
    async def list_providers(self, *, enabled_only: bool = False) -> list[AuthProviderRecord]:
        q = select(AuthProviderRecord).order_by(AuthProviderRecord.position, AuthProviderRecord.id)
        if enabled_only:
            q = q.where(AuthProviderRecord.enabled.is_(True))
        async with self.db.session() as s:
            recs = list((await s.execute(q)).scalars())
        return [r for r in recs if not enabled_only or SPECS[ProviderType(r.type)].available]

    async def get_provider(self, provider_id: int) -> AuthProviderRecord | None:
        async with self.db.session() as s:
            return await s.get(AuthProviderRecord, provider_id)

    async def has_external_provider(self) -> bool:
        return bool(await self.list_providers(enabled_only=True))

    @staticmethod
    def spec(rec: AuthProviderRecord) -> ProviderSpec:
        return SPECS[ProviderType(rec.type)]

    def config(self, rec: AuthProviderRecord) -> BaseModel:
        return self.spec(rec).config_model.model_validate(rec.config)

    def mapping(self, rec: AuthProviderRecord) -> RoleMapping:
        return RoleMapping.model_validate(rec.role_mapping or {})

    def secret(self, rec: AuthProviderRecord, field: str) -> str:
        ref = rec.config.get(field) or ""
        if not ref:
            return ""
        try:
            return self.secrets.get(ref).reveal()
        except SecretNotFoundError:
            log.error("auth.secret_missing", provider=rec.id, field=field, ref=ref)
            return ""

    def _vault_name(self, provider_id: int, field: str) -> str:
        return f"auth.provider.{provider_id}.{field}"

    async def save_provider(
        self,
        provider_id: int | None,
        *,
        type_: ProviderType,
        name: str,
        preset: str | None,
        enabled: bool,
        config: dict[str, Any],
        new_secrets: dict[str, str],
        mapping: RoleMapping,
    ) -> AuthProviderRecord:
        """Validate and store a login method.

        ``new_secrets`` maps secret field -> submitted value: empty keeps the
        current value, ``secret:<name>`` points at an existing Docker secret,
        anything else is stored encrypted in the vault.
        """
        spec = SPECS[type_]
        if not name.strip():
            raise AuthError("Give the login method a name.")
        if not any(
            (mapping.read_only_groups, mapping.operator_groups, mapping.administrator_groups)
        ):
            raise AuthError("Map at least one group to a role, or nobody will be able to sign in.")
        existing = await self.get_provider(provider_id) if provider_id else None
        secret_fields = spec.secret_fields()
        merged = {k: v for k, v in config.items() if k not in secret_fields}
        for f in secret_fields:
            merged[f] = (existing.config.get(f, "") if existing else "") or ""
        validated = spec.config_model.model_validate(merged)  # raises ValidationError

        async with self.db.session() as s:
            rec = await s.get(AuthProviderRecord, provider_id) if provider_id else None
            if rec is None:
                position = (await s.scalar(select(func.max(AuthProviderRecord.position)))) or 0
                rec = AuthProviderRecord(type=type_.value, position=position + 1)
                s.add(rec)
            elif rec.role_mapping != mapping.model_dump() or rec.enabled != enabled:
                # Roles are read at sign-in: with other ones, everyone signs in again.
                rec.sessions_since = time.time()
            rec.name = name.strip()
            rec.preset = preset
            rec.enabled = enabled
            rec.role_mapping = mapping.model_dump()
            await s.flush()  # assigns rec.id for vault names
            stored = validated.model_dump()
            for f in secret_fields:
                value = (new_secrets.get(f) or "").strip("\r\n")
                if not value:
                    continue
                if value.startswith(SECRET_REF_PREFIX):
                    ref = value[len(SECRET_REF_PREFIX) :].strip()
                    try:
                        check_reference(ref)
                    except ValueError as exc:
                        raise AuthError(f"Secret {ref!r}: {exc}.") from exc
                    if not self.secrets.exists(ref):
                        raise AuthError(f"Secret {ref!r} was not found.")
                    stored[f] = ref
                else:
                    if self.secrets.vault is None:
                        raise AuthError("The secret vault is not available.")
                    ref = self._vault_name(rec.id, f)
                    self.secrets.vault.put(ref, value)
                    stored[f] = ref
            rec.config = stored
            await s.commit()
        log.info("auth.provider_saved", provider=rec.id, type=type_.value, enabled=enabled)
        detail: dict[str, Any] = {"type": type_.value, "enabled": enabled, **mapping.model_dump()}
        if existing is not None:
            # Names only: values can be long, and secret fields must not show.
            detail["changed_settings"] = sorted(
                k for k, v in stored.items() if v != existing.config.get(k) or new_secrets.get(k)
            )
        await self.audit.record("provider.edit" if existing else "provider.add", rec.name, **detail)
        return rec

    async def delete_provider(self, provider_id: int) -> None:
        async with self.db.session() as s:
            rec = await s.get(AuthProviderRecord, provider_id)
            if rec is None:
                return
            spec = self.spec(rec)
            await s.delete(rec)
            await s.commit()
        if self.secrets.vault is not None:
            for f in spec.secret_fields():
                self.secrets.vault.delete(self._vault_name(provider_id, f))
        if not await self.has_external_provider():
            await self.set_setting("local_auth_mode", LocalAuthMode.ENABLED.value)
        log.info("auth.provider_deleted", provider=provider_id)
        await self.audit.record("provider.delete", rec.name, type=rec.type)

    def make_ldap_authenticator(self, cfg: LdapConfig, bind_password: str) -> LdapAuthenticator:
        """Single construction point (tests swap in ldap3's mock server here)."""
        return LdapAuthenticator(cfg, bind_password)

    async def discover_ldap(
        self, target: str, *, verify_tls: bool, ca_cert_file: str, timeout: int
    ) -> ldap_discovery.DiscoveryReport:
        """Suggest server URIs, encryption and base DN (tests replace this)."""
        log.info("auth.ldap_discover", target=target)
        return await asyncio.to_thread(
            ldap_discovery.discover,
            target,
            verify_tls=verify_tls,
            ca_cert_file=ca_cert_file,
            timeout=timeout,
        )

    def ldap_authenticator(self, rec: AuthProviderRecord) -> LdapAuthenticator:
        cfg = self.config(rec)
        assert isinstance(cfg, LdapConfig)
        return self.make_ldap_authenticator(cfg, self.secret(rec, "bind_password"))

    # ------------------------------------------------------------------ logins
    def principal_for(self, rec: AuthProviderRecord, identity: Identity) -> Principal | None:
        role = self.mapping(rec).resolve(identity.groups)
        if role is Role.NONE:
            log.info("auth.no_role", provider=rec.id, username=identity.username)
            return None
        return Principal(
            username=identity.username,
            display_name=identity.display_name or identity.username,
            email=identity.email.strip(),
            role=role,
            provider=f"{rec.type}:{rec.id}",
            provider_name=rec.name,
        )

    async def record_login(self, principal: Principal) -> None:
        await self.audit.record(
            "auth.login",
            principal.provider_name or principal.provider,
            actor=principal.username,
            role=principal.role.label,
        )
        if self.on_login is not None:
            await self.on_login(principal)

    async def login_password(self, username: str, password: str, client: str) -> LoginResult:
        username = username.strip()
        if not username or not password or len(username) > MAX_USERNAME:
            return LoginResult()
        if self.throttle.locked(username, client):
            return LoginResult(error="Too many failed attempts. Try again in a few minutes.")

        result = await self._login_local(username, password)
        if result is None:
            result = await self._login_ldap(username, password)
        if result.principal is None:
            self.throttle.failure(username, client)
            await self.audit.record(
                "auth.login", username, actor="anonymous", success=False, reason=result.error
            )
            log.info("auth.login_failed", username=username, client=client)
        else:
            self.throttle.success(username, client)
            await self.record_login(result.principal)
            log.info(
                "auth.login",
                username=result.principal.username,
                provider=result.principal.provider,
                role=result.principal.role.label,
            )
        return result

    async def _login_local(self, username: str, password: str) -> LoginResult | None:
        """Local accounts take precedence; returns None if no such local user."""
        rec = await self.get_local_user(username)
        if rec is None:
            verify_password(None, password)  # equal timing for unknown users
            if not await self.list_providers(enabled_only=True):
                return LoginResult()
            return None
        if not verify_password(rec.password_hash, password) or rec.disabled:
            return LoginResult()
        if await self.local_auth_mode() is LocalAuthMode.BREAK_GLASS_ONLY and not rec.break_glass:
            return LoginResult(error="Local sign-in is restricted to break-glass accounts.")
        async with self.db.session() as s:
            fresh = await s.get(LocalUserRecord, rec.username)
            if fresh is not None:
                fresh.last_login_at = datetime.now(UTC)
                if needs_rehash(fresh.password_hash):
                    fresh.password_hash = hash_password(password)
                await s.commit()
        return LoginResult(
            Principal(
                username=rec.username,
                display_name=rec.display_name or rec.username,
                role=Role(rec.role),
                provider="local",
                provider_name="Local account",
            )
        )

    async def _login_ldap(self, username: str, password: str) -> LoginResult:
        for rec in await self.list_providers(enabled_only=True):
            if rec.type != ProviderType.LDAP:
                continue
            try:
                identity = await self.ldap_authenticator(rec).authenticate(username, password)
            except LDAPException as exc:
                log.warning("auth.ldap_unavailable", provider=rec.id, error=str(exc))
                continue
            if identity is None:
                continue
            principal = self.principal_for(rec, identity)
            if principal is None:
                return LoginResult(error="Your account is not in any group allowed to use Majakka.")
            return LoginResult(principal)
        return LoginResult()

    async def end_session(self, principal: Principal) -> None:
        """Its cookie no longer works, wherever there is a copy of it."""
        if not principal.session_id:
            return
        now = time.time()
        # However long sessions may last by then.
        until = principal.auth_time + MAX_SESSION_HOURS * 3600
        async with self.db.session() as s, s.begin():
            await s.execute(delete(EndedSessionRecord).where(EndedSessionRecord.until < now))
            await s.merge(EndedSessionRecord(id=principal.session_id, until=until))
        self._ended = {i: u for i, u in self._ended.items() if u >= now}
        self._ended[principal.session_id] = until

    async def validate_session(self, principal: Principal) -> Principal | None:
        """Re-check a session: that it did not expire or end, and that the account or login
        method still exists and had no change since that ends it."""
        if time.time() - principal.auth_time > self.system.session_seconds:
            return None
        if not principal.session_id or principal.session_id in self._ended:
            return None
        if principal.provider == "local":
            rec = await self.get_local_user(principal.username)
            if rec is None or rec.disabled or principal.auth_time < rec.sessions_since:
                return None
            if Role(rec.role) != principal.role:
                principal = principal.model_copy(update={"role": Role(rec.role)})
        elif principal.provider.split(":")[0] in {t.value for t in ProviderType}:
            rec_id = principal.provider.split(":", 1)[1]
            provider = await self.get_provider(int(rec_id)) if rec_id.isdigit() else None
            if (
                provider is None
                or not provider.enabled
                or principal.auth_time < provider.sessions_since
            ):
                return None
        return principal
