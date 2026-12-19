# CLAUDE.md: working on Majakka

Majakka is a modular lab oversight and patch-orchestration platform:
Python 3.12, FastAPI, asyncssh and SQLAlchemy, deployed with Docker Compose.

## Hard rules

1. **Never commit private data.** That covers secrets, tokens, keys,
   passwords, real hostnames, IPs, internal domains, usernames, and the dev
   host's identity. In tracked files use `example.lan`,
   `192.0.2.0/24` (RFC 5737) and `CHANGEME` instead.
2. Never read or print `.env`, `secrets/`, `config/*.yaml` (non-example),
   `deploy/dev-host.env`, or `.git-blocklist`. Their values must not appear
   in code, docs, commits, PR text, or chat output.
3. Never `git add -f`. Never bypass pre-commit hooks (`--no-verify`). If a hook
   blocks a commit, fix the content.
4. Majakka orchestrates. It is not a data store. Persist only operational
   state (jobs, audit, recent check results) and its own settings
   (targets, trusted SSH host keys, login methods, local users). Never write
   secret values to the database: store a reference, with the value in the
   encrypted vault or a Docker secret. Store local passwords only as Argon2id hashes.
5. Prefer a platform API over SSH. Plugins use `ctx.transports` and
   `ctx.secrets`. They never open raw connections or read secret files themselves.

## Core vs modular

The user decides whether each feature is **core** (`src/majakka/core/`) or
**modular** (a plugin in `src/majakka/plugins/<id>/` or an external package).
Ask if it isn't stated. Rules:
- Plugins import only from `majakka.core.plugins` and `majakka.core.models`
  (the public plugin API).
- A new *kind* of extension point (a capability protocol) is a core change.
  Implementations of it are modular.
- A breaking change to the plugin API requires bumping `PLUGIN_API_VERSION`
  and a CHANGELOG note.

## Docs to keep current

- `README.md`: roadmap tables. Update the status when work starts or finishes.
- Version: every functional change (feature, fix, behavior) raises the third
  number of `__version__` in `src/majakka/__init__.py`, the only place it is
  set. Cosmetic-only changes (looks, wording, docs) do not. A changed plugin
  raises the version in its own manifest too.
- Roadmap versions are milestones: move to 0.2.0 only when every v0.2 item is
  complete, and stay on 0.1.x until then. The same goes for later milestones.
- `CHANGELOG.md`: add the change under a heading for that version, newest
  first, tagged `[core]` or `[modular:<id>]`, and remove the roadmap row if it
  is complete. A test checks that the newest heading matches `__version__`.

## Auth and RBAC

Authentication is core (`src/majakka/core/auth/`, web pages in `src/majakka/web/`).
New HTML pages depend on `require_page(Role...)`. New API routes go on the
protected router, where reads need read-only and changes need read-write.
Plugin routers get the same check automatically. Every HTML form posts a
`csrf` field. See `docs/authentication.md`.

## Dev host

Deploy and test on the dev host with `scripts/deploy-dev.sh [up|test|build|logs|ps|down]`.
`build` builds the image and runs the SAML tests inside it (they need native xmlsec).
The script reads its SSH target from the untracked `deploy/dev-host.env`,
which should reference an `~/.ssh/config` alias. Never write the host's name
or address in tracked files, commit messages, or PR descriptions.

## Commands

```sh
pip install -e ".[dev]"
pytest -q
ruff check . && ruff format .
mypy
majakka plugins       # list discovered plugins and load errors
```
