"""The DHCP server: what is read from it, and the scripts that read and change it.

Everything goes through the PowerShell module DhcpServer of the host, over WinRM. What a user
entered is only ever data for a script, as JSON in base64, and never part of its code. Only IPv4.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
from collections.abc import Iterable
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network
from itertools import pairwise
from typing import Any, NamedTuple, Protocol

from pydantic import BaseModel, field_validator

MAX_TEXT = 200  # characters of a name or description
MAX_LEASE = 1000 * 86400 - 1  # seconds; Windows takes up to 999 days and 23:59:59


class Wrong(ValueError):
    """What a user entered in a drawer, by the name of the field."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(" ".join(fields.values()))
        self.fields = fields


class DhcpError(Exception):
    """The DHCP server refused something. The message is for the user."""


class Result(Protocol):
    @property
    def stdout(self) -> str: ...
    @property
    def stderr(self) -> str: ...


class Shell(Protocol):
    async def run(self, command: str, *, timeout: float = 300) -> Result: ...


class Address(BaseModel):
    """One that is leased, reserved or both."""

    address: str
    client: str = ""  # the MAC address, or another id that the device sends
    name: str = ""  # that of the reservation, or else what the device calls itself
    description: str = ""
    state: str = ""  # Active, ActiveReservation, InactiveReservation, Offered or Declined
    reserved: bool = False
    expires: datetime | None = None

    @property
    def active(self) -> bool:
        return self.state in ("Active", "ActiveReservation")


class Range(BaseModel):
    first: str
    last: str


class Scope(BaseModel):
    id: str  # the address of its network
    mask: str
    name: str = ""
    description: str = ""
    first: str
    last: str
    active: bool = True
    lease: int = 0  # seconds; 0 is unlimited
    router: list[str] = []
    dns: list[str] = []
    domain: str = ""
    search: list[str] = []  # the DNS search list, option 119
    relation: str = ""  # the name of its failover relationship, the same on both servers
    partner: str = ""  # the other server of it, as this one calls it
    excluded: list[Range] = []  # parts of the range that are not given out
    addresses: list[Address] = []
    problem: str = ""  # why its addresses could not be read

    @field_validator("search", mode="before")
    @classmethod
    def _search(cls, value: Any) -> Any:
        """The server gives the bytes of option 119, if it is defined as bytes."""
        return search_names(value) if isinstance(value, list) else value

    @property
    def network(self) -> IPv4Network:
        return IPv4Network(f"{self.id}/{self.mask}", strict=False)

    @property
    def usage(self) -> tuple[int, int]:
        """How many addresses of the range cannot be given to a new device, and how many there
        are. Reservations count as well, also while they are not in use."""
        first, last = number(self.first), number(self.last)
        gaps = [(max(number(r.first), first), min(number(r.last), last)) for r in self.excluded]
        size = last - first + 1 - sum(max(0, b - a + 1) for a, b in gaps)
        taken = {number(a.address) for a in self.addresses}
        used = [n for n in taken if first <= n <= last and not any(a <= n <= b for a, b in gaps)]
        return len(used), size


class Options(BaseModel):
    """Those of the server, which scopes have unless they set their own."""

    router: list[str] = []
    dns: list[str] = []
    domain: str = ""
    search: list[str] = []

    @field_validator("search", mode="before")
    @classmethod
    def _search(cls, value: Any) -> Any:
        return search_names(value) if isinstance(value, list) else value


class ServerState(BaseModel):
    address: str  # of the host when it was read
    read_at: datetime
    names: list[str] = []  # what a partner can call it, also its addresses
    scopes: list[Scope]
    options: Options | None = None  # None: not read yet

    def scope(self, id: str) -> Scope | None:
        return next((s for s in self.scopes if s.id == id), None)


class Found(NamedTuple):
    names: list[str]
    scopes: list[Scope]
    options: Options | None


def number(address: str) -> int:
    return int(IPv4Address(address))


def in_order(scopes: Iterable[Scope]) -> list[Scope]:
    return sorted(scopes, key=lambda s: number(s.id))


# ------------------------------------------------------------------ what a user entered
_LEASE = re.compile(r"(?:(\d{1,3})d)?(?:(\d{1,5})h)?(?:(\d{1,7})m)?(?:(\d{1,9})s)?")
_DOMAIN = re.compile(r"[\w-]{1,63}(\.[\w-]{1,63})*")


