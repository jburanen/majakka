"""The Proxmox VE API: what is read from it, how guests are started and stopped, and the two
things that need SSH: creating the API token, and learning the certificate of the API."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
import shlex
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from majakka.core.plugins import Console

USER = "majakka@pve"  # for the API only: it has no password
ROLE = "Majakka"
# See everything, start and stop guests, open their consoles, change the disc in their CD drives,
# their options and their display, and make and delete snapshots. It cannot roll back to one.
# Without SDN.Audit, the API leaves out bridges, and does not say so.
# VM.Config.Options is for the start at boot. Proxmox VE also wants Sys.Modify on / to change the
# order and delays of a virtual machine. That one allows more, such as changing the network of the
# host: Majakka uses it for nothing else.
PRIVILEGES = (
    "Datastore.Audit SDN.Audit Sys.Audit Sys.Modify VM.Audit VM.Config.CDROM VM.Config.HWType "
    "VM.Config.Options VM.Console VM.PowerMgmt VM.Snapshot"
)
# To ask the QEMU guest agent for the addresses of a guest. Proxmox VE 9 has the first, and
# Proxmox VE 8 only the second.
AGENT_PRIVILEGES = ("VM.GuestAgent.Audit", "VM.Monitor")
AGENT_TIMEOUT = 5  # seconds: an agent that was turned on, but does not run, can be slow to say so
# Network interfaces of a guest whose addresses are not the address of the guest itself.
NOT_ITS_OWN = ("docker", "br-", "veth", "virbr", "cni")
READ_AT_ONCE = 8  # configurations of guests
SETUPS_FRESH = timedelta(minutes=1)  # they take a request for each guest
POLL = 1.0  # seconds between looks at a task
PORT = 8006  # of the API and the web interface
CONSOLE_TIMEOUT = 15  # seconds for a console to begin
MAX_SENT = 64 * 1024  # bytes in one message: Proxmox VE takes up to 128 KiB
_TOKEN = re.compile(r"[^\s!=@]+@[^\s!=@]+![^\s!=@]+=[\x21-\x7e]+")


class ApiError(RuntimeError):
    """The API said no. The message is for the user."""


class TokenRefusedError(ApiError):
    """The token is wrong, expired or deleted."""


class NotAllowedError(ApiError):
    """The token lacks a privilege, such as one that a newer version of Majakka needs."""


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


class Boot(BaseModel):
    """Whether a guest starts with its host, and when."""

    on: bool = False
    order: int | None = None  # None: after all that have one
    up: int | None = None  # seconds to wait before the next one starts; None = the usual
    down: int | None = None  # seconds that it gets to shut down; None = the usual

    @property
    def startup(self) -> str:
        """As Proxmox VE has it, such as "order=1,up=30"."""
        parts = {"order": self.order, "up": self.up, "down": self.down}
        return ",".join(f"{k}={v}" for k, v in parts.items() if v is not None)


class Setup(BaseModel):
    """What the page shows from the configuration of a guest."""

    nics: list[Nic] = []
    iso: str = ""  # the image or drive that is in a CD drive
    cd_drives: dict[str, str] = {}  # such as {"ide2": "local:iso/debian.iso"}, or "none" if empty
    agent: bool = False  # whether the QEMU guest agent is turned on
    sockets: int = 0  # of a virtual machine; 0 = not known
    cores: int = 0  # in each socket
    fixed: list[str] = []  # addresses that Proxmox VE gives it, also if it does not run
    os: str = ""  # as Proxmox VE names it, such as l26, win11 or debian
    addresses: list[str] = []  # that the guest has now, as the agent or Proxmox VE says
    boot: Boot = Field(default_factory=Boot)
    clipboard: bool = False  # whether the screen shares the clipboard, if need be after a restart
    # Whether it can, with the display that it has. A container has none.
    can_share: bool = True


class Image(BaseModel):
    """An ISO image on a storage."""

    volid: str  # such as local:iso/debian-13.iso
    size: int = 0  # bytes

    @property
    def name(self) -> str:
        return self.volid.rpartition("/")[2]

    @property
    def storage(self) -> str:
        return self.volid.partition(":")[0]


# Those that Majakka made before updates: only these are deleted again. Others that it made, for a
# job or workflow, have another name.
AUTOMATIC = re.compile(r"majakka-\d{8}-\d{6}")


def snapshot_name(now: datetime, automatic: bool) -> str:
    return f"majakka-{'' if automatic else 'manual-'}{now:%Y%m%d-%H%M%S}"


IMAGE = re.compile(r"[A-Za-z][\w.-]*:iso/[^\s,;=]+")
STORAGE = re.compile(r"[A-Za-z][\w.-]*")


def _number(text: str) -> int:
    return int(text) if text.isdecimal() else 0


def _fixed(parts: Mapping[str, str]) -> list[str]:
    """The IPv4 address in ip=192.0.2.5/24. Not in ip=dhcp."""
    try:
        return [str(ipaddress.IPv4Interface(parts["ip"]).ip)]
    except (KeyError, ValueError):
        return []


def setup_of(config: Mapping[str, Any]) -> Setup:
    """From a configuration such as {"net0": "virtio=...,bridge=vmbr0,tag=10",
    "ide2": "local:iso/debian.iso,media=cdrom"}. Nothing else in it is kept."""
    found = Setup()
    for key in sorted(config):
        first, *_ = values = str(config[key]).split(",")
        parts = dict(v.partition("=")[::2] for v in values)
        if re.fullmatch(r"net\d+", key) and parts.get("bridge"):
            found.nics.append(Nic(bridge=parts["bridge"], vlan=parts.get("tag", "")))
            found.fixed += _fixed(parts)
        elif re.fullmatch(r"ipconfig\d+", key):  # for cloud-init
            found.fixed += _fixed(parts)
        elif re.fullmatch(r"(ide|sata|scsi)\d+", key) and parts.get("media") == "cdrom":
            disc = first.removeprefix("file=")
            found.cd_drives[key] = disc
            # An empty drive, and the settings that Proxmox VE itself hands to a guest.
            if disc != "none" and "cloudinit" not in disc:
                name = "CD drive of the host" if disc == "cdrom" else disc.rpartition("/")[2]
                found.iso = ", ".join(filter(None, (found.iso, name)))
        elif key == "agent":  # such as "1", or "enabled=1,fstrim_cloned_disks=1"
            found.agent = "1" in (first, parts.get("enabled"))
        elif key == "onboot":
            found.boot.on = first == "1"
        elif key == "startup":  # such as "order=1,up=30,down=60", or only "1"
            for value in values:
                if m := re.fullmatch(r"\s*(?:(order|up|down)=)?(\d+)\s*", value):
                    setattr(found.boot, m[1] or "order", int(m[2]))
        elif key == "vga":  # such as "virtio,memory=64,clipboard=vnc"
            display = parts.get("type") or ("" if "=" in first else first)
            found.clipboard = parts.get("clipboard") == "vnc"
            found.can_share = not display.startswith(("none", "serial"))
        elif key == "ostype":
            found.os = first
        elif key in ("sockets", "cores"):
            setattr(found, key, _number(first))
    if found.cores and not found.sockets:
        found.sockets = 1  # what Proxmox VE uses if it is not set
    return found


def addresses_of(answer: Any) -> list[str]:
    """The IPv4 addresses in what the guest agent or the API says about the network interfaces
    of a guest, or the IPv6 addresses if it has none. Not those of the loopback or links."""
    cards = answer.get("result", []) if isinstance(answer, dict) else answer
    found: dict[int, list[str]] = {4: [], 6: []}
    for card in cards if isinstance(cards, list) else []:
        if not isinstance(card, dict) or str(card.get("name", "")).startswith(NOT_ITS_OWN):
            continue
        texts = [str(a.get("ip-address", "")) for a in card.get("ip-addresses") or []]
        texts += f"{card.get('inet') or ''} {card.get('inet6') or ''}".split()
        for text in texts:
            try:
                ip = ipaddress.ip_address(text.partition("/")[0])
            except ValueError:
                continue
            if not (ip.is_loopback or ip.is_link_local or ip.is_unspecified):
                found[ip.version].append(str(ip))
    return list(dict.fromkeys(found[4] or found[6]))


class NodeState(BaseModel):
    """One Proxmox VE host. In a cluster, the others are hosts of their own."""

    address: str  # where it was read
    read_at: datetime
    node: str
    uptime: int = 0
    memory: int = 0  # bytes that the host has; 0 = not known
    cpus: int = 0  # as Proxmox VE counts them, with the threads of each core; 0 = not known
    guests: list[Guest] = []
    storages: list[Storage] = []
    interfaces: list[Interface] = []
    setups: dict[int, Setup | None] = {}  # by the id of the guest; None = could not be read
    setups_at: datetime | None = None  # when all of those were read
    hides_bridges: bool = False  # the token may not see them
    hides_addresses: bool = False  # the token may not ask guest agents
    # How many backup jobs that are turned on include each guest, by its id. None: not known.
    backups: dict[int, int] | None = None


class HostSettings(BaseModel):
    """What administrators set for each host, in its Host details. Kept in the plugin's store."""

    native: bool = False  # consoles are in Proxmox VE, with the user's own account there
    realm: str = ""  # the one of Proxmox VE with OpenID Connect that they sign in with
    web: str = ""  # the address of its web interface for browsers. Empty: that of the API


