# Windows DNS

Shows the zones and entries of Windows DNS servers that use Active Directory, adds, changes and removes them, and pings the
A entries.

## What you need

- A Windows Server with the DNS Server role, and its PowerShell module DnsServer. That module comes
  with the management tools of the role.
- The server as a host in Majakka, with the OS type **Windows**. Majakka signs in over WinRM.
- This plugin on that host: select it there, or give the host the tag `msft-dns`.
- An account that may manage DNS: an administrator of the server, or on a domain controller a member of
  the group **DnsAdmins** that may also use WinRM. Domain controllers have no local accounts, so use a
  domain account there.

With several DNS servers that share zones in Active Directory, one of them as a host is enough. If you add
more, each shows its own copy.

## The pages

| Panel | What it does |
|---|---|
| Ping results, Entries by type, Entries per forward zone, Entries per reverse zone | Rings about the chosen server: how many of the entries that are pinged answer, and what its zones hold |
| Zones | The zones of the chosen server, and how many of the entries that are pinged answer. The buttons beside the search box show only forward or reverse zones, or forwarders. Click a zone for its entries, or its pencil to edit it. Click the star of a zone to keep it at the top, for you |
| DNS servers | Click the row of a server to see its zones: the other panels are about that one, and name it in their titles. The arrow reads it again, and shows when that was last done |
| Entries (page of a zone) | The entries, to change with the pencil or remove with the bin. Select rows to remove several |
| DNS servers (page of a zone) | Those that have this zone. Click one to see its copy |

What you add or edit slides in from the right, in a drawer with its own **Save**:

| Drawer | What it does |
|---|---|
| **Add Zone** | Creates a primary zone on a server, replicated to all DNS servers of the domain or the forest. For a reverse zone, enter the network, such as `192.0.2.0/24` |
| Zone (its pencil) | Changes to which DNS servers a primary zone in Active Directory is replicated, which **dynamic updates** it takes (whether machines may register their own entries), and whether its entries are pinged. **Delete zone** deletes it with all of its entries, after a question. If the zone is in Active Directory, that syncs the deletion to the other DNS servers that have it |
| **Add Entry** (page of a zone) | Adds an entry on the chosen server |
| Entry (its pencil) | Changes its name, value and TTL, and whether it is pinged |

A zone in a file on one server is not replicated, and cannot take only secure updates.

On the dashboard, Zones follows DNS servers too. Or enter a server in its settings, to always show that one. You can add
it more than once.

Majakka adds and changes entries of the types A, AAAA, CNAME, MX, NS, PTR, SRV and TXT. Others are only
shown, and can be removed, except the SOA entry. The type of an entry cannot be changed. Entries can only be
changed in primary zones. Of secondary zones they are shown, and of stub zones and forwarders there are none.

- A name without a dot in a value is in the same zone: `web` in `example.lan` is `web.example.lan.`
- To give an entry another name, Majakka adds the new one and then removes the old one.
- Adding an A entry does not add its PTR entry, and removing it does not remove that.
- A zone in Active Directory is removed from **all** DNS servers that have it. Majakka cannot undo that.

Zones that Windows creates by itself, and trust anchors, are left out.

## System zones and entries

With **Hide system zones and entries** in the settings of the plugin, which is on by default, the pages show only A and
PTR entries. They also leave out what Active Directory keeps in DNS: zones and names that start with `_`, such as
`_msdcs.example.lan` or `gc._msdcs`, and those called DomainDnsZones or ForestDnsZones. The pages say how many are
hidden. What is hidden is not pinged. It stays on the server, and is still removed along with its zone.

## Ping

Majakka itself sends the pings, not the DNS server: once a minute, unless you set another **Ping interval in seconds** in
the settings of the plugin. New entries are pinged within seconds, also with a long interval. The power button of an entry
shows the result, with more in its tooltip:

- green: it answers
- orange with a "!": it does not. Next to it is the day when it last answered, as year/month/day, such as 26/3/9, or
  "never" if it has not answered since Majakka started to ping it. Days are in the time zone of the
  container: UTC, unless you set `TZ`
- white: the first ping is not done yet, or Majakka is not allowed to ping
- gray: pings are off. Click it to turn them on
- dimmed: it cannot be pinged, or pings are off for its zone

Only A entries are pinged, at their own address. Addresses such as `127.0.0.1` are left out. Many machines, such as
Windows clients, do not answer to ping even though they work.

Pings are on by default. You can turn them off:

- for everything, with **Ping A entries** in the settings of the plugin
- for a zone, with the power button in its row in Zones, or in its drawer
- for an entry, with the power button in its row, or in its drawer. If its value changes, for example because of DHCP, the choice stays
- for several entries, by selecting them and pressing the green or gray power button above the table

In Zones, the power button only says whether pings are on for the zone. Next to it is how many of its entries answer.

## Actions

In workflows, the fields suggest the zones of the DNS server.

| Action | In workflows | What it does |
|---|---|---|
| `msft-dns.list` | yes | Reads all zones and entries. Changes nothing. Also runs with the regular refresh |
| `msft-dns.read_zone` | yes | Reads one zone. The output has an entry on each line: `web A 192.0.2.10`. `@` is the zone itself |
| `msft-dns.check_zone` | yes | Whether the server has a zone, of any kind, also a forwarder: the output is `present` or `missing` |
| `msft-dns.check_entry` | yes | Whether an entry is there: the output is `present` or `missing`. Without a value, any entry of that type will do |
| `msft-dns.compare_zone` | yes | Compares a zone with a list like that of `read_zone`. The output is `same`, or what differs |
| `msft-dns.add_entry`, `msft-dns.remove_entry` | yes | Adds or removes one entry |
| `msft-dns.edit_entry`, `msft-dns.remove_entries` | no | What the page of a zone and its drawers use |
| `msft-dns.add_zone` | yes | Creates a primary zone |
| `msft-dns.edit_zone` | no | Changes the replication and the dynamic updates of a zone |
| `msft-dns.remove_zone` | no | Removes a zone with its entries from the server. Active Directory syncs that to the others |
| `msft-dns.ping_on`, `msft-dns.ping_off` | no | Changes what Majakka pings, and nothing on the server |

`check_zone`, `check_entry` and `compare_zone` can also be conditions of **If**: choose them with **Add condition**, such as "A DNS zone is there". As a step of their own,
they fail if the zone or entry is missing or something differs, unless you turn that off. If the server cannot be asked, the step or the If
always fails. So do `check_entry` and `compare_zone` if there is no such zone, or its entries cannot be read: ask `check_zone` first. To compare zones of two servers, read both, and compare the two outputs in a condition. SOA entries are left out.

All changes on a server are jobs. The activity log has their names and values, so do not put secrets in TXT entries.

## What it stores

- In its cache, the zones and entries as they were last read. The DNS server stays the only source.
- In its store, which zones and entries are not pinged, and when each address last answered.

It contacts the DNS servers over WinRM, and pings the addresses of the A entries.
