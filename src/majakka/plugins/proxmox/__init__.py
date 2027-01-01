"""Proxmox VE: virtual machines, containers, storage and networking, over its API.

The API token is created over SSH, with the account that Majakka has on the host, and kept
in the host vault. From then on SSH is only used to learn the certificate of the API again if
it was renewed. See api.py for both, and for what is read.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import urlencode

from majakka.core.models import Host
from majakka.core.plugins import (
    LINUX,
    ActionResult,
    ActionSpec,
    Capability,
    CertificateError,
    Console,
    DataPoint,
    DrawerContent,
    DrawerSpec,
    FieldType,
    InputField,
    LinkedInterface,
    LinkedItem,
    NativeConsole,
    OSTypeSpec,
    PanelContent,
    PanelSpec,
    Plugin,
    PluginContext,
    PluginManifest,
    PluginTier,
    RefreshSpec,
    Suggest,
    Suggestion,
    host_href,
)

from . import pages
from .api import (
    PORT,
    ROLE,
    USER,
    Api,
    ApiError,
    Boot,
    Guest,
    HostSettings,
    Image,
    Interface,
    NodeState,
    NotAllowedError,
    Setup,
    TokenRefusedError,
    check_token,
    console_address,
    create_token,
    read_certificate,
    setup_of,
    snapshot_name,
    web_address,
)

# The symbol of Proxmox, from Simple Icons (CC0). Its black part has the colour of the text.
LOGO = (
    '<path fill="currentColor" d="M4.928 1.825c-1.09.553-1.09.64-.07 1.78 5.655 6.295 '
    "7.004 7.782 7.107 7.782.139.017 7.971-8.542 "
    "8.058-8.801.034-.07-.208-.312-.519-.536-.415-.312"
    "-.864-.433-1.712-.467-1.59-.104-2.144.242-4.115 "
    "2.455-.899 1.003-1.66 1.833-1.66 1.833-.017 0-.76-.813-1.642-1.798S8.473 2.1 8.127 "
    "1.91c-.796-.45-2.421-.484-3.2-.086zM7.954 16.973c-2.144 2.369-3.908 4.374-3.943 "
    "4.46-.034.07.208.312.52.537.414.311.864.432 1.711.467 1.574.103 2.161-.26 "
    "4.15-2.508.864-.968 1.608-1.78 1.625-1.78s.761.812 1.643 1.798c2.023 2.248 2.559 "
    "2.576 4.132 2.49.848-.035 1.297-.156 "
    "1.712-.467.311-.225.553-.467.519-.536-.087-.26-7.92-8.819-8.058-8.801-.069 0-1.867 "
    '1.954-4.011 4.34z"/><path fill="#E57000" d="M1.297 4.367C.45 4.695 0 5.007 0 '
    "5.248c0 .121 1.331 1.678 2.94 3.459 1.625 1.78 2.939 3.268 2.939 3.302 0 .035-1.331 "
    "1.522-2.94 3.303C1.314 17.11.017 18.683.035 18.822c.086.467 1.504 1.055 2.541 1.055 "
    "1.678-.018 2.058-.312 5.603-4.202 1.78-1.954 3.233-3.614 3.233-3.666 "
    "0-.069-1.435-1.694-3.199-3.63-2.3-2.508"
    "-3.423-3.632-3.96-3.874-.812-.398-2.126-.467-2.956-.138z"
    "M19.764 4.487c-.502.26-1.764 1.505-3.943 3.891-1.763 1.937-3.199 3.562-3.199 3.631 "
    "0 .07 1.453 1.712 3.234 3.666 3.544 3.89 3.925 4.184 5.602 4.202 1.038 0 2.455-.588 "
    "2.542-1.055.017-.156-1.28-1.712-2.905-3.493-1.608-1.78-2.94-3.285-2.94-3.32 0-.034 "
    "1.332-1.539 2.94-3.32C22.72 6.91 24.017 5.352 24 "
    '5.214c-.087-.45-1.366-.968-2.473-1.038-.795-.034-1.21.035-1.763.312z"/>'
)
OS_TYPE = "proxmox"
FRESH = 10  # seconds that what was read is recent enough for the page
JUST = 5  # seconds in which a job that a button started should have begun
ASK_TIMEOUT = 25  # someone waits for a list to choose from, and core stops that after 30 s
READ_TIMEOUT = 60
AT_ONCE = 4  # guests of a host that start or stop at the same time
# Proxmox VE ends a session after two hours, unless its web interface stays open.
SIGN_IN_LASTS = 110 * 60  # seconds
IMAGES_FRESH = 30  # seconds that the ISO images that were read are recent enough
# Its /etc/os-release is that of Debian.
READ_OS = """v=$(dpkg-query -W -f='${Version}' pve-manager) &&
printf 'NAME="Proxmox VE"\\nVERSION_ID="%s"\\n' "$v\""""
# By the type in the API, for people. Those of Open vSwitch are the same, with OVS before them.
INTERFACES = {"bridge": "network bridge", "bond": "network bond", "vlan": "VLAN"}
MAX_GUESTS = 500  # in one action
BOOT_NUMBERS = {
    "order": "Order",
    "up": "Startup delay in seconds",
    "down": "Shutdown timeout in seconds",
}
# The panels in the Host details, which are about that host.
DETAILS = ("boot", "storage", "networks")
# Action -> what it is in the API, what to say meanwhile, and whether the guest runs afterwards
# (None: it has to run before).
POWER: dict[str, tuple[str, str, bool | None]] = {
    "start": ("start", "starting", True),
    "stop": ("shutdown", "shutting down", False),
    "restart": ("reboot", "restarting", None),
}


def _power(short_name: str, name: str, description: str, *inputs: InputField) -> ActionSpec:
    which = InputField(
        name="guests",
        label="IDs of virtual machines and containers",
        placeholder="100, 101",
        required=True,
        help="Separated by commas.",
        max_length=8000,
        suggest=Suggest.PLUGIN,
        several=True,
    )
    return ActionSpec(
        short_name=short_name,
        name=name,
        description=description,
        uses_hosts=True,
        workflow=True,
        inputs=[which, *inputs],
        timeout_seconds=1800,
    )


def _limit(name: str, label: str) -> InputField:
    return InputField(
        name=name,
        group="RAM and CPU cores configured for guests",
        label=label,
        type=FieldType.NUMBER,
        default=pages.LIMITS[name],
        min=1,
        max=10_000,
    )