def web_address(text: str) -> str:
    """The origin of a web address, as browsers write it: the identity provider compares it with
    the one that it knows. Raises ValueError with a message for the user."""
    try:
        parts = urlsplit(text.strip())
        port = parts.port
    except ValueError:
        parts, port = urlsplit(""), None
    name = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or not re.fullmatch(r"[a-z0-9._-]+|[0-9a-f:.]+", name)
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError("Enter an address such as https://pve.example.lan:8006.")
    where = f"[{name}]" if ":" in name else name
    return f"https://{where}" + (f":{port}" if port and port != 443 else "")


def console_address(web: str, node: str, g: Guest) -> str:
    """Of a guest's console in the web interface: noVNC, or xterm.js for a container."""
    kind = {"console": "kvm", "novnc": 1} if g.kind == "qemu" else {"console": "lxc", "xtermjs": 1}
    about = {**kind, "vmid": g.vmid, "vmname": g.name, "node": node, "resize": "scale"}
    return f"{web}/?{urlencode(about)}"


class _Socket(Console):
    """A console over a WebSocket of the API."""

    def __init__(self, socket: Any, name: str) -> None:
        self._socket, self.name = socket, name

    async def send(self, data: bytes) -> None:
        # Proxmox VE does not take messages in fragments, or larger ones.
        for start in range(0, len(data), MAX_SENT):
            await self._socket.send(data[start : start + MAX_SENT])


