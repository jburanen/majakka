"""What is on a host: reading it with the Windows Update Agent, and installing updates.

Everything runs as PowerShell over WinRM. What a user entered is only ever data for a script, as
JSON in base64, and never part of its code.

Windows lets a remote session search for updates, but not download or install them. Installing
runs as a scheduled task of SYSTEM, which writes how far it got to a key in HKLM that only
administrators can change. Majakka reads that key until the task is done.
"""

from __future__ import annotations

import base64
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, NamedTuple, Protocol

from pydantic import BaseModel, Field

from majakka.core.models import PendingUpdate, UpdateSeverity

# The classifications of Windows Update, by the ids of their categories: their names are
# translated, these are not.
CLASSES = {
    "0fa1201d-4330-4fa8-8ae9-b877473b6441": "Security",
    "e6cf1350-c01b-414d-a61f-263d14d133b4": "Critical",
    "28bc880e-0592-4cbf-8f95-c79b17911d5f": "Rollup",
    "cd5ffd1e-e932-4e3a-bf74-18bf0b1bbd83": "Update",
    "e0789628-ce08-4437-be74-2495b842f43b": "Definition",
    "b54e7d24-7add-428f-8b75-90a396fa584f": "Feature pack",
    "68c5b0a3-d1a6-4553-ae49-01d3a7827828": "Service pack",
    "3689bdc8-b205-4af4-8d4a-a63924c5e9d5": "Upgrade",
    "ebfc1fc5-71a4-4f7b-9aca-3b9a503104a0": "Driver",
    "b4832bd8-e735-4761-8daf-37f882276dab": "Tool",
}
SECURITY_CLASS = "0fa1201d-4330-4fa8-8ae9-b877473b6441"
# How Microsoft rates a security update (MSRC), the most severe first.
MSRC = ("Critical", "Important", "Moderate", "Low")
# What a user may name to install: a KB article, or the id of an update.
SAFE_ID = re.compile(r"^(KB\d{4,8}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$")
TASK = r"\Majakka\Windows Update"
KEY = r"HKLM:\SOFTWARE\Majakka\WindowsUpdate"


class WuError(Exception):
    """Windows refused something. The message is for the user."""


class Result(Protocol):
    @property
    def stdout(self) -> str: ...
    @property
    def stderr(self) -> str: ...


class Shell(Protocol):
    async def run(self, command: str, *, timeout: float = 300) -> Result: ...


class Hotfix(NamedTuple):
    """An update that is installed, as Get-HotFix sees it."""

    id: str  # such as KB5034441
    kind: str  # Update, Security Update, ...
    installed: str  # yyyy-mm-dd, or empty if Windows does not say


