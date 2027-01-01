# Proxmox VE

Shows the virtual machines, LXC containers, storage and networks of Proxmox VE, starts, stops
and restarts guests, opens their consoles, changes the ISO images in their CD drives, and takes snapshots of
them before updates. It uses the Proxmox VE API.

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
| Role | `Majakka` | `Datastore.Audit`, `SDN.Audit`, `Sys.Audit`, `Sys.Modify`, `VM.Audit`, `VM.Config.CDROM`, `VM.Config.HWType`, `VM.Config.Options`, `VM.Console`, `VM.PowerMgmt`, `VM.Snapshot`, and `VM.GuestAgent.Audit` (`VM.Monitor` before Proxmox VE 9): see everything, start and stop guests, open their consoles, change the disc in their CD drives, whether they share their clipboard, and when they start at boot (see below for `Sys.Modify`), make and delete snapshots (but not go back to one), and ask their guest agents for their addresses |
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
| Proxmox hosts | Click a host to choose it: the other panels on the same page are about that one, the first one at first. Version (the one on the Hosts page), uptime, and how many virtual machines and containers run on each host, such as 17 (of 27), how much of its RAM and CPU cores is configured for guests (see below), and why it could not be read if that failed. Buttons refresh it, and create a new API token. The button with an i opens the Host details, see below |
| Virtual machines and containers | The guests of the chosen host. **State**: a green check is running, a red X is stopped, and a clock means that it is starting or stopping now. **CPUs** of a virtual machine are all of them, then sockets and cores, such as 12(2,6). **ISO** is a green disc if an ISO image or a CD is in its drive (point at it for the name), and a grey one if not: see below. **Agent** says whether the QEMU guest agent is turned on in a virtual machine. **Start at boot** says whether a guest starts with its host, and its order (point at it for the delays). The pencil changes that, see below. **IP address** is what a running guest has: virtual machines say it with their guest agent. **Network** (hidden at first) is what its network cards are on, with their VLAN. **Majakka host** is the host in Majakka that a guest is, with a link that opens its Host details, or a button to add it, see below. With buttons to open the console, and to start, shut down, restart and force stop each one. Or select several. Each of these asks first. **Restart** of a guest that is a host in Majakka opens the drawer to reboot that host, with what else stops. There, Majakka signs in to the host to reboot it, or with **Reboot via Proxmox VE**, Proxmox VE restarts the guest. Of others, and of several at once, Proxmox VE restarts them. **Force stop** is for guests that do not react: it is like pulling the plug |

All rows of the table of guests are about the chosen host, so its column Host is hidden. The button at the end of the
column titles turns it on.

These are in the Host details of a Proxmox host, each in a group of its own:

| Group | What it shows |
|---|---|
| Boot sequence | The guests that start with the host, from top to bottom in the order in which Proxmox VE starts them, with their startup delay. Those with the same order start together, and are in one box. A green check is running now, and a red X is stopped |
| Storage | The storage of the host: a bar of how full it is, yellow from 75% and red from 95%, and how much is used of its size, in whole GB. Type, Status and Shared are hidden columns |
| Networking | The bridges, bonds and other interfaces of the host, and the VMs and LXC containers with a network card on them. The buttons **Active** (on at first), **With IP** and **Assigned to VM** show only the interfaces that fit all of those that are on. Addresses, gateways and ports are hidden columns |

The panels of the page can be added to the dashboard, and the groups of the Host details cannot. While someone looks at them, they are read again about every
15 seconds. Otherwise this happens along with the regular refresh of the hosts, or on the schedule under
**Plugins → Settings**.

The networks and ISO images of guests are in the configuration of each one, so those are read at most once a
minute, or when you refresh the host. An image with settings from cloud-init does not count as an ISO image. A guest is shown on the bridge it is
connected to, and also on an interface for its VLAN on that bridge, such as `vmbr0.10`. It is not shown on the ports
below the bridge.

The Topology page of Majakka has the same interfaces, if they are active or used, with the ports below their bridges.

