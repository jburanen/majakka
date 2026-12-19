# Majakka

*Majakka* is Finnish for **lighthouse**.

Majakka is a web-based oversight, monitoring and patch-orchestration platform
for homelab and lab environments. It watches your machines and tells you what
needs attention. It also drives patching with each platform's own tools.

> **Status:** early development (pre-alpha). APIs and config will change.

## Principles

- **An orchestrator, not a repository.** Majakka stores no packages, code,
  backups or inventories of record. It coordinates the tools that already
  exist, such as `apt`, `dnf`, Windows Update, and hypervisor and appliance
  APIs. It keeps only operational state: job history, the audit log, and
  recent check results.
- **API first, SSH as fallback.** If a platform has a management API, Majakka
  uses it, otherwise it connects over SSH.
- **Modular by design.** Everything specific to one platform lives in a
  plugin. The core stays small: plugin system, inventory, secrets,
  transports, job engine, events, API/UI, and auth.
- **Safe to publish.** No secrets, hostnames, IPs or environment details are
  ever committed. Guardrails enforce this (see [docs/secrets.md](docs/secrets.md)).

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
cp config/inventory.example.yaml config/inventory.yaml
mkdir -p secrets && cp ~/.ssh/<your-lab-key> secrets/ssh_key_lab
openssl rand -base64 48 > secrets/majakka_secret_key   # master key: sessions + secret vault
chmod 600 secrets/*
ssh-keyscan <your hosts> > config/known_hosts
docker compose up -d --build
docker compose logs majakka | grep setup_token   # one-time token for the wizard
# then open http://127.0.0.1:8080 and follow the first-run wizard
```

The wizard creates a local break-glass administrator. It then connects your
directory or identity provider: LDAP / Active Directory, OIDC or SAML. See
[docs/authentication.md](docs/authentication.md).

## Feature tiers

Each feature is either **core** or **modular**:

- **Core** ships in `majakka.core` and is always present.
- **Modular** ships as a plugin. A plugin can be bundled in
  `src/majakka/plugins/`, installed with pip, or dropped into `/plugins`.

## Roadmap

Status key: ✅ done · 🚧 in progress · 📋 planned · 💡 idea

Completed items move to [CHANGELOG.md](CHANGELOG.md).

### v0.1: Foundation
| Status | Tier | Feature |
|---|---|---|
| ✅ | core | Project skeleton, Docker image, example Compose deployment |
| ✅ | core | Plugin system: entry points, drop-in directory, manifests, API versioning, capabilities |
| ✅ | core | Secret resolution by reference (Docker secrets / env), redacted values |
| ✅ | core | SSH transport with mandatory host-key verification |
| ✅ | core | Static YAML inventory source |
| ✅ | core | In-process job engine with bounded concurrency and job history |
| 🚧 | modular | `apt` patch provider (Debian / Ubuntu / Proxmox VE): check and apply |
| 📋 | core | Fact gathering (OS family/version, kernel, uptime, reboot-required) |
| 📋 | core | Alembic database migrations |
| ✅ | core | Authentication: LDAP (Generic LDAP and Active Directory presets), OIDC, SAML 2.0, with local accounts as fallback / break-glass |
| ✅ | core | RBAC: read-only and read-write roles from group membership (the higher role wins) |
| ✅ | core | First-run setup wizard and web UI for configuring sign-in |
| ✅ | core | Guided sign-in setup: Authentik blueprint (SAML / OIDC), LDAP discovery |
| ✅ | core | Web UI shell: collapsible sidebar, dark theme, targets / jobs / plugins pages |
| 📋 | core | Audit log of every action that changes something, with the actor |

### v0.2: Patching workflows
| Status | Tier | Feature |
|---|---|---|
| 📋 | core | Scheduler: maintenance windows and recurring check/patch jobs |
| 📋 | core | Patch policies per group/tag (security-only, auto-reboot, ordering, serial vs parallel) |
| 📋 | core | Pre/post hooks per job (snapshot, drain, health gate) |
| 🚧 | core | Dashboard: pending updates, reboot-required, last patched, failures |
| 📋 | modular | `dnf` / `yum` patch provider (RHEL, Rocky, Alma, Fedora) |
| 📋 | modular | Notifiers: email (SMTP), ntfy, Gotify, Discord/Slack webhooks |

### v0.3: Monitoring and oversight
| Status | Tier | Feature |
|---|---|---|
| 📋 | core | Health-check framework, plus status history with retention limits |
| 📋 | modular | Basic checks: reachability, disk, memory, load, service state, certificate expiry |
| 📋 | modular | Docker host plugin: container image update detection, compose stack updates |
| 📋 | modular | Windows patch provider (WinRM / OpenSSH + PSWindowsUpdate) |
| 📋 | core | Live UI updates (SSE/WebSocket) |

### Later / ideas
| Status | Tier | Feature |
|---|---|---|
| 💡 | modular | Proxmox: VE API inventory source (nodes, VMs, LXCs), snapshot-before-patch hook |
| 💡 | modular | Nginx UI |
| 💡 | modular | Docker |
| 💡 | modular | Ubuntu |
| 💡 | modular | Namecheap DNS |
| 💡 | modular | Active Directory DNS |
| 💡 | modular | Authentik |
| 💡 | modular | Active Directory DHCP |
| 💡 | modular | Home Assistant |
| 💡 | modular | GitHub |
| 💡 | modular | Windows Server |
| 💡 | modular | Windows 11 |
| 💡 | modular | TrueNAS, pfSense/OPNsense, UniFi, Synology appliance plugins |
| 💡 | modular | Secret backends: HashiCorp Vault, 1Password, Bitwarden |
| 💡 | modular | Inventory sources: NetBox, DHCP leases, Tailscale |
| 💡 | core | Separate worker container + queue for large fleets |
| 💡 | core | Prometheus `/metrics` endpoint |
| 💡 | core | Plugin marketplace / registry listing |
| 💡 | core | Optional per-module RBAC: a role per plugin, still mapped from groups |
| 💡 | core | API tokens for automation and scripts, scoped to a role |
| 💡 | core | UI themes and custom colors |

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

- [@jburanen](https://github.com/jburanen): creator and maintainer
- [Claude](https://claude.com/claude-code) (Anthropic): AI pair programmer, via Claude Code

## License

[MIT](LICENSE)
