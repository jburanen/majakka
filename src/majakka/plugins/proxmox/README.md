# Proxmox VE

Shows the virtual machines, LXC containers, storage and networks of Proxmox VE, starts, stops
and restarts guests, opens their consoles, and changes the ISO images in their CD drives. It uses the
Proxmox VE API.

## What you need

- Proxmox VE 7 or newer.
- A host in Majakka with the OS type **Proxmox**, which this plugin adds. The plugin uses all hosts
  of that type. It does nothing with hosts of other types, also if you select it there.
- A login on the host with sudo, for setting up the API. Proxmox VE comes without sudo: when Majakka
  creates its service account, select **Install sudo if it is missing**. As the temporary administrator,
  use `root`.
- The API has to be reachable from Majakka, on port 8006 unless you set another one on the host.

A host that is in Majakka as Linux can be changed to Proxmox. It keeps its login.

To install updates on the host too, select the plugin [Apt Packages](../apt/README.md) on it as well,
or give the host the tag of that plugin. Use its choice for all updates (full-upgrade), as Proxmox
advises against upgrades that hold packages back.

## How it connects

The first time it reads a host, right after its service account was created or with the next refresh,
Majakka signs in over SSH and creates with `pveum`:

| What | Name | Why |
|---|---|---|
| Role | `Majakka` | `Datastore.Audit`, `SDN.Audit`, `Sys.Audit`, `VM.Audit`, `VM.Config.CDROM`, `VM.PowerMgmt`, and `VM.GuestAgent.Audit` (`VM.Monitor` before Proxmox VE 9): see everything, start and stop guests, change the disc in their CD drives, and ask their guest agents for their addresses |
| User | `majakka@pve` | Has that role on `/`. It has no password, so nobody can sign in with it |
| API token | `majakka-<id of the host>` | What Majakka uses. Has the same role, and no more |

The token is stored encrypted in the host vault. In a cluster, these are the same for all nodes, but each
host in Majakka has its own token. If two installations of Majakka use the same host under the same id,
each replaces the token of the other.

Proxmox VE has a self-signed certificate. Majakka reads it over SSH from the host itself, and then only
accepts exactly that one. If the certificate changes, for example because Proxmox VE renewed it, the next
refresh reads it again in the same way.

You can also enter a token of your own on the host, as `user@realm!name=secret`. Then no sudo is
needed. SSH still is, for the certificate.

If the API refuses the token, Majakka does not replace it by itself: somebody may have deleted it
on purpose. Use the key in the row of the host to create a new one.

## The version

Proxmox VE says in `/etc/os-release` that it is Debian. This plugin therefore tells Majakka how to read the
name and version on hosts with the OS type Proxmox: from the package `pve-manager`. Majakka does that along
with its own check of the host, so the Hosts page, the dashboard and all plugins show the same, such as
Proxmox VE 9.1.2. After an upgrade, it changes with the next refresh of the hosts, or when you test the access of the
host on the Hosts page.

## The page

| Panel | What it does |
|---|---|
| Virtual machines, Containers | Rings with how many are running (green) and stopped (red) on the chosen host, without templates. Click a part to see only those guests in the table, and again to see all. With a part chosen in both rings, the table shows both |
| Proxmox hosts | Click a host to choose it: the other panels on the same page are about that one, the first one at first. Version (the one on the Hosts page), uptime, and how many virtual machines and containers run on each host, such as 17 (of 27), and why it could not be read if that failed. Buttons refresh it, and create a new API token |
| Virtual machines and containers | The guests of the chosen host. **State**: a green check is running, a red X is stopped, and a clock means that it is starting or stopping now. **CPUs** of a virtual machine are all of them, then sockets and cores, such as 12(2,6). **ISO** is a green disc if an ISO image or a CD is in its drive (point at it for the name), and a grey one if not: see below. **Agent** says whether the QEMU guest agent is turned on in a virtual machine. **IP address** is what a running guest has: virtual machines say it with their guest agent. **Network** (hidden at first) is what its network cards are on, with their VLAN. With buttons to open the console, and to start, shut down, restart and force stop each one. Or select several. **Force stop** is for guests that do not react: it is like pulling the plug |
| Storage | The storage of the chosen host: a bar of how full it is, yellow from 75% and red from 95%, and how much is used of its size, in whole GB. Host, Type, Status and Shared are hidden columns |
| Networking | The bridges, bonds and other interfaces of the chosen host, and the VMs and LXC containers with a network card on them. The buttons **Active** (on at first), **With IP** and **Assigned to VM** show only the interfaces that fit all of those that are on. Addresses, gateways and ports are hidden columns |

