# Nginx UI

Shows the sites of [Nginx UI](https://nginxui.com/) and who gets in to each, and protects them with rules: some networks get
in without a password, and everyone else signs in. It works for Nginx UI itself and for the nodes of its cluster.

It is another plugin than **Nginx**, which works on hosts over SSH, without Nginx UI. Use one of them for each nginx.

## Setup

Nginx UI does not have to be a host in Majakka: it is often a container. In the settings of the plugin, enter:

1. **Address**, such as `https://nginx-ui.example.lan`: where Majakka reaches Nginx UI. For a container, publish the port, or
   put it in a Docker network that Majakka is in too. If Nginx UI has a path in front, the address ends with it.
2. **Access token**: make one in Nginx UI, as an administrator. With the scope `api:read`, Majakka shows sites and rules. To
   change them, and to see users, it needs `api:write`. Such a token can also read what is secret in Nginx UI. Majakka
   keeps it encrypted.
3. **Trusted certificate**, only if the system does not trust the one of Nginx UI.

With an address that starts with `http://`, others in the network can read the token, so that needs a setting of its own.

Then open **Nginx UI** in the sidebar and read the sites. From then on, Majakka reads them along with the hosts, or on the
schedule in the settings.

## The pages

| Panel | What it does |
|---|---|
| Nginx UI | How many sites there are, are enabled, have a rule and are public |
| Sites by Access | A ring of all sites, also those that are off. Each counts once: as public if anyone gets in to a server of it, or else by its rule, access list or password file. Click a part to see only those sites |
| Sites by Type | A ring of all sites, by what visitors get: another server (reverse proxy), an app (FastCGI, uWSGI or SCGI), files on the server of nginx, or a redirect. A site with several counts as the first of these |
| Sites | Each site, who gets in, and what decides it. Protect sites, take rules away, turn sites on or off, or put them in maintenance |
| Rules | Each rule, its networks, its password file, and the sites that use it |
| Servers and locations (page of a site) | The same for each part of a site. Choose a rule for one of them |
| Who gets in (page of a rule) | The networks, the password file and the title of the sign-in. Rename the rule |
| Users (page of a rule) | Who can sign in. Add users, set passwords, and remove users |

- **Public** means that a server of an enabled site listens to others than its own machine, and has no rule, access list,
  password or `allow` and `deny` of its own. Servers that only send visitors on do not count. Majakka does not know of a
  firewall in front of nginx, or of limits in `nginx.conf` or in files that a site includes with `*`.
- The button next to a name opens the site in a new tab, at the port that nginx listens on, with https if it can. There is
  none for patterns such as `*.example.com`, and for sites that are off or that only their own machine reaches. If a container
  publishes another port, the address is wrong.
- **Maintenance** shows visitors the maintenance page of Nginx UI in place of the site. Also a site that was off is then on,
  with that page. Enable the site to end it.
- Majakka does not change sites that an ingress of Nginx UI makes.

## Rules

There are three types. Choose one when you add the rule: it cannot be changed later.

| Who gets in | Networks | Password |
|---|---|---|
| Networks or password | Get in without one | Everyone else signs in |
| Only networks | Everyone else is refused | None |
| Only password | Any | Everyone signs in |

A rule is a snippet of Nginx UI, such as `snippets/internal-or-auth.conf` of the first type. The second has only the lines
with `allow` and `deny`, and the third only those with `auth_basic`:

```nginx
satisfy any;

allow 192.0.2.0/24;  # office
allow 127.0.0.1;
deny  all;

auth_basic           "Restricted";
auth_basic_user_file /etc/nginx/.htpasswd;
```

- Snippets like these that are there already are rules too. One with `satisfy any` and other settings is listed, but only
  changed in Nginx UI.
- A change adds, replaces or removes only the lines that differ. Nginx UI tests each change with nginx, and puts the old file
  back if nginx refuses it.
- **Protecting a site** adds `include snippets/<rule>.conf;` to each of its servers, but not to those that only send visitors
  on, and `allow all;` (or `auth_basic off;`, if the rule only has a password) to locations for `/.well-known/acme-challenge`, so that Let's Encrypt can still renew certificates.
  Servers with access rules of their own are left alone.
- **Renaming a rule** makes the new snippet, changes the sites that use it, and then deletes the old one, so sites are never
  without it. Workflows that name the rule do not follow. Access Gate does not either: it only knows its own name.
- **Access lists of Nginx UI**: a rule of only networks takes the place of the one that a server has, and first says which
  networks get in with only one of them. The list itself stays in Nginx UI. The other types of rule leave a server with an
  access list alone, and locations keep theirs.
- **Locations can differ**: one with `allow`, `deny` or `auth_basic` of its own does not follow its server. The page of the
  site shows which do.
- A `return` or `rewrite` in a server answers before nginx looks at the rule.

**Mind the address that nginx sees.** Behind another proxy it can be that of the proxy, and in a container that of the gateway
of Docker, for every visitor. `172.16.0.0/12` includes the usual networks of Docker, so the page of the rule warns about it.
Look in the access log of nginx.

## Users

They are in the password file of the rule. Its name has to end in `.htpasswd`, and it has to be in the folder of nginx, as Nginx
UI only accepts users in such a file. Every rule and site that uses the file has the same users.

- Majakka makes the hash (SHA-512) and sends only that. It does not keep passwords or hashes.
- The hash works with nginx on Linux, but not on Windows, macOS or OpenWrt.
- Nginx UI keeps earlier versions of files, so older hashes stay in its history.
- With several servers, a password is set on each that has the rule. The page shows where users are missing or differ.

## In place of Access Gate

The plugin [Access Gate](https://github.com/jburanen/nginxui-access-gate) for Nginx UI makes the same snippet and the same
lines in sites, so both can be used side by side. To move to Majakka, only uninstall it. Do not take the protection away
first: that would open the sites.

## Actions

They run as jobs, and all can be steps in workflows.

| Action | What it does |
|---|---|
| `nginx-ui.list` | Read the sites, rules and access lists |
| `nginx-ui.protect` | Protect sites with a rule, or one server or location |
| `nginx-ui.unprotect` | Take rules away from sites |
| `nginx-ui.enable`, `nginx-ui.disable` | Turn sites on or off. Both end maintenance |
| `nginx-ui.maintenance` | Put sites in maintenance |

A site is named by its name, for all servers, or as `node/name`. Nginx UI itself is `main`.

## What it keeps

The last state it read, in the cache: names of sites, servers and locations, and the rules. Not the text of
configurations. The access token is in the encrypted settings of the plugin.

## Not there yet

Adding and editing sites, and certificates.
