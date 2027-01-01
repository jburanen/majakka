# Nginx Proxy Manager

Shows and manages the proxy hosts, certificates and access lists of
[Nginx Proxy Manager](https://nginxproxymanager.com/), so that its own pages are rarely needed. It uses the REST API of
Nginx Proxy Manager.

## What you need

- Nginx Proxy Manager 2.x. The plugin is written for the API of 2.17. Logs need a version whose API has them: with an older
  one, the page of the log says so.
- Its admin interface must be reachable from Majakka **over HTTPS**, on the configured port (default 81), with a certificate
  that the system trusts. If it has none, put a proxy host with a certificate in front of it. If the certificate is
  self-signed, add its CA to the trust store of the Majakka host.
- A host in Majakka with the OS type **Nginx Proxy Manager**, which this plugin adds.
- The email address and password of an account there that may manage proxy hosts, certificates and access lists. It must not
  need a second factor.

## The page

Each panel has a refresh button beside its title, which reads everything again. Majakka also does that every 15 minutes.

| Panel | What it shows |
|---|---|
| Three rings | Proxy hosts by status, proxy hosts by SSL, and certificates by status. Click a part of a ring to see only those |
| Proxy hosts | Source, destination, SSL, access and status |
| Certificates | Name, provider, expiry and status |
| Access lists | Name, authorization, access, satisfy, and how many proxy hosts use it |

The ⋮ at the end of a row opens a drawer with everything that can be done with it:

- **Proxy host**: edit all of its settings, with custom locations and the nginx configuration. See its log, enable, disable
  or delete it.
- **Certificate**: renew, download or delete it. Nginx Proxy Manager only gives out certificates from Let's Encrypt, so
  others have no download.
- **Access list**: edit or delete it. Saved passwords are never shown. Leave one as it is to keep it.

New proxy hosts, certificates and access lists are added with the buttons of the panels. A certificate comes from Let's
Encrypt, with the HTTP or the DNS challenge, or from PEM files that you upload. Several rows can be selected to enable,
disable or delete them together.

Majakka only sends what you changed. If someone else changed the same thing meanwhile, it says so and saves nothing.

Not here yet: redirection hosts, streams, 404 hosts, and the users, audit log and settings of Nginx Proxy Manager.

## Actions

| Action | What it does | In workflows |
|---|---|---|
| `npm.check` | Read proxy hosts, certificates and access lists | yes |
| `npm.add` | Add a proxy host: its domains, where it forwards to, a certificate and an access list | yes |
| `npm.enable`, `npm.disable` | Enable or disable proxy hosts, by their IDs | yes |
| `npm.renew` | Renew certificates from Let's Encrypt, by their IDs | yes |
| `npm.save_host`, `npm.delete` | Save or delete proxy hosts | no |
| `npm.logs` | Show the log of a proxy host | no |
| `npm.request_cert`, `npm.upload_cert` | Get a certificate from Let's Encrypt, or upload one | no |
| `npm.download`, `npm.delete_cert` | Download or delete a certificate | no |
| `npm.save_access`, `npm.delete_access` | Save or delete access lists | no |

`npm.add` uses certificates and access lists that Nginx Proxy Manager already has, by their names. The certificate `auto` is
one that is valid for all of the domains. If nginx refuses the new proxy host, the step fails, but Nginx Proxy Manager keeps
the proxy host: correct or delete it on the page.

## What it keeps

- In its cache: what the panels show. Not the nginx configuration of a proxy host, nor the names or passwords in an access
  list: those are read when a drawer opens.
- Only in memory: the token of the API, and the credentials for a DNS provider until the certificate was requested. Nginx
  Proxy Manager itself keeps those credentials, to renew the certificate.
- The password of the account is in the encrypted vault, and is deleted with the host.

A downloaded certificate comes with its private key. Only operators can make the link, which works once, within a minute.
An uploaded key goes to Nginx Proxy Manager and is not kept.
