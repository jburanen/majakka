# Windows Update

Finds and installs the updates of Windows servers and desktops with Windows Update, over WinRM.
It is a core plugin: it ships with Majakka, and can be disabled. It is the Windows counterpart of
[Apt Packages](../apt/README.md).

## What you need

- A Windows host with WinRM and a login in Majakka, of an account that is an administrator on the
  host.
- The plugin selected on the host, or its tag on the host. The tag is `msft-wu`, until you change it
  under **Plugins → Settings**.
- The host gets its updates as it always does: from Windows Update, or from WSUS if Group Policy
  says so. Majakka itself never talks to Microsoft about the host.

## The page

| Panel | What it does |
|---|---|
| Security, Updates by Type, Updates by Host, Updates by OS | Four rings of pending updates. Security has the security updates, by how severe Microsoft rates them (MSRC): Critical (red), Important (orange), Moderate (yellow), Low (green), or Unrated (grey). Updates by Type has their classification in Windows Update, such as Security, Critical, Definition or Driver. The rings by host and by operating system show those with the most updates, as many as fit in the panel, and one part for all others. Click a part to filter By Host and By Update, and again to clear it |
| By Host | Every host, with the number of its updates, a status dot in the colour of its most severe pending update as in the Security ring (blue if no update is about security, green if there are none), its security updates, those that are Critical (Crit) and Important (High), each without the other (click one to see only those in By Update), whether it needs a restart (then with a button for the drawer to reboot it, which shows what else that stops), when Windows installs updates by itself next (see [below](#automatic-installs)), where it gets its updates (Windows Update, or the address of a WSUS server), when updates were last installed, and how many are installed. Source and Installed are hidden until you turn them on. A button checks one host for updates |
| By Update | Every update, with a row for each host that needs it: its title, linked to what Microsoft says about it, its KB article, type, MSRC severity, the CVEs it resolves, each linked to Microsoft's Security Update Guide with its CVSS score before it (see [CVEs](#cves)), its size, and whether it may need a restart. KB and Type are hidden until you turn them on. The button in a row installs that update on that host. Or select rows to install together. **Select all security updates** selects only those |

Where a restart is needed, the tooltip in By Host says what else that stops, if other plugins know what runs on the host.

The four rings and By Host can be added to the dashboard, also more than once, each for the hosts
with other tags.

## The details of a host

Click the name of a host to open its **Host details** drawer. The group of Windows Update there has its pending updates, or those that are installed, with a link to the
KB article of each. Below are when it was last read, where it gets its updates, whether it needs a
restart, and its schedule of automatic installs, with the next time.

## Automatic installs

Many hosts install updates by themselves, as Group Policy or a local setting says. Majakka reads that
schedule, and shows it: in By Host in short, such as "every Tuesday at 2am" or "first Sunday of the month at 1am",
with "(by GPO)" if it comes from Group Policy and the time until the next one as its tooltip, such as "Next: in 2d 5h",
and in the details of a host in full, such as "Every Sunday at 03:00, set by Group Policy".

- Group Policy (`HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU`) goes first, then the
  setting of the host itself (`...\CurrentVersion\WindowsUpdate\Auto Update`).
- Only "Auto download and schedule the install" (level 4) has a time. The others show what they do:
  off, notify only, or download only.
- "not set" means that neither says anything. Windows 10, 11 and Server 2019 and later then decide by
  themselves, outside the active hours, and there is no fixed time to show.
- The day, the hour and the weeks of the month are those of the policy, in the time of the host.
  Majakka reads the offset of the host's clock, and counts from now.

You can still install updates at any time, with the buttons or the action.

## CVEs

Windows Update says which CVEs an update resolves, where Microsoft lists them. Many cumulative updates
list none: Microsoft names them in the Security Update Guide instead. The column **CVEs** has those
that are listed, the most severe first, each with its CVSS score before it, as in the apt plugin: red
from 9, orange from 7. A "?" means that it has no score yet. Point at a score to see the version of
CVSS.

- The scores come from cve.org, or from nvd.nist.gov for those without one there. Majakka itself asks
  for them, and sends only the numbers of the CVEs. This happens in the background after a host is
  read.
- The rings, the columns Crit and High and the data for Majakka go by Microsoft's own rating, as not
  every update lists its CVEs.
- Turn it off with **Look up the scores of the CVEs that updates resolve** in the settings of the
  plugin.

## Data for Majakka

After each read of a host, the plugin tells Majakka how many updates it has, and how many of those
are about security. Core's data points are named after CVSS, and Windows rates by MSRC instead, so
the plugin counts Critical as critical, Important as high, Moderate as medium, Low as low, and
Unrated as unknown. Whether a host needs a restart is a data point too. See **Data Enrichment** in the settings of the plugin.

## Actions

They run as jobs, and can also be steps in workflows.

| Action | What it does |
|---|---|
| `msft-wu.check` | Ask Windows Update or WSUS for new updates, and read the installed ones |
| `msft-wu.list` | Read the updates that Windows found the last time it looked, without asking again |
| `msft-wu.apply` | Install updates: all, only for security, or only some by KB article or id. It can only list what it would install, and restart the host if an update needs it |

## Regular refresh

`msft-wu.list` runs by itself on all hosts of the plugin, along with the regular refresh of the
hosts. It asks no server: it reads what the host found the last time it looked, by `msft-wu.check`
or by itself. Under **Plugins → Settings** you can give it its own schedule, as in crontab.

## Settings

- **Include drivers**: Windows Update also offers drivers for the hardware of a host. They are left
  out unless this is on.
- **Look up the scores of the CVEs that updates resolve**: see [CVEs](#cves). On unless turned off.

## How installing works

Windows does not let a remote session download or install updates. So Majakka registers a scheduled
task `\Majakka\Windows Update` that runs once as SYSTEM, and installs exactly the updates that were
chosen, by their ids. The script of the task is in its arguments, so no file is left that someone else
could change. The task writes how far it got to `HKLM\SOFTWARE\Majakka\WindowsUpdate`, which only
administrators can change. Majakka reads that every 15 seconds, shows the step (searching,
downloading, installing) on the page, and removes the task when it is done.

- One install at a time on each host. A task that still runs is not started again.
- Updates that ask for input while they install are skipped, and the output says so.
- Licence terms of an update are accepted, as an administrator would by installing it.
- A restart happens only if you allow it, after 60 seconds, with the reason "majakka: patch reboot".
- The task may run for up to 4 hours.

## What it keeps

The scores of the CVEs that pending updates resolve, and the last state of each host, in the plugin's cache, so that the page is there after a restart. It is
read again with every check and after every install.
