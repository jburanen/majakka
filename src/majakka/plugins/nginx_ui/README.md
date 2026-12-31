# Nginx UI

Shows the sites and certificates of [Nginx UI](https://nginxui.com/) and who gets in to each site, adds sites with their
certificate, and protects them with rules: some networks get in without a password, and everyone else signs in. It works for Nginx UI itself and for the nodes of its cluster.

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

### Where it runs

Majakka looks for the host at the address, and on it for the container that publishes the port, if the **Docker** plugin uses that host.
If the address is only a name in a Docker network, it looks for a container with that name on all hosts. The panel **Nginx UI** shows what it
found. Nginx UI and its enabled sites are then below that container in the details of the host, on the Topology page, and in
what a restart of the host stops, and Majakka reads the sites again after a job changed that host.

Choose the **Host** and the **Container** in the settings if Majakka finds none or the wrong ones:

- if the address leads to another proxy, Majakka takes the container of that proxy;
- a container in the network of its host (`network_mode: host`) publishes no ports.

Majakka does not look for the nodes of a cluster.

## The page

| Panel | What it does |
|---|---|
| Nginx UI | The version of Nginx UI and of its nginx, for each server, and the host and container that it runs in |
| Sites by Access | A ring of all sites, also those that are off. Each counts once: as public if anyone gets in to a server of it, or else by its rule, access list or password file. Click a part to see only those sites |
| Sites by Type | A ring of all sites, by what visitors get: another server (reverse proxy), an app (FastCGI, uWSGI or SCGI), files on the server of nginx, a redirect, or a placeholder page. A site with several counts as the first of these |
| Sites | Each site, who gets in, and what decides it. Protect sites, take rules away, turn sites on or off, or put them in maintenance |
| Certificates | Each certificate, when it ends, the sites that use it and who renews it. Add and delete them |
| Rules | Each rule, its networks, its password file, and the sites that use it |

What you add or edit is in a drawer on the right, with one Save. Click the name of a site, rule or certificate, or the pencil of its row:

| Drawer | What is in it |
|---|---|
| Edit site | The rule of each server and location, the certificate, and what its placeholder page says. Majakka first shows what changes about who gets in, and then changes all of it in one job |
| Edit rule | Its name, networks, password file, title and servers. With a new name, the sites follow |
| Edit certificate | Its name, and files to replace it. Only for your own |
| Add a site, a rule, a certificate or a user | See below |

In the title bar at first, and for the dashboard too, two widgets: **Nginx Sites** (how many are enabled) and
**Public Sites** (how many of those anyone can open, in whole or in part). Sites in maintenance do not count.

- **Public** means that a server of an enabled site listens to others than its own machine, and has no rule, access list,
  password or `allow` and `deny` of its own. Servers that only send visitors on do not count. Majakka does not know of a
  firewall in front of nginx, or of limits in `nginx.conf` or in files that a site includes with `*`.
- The button next to a name opens the site in a new tab, at the port that nginx listens on, with https if it can. There is
  none for patterns such as `*.example.com`, and for sites that are off or that only their own machine reaches. If a container
  publishes another port, the address is wrong.
- **The version of nginx** comes from its error log, where nginx writes it when it starts, as Nginx UI does not tell it. That needs an
  access token with `api:write` and a log with the level `notice`, as in the container of Nginx UI. Otherwise it is not known.
- **Maintenance** shows visitors the maintenance page of Nginx UI in place of the site. Also a site that was off is then on,
  with that page. Enable the site to end it.
- Majakka does not change sites that an ingress of Nginx UI makes.

## Adding a site

**Add Site**, above the table of sites, has three groups. Nothing is made before everything in them is checked.

1. **Site**: the names that visitors use, and what they get: another server or container, files, a redirect, or a placeholder page.
2. **Access and options**: a rule or everyone, the largest upload, WebSockets and the like.
3. **HTTPS**: a certificate that is there, one that you upload, a new one from Let's Encrypt,
   or none.

A job then makes the site and turns it on. The panel Sites shows how that went.

- **A placeholder page** has a title and some text, for a site that is not ready yet. Nginx UI does not take HTML files, so the page is
  in the configuration of the site, which limits it to 2,000 characters of text, or fewer if many of them are not plain letters. Browsers do not keep it, and search engines are asked not to list
  it. Majakka does not change a page whose HTML someone else edited. In a workflow, **Add a site** publishes one, and **Change placeholder pages** changes it.
- **Let's Encrypt with a DNS record** uses the access to a DNS that is set up in Nginx UI. The certificate comes first, so the
  site has HTTPS from the start. It is the only way for names with a `*`.
- **Let's Encrypt on port 80** has to reach the site from the internet, so the site first gets only HTTP, already with its rule.
  Without a certificate it stays that way: correct the problem, and turn on HTTPS in its drawer.
- **One that is there for all of these names** takes the certificate that is valid the longest. Your own are in the list too, with
  their names: if you choose one that is not for the site, Majakka asks first, as browsers warn visitors then.
- For names such as `app.example.lan` there is no Let's Encrypt: use a certificate of your own.
- If nginx refuses the site, it is deleted again, and Sites has a button back to the filled-in drawer. After a certificate with
  a DNS record, it stays, but off: deleting it would drop the certificate too.
- For a site that is there, the certificate is in its drawer. A server with a certificate gets the new one in its place. If there is none, each server on port 80
  gets a copy for HTTPS on port 443. Sites on other ports, or with several certificates, are changed in Nginx UI.
- In a workflow, the same is one step, **Add a site**, with a field for each choice. It cannot upload a certificate.

## Certificates

- A triangle marks those that **no site** uses, also none that is off, and no stream. Older versions of Nginx UI do not say what
  uses a certificate: then it says "Not known", and they cannot be deleted here.
- Nginx UI renews those of Let's Encrypt. Majakka warns if that failed. Your own have a warning from 30 days before the end.
- **Your own**, such as a wildcard for the lab: choose its files, in any order and as PEM, DER or PKCS #12 (.pfx), with the
  certificates of the authority that signed it. Majakka checks that the key belongs to it and that it did not end, and puts
  them in the order that nginx needs, in `ssl/<name>` in the folder of nginx.
- **Replacing** one writes the new one to the same files and reloads nginx, so sites need no change. With several servers, it can
  replace those with the same name on each. It asks first if the new one is not for a name that a site has.
- **Deleting** one only takes it out of Nginx UI. Its files stay on the server.
- Majakka sends the private key to Nginx UI and does not keep it: not in jobs, logs or the cache. A password on it is
  taken away, as nginx could not start with it.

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
- **Locations can differ**: one with `allow`, `deny` or `auth_basic` of its own does not follow its server. The drawer of the
  site shows which do.
- A `return` or `rewrite` in a server answers before nginx looks at the rule.

**Mind the address that nginx sees.** Behind another proxy it can be that of the proxy, and in a container that of the gateway
of Docker, for every visitor. `172.16.0.0/12` includes the usual networks of Docker, so the drawer of the rule warns about it.
Look in the access log of nginx.

## Users

They are in the password file of the rule. Its name has to end in `.htpasswd`, and it has to be in the folder of nginx, as Nginx
UI only accepts users in such a file. Every rule and site that uses the file has the same users.

- Majakka makes the hash (SHA-512) and sends only that. It does not keep passwords or hashes.
- The hash works with nginx on Linux, but not on Windows, macOS or OpenWrt.
- Nginx UI keeps earlier versions of files, so older hashes stay in its history.
- With several servers, a password is set on each that has the rule. The drawer shows where users are missing or differ.

## In place of Access Gate

The plugin [Access Gate](https://github.com/jburanen/nginxui-access-gate) for Nginx UI makes the same snippet and the same
lines in sites, so both can be used side by side. To move to Majakka, only uninstall it. Do not take the protection away
first: that would open the sites.

## Actions

They run as jobs. All but the last can be steps in workflows, where the fields suggest the sites and rules. A variable of a workflow can also
be one of the rules: choose the kind **One of a list**, and then the list **Nginx UI: Rules**.

| Action | What it does |
|---|---|
| `nginx-ui.list` | Read the sites, rules and access lists |
| `nginx-ui.protect` | Protect sites with a rule, or one server or location |
| `nginx-ui.unprotect` | Take rules away from sites |
| `nginx-ui.enable`, `nginx-ui.disable` | Turn sites on or off. Both end maintenance |
| `nginx-ui.maintenance` | Put sites in maintenance |
| `nginx-ui.add_site` | Add a site |
| `nginx-ui.edit_site` | Change who gets in to the parts of a site, and its certificate |

A site is named by its name, for all servers, or as `node/name`. Nginx UI itself is `main`.

## What it keeps

The last state it read, in the cache: names of sites, servers and locations, the rules, and the names and dates of certificates. Not the text of
configurations. The access token is in the encrypted settings of the plugin.
