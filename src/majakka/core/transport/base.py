from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from majakka.core.host_keys import HostKeyService
    from majakka.core.models import Target
    from majakka.core.secrets import SecretStore


@dataclass(slots=True)
class CommandResult:
    exit_status: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.exit_status == 0


class Transport(ABC):
    """A connection to a single target."""

    @abstractmethod
    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        """Run a command on the target."""

    @abstractmethod
    async def close(self) -> None: ...

    async def __aenter__(self) -> Transport:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()


class TransportFactory:
    """Creates transports for targets based on ``target.connection.transport``."""

    def __init__(self, secrets: SecretStore, host_keys: HostKeyService | None = None) -> None:
        self._secrets = secrets
        self._host_keys = host_keys

    async def open(self, target: Target) -> Transport:
        kind = target.connection.transport
        if kind == "ssh":
            from majakka.core.transport.ssh import SSHTransport

            return await SSHTransport.connect(target, self._secrets, self._host_keys)
        raise ValueError(f"unsupported transport {kind!r} for target {target.id}")