All rows of the tables of guests, storage and networking are about the chosen host, so their column Host is hidden. The
button at the end of the column titles turns it on.

All panels can be added to the dashboard. While someone looks at them, they are read again about every
15 seconds. Otherwise this happens along with the regular refresh of the hosts, or on the schedule under
**Plugins → Settings**.

The networks and ISO images of guests are in the configuration of each one, so those are read at most once a
minute, or when you refresh the host. An image with settings from cloud-init does not count as an ISO image. A guest is shown on the bridge it is
connected to, and also on an interface for its VLAN on that bridge, such as `vmbr0.10`. It is not shown on the ports
below the bridge.

The addresses of guests are read along with their configuration. Of a virtual machine, they need the QEMU guest agent
installed and turned on in it. Majakka shows its IPv4 addresses, or its IPv6 addresses if it has none, without those of
the loopback, links and Docker.

### The console

The button with a screen opens the console of a running guest in a window of its own: noVNC for a virtual machine, and
xterm.js for a container. It is the console of the web interface of Proxmox VE, at the address of the host in Majakka,
so your browser has to reach that, and it asks you to sign in there with your own account. Majakka's API token is not
used for it.

### ISO images

A click on a green disc ejects the ISO image, after asking. A click on a grey one goes to a page with the ISO images on
the storages of the host that hold them. **Put it in the CD drive** puts the one you choose in the first empty CD drive,
after asking. A virtual machine without a CD drive shows "no CD drive": add one in Proxmox VE first. It works while the
guest runs, too.

Tokens that Majakka created before version 0.1.13 of this plugin lack the privileges to change ISO images and to ask guest
agents: the panel says so. The key in the row of the host creates a new token with all that is needed.

Proxmox VE leaves out bridges if the token lacks the privilege `SDN.Audit`. Tokens that Majakka created before
version 0.1.7 of this plugin do, and the panel says so. The key in the row of the host creates a new one.

In a cluster, each host only shows its own node. Add every node as a host to see them all.

## Actions

They run as jobs, and wait until Proxmox VE is done. All but `pve.connect` and `pve.images` can be steps in workflows.

| Action | What it does |
|---|---|
| `pve.list` | Read the state. Also creates the API token if there is none yet |
| `pve.connect` | Create a new API token, in place of the one that Majakka created before |
| `pve.start` | Start guests |
| `pve.stop` | Shut guests down, or stop them at once |
| `pve.restart` | Shut guests down and start them again |
| `pve.iso` | Put an ISO image in the CD drive of a virtual machine, such as `local:iso/debian-13.iso`, or eject it |
| `pve.images` | Go to the ISO images that a virtual machine can use. Only for the button in the table |

A guest that does not shut down in time, usually because it has no guest agent and ignores the power
button, keeps running, and the job says so.

## When a host restarts

The plugin tells Majakka which virtual machines and containers run on a host. So Majakka can say what else stops when
that host restarts, such as after updates: before a workflow runs, in the job, and under **Linked Items** in the settings
of the host. If a guest is a host in Majakka too, what runs on it counts as well. Majakka recognizes it by its address,
or else by its name. For the address, a virtual machine needs the QEMU guest agent.

## What it keeps

What was last read and the certificate of the API (which is public) are in the plugin's cache.
The API token is in the host vault, and is deleted with the host.

Deleting a host in Majakka does not change anything on Proxmox VE. To remove what Majakka created there:

```sh
pveum user delete majakka@pve
pveum role delete Majakka
```
