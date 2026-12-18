# Changelog

This file records every closed feature and fixed bug. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). Planned work is tracked in the
roadmap in [README.md](README.md).

Each entry is tagged **[core]** or **[modular:&lt;plugin-id&gt;]**.

## [Unreleased]

### Added
- [core] Project skeleton: Python 3.12 / FastAPI app, Dockerfile, example Docker Compose deployment.
- [core] Plugin system: discovery through the `majakka.plugins` entry points and a drop-in
  `/plugins` directory. Includes manifests (core vs modular tier), plugin API versioning,
  dependency ordering, and isolation of plugins that fail to load.
- [core] Capability interfaces: `InventorySource`, `PatchProvider`, `HealthChecker`, `Notifier`.
- [core] `SecretStore`: resolves secrets by reference from Docker secrets or the environment,
  with redaction.
- [core] SSH transport (asyncssh) that requires host-key verification.
- [core] In-process job engine with bounded concurrency, job records, and an event bus.
- [core] REST API: `/api/health`, `/api/plugins`, `/api/targets`, `/api/jobs`.
- [core] Bundled `static_inventory` plugin (YAML inventory).
- [modular:apt] First `apt` patch provider (check and apply over SSH).
- Repository guardrails: `.gitignore`, `.dockerignore`, `.claudeignore`, Claude Code deny rules,
  pre-commit with gitleaks, a private-string blocklist hook, and CI.
- [core] Authentication: every page and API call now needs a signed-in user (`/api/health` excepted).
- [core] LDAP sign-in with **Active Directory** (sAMAccountName/UPN, nested groups, disabled
  accounts refused) and **Generic LDAP** presets, server failover, and a *Test connection* tool.
- [core] LDAP **Discover**: finds domain controllers from DNS SRV records, reads the base DN from
  the RootDSE, and picks LDAPS or StartTLS, pre-filling the form for review.
- [core] OpenID Connect sign-in (code flow + PKCE) with Generic, Authentik and Entra ID presets.
- [core] SAML 2.0 sign-in (signed assertions, IdP metadata import, SP metadata endpoint) with
  Generic, Authentik and Entra ID presets;
  the Docker image ships the native xmlsec library.
- [core] Authentik blueprints: OIDC and SAML login methods made with the Authentik preset
  ask for the Authentik host, build the discovery or metadata URL from it, and offer a
  downloadable blueprint that creates the Authentik provider and application. It holds no
  secrets and needs no API token. The page also shows the admin how to import it.
- [core] RBAC: read-only and read-write roles mapped from groups; the higher role wins.
- [core] Local accounts as fallback, with break-glass accounts and a "break-glass only" mode.
  At least one read-write break-glass account always remains.
- [core] First-run setup wizard, gated by a one-time setup token from the container log.
- [core] Web UI for login methods, role mappings and local accounts.
- [core] Encrypted secret vault for secrets entered in the UI; `majakka_secret_key` master key.
- [core] Sign-in throttling, CSRF tokens on every form, signed sessions, security headers.

### Fixed
- [core] The compose example's published-port variable (`MAJAKKA_PORT`) also moved the app's
  listen port inside the container, so the port mapping pointed at nothing. It is now
  `MAJAKKA_PUBLISH_PORT` (and `MAJAKKA_PUBLISH_ADDR`), and the internal port is pinned to 8080.
