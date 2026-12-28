"""The DNS server: what is read from it, and the scripts that read and change it.

Everything goes through the PowerShell module DnsServer of the host, over WinRM. What a user
entered is only ever data for a script, as JSON in base64, and never part of its code.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel

# The types that can be added and changed. Others are shown, and can be removed, except SOA.
TYPES = ("A", "AAAA", "CNAME", "MX", "NS", "PTR", "SRV", "TXT")
MAX_TTL = 2**31 - 1  # seconds
MAX_VALUE = 2000  # characters
PLAIN_TYPES = ("A", "PTR")  # what is left if those of the system are hidden
# Of Active Directory, in lower case, next to those that start with "_".
SYSTEM_NAMES = ("domaindnszones", "forestdnszones")
Identity = tuple[str, str, str, str]  # zone, name, type and value, see identity()


class DnsError(Exception):
    """The DNS server refused something. The message is for the user."""


class Result(Protocol):
    @property
    def stdout(self) -> str: ...
    @property
    def stderr(self) -> str: ...


class Shell(Protocol):
    async def run(self, command: str, *, timeout: float = 300) -> Result: ...


class Entry(BaseModel):
    name: str  # within the zone; "@" is the zone itself
    type: str
    value: str
    ttl: int  # seconds
    dynamic: bool = False  # registered by the machine itself

    @property
    def removable(self) -> bool:
        return self.type != "SOA"

    @property
    def editable(self) -> bool:
        """What Majakka can enter again without a loss."""
        value = self.value
        fits = value.isprintable() and value == value.strip() and len(value) <= MAX_VALUE
        return self.type in TYPES and fits


class Zone(BaseModel):
    name: str
    kind: str  # Primary, Secondary, Stub or Forwarder
    integrated: bool = False  # kept in Active Directory
    scope: str = ""  # which DNS servers have it then: Domain, Forest, Legacy or Custom
    updates: str = ""  # dynamic ones: None, Secure or NonsecureAndSecure
    read_only: bool = False
    entries: list[Entry] = []
    problem: str = ""  # why its entries could not be read

    @property
    def reverse(self) -> bool:
        return self.name.casefold().endswith(".arpa")

    @property
    def has_entries(self) -> bool:
        return self.kind in ("Primary", "Secondary")

    @property
    def pingable(self) -> bool:
        """It can have A entries."""
        return self.has_entries and not self.reverse

    @property
    def editable(self) -> bool:
        return self.kind == "Primary" and not self.read_only


class Wrong(ValueError):
    """What a user entered in a drawer, by the name of the field."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(" ".join(fields.values()))
        self.fields = fields


def _is_system(label: str) -> bool:
    return label.startswith("_") or label.casefold() in SYSTEM_NAMES


def is_system_zone(zone: Zone) -> bool:
    """Such as _msdcs.example.lan."""
    return _is_system(zone.name.split(".")[0])


def is_system_entry(e: Entry) -> bool:
    """Of another type than people usually look for, or in a folder such as _tcp of the zone."""
    return e.type not in PLAIN_TYPES or any(map(_is_system, e.name.split(".")))


class ServerState(BaseModel):
    address: str  # of the host when it was read
    read_at: datetime
    zones: list[Zone]

    def zone(self, name: str) -> Zone | None:
        return next((z for z in self.zones if z.name.casefold() == name.casefold()), None)


def in_order(zones: Iterable[Zone]) -> list[Zone]:
    """By name, those for addresses last."""
    return sorted(zones, key=lambda z: (z.reverse, z.name.casefold()))


def identity(zone: str, name: str, type: str, value: str) -> Identity:
    """What tells an entry from all others of a server. Case and a dot at the end don't count."""
    if type != "TXT":
        value = value.casefold().rstrip(".")
    return zone.casefold(), name.casefold(), type, value


def entry_id(of: Identity) -> str:
    return hashlib.sha256("\0".join(of).encode()).hexdigest()[:20]


# ------------------------------------------------------------------ what a user entered
_LABEL = re.compile(r"[\w/-]{1,63}")


