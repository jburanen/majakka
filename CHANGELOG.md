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

### Fixed
- _Nothing yet._
