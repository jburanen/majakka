# Nginx

Manages nginx on Linux hosts over SSH, installed there or in a Docker container: its sites and their
files, who gets in, and certificates. It is a core plugin.

## What it needs

- nginx on the host itself, such as with the package `nginx` of Debian or Ubuntu, or in one or more
  containers there. See [In a container](#in-a-container).
- A host with the OS type Linux that has the tag `nginx`, or the plugin ticked, and an account with
  sudo.
- On the host: `openssl` for passwords and certificates, GNU `find` and `tar`, and `certbot` for
  certificates from Let's Encrypt.

On the host itself, it works with `sites-available` and `sites-enabled` as on Debian, and otherwise with `conf.d`.

## In a container

Give the host that runs Docker the tag `nginx`, or tick the plugin there. Majakka only needs SSH to that
host. It does not have to run on the same host, or be in a Docker network with nginx.

Majakka finds each container whose main process is nginx, or that has `nginx` in its name or image and runs
it. It reads the configuration, tests it and loads it with `docker exec`, and writes files **on the host**,
in the folders and volumes that the container has from there. What is only in the container would be lost
when it is made again, so Majakka shows that, but does not change it.

| Folder in the container | What for |
|---|---|
| `/etc/nginx/conf.d`, or all of `/etc/nginx` | Sites and components |
| `/var/www`, or `/usr/share/nginx/html` | The files of static sites. Another folder works too: enter it in the site |
| `/etc/letsencrypt`, from `/etc/letsencrypt` of the host | Certificates from Let's Encrypt |

They can be read-only for the container (`:ro`). For example, with Compose:

```yaml
services:
  nginx:
    image: nginx:alpine
    ports: ["80:80", "443:443"]
    volumes:
      - ./conf.d:/etc/nginx/conf.d:ro
      - ./www:/var/www:ro
      - /etc/letsencrypt:/etc/letsencrypt:ro
```

An empty `conf.d` hides the usual one of the image, with its default site.

- **Paths** on the pages are those in the container, as nginx calls them. **Ports** are too: publish those
  that your sites use. Links and redirects go to the published port.
- **Forward to** `127.0.0.1` is the container itself. Use the name of another container in the same network,
  or an address.
- **Certificates:** certbot runs on the host, not in the container.
- **Visitors behind Docker:** nginx can see the gateway of Docker, such as `172.17.0.1`, for visitors over IPv6 or
  from the same host. A list that allows it lets them all in without a password. Its drawer warns about that.
- Docker has to run as root. The container needs a shell, which small images such as distroless ones lack. Nginx Proxy
  Manager has a plugin of its own. Images that keep their configuration outside of `/etc/nginx`, such as SWAG, do not work.

## Sites

A site is one file of nginx. Its page shows the **servers** in it and their **locations**, whoever made the
file, and the text of the file itself. What looks like a secret is hidden there. That goes by names, so it
can miss one.

Click the name of a server, location, component or access list to edit it, in a drawer with one Save: also its
components, any other setting, and the users of a list. **Upload** and **New Folder** open one too.

**Add Site**, **Add a server**, **Add a location** and **Add a component** open a drawer on the right, with all of
their settings and one button to add it.

- **Server:** its domains, ports, certificate, folder, and components.
- **Location:** for which addresses of the server it is, and what they get: files, another server, a redirect or a
  code. Locations inside locations can be edited too.
- **All settings:** each line of the server or location. You can remove any, and set the usual ones of nginx, but not
  those that load code, or that read or write files.

There is no text editor. Every form changes only its own lines, and leaves the rest of the file as it is, with its
comments. The change is tested with `nginx -t` and then loaded. If nginx refuses it, all files go back to what they
were, and you see why. If the file changed since you opened the page, nothing happens, and you reload the page.

nginx does not test a site that is off, so mistakes there show when you turn it on.

## Components

A component is a part that any server or location of the same nginx can use. Change it once, and it counts for all.

| Component | What it sets |
|---|---|
| Access list | Who gets in. See [Access lists](#access-lists) |
| Redirect | Where visitors are sent |
| Body size | The largest upload |
| Response headers | Headers for browsers, such as HSTS |
| Proxy settings | Time limits and WebSockets, for what is forwarded |

Choose them where you edit a server or location. One takes the place of the same settings that are there, which is
how to turn those of an existing site into a component. nginx passes those of a server on to its locations, but a
location with settings of the same kind follows only its own.

A component is a file with a checksum. If someone changed it by hand, Majakka says so, and asks before it
overwrites that. What a site uses cannot be deleted.

## Files

**Files** shows what is in the folder of a site. Upload one or more files, or a whole site as a `.zip`
or `.tar.gz`, which is unpacked. If an archive has one folder with an `index.html`, its contents go to
the top of the site. Click a text file to read it, up to 256 kB. **Delete all that is in this folder now** replaces everything: if that fails, the
old files go back.

Uploads get the owner of the folder. Links in archives are refused, and links in a site that lead out
of it are not followed. Visitors never see names that start with a dot in the sites from Majakka. The largest upload is a setting of
the plugin, up to 200 MB.

## Access lists

A list has addresses or ranges (CIDR), users with a password, or both, and says how they match:

| Match | Who gets in |
|---|---|
| Any | Who comes from one of the addresses, without a password, and everyone else who signs in |
| All | Who comes from one of the addresses and also signs in |

It is a [component](#components), for any server or location of one nginx.

- **The same files in two sites:** Majakka refuses a site with a list if another site shows its files to others,
  as that would pass the list by.
- **Behind a proxy:** nginx looks at the address that connects to it. Behind another reverse proxy, a
  tunnel or NAT, that can be the same one for everyone. If you allow it, everyone gets in without a
  password.
- A `location` with rules of its own (`allow`, `deny`, `satisfy`, `auth_basic`) follows those, not the list of its
  server. The page of the site says so.
- Passwords go over the network as they are with plain HTTP. Use a certificate.
- What Let's Encrypt asks for is open to everyone, whatever the list says.

## Certificates

An administrator first enters an email address in the settings of the plugin, and agrees to the terms of Let's
Encrypt. The host needs `certbot`. **Add Site** can then ask for a new certificate, and goes on to these two steps when
the site is there. **Get a certificate** beside a server, on the page of its site, opens them for a site that you have.

1. **DNS records:** which records there must be, and which are there now.
2. **Certificate:** test, and get it. Majakka turns on HTTPS, and sends HTTP on to that.

Let's Encrypt can check a domain in two ways:

| | It visits the site on port 80 | It looks for a DNS record |
|---|---|---|
| DNS records | `A` to the public IPv4 address of the host, or `AAAA` to its IPv6 address. A `CNAME` that leads there works too | `TXT` for `_acme-challenge.<domain>`, with a value that Majakka shows |
| From the internet | Port 80 has to be open | Nothing |
| Wildcards (`*.example.com`) | No | Yes |
| Renewed | By certbot, with its timer | By you, with a new record each time, before it ends after 90 days |

- **IPv6:** an `AAAA` record that leads elsewhere makes it fail, as Let's Encrypt tries IPv6 first.
- **CAA:** without `CAA` records, nothing is needed. With them, one has to allow it: `0 issue "letsencrypt.org"`.
- **With a DNS record**, certbot waits on the host for up to an hour until you have added it, and renews no other
  certificates meanwhile.

**Hosts** says if the timer of certbot is off, and **Certificates** which ones you renew. The widget **Expiring** counts
those that end within three weeks, also those that are not from certbot.

In workflows, **Check the DNS records for Let's Encrypt** waits until the domains lead to the host, and **Get a
certificate from Let's Encrypt** gets one for a site that is there, with a visit on port 80. **Add a site** adds a site that forwards
to another server or a container, or serves files or a redirect. Its access list and certificate are ones that are there, by name.
For a new certificate, let the step for Let's Encrypt follow it.

## What it changes and stores

| Where | What |
|---|---|
| `/etc/nginx/sites-available`, `sites-enabled` or `conf.d` | The sites |
| `/etc/nginx/majakka` | The components, one folder for each kind. `access` has the access lists, and hashes of passwords (SHA-512), readable for nginx only |
| `/var/www/<name>` or the folder you choose | The files of a site |
| `/var/lib/majakka/acme` | What Let's Encrypt asks for, while certbot runs |
| `/var/lib/majakka/dns` | Which DNS records Let's Encrypt wants, while certbot waits for them |

In a container of which only `conf.d` is on the host, the components and what Let's Encrypt asks for are in
`/etc/nginx/conf.d/majakka`.

Majakka keeps what it last read of sites, components, usernames and certificates in its cache. It keeps no
files, passwords or hashes: a new password goes to the host over SSH, not in a command. Two outside
services are used, both by the host: Let's Encrypt, and Cloudflare (`1.1.1.1`) to look up the DNS records of your
domains and the public address of the host, only on the pages and steps for a certificate. The resolver of the host
itself often gives the addresses of the local network.
