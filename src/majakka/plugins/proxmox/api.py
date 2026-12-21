"""The Proxmox VE API: what is read from it, how guests are started and stopped, and the two
things that need SSH: creating the API token, and learning the certificate of the API."""

from __future__ import annotations

import asyncio
import json
import re
import shlex
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

USER = "majakka@pve"  # for the API only: it has no password
ROLE = "Majakka"
# See everything, and start and stop guests. Nothing else.
# Without SDN.Audit, the API leaves out bridges, and does not say so.
PRIVILEGES = "Datastore.Audit SDN.Audit Sys.Audit VM.Audit VM.PowerMgmt"
READ_AT_ONCE = 8  # configurations of guests
SETUPS_FRESH = timedelta(minutes=1)  # they take a request for each guest
POLL = 1.0  # seconds between looks at a task
_TOKEN = re.compile(r"[^\s!=@]+@[^\s!=@]+![^\s!=@]+=[\x21-\x7e]+")


class ApiError(RuntimeError):
    """The API said no. The message is for the user."""


class TokenRefusedError(ApiError):
    """The token is wrong, expired or deleted."""


# ------------------------------------------------------------------ what is read
class _Read(BaseModel):
    """Entries of the API: numbers can be text, and values that are not known can be null."""

    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True, populate_by_name=True)

    @model_validator(mode="before")
    @classmethod
    def _without_nulls(cls, data: Any) -> Any:
        return {k: v for k, v in data.items() if v is not None} if isinstance(data, dict) else data


class Guest(_Read):
    vmid: int
    kind: str  # "qemu" (a virtual machine) or "lxc" (a container), as in the API
    name: str = ""
    status: str = "unknown"  # running or stopped
    template: bool = False
    cpus: float = 0  # the limit of a container can be a part of one
    maxmem: int = 0  # bytes that it was given
    uptime: int = 0  # seconds
    tags: str = ""  # separated by ;

    @property
    def running(self) -> bool:
        return self.status == "running"


class Storage(_Read):
    storage: str
    type: str = ""
    content: str = ""
    total: int = 0  # bytes
    used: int = 0
    active: bool = False
    enabled: bool = True
    shared: bool = False


class Interface(_Read):
    iface: str
    type: str = ""
    active: bool = False
    autostart: bool = False
    address: str = ""
    cidr: str = ""
    cidr6: str = ""
    gateway: str = ""
    gateway6: str = ""
    bridge_ports: str = ""
    bridge_vlan_aware: bool = False
    slaves: str = ""  # of a bond
    vlan_id: str = Field(default="", alias="vlan-id")
    vlan_raw_device: str = Field(default="", alias="vlan-raw-device")
    comments: str = ""

    @property
    def vlan(self) -> tuple[str, str] | None:
        """The interface below it and the VLAN, if it is one, such as vmbr0.10."""
        if self.type != "vlan":
            return None
        below, _, tag = self.iface.rpartition(".")
        return self.vlan_raw_device or below, self.vlan_id or tag


class Nic(BaseModel):
    """A network card of a guest."""

    bridge: str
    vlan: str = ""


class Setup(BaseModel):
    """What the page shows from the configuration of a guest."""

    nics: list[Nic] = []
    iso: str = ""  # the image or drive that is in a CD drive


def setup_of(config: Mapping[str, Any]) -> Setup:
    """From a configuration such as {"net0": "virtio=...,bridge=vmbr0,tag=10",
    "ide2": "local:iso/debian.iso,media=cdrom"}. Nothing else in it is kept."""
    found = Setup()
    for key in sorted(config):
        first, *_ = values = str(config[key]).split(",")
        parts = dict(v.partition("=")[::2] for v in values)
        if re.fullmatch(r"net\d+", key) and parts.get("bridge"):
            found.nics.append(Nic(bridge=parts["bridge"], vlan=parts.get("tag", "")))
        elif re.fullmatch(r"(ide|sata|scsi)\d+", key) and parts.get("media") == "cdrom":
            disc = first.removeprefix("file=")
            # An empty drive, and the settings that Proxmox VE itself hands to a guest.
            if disc != "none" and "cloudinit" not in disc:
                name = "CD drive of the host" if disc == "cdrom" else disc.rpartition("/")[2]
                found.iso = ", ".join(filter(None, (found.iso, name)))
    return found


