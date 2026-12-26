# Majakka

*Majakka* (**MAH-yahk-kah**) is Finnish for **lighthouse**.

Majakka is a web-based oversight, monitoring and patch-orchestration platform
for homelab and lab environments. It watches your machines and tells you what
needs attention. It also drives patching with each platform's own tools.

> **Status:** early development (pre-alpha). APIs and config will change.

## Screenshots

Made from a demo lab of made-up hosts, not a real network.

**Dashboard**: panels you choose, from Majakka and its plugins.

![Dashboard](docs/screenshots/dashboard.png)

**Hosts**: every host, whether it answers and lets Majakka in, its OS and uptime, and its updates.

![Hosts](docs/screenshots/hosts.png)

**Plugins**: what each plugin does, its version and tag, and its settings.

![Plugins](docs/screenshots/plugins.png)

**Apt Packages**: pending updates by severity, host and OS, with the CVEs they resolve, ready to upgrade.

![Apt Packages](docs/screenshots/apt.png)

**Proxmox VE**: virtual machines and containers, storage and networks, with power controls.

![Proxmox VE](docs/screenshots/proxmox.png)

## Principles

- **An orchestrator, not a repository.** Majakka stores no packages, code,
  backups or inventories of record. It coordinates the tools that already
  exist, such as `apt`, `dnf`, Windows Update, and hypervisor and appliance
  APIs. It keeps only operational state: job history, the audit and
  activity logs, and recent check results.
- **API first, SSH as fallback.** If a platform has a management API, Majakka
  uses it, otherwise it connects over SSH.
- **Modular by design.** Everything specific to one platform lives in a
  plugin. The core stays small: plugin system, inventory, secrets,
  transports, job engine, events, API/UI, and auth.
- **Safe to publish.** No secrets, hostnames, IPs or environment details are
  ever committed. Guardrails enforce this (see [docs/secrets.md](docs/secrets.md)).

## Concepts

- **Hosts** are the systems Majakka connects to: a name, an address, an OS type,
  credentials, tags, and the plugins that may use them.
- **Plugins** define actions, on hosts or on what runs on them. A plugin can have a tag,
  and may then use every host with that tag.
- **Workflows** run actions from one or more plugins, on one or more hosts, in order.
- The **audit log** records changes to Majakka and sign-ins. The **activity log**
  records what was done to hosts.

## Architecture at a glance

```
             +-------------------------- Majakka container --------------------------+
 Browser --->|  Web UI / REST API (FastAPI)                                          |
             |        |                                                              |
             |  Core: Runtime - PluginManager - Inventory - JobEngine - EventBus     |
             |        |          SecretStore - TransportFactory (SSH / HTTPS)        |
             |        v                                                              |
             |  Plugins (capabilities):                                              |
             |   InventorySource, PatchProvider, HealthChecker, Notifier, ...        |
             +--------+------------------------------+-------------------------------+
                      | SSH (asyncssh)               | HTTPS APIs
                      v                              v
                Linux / BSD hosts         Proxmox, NAS, firewalls, services
```

See [docs/architecture.md](docs/architecture.md) and [docs/plugins.md](docs/plugins.md).

## Quick start (Docker Compose)

```sh
cp deploy/docker-compose.example.yml docker-compose.yml
cp env.example .env
cp config/majakka.example.yaml   config/majakka.yaml
mkdir -p secrets
openssl rand -base64 48 > secrets/majakka_secret_key   # master key: sessions + secret vault
chmod 600 secrets/*
docker compose up -d --build
docker compose logs majakka | grep setup_token   # one-time token for the wizard
# then open http://127.0.0.1:8080 and follow the first-run wizard
```

The wizard creates a local break-glass administrator. It then connects your
directory or identity provider: LDAP / Active Directory, OIDC or SAML. See
[docs/authentication.md](docs/authentication.md).

Then add your machines on the **Hosts** page, or with `POST /api/hosts`. Each
one has a name, an address, an OS type (Linux, Windows, or one that a plugin adds, such as Proxmox) with
its credentials, and a choice whether to ping it. For Linux, Majakka then fetches the
machine's SSH host key for you to confirm. Instead of entering credentials, you can let
Majakka create its own service account with an administrator's login that it uses once. You can also import a `known_hosts` file.

## Feature tiers

Each feature is either **core** or **modular**:

