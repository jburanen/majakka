"""Notifications: who gets told what happened, and how.

Core and plugins publish events on the event bus (see events.py). Those that users can be
notified of are in the catalog: core's own, below, and those that enabled plugins declare in
``PluginManifest.events``. Each has ``data["title"]`` and, if it likes, ``body``, ``link`` (a
path in Majakka) and ``key``.

Two things decide who gets one:

- **Rules**, on Settings > Notifications: these events go to these addresses by this notifier,
  such as failed jobs to ops@example.lan by email, or everything to a chat channel.
- **Personal rules**, on each user's own settings: the same, by the notifiers that can deliver
  to a person, to themselves. Email goes to the address in their profile. They can take only
  the events they caused, such as jobs they started: ``data["by"]`` is the username of whoever
  did; an event without it, such as a host that stops answering, comes either way.

Both can be limited to some plugins: an event comes from Majakka itself (``CORE_ID``) or from
plugins, such as a job that ran an action of apt, or an event that a plugin published. Its
``data["plugins"]`` says which; otherwise it is its source.

Notifiers are plugins that implement ``Notifier`` and declare ``PluginManifest.notifier``: core
decides, they deliver. Majakka keeps the rules and subscriptions, which are its own settings,
and no notification once it is sent.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from majakka.core.auth.models import Principal, Role
from majakka.core.db import Database, LocalUserRecord, PreferenceRecord, ProfileRecord
from majakka.core.events import EventBus
from majakka.core.logbook import SYSTEM, AuditLog, current_client, set_actor
from majakka.core.models import Event, Notification, Urgency
from majakka.core.organization import Organization
from majakka.core.plugins.capabilities import Capability, Notifier
from majakka.core.plugins.manager import PluginManager
from majakka.core.plugins.notify import AddressKind, EventSpec, NotifierSpec
from majakka.core.profiles import EMAIL_PATTERN, NOTIFY
from majakka.log import get_logger

log = get_logger(__name__)

RULES_KEY = "notification_rules"  # in the settings table: a list of Rule
SUBSCRIPTION = NOTIFY  # in PreferenceRecord.values: a Subscription
MAX_PERSONAL = 20  # rules of one user
TEST = "notify.test"
MAX_RULES = 100
MAX_TO = 20  # addresses in one rule
MAX_ADDRESS = 254
RATE = 30  # notifications that Majakka sends in a minute, at most: more are dropped
TIMEOUT = 60  # seconds that a notifier has to deliver one
CORE = "Majakka"
CORE_ID = "core"  # what events of Majakka itself come from, in Rule.plugins

CORE_EVENTS = (
    EventSpec(type="job.failed", label="A job failed", urgency=Urgency.WARNING),
    EventSpec(
        type="job.partial",
        label="A job worked on only some of its hosts",
        urgency=Urgency.WARNING,
    ),
    EventSpec(type="job.succeeded", label="A job finished without errors"),
    EventSpec(
        type="host.down",
        label="A host stopped answering pings",
        description="For hosts that are pinged.",
        urgency=Urgency.CRITICAL,
    ),
    EventSpec(type="host.up", label="A host answers pings again"),
    EventSpec(
        type="host.maintenance",
        label="The maintenance window of a host begins",
        description="For hosts that have one, in their settings.",
    ),
    EventSpec(
        type="exception.accepted",
        label="Someone accepted an issue on a host",
        description="From then on, it does not count as a warning. The exception log has them.",
    ),
    EventSpec(type="exception.withdrawn", label="An issue on a host is no longer accepted"),
    EventSpec(
        type="auth.failed",
        label="A sign-in failed",
        description="At most every ten minutes for each address it came from.",
        urgency=Urgency.WARNING,
        admin_only=True,
        throttle_seconds=600,
    ),
)


class Rule(BaseModel):
    """These events go to these addresses by this notifier."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    events: list[str]
    notifier: str  # the id of the plugin
    to: list[str] = Field(default_factory=list)  # empty for a notifier with AddressKind.NONE
    # Only events from these: CORE_ID and plugin ids. Empty for all, also plugins added later.
    plugins: list[str] = Field(default_factory=list)
    enabled: bool = True


