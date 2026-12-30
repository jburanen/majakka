# Windows DHCP

Shows the scopes of Windows DHCP servers with their leases and reservations, adds, changes and removes scopes and
reservations, and pings the addresses in use. Only IPv4.

## What you need

- A Windows Server with the DHCP Server role, and its PowerShell module DhcpServer. That module comes
  with the management tools of the role.
- The server as a host in Majakka, with the OS type **Windows**. Majakka signs in over WinRM.
- This plugin on that host: select it there, or give the host the tag `msft-dhcp`.
- An account that may manage DHCP: an administrator of the server, or a member of its group **DHCP Administrators**
  that may also use WinRM.

## The pages

What you add or change is in a drawer on the right, with one Save: **Add Scope**, the pencil of a scope (which also deletes
it), **Add Reservation** on the page of a scope, and the pencil and + of an address.

| Panel | What it does |
|---|---|
| DHCP servers | Click the row of a server to see its scopes: the other panels are about that one, and name it in their titles. The arrow reads it again, and shows when that was last done |
| Add a scope | Creates a scope on the chosen server, with its excluded addresses, router, DNS servers, DNS domain and DNS search list |
| Server options | The DNS servers, DNS domain and DNS search list of the chosen server, for scopes that have none of their own. The pencil changes one of them in a drawer, on this server only: a failover partner keeps its own server options |
| Scopes | The scopes of the chosen server, such as 192.0.2.0/24, with a bar of how full they are, how many of the addresses in use answer to ping, their DNS servers, routers, lease time and description. DNS servers and routers that a scope inherits from the server options are grey, and say so on hover. The partner in failover is a column to turn on. The power button under Active activates or deactivates a scope. Click a scope for its addresses, and to change it |
| Options (page of a scope) | The DNS servers, DNS domain and DNS search list that the scope gives out, and whether they are its own or those of the server |
| DHCP servers (page of a scope) | Those that have this scope. Click one to see its copy, and its pencil to change the scope there |
| Addresses (page of a scope) | The leases and reservations. The + reserves the address of a lease for its device, the pencil changes a reservation, and the bin removes either. Select rows to remove several |

On the dashboard, Scopes follows DHCP servers too. Or enter a server in its settings, to always show that one. You can add
it more than once.

- **In use** counts the addresses of the range that cannot go to a new device: those that are leased, offered, reserved
  or in conflict. Excluded addresses are not part of the range. It is orange from 80%, and red from 90%.
- **Conflict** means that a device was offered the address, and found that another one already has it. Windows calls this
  a declined address (BAD_ADDRESS). Remove it once the other device is gone.
- **Excluded addresses** are parts of the range that the server does not give out. Change them with the pencil of the
  scope: single addresses or ranges with commas in between, such as `192.0.2.20 - 192.0.2.29, 192.0.2.35`.
- Expired leases are left out.
- A new scope is only activated once it has all of its options.
- The router, DNS servers, DNS domain and DNS search list are those of the scope itself. If they are empty, the server
  options apply.
- The DNS search list is option 119, the domains that a device adds to a short name it looks up. Windows does not use
  it, but many other systems do. Windows DHCP does not define this option, so Majakka defines it on the server the first
  time a scope gets one: as a list of bytes, as RFC 3397 wants. If someone defined it already as text (String), Majakka
  keeps that and writes the domains as text, with the separator that the value has now, or one per value if the
  definition allows several. Devices that expect RFC 3397 may not understand such a value. Other types it does not change.
- The address of a reservation cannot be changed in Windows. Majakka removes the old one and adds a new one, and puts the
  old one back if that is refused. Options and the like that you gave the reservation itself are lost.
- A device can go on using an address after its lease is removed, until it renews.

Server options, other scope options, policies, superscopes and IPv6 are not shown.

## Failover

Windows shares the leases of a scope in failover between both servers, but not changes to the scope and its reservations.
Majakka makes those on both servers, as one job with a result for each.

There is nothing to set up for this: the servers say which scopes are in failover, and with which server. Majakka only
needs a login for both, so add both as hosts with this plugin. It takes another host for the partner if that has the
same scope, in a failover relationship with the same name, and one of the two names the other as its partner, by its
name or address. If that is not certain, changes go to one server, and the page of the scope says so.

- If a scope is not the same on both servers, its page says what differs, and Scopes shows "(differs)". That happens after
  a change outside Majakka, or if one of the servers could not be reached. **Copy to** makes the scope on the partner
  the same as on the server whose page you are on. Reservations that only the partner has are then removed. To copy the
  other way, click the other server first.
- Majakka compares and copies the settings that you can change here, whether the scope is active, and the reservations.
  For all other options and policies, replicate the scope in the DHCP console.
- To make changes on one server only, turn off **Make changes on both failover partners** in the settings of the plugin.
- In a workflow, choose both servers as hosts.
- Windows refuses to delete a scope until its failover is ended. Majakka does not start or end failover.

## Ping

Majakka itself sends the pings, not the DHCP server: once a minute, unless you set another **Ping interval in seconds** in
the settings of the plugin. New addresses are pinged within seconds, also with a long interval. The power button of an
address shows the result, with more in its tooltip:

- green: it answers
- orange with a "!": it does not. Next to it is the day when it last answered, as year/month/day, such as 26/3/9, or
  "never" if it has not answered since Majakka started to ping it. Days are in the time zone of the
  container: UTC, unless you set `TZ`
- white: the first ping is not done yet, or Majakka is not allowed to ping
- gray: pings are off. Click it to turn them on
- dimmed: the address is not in use, or pings are off for its scope

Many devices, such as Windows clients and phones, do not answer to ping even though they work, or are asleep.

Pings are on by default. You can turn them off:

- for everything, with **Ping addresses in use** in the settings of the plugin
- for a scope, with the power button under Ping in its row in Scopes
- for an address, with the power button in its row
- for several addresses, by selecting them and pressing the green or gray power button above the table

## Actions

In workflows, the fields suggest the scopes of the DHCP server.

| Action | In workflows | What it does |
|---|---|---|
| `msft-dhcp.list` | yes | Reads all scopes, leases and reservations. Changes nothing. Also runs with the regular refresh |
| `msft-dhcp.add_reservation`, `msft-dhcp.remove_reservation` | yes | Adds or removes one reservation |
| `msft-dhcp.edit_reservation`, `msft-dhcp.remove_addresses` | no | What the page of a scope uses |
| `msft-dhcp.add_scope` | yes | Creates a scope with its options |
| `msft-dhcp.server_option` | no | Sets the DNS servers, DNS domain or DNS search list of the server |
| `msft-dhcp.enable_scope`, `msft-dhcp.disable_scope` | yes | Activates or deactivates a scope |
| `msft-dhcp.edit_scope` | no | Changes the name, range, excluded addresses, lease time and options of a scope. Only what differs is set |
| `msft-dhcp.copy_scope` | no | Makes a scope the same as on the failover partner. Runs on the server that is changed |
| `msft-dhcp.remove_scope` | no | Removes a scope with its leases and reservations |
| `msft-dhcp.ping_on`, `msft-dhcp.ping_off` | no | Changes what Majakka pings, and nothing on the server |

All changes on a server are jobs. The activity log has their names and addresses.

## What it stores

- In its cache, the scopes, leases and reservations as they were last read. The DHCP server stays the only source.
- In its store, which scopes and addresses are not pinged, and when each address last answered.

It contacts the DHCP servers over WinRM, and pings the addresses in use.