The addresses of guests are read along with their configuration. Of a virtual machine, they need the QEMU guest agent
installed and turned on in it. Majakka shows its IPv4 addresses, or its IPv6 addresses if it has none, without those of
the loopback, links and Docker.

### RAM and CPU cores configured for guests

The panel Proxmox hosts shows how many percent of the RAM and the CPU cores of a host its guests are configured to have,
all together. That is not what they use. Guests that are stopped count, as they can be started, and templates do not. Point
at a percentage for the numbers behind it, and how much of that is for guests that are running.

- **RAM** is the most that each guest can have. For a virtual machine with ballooning, that is its maximum.
- **CPU cores** are compared with the CPUs that Proxmox VE counts in the host, which includes the threads of each core. More
  than 100% is usual, as guests rarely need all of theirs at once. Containers without a limit can use every core, so they
  are not counted, and the tooltip says how many there are.

RAM is yellow from 80% and red from 95%, and CPU cores are yellow from 150% and red from 175%. Change that under
**Plugins → Settings**.

### The console

The button with a screen opens the console of a running guest in a window of its own: the screen of a virtual machine, or
the terminal of a container. Only operators and administrators have it.

Majakka connects to Proxmox VE with its API token, and passes the console on to your browser. So you do not have to sign in
to Proxmox VE, and your browser does not have to reach it. It also means that Proxmox VE does not check who you are: every
operator can open the console of every guest, and the tasks in Proxmox VE say `majakka@pve`. Who opened which console is in
the activity log of Majakka, as `pve.console`. What is typed or shown is not kept.

- A console closes when your session in Majakka ends, or when you may no longer use it.
- A reverse proxy in front of Majakka has to pass on WebSockets. Use HTTPS, as for all of Majakka: people type passwords here.
- Older versions of Proxmox VE do not give the terminal of a container to API tokens. Majakka then shows it as a picture, in
  which you cannot select text.

Tokens that Majakka created before version 0.1.25 of this plugin lack the privilege `VM.Console`. The key in the row of the
host creates a new one.

#### Copy and paste

**Paste** opens a box for a text. Over HTTPS, and if your browser allows it, what is on your clipboard is in it already.

- **Type it** works with every virtual machine, also on a sign-in screen or in an installer. Majakka presses the keys one by
  one, about 50 characters a second at most. Choose the keyboard layout that is set *in the virtual machine*, or some characters come out
  wrong. There are US, UK, German, and Swedish and Finnish. Caps Lock has to be off there.
- **Put on its clipboard** is there if the virtual machine shares its clipboard. What you copy in it, you get with
  **Copy**. Nothing goes either way until you press a button.
- In the terminal of a container, select a text to copy it. **Paste** needs no layout there.

To share the clipboard of a virtual machine:

