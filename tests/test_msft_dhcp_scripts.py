"""The scripts of the Windows DHCP plugin in a real PowerShell, with functions in place of the
cmdlets of the module DhcpServer. Their parameters are those of the real ones. Skipped without
PowerShell. Nothing here contacts a DHCP server."""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from majakka.plugins.msft_dhcp import server
from majakka.plugins.msft_dhcp.server import Address, DhcpError, Scope

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not POWERSHELL, reason="no PowerShell here")

CMDLETS = r"""
function New-FakeScope($id, $name, $first, $last, $lease, $state = 'Active') {
    [pscustomobject]@{
        ScopeId = [ipaddress]$id; SubnetMask = [ipaddress]'255.255.255.0'; Name = $name; Description = ''
        StartRange = [ipaddress]$first; EndRange = [ipaddress]$last; LeaseDuration = $lease; State = $state
    }
}
function New-FakeLease($ip, $client, $name, $state, $expires = $null) {
    [pscustomobject]@{
        IPAddress = [ipaddress]$ip; ScopeId = [ipaddress]'192.0.2.0'; ClientId = $client; HostName = $name
        AddressState = $state; LeaseExpiryTime = $expires; Description = ''
    }
}
function New-FakeReservation($ip, $client, $name, $description, $type) {
    [pscustomobject]@{
        IPAddress = [ipaddress]$ip; ScopeId = [ipaddress]'192.0.2.0'; ClientId = $client; Name = $name
        Description = $description; Type = $type
    }
}
$global:log = [Collections.ArrayList]@()
$global:scopes = [Collections.ArrayList]@(
    (New-FakeScope '198.51.100.0' 'Guests' '198.51.100.10' '198.51.100.20' ([timespan]::MaxValue) 'Inactive'),
    (New-FakeScope '192.0.2.0' "It's <b> `"lab`" $(1+1)" '192.0.2.10' '192.0.2.99' ([timespan]'1.12:00:00')),
    (New-FakeScope '203.0.113.0' 'Broken' '203.0.113.10' '203.0.113.20' ([timespan]'8.00:00:00'))
)
$global:definitions = @{}
$global:options = @{ '' = @{ 6 = @('192.0.2.50'); 15 = @('example.lan') }; '192.0.2.0' = @{ 3 = @('192.0.2.1'); 6 = @('192.0.2.53', '192.0.2.54'); 15 = @('example.lan'); 51 = @('129600') } }
$when = [datetime]::new(2026, 12, 31, 12, 0, 0, [DateTimeKind]::Utc).ToLocalTime()
$global:leases = [Collections.ArrayList]@(
    (New-FakeLease '192.0.2.10' '00-00-5e-00-53-01' 'web.example.lan' 'ActiveReservation' $when),
    (New-FakeLease '192.0.2.11' '00-00-5e-00-53-02' 'laptop.example.lan' 'Active' $when),
    (New-FakeLease '192.0.2.12' '' 'BAD_ADDRESS' 'Declined' $when),
    (New-FakeLease '192.0.2.13' '00-00-5e-00-53-04' 'old' 'Expired' $when)
)
$global:reservations = [Collections.ArrayList]@(
    (New-FakeReservation '192.0.2.10' '00-00-5e-00-53-01' 'web' 'Rack 1' 'Both'),
    (New-FakeReservation '192.0.2.100' '00-00-5e-00-53-03' 'printer' '' 'Dhcp')
)
function Get-Module([switch]$ListAvailable, $Name) { 'DhcpServer' }
function Get-DhcpServerv4Failover { [pscustomobject]@{ Name = 'Lab pair'; ScopeId = @([ipaddress]'192.0.2.0'); PartnerServer = 'dhcp2.example.lan' } }
function Get-DhcpServerv4Scope {
    param([ipaddress[]]$ScopeId)
    if (-not $ScopeId) { return $global:scopes }
    $found = $global:scopes | Where-Object { "$($_.ScopeId)" -eq "$ScopeId" }
    if (-not $found) { throw "Failed to get the scope $ScopeId." }
    $found
}
$global:excluded = [Collections.ArrayList]@([pscustomobject]@{ StartRange = [ipaddress]'192.0.2.20'; EndRange = [ipaddress]'192.0.2.29' })
function Get-DhcpServerv4ExclusionRange {
    param([ipaddress[]]$ScopeId)
    if ("$ScopeId" -eq '192.0.2.0') { $global:excluded }
}
function Add-DhcpServerv4ExclusionRange {
    param([Parameter(Mandatory)][ipaddress]$ScopeId, [Parameter(Mandatory)][ipaddress]$StartRange, [Parameter(Mandatory)][ipaddress]$EndRange)
    if ("$EndRange" -like '*.66') { throw 'The exclusion was refused.' }
    if ("$ScopeId" -eq '192.0.2.0') { [void]$global:excluded.Add([pscustomobject]@{ StartRange = $StartRange; EndRange = $EndRange }) }
    [void]$global:log.Add("exclude $StartRange-$EndRange")
}
function Remove-DhcpServerv4ExclusionRange {
    param([Parameter(Mandatory)][ipaddress]$ScopeId, [ipaddress]$StartRange, [ipaddress]$EndRange)
    if (-not $StartRange -or -not $EndRange) { throw 'It would remove all.' }
    $global:excluded.Remove(($global:excluded | Where-Object { "$($_.StartRange)" -eq "$StartRange" -and "$($_.EndRange)" -eq "$EndRange" }))
    [void]$global:log.Add("include $StartRange-$EndRange")
}
function Get-DhcpServerv4OptionValue {
    param([ipaddress]$ScopeId)
    $all = $global:options["$ScopeId"]
    if ($all) { foreach ($k in $all.Keys) { [pscustomobject]@{ OptionId = [uint32]$k; Value = [string[]]$all[$k] } } }
}
function Set-DhcpServerv4OptionValue {
    param([ipaddress]$ScopeId, [string]$DnsDomain, [ipaddress[]]$DnsServer, [ipaddress[]]$Router, [switch]$Force,
          [uint32]$OptionId, [string[]]$Value)
    if ($OptionId -and -not $global:definitions[[int]$OptionId]) { throw "Option $OptionId is not defined." }
    if ($DnsServer -and -not $Force) { throw 'The DNS server is not valid.' }
    if ("$Router" -like '*.66') { throw 'The option was refused.' }
    if (-not $global:options["$ScopeId"]) { $global:options["$ScopeId"] = @{} }
    $all = $global:options["$ScopeId"]
    if ($Router) { $all[3] = @($Router | ForEach-Object { "$_" }) }
    if ($DnsServer) { $all[6] = @($DnsServer | ForEach-Object { "$_" }) }
    if ($DnsDomain) { $all[15] = @($DnsDomain) }
    if ($OptionId) { $all[[int]$OptionId] = @($Value) }
    [void]$global:log.Add("options $($PSBoundParameters.Keys | Sort-Object)")
}
function Get-DhcpServerv4OptionDefinition([switch]$All) { $global:definitions.Values }
function Add-DhcpServerv4OptionDefinition {
    param([uint32]$OptionId, [string]$Name, [string]$Type, [switch]$MultiValued, [string]$Description)
    $global:definitions[[int]$OptionId] = [pscustomobject]@{ OptionId = $OptionId; Type = $Type; MultiValued = [bool]$MultiValued; VendorClass = '' }
    [void]$global:log.Add("define $OptionId $Type $MultiValued")
}
function Remove-DhcpServerv4OptionValue {
    param([ipaddress]$ScopeId, [uint32[]]$OptionId)
    foreach ($o in $OptionId) { $global:options["$ScopeId"].Remove([int]$o) }
}
function Add-DhcpServerv4Scope {
    param([Parameter(Mandatory)][ipaddress]$StartRange, [Parameter(Mandatory)][ipaddress]$EndRange,
        [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][ipaddress]$SubnetMask,
        [ValidateNotNullOrEmpty()][string]$Description, [ValidateSet('Active', 'InActive')][string]$State = 'Active', [timespan]$LeaseDuration)
    $id = [ipaddress]($StartRange.Address -band $SubnetMask.Address)
    $new = New-FakeScope "$id" $Name "$StartRange" "$EndRange" $LeaseDuration $State
    $new.Description = $Description
    [void]$global:scopes.Add($new)
}
function Set-DhcpServerv4Scope {
    [CmdletBinding(DefaultParameterSetName = 'plain')]
    param([Parameter(Mandatory)][ipaddress]$ScopeId,
        [Parameter(Mandatory, ParameterSetName = 'range')][ipaddress]$StartRange,
        [Parameter(Mandatory, ParameterSetName = 'range')][ipaddress]$EndRange,
        [string]$Name, [string]$Description, [ValidateSet('Active', 'InActive')][string]$State, [timespan]$LeaseDuration)
    if ("$EndRange" -like '*.67') { throw 'The range was refused.' }
    $scope = Get-DhcpServerv4Scope -ScopeId $ScopeId
    foreach ($k in $PSBoundParameters.Keys) { if ($k -ne 'ScopeId') { $scope.$k = $PSBoundParameters[$k] } }
    [void]$global:log.Add("scope $(@($PSBoundParameters.Keys) | Sort-Object)")
}
function Remove-DhcpServerv4Scope {
    param([ipaddress[]]$ScopeId, [switch]$Force)
    if (-not $Force) { throw 'It has active leases.' }
    $global:scopes.Remove((Get-DhcpServerv4Scope -ScopeId $ScopeId))
}
function Get-DhcpServerv4Lease {
    param([Parameter(Mandatory)][ipaddress]$ScopeId, [switch]$AllLeases)
    if ("$ScopeId" -eq '203.0.113.0') { throw 'Access is denied.' }
    $global:leases | Where-Object { "$($_.ScopeId)" -eq "$ScopeId" }
}
function Remove-DhcpServerv4Lease {
    param([Parameter(Mandatory)][ipaddress[]]$IPAddress)
    $global:leases.Remove(($global:leases | Where-Object { "$($_.IPAddress)" -eq "$IPAddress" }))
}
function Get-DhcpServerv4Reservation {
    param([Parameter(Mandatory)][ipaddress]$ScopeId)
    $global:reservations | Where-Object { "$($_.ScopeId)" -eq "$ScopeId" }
}
function Add-DhcpServerv4Reservation {
    param([Parameter(Mandatory)][ipaddress]$ScopeId, [Parameter(Mandatory)][ipaddress]$IPAddress,
        [Parameter(Mandatory)][string]$ClientId, [string]$Name, [ValidateNotNullOrEmpty()][string]$Description,
        [ValidateSet('Dhcp', 'Bootp', 'Both')][string]$Type = 'Both')
    foreach ($r in $global:reservations) {
        if ("$($r.IPAddress)" -eq "$IPAddress" -or $r.ClientId -eq $ClientId) { throw 'The specified IP address or hardware address is being used by another client.' }
    }
    [void]$global:reservations.Add((New-FakeReservation "$IPAddress" $ClientId $Name $Description $Type))
}
function Set-DhcpServerv4Reservation {
    param([Parameter(Mandatory)][ipaddress]$IPAddress, [string]$ClientId, [string]$Name, [string]$Description, [string]$Type)
    $r = $global:reservations | Where-Object { "$($_.IPAddress)" -eq "$IPAddress" }
    foreach ($k in $PSBoundParameters.Keys) { if ($k -ne 'IPAddress') { $r.$k = $PSBoundParameters[$k] } }
}
function Remove-DhcpServerv4Reservation {
    param([Parameter(Mandatory)][ipaddress[]]$IPAddress)
    $global:reservations.Remove(($global:reservations | Where-Object { "$($_.IPAddress)" -eq "$IPAddress" }))
}
"""  # noqa: E501