- **Core** ships with Majakka: in `majakka.core`, or as a core plugin such as `apt`, `msft_wu`, `msft_dns` or `msft_dhcp`.
  Core plugins can be disabled, but not removed. They use the same
  plugin API as any other plugin.
- **Modular** ships as an optional plugin. It can be bundled in
  `src/majakka/plugins/`, installed with pip, or dropped into `/plugins`.

## Roadmap

Each item reads `status | tier | feature`. Status key: 🚧 in progress · 📋 planned · 💡 idea

Completed items move to [CHANGELOG.md](CHANGELOG.md).

Each version below is a milestone: Majakka moves to that version once all of its
items are complete. Until then, changes are released as 0.2.x.

### v0.3: Core Enhancements

- 📋 | core | Add https support via import of TLS cert, this should be editable in the webui by administrators only, or be definable at project launch via the .env file
- 📋 | core | Add concept of linking so plugins can associate entries with host objects and enrich with that link data for the purpose of determining full impact of patching operations. If the apt plugin will reboot a host, then also indicate the docker projects and containers that will be impacted.

### v0.4: Core Plugins

- 📋 | core | Plugins advertising backup capability should offer enrichment to indicate that host has a backup regime in place and make invoking that backup a task available to future workflows
- 🚧 | core | Proxmox: VE API inventory source (nodes, VMs, LXCs), snapshot-before-patch hook for host entries who are also guests on proxmox. Treat the snapshot hook as a backup hook for the purposes of the backup capability enrichment (so far: see and start, stop and restart guests, storage, networking)
- 🚧 | core | Docker: Add button/job to relocate a project to the host's perferred storage location
- 📋 | core | Nginx: Manage sites, Lets Encrypt cert creation, ip-based and basic auth access lists.
- 📋 | core | Restic: List and manage snaps, show schedule, trigger manual backup, show last successful/failed
- 📋 | core | Oxidized: List and manage nodes and templates, show last success/fail per node, reload list, fetch/display/diff revisions

### v0.5: Workflows and Initial Beta

- 📋 | core | Workflows: implement workflow concept with input data and visual flow design, triggers, and scheduled/recurring flows
- 📋 | core | Agentic independent code security review
- 📋 | core | Update hint text throughout project

### Later / ideas

- 💡 | modular | More notifiers: Gotify, Discord and Slack webhooks
- 💡 | core | Health-check framework, plus status history with retention limits. Basic checks: reachability, disk, service state, certificate expiry
- 📋 | core | Pre/post hooks per job (snapshot, drain, health gate)
- 📋 | core | Live command output on job pages while a job runs, kept with the job for a set time, with download
- 💡 | core | Incoming webhooks: verified endpoints that plugins can subscribe to
- 💡 | core | Authentication: API tokens for automation and scripts, scoped to a role
- 💡 | core | Authentication: optional role per plugin, still mapped from groups
- 💡 | core | Patch policies per group/tag (security-only, auto-reboot, ordering, serial vs parallel)
- 💡 | modular | `dnf` / `yum` patch provider (RHEL, Rocky, Alma, Fedora)
- 💡 | modular | Authentik
- 💡 | modular | Ubuntu
- 💡 | modular | Home Assistant
- 💡 | modular | GitHub
- 💡 | modular | Windows Server
- 💡 | modular | Windows 11
- 💡 | modular | Raspberry Pi
- 💡 | modular | Check Point Gaia DHCP Server
- 💡 | modular | TrueNAS, pfSense/OPNsense, UniFi, Synology appliance plugins
- 💡 | modular | Secret backends: HashiCorp Vault, 1Password, Bitwarden
- 💡 | modular | Inventory sources: NetBox, DHCP leases, Tailscale
- 💡 | core | Separate worker container + queue for large fleets
- 💡 | core | Prometheus `/metrics` endpoint, and publish a Grafana dashboard
- 💡 | core | Plugin marketplace / registry listing
- 💡 | core | UI themes and custom colors

## Development

See [docs/development.md](docs/development.md). In short:

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pre-commit install
cp .git-blocklist.example .git-blocklist   # list your private hostnames/IPs
pytest
```

## Contributors

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to help.

- [@jburanen](https://github.com/jburanen): creator and maintainer
- [Claude](https://claude.com/claude-code) (Anthropic): AI pair programmer, via Claude Code

## License

[MIT](LICENSE)