1. Install the SPICE guest tools in it: the package `spice-vdagent` on Linux, where it usually needs a desktop, or
   [those for Windows](https://www.spice-space.org/download.html).
2. Turn on **Share the clipboard with the console** with the pencil in its row. That needs Proxmox VE 8.1 or later, and a
   display that is not a serial port.
3. Restart it with Majakka's button, and **Reboot via Proxmox VE** if Majakka asks, or shut it down and start it again. Restarting from inside it is not enough.

SPICE viewers then no longer share the clipboard with it. With a version of QEMU or of the machine before 10.1, Proxmox VE cannot migrate it while it
runs. Tokens that Majakka created before version 0.1.27 of this plugin lack the privilege for the setting,
`VM.Config.HWType`. It also allows other changes to the hardware. The key in the row of the host creates a new one.

#### In Proxmox VE, with the user's own account

An administrator can choose for each host that consoles open in Proxmox VE itself, in the **Host details** under
**Proxmox VE settings**. The button then opens the window of Proxmox VE, noVNC or xterm.js, in which users are signed in
with single sign-on. So Proxmox VE decides who may open which console, and has their own account in its log. Majakka's own
console is off for that host.

What it needs:

- A realm of the type OpenID Connect in Proxmox VE, under **Datacenter → Permissions → Realms**, that works on its sign-in page.
- The identity provider has the address of the web interface as a redirect URI, such as `https://pve.example.lan:8006`. If
  that is not the address of the host in Majakka, enter it in the settings. It has to lead to this host itself, and not to
  another node of the cluster.
- Users, or their groups, have a role in Proxmox VE with `VM.Console` on the guests.
- Their browser reaches Proxmox VE, and trusts its certificate.

How it goes:

1. The first time, the window goes to the identity provider, and from there to the main page of Proxmox VE. Majakka asks
   meanwhile to go on: press **Open the console** once you see that you are signed in. It opens in
   a window of its own, and you can close the first one.
2. For almost two hours after that, or until you close the browser, consoles of the same host open at once. Proxmox VE ends a
   session after two hours.
3. If a console does not open, for example because you signed out in Proxmox VE, press its button again within a minute. Majakka then
   lets you choose to sign in again.

Proxmox VE uses the account that is signed in in this browser, also if that is another one than in Majakka. A console stays open
when your session in Majakka ends. In the activity log, `pve.console` means that Majakka sent you there, not that Proxmox VE
let you in.

### Starting guests at boot

The pencil in the row of a guest opens a drawer to choose whether it starts with its host, its order, its startup delay,
and how long it gets to shut down. Templates never start, so they have none.

Proxmox VE starts the guests with the lowest order first, and those without one last. Guests with the same order start
together, without waiting until the others have started. They do so by their ID, each after the startup delay of the one
before: 3 seconds after a virtual machine and none after a container, if it has none of its own. How many can be starting at
the same time is limited by the setting for the maximum number of workers of the datacenter. The next order only begins once all of the one before have started. That means that Proxmox VE
has started them, not that what runs in them is ready: use a startup delay for that. Guests that the high availability
of a cluster manages are started by that, and not in this sequence. Majakka does not know which ones those are.

To change the order and delays of a virtual machine, Proxmox VE wants the privilege `Sys.Modify` on `/`. It allows more
than that, such as changing the network settings of the host. Majakka uses it for nothing else. Without it, you can still
turn the start at boot on and off, and change all of it for containers.

Tokens that Majakka created before version 0.1.24 of this plugin lack the privileges for this, `VM.Config.Options` and
`Sys.Modify`. The key in the row of the host creates a new one.

### Adding guests as hosts

The plus in the row of a guest opens the form for a new host, with its name, address, OS type (Linux or Windows) and tags
filled in. Check them and enter its login: nothing is saved before you do. Without an address, the name of the
guest is filled in instead. Guests that are hosts already show the name of the host in place of the plus. A click on it
opens its Host details.

Majakka finds out which host a guest is in this order. The names may differ:

1. By address: one of the guest is that of the host, or what the name of the host has in DNS. The guest agent or Proxmox VE
   says the addresses of a guest that runs. Otherwise those count that are set in Proxmox VE, for a container or with
   cloud-init.
2. Without any address of the guest: by what its name has in DNS.
3. By name, if the addresses that are known do not say otherwise.

If more than one host fits, it takes none. A virtual machine without a guest agent, with an address from DHCP and a name
that DNS does not know, can only be found by name: install the guest agent in it. DNS is asked at most every ten minutes.

### ISO images

A click on a green disc ejects the ISO image, after asking. A click on a grey one lists the ISO images on the
storages of the host that hold them. **OK** puts the one you choose in the first empty CD drive. A virtual machine without a CD drive shows "no CD drive": add one in Proxmox VE first. It works while the
guest runs, too.

Tokens that Majakka created before version 0.1.13 of this plugin lack the privileges to change ISO images and to ask guest
agents: the panel says so. The key in the row of the host creates a new token with all that is needed.

Proxmox VE leaves out bridges if the token lacks the privilege `SDN.Audit`. Tokens that Majakka created before
version 0.1.7 of this plugin do, and the panel says so. The key in the row of the host creates a new one.

In a cluster, each host only shows its own node. Add every node as a host to see them all.

## Actions

They run as jobs, and wait until Proxmox VE is done. All but `pve.connect`, `pve.images`, `pve.add_host`, `pve.boot`, `pve.clipboard`, `pve.console`, `pve.host_settings` and `pve.backup` can be steps in workflows.
Their fields suggest the guests of the chosen hosts.

| Action | What it does |
|---|---|
| `pve.list` | Read the state. Also creates the API token if there is none yet |
| `pve.connect` | Create a new API token, in place of the one that Majakka created before |
| `pve.start` | Start guests |
| `pve.stop` | Shut guests down, or stop them at once |
| `pve.restart` | Shut guests down and start them again |
| `pve.snapshot` | Take snapshots of guests. They are called `majakka-manual-` and the time, and Majakka does not delete them |
| `pve.iso` | Put an ISO image in the CD drive of a virtual machine, such as `local:iso/debian-13.iso`, or eject it |
| `pve.console` | In the activity log: someone opened the console of a guest |
| `pve.clipboard` | Change whether the console of a virtual machine shares its clipboard. Only for the drawer |
| `pve.host_settings` | Choose where the consoles of a host open. Only for the Host details |
| `pve.boot` | Change whether a guest starts with its host, and when. Only for the drawer |
| `pve.images` | Choose one of the ISO images that a virtual machine can use. Only for the button in the table |
| `pve.add_host` | Go to the form for a new host, filled in for a guest. Only for the button in the table |
| `pve.backup` | In the activity log: the snapshot that Majakka took before updates |

A guest that does not shut down in time, usually because it has no guest agent and ignores the power
button, keeps running, and the job says so.

## Backup jobs of guests

The backup jobs of the datacenter (**Datacenter → Backup** in Proxmox VE) count for the guests that are hosts in Majakka
too: the column **Backups** on the Hosts page has how many of them include the guest, added to what other plugins know,
such as Restic. It is yellow if there is none at all.

- Proxmox VE itself says which guests a job includes, also for a pool, or all guests but a few. Jobs that are turned off,
  and guests of which no disk is in the backup, do not count.
- They are read at most once a minute, along with the networks of the guests. If they cannot be read, nothing is said.
- Whether the backups worked is not checked. Proxmox VE has no schedule for snapshots, so those that a script on the
  host takes are not known.
- Majakka has to know which host a guest is: see [Adding guests as hosts](#adding-guests-as-hosts).
- Not to count them, turn off the data point in the settings of the plugin, under **Data Enrichment**.

## Snapshots before updates

Under **Plugins → Settings**, **Take a snapshot before installing updates** (off at first) makes Majakka take a snapshot
of a guest before a job installs updates on it: packages, Windows updates, or new images of its containers. That is for
guests that are hosts in Majakka too, on a Proxmox host that this plugin uses.

- That is the usual choice. For each job you can choose otherwise, in the question of the button that installs updates, and
  in each step of a workflow that does so.
- It is of the disks, without the memory, and once for each job. The job says which one was taken. With a guest agent,
  Proxmox VE has the guest write everything to its disks first.
- If it fails, nothing is installed on that host.
- A guest that cannot have snapshots, because of its storage, is updated without one, and the job says so.
- They are called `majakka-` and the time in UTC. Majakka keeps the newest three, or as many as you set, and deletes its
  older ones after a new one. It never deletes others, nor those of `pve.snapshot`.
- To go back to one, use Proxmox VE.
- Tokens that Majakka created before version 0.1.17 of this plugin lack the privilege for it, `VM.Snapshot`. The key in
  the row of the host creates a new one.

## When a host restarts

The plugin tells Majakka which virtual machines and containers run on a host. So Majakka can say what else stops when
that host restarts, such as after updates: before a workflow runs, in the job, and under **Linked Items** in the settings
of the host. If a guest is a host in Majakka too, what runs on it counts as well. How Majakka
recognizes it is under [Adding guests as hosts](#adding-guests-as-hosts).

## What it keeps

What was last read and the certificate of the API (which is public) are in the plugin's cache.
The API token is in the host vault, and is deleted with the host.

Deleting a host in Majakka does not change anything on Proxmox VE. To remove what Majakka created there:

```sh
pveum user delete majakka@pve
pveum role delete Majakka
```