def ip(text: str, what: str) -> str:
    """Raises ValueError with a message for the user, like all of these."""
    try:
        return str(IPv4Address(text.strip()))
    except ValueError:
        raise ValueError(f"{what} is not an IPv4 address: {text[:60] or 'it is empty'}.") from None


def ips(text: str, what: str) -> list[str]:
    return [ip(part, what) for part in text.replace(",", " ").split()]


def plain(text: str, what: str, *, required: bool = False) -> str:
    text = text.strip()
    if required and not text:
        raise ValueError(f"Enter {what}.")
    if len(text) > MAX_TEXT or not text.isprintable():
        raise ValueError(f"Use up to {MAX_TEXT} characters on one line for {what}.")
    return text


def domain_name(text: str) -> str:
    text = text.strip().removesuffix(".")
    if text and (len(text) > 253 or not _DOMAIN.fullmatch(text)):
        raise ValueError(f"{text[:60]} is not a valid DNS domain.")
    return text


def search_list(text: str) -> list[str]:
    """Domains, separated by commas or spaces."""
    found = list(dict.fromkeys(domain_name(d) for d in re.split(r"[\s,;]+", text) if d.strip()))
    if sum(len(d) + 2 for d in found) > 255:
        raise ValueError("The DNS search list is too long: it may have up to 255 bytes.")
    return found


def search_names(values: list[Any]) -> list[str]:
    """The domains in option 119: bytes as RFC 1035 has them, with pointers, or names as text."""
    texts = [str(v).strip() for v in values]
    if not all(re.fullmatch(r"0x[0-9a-fA-F]+|\d+", t) for t in texts):
        return [d for t in texts for d in re.split(r"[\s,;]+", t) if d]
    data = bytes(int(t, 0) & 0xFF for t in texts)
    found: list[str] = []
    start = 0
    while start < len(data):
        labels: list[str] = []
        at, end, jumps = start, None, 0
        while at < len(data) and data[at]:
            if data[at] >= 0xC0:  # the rest is a name earlier on
                if at + 1 >= len(data) or jumps > 20:
                    return found
                end = at + 2 if end is None else end
                at, jumps = ((data[at] & 0x3F) << 8) | data[at + 1], jumps + 1
                continue
            labels.append(data[at + 1 : at + 1 + data[at]].decode("ascii", "replace"))
            at += data[at] + 1
        start = at + 1 if end is None else end
        if labels:
            found.append(".".join(labels))
    return found


def new_network(text: str) -> IPv4Network:
    try:
        network = ipaddress.IPv4Network(text.strip())
    except ValueError:
        raise ValueError(f"{text[:60]} is not a network, such as 192.0.2.0/24.") from None
    if "/" not in text or not 8 <= network.prefixlen <= 30:
        raise ValueError("Enter the network with its size, from /8 to /30.")
    return network


def usable(address: str, network: IPv4Network, what: str) -> str:
    """One that a device in the network can have."""
    found = ip(address, what)
    if IPv4Address(found) not in network:
        raise ValueError(f"{what} {found} is not in the network {network}.")
    if IPv4Address(found) in (network.network_address, network.broadcast_address):
        raise ValueError(f"{what} {found} is reserved for the network {network} itself.")
    return found


def new_range(first: str, last: str, network: IPv4Network) -> tuple[str, str]:
    a, b = usable(first, network, "The first address"), usable(last, network, "The last address")
    if number(a) > number(b):
        raise ValueError("The first address comes after the last one.")
    return a, b


def exclusions(text: str, first: str, last: str) -> list[dict[str, str]]:
    """The parts of a range that are not given out: 192.0.2.20 - 192.0.2.29, 192.0.2.35."""
    found: list[tuple[str, str]] = []
    for part in filter(None, (p.strip() for p in re.split(r"[,;\n]", text))):
        ends = [ip(end, "An excluded address") for end in part.split("-")]
        a, b = ends[0], ends[-1]
        if len(ends) > 2 or number(a) > number(b):
            raise ValueError(f"{part[:60]} is not a range, such as 192.0.2.20 - 192.0.2.29.")
        if number(a) < number(first) or number(b) > number(last):
            raise ValueError(f"The excluded {part[:60]} is not within {first} - {last}.")
        found.append((a, b))
    found.sort(key=lambda r: number(r[0]))
    for before, after in pairwise(found):
        if number(after[0]) <= number(before[1]):
            raise ValueError(f"Two excluded ranges have {after[0]} in common.")
    return [{"first": a, "last": b} for a, b in found]


