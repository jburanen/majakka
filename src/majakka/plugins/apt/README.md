# Apt Packages

Finds, installs, updates and removes packages with apt on Debian, Ubuntu and derivatives
such as Proxmox VE. It is a core plugin: it ships with Majakka, and can be disabled.

## What you need

- A host with SSH access and a login in Majakka. Reading needs no root. Refreshing the
  package lists and every change need sudo: see
  [host prerequisites](../../../../docs/plugins.md#host-prerequisites-ssh-based-providers).
- The plugin selected on the host, or its tag on the host. The tag is `apt`, until you
  change it under **Plugins → Settings**.

## The page

| Panel | What it does |
|---|---|
| Security, Updates by Type, Updates by Host, Updates by OS | Four rings of pending updates. Security has those that are labeled as security or resolve a CVE, by the CVSS score of the worst one: critical from 9 (red), high from 7 (orange), medium from 4 (yellow), low (green), or unknown if there is no score (grey). The others have all updates: major, minor, patch or other; by host; and by operating system and version, such as Debian 12, Ubuntu 24.04 or Proxmox VE 9.1.2. The rings by host and by operating system show those with the most updates, as many as fit in the panel, and one part for all others. Make the panel larger to see more, up to eight. Point at a part to see its number. Click it to filter By Host and By Package, and again to clear it. The operating system is the one on the Hosts page |
| By Host | Every host, with the logo of its OS and a link to [its page](#the-page-of-a-host), with the number of its updates, a status dot in the colour of its most severe pending update as in the Security ring (blue if no update is about security, green if there are none), the updates about security as in that ring: labeled as security by apt (from a suite such as noble-security), or resolving a CVE that its changelog names, by the CVSS score of the worst CVE that each resolves: Critical, 9 or more (Crit), High, from 7 to 8.9 (High), and below that or without a score (≤ Med), in orange if there are any (with CVE lookups off, one column of all of them: Security): click one to see only those in By Package, and again to see all, whether it needs a restart (then with a button for the drawer to reboot it, which shows what else that stops), and whether Ubuntu Pro is enabled (blank if it is not Ubuntu), and how many packages are installed. Two buttons [upgrade all updates](#upgrading-a-host) of one host, with apt upgrade or apt full-upgrade. A button checks one host for updates, and its tooltip says when that was last done. Select hosts to [install packages](#installing-packages) on them |
| By Package | Every update, with a row for each host that needs it. Version has the installed version, and below it, after an arrow, the available one, which links to its changelog where apt knows one. The CVEs are side by side on up to two lines: with more, the first line shows what fits, and the second says how many more there are, to show them. The button in a row upgrades that package on that host. Or select rows to upgrade together, or to simulate that: each package is only upgraded on the hosts you selected it for. **Select all security updates** shows only those and selects them all, and a second click undoes that. Next to the search box, **Remove unneeded packages** removes those that nothing needs any more from all hosts, after it asks with a list of them by host |

Where a restart is needed, the tooltip in By Host says what else that stops, if other plugins know what runs on the host,
such as Docker projects.

The four rings and By Host can be added to the dashboard, also more than once, each for the hosts
with other tags.

## CVEs

The column **CVEs** in By Package, and on the page of a host, has the CVEs that an update resolves, the most severe first.
Each one links to [OpenCVE](https://app.opencve.io/), with its CVSS score before it: red from 9, orange from 7. A "?" means that it
has no score yet. Point at a score to see the version of CVSS. Sort the column to get the most severe updates on top.

- The CVEs come from the changelog of the new version: those in the entries that are newer than what is installed. The
  host gets it with `apt-get changelog`, from its distribution. So it needs access to that, but no root.
- "not known" means that there is no changelog, as with many other repositories, or not yet. Majakka tries again after a
  day. "-" means that the changelog names no CVE. A CVE that the changelog does not name is not shown.
- The scores come from cve.org, or from nvd.nist.gov for those without one there. Majakka itself asks for them, and sends
  only the numbers of the CVEs. The NVD only takes a few requests a minute, so with many CVEs, such as those of a kernel, some
  scores come later.
- This happens in the background after a host is read. Turn it off with **Look up the CVEs that updates resolve** in the
  settings of the plugin.

## Data for Majakka

After each read of a host, the plugin tells Majakka how many updates it has, and how many of those are about security by
the CVSS score of their worst CVE: critical, high, medium, low, or unknown. These are data points that core defines for
every OS, so they can be put together with those of other plugins. See **Data Enrichment** in the settings of the plugin.
Whether a host needs a restart is one too: the Hosts page shows it, and counts it for the status of the host.
Without the CVE lookup, every update that is labeled as security counts as unknown.

## Upgrading a host

The buttons in By Host upgrade every update of one host: one with `apt upgrade`, which never removes
a package and keeps back what would need that, and one with `apt full-upgrade`, which may remove
packages to install new ones. Either goes to a page that simulates it first, and shows what would be
upgraded, newly installed, removed and kept back. Nothing changes until you press **Run**, which
starts it as a job. Simulate again if the host may have changed meanwhile.

Proxmox VE hosts always use full-upgrade, as Proxmox requires: the button for apt upgrade is off
there, and `apt.apply` runs full-upgrade on them when asked for all updates without removals. Single
packages are still upgraded by themselves.

## Changelogs

The available version of an update links to its changelog, where apt knows the address from the
repository, as Debian and Ubuntu publish them. Majakka asks apt with `apt-get changelog --print-uris`,
which downloads nothing, once for each new version of a package.

## The page of a host

Click the name of a host to see every package on it, with the available version if there is an
update. Those with updates are first. Next to the search box, a button checks for updates, and a menu shows
only the packages with an update, those installed on request or as a dependency, or those that
nothing needs any more. The column Type, which says whether an update is labeled as security, is hidden until you turn it on.

Two rings above the packages filter them with a click, and clear that with another:

- **Updates by Type** has the pending updates: major, minor, patch or other.
- **Fixable by Severity** has the CVEs that those updates resolve, each one once, by its own CVSS score. A click shows the
  packages with an update that resolves such a CVE.

The buttons in the row of a package are about that one only:

- **Upgrade**, if there is an update. It never removes other packages.
- **Remove**, **Remove with settings** (also its configuration files, purge), and **Remove with dependents** (also every package that
  needs it). Majakka always simulates it on the host first, then lists every package that would go, and asks. If other packages need
  it, the first two remove nothing, and name those packages.

## Installing packages

1. In By Host, select one or more hosts, enter what to look for, and press **Find on selected
   hosts**. Majakka looks for names and descriptions with all of the words. Separate several
   searches with commas, such as `nginx, web server`.
2. A new page shows what was found, on which hosts, and in which versions. Select the packages.
3. Majakka simulates the installation on each host, and shows every package that would be
   installed or upgraded, also those that are needed for the ones you chose. Nothing has changed yet.
4. Press **Install**. It runs as a job.

Hosts can differ, because of their OS or repositories. From each step on, they are in as few
groups as there are different outcomes, such as "installs 3 packages", "one of the two is not
available here", or "nothing found". For each group by itself, you can install what there is, search
again for something else, or cancel.

The search uses the package lists that are on the host. If they are old, check for updates
first. The page is kept in memory, until Majakka restarts or 20 newer ones have been started.

## Sizes of updates

The size of an update comes from the version of the software itself. If that stays the same
and only the distribution's own part changes, as with most security fixes, it counts as
patch. Versions that are dates, or that cannot be compared, count as other.

## Actions

They run as jobs. All but the last four can also be steps in workflows.

| Action | What it does |
|---|---|
| `apt.check` | Refresh the package lists, and read the updates and packages |
| `apt.list` | Read the packages and the updates that the host knows of, without refreshing the lists |
| `apt.apply` | Install updates: all (full-upgrade), all without removals (upgrade), only for security, or only some packages |
| `apt.install` | Install packages and what they need |
| `apt.remove` | Remove packages, or purge them |
| `apt.autoremove` | Remove what nothing needs any more |
| `apt.search` | Search for packages to install (only on the page) |
| `apt.plan` | Find out what would be installed (only on the page) |
| `apt.cancel` | Cancel before anything is installed, or an upgrade after its preview (only on the pages) |
| `apt.preview` | Simulate apt upgrade or full-upgrade of one host, to confirm it (only in By Host) |

## Regular refresh

`apt.list` runs by itself on all hosts of the plugin, along with the regular refresh of the
hosts. So the page shows what is installed now, and the updates as of the last time the package
lists were refreshed, by `apt.check` or by the host itself. Under **Plugins → Settings** you can
give it its own schedule, as in crontab. To also refresh the lists, run `apt.check`.

## How it protects hosts

- Installing packages, or only some updates, never removes others, unless you allow it.
- A removal is simulated first, and stops if other packages would go too, unless you allow it.
- Names are checked, and unknown names are refused: apt could take them for a pattern.
- Configuration files that were changed on the host are kept.
- It waits up to 5 minutes for another apt, and runs one thing at a time on each host.

## What it keeps

The last package list of each host, in the plugin's cache, so that the page is there after a
restart. It is read again with every check and after every change.
