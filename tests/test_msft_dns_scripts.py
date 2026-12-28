"""The scripts of the Windows DNS plugin in a real PowerShell, with functions in place of the
cmdlets of the module DnsServer. Their parameters are those of the real ones. Skipped without
PowerShell. Nothing here contacts a DNS server."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from majakka.plugins.msft_dns import server
from majakka.plugins.msft_dns.server import DnsError, Zone, entry_value

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
pytestmark = pytest.mark.skipif(not POWERSHELL, reason="no PowerShell here")

CMDLETS = r"""
function New-Fake($name, $type, $data, $ttl = 3600, $stamp = $null) {
    [pscustomobject]@{
        HostName = $name; RecordType = $type; RecordData = [pscustomobject]$data
        TimeToLive = [timespan]::FromSeconds($ttl); Timestamp = $stamp
    }
}
function Copy-Fake($r) {
    $data = @{}
    foreach ($p in $r.RecordData.PSObject.Properties) { $data[$p.Name] = $p.Value }
    New-Fake $r.HostName $r.RecordType $data $r.TimeToLive.TotalSeconds $r.Timestamp
}
function New-FakeZone($name, $type = 'Primary', $integrated = $false, $auto = $false) {
    [pscustomobject]@{
        ZoneName = $name; ZoneType = $type; IsDsIntegrated = $integrated; IsAutoCreated = $auto
        IsReadOnly = $false; DynamicUpdate = 'Secure'; ReplicationScope = $(if ($integrated) { 'Domain' })
    }
}
$global:zones = [Collections.ArrayList]@(
    (New-FakeZone 'example.lan' 'Primary' $true), (New-FakeZone 'one.lan'), (New-FakeZone 'empty.lan'),
    (New-FakeZone 'broken.lan'), (New-FakeZone 'other.lan' 'Forwarder'),
    (New-FakeZone '0.in-addr.arpa' 'Primary' $false $true), (New-FakeZone 'TrustAnchors')
)
$global:records = @{
    'example.lan' = [Collections.ArrayList]@(
        (New-Fake '@' 'SOA' @{ PrimaryServer = 'dc1.example.lan.'; ResponsiblePerson = 'admin.'; SerialNumber = 7 }),
        (New-Fake 'web' 'A' @{ IPv4Address = [ipaddress]'192.0.2.10' }),
        (New-Fake 'web' 'A' @{ IPv4Address = [ipaddress]'192.0.2.11' } 600 (Get-Date)),
        (New-Fake 'web' 'AAAA' @{ IPv6Address = [ipaddress]'2001:db8::10' }),
        (New-Fake 'www' 'CNAME' @{ HostNameAlias = 'web.example.lan.' }),
        (New-Fake '@' 'MX' @{ Preference = [uint16]10; MailExchange = 'mail.example.lan.' }),
        (New-Fake '_ldap._tcp' 'SRV' @{ Priority = [uint16]0; Weight = [uint16]100; Port = [uint16]389; DomainName = 'dc1.example.lan.' }),
        (New-Fake 'note' 'TXT' @{ DescriptiveText = "It's `"quoted`" $(1+1) & <b>" }),
        (New-Fake 'odd' 'HINFO' @{ CimInstanceProperties = @(@{ Value = 'x86' }, @{ Value = $null }, @{ Value = 'BeOS' }) })
    )
    'one.lan' = [Collections.ArrayList]@((New-Fake 'only' 'PTR' @{ PtrDomainName = 'a.example.lan.' }))
    'empty.lan' = [Collections.ArrayList]@()
}
function Get-Module([switch]$ListAvailable, $Name) { 'DnsServer' }
function Get-DnsServerZone { $global:zones }
function Get-DnsServerResourceRecord {
    param([Parameter(Mandatory)][string]$ZoneName, [string]$Name, [string]$RRType)
    if ($ZoneName -eq 'broken.lan') { throw 'The zone is not loaded.' }
    $all = @($global:records[$ZoneName] | Where-Object { $_ -and (-not $RRType -or $_.RecordType -eq $RRType) })
    if ($Name) {
        $all = @($all | Where-Object { $_.HostName -eq $Name -or $_.HostName -like "*.$Name" })
        if (-not $all) { throw "Failed to get $Name record in $ZoneName zone." }
    }
    $all | ForEach-Object { Copy-Fake $_ }
}
function Find-Fake($zone, $r) {
    $global:records[$zone] | Where-Object {
        $_.HostName -eq $r.HostName -and $_.RecordType -eq $r.RecordType -and
        (Get-EntryValue $_) -eq (Get-EntryValue $r)
    }
}
function Set-DnsServerResourceRecord {
    param([string]$ZoneName, $OldInputObject, $NewInputObject)
    if ([object]::ReferenceEquals($OldInputObject, $NewInputObject)) { throw 'The same object.' }
    $at = $global:records[$ZoneName].IndexOf((Find-Fake $ZoneName $OldInputObject))
    if ($at -lt 0) { throw 'No such record.' }
    $global:records[$ZoneName][$at] = $NewInputObject
}
function Remove-DnsServerResourceRecord {
    param([string]$ZoneName, $InputObject, [switch]$Force)
    if (-not $Force) { throw 'It would ask.' }
    if ($InputObject.HostName -eq 'note') { throw 'Access denied.' }
    $global:records[$ZoneName].Remove((Find-Fake $ZoneName $InputObject))
}
function Add-DnsServerResourceRecord {
    param(
        [Parameter(Mandatory)][string]$ZoneName, [Parameter(Mandatory)][string]$Name, [timespan]$TimeToLive = '01:00:00',
        [Parameter(Mandatory, ParameterSetName = 'A')][switch]$A, [Parameter(Mandatory, ParameterSetName = 'A')][ipaddress]$IPv4Address,
        [Parameter(Mandatory, ParameterSetName = 'AAAA')][switch]$AAAA, [Parameter(Mandatory, ParameterSetName = 'AAAA')][ipaddress]$IPv6Address,
        [Parameter(Mandatory, ParameterSetName = 'CNAME')][switch]$CName, [Parameter(Mandatory, ParameterSetName = 'CNAME')][string]$HostNameAlias,
        [Parameter(Mandatory, ParameterSetName = 'NS')][switch]$NS, [Parameter(Mandatory, ParameterSetName = 'NS')][string]$NameServer,
        [Parameter(Mandatory, ParameterSetName = 'PTR')][switch]$Ptr, [Parameter(Mandatory, ParameterSetName = 'PTR')][string]$PtrDomainName,
        [Parameter(Mandatory, ParameterSetName = 'TXT')][switch]$Txt, [Parameter(Mandatory, ParameterSetName = 'TXT')][string]$DescriptiveText,
        [Parameter(Mandatory, ParameterSetName = 'MX')][switch]$MX, [Parameter(Mandatory, ParameterSetName = 'MX')][string]$MailExchange,
        [Parameter(Mandatory, ParameterSetName = 'MX')][uint16]$Preference,
        [Parameter(Mandatory, ParameterSetName = 'SRV')][switch]$Srv, [Parameter(Mandatory, ParameterSetName = 'SRV')][string]$DomainName,
        [Parameter(Mandatory, ParameterSetName = 'SRV')][uint16]$Priority, [Parameter(Mandatory, ParameterSetName = 'SRV')][uint16]$Weight,
        [Parameter(Mandatory, ParameterSetName = 'SRV')][uint16]$Port
    )
    $data = @{}
    foreach ($k in $PSBoundParameters.Keys) {
        if ($k -notin 'ZoneName', 'Name', 'TimeToLive', $PSCmdlet.ParameterSetName) { $data[$k] = $PSBoundParameters[$k] }
    }
    [void]$global:records[$ZoneName].Add((New-Fake $Name $PSCmdlet.ParameterSetName $data $TimeToLive.TotalSeconds))
}
function Add-DnsServerPrimaryZone {
    param([Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory, ParameterSetName = 'file')][string]$ZoneFile,
        [Parameter(Mandatory, ParameterSetName = 'ad')][ValidateSet('Forest', 'Domain', 'Legacy', 'Custom')][string]$ReplicationScope,
        [ValidateSet('None', 'Secure', 'NonsecureAndSecure')][string]$DynamicUpdate)
    [void]$global:zones.Add((New-FakeZone $Name 'Primary' ([bool]$ReplicationScope)))
    $global:records[$Name] = [Collections.ArrayList]@()
}
function Set-DnsServerPrimaryZone {
    param([Parameter(Mandatory)][string]$Name,
        [Parameter(ParameterSetName = 'other')][ValidateSet('None', 'Secure', 'NonsecureAndSecure')][string]$DynamicUpdate,
        [Parameter(Mandatory, ParameterSetName = 'ad')][ValidateSet('Forest', 'Domain', 'Legacy', 'Custom')][string]$ReplicationScope)
    $found = $global:zones | Where-Object ZoneName -eq $Name
    if (-not $found) { throw "The zone $Name was not found on server." }
    if ($DynamicUpdate) { $found.DynamicUpdate = $DynamicUpdate }
    if ($ReplicationScope) {
        if (-not $found.IsDsIntegrated) { throw 'The zone is not in Active Directory.' }
        $found.ReplicationScope = $ReplicationScope
    }
}
function Remove-DnsServerZone {
    param([Parameter(Mandatory)][string]$Name, [switch]$Force)
    if (-not $Force) { throw 'It would ask.' }
    $found = $global:zones | Where-Object ZoneName -eq $Name
    if (-not $found) { throw "The zone $Name was not found on server." }
    $global:zones.Remove($found)
}
"""  # noqa: E501


class Result:
    def __init__(self, stdout: str) -> None:
        self.stdout, self.stderr = stdout, ""


class Shell:
    """Runs a script, and in the same session a second one that reads everything."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "script.ps1"
        self.after = ""

    async def run(self, command: str, *, timeout: float = 300) -> Result:
        read = server.command(server.READ, zones=[])
        text = f"[Console]::OutputEncoding = [Text.Encoding]::UTF8\n{CMDLETS}\n"
        text += f"& {{ {command} }}\n'=== after'\n& {{ {read} }}\n"
        self.path.write_text(text, encoding="utf-8-sig")
        assert POWERSHELL
        done = subprocess.run(  # noqa: ASYNC221 - a test
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.path)],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        assert not done.stderr.strip(), done.stderr
        found, _, self.after = done.stdout.partition("=== after\n")
        return Result(found)

    def zones(self) -> dict[str, Zone]:
        answers = [json.loads(line) for line in self.after.splitlines()]
        assert answers[-1] == {"done": True}, answers[-1]
        return {z.name: z for z in (Zone.model_validate(a["zone"]) for a in answers[:-1])}

    def values(self, zone: str = "example.lan") -> set[tuple[str, str, str, int]]:
        return {(e.name, e.type, e.value, e.ttl) for e in self.zones()[zone].entries}


@pytest.fixture
def shell(tmp_path: Path) -> Shell:
    return Shell(tmp_path)


async def test_read(shell: Shell) -> None:
    found = {z.name: z for z in await server.read(shell)}
    assert list(found) == ["broken.lan", "empty.lan", "example.lan", "one.lan", "other.lan"]
    zone = found["example.lan"]
    assert (zone.kind, zone.integrated, zone.scope, zone.updates) == (
        *("Primary", True, "Domain"),
        "Secure",
    )
    assert [(e.name, e.type, e.value) for e in zone.entries] == [
        ("@", "SOA", "dc1.example.lan. admin. 7"),
        ("web", "A", "192.0.2.10"),
        ("web", "A", "192.0.2.11"),
        ("web", "AAAA", "2001:db8::10"),
        ("www", "CNAME", "web.example.lan."),
        ("@", "MX", "10 mail.example.lan."),
        ("_ldap._tcp", "SRV", "0 100 389 dc1.example.lan."),
        ("note", "TXT", 'It\'s "quoted" 2 & <b>'),
        ("odd", "HINFO", "x86 BeOS"),
    ]
    assert [e.ttl for e in zone.entries[1:3]] == [3600, 600]
    assert [e.dynamic for e in zone.entries[1:3]] == [False, True]
    assert len(found["one.lan"].entries) == 1  # one is a list too
    assert found["empty.lan"].entries == found["other.lan"].entries == []
    assert found["broken.lan"].problem == "The zone is not loaded."


async def test_read_some_zones(shell: Shell) -> None:
    assert [z.name for z in await server.read(shell, ["ONE.lan", "nope.lan"])] == ["one.lan"]


NEW = {
    "A": ("192.0.2.20", "192.0.2.20"),
    "AAAA": ("2001:DB8:0::20", "2001:db8::20"),
    "CNAME": ("web", "web.example.lan."),
    "NS": ("dc2.example.lan", "dc2.example.lan."),
    "PTR": ("x.example.lan", "x.example.lan."),
    "MX": ("5 mail2", "5 mail2.example.lan."),
    "SRV": ("1 2 65535 dc2.example.lan.", "1 2 65535 dc2.example.lan."),
    "TXT": ("'; exit 1 # $(boom) ä", "'; exit 1 # $(boom) ä"),
}


@pytest.mark.parametrize("type_", NEW)
async def test_add(shell: Shell, type_: str) -> None:
    given, expected = NEW[type_]
    value, fields = entry_value(type_, given, "example.lan")
    assert value == expected
    order = {"name": "new", "type": type_, "fields": fields, "ttl": 120}
    await server.change(shell, "add", "example.lan", **order)
    assert ("new", type_, expected, 120) in shell.values()


async def test_add_with_the_usual_ttl(shell: Shell) -> None:
    order = {"name": "new", "type": "A", "fields": {"IPv4Address": "192.0.2.20"}, "ttl": None}
    await server.change(shell, "add", "example.lan", **order)
    assert ("new", "A", "192.0.2.20", 3600) in shell.values()


CHANGES = [
    (("web", "A", "192.0.2.11"), "192.0.2.12"),
    (("web", "AAAA", "2001:0db8::0010"), "2001:db8::11"),
    (("WWW", "CNAME", "web.example.lan"), "web2.example.lan."),
    (("@", "MX", "10 mail.example.lan."), "20 mail2.example.lan."),
    (("_ldap._tcp", "SRV", "0 100 389 dc1.example.lan."), "1 2 3 dc2.example.lan."),
    (("note", "TXT", 'It\'s "quoted" 2 & <b>'), "another"),
]


@pytest.mark.parametrize(("old", "new"), CHANGES, ids=lambda x: x[1] if len(x) == 3 else "")
async def test_edit(shell: Shell, old: tuple[str, str, str], new: str) -> None:
    name, type_, value = old
    value_after, fields = entry_value(type_, new, "example.lan")
    order = {"old": {"name": name, "type": type_, "value": value}, "name": name, "type": type_}
    await server.change(shell, "edit", "example.lan", **order, fields=fields, ttl=60)
    after = shell.values()
    assert len(after) == 9 and [e for e in after if e[3] == 60] == [
        (name.lower(), type_, value_after, 60)
    ]


async def test_rename(shell: Shell) -> None:
    old = {"name": "web", "type": "A", "value": "192.0.2.10"}
    order = {"old": old, "name": "app", "type": "A", "fields": {"IPv4Address": "192.0.2.10"}}
    await server.change(shell, "edit", "example.lan", **order, ttl=60)
    after = shell.values()
    assert ("app", "A", "192.0.2.10", 60) in after and len(after) == 9
    assert ("web", "A", "192.0.2.10", 3600) not in after


async def test_rename_when_the_old_one_stays(shell: Shell) -> None:
    old = {"name": "note", "type": "TXT", "value": 'It\'s "quoted" 2 & <b>'}
    order = {"old": old, "name": "n2", "type": "TXT", "fields": {"DescriptiveText": "x"}}
    with pytest.raises(DnsError, match=r"the old one is still there: Access denied\."):
        await server.change(shell, "edit", "example.lan", **order, ttl=60)


async def test_edit_what_is_gone(shell: Shell) -> None:
    old = {"name": "web", "type": "A", "value": "192.0.2.99"}
    order = {"old": old, "name": "web", "type": "A", "fields": {"IPv4Address": "192.0.2.10"}}
    with pytest.raises(DnsError, match="no longer there"):
        await server.change(shell, "edit", "example.lan", **order, ttl=60)


async def test_remove(shell: Shell) -> None:
    wanted = [
        {"name": "web", "type": "A", "value": "192.0.2.10"},
        {"name": "nope", "type": "A", "value": "192.0.2.10"},
        {"name": "note", "type": "TXT", "value": 'It\'s "quoted" 2 & <b>'},
        {"name": "odd", "type": "HINFO", "value": "x86 BeOS"},
    ]
    answers = await server.change(shell, "remove", "example.lan", entries=wanted)
    assert [("removed" in a, a.get("reason")) for a in answers] == [
        (True, None),
        (False, "it is no longer there."),
        (False, "Access denied."),
        (True, None),
    ]
    after = shell.values()
    assert len(after) == 7 and ("web", "A", "192.0.2.11", 600) in after


@pytest.mark.parametrize("scope", ["Domain", "Forest"])
async def test_add_and_remove_a_zone(shell: Shell, scope: str) -> None:
    await server.change(shell, "add_zone", "new.lan", scope=scope, updates="None")
    assert shell.zones()["new.lan"].integrated
    await server.change(shell, "remove_zone", "one.lan")
    assert "one.lan" not in shell.zones()
    with pytest.raises(DnsError, match=r"nope\.lan was not found"):
        await server.change(shell, "remove_zone", "nope.lan")


async def test_edit_a_zone(shell: Shell) -> None:
    await server.change(shell, "edit_zone", "example.lan", scope="Forest", updates="None")
    zone = shell.zones()["example.lan"]
    assert (zone.scope, zone.updates, len(zone.entries)) == ("Forest", "None", 9)
    await server.change(shell, "edit_zone", "one.lan", updates="NonsecureAndSecure")
    assert shell.zones()["one.lan"].updates == "NonsecureAndSecure"
    with pytest.raises(DnsError, match=r"^The zone is not in Active Directory"):
        await server.change(shell, "edit_zone", "one.lan", scope="Forest")
    with pytest.raises(DnsError, match=r"^The dynamic updates were changed, but not"):
        await server.change(shell, "edit_zone", "one.lan", scope="Forest", updates="None")