class Screen(_Socket):
    kind = "screen"

    def __init__(self, socket: Any, name: str, password: str) -> None:
        super().__init__(socket, name)
        self.password = password

    def output(self) -> AsyncIterator[bytes]:
        return self._socket.chunks()  # type: ignore[no-any-return]


class Terminal(_Socket):
    """That of a container, as termproxy of Proxmox VE has it: what is typed goes there as
    "0:<bytes>:<text>", and a size as "1:<columns>:<rows>:"."""

    kind = "terminal"

    def __init__(self, socket: Any, name: str, chunks: AsyncIterator[bytes], first: bytes) -> None:
        super().__init__(socket, name)
        self._chunks, self._first = chunks, first

    async def send(self, data: bytes) -> None:
        for start in range(0, len(data), MAX_SENT):
            part = data[start : start + MAX_SENT]
            await self._socket.send(b"0:%d:%s" % (len(part), part))

    async def resize(self, columns: int, rows: int) -> None:
        await self._socket.send(b"1:%d:%d:" % (columns, rows))

    async def output(self) -> AsyncIterator[bytes]:
        if self._first:
            yield self._first
        async for chunk in self._chunks:
            yield chunk


class Api:
    """The API of one host, over ``HttpsApi``."""

    def __init__(self, http: Any) -> None:
        self._http = http

    async def _call(self, method: str, path: str, **more: Any) -> Any:
        r = await self._http.request(method, f"/api2/json{path}", **more)
        if r.status == 401:
            raise TokenRefusedError("Proxmox VE refused the API token.")
        if r.status == 403:
            raise NotAllowedError(
                "The API token lacks a privilege for this. Create a new API token with the key "
                "in the panel Proxmox hosts: Majakka then gives it all that it needs."
            )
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

    async def openid_realms(self) -> list[str]:
        """The realms with which users sign in over OpenID Connect."""
        found = await self.get("/access/domains")
        return [str(r["realm"]) for r in found if r.get("type") == "openid"]

    async def sign_in_address(self, realm: str, web: str) -> str:
        """Where a user signs in with OpenID Connect. The identity provider sends them back to
        ``web``, and the page there completes it. Only this host can: it keeps what it began."""
        data = {"realm": realm, "redirect-url": web}
        return str(await self._call("POST", "/access/openid/auth-url", data=data))

    async def _node(self) -> str:
        """The name of the host itself, which can be in a cluster with others."""
        for entry in await self.get("/cluster/status"):
            if entry.get("type") == "node" and entry.get("local"):
                return str(entry["name"])
        raise ApiError("Proxmox VE does not say which node this is.")

    async def _setups(self, node: str, guests: list[Guest]) -> tuple[dict[int, Setup | None], bool]:
        """And whether the token may not ask guest agents for addresses."""
        limit = asyncio.Semaphore(READ_AT_ONCE)
        refused = False

        async def one(g: Guest) -> Setup | None:
            nonlocal refused
            async with limit:
                try:
                    setup = setup_of(await self.get(f"/nodes/{node}/{g.kind}/{g.vmid}/config"))
                except TokenRefusedError:
                    raise
                except ApiError:  # such as one that was deleted just now
                    return None
                try:
                    setup.addresses = await self._addresses(node, g, setup)
                except NotAllowedError:
                    refused = True
                return setup

        found = await asyncio.gather(*map(one, guests))
        return {g.vmid: setup for g, setup in zip(guests, found, strict=True)}, refused

    async def _addresses(self, node: str, g: Guest, setup: Setup) -> list[str]:
        """Those of a guest that runs: a virtual machine says them with its guest agent."""
        if not g.running or g.template or (g.kind == "qemu" and not setup.agent):
            return []
        ask = "agent/network-get-interfaces" if g.kind == "qemu" else "interfaces"
        try:
            async with asyncio.timeout(AGENT_TIMEOUT):
                return addresses_of(await self.get(f"/nodes/{node}/{g.kind}/{g.vmid}/{ask}"))
        except (TokenRefusedError, NotAllowedError):
            raise
        except (ApiError, OSError, TimeoutError):  # such as an agent that does not run
            return []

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

    async def _backups(self) -> dict[int, int] | None:
        """How many backup jobs of the datacenter that are turned on include each guest. Proxmox VE
        itself says which: a job can be for some guests, a pool, or all but a few. None if one of
        them cannot be read: too few would look like a guest without backups."""
        found: dict[int, int] = {}
        try:
            for job in await self.get("/cluster/backup"):
                if str(job.get("enabled", 1)) in ("0", "False"):
                    continue
                path = f"/cluster/backup/{quote(str(job['id']), safe='')}/included_volumes"
                for guest in (await self.get(path)).get("children") or []:
                    # Its disks. One of which none is in the backup has only its settings there.
                    disks = guest.get("children") or []
                    if not disks or any(str(d.get("included")) in ("1", "True") for d in disks):
                        found[int(guest["id"])] = found.get(int(guest["id"]), 0) + 1
        except TokenRefusedError:
            raise
        except (ApiError, AttributeError, KeyError, TypeError, ValueError):
            return None
        return found

    async def read(self, address: str, now: datetime, before: NodeState | None = None) -> NodeState:
        """``before``: what was read earlier. The setups in it are used for a while."""
        state = await self._read(address, now)
        known: dict[int, Setup | None] = {}
        state.setups_at = now
        if before and before.setups_at and now - before.setups_at < SETUPS_FRESH:
            known = {i: s for i, s in before.setups.items() if i in {g.vmid for g in state.guests}}
            state.setups_at, state.hides_bridges = before.setups_at, before.hides_bridges
            state.hides_addresses, state.backups = before.hides_addresses, before.backups
        else:
            state.hides_bridges = await self._hides_bridges()
            state.backups = await self._backups()
        new = [g for g in state.guests if g.vmid not in known]
        setups, refused = await self._setups(state.node, new)
        state.setups = known | setups
        state.hides_addresses |= refused
        return state

    async def images(self, state: NodeState) -> list[Image]:
        """The ISO images on the storages of the host that hold them."""
        where = [
            s.storage
            for s in state.storages
            if s.active
            and s.enabled
            and "iso" in s.content.split(",")
            and STORAGE.fullmatch(s.storage)
        ]
        found = await asyncio.gather(
            *(self.get(f"/nodes/{state.node}/storage/{s}/content?content=iso") for s in where)
        )
        images = [
            Image(volid=str(i["volid"]), size=int(i.get("size") or 0))
            for entries in found
            for i in entries
            if isinstance(i, dict) and IMAGE.fullmatch(str(i.get("volid", "")))
        ]
        return sorted(images, key=lambda i: (i.name.lower(), i.storage))

    async def set_cd_drive(self, node: str, vmid: int, drive: str, disc: str) -> None:
        """Put an ISO image in a CD drive of a virtual machine, or "none" to empty it."""
        if not re.fullmatch(r"(ide|sata|scsi)\d+", drive) or not (
            disc == "none" or IMAGE.fullmatch(disc)
        ):
            raise ApiError("That is not a CD drive or an ISO image.")
        path = f"/nodes/{node}/qemu/{vmid}/config"
        await self._call("PUT", path, data={drive: f"{disc},media=cdrom"})

    @asynccontextmanager
    async def _console(self, path: str, begun: Any) -> AsyncIterator[Any]:
        """The WebSocket to what was begun. Its ticket is only for that."""
        about = urlencode({"port": begun["port"], "vncticket": begun["ticket"]})
        where = f"/api2/json{path}/vncwebsocket?{about}"
        async with self._http.open_socket(where, compress=False) as socket:
            yield socket

    @asynccontextmanager
    async def screen(self, node: str, g: Guest, name: str) -> AsyncIterator[Screen]:
        """Over VNC. For a container, that is its terminal as a picture."""
        path = f"/nodes/{node}/{g.kind}/{g.vmid}"
        clipboard = g.kind == "qemu" and await self._shares_clipboard(path)
        begun = await self._call("POST", f"{path}/vncproxy", data={"websocket": "1"})
        async with self._console(path, begun) as socket:
            # Older versions use the ticket itself as the password.
            screen = Screen(socket, name, str(begun.get("password") or begun["ticket"]))
            screen.clipboard = clipboard
            yield screen

    @asynccontextmanager
    async def terminal(self, node: str, g: Guest, name: str) -> AsyncIterator[Terminal]:
        """Only for containers. Older versions of Proxmox VE refuse it to API tokens."""
        path = f"/nodes/{node}/{g.kind}/{g.vmid}"
        begun = await self._call("POST", f"{path}/termproxy", data={})
        async with self._console(path, begun) as socket:
            await socket.send(f"{begun['user']}:{begun['ticket']}\n".encode())
            chunks, first = socket.chunks(), b""
            async with asyncio.timeout(CONSOLE_TIMEOUT):
                while len(first) < 2:
                    chunk = await anext(chunks, None)
                    if chunk is None:
                        raise ApiError("Proxmox VE closed the terminal.")
                    first += chunk
            if not first.startswith(b"OK"):
                raise ApiError("Proxmox VE refused the terminal.")
            yield Terminal(socket, name, chunks, first[2:])

    async def set_boot(self, node: str, g: Guest, before: Boot, after: Boot) -> None:
        """Only sends what is different: changing the startup of a virtual machine takes a
        privilege that turning it on or off does not."""
        data = {}
        if after.on != before.on:
            data["onboot"] = "1" if after.on else "0"
        if after.startup != before.startup:
            data |= {"startup": after.startup} if after.startup else {"delete": "startup"}
        if data:
            await self._call("PUT", f"/nodes/{node}/{g.kind}/{g.vmid}/config", data=data)

    async def set_clipboard(self, node: str, g: Guest, on: bool) -> bool:
        """Whether its screen shares the clipboard. What else is set for its display stays. Returns
        whether that was different."""
        path = f"/nodes/{node}/{g.kind}/{g.vmid}/config"
        config = await self.get(path)
        before = str(config.get("vga") or "")
        kept = [p for p in before.split(",") if p and not p.startswith("clipboard=")]
        after = ",".join([*kept, *(["clipboard=vnc"] if on else [])])
        if setup_of(config).clipboard is on:
            return False
        data = {"vga": after} if after else {"delete": "vga"}
        if digest := config.get("digest"):  # refused if someone else changed it meanwhile
            data["digest"] = str(digest)
        await self._call("PUT", path, data=data)
        return True

    async def _shares_clipboard(self, path: str) -> bool:
        """Whether a virtual machine does now: the setting only counts after a restart."""
        try:
            now = await self.get(f"{path}/status/current")
            return bool(now.get("clipboard") == "vnc")
        except (ApiError, AttributeError):  # the console works without
            return False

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
                memory=(status.get("memory") or {}).get("total") or 0,
                cpus=(status.get("cpuinfo") or {}).get("cpus") or 0,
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
        await self._wait(node, await self._call("POST", path, data={}))

    async def can_snapshot(self, node: str, guest: Guest) -> bool:
        """Not with every type of storage."""
        path = f"/nodes/{node}/{guest.kind}/{guest.vmid}/feature?feature=snapshot"
        found = await self.get(path)
        return isinstance(found, dict) and str(found.get("hasFeature") or "0") != "0"

    async def snapshot(self, node: str, guest: Guest, name: str, description: str) -> None:
        """Of its disks, without its memory. Waits until it is there."""
        path = f"/nodes/{node}/{guest.kind}/{guest.vmid}/snapshot"
        data = {"snapname": name, "description": description}
        await self._wait(node, await self._call("POST", path, data=data))

    async def delete_old_snapshots(self, node: str, guest: Guest, keep: int) -> int:
        """Of those that Majakka made before updates, keep the newest. Returns how many went."""
        path = f"/nodes/{node}/{guest.kind}/{guest.vmid}/snapshot"
        names = [str(s.get("name", "")) for s in await self.get(path)]
        old = sorted((n for n in names if AUTOMATIC.fullmatch(n)), reverse=True)[keep:]
        for name in old:
            await self._wait(node, await self._call("DELETE", f"{path}/{name}"))
        return len(old)

    async def _wait(self, node: str, started: Any) -> None:
        """Until a task is done. Raises ApiError if it failed."""
        task = str(started)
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
# The privilege for guest agents has another name in older versions.
pveum role modify "$role" --privs "$privileges $agent" >/dev/null 2>&1 ||
  pveum role modify "$role" --privs "$privileges $agent_before" >/dev/null 2>&1 ||
  pveum role add "$role" --privs "$privileges $agent" >/dev/null 2>&1 ||
  pveum role add "$role" --privs "$privileges $agent_before" >&2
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
    values = {
        "user": USER,
        "role": ROLE,
        "privileges": PRIVILEGES,
        "agent": AGENT_PRIVILEGES[0],
        "agent_before": AGENT_PRIVILEGES[1],
        "token": token_name(host_id),
    }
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