def exclusions_text(found: Iterable[Range]) -> str:
    """What exclusions() reads."""
    return ", ".join(r.first if r.first == r.last else f"{r.first} - {r.last}" for r in found)


def client_id(text: str) -> str:
    """The MAC address as Windows writes it: 00-00-5e-00-53-01. Some devices send a longer id."""
    digits = re.sub(r"[\s:.-]", "", text).lower()
    if not re.fullmatch(r"([0-9a-f]{2}){6,64}", digits):
        raise ValueError(f"{text[:60] or 'Nothing'} is not a MAC address or client ID.")
    return "-".join(digits[i : i + 2] for i in range(0, len(digits), 2))


def lease_time(text: str) -> int:
    """Such as 8d or 1d 12h, in seconds. 0 is unlimited."""
    text = re.sub(r"\s", "", text).lower()
    if text == "unlimited":
        return 0
    found = _LEASE.fullmatch(text) if text.isascii() else None
    parts = [int(n or 0) for n in found.groups()] if found else [0]
    seconds = sum(n * size for n, size in zip(parts, (86400, 3600, 60, 1), strict=False))
    if not 60 <= seconds <= MAX_LEASE:
        raise ValueError("Enter a lease time such as 8d, 12h or 1d 12h, or unlimited.")
    return seconds


def lease_text(seconds: int) -> str:
    """What lease_time() reads."""
    if not seconds:
        return "unlimited"
    parts = []
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
        count, seconds = divmod(seconds, size)
        if count:
            parts.append(f"{count}{unit}")
    return " ".join(parts)


# ------------------------------------------------------------------ failover partners
def _settings(scope: Scope) -> dict[str, Any]:
    """What the script edit_scope sets."""
    given = {
        *("name", "description", "first", "last", "router", "dns", "domain", "search"),
        *("lease", "excluded"),
    }
    found = scope.model_dump(include=given)
    found["excluded"].sort(key=lambda r: number(r["first"]))
    return found


def _reserved(scope: Scope) -> dict[tuple[str, str], Address]:
    """By address and device."""
    return {
        (a.address, re.sub(r"[^0-9a-f]", "", a.client.lower())): a
        for a in scope.addresses
        if a.reserved
    }


_LABELS = {
    "name": "name",
    "description": "description",
    "first": "range",
    "last": "range",
    "excluded": "excluded addresses",
    "router": "router",
    "dns": "DNS servers",
    "domain": "DNS domain",
    "search": "DNS search list",
    "lease": "lease time",
}


def differences(one: Scope, other: Scope) -> list[str]:
    """What is not the same in the scope on two servers, for the user. Leases are left out:
    the servers share those by themselves."""
    if one.problem or other.problem:
        return []  # not known
    a, b = _settings(one), _settings(other)
    found = list(dict.fromkeys(text for key, text in _LABELS.items() if a[key] != b[key]))
    if one.active != other.active:
        found.append("whether it is active")
    x, y = _reserved(one), _reserved(other)
    wrong = {k[0] for k in x.keys() ^ y.keys()}
    wrong |= {k[0] for k in x.keys() & y.keys() if _texts(x[k]) != _texts(y[k])}
    if wrong:
        found.append(f"{len(wrong)} {'reservation' if len(wrong) == 1 else 'reservations'}")
    return found


def _texts(a: Address) -> tuple[str, str]:
    return a.name, a.description


def to_copy(source: Scope, target: Scope) -> list[tuple[str, dict[str, Any]]]:
    """The changes, in order, that make the scope ``target`` the same as ``source``."""
    orders: list[tuple[str, dict[str, Any]]] = []
    if target.active and not source.active:
        orders.append(("disable_scope", {}))
    if _settings(source) != _settings(target):
        orders.append(("edit_scope", _settings(source)))
    wanted, there = _reserved(source), _reserved(target)
    # First these: an address or a device can only have one.
    if extra := [there[k] for k in there if k not in wanted]:
        gone = [{"address": a.address, "client": a.client, "reserved": True} for a in extra]
        orders.append(("remove", {"addresses": gone}))
    for key, a in wanted.items():
        order: dict[str, Any] = {
            "address": a.address,
            "client": a.client,
            "name": a.name,
            "description": a.description,
        }
        if key not in there:
            orders.append(("add_reservation", order))
        elif _texts(a) != _texts(there[key]):
            old = {"address": a.address, "client": there[key].client}
            orders.append(("edit_reservation", {**order, "old": old}))
    if source.active and not target.active:
        orders.append(("enable_scope", {}))
    return orders