# The levels of automatic installs (AUOptions, and NoAutoUpdate for 1).
AUTO_LEVELS = {
    1: "Off",
    2: "Notify only",
    3: "Download only",
    4: "Scheduled",
    5: "Set by a local administrator",
    7: "Download only",
}
DAYS = ("every day", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
ORDINALS = {1: "first", 2: "second", 3: "third", 4: "fourth"}  # weeks of the month


class Schedule(BaseModel):
    """When Windows installs updates by itself, as the host was set up."""

    source: Literal["policy", "local", ""] = ""  # "": nothing is set, Windows decides
    level: int = 0  # see AUTO_LEVELS; 0 if not set
    day: int = 0  # 0: every day, 1 to 7: Sunday to Saturday
    hour: int = 3  # 0 to 23, in the time of the host
    weeks: list[int] = Field(default_factory=list)  # of the month, 1 to 4; empty: every week
    reboot: bool = False  # always restarts at that time
    offset: int = 0  # minutes that the clock of the host is ahead of UTC

    @property
    def scheduled(self) -> bool:
        return self.level == 4

    def describe(self) -> str:
        """Such as "Every Sunday at 03:00, set by Group Policy"."""
        if not self.source:
            return "Not set: Windows decides"
        by = "Group Policy" if self.source == "policy" else "the host"
        if not self.scheduled:
            return f"{AUTO_LEVELS.get(self.level, f'Level {self.level}')}, set by {by}"
        day = DAYS[self.day] if 0 <= self.day < len(DAYS) else "every day"
        weeks = ""
        if self.weeks:
            weeks = f" in the {' and '.join(ORDINALS[w] for w in self.weeks)} week of the month"
        when = "Every day" if day == "every day" else f"Every {day}"
        return f"{when}{weeks} at {self.hour:02d}:00, set by {by}"

    def plan(self) -> str:
        """Short, for a table: such as "every Tuesday at 2am", "first Sunday of the month at 1am"
        or "every day at 3am". Only for a schedule with a time."""
        hour = self.hour % 24
        at = f"{hour % 12 or 12}{'am' if hour < 12 else 'pm'}"
        day = DAYS[self.day] if 0 < self.day < len(DAYS) else ""
        if not self.weeks:
            return f"every {day or 'day'} at {at}"
        which = " and ".join(ORDINALS[w] for w in self.weeks)
        if not day:
            return f"every day of the {which} week of the month at {at}"
        return f"{which} {day} of the month at {at}"

    def next_install(self, now: datetime) -> datetime | None:
        """The next time that Windows installs updates by itself, in UTC. None if not scheduled."""
        if not self.scheduled:
            return None
        here = now.astimezone(UTC) + timedelta(minutes=self.offset)  # the clock of the host
        for ahead in range(0, 40):
            day = (here + timedelta(days=ahead)).date()
            at = datetime(day.year, day.month, day.day, self.hour % 24, tzinfo=UTC)
            if at <= here:
                continue
            if self.day and (day.weekday() + 1) % 7 + 1 != self.day:
                continue
            if self.weeks and (day.day - 1) // 7 + 1 not in self.weeks:
                continue
            return at - timedelta(minutes=self.offset)
        return None


def _number(value: Any) -> int | None:
    try:
        return int(value) if value is not None and str(value) != "" else None
    except (TypeError, ValueError):
        return None


def schedule(policy: Any, local: Any, now: Any) -> Schedule:
    """From the values in the registry that READ printed. Group Policy goes first."""
    offset = 0
    if moment := _time(now):
        offset = int((moment.utcoffset() or timedelta()).total_seconds() // 60)
    sources: list[tuple[Literal["policy", "local"], Any]] = [("policy", policy), ("local", local)]
    for source, found in sources:
        if not isinstance(found, dict):
            continue
        off, level = _number(found.get("off")), _number(found.get("options"))
        if off == 1:
            return Schedule(source=source, level=1, offset=offset)
        if level is None:
            continue
        flags = [_number(w) for w in found.get("weeks") or []]
        weeks = [n + 1 for n, flag in enumerate(flags[:4]) if flag == 1]
        return Schedule(
            source=source,
            level=level,
            day=_number(found.get("day")) or 0,
            hour=hour if (hour := _number(found.get("hour"))) is not None else 3,
            weeks=[] if _number(found.get("every")) == 1 or len(weeks) == 4 else weeks,
            reboot=_number(found.get("reboot")) == 1,
            offset=offset,
        )
    return Schedule(offset=offset)


class HostState(BaseModel):
    """What was read from a host. Goes in the cache as JSON."""

    address: str  # another address can be another machine
    read_at: datetime
    checked_at: datetime | None = None  # when Windows Update was last asked online
    updates: list[PendingUpdate] = Field(default_factory=list)
    hotfixes: list[Hotfix] = Field(default_factory=list)
    reboot_required: bool = False
    source: str = ""  # "Windows Update", or the address of a WSUS server
    installed_at: datetime | None = None  # the last time updates were installed
    schedule: Schedule = Field(default_factory=Schedule)  # of automatic installs

    @property
    def security(self) -> list[PendingUpdate]:
        return [u for u in self.updates if u.severity is UpdateSeverity.SECURITY]


def kind(update: PendingUpdate) -> str:
    """One of CLASSES, or "Other"."""
    return next((CLASSES[c] for c in update.metadata.get("classes", []) if c in CLASSES), "Other")


def msrc(update: PendingUpdate) -> str:
    """One of MSRC, or empty."""
    found = str(update.metadata.get("msrc", ""))
    return found if found in MSRC else ""


def title(update: PendingUpdate) -> str:
    return str(update.metadata.get("title", "")) or update.package


def update_ids(text: str) -> list[str]:
    """From "KB5034441, KB890830" or one per line. Raises ValueError for what is not one."""
    found = text.replace(",", " ").split()
    names = list(dict.fromkeys(f.upper() if f[:2].lower() == "kb" else f.lower() for f in found))
    if bad := [n[:60] for n in names if not SAFE_ID.match(n)]:
        raise ValueError(f"Not a KB article or an update id: {', '.join(bad[:5])}")
    return names


def criteria(drivers: bool) -> str:
    """What the Windows Update Agent searches for."""
    return "IsInstalled=0 and IsHidden=0" + ("" if drivers else " and Type='Software'")


# ------------------------------------------------------------------ scripts
_START = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$asked = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($given)) | ConvertFrom-Json
# Otherwise some arrays become {"value": [...], "Count": n}.
Remove-TypeData System.Array -ErrorAction SilentlyContinue

function Write-Answer($answer) { ConvertTo-Json -InputObject $answer -Compress -Depth 5 }
# The Windows Update Agent gives times in UTC, without saying so.
function Get-Time($t) {
    if ($t -and $t.Year -gt 1601) {
        if ($t.Kind -eq 'Unspecified') { $t = [DateTime]::SpecifyKind($t, 'Utc') }
        $t.ToUniversalTime().ToString('o')
    }
}
"""

READ = r"""
try {
    $session = New-Object -ComObject Microsoft.Update.Session
    $session.ClientApplicationID = 'Majakka'
    $searcher = $session.CreateUpdateSearcher()
    $searcher.Online = [bool]$asked.online
    try { $found = $searcher.Search($asked.criteria) }
    catch { throw "Windows Update cannot search: $($_.Exception.Message)" }
    foreach ($u in $found.Updates) {
        $categories = @($u.Categories)
        Write-Answer @{ update = @{
            id = "$($u.Identity.UpdateID)"
            revision = [int]$u.Identity.RevisionNumber
            title = "$($u.Title)"
            kb = @(foreach ($k in $u.KBArticleIDs) { "KB$k" })
            msrc = "$($u.MsrcSeverity)"
            classes = @(foreach ($c in $categories) { if ($c.Type -eq 'UpdateClassification') { "$($c.CategoryID)" } })
            products = @(foreach ($c in $categories) { if ($c.Type -eq 'Product') { "$($c.Name)" } })
            cves = @(foreach ($c in $u.CveIDs) { "$c" })
            size = [int64]$u.MaxDownloadSize
            reboot = [int]$u.InstallationBehavior.RebootBehavior
            info = @(@(foreach ($m in $u.MoreInfoUrls) { "$m" }) + @("$($u.SupportUrl)") | Where-Object { $_ })
            downloaded = [bool]$u.IsDownloaded
            released = Get-Time $u.LastDeploymentChangeTime
        } }
    }
    try {
        foreach ($h in Get-HotFix) {
            $on = ''
            try { if ($h.InstalledOn) { $on = $h.InstalledOn.ToString('yyyy-MM-dd') } } catch { }
            Write-Answer @{ hotfix = @("$($h.HotFixID)", "$($h.Description)", $on) }
        }
    } catch { }
    # Windows does not let a remote session use Microsoft.Update.SystemInfo: the registry says it too.
    $reboot = $false
    try { $reboot = [bool](New-Object -ComObject Microsoft.Update.SystemInfo).RebootRequired } catch { }
    $reboot = $reboot -or
        (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') -or
        (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired')
    $policy = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate'
    $wsus = Get-ItemProperty $policy -ErrorAction SilentlyContinue
    $au = Get-ItemProperty "$policy\AU" -ErrorAction SilentlyContinue
    $source = if ($au.UseWUServer -eq 1 -and $wsus.WUServer) { "$($wsus.WUServer)" } else { 'Windows Update' }
    $last = $null
    try { $last = Get-Time (New-Object -ComObject Microsoft.Update.AutoUpdate).Results.LastInstallationSuccessDate } catch { }
    # Automatic installs: as set by Group Policy, or else on the host itself.
    function Get-Schedule($p) {
        if ($p) { @{ off = $p.NoAutoUpdate; options = $p.AUOptions; day = $p.ScheduledInstallDay
            hour = $p.ScheduledInstallTime; every = $p.ScheduledInstallEveryWeek
            weeks = @($p.ScheduledInstallFirstWeek, $p.ScheduledInstallSecondWeek, $p.ScheduledInstallThirdWeek, $p.ScheduledInstallFourthWeek)
            reboot = $p.AlwaysAutoRebootAtScheduledTime } }
    }
    $own = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update' -ErrorAction SilentlyContinue
    Write-Answer @{ host = @{ reboot = [bool]$reboot; source = $source; installed = $last
        policy = Get-Schedule $au; local = Get-Schedule $own; now = [DateTimeOffset]::Now.ToString('o') } }
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""  # noqa: E501

# Runs as SYSTEM in the scheduled task. Writes each step to KEY, as JSON with the id of the run.
WORK = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$asked = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($given)) | ConvertFrom-Json
Remove-TypeData System.Array -ErrorAction SilentlyContinue
function Save($state) {
    $state.run = $asked.run
    New-Item -Path $asked.key -Force | Out-Null
    Set-ItemProperty -Path $asked.key -Name Result -Value (ConvertTo-Json -InputObject $state -Compress -Depth 5)
}
try {
    Save @{ step = 'searching' }
    $session = New-Object -ComObject Microsoft.Update.Session
    $session.ClientApplicationID = 'Majakka'
    $found = $session.CreateUpdateSearcher().Search($asked.criteria).Updates
    $chosen = New-Object -ComObject Microsoft.Update.UpdateColl
    $skipped = @()
    foreach ($u in $found) {
        $names = @("$($u.Identity.UpdateID)") + @(foreach ($k in $u.KBArticleIDs) { "KB$k" })
        $security = "$($u.MsrcSeverity)" -ne '' -or
            @($u.Categories | Where-Object { "$($_.CategoryID)" -eq $asked.security }).Count -gt 0
        if ($asked.mode -eq 'security' -and -not $security) { continue }
        if ($asked.ids.Count -and -not @($names | Where-Object { $asked.ids -contains $_ }).Count) { continue }
        if ($u.InstallationBehavior.CanRequestUserInput) { $skipped += "$($u.Title)"; continue }
        if (-not $u.EulaAccepted) { $u.AcceptEula() }
        [void]$chosen.Add($u)
    }
    if ($chosen.Count -eq 0) { Save @{ step = 'done'; updates = @(); skipped = $skipped; reboot = $false }; return }
    Save @{ step = 'downloading'; count = $chosen.Count }
    $downloader = $session.CreateUpdateDownloader()
    $downloader.Updates = $chosen
    [void]$downloader.Download()
    Save @{ step = 'installing'; count = $chosen.Count }
    $installer = $session.CreateUpdateInstaller()
    $installer.Updates = $chosen
    $result = $installer.Install()
    $updates = @(for ($n = 0; $n -lt $chosen.Count; $n++) {
        $one = $result.GetUpdateResult($n)
        @{ id = "$($chosen.Item($n).Identity.UpdateID)"; title = "$($chosen.Item($n).Title)";
           code = [int]$one.ResultCode; hresult = [int]$one.HResult }
    })
    Save @{ step = 'done'; updates = $updates; skipped = $skipped; reboot = [bool]$result.RebootRequired }
} catch {
    Save @{ step = 'failed'; error = $_.Exception.Message }
}
"""  # noqa: E501

# Registers the task and starts it. The script of the task goes in its arguments, encoded, so that
# no file is left where someone else could change it.
START = r"""
try {
    $task = Split-Path $asked.task -Leaf
    $folder = (Split-Path $asked.task -Parent) + '\'
    $running = Get-ScheduledTask -TaskName $task -TaskPath $folder -ErrorAction SilentlyContinue
    if ($running -and $running.State -eq 'Running') { throw 'Updates are being installed on this host already.' }
    Remove-ItemProperty -Path $asked.key -Name Result -ErrorAction SilentlyContinue
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand $($asked.encoded)"
    $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 4)
    Register-ScheduledTask -TaskName $task -TaskPath $folder -Action $action -Principal $principal -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $task -TaskPath $folder
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""  # noqa: E501

# Prints what the task wrote, and whether it still runs. Removes it once it is done.
WATCH = r"""
try {
    $task = Split-Path $asked.task -Leaf
    $folder = (Split-Path $asked.task -Parent) + '\'
    $found = Get-ScheduledTask -TaskName $task -TaskPath $folder -ErrorAction SilentlyContinue
    $text = (Get-ItemProperty -Path $asked.key -Name Result -ErrorAction SilentlyContinue).Result
    $state = if ($text) { $text | ConvertFrom-Json } else { $null }
    if ($state -and $state.run -eq $asked.run -and $state.step -in 'done', 'failed' -and $found) {
        Unregister-ScheduledTask -TaskName $task -TaskPath $folder -Confirm:$false
    }
    Write-Answer @{ state = $state; running = [bool]($found -and $found.State -eq 'Running') }
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""

RESTART = r"""
try {
    & shutdown.exe /r /t 60 /c 'majakka: patch reboot' /d p:2:17
    if ($LASTEXITCODE) { throw "shutdown.exe ended with $LASTEXITCODE" }
    Write-Answer @{ done = $true }
} catch {
    Write-Answer @{ error = $_.Exception.Message }
}
"""


def command(script: str, **given: Any) -> str:
    data = base64.b64encode(json.dumps(given).encode()).decode()
    return f"$given = '{data}'\n{_START}{script}"


def work_command(**given: Any) -> str:
    """The script of the task, for powershell.exe -EncodedCommand."""
    data = base64.b64encode(json.dumps(given).encode()).decode()
    return base64.b64encode(f"$given = '{data}'\n{WORK}".encode("utf-16-le")).decode()


async def run(shell: Shell, script: str, timeout: float, **given: Any) -> list[dict[str, Any]]:
    """The answers of a script, without the last one, which says that it is done."""
    result = await shell.run(command(script, **given), timeout=timeout)
    answers: list[dict[str, Any]] = []
    for line in result.stdout.split("\n"):  # not splitlines(): a text can have other line ends
        if line.startswith("{"):
            answers.append(json.loads(line))
    if not answers or not {"done", "error"} & answers[-1].keys():
        reason = result.stderr.strip()[:300]
        raise WuError(f"PowerShell did not finish{f': {reason}' if reason else '.'}")
    if "error" in answers[-1]:
        raise WuError(str(answers[-1]["error"]).strip()[:500])
    return answers[:-1]


def _web(address: Any) -> bool:
    return isinstance(address, str) and address.startswith(("https://", "http://"))


def _time(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")) if text else None
    except ValueError:
        return None


def parse(
    answers: list[dict[str, Any]], address: str, read_at: datetime, checked_at: datetime | None
) -> HostState:
    """What READ answered."""
    updates, hotfixes = [], []
    about: dict[str, Any] = {}
    for a in answers:
        if u := a.get("update"):
            kbs = [str(k) for k in u.get("kb") or []]
            classes = [str(c) for c in u.get("classes") or []]
            security = bool(u.get("msrc")) or SECURITY_CLASS in classes
            updates.append(
                PendingUpdate(
                    package=kbs[0] if kbs else str(u["id"]).lower(),
                    available_version=str(u.get("revision", "")),
                    severity=UpdateSeverity.SECURITY if security else UpdateSeverity.UNKNOWN,
                    requires_reboot=int(u.get("reboot") or 0) > 0,
                    metadata={
                        "id": str(u["id"]).lower(),
                        "title": str(u.get("title", "")),
                        "kb": kbs,
                        "msrc": str(u.get("msrc") or ""),
                        "classes": classes,
                        "products": [str(p) for p in u.get("products") or []],
                        "cves": [str(c) for c in u.get("cves") or []],
                        "size": int(u.get("size") or 0),
                        "info": next((str(i) for i in u.get("info") or [] if _web(i)), ""),
                        "downloaded": bool(u.get("downloaded")),
                        "released": u.get("released") or "",
                    },
                )
            )
        elif h := a.get("hotfix"):
            hotfixes.append(Hotfix(*(str(x or "") for x in [*h, "", "", ""][:3])))
        elif "host" in a:
            about = a["host"] or {}
    if not about:
        raise WuError("Windows Update did not say everything.")
    return HostState(
        address=address,
        read_at=read_at,
        checked_at=checked_at,
        updates=sorted(
            updates, key=lambda u: (u.severity is not UpdateSeverity.SECURITY, title(u))
        ),
        hotfixes=sorted(hotfixes, key=lambda h: (h.installed, h.id), reverse=True),
        reboot_required=bool(about.get("reboot")),
        source=str(about.get("source") or ""),
        installed_at=_time(about.get("installed")),
        schedule=schedule(about.get("policy"), about.get("local"), about.get("now")),
    )


# What the Windows Update Agent says of each update it installed (OperationResultCode).
RESULTS = {
    0: "not started",
    1: "in progress",
    2: "installed",
    3: "installed, with errors",
    4: "failed",
    5: "aborted",
}


class Outcome(BaseModel):
    """What the task wrote when it was done."""

    step: Literal["done", "failed"]
    updates: list[dict[str, Any]] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    reboot: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.step == "done" and all(u.get("code") in (2, 3) for u in self.updates)

    def lines(self) -> list[str]:
        found = []
        for u in self.updates:
            code = int(u.get("code") or 0)
            line = f"{u.get('title', u.get('id', ''))}: {RESULTS.get(code, f'result {code}')}"
            if code not in (2,) and u.get("hresult"):
                line += f" (0x{int(u['hresult']) & 0xFFFFFFFF:08X})"
            found.append(line)
        found += [f"{t}: skipped, as it asks for input while it installs" for t in self.skipped]
        return found
