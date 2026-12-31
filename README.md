# Majakka

*Majakka* (**MAH-yahk-kah**) is Finnish for **lighthouse**.

Majakka is a web-based oversight, monitoring and patch-orchestration platform
for homelab and lab environments. It watches your machines and tells you what
needs attention. It also drives patching with each platform's own tools.

> **Status:** beta. APIs and config can still change.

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

- **An orchestrator, not a repository.** Majakka stores no packages,
  backups or inventories of record. It coordinates the tools that already
  exist, such as `apt`, `dnf`, Windows Update, and hypervisor and appliance
  APIs. It keeps only operational state: job history, the audit and
  activity logs, recent check results, and its own settings and plugins.
- **API first, SSH as fallback.** If a platform has a management API, Majakka
  uses it, otherwise it connects over SSH, or WinRM for Windows. Your machines
  need no agent.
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
- **Workflows** run actions from one or more plugins, on one or more hosts, in order. They can have
  variables, conditions (AND, OR, NOT), and schedules or events that start them.
- The **audit log** records changes to Majakka and sign-ins. The **activity log**
  records what was done to hosts. The **exception log** records issues on hosts that
  someone accepted as they are.

## Architecture at a glance

```
             +-------------------------- Majakka container --------------------------+
 Browser --->|  Web UI / REST API (FastAPI)                                          |
             |        |                                                              |
             |  Core: Runtime - PluginManager - Inventory - JobEngine - EventBus     |
             |        |          SecretStore - TransportFactory (SSH, WinRM, HTTPS)  |
             |        v                                                              |
             |  Plugins (capabilities):                                              |
             |   InventorySource, PatchProvider, HealthChecker, Notifier, ...        |
             +--------+------------------------------+-------------------------------+
                      | SSH, WinRM                   | HTTPS APIs
                      v                              v
             Linux and Windows hosts      Proxmox VE, Nginx UI, Namecheap, ...
```

See [docs/architecture.md](docs/architecture.md).

## Plugins

These come with Majakka. You can disable those that you do not need on the **Plugins** page.

| For | Plugins |
|---|---|
| Updates | [Apt Packages](src/majakka/plugins/apt/README.md), [Windows Update](src/majakka/plugins/msft_wu/README.md) |
| Virtual machines and containers | [Proxmox VE](src/majakka/plugins/proxmox/README.md), [Docker](src/majakka/plugins/docker/README.md) |
| DNS and DHCP | [Windows DNS](src/majakka/plugins/msft_dns/README.md), [Windows DHCP](src/majakka/plugins/msft_dhcp/README.md), [Namecheap DNS](src/majakka/plugins/namecheap/README.md) |
| Web servers and proxies | [Nginx](src/majakka/plugins/nginx/README.md), [Nginx UI](src/majakka/plugins/nginx_ui/README.md), [Nginx Proxy Manager](src/majakka/plugins/npm/README.md) |
| Backups | [Restic](src/majakka/plugins/restic/README.md), [Oxidized](src/majakka/plugins/oxidized/README.md) for network devices |
| Notifications | [Email (SMTP)](src/majakka/plugins/smtp/README.md), [ntfy](src/majakka/plugins/ntfy/README.md) |
| Hosts from a file | [Static inventory](src/majakka/plugins/static_inventory/README.md) |

**Add others:** administrators can import a plugin on the Plugins page, from a `.tgz` file or a link to a public repository on
GitHub. Majakka checks it without running it, and shows what it does before you confirm. After that it runs inside Majakka with
full access to your hosts and secrets, so only import plugins from authors you trust.

**Write your own:** start with [docs/plugins.md](docs/plugins.md) and the [plugin template](examples/plugin-template/).

## Quick start (Docker Compose)

Majakka comes as a ready-made image, `ghcr.io/jburanen/majakka`. You need neither its source code nor a build.

**What you need**

- A Linux machine with an x86-64 processor, Docker Engine, and Docker Compose v2 (`docker compose version`).
- Access from it to `ghcr.io` to download the image, and to the hosts that Majakka will look after: SSH for Linux,
  WinRM for Windows, HTTPS for APIs.
- `curl` and `openssl` for the steps below, and `sudo` for one of them.

**Install**

```sh
mkdir -p majakka/{config,plugins,secrets} && cd majakka
curl -fsSL https://raw.githubusercontent.com/jburanen/majakka/main/deploy/docker-compose.example.yml -o docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/jburanen/majakka/main/env.example -o .env
openssl rand -base64 48 > secrets/majakka_secret_key   # master key: sessions + secret vault
chmod 600 secrets/* && sudo chown 10001 secrets/*      # the user that Majakka runs as in the container
```

In `.env`, set `MAJAKKA_BASE_URL` to the address that you will open in the browser: `http://127.0.0.1:8080` to try it on
the same machine, or the `https://` address of your reverse proxy. With an `https://` address here, sign-in over plain
`http://` does not work. Then start it:

```sh
docker compose up -d
docker compose logs majakka | grep setup_token   # one-time token for the wizard
# then open that address and follow the first-run wizard
```