def _labels(text: str, what: str) -> str:
    """A name without the dot at the end. Raises ValueError with a message for the user."""
    text = text.strip().removesuffix(".")
    if len(text) > 253 or not all(_LABEL.fullmatch(part) for part in text.split(".")):
        raise ValueError(f"{what} is not a valid DNS name: {text[:60] or 'it is empty'}.")
    return text


def new_zone(text: str) -> str:
    """The name of a zone. A network, such as 192.0.2.0/24, stands for its reverse zone."""
    text = text.strip()
    if "/" not in text:
        return _labels(text, "The zone")
    try:
        network = ipaddress.ip_network(text)
    except ValueError:
        raise ValueError(f"{text[:60]} is not a network, such as 192.0.2.0/24.") from None
    bits = 8 if network.version == 4 else 4  # for each part of the name
    if not network.prefixlen or network.prefixlen % bits:
        sizes = "/8, /16 or /24" if bits == 8 else "a multiple of 4, such as /64"
        raise ValueError(f"The size of the network for a reverse zone is {sizes}.")
    if network.prefixlen == network.max_prefixlen:
        raise ValueError("Enter a network, and not a single address.")
    parts = network.network_address.reverse_pointer.split(".")
    return ".".join(parts[(network.max_prefixlen - network.prefixlen) // bits :])


def entry_name(text: str, zone: str) -> str:
    """The name within the zone, also if the full name was entered."""
    text = text.strip().removesuffix(".")
    if text in ("", "@") or text.casefold() == zone.casefold():
        return "@"
    if text.casefold().endswith(f".{zone.casefold()}"):
        text = text[: -len(zone) - 1]
    if text == "*":
        return text
    return ("*." if text.startswith("*.") else "") + _labels(text.removeprefix("*."), "The name")


def _host(text: str, zone: str) -> str:
    """The full name of another machine, with the dot at the end."""
    name = _labels(text, "The value")
    if text.strip().endswith(".") or "." in name:
        return f"{name}."
    if zone.casefold().endswith(".arpa"):
        raise ValueError(f"Enter the full name, such as {name}.example.lan.")
    return f"{name}.{zone}."


def _numbers(parts: list[str], names: str) -> list[int]:
    if not all(p.isascii() and p.isdecimal() and int(p) < 65536 for p in parts):
        raise ValueError(f"The {names} must be numbers from 0 to 65535.")
    return [int(p) for p in parts]


def entry_value(type: str, text: str, zone: str) -> tuple[str, dict[str, str | int]]:
    """The value as Majakka shows it, and its parts as the module DnsServer calls them.
    Raises ValueError with a message for the user."""
    text = text.strip()
    if type in ("A", "AAAA"):
        version = 4 if type == "A" else 6
        try:
            address = ipaddress.IPv4Address(text) if version == 4 else ipaddress.IPv6Address(text)
        except ValueError:
            raise ValueError(f"{text[:60]} is not an IPv{version} address.") from None
        if "%" in text:
            raise ValueError("The address cannot have a zone, such as %eth0.")
        return str(address), {f"IPv{version}Address": str(address)}
    if type in ("CNAME", "NS", "PTR"):
        field = {"CNAME": "HostNameAlias", "NS": "NameServer", "PTR": "PtrDomainName"}[type]
        name = _host(text, zone)
        return name, {field: name}
    if type == "MX":
        parts = text.split()
        if len(parts) != 2:
            raise ValueError("Enter the priority and the mail server, such as 10 mail.example.lan.")
        (preference,), name = _numbers(parts[:1], "priority"), _host(parts[1], zone)
        return f"{preference} {name}", {"Preference": preference, "MailExchange": name}
    if type == "SRV":
        parts = text.split()
        if len(parts) != 4:
            raise ValueError(
                "Enter the priority, weight, port and server, such as 0 100 389 dc1.example.lan."
            )
        priority, weight, port = _numbers(parts[:3], "priority, weight and port")
        name = _host(parts[3], zone)
        fields: dict[str, str | int] = {
            "Priority": priority,
            "Weight": weight,
            "Port": port,
            "DomainName": name,
        }
        return f"{priority} {weight} {port} {name}", fields
    if type == "TXT":
        if not text or not text.isprintable():
            raise ValueError("Enter a text on one line.")
        return text, {"DescriptiveText": text}
    raise ValueError(f"Majakka cannot add or change entries of the type {type[:20]}.")


# ------------------------------------------------------------------ scripts, for PowerShell 5.1
_START = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$ConfirmPreference = 'None'
$asked = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($given)) | ConvertFrom-Json
# Otherwise some arrays become {"value": [...], "Count": n}.
Remove-TypeData System.Array -ErrorAction SilentlyContinue

function Write-Answer($answer) { ConvertTo-Json -InputObject $answer -Compress -Depth 5 }

function Get-EntryValue($entry) {
    $d = $entry.RecordData
    switch ($entry.RecordType) {
        'A'     { return "$($d.IPv4Address)" }
        'AAAA'  { return "$($d.IPv6Address)" }
        'CNAME' { return "$($d.HostNameAlias)" }
        'NS'    { return "$($d.NameServer)" }
        'PTR'   { return "$($d.PtrDomainName)" }
        'MX'    { return "$($d.Preference) $($d.MailExchange)" }
        'SRV'   { return "$($d.Priority) $($d.Weight) $($d.Port) $($d.DomainName)" }
        'TXT'   { return "$($d.DescriptiveText)" }
        'SOA'   { return "$($d.PrimaryServer) $($d.ResponsiblePerson) $($d.SerialNumber)" }
    }
    $parts = foreach ($p in $d.CimInstanceProperties) { if ($null -ne $p.Value) { "$($p.Value)" } }
    return "$parts"
}
"""

READ = r"""
try {
    if (-not (Get-Module -ListAvailable DnsServer)) {
        throw 'The DNS Server role, or its PowerShell module DnsServer, is not installed on this host.'
    }
    foreach ($z in @(Get-DnsServerZone)) {
        if ($z.IsAutoCreated -or $z.ZoneName -eq 'TrustAnchors') { continue }
        if ($asked.zones -and $asked.zones -notcontains $z.ZoneName) { continue }
        $problem = ''
        [object[]]$entries = @()
        if ($z.ZoneType -eq 'Primary' -or $z.ZoneType -eq 'Secondary') {
            try {
                [object[]]$entries = @(foreach ($r in Get-DnsServerResourceRecord -ZoneName $z.ZoneName) {
                    [ordered]@{
                        name = "$($r.HostName)"; type = "$($r.RecordType)".ToUpperInvariant()
                        value = Get-EntryValue $r; ttl = [int64]$r.TimeToLive.TotalSeconds
                        dynamic = $null -ne $r.Timestamp
                    }
                })
            } catch { $problem = $_.Exception.Message }
        }
        Write-Answer ([ordered]@{ zone = [ordered]@{
            name = "$($z.ZoneName)"; kind = "$($z.ZoneType)"; integrated = [bool]$z.IsDsIntegrated
            scope = "$($z.ReplicationScope)"; updates = "$($z.DynamicUpdate)"
            read_only = [bool]$z.IsReadOnly; entries = $entries; problem = $problem
        } })
    }
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""  # noqa: E501

CHANGE = r"""
function Test-Entry($entry, $wanted) {
    if ($entry.HostName -ne $wanted.name -or $entry.RecordType -ne $wanted.type) { return $false }
    $value = Get-EntryValue $entry
    if ($wanted.type -in 'A', 'AAAA') { return ([ipaddress]$value).Equals([ipaddress]$wanted.value) }
    if ($wanted.type -eq 'TXT') { return $value -ceq $wanted.value }
    return $value.TrimEnd('.') -eq $wanted.value.TrimEnd('.')
}

function Find-Entry($wanted) {
    $by = @{ ZoneName = $asked.zone; RRType = $wanted.type }
    foreach ($more in @{ Name = $wanted.name }, @{}) {
        # The first is quick. It fails if there is nothing with that name.
        try { $all = @(Get-DnsServerResourceRecord @by @more) } catch { if (-not $more.Count) { throw }; continue }
        foreach ($entry in $all) { if (Test-Entry $entry $wanted) { return $entry } }
    }
}

function Add-Entry {
    $new = @{ ZoneName = $asked.zone; Name = $asked.name }
    $new[$asked.type] = $true
    foreach ($p in $asked.fields.PSObject.Properties) { $new[$p.Name] = $p.Value }
    if ($null -ne $asked.ttl) { $new.TimeToLive = [timespan]::FromSeconds($asked.ttl) }
    Add-DnsServerResourceRecord @new
}

try {
    switch ($asked.do) {
        'add' { Add-Entry }
        'edit' {
            $old = Find-Entry $asked.old
            if (-not $old) { throw 'This entry is no longer there. It was changed or removed elsewhere.' }
            if ($asked.name -ne $asked.old.name) {
                # A name cannot be changed. First the new one, so that nothing is lost.
                Add-Entry
                try { Remove-DnsServerResourceRecord -ZoneName $asked.zone -InputObject $old -Force }
                catch { throw "The new entry was added, but the old one is still there: $($_.Exception.Message)" }
            } else {
                $new = Find-Entry $asked.old  # another object, to change
                foreach ($p in $asked.fields.PSObject.Properties) {
                    $new.RecordData.($p.Name) = switch -Wildcard ($p.Name) {
                        'IPv?Address' { [ipaddress]$p.Value }
                        default { if ($p.Value -is [string]) { $p.Value } else { [uint16]$p.Value } }
                    }
                }
                $new.TimeToLive = [timespan]::FromSeconds($asked.ttl)
                Set-DnsServerResourceRecord -ZoneName $asked.zone -OldInputObject $old -NewInputObject $new
            }
        }
        'remove' {
            foreach ($wanted in $asked.entries) {
                $what = "$($wanted.name) $($wanted.type) $($wanted.value)"
                try {
                    $entry = Find-Entry $wanted
                    if (-not $entry) { throw 'it is no longer there.' }
                    Remove-DnsServerResourceRecord -ZoneName $asked.zone -InputObject $entry -Force
                    Write-Answer @{ removed = $what }
                } catch { Write-Answer @{ kept = $what; reason = $_.Exception.Message } }
            }
        }
        'add_zone' {
            Add-DnsServerPrimaryZone -Name $asked.zone -ReplicationScope $asked.scope -DynamicUpdate $asked.updates
        }
        'edit_zone' {
            # Each in a call of its own: the cmdlet does not take them together.
            if ($asked.updates) { Set-DnsServerPrimaryZone -Name $asked.zone -DynamicUpdate $asked.updates }
            if ($asked.scope) {
                try { Set-DnsServerPrimaryZone -Name $asked.zone -ReplicationScope $asked.scope }
                catch {
                    if (-not $asked.updates) { throw }
                    throw "The dynamic updates were changed, but not where it is replicated to: $($_.Exception.Message)"
                }
            }
        }
        'remove_zone' { Remove-DnsServerZone -Name $asked.zone -Force }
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
        raise DnsError(f"PowerShell did not finish{f': {reason}' if reason else '.'}")
    if "error" in answers[-1]:
        raise DnsError(str(answers[-1]["error"]).strip()[:500])
    return answers[:-1]


async def read(shell: Shell, zones: Iterable[str] = ()) -> list[Zone]:
    """These zones, or else all, by name."""
    found = await _run(shell, READ, 240, zones=list(zones))
    return in_order(Zone.model_validate(a["zone"]) for a in found)


async def change(shell: Shell, do: str, zone: str, **given: Any) -> list[dict[str, Any]]:
    """What it says about each entry, for "remove"."""
    return await _run(shell, CHANGE, 240, do=do, zone=zone, **given)