class NodeState(BaseModel):
    """One Proxmox VE host. In a cluster, the others are hosts of their own."""

    address: str  # where it was read
    read_at: datetime
    node: str
    uptime: int = 0
    guests: list[Guest] = []
    storages: list[Storage] = []
    interfaces: list[Interface] = []
    setups: dict[int, Setup | None] = {}  # by the id of the guest; None = could not be read
    setups_at: datetime | None = None  # when all of those were read
    hides_bridges: bool = False  # the token may not see them


class Api:
    """The API of one host, over ``HttpsApi``."""

    def __init__(self, http: Any) -> None:
        self._http = http

    async def _call(self, method: str, path: str, **more: Any) -> Any:
        r = await self._http.request(method, f"/api2/json{path}", **more)
        if r.status == 401:
            raise TokenRefusedError("Proxmox VE refused the API token.")
        if not r.ok:
            # The reason says what went wrong, such as "CT 101 not running".
            reason = " ".join(r.reason.split())[:300]
            raise ApiError(f"Proxmox VE answered: {reason or 'error'} ({r.status}).")
        try:
            return r.json()["data"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ApiError("The answer is not from the Proxmox VE API.") from exc

    async def get(self, path: str) -> Any:
        return await self._call("GET", path)

    async def _node(self) -> str:
        """The name of the host itself, which can be in a cluster with others."""
        for entry in await self.get("/cluster/status"):
            if entry.get("type") == "node" and entry.get("local"):
                return str(entry["name"])
        raise ApiError("Proxmox VE does not say which node this is.")

    async def _setups(self, node: str, guests: list[Guest]) -> dict[int, Setup | None]:
        limit = asyncio.Semaphore(READ_AT_ONCE)

        async def one(g: Guest) -> Setup | None:
            async with limit:
                try:
                    return setup_of(await self.get(f"/nodes/{node}/{g.kind}/{g.vmid}/config"))
                except TokenRefusedError:
                    raise
                except ApiError:  # such as one that was deleted just now
                    return None

        found = await asyncio.gather(*map(one, guests))
        return {g.vmid: setup for g, setup in zip(guests, found, strict=True)}

    async def _hides_bridges(self) -> bool:
        """Whether the token lacks the privilege for them. That can be on / or on a part of /sdn."""
        try:
            allowed = await self.get("/access/permissions")
        except TokenRefusedError:
            raise
        except ApiError:
            return False  # not known
        if not isinstance(allowed, dict):
            return False
        found = {p for path, ps in allowed.items() if path == "/" or path[:4] == "/sdn" for p in ps}
        return not found & {"SDN.Audit", "SDN.Use"}

    async def read(self, address: str, now: datetime, before: NodeState | None = None) -> NodeState:
        """``before``: what was read earlier. The setups in it are used for a while."""
        state = await self._read(address, now)
        known: dict[int, Setup | None] = {}
        state.setups_at = now
        if before and before.setups_at and now - before.setups_at < SETUPS_FRESH:
            known = {i: s for i, s in before.setups.items() if i in {g.vmid for g in state.guests}}
            state.setups_at, state.hides_bridges = before.setups_at, before.hides_bridges
        else:
            state.hides_bridges = await self._hides_bridges()
        new = [g for g in state.guests if g.vmid not in known]
        state.setups = known | await self._setups(state.node, new)
        return state

    async def _read(self, address: str, now: datetime) -> NodeState:
        node = await self._node()
        paths = ("status", "qemu", "lxc", "storage", "network")
        status, vms, containers, storages, interfaces = await asyncio.gather(
            *(self.get(f"/nodes/{node}/{p}") for p in paths)
        )
        guests = [{**g, "kind": "qemu"} for g in vms] + [{**g, "kind": "lxc"} for g in containers]
        try:
            return NodeState(
                address=address,
                read_at=now,
                node=node,
                uptime=status.get("uptime") or 0,
                guests=sorted(map(Guest.model_validate, guests), key=lambda g: g.vmid),
                storages=sorted(map(Storage.model_validate, storages), key=lambda s: s.storage),
                interfaces=sorted(map(Interface.model_validate, interfaces), key=lambda i: i.iface),
            )
        except ValidationError as exc:
            problem = exc.errors()[0]
            where = ".".join(map(str, problem["loc"]))
            raise ApiError(f"Cannot read the answer of the API: {where}, {problem['msg']}") from exc

    async def power(self, node: str, guest: Guest, verb: str) -> None:
        """Start, shutdown, stop or reboot a guest, and wait until that is done."""
        path = f"/nodes/{node}/{guest.kind}/{guest.vmid}/status/{verb}"
        task = str(await self._call("POST", path, data={}))
        # It becomes a part of the next path.
        if not re.fullmatch(r"UPID:[\w:.@!-]+", task, re.ASCII):
            raise ApiError("Proxmox VE did not say which task it started.")
        while True:
            state = await self.get(f"/nodes/{node}/tasks/{task}/status")
            if state.get("status") != "running":
                break
            await asyncio.sleep(POLL)
        result = str(state.get("exitstatus") or "unknown result")
        if result != "OK" and not result.startswith("WARNINGS"):
            raise ApiError(result[:300])


# ------------------------------------------------------------------ over SSH
_CONNECT = """
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
command -v pveum >/dev/null || { echo "This is not Proxmox VE: there is no pveum." >&2; exit 3; }
pveum role modify "$role" --privs "$privileges" >/dev/null 2>&1 ||
  pveum role add "$role" --privs "$privileges" >&2
pveum user modify "$user" --enable 1 >/dev/null 2>&1 ||
  pveum user add "$user" --comment "Used by Majakka" >&2
pveum acl modify / --users "$user" --roles "$role" >&2
pveum user token remove "$user" "$token" >/dev/null 2>&1 || true
pveum user token add "$user" "$token" --privsep 1 --comment "Used by Majakka" --output-format json
pveum acl modify / --tokens "$user!$token" --roles "$role" >&2
"""


def token_name(host_id: str) -> str:
    """Hosts in the same cluster share its users, so each host has a token of its own."""
    return f"majakka-{host_id}"


async def create_token(transport: Any, host_id: str) -> str:
    """Create the user, role and token as root. Returns the token as the API wants it."""
    values = {"user": USER, "role": ROLE, "privileges": PRIVILEGES, "token": token_name(host_id)}
    script = "".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items()) + _CONNECT
    done = await transport.run(script, sudo=True, timeout=120)
    if not done.ok:  # never show stdout: the token could be there
        reason = " ".join(done.stderr.split())[-300:] or "pveum failed"
        raise ApiError(f"Cannot create an API token: {reason}")
    for line in done.stdout.splitlines():
        try:
            made = json.loads(line)
            token = f"{made['full-tokenid']}={made['value']}"
        except (ValueError, KeyError, TypeError):
            continue
        if _TOKEN.fullmatch(token):
            return token
    raise ApiError("Cannot create an API token: pveum did not return one.")


