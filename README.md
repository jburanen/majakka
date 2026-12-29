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
  records what was done to hosts. The **exception log** records issues on hosts that
  someone accepted as they are.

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

- **Core** ships with Majakka: in `majakka.core`, or as a core plugin such as `apt`, `msft_wu`, `msft_dns`, `msft_dhcp`, `restic`, `oxidized`, `nginx` or `nginx_ui`.
  Core plugins can be disabled, but not removed. They use the same
  plugin API as any other plugin.
- **Modular** ships as an optional plugin. It can be bundled in
  `src/majakka/plugins/`, installed with pip, or dropped into `/plugins`.

## Roadmap

Each item reads `status | tier | feature`. Status key: 🚧 in progress · 📋 planned · 💡 idea

Completed items move to [CHANGELOG.md](CHANGELOG.md).

Each version below is a milestone: Majakka moves to that version once all of its
items are complete. Until then, changes are released as 0.4.x.

### v0.5: Workflows and Initial Beta

- 📋 | core | Workflows: implement workflow concept with input data and visual flow design, triggers, and scheduled/recurring flows
- 📋 | core | Workflows: a step that backs up a host with whichever plugin can, without naming the plugin
- 📋 | core | Workflows: backups before updates also with plugins that back up the host itself, such as Restic, and not only with snapshots of virtual machines
- 📋 | core | Agentic independent code security review
- 📋 | core | Update/refresh hint text throughout project
- 📋 | core | Global Search: in header, or invoke with keystroke, include documentation in results

### Later / ideas

- 💡 | modular | More notifiers: Gotify, Discord and Slack webhooks
- 💡 | core | Health-check framework, plus status history with retention limits. Basic checks: reachability, disk, service state, certificate expiry
- 💡 | core | Health gate: after a job changes a host, check that it still works, and stop before the next host if not. Set per host or tag, for workflows and plugin pages alike
- 💡 | core | Workflows: steps that drain a host before work and bring it back after, by any plugin that can
- 💡 | core | Live command output on job pages while a job runs, kept with the job for a set time, with download
- 💡 | core | Incoming webhooks: verified endpoints that plugins can subscribe to
- 💡 | core | Authentication: API tokens for automation and scripts, scoped to a role
- 💡 | core | Authentication: optional role per plugin, still mapped from groups
- 💡 | core | Patch policies per group/tag (security-only, auto-reboot, ordering, serial vs parallel)
- 🚧 | core | Docker: add visibility of orphaned volumes and images no longer associated with any container, and of any crontab jobs related to docker. abandon the host details page and instead use the global host details drawer.
- 🚧 | core | Proxmox VE: revisit authentication options to resolve the 403 error when launching console without an active session already established, read in and display/edit the start at boot settings including a dependency-style visualization
- 🚧 | core | Restic: add restore capability, or command building for manual pasting
- 🚧 | core | Nginx UI: add host enrichment to linked items - need to have the nginxui plugin learn it's parent container (and host?)
- 💡 | core | Prometheus: target health monitoring (and config?)
- 💡 | modular | `dnf` / `yum` patch provider (RHEL, Rocky, Alma, Fedora)
- 💡 | modular | Authentik
- 💡 | modular | Ubuntu: interfaces, dns, ntp, etc
- 💡 | modular | Home Assistant
- 💡 | modular | GitHub
- 💡 | modular | Unifi: wireless/wired networks configured, device versions and patching
- 💡 | core | FreeRADIUS: republish https://github.com/jburanen/docker-freeradius-ldap as plugin
- 💡 | modular | Raspberry Pi: updates via apt, docker, raspberry pi connect status, version, headless or with display, interfaces, dns, ntp, etc
- 💡 | modular | Check Point Gaia: interfaces, dns, ntp, etc
- 💡 | modular | TrueNAS, pfSense/OPNsense, Synology appliance plugins
- 💡 | modular | Secret backends: HashiCorp Vault, 1Password, Bitwarden
- 💡 | modular | Inventory sources: NetBox, DHCP leases, Tailscale
- 💡 | core | Separate worker container + queue for large fleets
- 💡 | core | Prometheus `/metrics` endpoint, and publish a Grafana dashboard
- 💡 | core | Plugin marketplace / registry listing
- 💡 | core | Topology: visualize the relationship of containers to projects to VMs to hypervisors, interfaces to switch ports, etc
- 💡 | core | Hosts: add terminal/ssh access
- 💡 | core | Virtualization plugins should define all guests as "candidate" hosts which become pickable in the add hosts drawer with pre-populated details as can be collected from the hypervisor plugin.
- 💡 | core | Expand the Linked items concept to include both "Contained in" and "Contains" items, display each group on the host settings drawer. Also expand linked items in a way that allows a plugin with containers capability to discover and define a host or a guest of a virtualization plugin as the containing entity for the purposes of linked item calculations, even if the virtualization guest is not added/claimed to the hosts list.
- 💡 | core | Make all groups on the host settings drawer collapsible.
- 💡 | core | Add a project-wide standard Host details drawer that can be invoked by any plugin claiming a given host. the host details drawer should not include global settings modifications, but should include plugin-level settings for that host and replace any plugin pages for host settings. this should be a project-wide design standard anytime a plugin either has host-level settings or a need to display host details. the host details drawer should also include the Contains and Contained in linked items information
- 💡 | core | Hosts: add an overall status bubble column between the selection checkbox and the host name in the main hosts table. compute a combined status for each host based on high/crit patches available, reboot pending (this needs to be contributed to the hosts table by plugins like Apt or windows update if it isn't already), ping, login, and host key where applicable. hide by default the host table columns for ping, login and host key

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
