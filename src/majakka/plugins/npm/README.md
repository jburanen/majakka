# Nginx Proxy Manager

Shows the proxy hosts and SSL certificates of [Nginx Proxy Manager](https://nginxproxymanager.com/),
and enables or disables proxy hosts. It uses the NPM REST API.

## What you need

- Nginx Proxy Manager 2.x.
- The admin interface must be reachable from Majakka **over HTTPS** on the configured port
  (default 81). Set up a reverse proxy or a valid TLS certificate for the admin interface if
  it is not already HTTPS.
- A host in Majakka with the OS type **Nginx Proxy Manager**, which this plugin adds.
- The admin email address and password.

## How it connects

Majakka signs in with the email and password every time the token expires (usually once a day).
The token is only kept in memory, so it also signs in after a restart of Majakka. The password is stored encrypted in the host vault.

The admin interface of Nginx Proxy Manager is typically on port 81. Because Majakka
communicates with it over HTTPS, the certificate must be trusted by the system. If NPM uses a
self-signed certificate, add its CA to the system trust store of the Majakka host, or put NPM
itself behind a Let's Encrypt proxy.

## The page

| Panel | What it does |
|---|---|
| Nginx Proxy Manager | Total proxy hosts, how many are enabled, and SSL certificate status (expired or expiring within 30 days). One status line per host that could not be read |
| Proxy hosts | All proxy hosts across the chosen NPM instances: status dot (green = enabled, grey = disabled), domain name(s), forward target, SSL certificate, and which Majakka host it belongs to. Select rows to enable or disable them. The pick **All disabled** selects all disabled proxy hosts at once |

**Refresh**, next to the title of the page, reads all Nginx Proxy Manager hosts again. It stays in view when you
scroll. Only read-write users see it. The panels follow by themselves. Majakka also reads the hosts every 15 minutes; change that on the
settings page of the plugin.

## Actions

They run as jobs. All can be used as steps in workflows, where the fields suggest the proxy hosts.

| Action | What it does |
|---|---|
| `npm.check` | Read all proxy hosts and SSL certificates and update the cache |
| `npm.enable` | Enable the proxy hosts with the given IDs (comma-separated) |
| `npm.disable` | Disable the proxy hosts with the given IDs (comma-separated) |
| `npm.add` | Add a proxy host: its domains, where it forwards to, a certificate and an access list. For workflows |

`npm.add` uses certificates and access lists that Nginx Proxy Manager already has, by their names. The certificate `auto` is one
that is valid for all of the domains. It does not get new ones from Let's Encrypt. If nginx refuses the new proxy host, the step
fails, but Nginx Proxy Manager keeps the proxy host: correct or delete it there.

## What it keeps

The last read state (proxy hosts and certificates) is in the plugin's cache. The admin password is in the host vault, and is deleted with the host.
