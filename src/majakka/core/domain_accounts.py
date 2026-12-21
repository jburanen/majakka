"""Windows domain accounts that Majakka uses on hosts, and one new password for all of those.

There is no list of them to keep: which account a host uses is read along with its other
facts, see access.py. Each host has its own copy of the password in the vault.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from majakka.core.access import AccessMonitor, AccessState
from majakka.core.inventory import REFERENCE, HostError, InventoryService
from majakka.core.models import Host
from majakka.core.secrets import HOST_PREFIX, SecretNotFoundError, SecretStore
from majakka.core.transport import Login, LoginRefusedError, TransportFactory
from majakka.log import get_logger

log = get_logger(__name__)

TIMEOUT = 15  # seconds, to sign in to one host
TIMEOUT_ALL = 50  # to find one that answers; reverse proxies often give up after 60


@dataclass(frozen=True, slots=True)
class DomainAccount:
    name: str  # as Windows writes it: DOMAIN\\user
    domain: str  # the DNS name of the domain of its hosts
    hosts: list[Host]  # those that work first

    @property
    def elsewhere(self) -> list[Host]:
        """The hosts whose password is a Docker secret, so Majakka cannot change it."""
        return [h for h in self.hosts if not _in_vault(h)]


@dataclass(frozen=True, slots=True)
class SavedLogin:
    username: str
    domain: str
    password: str = field(repr=False)
    setting: str = field(repr=False)  # for the setting "password" of a host


@dataclass(frozen=True, slots=True)
class Changed:
    account: str
    hosts: list[Host]  # that have the new password now
    checked_on: Host
    elsewhere: list[Host]


class DomainAccounts:
    def __init__(
        self,
        inventory: InventoryService,
        access: AccessMonitor,
        transports: TransportFactory,
        secrets: SecretStore,
    ) -> None:
        self._secrets = secrets
        self._inventory = inventory
        self._access = access
        self._transports = transports
        self._changing = asyncio.Lock()
        self._testing: set[asyncio.Task[object]] = set()

    def all(self) -> list[DomainAccount]:
        found: dict[tuple[str, str], list[Host]] = {}
        names: dict[tuple[str, str], tuple[str, str]] = {}
        for h in self._inventory.all():
            name, domain = self._access.domain_account(h)
            if name and domain and self._inventory.is_own(h.id) and "password" in h.secret_refs:
                key = (domain.lower(), name.lower())
                names.setdefault(key, (name, domain.lower()))
                found.setdefault(key, []).append(h)
        return [
            DomainAccount(*names[key], sorted(hosts, key=self._order))
            for key, hosts in sorted(found.items())
        ]

    def _order(self, host: Host) -> tuple[bool, str]:
        return self._access.status(host).state is not AccessState.WORKING, host.name.lower()

    def of(self, host: Host) -> DomainAccount | None:
        return next((a for a in self.all() if host.id in {h.id for h in a.hosts}), None)

    def login_of(self, host_id: str) -> SavedLogin | None:
        """The domain account of that host, for another host to use too."""
        host = self._inventory.get(host_id)
        account = self.of(host) if host else None
        if host is None or account is None:
            return None
        ref = host.secret_refs["password"]
        try:
            password = self._secrets.get(ref).reveal()
        except (SecretNotFoundError, ValueError) as exc:
            raise HostError(f"The password of {account.name} cannot be read.") from exc
        # The other host uses the same Docker secret, or gets a copy of its own.
        setting = password if _in_vault(host) else f"{REFERENCE}{ref}"
        return SavedLogin(account.name, account.domain, password, setting)

    async def change_password(self, name: str, password: str) -> Changed:
        """Save the new password for all hosts with the account, after it worked on one of them.
        Only one: a wrong password on all of them could lock the account."""
        if not password or any(c in password for c in "\r\n\0") or len(password) > 1000:
            raise HostError("Password: enter the new one, without line breaks.")
        if password.startswith(REFERENCE):
            raise HostError("Password: enter the password itself, not the name of a secret.")
        async with self._changing:
            account = next((a for a in self.all() if a.name.lower() == name.lower()), None)
            if account is None:
                raise HostError("No host uses this domain account.")
            hosts = [h for h in account.hosts if _in_vault(h)]
            if not hosts:
                raise HostError("The password of this account is a Docker secret. Change it there.")
            checked_on = await self._try(account, password)
            saved = await self._inventory.set_password(hosts, password)
        self._access.verified(checked_on, sudo=False)
        # In the background: see if it works on the others, and read what was forgotten.
        for h in saved:
            task: asyncio.Task[object] = asyncio.create_task(self._access.test(h))
            self._testing.add(task)
            task.add_done_callback(self._testing.discard)
        return Changed(account.name, saved, checked_on, account.elsewhere)

    async def _try(self, account: DomainAccount, password: str) -> Host:
        """Returns the first host that accepts it."""
        login = Login(account.name, password=password)
        try:
            async with asyncio.timeout(TIMEOUT_ALL):
                for h in account.hosts:
                    try:
                        async with asyncio.timeout(TIMEOUT):
                            transport = await self._transports.open_as(h, login)
                    except LoginRefusedError as exc:
                        raise HostError(
                            f"{h.name} refused the new password, so Majakka changed nothing. Check "
                            "the password, that it is changed in the domain already, and that the "
                            "account is not locked."
                        ) from exc
                    except Exception as exc:  # noqa: BLE001 - says nothing about the password
                        log.info("domain.not_checked", host=h.id, error=type(exc).__name__)
                        continue
                    async with transport:
                        return h
        except TimeoutError:
            pass
        raise HostError(
            "Majakka could not check the new password, because none of the hosts with this account "
            "answered. It changed nothing. Try again when one of them is on."
        )


def _in_vault(host: Host) -> bool:
    return host.secret_refs["password"].startswith(HOST_PREFIX)