LAB = "192.0.2.0"
MAC = "00-00-5e-00-53-0"  # and one more digit


class Result:
    def __init__(self, stdout: str) -> None:
        self.stdout, self.stderr = stdout, ""


class Shell:
    """Runs a script, and in the same session a second one that reads everything."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "script.ps1"
        self.after = ""
        self.log: list[str] = []  # what was set

    async def run(self, command: str, *, timeout: float = 300) -> Result:
        read = server.command(server.READ, scopes=[])
        text = f"[Console]::OutputEncoding = [Text.Encoding]::UTF8\n{CMDLETS}\n"
        text += f"& {{ {command} }}\n'=== after'\n& {{ {read} }}\n'=== log'\n$global:log\n"
        self.path.write_text(text, encoding="utf-8-sig")
        assert POWERSHELL
        done = subprocess.run(  # noqa: ASYNC221 - a test
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.path)],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        assert not done.stderr.strip(), done.stderr
        found, _, rest = done.stdout.partition("=== after\n")
        self.after, _, log = rest.partition("=== log\n")
        self.log = log.splitlines()
        return Result(found)

    def scopes(self) -> dict[str, Scope]:
        answers = [json.loads(line) for line in self.after.splitlines()]
        assert answers[-1] == {"done": True}, answers[-1]
        found = [Scope.model_validate(a["scope"]) for a in answers if "scope" in a]
        return {s.id: s for s in found}

    def addresses(self) -> dict[str, Address]:
        return {a.address: a for a in self.scopes()[LAB].addresses}


@pytest.fixture
def shell(tmp_path: Path) -> Shell:
    return Shell(tmp_path)


async def test_read(shell: Shell) -> None:
    names, found, options = await server.read(shell)
    assert options == server.Options(dns=["192.0.2.50"], domain="example.lan")
    assert socket.gethostname().casefold() in [n.casefold() for n in names]
    assert "127.0.0.1" not in names
    assert [s.id for s in found] == [LAB, "198.51.100.0", "203.0.113.0"]
    lab, guests, broken = found
    assert (lab.name, lab.mask, lab.active) == ('It\'s <b> "lab" 2', "255.255.255.0", True)
    assert (lab.first, lab.last, lab.lease) == ("192.0.2.10", "192.0.2.99", 129600)
    assert (lab.router, lab.dns) == (["192.0.2.1"], ["192.0.2.53", "192.0.2.54"])
    assert (lab.domain, lab.relation, lab.partner) == (
        *("example.lan", "Lab pair"),
        "dhcp2.example.lan",
    )
    assert [(r.first, r.last) for r in lab.excluded] == [("192.0.2.20", "192.0.2.29")]
    # An expired lease is left out. A name of a reservation goes before that of the device.
    assert [(a.address, a.name, a.state, a.reserved) for a in lab.addresses] == [
        ("192.0.2.10", "web", "ActiveReservation", True),
        ("192.0.2.11", "laptop.example.lan", "Active", False),
        ("192.0.2.12", "BAD_ADDRESS", "Declined", False),
        ("192.0.2.100", "printer", "InactiveReservation", True),
    ]
    assert lab.addresses[0].description == "Rack 1"
    assert lab.addresses[1].expires == datetime(2026, 12, 31, 12, tzinfo=UTC)
    assert lab.usage == (3, 80)
    assert (guests.active, guests.lease, guests.router, guests.partner) == (False, 0, [], "")
    assert guests.excluded == [] and guests.addresses == []
    assert broken.problem == "Access is denied." and broken.lease == 8 * 86400


async def test_read_some_scopes(shell: Shell) -> None:
    found = (await server.read(shell, ["198.51.100.0", "192.0.2.128"])).scopes
    assert [s.id for s in found] == ["198.51.100.0"]


NEW: dict[str, Any] = {
    "name": "'; exit 1 # $(boom) ä",
    "description": "",
    "first": "10.0.0.10",
    "last": "10.0.0.20",
    "router": ["10.0.0.1"],
    "dns": ["192.0.2.53", "192.0.2.54"],
    "domain": "example.lan",
    "lease": 3600,
    "excluded": [],
    "mask": "255.255.255.0",
    "active": True,
}


@pytest.mark.parametrize("more", [{}, {"active": False, "lease": 0, "router": [], "dns": []}])
async def test_add_a_scope(shell: Shell, more: dict[str, Any]) -> None:
    order = NEW | more
    await server.change(shell, "add_scope", "10.0.0.0", **order)
    new = shell.scopes()["10.0.0.0"].model_dump()
    assert {k: new[k] for k in order} == order
    if order["active"]:  # only once it is complete
        assert shell.log == [
            "options DnsDomain DnsServer Force Router ScopeId",
            "scope ScopeId State",
        ]


async def test_a_new_scope_without_its_options_is_not_active(shell: Shell) -> None:
    with pytest.raises(DhcpError, match=r"was added, but is not active yet: The option was"):
        await server.change(shell, "add_scope", "10.0.0.0", **(NEW | {"router": ["10.0.0.66"]}))
    assert not shell.scopes()["10.0.0.0"].active


async def test_edit_a_scope(shell: Shell) -> None:
    order = {
        **{"name": "Lab", "description": "x", "first": "192.0.2.10", "last": "192.0.2.150"},
        **{"router": [], "dns": ["192.0.2.55"], "domain": "example.lan", "lease": 0},
        "excluded": [{"first": "192.0.2.20", "last": "192.0.2.29"}],
    }
    await server.change(shell, "edit_scope", LAB, **order)
    now = shell.scopes()[LAB].model_dump()
    assert {k: now[k] for k in order} == order
    assert shell.log == [
        "scope EndRange ScopeId StartRange",
        "scope Description LeaseDuration Name ScopeId",
        "options DnsServer Force ScopeId",
    ]


async def test_edit_only_what_differs(shell: Shell) -> None:
    order = {
        **{"name": 'It\'s <b> "lab" 2', "description": "", "domain": "example.lan"},
        **{"first": "192.0.2.10", "last": "192.0.2.99", "lease": 129600},
        **{"router": ["192.0.2.1"], "dns": ["192.0.2.53", "192.0.2.54"]},
        "excluded": [{"first": "192.0.2.20", "last": "192.0.2.29"}],
    }
    await server.change(shell, "edit_scope", LAB, **order)
    assert shell.log == []


SAME: dict[str, Any] = {
    **{"name": 'It\'s <b> "lab" 2', "description": "", "domain": "example.lan"},
    **{"first": "192.0.2.10", "last": "192.0.2.99", "lease": 129600},
    **{"router": ["192.0.2.1"], "dns": ["192.0.2.53", "192.0.2.54"]},
}


def _ranges(*wanted: str) -> list[dict[str, str]]:
    ends = (w.partition("-") for w in wanted)
    return [{"first": f"192.0.2.{a}", "last": f"192.0.2.{b or a}"} for a, _, b in ends]


@pytest.mark.parametrize("wanted", [(), ("35",), ("20-29", "35"), ("20-40", "50-60")])
async def test_exclusions(shell: Shell, wanted: tuple[str, ...]) -> None:
    await server.change(shell, "edit_scope", LAB, **SAME, excluded=_ranges(*wanted))
    now = [r.model_dump() for r in shell.scopes()[LAB].excluded]
    assert now == _ranges(*wanted)
    assert ("include 192.0.2.20-192.0.2.29" in shell.log) == ("20-29" not in wanted)


async def test_exclusions_go_before_a_smaller_range(shell: Shell) -> None:
    order = {**SAME, "last": "192.0.2.25", "excluded": _ranges("20-25")}
    await server.change(shell, "edit_scope", LAB, **order)
    assert shell.log == [
        "include 192.0.2.20-192.0.2.29",
        "scope EndRange ScopeId StartRange",
        "exclude 192.0.2.20-192.0.2.25",
    ]


@pytest.mark.parametrize(
    ("more", "why"),
    [
        ({"excluded": _ranges("40-66")}, "The exclusion was refused"),
        ({"excluded": [], "last": "192.0.2.67"}, "The range was refused"),
    ],
)
async def test_exclusions_come_back_if_it_fails(
    shell: Shell, more: dict[str, Any], why: str
) -> None:
    with pytest.raises(DhcpError, match=why):
        await server.change(shell, "edit_scope", LAB, **(SAME | more))
    assert [r.model_dump() for r in shell.scopes()[LAB].excluded] == _ranges("20-29")


async def test_activate_and_remove_a_scope(tmp_path: Path) -> None:
    for do, id in (("enable_scope", "198.51.100.0"), ("disable_scope", LAB), ("remove_scope", LAB)):
        shell = Shell(tmp_path)
        await server.change(shell, do, id)
        after = shell.scopes()
        assert (id in after) == (do != "remove_scope")
        if id in after:
            assert after[id].active == (do == "enable_scope")


async def test_a_scope_that_is_gone(shell: Shell) -> None:
    with pytest.raises(DhcpError, match="Failed to get the scope"):
        await server.change(shell, "remove_scope", "10.0.0.0")


async def test_add_a_reservation(shell: Shell) -> None:
    order = {"address": "192.0.2.50", "client": MAC + "9", "name": "nas", "description": ""}
    await server.change(shell, "add_reservation", LAB, **order)
    new = shell.addresses()["192.0.2.50"]
    assert (new.client, new.name, new.reserved) == (MAC + "9", "nas", True)


WEB = {"address": "192.0.2.10", "client": MAC + "1"}


@pytest.mark.parametrize("address", ["192.0.2.10", "192.0.2.60"])
@pytest.mark.parametrize("description", ["", "Rack 2"])
async def test_edit_a_reservation(shell: Shell, address: str, description: str) -> None:
    order = {"address": address, "client": MAC + "8", "name": "app", "description": description}
    await server.change(shell, "edit_reservation", LAB, **order, old=WEB)
    reserved = {k: a for k, a in shell.addresses().items() if a.reserved}
    assert set(reserved) == {address, "192.0.2.100"}
    now = reserved[address]
    assert (now.client, now.name, now.description) == (MAC + "8", "app", description)


async def test_an_address_that_is_refused(shell: Shell) -> None:
    order = {"address": "192.0.2.100", "client": MAC + "1", "name": "x", "description": ""}
    with pytest.raises(DhcpError, match=r"Nothing was changed: .* used by another client"):
        await server.change(shell, "edit_reservation", LAB, **order, old=WEB)
    old = shell.addresses()["192.0.2.10"]
    assert (old.reserved, old.name, old.description) == (True, "web", "Rack 1")


async def test_edit_what_is_gone(shell: Shell) -> None:
    order = {"address": "192.0.2.10", "client": MAC + "1", "name": "x", "description": ""}
    with pytest.raises(DhcpError, match="no longer there"):
        old = {"address": "192.0.2.10", "client": MAC + "7"}  # another device has it now
        await server.change(shell, "edit_reservation", LAB, **order, old=old)


async def test_remove(shell: Shell) -> None:
    wanted = [
        {"address": "192.0.2.10", "reserved": True},  # from a workflow, without the device
        {"address": "192.0.2.11", "client": MAC + "2", "reserved": False},
        {"address": "192.0.2.12", "client": "", "reserved": False},
        {"address": "192.0.2.100", "client": MAC + "7", "reserved": True},
        {"address": "192.0.2.99", "client": MAC + "7", "reserved": False},
    ]
    answers = await server.change(shell, "remove", LAB, addresses=wanted)
    assert answers == [
        *({"removed": f"192.0.2.{n}"} for n in (10, 11, 12)),
        *({"gone": f"192.0.2.{n}"} for n in (100, 99)),  # or it is of another device now
    ]
    assert {k for k, a in shell.addresses().items() if a.reserved} == {"192.0.2.100"}


async def test_search_list(shell: Shell) -> None:
    wanted = ["lab.example.lan", "example.lan"]
    await server.change(shell, "edit_scope", LAB, **SAME, excluded=_ranges("20-29"), search=wanted)
    assert shell.scopes()[LAB].search == wanted
    assert shell.log == ["define 119 Byte True", "options OptionId ScopeId Value"]
    # Already so: as bytes, as Windows shows them.
    packed = ", ".join(f"'0x{b:x}'" for b in [7, *b"example", 3, *b"lan", 0])
    command = server.command(
        server.CHANGE,
        do="edit_scope",
        scope=LAB,
        **SAME,
        excluded=_ranges("20-29"),
        search=wanted[1:],
    )
    await shell.run(
        "$global:definitions[119] = [pscustomobject]@{ OptionId = 119; Type = 'Byte'; "
        "MultiValued = $true; VendorClass = '' }\n"
        f"$global:options['192.0.2.0'][119] = @({packed})\n{command}"
    )
    assert shell.log == [] and shell.scopes()[LAB].search == wanted[1:]


@pytest.mark.parametrize(
    ("kind", "now", "written"),
    [
        ("String", "'x.lan; y.lan'", ["a.lan; b.lan"]),  # as the value has them now
        ("String", "", ["a.lan, b.lan"]),
        ("String -many", "'x.lan'", ["a.lan", "b.lan"]),
        ("DWord", "", None),
    ],
)
async def test_search_list_defined_otherwise(
    shell: Shell, kind: str, now: str, written: list[str] | None
) -> None:
    """Where someone defined option 119 as text, the domains are written as text."""
    command = server.command(
        server.CHANGE, do="edit_scope", scope=LAB, **SAME, search=["a.lan", "b.lan"]
    )
    kind, _, many = kind.partition(" ")
    found = await shell.run(
        f"$global:definitions[119] = [pscustomobject]@{{ OptionId = 119; Type = '{kind}'; "
        f"MultiValued = ${bool(many)}; VendorClass = '' }}\n"
        + (f"$global:options['192.0.2.0'][119] = @({now})\n" if now else "")
        + command
        + "\n$global:options['192.0.2.0'][119] -join '|'"
    )
    if written is None:
        assert "defined as DWord" in found.stdout
    else:
        assert found.stdout.rstrip().splitlines()[-1] == "|".join(written)
        assert shell.scopes()[LAB].search == ["a.lan", "b.lan"]


@pytest.mark.parametrize(
    ("option", "value", "log"),
    [
        ("dns", ["192.0.2.55"], ["options DnsServer Force"]),
        ("dns", [], []),  # a removal is not logged
        ("domain", "lab.example.lan", ["options DnsDomain Force"]),
        ("search", ["lab.example.lan"], ["define 119 Byte True", "options OptionId Value"]),
    ],
)
async def test_server_options(shell: Shell, option: str, value: Any, log: list[str]) -> None:
    await server.change(shell, "server_option", "", option=option, **{option: value})
    answers = [json.loads(line) for line in shell.after.splitlines()]
    (found,) = [server.Options.model_validate(a["options"]) for a in answers if "options" in a]
    assert getattr(found, option) == value
    assert shell.log == log
    assert shell.scopes()[LAB].dns == ["192.0.2.53", "192.0.2.54"]  # the scopes keep theirs
