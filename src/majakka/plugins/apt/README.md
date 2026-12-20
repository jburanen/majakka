# Debian APT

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
| Security, Update Type, Updates by Host, Updates by OS | Four rings of all pending updates: for security or not; major, minor, patch or other; by host; and by operating system, such as Debian, Ubuntu or Proxmox VE. With more than 8 hosts, the 7 with the most updates have their own part, and the rest share one. Point at a part to see its number. Click it to filter By Host and By Package, and again to clear it. The operating system is the one on the Hosts page, without the version |
| By Host | Every host, with a link to [its page](#the-page-of-a-host), with the number of its updates, whether it needs a restart, and whether Ubuntu Pro is enabled (blank if it is not Ubuntu), and how many packages are installed. A button checks one host for updates, and its tooltip says when that was last done |
| By Package | Every update, with a row for each host that needs it. The button in a row upgrades that package on that host. Or select rows to upgrade together, or to simulate that: each package is only upgraded on the hosts you selected it for. Also installs all security updates, and removes packages that nothing needs any more, on all hosts |
| Install apt packages | Search what a host can install, or enter names |

The four rings and By Host can be added to the dashboard, also more than once, each for the hosts
with other tags.

## The page of a host

Click the name of a host to see every package on it, with the available version if there is an
update. Those with updates are first. The button in the row of a package upgrades only that one, and
never removes others. Select packages to remove them, or to simulate that first. You can also show
only the packages with an update, those installed on request or as a dependency, and those that
nothing needs any more.

## Sizes of updates

The size of an update comes from the version of the software itself. If that stays the same
and only the distribution's own part changes, as with most security fixes, it counts as
patch. Versions that are dates, or that cannot be compared, count as other.

## Actions

They run as jobs. All but `search` can also be steps in workflows.

| Action | What it does |
|---|---|
| `apt.check` | Refresh the package lists, and read the updates and packages |
| `apt.list` | Read the packages and the updates that the host knows of, without refreshing the lists |
| `apt.apply` | Install updates: all (full-upgrade), all without removals (upgrade), only for security, or only some packages |
| `apt.install` | Install packages and what they need |
| `apt.remove` | Remove packages, or purge them |
| `apt.autoremove` | Remove what nothing needs any more |
| `apt.search` | Search for packages (only on the page) |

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
