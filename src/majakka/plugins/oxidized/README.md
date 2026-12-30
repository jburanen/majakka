# Oxidized

Shows the network devices that [Oxidized](https://github.com/ytti/oxidized) backs up: when each was first and last
backed up, whether that worked, and statistics. It shows and compares the versions of their configurations, and manages the
list of nodes, if that is a file such as `router.db`.

## Setup

Oxidized does not have to be a host in Majakka: it is often a container. In the settings of the plugin, enter:

1. **Address of the API**, such as `http://oxidized.example.lan:8888`: where Majakka reaches the web interface of Oxidized
   (`oxidized-web`, the setting `rest` or `extensions.oxidized-web`). For a container, publish the port, or put it in a Docker
   network that Majakka is in too, and use its name. It has to listen on `0.0.0.0` in the container, not on `127.0.0.1`.
   If Oxidized has a `url_prefix`, the address ends with it: `http://oxidized.example.lan:8888/prefix`.
2. **Docker host**, only to add, change and remove nodes: the host in Majakka that runs the container, or Oxidized itself.
   See [The list of nodes](#the-list-of-nodes).

Then open **Oxidized** in the sidebar and read the nodes. From then on, Majakka reads them along with the hosts, or on the
schedule in the settings.

**The API has no sign-in and no encryption.** Whoever reaches the port can see the backed up configurations, so only let
Majakka and those who need it reach it. An address with `https://` works too, such as of a proxy, if the system trusts its
certificate.

## The pages

| Panel | What it does |
|---|---|
| Backups | How many nodes are backed up, failed, late or waiting, and how long a backup takes |
| Nodes by status, Nodes by model | Rings. Click a part to see only those nodes in the table |
| Nodes | Each node with its host in Majakka, status, first and last backup, and statistics. Back up, add and remove nodes, and let Oxidized load its list again |
| Backups (page of a node) | All times and statistics of one node |
| Versions (page of a node) | Each version of its configuration, to show it, or what changed in it |
| Configuration (page of a version) | That version, or two versions side by side. Choose any two |

The fields of a node in the list are in a drawer on the right: its pencil opens it, and **Add a node** above the table.

- **First backup** is the oldest version that Oxidized kept, and **last change** the newest. Outputs without versions, such as
  `file`, have no first backup.
- **Last backup** is the last one that worked, also if nothing had changed. Oxidized forgets it when it restarts, so
  Majakka remembers it.
- **Late** means that the last good backup is older than two intervals of Oxidized and an hour. The interval is in its
  configuration, so this needs the Docker host.
- **Statistics** count from the last start of Oxidized. Versions up to 0.19 do not say in their API how nodes did, so
  Majakka reads the page with the statistics. That page does not show groups: nodes with the same name in two groups have no
  statistics there.

## Versions

Oxidized makes a version each time the configuration of a node changed. That needs an output with versions, such as `git`.
With `file`, there is only the last configuration.

- **Show changes** compares a version with the one before it. On the page that opens, choose any other two. The older one is
  always on the left. Turn on **Whole file** to see the lines that did not change too.
- Majakka reads configurations from Oxidized when a page shows them. It does not store them.
- **Everyone who can open this plugin can see the configurations**, also with the role read-only.
- **What looks like a secret is hidden**: passwords, keys, SNMP communities and the like. If one is another than in the version
  that you compare with, it says `<hidden, changed>`. This goes by common names and commands, so it can miss some. To keep
  secrets out of the backups themselves, use `remove_secret` in the configuration of Oxidized.

## The list of nodes

The API of Oxidized cannot add, change or remove nodes, so Majakka changes the file on the **Docker host**, over SSH, and then
lets Oxidized load it again. Majakka looks for the configuration in the volumes of the container, or for an Oxidized without
one, its systemd service, `/etc/oxidized` and the home folders. If yours is elsewhere, enter **Configuration file**. Without a
Docker host, the list is only shown.

- The file has to be in a folder or volume of the host, not only in the container.

- This works with the source `csv`, with a single character between the fields. With another source, such as LibreNMS over HTTP, SQL
  or an encrypted file, the nodes are shown and can be backed up, but the list is changed there.
- Only the fields that you change are written, on the line of that node. Comments and other lines stay as they are. The
  file before the last change is next to it, as `router.db.majakka.bak`. It holds the same passwords, with the same permissions.
- If the file changed since you opened the drawer, nothing is written.
- If Oxidized leaves out a node, for example because it does not know the model, the job fails and names it.

**Passwords in the file never reach Majakka.** They are replaced on the host before a line is read, and the drawer only says
whether one is set. A new password that you enter goes to the host over SSH and is not stored or logged by Majakka. It is
part of a command there, so for a moment other users of that host may see it in the list of processes.

## Hosts

A node with the name or address of a host in Majakka links to that host, and counts as a scheduled backup in the
**Backups** column of the Hosts page, unless the interval of Oxidized is 0. It does not have to be one: nodes without a host
work the same.

## Actions

In workflows, the fields suggest the nodes.

| Action | In workflows | What it does |
|---|---|---|
| `oxidized.list` | yes | Reads the nodes. Changes nothing |
| `oxidized.backup` | yes | Backs up the given nodes and waits up to 5 minutes for the results |
| `oxidized.reload` | yes | Lets Oxidized load its list again |
| `oxidized.add`, `oxidized.change`, `oxidized.remove` | no | Change the file with the nodes |

## What it stores

The last answer of Oxidized (without passwords), and the time of the last good backup of each node. The configurations themselves stay in Oxidized.
