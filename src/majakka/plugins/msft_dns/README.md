# Windows DNS

Shows the zones and entries of Windows DNS servers, adds, changes and removes them, and pings what
the entries point to.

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
| Zones | All zones, and how many of the entries that are pinged answer. Click a zone for its entries. The bin removes a zone |
| DNS servers | Reads a server again, and shows when that was last done |
| Add a zone | Creates a primary zone, in Active Directory or in a file. For a reverse zone, enter the network, such as `192.0.2.0/24` |
| Entries (page of a zone) | The entries, to change with the pencil or remove with the bin. Select rows to remove several, or to turn their pings on or off |
| Add an entry (page of a zone) | Adds an entry |

Majakka adds and changes entries of the types A, AAAA, CNAME, MX, NS, PTR, SRV and TXT. Others are only
shown, and can be removed, except the SOA entry. The type of an entry cannot be changed. Entries can only be
changed in primary zones. Of secondary zones they are shown, and of stub zones and forwarders there are none.

- A name without a dot in a value is in the same zone: `web` in `example.lan` is `web.example.lan.`
- To give an entry another name, Majakka adds the new one and then removes the old one.
- Adding an A entry does not add its PTR entry, and removing it does not remove that.
- A zone in Active Directory is removed from **all** DNS servers that have it. Majakka cannot undo that.

Zones that Windows creates by itself, and trust anchors, are left out.

## Ping

Majakka itself sends the pings, not the DNS server, about once a minute. The bubble of an entry is:

- green if it answers
- red if it does not. Next to it is the day when it last answered, as year/month/day, such as 26/3/9, or
  "never" if it has not answered since Majakka started to ping it. Days are in the time zone of the
  container: UTC, unless you set `TZ`
- a grey ring until the first ping is done, or if Majakka is not allowed to ping

| Type | What is pinged |
|---|---|
| A, AAAA | The address |
| CNAME, MX, NS, SRV | The machine they name. Majakka looks it up in the zones of the same server, or else asks its own DNS server |
| PTR | The address that the entry is about |

Other types are not pinged, and neither are addresses such as `127.0.0.1`. Many machines, such as Windows clients,
do not answer to ping even though they work.

Pings are on by default. You can turn them off:

- for everything, with **Ping the entries** in the settings of the plugin
- for a zone, by selecting it in Zones or with the button on its page
- for an entry, by selecting it or on its page. If its value changes, for example because of DHCP, the choice stays

## Actions

| Action | In workflows | What it does |
|---|---|---|
| `msft-dns.list` | yes | Reads all zones and entries. Changes nothing. Also runs with the regular refresh |
| `msft-dns.add_entry`, `msft-dns.remove_entry` | yes | Adds or removes one entry |
| `msft-dns.edit_entry`, `msft-dns.remove_entries` | no | What the page of a zone uses |
| `msft-dns.add_zone` | yes | Creates a primary zone |
| `msft-dns.remove_zone` | no | Removes a zone with its entries |
| `msft-dns.open` | no | The pencil. Changes nothing |
| `msft-dns.ping_on`, `msft-dns.ping_off` | no | Changes what Majakka pings, and nothing on the server |

All changes on a server are jobs. The activity log has their names and values, so do not put secrets in TXT entries.

## What it stores

- In its cache, the zones and entries as they were last read. The DNS server stays the only source.
- In its store, which zones and entries are not pinged, and when each address last answered.

It contacts the DNS servers over WinRM, and pings the addresses in the zones. Names outside of the zones,
such as the target of a CNAME on the internet, are looked up and pinged too.