def _panel(id: str, title: str, description: str, **more: Any) -> PanelSpec:
    return PanelSpec(id=id, title=title, description=description, refresh_seconds=15, **more)


class ProxmoxPlugin(Plugin):
    manifest = PluginManifest(
        id="proxmox",
        short_name="pve",
        long_name="Proxmox VE",
        icon='<path d="M4 6l5.5 6L4 18M20 6l-5.5 6L20 18M8.5 5L12 8.8 15.5 5M8.5 19l3.5-3.8 '
        '3.5 3.8"/>',
        version="0.1.27",
        author="Majakka contributors",
        capabilities=[Capability.VIRTUALIZATION, Capability.CONTAINERS, Capability.BACKUP],
        homepage="https://www.proxmox.com/en/products/proxmox-virtual-environment/overview",
        source_url="https://github.com/jburanen/majakka/tree/main/src/majakka/plugins/proxmox",
        description="See the virtual machines, containers, storage and networks of Proxmox VE, "
        "start, stop, restart and snapshot guests, open their consoles, and change their ISO "
        "images and whether they start at boot.",
        tier=PluginTier.CORE,
        api_version="9.16",
        uses_hosts=True,
        enriches=[DataPoint.BACKUPS],  # of its guests, for the hosts that they are
        refresh=RefreshSpec(action="list"),
        group_help={
            "RAM and CPU cores configured for guests": "For the colours in Proxmox hosts. "
            "The percentages are of what the host has, and count guests that are stopped too.",
            "Snapshots": "For virtual machines and containers that are hosts in Majakka too. "
            "Tokens that Majakka created before version 0.1.17 of this plugin may not make "
            "snapshots: create a new one with the key in the row of the Proxmox host.",
        },
        settings=[
            InputField(
                name="snapshot_before_updates",
                group="Snapshots",
                label="Take a snapshot before installing updates",
                type=FieldType.BOOL,
                default=False,
                help="You can choose otherwise for each job and each step of a workflow. If it "
                "fails, the updates are not installed. Guests on storage without "
                "snapshots are updated without one, and the job says so.",
            ),
            InputField(
                name="snapshots_kept",
                group="Snapshots",
                label="Snapshots to keep of each guest",
                type=FieldType.NUMBER,
                default=3,
                min=1,
                max=20,
                help="After a new one, Majakka deletes its older ones from before updates. It "
                "never deletes others.",
            ),
            _limit("ram_yellow", "RAM: yellow from this percentage"),
            _limit("ram_red", "RAM: red from this percentage"),
            _limit("cpu_yellow", "CPU cores: yellow from this percentage"),
            _limit("cpu_red", "CPU cores: red from this percentage"),
        ],
        sidebar=True,
        os_types=[
            OSTypeSpec(
                id=OS_TYPE,
                label="Proxmox",
                description="Majakka uses the Proxmox VE API. SSH is to set that up, and for apt.",
                transport="ssh",
                service_account="linux",
                read_os=READ_OS,
                logo=LOGO,
                fields=[
                    *LINUX.fields,
                    InputField(
                        name="api_port",
                        label="API port",
                        type=FieldType.NUMBER,
                        default=PORT,
                        min=1,
                        max=65535,
                    ),
                    InputField(
                        name="api_token",
                        label="API token",
                        type=FieldType.SECRET,
                        placeholder="user@realm!name=secret",
                        help="Leave empty: Majakka creates one with its account, which needs sudo.",
                    ),
                ],
            )
        ],
        actions=[
            ActionSpec(
                short_name="list",
                name="Read the state of Proxmox VE",
                description="Read the guests, storage and networks. The first time, this also "
                "creates an API token.",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                timeout_seconds=300,
            ),
            ActionSpec(
                short_name="connect",
                name="Create a Proxmox VE API token",
                description="Create a new API token over SSH, in place of the one that Majakka "
                "created before.",
                uses_hosts=True,
                timeout_seconds=300,
            ),
            _power(
                "start",
                "Start virtual machines and containers",
                "Start guests, and wait until that is done.",
            ),
            _power(
                "stop",
                "Stop virtual machines and containers",
                "Shut guests down, or stop them at once.",
                InputField(
                    name="force",
                    label="Stop at once, as if you pull the plug",
                    type=FieldType.BOOL,
                    default=False,
                ),
            ),
            _power(
                "restart",
                "Restart virtual machines and containers",
                "Shut guests down and start them again.",
            ),
            _power(
                "snapshot",
                "Take snapshots of virtual machines and containers",
                "Take a snapshot of the disks of guests, without their memory. Majakka does not "
                "delete these.",
            ),
            ActionSpec(
                short_name="backup",
                name="Take a snapshot before updates",
                description="Majakka does this itself before it installs updates, if the settings "
                "of the plugin say so.",
                uses_hosts=True,
            ),
            ActionSpec(
                short_name="console",
                name="Open the console of a guest",
                description="See the screen of a virtual machine or the terminal of a container, "
                "and use it.",
                uses_hosts=True,
            ),
            ActionSpec(
                short_name="add_host",
                name="Add a guest as a host",
                description="Go to the form to add a host, filled in for a guest.",
            ),
            ActionSpec(
                short_name="iso",
                name="Change the ISO image of a virtual machine",
                description="Put an ISO image in the CD drive of a virtual machine, or eject it.",
                uses_hosts=True,
                workflow=True,
                inputs=[
                    InputField(
                        name="guest",
                        label="ID of the virtual machine",
                        placeholder="100",
                        required=True,
                        max_length=20,
                        suggest=Suggest.PLUGIN,
                    ),
                    InputField(
                        name="image",
                        label="ISO image",
                        placeholder="local:iso/debian-13.iso",
                        help="As Proxmox VE names it. Leave empty to eject the one in it.",
                        max_length=500,
                    ),
                ],
                timeout_seconds=300,
            ),
            ActionSpec(
                short_name="boot",
                name="Change the start at boot of a guest",
                description="Choose whether a virtual machine or container starts with its host, "
                "and when.",
                uses_hosts=True,
                inputs=[
                    InputField(
                        name="guest",
                        label="ID of the virtual machine or container",
                        required=True,
                        max_length=20,
                    ),
                    InputField(
                        name="on", label="Start at boot", type=FieldType.BOOL, default=False
                    ),
                    *(
                        InputField(
                            name=name,
                            label=label,
                            type=FieldType.NUMBER,
                            min=0,
                            max=pages.MAX_BOOT,
                        )
                        for name, label in BOOT_NUMBERS.items()
                    ),
                ],
                timeout_seconds=300,
            ),
            ActionSpec(
                short_name="clipboard",
                name="Change the shared clipboard of a virtual machine",
                description="Choose whether the console of a virtual machine shares its clipboard.",
                uses_hosts=True,
                inputs=[
                    InputField(
                        name="guest",
                        label="ID of the virtual machine",
                        required=True,
                        max_length=20,
                    ),
                    InputField(
                        name="on", label="Share the clipboard", type=FieldType.BOOL, default=False
                    ),
                ],
                timeout_seconds=300,
            ),
            ActionSpec(
                short_name="host_settings",
                name="Change the Proxmox VE settings of a host",
                description="Choose where the consoles of its guests open.",
            ),
            ActionSpec(
                short_name="images",
                name="Choose an ISO image",
                description="Choose one of the ISO images that a virtual machine can use.",
                uses_hosts=True,
            ),
        ],
        console_action="console",
        drawers=[
            DrawerSpec(id="boot", title="Guest", actions=["boot"]),
            # For administrators: it decides with whose rights everyone uses the consoles.
            DrawerSpec(
                id="host",
                title="Proxmox VE settings",
                actions=["host_settings"],
                host_settings=True,
                admin_only=True,
            ),
        ],
        panels=[
            _panel(
                "vms",
                "Virtual machines",
                "How many virtual machines are running and stopped on the chosen host. A click on "
                "a part filters the guests on the same page.",
                shares=["vms", "host"],
                width=3,
                height=2,
                kind="ring",
            ),
            _panel(
                "containers",
                "Containers",
                "How many LXC containers are running and stopped on the chosen host. A click on "
                "a part filters the guests on the same page.",
                shares=["containers", "host"],
                width=3,
                height=2,
                kind="ring",
            ),
            _panel(
                "nodes",
                "Proxmox hosts",
                "The version, uptime and number of guests of each Proxmox VE host, and how much of "
                "its RAM and CPU cores is configured for them. A click on a host chooses the "
                "one that the other panels on the same page are about.",
                shares=["host"],
                min_width=400,
                width=6,
                height=2,
                actions=["list", "connect"],
                kind="table",
            ),
            _panel(
                "guests",
                "Virtual machines and containers",
                "The guests of the chosen host, to start, stop and restart. The rings on the same "
                "page filter it.",
                shares=[*pages.RINGS, "host"],
                min_width=480,
                width=12,
                height=6,
                actions=[*POWER, "iso", "images", "add_host"],
                kind="table",
            ),
            _panel(
                "boot",
                "Boot sequence",
                "The guests that start with the host, in the order in which they do.",
                per_host=True,
                in_details=True,
                details_group="open",
                kind="diagram",
            ),
            _panel(
                "storage",
                "Storage",
                "The storage of the host, and how full it is.",
                per_host=True,
                in_details=True,
                details_group="open",
                kind="table",
            ),
            _panel(
                "networks",
                "Networking",
                "The bridges, bonds and other network interfaces of the host, and the guests on "
                "them.",
                per_host=True,
                in_details=True,
                details_group="open",
                kind="table",
            ),
        ],
    )

    def __init__(self, ctx: PluginContext) -> None:
        super().__init__(ctx)
        self._states: dict[str, NodeState] = {}  # by host id; a copy of the cache
        self._problems: dict[str, str] = {}  # host id -> why the last reading failed
        self._tried: dict[str, float] = {}  # host id -> when it was last read, or tried
        self._doing: dict[tuple[str, int], str] = {}  # (host id, guest id) -> what is going on
        self._running = 0  # actions that run now
        self._pressed = -float(JUST)  # when a button was last used
        self._connecting: dict[str, asyncio.Lock] = {}  # by host id
        self._reading: dict[str, asyncio.Task[None]] = {}  # by host id: for the page
        self._read_images: dict[str, tuple[float, list[Image]]] = {}  # by host id, with when read

    async def setup(self) -> None:
        for key in await self.ctx.cache.keys():
            kind, _, host_id = key.partition(":")
            entry = await self.ctx.cache.get(key) if kind == "state" else None
            if entry is None:
                continue
            try:
                self._states[host_id] = NodeState.model_validate(entry.value)
            except ValueError:  # from another version of this plugin
                await self.ctx.cache.delete(key)

    async def teardown(self) -> None:
        tasks = list(self._reading.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ hosts
    def _hosts(self) -> list[Host]:
        # Another type of host has no API token, also if the plugin was chosen on it.
        found = [h for h in self.ctx.hosts() if h.os_type == OS_TYPE]
        return sorted(found, key=lambda h: h.name.lower())

    def _saved(self, host: Host) -> Host:
        """The host as it is now: it may have got a token meanwhile."""
        return next((h for h in self.ctx.hosts() if h.id == host.id), host)

    def _state(self, host: Host) -> NodeState | None:
        state = self._states.get(host.id)
        return state if state and state.address == host.connection.address else None

    async def suggestions(self, action: str, field: str, hosts: Sequence[Host]) -> list[Suggestion]:
        """The guests on the hosts, as they were last read."""
        if field not in ("guests", "guest"):
            return []
        states = [s for h in hosts if (s := self._state(h))]
        return [
            Suggestion(value=str(g.vmid), label=g.name[:200])
            for state in states
            for g in sorted(state.guests, key=lambda g: g.vmid)
            if not g.template and (field == "guests" or g.kind == "qemu")
        ]

    async def linked_items(self, host: Host) -> list[LinkedItem]:
        """The guests on the host, as they were last read. They can be hosts in Majakka too."""
        state = self._state(host)
        if state is None:
            return []
        guests = sorted(state.guests, key=lambda g: g.vmid)
        return [_item(state, g) for g in guests if not g.template]

    async def interfaces(self, host: Host) -> list[LinkedInterface]:
        """Those that are active, or used by a guest or another one."""
        state = self._state(host)
        if state is None:
            return []
        below = {i.iface: _below(i) for i in state.interfaces}
        used = {x for found in below.values() for x in found}
        used |= {n for g in state.guests if not g.template for n in _networks(state, g)}
        return [
            LinkedInterface(
                id=i.iface,
                kind=INTERFACES.get(i.type.lower().removeprefix("ovs"), "network interface"),
                name=i.iface,
                active=i.active,
                on=below[i.iface],
                href=host_href("proxmox", host.id),
            )
            for i in state.interfaces
            if i.active or i.iface in used
        ]

    # ------------------------------------------------------------------ snapshots
    def backs_up_before_updates(self) -> bool:
        return self.ctx.settings().get("snapshot_before_updates") is True

    async def back_up(self, host: Host, item: str) -> ActionResult:
        """Core calls this before it installs updates on a host that is one of the guests."""
        try:
            async with self._api(host) as api:
                state = await self._read(api, host)
                g = next((g for g in state.guests if str(g.vmid) == item), None)
                if g is None:
                    raise ApiError(f"There is no guest {item} on {host.name} any more.")
                ok, message = await _snapshot(api, state.node, g, automatic=True)
                if not ok:
                    return ActionResult(ok=False, message=message)
                keep = int(self.ctx.settings().get("snapshots_kept") or 3)
                try:
                    await api.delete_old_snapshots(state.node, g, keep)
                except (ApiError, OSError) as exc:  # the new one is there: that is what counts
                    message += f" Older ones could not be deleted: {exc}"
                return ActionResult(message=message)
        except Exception as exc:  # noqa: BLE001 - core shows it with the job
            return ActionResult(ok=False, message=_text(exc))

    async def reboot_item(self, host: Host, item: str) -> ActionResult:
        """Core calls this from its drawer to reboot a host that is one of the guests."""
        return await self.run_action("restart", host, {"guests": item})

    async def _snapshots(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        try:
            wanted = guest_ids(inputs["guests"])
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        async with self._api(host) as api:
            state = await self._read(api, host)
            guests = {g.vmid: g for g in state.guests if not g.template}
            if unknown := [str(i) for i in wanted if i not in guests]:
                return _no_such(host, unknown)
            limit = asyncio.Semaphore(AT_ONCE)

            async def one(g: Guest) -> tuple[bool, str]:
                async with limit:
                    try:
                        return await _snapshot(api, state.node, g, automatic=False)
                    except (ApiError, OSError) as exc:
                        return False, f"{g.name or 'Guest'} ({g.vmid}): {exc}"

            results = await asyncio.gather(*(one(guests[i]) for i in wanted))
        done = sum(ok for ok, _ in results)
        message = results[0][1] if len(results) == 1 else f"{done} of {len(results)} done."
        output = "\n".join(text for _, text in results)
        return ActionResult(ok=done == len(results), message=message, output=output)

    # ------------------------------------------------------------------ connecting
    async def _create_token(self, host: Host) -> Host:
        async with await self.ctx.transports.open(host) as t:
            token = await create_token(t, host.id)
        try:
            return await self.ctx.save_secret(host, "api_token", token)
        except ValueError as exc:
            raise ApiError(f"The new API token was not saved: {exc}") from exc

    async def _with_token(self, host: Host) -> Host:
        """The host, with a new token if it had none yet."""
        async with self._connecting.setdefault(host.id, asyncio.Lock()):
            host = self._saved(host)
            if "api_token" in host.secret_refs:
                return host
            try:
                host = await self._create_token(host)
            except Exception as exc:
                await self.ctx.record("connect", host, success=False, reason=_text(exc)[:300])
                raise
            await self.ctx.record("connect", host, user=USER, role=ROLE)
            return host

    def _open(self, host: Host, certificate: str) -> Any:
        token = check_token(self.ctx.secrets.get(host.secret_refs["api_token"]).reveal())
        return self.ctx.transports.open_api(
            host,
            port=host.settings.get("api_port", PORT),
            headers={"Authorization": f"PVEAPIToken={token}"},
            certificate=certificate,
        )

    async def _known_certificate(self, host: Host) -> str | None:
        entry = await self.ctx.cache.get(f"certificate:{host.id}")
        return entry.value["pem"] if entry and entry.value["at"] == _place(host) else None

    async def _read_certificate(self, host: Host) -> str:
        port = host.settings.get("api_port", PORT)
        async with await self.ctx.transports.open(host) as t:
            pem = await read_certificate(t, host.connection.address, port)
        await self.ctx.cache.set(f"certificate:{host.id}", {"at": _place(host), "pem": pem})
        return pem

    @asynccontextmanager
    async def _api(self, host: Host) -> AsyncIterator[Api]:
        """The API, set up first if needed. Only for jobs: that uses SSH and makes changes."""
        host = await self._with_token(host)
        certificate = await self._known_certificate(host)
        if certificate is not None:
            try:
                # Before anything else, so that nothing is ever done twice.
                async with self._open(host, certificate) as http:
                    await Api(http).get("/version")
            except CertificateError:  # Proxmox VE renews its certificate by itself
                certificate = None
        async with self._open(host, certificate or await self._read_certificate(host)) as http:
            yield Api(http)

    # ------------------------------------------------------------------ reading
    async def _read(
        self, api: Api, host: Host, *, keep: bool = True, all_of_it: bool = False
    ) -> NodeState:
        before = None if all_of_it else self._state(host)
        async with asyncio.timeout(READ_TIMEOUT):
            state = await api.read(host.connection.address, datetime.now(UTC), before)
        self._states[host.id] = state
        self._problems.pop(host.id, None)
        self._tried[host.id] = time.monotonic()
        if keep:
            try:
                await self.ctx.cache.set(f"state:{host.id}", state.model_dump(mode="json"))
            except ValueError as exc:  # too large: it stays in memory
                self.ctx.logger.warning("proxmox.not_cached", host=host.id, error=str(exc))
        return state

    def _failed(self, host: Host, exc: Exception) -> str:
        self._tried[host.id] = time.monotonic()
        self._problems[host.id] = _text(exc)
        return self._problems[host.id]

    def _freshen(self, hosts: list[Host]) -> bool:
        """Someone looks at the page: read the hosts again in the background, over the API only.
        Returns whether one of them is being read for the first time."""
        for h in hosts:
            recent = time.monotonic() - self._tried.get(h.id, -FRESH) < FRESH
            if not recent and h.id not in self._reading and "api_token" in h.secret_refs:
                task = asyncio.create_task(self._read_quietly(h))
                self._reading[h.id] = task
                task.add_done_callback(partial(self._done_reading, h.id))
        return any(h.id in self._reading and self._state(h) is None for h in hosts)

    def _done_reading(self, host_id: str, _: asyncio.Task[None]) -> None:
        self._reading.pop(host_id, None)

    async def _read_quietly(self, host: Host) -> None:
        try:
            certificate = await self._known_certificate(host)
            if certificate is None:
                return  # the next job finds it out
            async with self._open(host, certificate) as http:
                await self._read(Api(http), host, keep=False)
        except Exception as exc:  # noqa: BLE001 - shown on the page
            self._failed(host, exc)

    # ------------------------------------------------------------------ actions
    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        assert host is not None  # all actions use hosts
        if host.os_type != OS_TYPE:
            return ActionResult(ok=False, message="This host does not have the OS type Proxmox.")
        self._running += 1
        try:
            if action in POWER:
                return await self._change(action, host, inputs)
            if action == "snapshot":
                return await self._snapshots(host, inputs)
            if action == "iso":
                return await self._iso(host, inputs)
            if action == "boot":
                return await self._boot(host, inputs)
            if action == "clipboard":
                return await self._clipboard(host, inputs)
            return await self._list(host, renew=action == "connect")
        except Exception as exc:  # noqa: BLE001 - also shown on the page
            return ActionResult(ok=False, message=self._failed(host, exc))
        finally:
            self._running -= 1

    async def _list(self, host: Host, *, renew: bool) -> ActionResult:
        if renew:
            async with self._connecting.setdefault(host.id, asyncio.Lock()):
                host = await self._create_token(self._saved(host))
        async with self._api(host) as api:
            s = await self._read(api, host, all_of_it=True)
        running = sum(g.running for g in s.guests)
        found = f"{len(s.guests)} guest(s), {running} running, {len(s.storages)} storage(s)."
        return ActionResult(message=f"Created an API token for {USER}. {found}" if renew else found)

    async def _change(self, action: str, host: Host, inputs: dict[str, Any]) -> ActionResult:
        try:
            wanted = guest_ids(inputs["guests"])
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        verb, doing, _ = POWER[action]
        if inputs.get("force"):
            verb, doing = "stop", "stopping"
        async with self._api(host) as api:
            state = await self._read(api, host)
            guests = {g.vmid: g for g in state.guests if not g.template}
            if unknown := [str(i) for i in wanted if i not in guests]:
                return _no_such(host, unknown)
            limit = asyncio.Semaphore(AT_ONCE)
            other = {i: now for i in wanted if (now := self._doing.get((host.id, i)))}
            mine = {(host.id, i): doing for i in wanted if i not in other}

            async def change(g: Guest) -> tuple[bool, str]:
                if g.vmid in other:
                    return False, f"it is {other[g.vmid]} already"
                async with limit:
                    return await _change(api, state.node, g, action, verb)

            self._doing.update(mine)
            try:
                results = await asyncio.gather(*(change(guests[i]) for i in wanted))
                try:
                    await self._read(api, host)
                except Exception as exc:  # noqa: BLE001 - what was done still counts
                    self._failed(host, exc)
            finally:  # only now: until it was read again, the page has the old state
                for key in mine:
                    del self._doing[key]
        lines = [
            f"{guests[i].name or 'Guest'} ({i}): {text}"
            for i, (_, text) in zip(wanted, results, strict=True)
        ]
        done = sum(ok for ok, _ in results)
        message = lines[0] if len(lines) == 1 else f"{done} of {len(lines)} done."
        return ActionResult(ok=done == len(lines), message=message, output="\n".join(lines))

    async def _iso(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        try:
            wanted = guest_ids(str(inputs["guest"]))
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        if len(wanted) != 1:
            return ActionResult(ok=False, message="Choose one virtual machine.")
        image = str(inputs.get("image") or "").strip()
        async with self._api(host) as api:
            state = await self._read(api, host)
            g = next((g for g in state.guests if g.vmid == wanted[0]), None)
            if g is None or g.kind != "qemu" or g.template:
                return ActionResult(
                    ok=False, message=f"No such virtual machine on {host.name}: {wanted[0]}."
                )
            what = f"{g.name or 'Guest'} ({g.vmid})"
            # Not what was read before: the drive could have changed since.
            setup = setup_of(await api.get(f"/nodes/{state.node}/qemu/{g.vmid}/config"))
            if not setup.cd_drives:
                return ActionResult(ok=False, message=f"{what} has no CD drive.")
            if image:
                found = {i.volid: i for i in await api.images(state)}
                if image not in found:
                    return ActionResult(
                        ok=False,
                        message=f"There is no such ISO image on {host.name}: {image[:200]}.",
                    )
                empty = [d for d, disc in setup.cd_drives.items() if disc == "none"]
                drive = (empty or list(setup.cd_drives))[0]
                await api.set_cd_drive(state.node, g.vmid, drive, image)
                message = f"{what}: put {found[image].name} in its CD drive ({drive})."
            else:
                full = [d for d, disc in setup.cd_drives.items() if disc != "none"]
                for drive in full:
                    await api.set_cd_drive(state.node, g.vmid, drive, "none")
                message = (
                    f"{what}: ejected {setup.iso}." if full else f"{what}: its CD drive was empty."
                )
            try:
                await self._read(api, host, all_of_it=True)
            except Exception as exc:  # noqa: BLE001 - what was done still counts
                self._failed(host, exc)
        return ActionResult(message=message)

    async def _boot(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        wanted = str(inputs["guest"])
        after = Boot(on=bool(inputs.get("on")), **{n: inputs.get(n) for n in BOOT_NUMBERS})
        async with self._api(host) as api:
            state = await self._read(api, host)
            g = next((g for g in state.guests if str(g.vmid) == wanted and not g.template), None)
            if g is None:
                return _no_such(host, [wanted[:20]])
            # Not what was read before: it could have changed since.
            config = await api.get(f"/nodes/{state.node}/{g.kind}/{g.vmid}/config")
            before = setup_of(config).boot
            await api.set_boot(state.node, g, before, after)
            try:
                await self._read(api, host, all_of_it=True)
            except Exception as exc:  # noqa: BLE001 - what was done still counts
                self._failed(host, exc)
        what = f"{g.name or 'Guest'} ({g.vmid})"
        if after == before:
            return ActionResult(message=f"{what}: nothing to change.")
        starts = "starts at boot" if after.on else "does not start at boot"
        return ActionResult(
            message=f"{what}: {starts}" + (f" ({after.startup})." if after.startup else ".")
        )

    async def _clipboard(self, host: Host, inputs: dict[str, Any]) -> ActionResult:
        wanted, on = str(inputs["guest"]), bool(inputs.get("on"))
        async with self._api(host) as api:
            state = await self._read(api, host)
            g = next((g for g in state.guests if str(g.vmid) == wanted and not g.template), None)
            if g is None or g.kind != "qemu":
                return _no_such(host, [wanted[:20]])
            changed = await api.set_clipboard(state.node, g, on)
            try:
                await self._read(api, host, all_of_it=True)
            except Exception as exc:  # noqa: BLE001 - what was done still counts
                self._failed(host, exc)
        what = f"{g.name or 'Guest'} ({g.vmid})"
        if not changed:
            return ActionResult(message=f"{what}: nothing to change.")
        message = f"{what}: {'shares' if on else 'no longer shares'} its clipboard"
        if g.running:
            message += (
                " once it was restarted by Proxmox VE. Restarting from inside it is not enough"
            )
        return ActionResult(message=f"{message}.")

    def _guest_of(self, view: dict[str, str]) -> tuple[Host, NodeState, Guest]:
        """What a console is of."""
        host = next((h for h in self._hosts() if h.id == view.get("host")), None)
        state = self._state(host) if host else None
        guests = state.guests if state else []
        g = next((g for g in guests if str(g.vmid) == view.get("guest") and not g.template), None)
        if host is None or state is None or g is None:
            raise ValueError("There is no such virtual machine or container any more.")
        return host, state, g

    async def native_console(self, view: dict[str, str]) -> NativeConsole | None:
        host, state, g = self._guest_of(view)
        settings = (await self._host_settings()).get(host.id, HostSettings())
        if not settings.native:
            return None
        return NativeConsole(
            name=f"{g.name or 'Guest'} ({g.vmid})",
            url=console_address(settings.web or _usual_web(host), state.node, g),
            sign_in_lasts=SIGN_IN_LASTS,
        )

    async def console_sign_in(self, view: dict[str, str]) -> str:
        host, _, _ = self._guest_of(view)
        settings = (await self._host_settings()).get(host.id, HostSettings())
        try:
            async with self._known_api(host) as api:
                return await api.sign_in_address(settings.realm, settings.web or _usual_web(host))
        except Exception as exc:
            raise ValueError(_text(exc)) from exc

    @asynccontextmanager
    async def _known_api(self, host: Host) -> AsyncIterator[Api]:
        """The API as it was set up before, without SSH: for someone who waits."""
        if "api_token" not in host.secret_refs:
            raise ApiError("Majakka has no API token for this host yet. Refresh it first.")
        certificate = await self._known_certificate(host)
        if certificate is None:
            raise ApiError("Majakka has not read this host yet. Refresh it first.")
        async with self._open(host, certificate) as http, asyncio.timeout(ASK_TIMEOUT):
            yield Api(http)

    # ------------------------------------------------------------------ the settings of a host
    async def _host_settings(self) -> dict[str, HostSettings]:
        entry = await self.ctx.store.get("hosts")
        value = entry.value if entry and isinstance(entry.value, dict) else {}
        return {str(k): HostSettings.model_validate(v) for k, v in value.items()}

    async def _save_host(self, params: dict[str, str]) -> ActionResult:
        host = next((h for h in self._hosts() if h.id == params.get("host")), None)
        if host is None:
            return ActionResult(ok=False, message="No such host. Reload the page.")
        saved = await self._host_settings()
        now = saved.get(host.id, HostSettings())
        new = now.model_copy(update={"native": params.get("consoles") == "native"})
        if new.native:
            web = params.get("web", "").strip()
            try:
                new.web = web_address(web) if web else ""
            except ValueError as exc:
                return ActionResult(ok=False, message="", errors={"web": str(exc)})
            try:
                async with self._known_api(host) as api:
                    realms = await api.openid_realms()
            except Exception as exc:  # noqa: BLE001 - shown to the user
                text = f"The realms of {host.name} could not be read: {_text(exc)}"
                return ActionResult(ok=False, message=text)
            new.realm = params.get("realm", "").strip()
            if not new.realm and len(realms) == 1:
                new.realm = realms[0]
            if new.realm not in realms:
                problem = (
                    f"Enter one of these: {', '.join(realms)}."
                    if realms
                    else "Proxmox VE has no realm with OpenID Connect. Add one there first."
                )
                return ActionResult(ok=False, message="", errors={"realm": problem})
        if new == now:
            return ActionResult(message="Nothing was changed.", changed=False)
        known = {h.id for h in self._hosts()}
        kept = {k: v for k, v in saved.items() if k in known} | {host.id: new}
        await self.ctx.store.set("hosts", {k: v.model_dump() for k, v in kept.items()})
        return ActionResult(message="Saved.")

    @asynccontextmanager
    async def open_console(self, view: dict[str, str]) -> AsyncIterator[Console]:
        host, state, g = self._guest_of(view)
        async with AsyncExitStack() as stack:
            try:
                console = await self._connect_console(stack, host, state.node, g)
            except Exception as exc:
                raise ValueError(_text(exc)) from exc
            yield console

    async def _connect_console(
        self, stack: AsyncExitStack[Any], host: Host, node: str, g: Guest
    ) -> Console:
        certificate = await self._known_certificate(host)
        if certificate is None:
            raise ApiError("Majakka has not read this host yet. Refresh it first.")
        api = Api(await stack.enter_async_context(self._open(host, certificate)))
        name = f"{g.name or 'Guest'} ({g.vmid})"
        if g.kind == "lxc":
            try:
                return await stack.enter_async_context(api.terminal(node, g, name))
            except (NotAllowedError, TokenRefusedError, CertificateError):
                raise
            except (ApiError, OSError) as exc:  # an older Proxmox VE: its screen does work
                self.ctx.logger.info("proxmox.no_terminal", host=host.id, error=str(exc))
        return await stack.enter_async_context(api.screen(node, g, name))

    async def _images(self, host: Host, state: NodeState) -> list[Image]:
        """The ISO images on the host, read again after a while."""
        at, found = self._read_images.get(host.id, (-float(IMAGES_FRESH), []))
        if time.monotonic() - at < IMAGES_FRESH:
            return found
        certificate = await self._known_certificate(host)
        if certificate is None:
            raise ApiError("Majakka has not read this host yet. Refresh it first.")
        async with self._open(host, certificate) as http, asyncio.timeout(READ_TIMEOUT):
            found = await Api(http).images(state)
        self._read_images[host.id] = (time.monotonic(), found)
        return found

    # ------------------------------------------------------------------ panels
    async def panel_view(self, panel_id: str, view: dict[str, str]) -> PanelContent:
        hosts = self._hosts()
        if not hosts:
            return pages.no_hosts()
        if panel_id in DETAILS:
            host = next((h for h in hosts if h.id == view.get("host")), None)
            if host is None:
                return pages.no_hosts()
            self._freshen([host])
            if panel_id == "boot":
                return pages.boot_sequence(host, self._state(host))
            if panel_id == "storage":
                return pages.storage(self._state(host))
            return pages.networks(self._state(host), view)
        first = self._freshen(hosts)
        busy = self._running > 0 or time.monotonic() - self._pressed < JUST
        # The host chosen in the panel Proxmox hosts, or the first one: the others are about it.
        chosen = next((h for h in hosts if h.id == view.get("host")), hosts[0])
        known = [(h, self._state(h)) for h in hosts]
        if panel_id == "nodes":
            saved = self.ctx.settings()
            limits = {name: int(saved.get(name) or usual) for name, usual in pages.LIMITS.items()}
            return pages.nodes(known, self._problems, busy or first, chosen, limits)
        if panel_id in pages.RINGS:
            return pages.ring(known, panel_id, chosen)
        state = self._state(chosen)
        guests = [g for g in state.guests if not g.template] if state else []
        found = await asyncio.gather(
            *(self.ctx.linked_host(_item(state, g)) for g in guests if state)
        )
        hosts_too = {g.vmid: h for g, h in zip(guests, found, strict=True) if h}
        return pages.guests(known, view, self._doing, busy, chosen, hosts_too)

    # ------------------------------------------------------------------ the drawer
    def _setup_of(self, view: dict[str, str]) -> tuple[Host, Guest, Setup]:
        host = next((h for h in self._hosts() if h.id == view.get("host")), None)
        state = self._state(host) if host else None
        for g in state.guests if state else []:
            setup = state.setups.get(g.vmid) if state else None
            if host and setup and not g.template and str(g.vmid) == view.get("guest"):
                return host, g, setup
        raise ValueError("No such virtual machine or container. Reload the page.")

    async def drawer_view(self, drawer_id: str, view: dict[str, str]) -> DrawerContent:
        if drawer_id == "host":
            host = next((h for h in self._hosts() if h.id == view.get("host")), None)
            if host is None:
                raise ValueError("No such host. Reload the page.")
            now = (await self._host_settings()).get(host.id, HostSettings())
            return pages.host_settings(host, now, _usual_web(host))
        return pages.edit_guest(*self._setup_of(view))

    async def drawer_action(
        self, drawer_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        if action == "host_settings":
            return await self._save_host(params)
        inputs: dict[str, Any] = {"on": params.get("on") == "true"}
        errors = {}
        for name in BOOT_NUMBERS:
            if text := params.get(name, "").strip():
                if re.fullmatch(r"[0-9]{1,9}", text):
                    inputs[name] = int(text)
                else:
                    errors[name] = "Enter a whole number, or leave it empty."
        if errors:
            return ActionResult(ok=False, message="", errors=errors)
        try:
            host, g, setup = self._setup_of(params)
            guest = {"guest": str(g.vmid)}
            share = params.get("clipboard", str(setup.clipboard).lower()) == "true"
            doing, job = "start at boot", ""
            new = Boot(on=inputs["on"], **{n: inputs.get(n) for n in BOOT_NUMBERS})
            other = g.kind == "qemu" and share != setup.clipboard
            if new != setup.boot or not other:
                job = await self.ctx.start_job(action, [host], {**inputs, **guest})
            if other:  # the toast is about this one: it says what is left to do
                doing = "shared clipboard" if not job else "start at boot and shared clipboard"
                job = await self.ctx.start_job("clipboard", [host], {**guest, "on": share})
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        self._pressed = time.monotonic()
        message = f"Changing the {doing} of {g.name or g.vmid}: started."
        return ActionResult(message=message, job_id=job)

    async def panel_action(
        self, panel_id: str, action: str, params: dict[str, str]
    ) -> ActionResult:
        spec = self.manifest.action(action)
        assert spec is not None  # core only passes on what a panel declares
        inputs = {"force": True} if action == "stop" and params.get("force") == "true" else {}
        hosts = self._hosts()
        if action == "add_host":
            return self._add_host(hosts, params)
        if action in ("iso", "images"):
            return await self._iso_step(hosts, action, params)
        try:
            if "selected" in params:
                chosen = _selected(params["selected"], hosts)
            else:
                host = next((h for h in hosts if h.id == params.get("host")), None)
                if host is None:
                    raise ValueError("No such host. Reload the page.")
                chosen = [(host, params.get("guests", ""))]
            jobs = [
                await self.ctx.start_job(
                    action, [h], {**inputs, "guests": ids} if action in POWER else {}
                )
                for h, ids in chosen
            ]
        except ValueError as exc:
            return ActionResult(ok=False, message=str(exc))
        self._pressed = time.monotonic()
        if len(jobs) == 1:
            message = f"{spec.name}: started on {chosen[0][0].name}."
            return ActionResult(message=message, job_id=jobs[0])
        return ActionResult(message=f"{spec.name}: started on {len(jobs)} hosts.")

    def _add_host(self, hosts: list[Host], params: dict[str, str]) -> ActionResult:
        """To the form for a new host, with what Proxmox VE knows of the guest filled in."""
        host = next((h for h in hosts if h.id == params.get("host")), None)
        state = self._state(host) if host else None
        found = state.guests if state else []
        g = next((g for g in found if str(g.vmid) == params.get("guest") and not g.template), None)
        if state is None or g is None:
            return ActionResult(ok=False, message="No such guest. Reload the page.")
        setup = state.setups.get(g.vmid)
        about = {
            "name": g.name or str(g.vmid),
            # Without an address, its name may be one that DNS knows.
            "address": next(iter(_addresses(setup)), g.name),
            # Proxmox VE calls them win11, w2k8, wxp and wvista, and nothing else starts with a w.
            "os_type": "windows" if setup and setup.os.startswith("w") else LINUX.id,
            "tags": ", ".join(filter(None, g.tags.split(";"))),
        }
        return ActionResult(
            message="",
            href=f"/hosts/new?{urlencode(about)}",
        )

    async def _iso_step(
        self, hosts: list[Host], action: str, params: dict[str, str]
    ) -> ActionResult:
        """The ISO column of the guests: eject the image, or ask which one to put in."""
        host = next((h for h in hosts if h.id == params.get("host")), None)
        state = self._state(host) if host else None
        g = (
            next((g for g in state.guests if str(g.vmid) == params.get("guest")), None)
            if state
            else None
        )
        if host is None or state is None or g is None or g.kind != "qemu":
            return ActionResult(ok=False, message="No such virtual machine. Reload the page.")
        image = ""
        if action == "images" and not (image := params.get("chosen", "")):
            self._read_images.pop(host.id, None)  # read them again: one may have been uploaded
            try:
                async with asyncio.timeout(ASK_TIMEOUT):
                    found = await self._images(host, state)
            except Exception as exc:  # noqa: BLE001 - shown to the user
                text = f"The ISO images on {host.name} could not be read: {_text(exc)}"
                return ActionResult(ok=False, message=text)
            if not found:
                text = f"There are no ISO images on the storages of {host.name}."
                return ActionResult(ok=False, message=text)
            return ActionResult(message="", ask=pages.choose_image(g, found))
        job = await self.ctx.start_job("iso", [host], {"guest": str(g.vmid), "image": image})
        self._pressed = time.monotonic()
        doing = "Putting in the ISO image" if image else "Ejecting the ISO image"
        message = f"{doing} of {g.name or g.vmid}: started."
        return ActionResult(message=message, job_id=job)


def _item(state: NodeState, g: Guest) -> LinkedItem:
    setup = state.setups.get(g.vmid)
    return LinkedItem(
        id=str(g.vmid),
        kind="LXC container" if g.kind == "lxc" else "virtual machine",
        name=(g.name or str(g.vmid))[:200],
        running=g.running,
        href="/plugins/proxmox",
        names=(g.name,) if g.name else (),
        addresses=tuple(_addresses(setup)),
        networks=_networks(state, g),
        backups=None if state.backups is None else state.backups.get(g.vmid, 0),
    )


def _networks(state: NodeState, g: Guest) -> tuple[str, ...]:
    """The interfaces that its network cards are on: that of the VLAN, if the host has one."""
    setup = state.setups.get(g.vmid)
    vlans = {i.vlan: i.iface for i in state.interfaces if i.vlan}
    cards = [(nic.bridge, nic.vlan) for nic in setup.nics] if setup else []
    return tuple(dict.fromkeys(vlans.get(c, c[0]) for c in cards))


def _below(i: Interface) -> tuple[str, ...]:
    """The interfaces that it uses: the ports of a bridge or bond, or what a VLAN is on."""
    return (*i.bridge_ports.split(), *i.slaves.split(), *((i.vlan[0],) if i.vlan else ()))


def _addresses(setup: Setup | None) -> list[str]:
    """Those that it has now, or else those that Proxmox VE gives it."""
    return (setup.addresses or setup.fixed) if setup else []


def _no_such(host: Host, ids: list[str]) -> ActionResult:
    return ActionResult(
        ok=False,
        message=f"No such virtual machine or container on {host.name}: {', '.join(ids)}. Nothing "
        "was done.",
    )


async def _snapshot(api: Api, node: str, g: Guest, *, automatic: bool) -> tuple[bool, str]:
    """Whether it went well, and what to say. A guest that cannot have snapshots is only a problem
    if the user asked for one."""
    what = f"{g.name or 'Guest'} ({g.vmid})"
    if not await api.can_snapshot(node, g):
        return automatic, f"{what}: no snapshot, as its storage or setup does not allow any."
    name = snapshot_name(datetime.now(UTC), automatic)
    about = "Made by Majakka" + (" before it installed updates" if automatic else "")
    await api.snapshot(node, g, name, about)
    return True, f"{what}: took the snapshot {name}."


def _place(host: Host) -> str:
    """Where the API is. The certificate that is known is only for there."""
    return f"{host.connection.address}:{host.settings.get('api_port', PORT)}"


def _usual_web(host: Host) -> str:
    """The web interface is where the API is."""
    address = host.connection.address
    where = f"[{address}]" if ":" in address else address
    return web_address(f"https://{where}:{host.settings.get('api_port', PORT)}")


async def _change(api: Api, node: str, g: Guest, action: str, verb: str) -> tuple[bool, str]:
    """Whether it worked, and what to say about it."""
    runs_after = POWER[action][2]
    if g.running is runs_after:
        return True, "it was running already" if runs_after else "it was stopped already"
    if runs_after is None and not g.running:
        return False, "it is not running"
    try:
        await api.power(node, g, verb)
    except (ApiError, OSError) as exc:
        return False, str(exc)
    return True, {"start": "started", "stop": "stopped", "restart": "restarted"}[action]


def guest_ids(text: str) -> list[int]:
    """Raises ValueError with a message for the user."""
    found = [part for part in re.split(r"[\s,]+", text) if part]
    if not found:
        raise ValueError("Choose at least one virtual machine or container.")
    if bad := [p for p in found if not re.fullmatch(r"[1-9][0-9]{0,8}", p)]:
        raise ValueError(f"Not the ID of a virtual machine or container: {bad[0][:40]}.")
    if len(found) > MAX_GUESTS:
        raise ValueError(f"Choose no more than {MAX_GUESTS} at once.")
    return list(dict.fromkeys(map(int, found)))


def _selected(text: str, hosts: list[Host]) -> list[tuple[Host, str]]:
    """The hosts of the rows that a user selected, each with the ids of its guests."""
    names = pages.labels(hosts)
    chosen: dict[str, list[str]] = {}
    for key in filter(None, text.splitlines()):
        guest, _, name = key.partition(pages.ON)
        if name not in names:
            raise ValueError(f"No such host: {name[:100]}. Reload the page.")
        chosen.setdefault(name, []).append(guest)
    if not chosen:
        raise ValueError("Choose at least one virtual machine or container.")
    return [(names[n], ", ".join(map(str, guest_ids(" ".join(ids))))) for n, ids in chosen.items()]


def _text(exc: Exception) -> str:
    """What went wrong, for the user."""
    if isinstance(exc, TokenRefusedError):
        return f"{exc} Create a new one with the key in the row of the host."
    if isinstance(exc, CertificateError):
        return "The API has another certificate than the one Majakka knows. Refresh to check it."
    if isinstance(exc, TimeoutError):
        return "The host did not answer in time."
    if isinstance(exc, ApiError | OSError | ValueError):
        return str(exc)
    # Not the text: a library could put a secret in it.
    return f"Something went wrong ({type(exc).__name__})."
