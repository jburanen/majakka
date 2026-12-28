# Nginx

Manages nginx on Linux hosts over SSH: its sites and their files, who gets in, and certificates. It
is a core plugin.

## What it needs

- nginx installed on the host itself, such as with the package `nginx` of Debian or Ubuntu. nginx in
  a container is not managed.
- A host with the OS type Linux that has the tag `nginx`, or the plugin ticked, and an account with
  sudo.
- On the host: `openssl` for passwords and certificates, GNU `find` and `tar`, and `certbot` for
  certificates from Let's Encrypt.

It works with `sites-available` and `sites-enabled` as on Debian, and otherwise with `conf.d`.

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

A list belongs to a host, and any of its sites can use it. A change counts for all of them at once.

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

Majakka keeps what it last read of sites, lists, usernames and certificates in its cache. It keeps no
files, passwords or hashes: a new password goes to the host over SSH, not in a command. The only outside
service is Let's Encrypt, which the host contacts.
