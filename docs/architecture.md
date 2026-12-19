# Architecture

## Layout

```
src/majakka/
├── main.py              ASGI app factory; mounts the API, UI and plugin routers
├── cli.py               `majakka serve | plugins`
├── config.py            Settings (env > YAML > defaults); never holds secret values
├── log.py               structlog setup
├── api/                 REST API (/api/...)
├── core/                CORE: always present
│   ├── runtime.py       Builds and owns the services below
│   ├── models.py        Shared domain models (part of the plugin API)
│   ├── plugins/         base.py (Plugin, manifest, context), capabilities.py, manager.py
│   ├── inventory.py     Targets: defined in the web UI or API, plus those from plugins
│   ├── host_keys.py     Trusted SSH host keys: stored, imported, known_hosts file
│   ├── jobs.py          Job engine: concurrency, results, events
│   ├── events.py        Async pub/sub event bus
│   ├── secrets.py       SecretStore (Docker secrets / vault / env), encrypted vault
│   ├── auth/            Login methods (LDAP, OIDC, SAML, local), RBAC, AuthService
│   ├── dashboard.py     Dashboard panels: built-in and from plugins; each user's layout
│   ├── toasts.py        Short messages from plugins, shown in the web UI
│   ├── audit.py         Audit log: entries, retention, size
│   ├── migrations/      Alembic database migrations
│   ├── transport/       SSH (and later HTTPS/WinRM) transports
│   └── db.py            Operational state and settings; runs migrations
├── plugins/             MODULAR (bundled): static_inventory, apt, ...
└── web/                 UI: pages, first-run wizard, sign-in routes, sessions/CSRF, templates
```

## Web UI

Pages are server-rendered Jinja templates that extend `web/templates/base.html`.
Signed-in users get the sidebar; sign-in and setup pages do not. To add a page
to the sidebar, add a `NavItem` in `web/nav.py` with the role it needs, and an
icon in `templates/_icons.html`. Use the color variables at the top of
`static/majakka.css` in styles, never literal colors, so that themes can replace
them.

The dashboard consists of panels, from plugins plus a few built in. Each one loads
separately (`/dashboard/panels/<plugin>/<panel>`), so a slow or broken plugin only
affects its own panels. Layouts are stored per user and login method, in the
`dashboards` table.

## Access control

Every page and API call needs a signed-in user, except `/api/health`. Until
first-run setup is complete, everything else redirects to `/setup`. API reads
need the **read-only** role, and changes need **read-write**. Plugin routers are
mounted behind the same check. See [authentication.md](authentication.md).

## Request and job flow

1. Startup: `Runtime.start()` sets up the DB, `PluginManager.load_all()`
   discovers and sets up the plugins, and then the inventory loads the
   targets in the database and those from every `InventorySource`.
2. `POST /api/jobs {kind, targets, params}` → `JobEngine.submit()` writes a
   job record and starts an asyncio task.
3. For each target, the engine picks the first `PatchProvider` whose
   `supports(target)` returns true. It then calls `check()` or `apply()`,
   with at most `max_concurrency` targets running at once.
4. Results are saved on the job record, and a `job.<status>` event goes out
   on the `EventBus`. Notifier plugins subscribe to it.
5. The audit log gets an entry when the job starts and when it finishes.

## Extension points

| Capability        | Purpose                                      | Example plugins |
|-------------------|----------------------------------------------|-----------------|
| `InventorySource` | Supply extra, read-only targets              | static_inventory, proxmox, netbox |
| `PatchProvider`   | List and apply updates on a type of target   | apt, dnf, windows_update |
| `HealthChecker`   | Produce health checks for a target           | basic_checks, docker |
| `Notifier`        | React to events                              | smtp, ntfy, webhook |
| Plugin `panels`   | Offer dashboard panels, see [plugins.md](plugins.md#dashboard-panels) | any |
| Plugin `router()` | Add API endpoints under `/api/plugins/<id>`  | any |

Adding a new capability protocol is a **core** change. Implementing one is
**modular**.

## Targets

Targets are defined on the Targets page, or with `POST`, `PUT` and `DELETE` on
`/api/targets`, and stored in the database. The id is permanent, because job
history refers to it. It is made from the name, unless the API request sets it.

A target has a name, an address, a kind, a choice whether to ping it, and optional
tags. The **kind** decides which other settings it takes. Core has `linux` (SSH
username, and a key or password) and `windows` (username and password for WinRM). Plugins add more in their manifest, see
[plugins.md](plugins.md#target-kinds). `GET /api/target-kinds` lists them all.
If a plugin is not loaded, targets of its kinds stay, but cannot be connected to.

The database holds the settings, and for secrets only a reference name. The values
are in the target vault, see [secrets.md](secrets.md).

**Service accounts** (`core/bootstrap.py`): a target can be saved without credentials
(`credentials_later`), and `POST /api/targets/<id>/bootstrap` then creates an account
on it with an administrator's login. This works for the kinds of core, see
[secrets.md](secrets.md#service-accounts).

**Plugins** use a target if they are ticked on it, or if it has one of the plugin's
tags (`core/target_use.py`). Only plugins that declare `uses_targets` can be chosen.
The API shows the result as `used_by`, and `PUT /api/plugins/<id>/target-tags` sets
the tags.

**Ping** (`core/ping.py`) sends ICMP echo requests every minute to the targets that
ask for it, and right after a change. A target is down after three without an
answer. The latest result is kept in memory only. It uses unprivileged ICMP
sockets, which need no capability but must be allowed by the kernel setting
`net.ipv4.ping_group_range`. Docker allows them by default. Where they are not
allowed, such as on Windows, the status is *unavailable* rather than *down*.

`InventorySource` plugins can supply more targets. Those are read-only in
Majakka, kept in memory and read again on every refresh. The bundled
`static_inventory` plugin reads `/config/inventory.yaml` if that file exists. If a
plugin supplies an id that is also defined in Majakka, Majakka's definition wins.
To move a target out of the file, delete it there, refresh, and add it again.

## Audit log

Core services call `AuditLog.record()` themselves, after the change is saved,
so it is logged whether it came from a page, the API or a schedule. The user and
client address come from the request context. Any new action that changes
something needs a `record()` call, and a label in `web/audit_routes.py`. Never
put secret values in the details.

Entries older than the retention limit (90 days by default, set on the Audit log
page, 0 = forever) are deleted at startup and every six hours. With SQLite the
freed space is reused, but the database file itself does not shrink.

Times are stored in UTC. The page shows them in the browser's time zone; the API
returns UTC.

Behind a reverse proxy, the address comes from the `X-Forwarded-For` header. The
sign-in lockout uses the same address. **Settings → Reverse proxy** sets which
proxies are trusted to send it:

- only listed addresses or networks (recommended). List every proxy if there are
  several in a row;
- any private or loopback address. This is the default, so that a proxy works at
  once, but people who can reach Majakka's port directly could send a made-up address;
- nobody, if there is no proxy.

The page also shows where your own request came from. Versions before 0.1.5 used
the environment variable `FORWARDED_ALLOW_IPS`. Its value is taken over at the
first start, and the variable is not read after that.

## Persistence

SQLite in `/data` by default. PostgreSQL is optional (compose profile
`postgres`). Only operational state and Majakka's own settings, such as
the targets you define, are stored. Targets from plugins are not.
