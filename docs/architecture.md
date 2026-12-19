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
│   ├── inventory.py     Combines targets from InventorySource plugins
│   ├── jobs.py          Job engine: concurrency, results, events
│   ├── events.py        Async pub/sub event bus
│   ├── secrets.py       SecretStore (Docker secrets / vault / env), encrypted vault
│   ├── auth/            Login methods (LDAP, OIDC, SAML, local), RBAC, AuthService
│   ├── transport/       SSH (and later HTTPS/WinRM) transports
│   └── db.py            Operational state only: jobs, audit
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

## Access control

Every page and API call needs a signed-in user, except `/api/health`. Until
first-run setup is complete, everything else redirects to `/setup`. API reads
need the **read-only** role, and changes need **read-write**. Plugin routers are
mounted behind the same check. See [authentication.md](authentication.md).

## Request and job flow

1. Startup: `Runtime.start()` sets up the DB, `PluginManager.load_all()`
   discovers and sets up the plugins, and then the inventory refreshes from
   every `InventorySource`.
2. `POST /api/jobs {kind, targets, params}` → `JobEngine.submit()` writes a
   job record and starts an asyncio task.
3. For each target, the engine picks the first `PatchProvider` whose
   `supports(target)` returns true. It then calls `check()` or `apply()`,
   with at most `max_concurrency` targets running at once.
4. Results are saved on the job record, and a `job.<status>` event goes out
   on the `EventBus`. Notifier plugins and the audit log subscribe to it.

## Extension points

| Capability        | Purpose                                      | Example plugins |
|-------------------|----------------------------------------------|-----------------|
| `InventorySource` | Supply targets                               | static_inventory, proxmox, netbox |
| `PatchProvider`   | List and apply updates on a type of target   | apt, dnf, windows_update |
| `HealthChecker`   | Produce health checks for a target           | basic_checks, docker |
| `Notifier`        | React to events                              | smtp, ntfy, webhook |
| Plugin `router()` | Add API endpoints under `/api/plugins/<id>`  | any |

Adding a new capability protocol is a **core** change. Implementing one is
**modular**.

## Persistence

SQLite in `/data` by default. PostgreSQL is optional (compose profile
`postgres`). Only operational state is stored. The inventory is rebuilt from
its sources and is never the source of truth.