class PersonalRule(BaseModel):
    """These events go to the user by this notifier: to the address they entered, or for email
    with none, to the address in their profile, which it then follows."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    events: list[str]
    notifier: str
    address: str = ""  # for AddressKind.TEXT; for EMAIL "" is the one in their profile
    plugins: list[str] = Field(default_factory=list)  # as in Rule.plugins
    only_mine: bool = False  # only events that they caused, and those that no one did
    enabled: bool = True


class Subscription(BaseModel):
    """What one user wants to be told, kept with their other choices."""

    rules: list[PersonalRule] = Field(default_factory=list)
    # Their role when they last saved or signed in: Majakka cannot ask a directory between
    # sign-ins. Local accounts are looked up instead.
    role: int = Role.READ_ONLY


@dataclass(frozen=True)
class NotifierInfo:
    id: str  # of the plugin
    name: str  # its long name
    spec: NotifierSpec


@dataclass(frozen=True)
class Delivery:
    """How the last delivery by a notifier went: shown on the settings page. In memory only."""

    at: datetime
    error: str = ""


@dataclass(frozen=True)
class Origin:
    """What events can come from: Majakka itself (manifest None), or a plugin."""

    id: str
    name: str
    manifest: Any = None  # the PluginManifest, for its icon


@dataclass(frozen=True)
class CatalogEntry:
    source: str  # "Majakka", or the long name of the plugin
    spec: EventSpec


def is_email(value: str) -> bool:
    return bool(EMAIL_PATTERN.fullmatch(value)) and len(value) <= MAX_ADDRESS


class Notifications:
    def __init__(
        self,
        db: Database,
        bus: EventBus,
        plugins: PluginManager,
        audit: AuditLog,
        organization: Organization,
        base_url: Callable[[], str],
    ) -> None:
        self._db = db
        self._bus = bus
        self._plugins = plugins
        self._audit = audit
        self._organization = organization
        self._base_url = base_url
        self.rules: list[Rule] = []
        self.deliveries: dict[str, Delivery] = {}  # notifier id -> the last
        self._sent: list[float] = []  # when, in the last minute
        self._last: dict[tuple[str, str], float] = {}  # (event type, key) -> when, to throttle
        self._tasks: set[asyncio.Task[None]] = set()

    async def load(self) -> None:
        saved = await self._db.get_setting(RULES_KEY)
        rules = []
        for raw in saved if isinstance(saved, list) else []:
            try:
                rules.append(Rule.model_validate(raw))
            except ValidationError:
                continue
        self.rules = rules
        self._bus.subscribe("", self._on_event)

    async def stop(self) -> None:
        self._bus.unsubscribe("", self._on_event)
        for task in list(self._tasks):
            task.cancel()

    # ------------------------------------------------------------------ what there is
    def catalog(self) -> list[CatalogEntry]:
        """The events users can be notified of: Majakka's own, then those of enabled plugins."""
        found = [CatalogEntry(CORE, spec) for spec in CORE_EVENTS]
        for loaded in self._plugins.plugins.values():
            manifest = loaded.instance.manifest
            found.extend(CatalogEntry(manifest.long_name, spec) for spec in manifest.events)
        return found

    def origins(self) -> list[Origin]:
        """What events can come from: Majakka itself, then the enabled plugins that run actions
        or publish events of their own."""
        found = [
            Origin(m.id, m.long_name, m)
            for m in (p.instance.manifest for p in self._plugins.plugins.values())
            if m.actions or m.events
        ]
        return [Origin(CORE_ID, CORE), *sorted(found, key=lambda o: o.name.lower())]

    def _check_plugins(self, plugins: Iterable[str] | None) -> list[str]:
        """None for all. Raises ValueError with a message for the user."""
        if plugins is None:
            return []
        chosen = list(dict.fromkeys(plugins))
        if not chosen:
            raise ValueError("Choose at least one plugin, or all of them.")
        known = {o.id for o in self.origins()}
        return [p for p in chosen if p in known] or [CORE_ID]

    def plugin_names(self, ids: Iterable[str]) -> list[str]:
        names = {o.id: o.name for o in self.origins()}
        return [names.get(i, i) for i in ids]

    def spec(self, event_type: str) -> EventSpec | None:
        return next((e.spec for e in self.catalog() if e.spec.type == event_type), None)

    def notifiers(self) -> list[NotifierInfo]:
        found = []
        for plugin in self._plugins.with_capability(Capability.MAJAKKA_NOTIFIER):
            manifest = plugin.manifest
            if manifest.notifier is not None:
                found.append(NotifierInfo(manifest.id, manifest.long_name, manifest.notifier))
        return sorted(found, key=lambda n: n.name.lower())

    def notifier(self, plugin_id: str) -> NotifierInfo | None:
        return next((n for n in self.notifiers() if n.id == plugin_id), None)

    # ------------------------------------------------------------------ rules
    def check_rule(
        self,
        events: Iterable[str],
        notifier: str,
        to: str,
        plugins: Iterable[str] | None = None,
        enabled: bool = True,
    ) -> Rule:
        """A rule from what was entered: ``to`` has addresses separated by commas or new
        lines, ``plugins`` None for all. Raises ValueError with a message for the user."""
        chosen = list(dict.fromkeys(events))
        if not chosen:
            raise ValueError("Choose at least one event.")
        known = {e.spec.type for e in self.catalog()}
        if unknown := [e for e in chosen if e not in known]:
            raise ValueError(f"Unknown events: {', '.join(unknown)[:200]}.")
        info = self.notifier(notifier)
        if info is None:
            raise ValueError("Choose a notifier.")
        addresses = self._addresses(info, to)
        return Rule(
            events=chosen,
            notifier=notifier,
            to=addresses,
            plugins=self._check_plugins(plugins),
            enabled=enabled,
        )

    def _addresses(self, info: NotifierInfo, text: str) -> list[str]:
        found = list(
            dict.fromkeys(a.strip() for a in text.replace("\n", ",").split(",") if a.strip())
        )
        kind = info.spec.address
        if kind is AddressKind.NONE:
            return []
        if not found:
            what = "email address" if kind is AddressKind.EMAIL else info.spec.address_label
            raise ValueError(f"Enter at least one {what.lower() or 'address'}.")
        if len(found) > MAX_TO:
            raise ValueError(f"At most {MAX_TO} addresses in one rule.")
        if any(len(a) > MAX_ADDRESS for a in found):
            raise ValueError(f"An address has at most {MAX_ADDRESS} characters.")
        if kind is AddressKind.EMAIL:
            if wrong := [a for a in found if not is_email(a)]:
                raise ValueError(f"Not an email address: {wrong[0][:80]}.")
            if denied := [a for a in found if not self._organization.email_allowed(a)]:
                raise ValueError(
                    f"Notifications may not go to {denied[0][:80]}: see the Organization "
                    "settings for the domains they may go to."
                )
        return found

    def rule(self, rule_id: str) -> Rule | None:
        return next((r for r in self.rules if r.id == rule_id), None)

    async def add_rule(self, rule: Rule) -> None:
        if len(self.rules) >= MAX_RULES:
            raise ValueError(f"At most {MAX_RULES} rules.")
        await self._save_rules([*self.rules, rule])
        await self._audit.record("notify.add", self._describe(rule), **self._detail(rule))

    async def change_rule(self, rule_id: str, new: Rule) -> None:
        if self.rule(rule_id) is None:
            raise ValueError("That rule is no longer there.")
        new = new.model_copy(update={"id": rule_id})
        await self._save_rules([new if r.id == rule_id else r for r in self.rules])
        await self._audit.record("notify.edit", self._describe(new), **self._detail(new))

    async def set_enabled(self, rule_id: str, enabled: bool) -> None:
        old = self.rule(rule_id)
        if old is None:
            raise ValueError("That rule is no longer there.")
        if old.enabled != enabled:
            await self.change_rule(rule_id, old.model_copy(update={"enabled": enabled}))

    async def delete_rule(self, rule_id: str) -> None:
        old = self.rule(rule_id)
        if old is None:
            return
        await self._save_rules([r for r in self.rules if r.id != rule_id])
        await self._audit.record("notify.delete", self._describe(old))

    async def _save_rules(self, rules: list[Rule]) -> None:
        await self._db.set_setting(RULES_KEY, [r.model_dump() for r in rules])
        self.rules = rules

    def _describe(self, rule: Rule) -> str:
        info = self.notifier(rule.notifier)
        return f"{info.spec.label if info else rule.notifier}: {', '.join(rule.events)}"[:128]

    @staticmethod
    def _detail(rule: Rule) -> dict[str, Any]:
        return {
            "events": rule.events,
            "to": rule.to,
            "plugins": rule.plugins or "all",
            "enabled": rule.enabled,
        }

    # ------------------------------------------------------------------ subscriptions
    async def subscription(self, owner: str) -> Subscription:
        async with self._db.session() as s:
            rec = await s.get(PreferenceRecord, owner)
        raw = (rec.values if rec else {}).get(SUBSCRIPTION)
        try:
            return Subscription.model_validate(raw) if isinstance(raw, dict) else Subscription()
        except ValidationError:
            return Subscription()

    def offered(self, principal: Principal) -> list[CatalogEntry]:
        """The events this user may choose."""
        role = principal.role_for()
        return [e for e in self.catalog() if role >= _audience(e.spec)]

    def my_rule(self, mine: Subscription, rule_id: str) -> PersonalRule | None:
        return next((r for r in mine.rules if r.id == rule_id), None)

    def check_my_rule(
        self,
        principal: Principal,
        events: Iterable[str],
        notifier: str,
        address: str = "",
        plugins: Iterable[str] | None = None,
        only_mine: bool = False,
        enabled: bool = True,
        profile_email: str = "",
    ) -> PersonalRule:
        """A personal rule from what was entered: an email address that is the one in their
        profile is kept as "", to follow it. Raises ValueError with a message for the user."""
        offered = {e.spec.type for e in self.offered(principal)}
        chosen = [e for e in dict.fromkeys(events) if e in offered]
        if not chosen:
            raise ValueError("Choose at least one event.")
        info = self.notifier(notifier)
        if info is None or not info.spec.personal:
            raise ValueError("Choose how it is sent to you.")
        address = address.strip() if info.spec.address is not AddressKind.NONE else ""
        if info.spec.address is AddressKind.EMAIL:
            if address.lower() == profile_email.strip().lower():
                address = ""
            elif address:
                found = self._addresses(info, address)
                if len(found) != 1:
                    raise ValueError("Enter one email address.")
                address = found[0]
            elif not profile_email:
                raise ValueError("Enter the email address to send to.")
        if info.spec.address is AddressKind.TEXT and not address:
            raise ValueError(
                f"Enter your {info.spec.address_label.lower() or 'address'} for {info.spec.label}."
            )
        if len(address) > MAX_ADDRESS or not address.isprintable():
            raise ValueError(f"The address: at most {MAX_ADDRESS} characters, on one line.")
        return PersonalRule(
            events=chosen,
            notifier=notifier,
            address=address,
            plugins=self._check_plugins(plugins),
            only_mine=only_mine,
            enabled=enabled,
        )

    async def save_my_rule(
        self, principal: Principal, rule_id: str | None, rule: PersonalRule
    ) -> None:
        """Add the rule (rule_id None) or change one. Raises ValueError with a message for the
        user."""
        mine = await self.subscription(principal.key)
        if rule_id is None:
            if len(mine.rules) >= MAX_PERSONAL:
                raise ValueError(f"You have {MAX_PERSONAL} rules, the most there can be.")
            rules = [*mine.rules, rule]
        else:
            if self.my_rule(mine, rule_id) is None:
                raise ValueError("That rule is no longer there.")
            rule = rule.model_copy(update={"id": rule_id})
            rules = [rule if r.id == rule_id else r for r in mine.rules]
        await self._keep_mine(principal, rules)
        await self._audit.record(
            "notify.subscribe", principal.username, events=rule.events, enabled=rule.enabled
        )

    async def set_my_enabled(self, principal: Principal, rule_id: str, enabled: bool) -> None:
        old = self.my_rule(await self.subscription(principal.key), rule_id)
        if old is None:
            raise ValueError("That rule is no longer there.")
        if old.enabled != enabled:
            await self.save_my_rule(principal, rule_id, old.model_copy(update={"enabled": enabled}))

    async def delete_my_rule(self, principal: Principal, rule_id: str) -> None:
        mine = await self.subscription(principal.key)
        old = self.my_rule(mine, rule_id)
        if old is not None:
            await self._keep_mine(principal, [r for r in mine.rules if r.id != rule_id])
            await self._audit.record("notify.unsubscribe", principal.username, events=old.events)

    async def _keep_mine(self, principal: Principal, rules: list[PersonalRule]) -> None:
        new = Subscription(rules=rules, role=principal.role_for())
        await self._keep(principal.key, new if rules else None)

    async def signed_in(self, principal: Principal) -> None:
        """At each sign-in: what they may be told follows their role, which may have changed."""
        mine = await self.subscription(principal.key)
        if mine.rules and mine.role != principal.role_for():
            await self._keep(principal.key, mine.model_copy(update={"role": principal.role_for()}))

    async def _keep(self, owner: str, value: Subscription | None) -> None:
        async with self._db.session() as s, s.begin():
            rec = await s.get(PreferenceRecord, owner)
            values = dict(rec.values) if rec else {}
            if value is None:
                values.pop(SUBSCRIPTION, None)
            else:
                values[SUBSCRIPTION] = value.model_dump()
            if rec is None and values:
                s.add(PreferenceRecord(owner=owner, values=values))
            elif rec is not None and values:
                rec.values = values
            elif rec is not None:
                await s.delete(rec)

    async def email_of(self, owner: str) -> str:
        """The address in the user's profile: their own, or else the one from sign-in."""
        async with self._db.session() as s:
            rec = await s.get(ProfileRecord, owner)
        if rec is None:
            return ""
        return rec.email or str(rec.learned.get("email", ""))

    # ------------------------------------------------------------------ sending
    async def _on_event(self, event: Event) -> None:
        spec = self.spec(event.type)
        if spec is None:
            return
        key = (event.type, str(event.data.get("key", "")))
        now = time.monotonic()
        if spec.throttle_seconds and now - self._last.get(key, -1e9) < spec.throttle_seconds:
            return
        self._last[key] = now
        by = event.data.get("by")
        targets = await self._targets(spec, _origins(event), str(by) if by else None)
        if not targets:
            return
        notification = self._notification(event, spec)
        for plugin_id, to in targets.items():
            self._start(self._deliver(plugin_id, notification, sorted(to)))

    def _start(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _notification(self, event: Event, spec: EventSpec) -> Notification:
        data = event.data
        link = str(data.get("link", ""))
        if link.startswith("/"):
            link = self._base_url().rstrip("/") + link
        return Notification(
            event_type=event.type,
            title=str(data.get("title") or spec.label)[:200],
            body=str(data.get("body", ""))[:4000],
            urgency=spec.urgency,
            link=link if link.startswith(("https://", "http://")) else "",
            occurred_at=event.occurred_at,
        )

    async def _targets(
        self, spec: EventSpec, origins: set[str], by: str | None = None
    ) -> dict[str, set[str]]:
        """The addresses by notifier: from the rules, and from the users' own, for an event from
        these plugins (or CORE_ID) that this user caused (None: no one)."""
        notifiers = {n.id: n for n in self.notifiers()}
        found: dict[str, set[str]] = defaultdict(set)
        for rule in self.rules:
            info = notifiers.get(rule.notifier)
            from_these = not rule.plugins or bool(origins & set(rule.plugins))
            if rule.enabled and from_these and spec.type in rule.events and info is not None:
                allowed = [a for a in rule.to if self._may_get(info, a)]
                if allowed or info.spec.address is AddressKind.NONE:
                    found[rule.notifier].update(allowed)
        for owner, mine in await self._subscribers():
            username = owner.partition("/")[2]
            wanted = [
                r
                for r in mine.rules
                if r.enabled
                and spec.type in r.events
                and r.notifier in notifiers
                and (not r.plugins or origins & set(r.plugins))
                and not (r.only_mine and by is not None and by != username)
            ]
            if not wanted or not await self._may_receive(owner, mine, spec):
                continue
            for r in wanted:
                info = notifiers[r.notifier]
                if not info.spec.personal:
                    continue
                address = r.address
                if info.spec.address is AddressKind.EMAIL and not address:
                    address = await self.email_of(owner)
                if address and self._may_get(info, address):
                    found[r.notifier].add(address)
        return dict(found)

    def _may_get(self, info: NotifierInfo, address: str) -> bool:
        if info.spec.address is AddressKind.EMAIL:
            return is_email(address) and self._organization.email_allowed(address)
        return True

    async def _subscribers(self) -> list[tuple[str, Subscription]]:
        async with self._db.session() as s:
            records = (await s.scalars(select(PreferenceRecord))).all()
        found = []
        for rec in records:
            raw = rec.values.get(SUBSCRIPTION)
            if isinstance(raw, dict):
                try:
                    found.append((rec.owner, Subscription.model_validate(raw)))
                except ValidationError:
                    continue
        return found

    async def _may_receive(self, owner: str, mine: Subscription, spec: EventSpec) -> bool:
        role = mine.role
        provider, _, username = owner.partition("/")
        if provider == "local":  # look it up: it may be disabled, deleted or changed
            async with self._db.session() as s:
                user = await s.get(LocalUserRecord, username)
            if user is None or user.disabled:
                return False
            role = user.role
        return role >= _audience(spec)

    async def _deliver(self, plugin_id: str, notification: Notification, to: list[str]) -> None:
        set_actor(SYSTEM)  # in a task of its own: an event is the reason, and not a user
        now = time.monotonic()
        self._sent = [t for t in self._sent if now - t < 60]
        if len(self._sent) >= RATE:
            log.warning("notify.dropped", event_type=notification.event_type, notifier=plugin_id)
            return
        self._sent.append(now)
        try:
            await self.send(plugin_id, notification, to)
        except (ValueError, ConnectionError) as exc:
            log.warning("notify.failed", notifier=plugin_id, error=str(exc))

    async def send(self, plugin_id: str, notification: Notification, to: list[str]) -> None:
        """Deliver now, by this notifier. Raises ValueError or ConnectionError with a message
        for the user."""
        loaded = self._plugins.plugins.get(plugin_id)
        plugin = loaded.instance if loaded else None
        if not isinstance(plugin, Notifier):
            raise ValueError("That notifier is not enabled.")
        try:
            async with asyncio.timeout(TIMEOUT):
                await plugin.deliver(notification, to)
        except (ValueError, ConnectionError) as exc:
            self.deliveries[plugin_id] = Delivery(datetime.now(UTC), str(exc)[:300] or "failed")
            raise
        except Exception as exc:
            message = "It did not answer in time." if isinstance(exc, TimeoutError) else repr(exc)
            self.deliveries[plugin_id] = Delivery(datetime.now(UTC), message[:300])
            raise ConnectionError(message[:300]) from exc
        self.deliveries[plugin_id] = Delivery(datetime.now(UTC))

    async def test(self, plugin_id: str, to: str, who: str) -> None:
        """Send a test by this notifier. ``to``: addresses as in a rule. Raises ValueError or
        ConnectionError with a message for the user."""
        info = self.notifier(plugin_id)
        if info is None:
            raise ValueError("That notifier is not enabled.")
        addresses = self._addresses(info, to)
        notification = Notification(
            event_type=TEST,
            title="Test notification from Majakka",
            body=f"{who} sent this test from Majakka. It works.",
            link=self._base_url().rstrip("/") + "/",
        )
        try:
            await self.send(plugin_id, notification, addresses)
        finally:
            await self._audit.record(
                "notify.test",
                info.spec.label,
                success=self.deliveries.get(plugin_id, Delivery(datetime.now(UTC))).error == "",
                to=addresses,
            )

    # ------------------------------------------------------------------ core's events
    async def audited(self, action: str, subject: str | None, success: bool) -> None:
        """Called for each entry of the audit log: a failed sign-in is an event."""
        if action == "auth.login" and not success:
            client = current_client() or "an unknown address"
            await self._bus.publish(
                Event(
                    type="auth.failed",
                    source="core",
                    data={
                        "title": f"Sign-in failed for {subject or 'someone'}",
                        "body": f"From {client}. The audit log has the details.",
                        "link": "/logs",
                        "key": client,
                        "by": subject or "",
                    },
                )
            )


def _origins(event: Event) -> set[str]:
    """What the event comes from: data["plugins"], or else its source."""
    given = event.data.get("plugins")
    if isinstance(given, list) and given:
        return {str(p) for p in given}
    return {CORE_ID if event.source == "core" else event.source}


def _audience(spec: EventSpec) -> Role:
    if spec.admin_only:
        return Role.ADMINISTRATOR
    return Role.OPERATOR if spec.writers_only else Role.READ_ONLY
