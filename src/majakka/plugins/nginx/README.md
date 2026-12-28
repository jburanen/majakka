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
| `/etc/nginx/conf.d`, or all of `/etc/nginx` | Sites and access lists |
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
  from the same host. A list that allows it lets them all in without a password. Its page warns about that.
- Docker has to run as root. The container needs a shell, which small images such as distroless ones lack. Nginx Proxy
  Manager has a plugin of its own. Images that keep their configuration outside of `/etc/nginx`, such as SWAG, do not work.

## Sites

A site that you add is a file of its own, made from the form: files on the host, or another server
that nginx forwards to. Every change is written, tested with `nginx -t` and then loaded. If nginx
refuses it, all files go back to what they were, and you see why.

The file has a checksum. If someone changed it by hand, Majakka says so, and asks before it overwrites
that.

Sites that Majakka did not make are listed too. You can turn them on or off, choose their access list
and manage their files. For the list, Majakka adds one `include` line to each server in the file, and
changes nothing else in it.

## Files

**Files** shows what is in the folder of a site. Upload one or more files, or a whole site as a `.zip`
or `.tar.gz`, which is unpacked. If an archive has one folder with an `index.html`, its contents go to
the top of the site. **Delete all that is in this folder now** replaces everything: if that fails, the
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

A list belongs to one nginx, and any of its sites can use it. A change counts for all of them at once.

- **The same files in two sites:** Majakka refuses a site with a list if another site shows its files to others,
  as that would pass the list by.
- **Behind a proxy:** nginx looks at the address that connects to it. Behind another reverse proxy, a
  tunnel or NAT, that can be the same one for everyone. If you allow it, everyone gets in without a
  password.
- In a site that Majakka did not make, a `location` with rules of its own (`allow`, `deny`, `satisfy`,
  `auth_basic`) follows those, not the list. The page of the site says so.
- Passwords go over the network as they are with plain HTTP. Use a certificate.
- What Let's Encrypt asks for is open to everyone, whatever the list says.

## Certificates

An administrator first enters an email address in the settings of the plugin, and agrees to the terms
of Let's Encrypt. Then **Get a certificate** on the page of a site runs `certbot` on the host, and turns
on HTTPS. The domains must lead to the host on port 80 from the internet. **Test** tries it without
getting one. Wildcards (`*.example.com`) need a check by DNS, which the plugin does not do.

certbot renews them by itself, with its timer. **Hosts** says if that is off, and the widget
**Expiring** counts the certificates that end within three weeks, also those that are not from certbot.

## What it changes and stores

| Where | What |
|---|---|
| `/etc/nginx/sites-available`, `sites-enabled` or `conf.d` | The sites |
| `/etc/nginx/majakka/access` | The access lists, and hashes of passwords (SHA-512), readable for nginx only |
| `/var/www/<name>` or the folder you choose | The files of a site |
| `/var/lib/majakka/acme` | What Let's Encrypt asks for, while certbot runs |

In a container of which only `conf.d` is on the host, the access lists and what Let's Encrypt asks for are in
`/etc/nginx/conf.d/majakka`.

Majakka keeps what it last read of sites, lists, usernames and certificates in its cache. It keeps no
files, passwords or hashes: a new password goes to the host over SSH, not in a command. The only outside
service is Let's Encrypt, which the host contacts.
