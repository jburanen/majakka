# Oxidized

Shows the network devices that [Oxidized](https://github.com/ytti/oxidized) backs up: when each was first and last
backed up, whether that worked, and statistics. It also manages the list of nodes, if that is a file such as `router.db`.

## Setup

1. Add the server or Docker host that runs Oxidized as a host in Majakka, with SSH.
2. Give it the tag `oxidized`, or choose the plugin in the settings of the host.
3. Open **Oxidized** in the sidebar and read the nodes.

The host needs `curl` and `awk`, and Oxidized needs its web interface (`oxidized-web`, the setting `rest` or
`extensions.oxidized-web`). Majakka asks the API **from the host itself**, over SSH, so it can stay on `127.0.0.1`.

Majakka looks for the configuration of Oxidized in its Docker container, its systemd service, `/etc/oxidized` and the home
folders of the users. If yours is elsewhere, enter **Configuration file** or **Address of the API** in the settings of
the plugin.

## The pages

| Panel | What it does |
|---|---|
| Backups | How many nodes are backed up, failed, late or waiting, and how long a backup takes |
| Nodes by status, Nodes by model | Rings. Click a part to see only those nodes in the table |
| Nodes | Each node with its host in Majakka, status, first and last backup, and statistics. Back up, add and remove nodes, and let Oxidized load its list again |
| Backups (page of a node) | All times and statistics of one node |
| Settings (page of a node) | Its fields in the list |

- **First backup** is the oldest version that Oxidized kept, and **last change** the newest. Outputs without versions, such as
  `file`, have no first backup.
- **Last backup** is the last one that worked, also if nothing had changed. Oxidized forgets it when it restarts, so
  Majakka remembers it.
- **Late** means that the last good backup is older than two intervals of Oxidized and an hour.
- **Statistics** count from the last start of Oxidized. Versions up to 0.19 do not say in their API how nodes did, so
  Majakka reads the page with the statistics. That page does not show groups: nodes with the same name in two groups have no
  statistics there.

## The list of nodes

The API of Oxidized cannot add, change or remove nodes, so Majakka changes the file, and then lets Oxidized load it again.

- This works with the source `csv`, with a single character between the fields. With another source, such as LibreNMS over HTTP, SQL
  or an encrypted file, the nodes are shown and can be backed up, but the list is changed there.
- Only the fields that you change are written, on the line of that node. Comments and other lines stay as they are. The
  file before the last change is next to it, as `router.db.majakka.bak`. It holds the same passwords, with the same permissions.
- If the file changed since you opened the form, nothing is written.
- If Oxidized leaves out a node, for example because it does not know the model, the job fails and names it.

**Passwords in the file never reach Majakka.** They are replaced on the host before a line is read, and the form only says
whether one is set. A new password that you enter goes to the host over SSH and is not stored or logged by Majakka. It is
part of a command there, so for a moment other users of that host may see it in the list of processes.

## Hosts

A node with the name or address of a host in Majakka links to that host, and counts as a scheduled backup in the
**Backups** column of the Hosts page. It does not have to be one: nodes without a host work the same.

## Actions

| Action | In workflows | What it does |
|---|---|---|
| `oxidized.list` | yes | Reads the nodes. Changes nothing |
| `oxidized.backup` | yes | Backs up the given nodes and waits up to 5 minutes for the results |
| `oxidized.reload` | yes | Lets Oxidized load its list again |
| `oxidized.add`, `oxidized.change`, `oxidized.remove` | no | Change the file with the nodes |

## What it stores

The last answer of Oxidized (without passwords), and the time of the last good backup of each node. The backups themselves stay in Oxidized.