def check_token(token: str) -> str:
    """Also for one that a user entered. The message does not repeat it."""
    if not _TOKEN.fullmatch(token):
        raise ApiError("The API token must look like user@realm!name=secret. Enter it again.")
    return token


async def read_certificate(transport: Any, address: str, port: int) -> str:
    """The certificate that the API uses, as the host itself sees it. This comes over SSH, so
    it is as trustworthy as the SSH host key, also if the certificate is self-signed."""
    places = ["127.0.0.1", f"[{address}]" if ":" in address else address]
    at = " ".join(shlex.quote(f"{p}:{port}") for p in places)
    done = await transport.run(
        f"for at in {at}; do "
        'cert=$(openssl s_client -connect "$at" </dev/null 2>/dev/null | '
        "openssl x509 2>/dev/null) || continue; "
        'if [ -n "$cert" ]; then echo "$cert"; exit 0; fi; done; exit 1',
        timeout=60,
    )
    begin, end = "-----BEGIN CERTIFICATE-----", "-----END CERTIFICATE-----"
    found = re.search(f"{begin}[A-Za-z0-9+/=\\s]+{end}", done.stdout)
    if not done.ok or found is None:
        raise ApiError(f"The Proxmox VE API does not answer on port {port} of the host itself.")
    return f"{found[0]}\n"