Back up `secrets/majakka_secret_key` somewhere else: without it, the stored secrets cannot be read.

**Update**

Back up the `majakka-data` volume first, because an older Majakka does not start on a newer database. An update also stops
jobs that are running.

```sh
docker compose pull && docker compose up -d
```

`latest` is the newest release, which is still a beta. To stay on one version, set it in `.env`, for example
`MAJAKKA_IMAGE=ghcr.io/jburanen/majakka:v0.5.0`. [CHANGELOG.md](CHANGELOG.md) has what changed.

**Build it yourself** instead, for development or another processor: see
[docs/development.md](docs/development.md#build-the-image-from-source).

**First steps**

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

- **Core** ships with Majakka: in `majakka.core`, or as a core plugin, as all [plugins above](#plugins) are.
  Core plugins can be disabled, but not removed. They use the same
  plugin API as any other plugin.
- **Modular** is an optional plugin: imported in the web UI, dropped into `/plugins`, or installed with pip.

## Roadmap

Each item reads `status | tier | feature`. Status key: 🚧 in progress · 📋 planned · 💡 idea

Completed items move to [CHANGELOG.md](CHANGELOG.md).

Each version below is a milestone: Majakka moves to that version once all of its
items are complete. Until then, changes are released as 0.5.x.

### v0.6: Virtualization and Networking

- 📋 `core` Agentic independent code security review (every release)
- 📋 `core` Documentation: update documentation pages at majakka.dev (every release)
- 📋 `core` Update/refresh hint text throughout project (every release)
- 🚧 `core` Proxmox VE: the Majakka host column of the guests table should be a link to open the host details drawer
- 📋 `core` Switches: port status and control, vlan config and assignment, trunk ports
- 🚧 `core` Docker: add visibility of orphaned volumes and images no longer associated with any container, and of any crontab jobs related to docker.
- 🚧 `core` Nginx UI: add host enrichment to linked items - need to have the nginxui plugin learn its parent container (and host?)
- 💡 `core` Jobs: live command output on job pages while a job runs, kept with the job for a set time, with download
- 💡 `core` `dnf` / `yum` patch provider (RHEL, Rocky, Alma, Fedora)

### Later / Ideas / External Development

- 💡 `core` Health-check framework, plus status history with retention limits. Basic checks: reachability, disk, service state, certificate expiry
- 💡 `core` Health gate: after a job changes a host, check that it still works, and stop before the next host if not. Set per host or tag, for workflows and plugin pages alike
- 💡 `core` Workflows: steps that drain a host before work and bring it back after, by any plugin that can
- 💡 `core` Incoming webhooks: verified endpoints that plugins can subscribe to
- 💡 `core` Authentication: API tokens for automation and scripts, scoped to a role
- 💡 `core` Authentication: optional role per plugin, still mapped from groups
- 💡 `core` Patch policies per group/tag (security-only, auto-reboot, ordering, serial vs parallel)
- 💡 `core` Separate worker container + queue for large fleets or limited-access networks
- 💡 `core` Prometheus `/metrics` endpoint, and publish a Grafana dashboard
- 💡 `core` Plugin marketplace / registry listing
- 💡 `core` Topology: show the switch ports that interfaces are connected to
- 📋 `core` Proxmox VE: implement and test handling of PVE clusters and Ceph filesystems

- 💡 `core` Linux: interfaces, dns, ntp, bash aliases, ssh keys, etc
- 🚧 `core` Proxmox VE: revisit authentication options to resolve the 403 error when launching console without an active session already established, read in and display/edit the start at boot settings including a dependency-style visualization
- 🚧 `core` Restic: add restore capability, or command building for manual pasting
- 💡 `core` Prometheus: target health monitoring (and config?)
- 💡 `core` Hosts: add terminal/ssh access

- 📋 `modular` Unifi OS: wireless/wired networks configured, device versions and patching
- 📋 `modular` Check Point: republish https://github.com/jburanen/Convoy as plugin
- 💡 `modular` More notifiers: Gotify, Discord and Slack webhooks
- 💡 `modular` Active Directory: Users and Computers, Group Policy
- 💡 `modular` Authentik: internal user management, blueprints import, apps/providers/etc
- 💡 `modular` Check Point: interfaces, dns, ntp, etc
- 💡 `modular` Windows: interfaces, dns, ntp, etc
- 💡 `modular` Homepage: gui editor for gethomepage.dev
- 💡 `modular` Raspberry Pi: updates via apt, docker, raspberry pi connect status, version, headless or with display, interfaces, dns, ntp, etc
- 💡 `modular` Rsyslog webui for log viewing/filtering
- 💡 `modular` Home Assistant
- 💡 `modular` GitHub
- 💡 `modular` TrueNAS, pfSense/OPNsense, Synology appliance plugins
- 💡 `modular` Secret backends: HashiCorp Vault, 1Password, Bitwarden
- 💡 `modular` Inventory sources: NetBox, DHCP leases, Tailscale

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