# ------------------------------------------------------------------ scripts, for PowerShell 5.1
_START = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ConfirmPreference = 'None'
$asked = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($given)) | ConvertFrom-Json
# Otherwise some arrays become {"value": [...], "Count": n}.
Remove-TypeData System.Array -ErrorAction SilentlyContinue

function Write-Answer($answer) { ConvertTo-Json -InputObject $answer -Compress -Depth 6 }

# In seconds. 0 is unlimited, for which Windows has more than one very long time.
function Get-Seconds($time) {
    if ($null -eq $time -or $time.TotalDays -gt 3650) { return [int64]0 }
    return [int64]$time.TotalSeconds
}

# Without a scope, those of the server.
function Get-Option($scope, $id) {
    $at = @{}; if ($scope) { $at.ScopeId = $scope }
    foreach ($o in @(Get-DhcpServerv4OptionValue @at)) {
        if ($o.OptionId -eq $id) { foreach ($v in $o.Value) { "$v" } }
    }
}
"""

READ = r"""
try {
    if (-not (Get-Module -ListAvailable DhcpServer)) {
        throw 'The DHCP Server role, or its PowerShell module DhcpServer, is not installed on this host.'
    }
    # What its failover partner may call it.
    $me = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties()
    [object[]]$names = @(
        $me.HostName
        if ($me.DomainName) { "$($me.HostName).$($me.DomainName)" }
        foreach ($card in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            foreach ($a in $card.GetIPProperties().UnicastAddresses) {
                $a = "$($a.Address)"
                if ($a -match '^[\d.]+$' -and $a -notmatch '^(127|169\.254)\.') { $a }
            }
        }
    )
    Write-Answer @{ names = $names }
    try {
        $server = @{}
        foreach ($o in @(Get-DhcpServerv4OptionValue)) { if ($o) { $server[[int]$o.OptionId] = @(foreach ($v in $o.Value) { "$v" }) } }
        Write-Answer @{ options = [ordered]@{ router = @($server[3] | Where-Object { $_ }); dns = @($server[6] | Where-Object { $_ }); domain = "$($server[15])"; search = @($server[119] | Where-Object { $_ }) } }
    } catch { }  # it only shows them
    $partners = @{}
    try {
        foreach ($f in @(Get-DhcpServerv4Failover)) {
            foreach ($id in $f.ScopeId) { $partners["$id"] = $f }
        }
    } catch { }  # it only adds a note
    foreach ($s in @(Get-DhcpServerv4Scope)) {
        $id = "$($s.ScopeId)"
        if ($asked.scopes -and $asked.scopes -notcontains $id) { continue }
        $problem = ''
        [object[]]$excluded = @(); [object[]]$addresses = @()
        [object[]]$router = @(); [object[]]$dns = @(); $domain = ''; [object[]]$search = @()
        try {
            [object[]]$router = @(Get-Option $id 3)
            [object[]]$dns = @(Get-Option $id 6)
            $domain = "$(Get-Option $id 15)"
            [object[]]$search = @(Get-Option $id 119)
            [object[]]$excluded = @(foreach ($r in @(Get-DhcpServerv4ExclusionRange -ScopeId $id)) {
                if ($r) { [ordered]@{ first = "$($r.StartRange)"; last = "$($r.EndRange)" } }
            })
            $found = [ordered]@{}
            foreach ($l in @(Get-DhcpServerv4Lease -ScopeId $id -AllLeases)) {
                if (-not $l -or $l.AddressState -like '*Expired*') { continue }
                $expires = $null
                if ($l.LeaseExpiryTime) { $expires = ([datetime]$l.LeaseExpiryTime).ToUniversalTime().ToString('o') }
                $found["$($l.IPAddress)"] = [ordered]@{
                    address = "$($l.IPAddress)"; client = "$($l.ClientId)"; name = "$($l.HostName)"
                    description = "$($l.Description)"; state = "$($l.AddressState)"; reserved = $false; expires = $expires
                }
            }
            foreach ($r in @(Get-DhcpServerv4Reservation -ScopeId $id)) {
                if (-not $r) { continue }
                $address = "$($r.IPAddress)"
                if (-not $found.Contains($address)) {
                    $found[$address] = [ordered]@{ address = $address; name = ''; state = 'InactiveReservation'; expires = $null }
                }
                $a = $found[$address]
                $a.reserved = $true; $a.client = "$($r.ClientId)"; $a.description = "$($r.Description)"
                if ($r.Name) { $a.name = "$($r.Name)" }
            }
            [object[]]$addresses = @($found.Values)
        } catch { $problem = $_.Exception.Message }
        Write-Answer ([ordered]@{ scope = [ordered]@{
            id = $id; mask = "$($s.SubnetMask)"; name = "$($s.Name)"; description = "$($s.Description)"
            first = "$($s.StartRange)"; last = "$($s.EndRange)"; active = "$($s.State)" -eq 'Active'
            lease = Get-Seconds $s.LeaseDuration; router = $router; dns = $dns; domain = $domain; search = $search
            relation = "$($partners[$id].Name)"; partner = "$($partners[$id].PartnerServer)"; excluded = $excluded; addresses = $addresses; problem = $problem
        } })
    }
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""  # noqa: E501

CHANGE = r"""
$scope = $asked.scope
$at = @{}; if ($scope) { $at.ScopeId = $scope }  # else the server itself

function Get-Time($seconds) {
    if ($seconds) { [timespan]::FromSeconds($seconds) } else { [timespan]::MaxValue }
}

function Test-Client($one, $other) {
    return ("$one" -replace '[^0-9a-fA-F]') -eq ("$other" -replace '[^0-9a-fA-F]')
}

# Without the client in $wanted, any reservation of the address is the one.
function Find-Reservation($wanted) {
    foreach ($r in @(Get-DhcpServerv4Reservation -ScopeId $scope)) {
        if (-not $r -or "$($r.IPAddress)" -ne $wanted.address) { continue }
        if (-not $wanted.client -or (Test-Client $r.ClientId $wanted.client)) { return $r }
    }
}

function Find-Lease($wanted) {
    foreach ($l in @(Get-DhcpServerv4Lease -ScopeId $scope -AllLeases)) {
        if (-not $l -or "$($l.IPAddress)" -ne $wanted.address -or $l.AddressState -like '*Reservation*') { continue }
        if (Test-Client $l.ClientId $wanted.client) { return $l }
    }
}

function Set-Options {
    $new = @{}
    foreach ($o in @{ id = 3; to = 'Router'; value = $asked.router }, @{ id = 6; to = 'DnsServer'; value = $asked.dns },
                   @{ id = 15; to = 'DnsDomain'; value = $asked.domain }) {
        [string[]]$now = @(Get-Option $scope $o.id)
        [string[]]$wanted = @($o.value | Where-Object { $_ })
        if (($now -join ' ') -eq ($wanted -join ' ')) { continue }
        if ($wanted.Count) { $new[$o.to] = $o.value } else { Remove-DhcpServerv4OptionValue -ScopeId $scope -OptionId $o.id }
    }
    # Force: else it refuses a DNS server that does not answer right now.
    if ($new.Count) { Set-DhcpServerv4OptionValue -ScopeId $scope @new -Force }
    Set-Search
}

# Option 119 as RFC 3397 has it: each domain as its labels, each with its length before it. Where
# the server has defined it as String, the names as text, in the way that the value has them now.
function Set-Search {
    [string[]]$names = @($asked.search | Where-Object { $_ })
    [string[]]$now = @(Get-Option $scope 119)
    $known = @(Get-DhcpServerv4OptionDefinition -All | Where-Object { $_.OptionId -eq 119 -and -not $_.VendorClass })
    $type = if ($known) { "$($known[0].Type)" } else { 'Byte' }
    if ($type -eq 'String') {
        if ($known[0].MultiValued) { [string[]]$wanted = $names }
        else {
            $between = if ("$now" -match '\S([\s,;]+)\S') { $Matches[1] } else { ', ' }
            [string[]]$wanted = @(if ($names) { $names -join $between })
        }
    } elseif ($type -eq 'Byte' -and (-not $known -or $known[0].MultiValued)) {
        [string[]]$wanted = @(foreach ($d in $names) {
            foreach ($label in "$d".Split('.')) { $label.Length; [Text.Encoding]::ASCII.GetBytes($label) }
            0
        })
        $now = @(foreach ($v in $now) { if ($v -match '^(0x[0-9a-f]+|\d+)$') { [int]$v } else { -1 } })
    } else {
        throw "Option 119 is defined as $type on this server. For a DNS search list it has to be several Byte values, or String."
    }
    if (($now -join ' ') -ceq ($wanted -join ' ')) { return }
    if (-not $wanted.Count) { Remove-DhcpServerv4OptionValue @at -OptionId 119; return }
    if (-not $known) {
        Add-DhcpServerv4OptionDefinition -OptionId 119 -Name 'Domain Search List' -Type Byte -MultiValued -Description 'DNS search list (RFC 3397)'
    }
    Set-DhcpServerv4OptionValue @at -OptionId 119 -Value $wanted
}

function Set-ServerOption($id, $to, $value) {
    [string[]]$now = @(Get-Option $null $id)
    [string[]]$wanted = @($value | Where-Object { $_ })
    if (($now -join ' ') -eq ($wanted -join ' ')) { return }
    if ($wanted.Count) { $new = @{ $to = $value }; Set-DhcpServerv4OptionValue @new -Force }
    else { Remove-DhcpServerv4OptionValue -OptionId $id }
}

# All of them as text, such as 192.0.2.20-192.0.2.29.
function Get-Exclusions {
    foreach ($r in @(Get-DhcpServerv4ExclusionRange -ScopeId $scope)) { if ($r) { "$($r.StartRange)-$($r.EndRange)" } }
}

function Add-Exclusion($text) {
    $first, $last = $text -split '-'
    Add-DhcpServerv4ExclusionRange -ScopeId $scope -StartRange $first -EndRange $last
}

# Also the range, which has to have room for them.
function Set-Exclusions($range) {
    [string[]]$now = @(Get-Exclusions)
    [string[]]$wanted = @($asked.excluded | Where-Object { $_ } | ForEach-Object { "$($_.first)-$($_.last)" })
    $removed = @()
    try {
        foreach ($old in $now) {
            if ($wanted -contains $old) { continue }
            $first, $last = $old -split '-'
            Remove-DhcpServerv4ExclusionRange -ScopeId $scope -StartRange $first -EndRange $last
            $removed += $old
        }
        if ($range) { Set-DhcpServerv4Scope -ScopeId $scope @range }
        foreach ($new in $wanted) { if ($now -notcontains $new) { Add-Exclusion $new } }
    } catch {
        $why = $_.Exception.Message
        # Else the server would give out addresses that it should not.
        foreach ($old in $removed) { try { Add-Exclusion $old } catch { } }
        throw $why
    }
}

try {
    switch ($asked.do) {
        'add_scope' {
            # Not active until it has its options, so that no device gets only half of them.
            $new = @{ Name = $asked.name; SubnetMask = $asked.mask; StartRange = $asked.first; EndRange = $asked.last }
            if ($asked.description) { $new.Description = $asked.description }
            Add-DhcpServerv4Scope @new -LeaseDuration (Get-Time $asked.lease) -State InActive
            try {
                Set-Options
                Set-Exclusions
                if ($asked.active) { Set-DhcpServerv4Scope -ScopeId $scope -State Active }
            } catch { throw "The scope was added, but is not active yet: $($_.Exception.Message)" }
        }
        'edit_scope' {
            $now = Get-DhcpServerv4Scope -ScopeId $scope
            $range = $null
            if ("$($now.StartRange)" -ne $asked.first -or "$($now.EndRange)" -ne $asked.last) {
                $range = @{ StartRange = $asked.first; EndRange = $asked.last }
            }
            Set-Exclusions $range
            $new = @{}
            if ("$($now.Name)" -cne $asked.name) { $new.Name = $asked.name }
            if ("$($now.Description)" -cne $asked.description) { $new.Description = $asked.description }
            if ((Get-Seconds $now.LeaseDuration) -ne $asked.lease) { $new.LeaseDuration = Get-Time $asked.lease }
            if ($new.Count) { Set-DhcpServerv4Scope -ScopeId $scope @new }
            Set-Options
        }
        'server_option' {
            switch ($asked.option) {
                'dns' { Set-ServerOption 6 'DnsServer' $asked.dns }
                'domain' { Set-ServerOption 15 'DnsDomain' $asked.domain }
                'search' { Set-Search }
                default { throw "Majakka does not change the option $($asked.option)." }
            }
        }
        'enable_scope' { Set-DhcpServerv4Scope -ScopeId $scope -State Active }
        'disable_scope' { Set-DhcpServerv4Scope -ScopeId $scope -State InActive }
        'remove_scope' { Remove-DhcpServerv4Scope -ScopeId $scope -Force }
        'add_reservation' {
            $new = @{ IPAddress = $asked.address; ClientId = $asked.client; Name = $asked.name }
            if ($asked.description) { $new.Description = $asked.description }
            Add-DhcpServerv4Reservation -ScopeId $scope @new
        }
        'edit_reservation' {
            $old = Find-Reservation $asked.old
            if (-not $old) { throw 'This reservation is no longer there. It was changed or removed elsewhere.' }
            $new = @{ IPAddress = $asked.address; ClientId = $asked.client; Name = $asked.name }
            if ("$($old.Description)" -cne $asked.description) { $new.Description = $asked.description }
            if ($asked.address -eq $asked.old.address) {
                Set-DhcpServerv4Reservation @new
            } else {
                # The address cannot be changed, and a device can only have one reservation in a scope.
                if ($old.Type) { $new.Type = "$($old.Type)" }
                if ($asked.description) { $new.Description = $asked.description } else { $new.Remove('Description') }
                Remove-DhcpServerv4Reservation -IPAddress $asked.old.address
                try { Add-DhcpServerv4Reservation -ScopeId $scope @new }
                catch {
                    $why = $_.Exception.Message
                    $back = @{ IPAddress = $asked.old.address; ClientId = "$($old.ClientId)"; Name = "$($old.Name)" }
                    if ($old.Description) { $back.Description = "$($old.Description)" }
                    if ($old.Type) { $back.Type = "$($old.Type)" }
                    try { Add-DhcpServerv4Reservation -ScopeId $scope @back }
                    catch { throw "The old reservation is gone, and the new one was refused: $why" }
                    throw "Nothing was changed: $why"
                }
            }
        }
        'remove' {
            foreach ($wanted in $asked.addresses) {
                $what = $wanted.address
                try {
                    if ($wanted.reserved) {
                        if (-not (Find-Reservation $wanted)) { Write-Answer @{ gone = $what }; continue }
                        Remove-DhcpServerv4Reservation -IPAddress $what
                    } else {
                        if (-not (Find-Lease $wanted)) { Write-Answer @{ gone = $what }; continue }
                        Remove-DhcpServerv4Lease -IPAddress $what
                    }
                    Write-Answer @{ removed = $what }
                } catch { Write-Answer @{ kept = $what; reason = $_.Exception.Message } }
            }
        }
        default { throw 'Majakka asked for something unknown.' }
    }
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""  # noqa: E501


def command(script: str, **given: Any) -> str:
    data = base64.b64encode(json.dumps(given).encode()).decode()
    return f"$given = '{data}'\n{_START}{script}"


async def _run(shell: Shell, script: str, timeout: float, **given: Any) -> list[dict[str, Any]]:
    result = await shell.run(command(script, **given), timeout=timeout)
    answers: list[dict[str, Any]] = []
    for line in result.stdout.split("\n"):  # not splitlines(): a text can have other line ends
        if line.startswith("{"):
            answers.append(json.loads(line))
    if not answers or not {"done", "error"} & answers[-1].keys():
        reason = result.stderr.strip()[:300]
        raise DhcpError(f"PowerShell did not finish{f': {reason}' if reason else '.'}")
    if "error" in answers[-1]:
        raise DhcpError(str(answers[-1]["error"]).strip()[:500])
    return answers[:-1]


async def read(shell: Shell, scopes: Iterable[str] = ()) -> Found:
    """These scopes, or else all, and the names of the server."""
    found = await _run(shell, READ, 240, scopes=list(scopes))
    names = [str(name) for a in found for name in a.get("names", ())]
    options = next((Options.model_validate(a["options"]) for a in found if "options" in a), None)
    shown = in_order(Scope.model_validate(a["scope"]) for a in found if "scope" in a)
    return Found(names, shown, options)


async def change(shell: Shell, do: str, scope: str, **given: Any) -> list[dict[str, Any]]:
    """What it says about each address, for "remove": removed, gone (it already was) or kept."""
    return await _run(shell, CHANGE, 240, do=do, scope=scope, **given)
