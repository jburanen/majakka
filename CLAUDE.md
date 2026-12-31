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
   state (jobs, logs, recent check results) and its own settings
   (hosts, workflows, trusted SSH host keys, login methods, local users), the caches
   of plugins, which hold only what can be read again, and the code of plugins that an administrator imported. Never write
   secret values to the database: store a reference, with the value in the
   encrypted vault or a Docker secret. Store local passwords only as Argon2id hashes.
5. Prefer a platform API over SSH. Plugins use `ctx.transports` and
   `ctx.secrets`. They never open raw connections or read secret files themselves.

## Terms

- **Host**: a system with an OS that Majakka connects to. Never call it a target.
- **OS type**: decides which settings a host needs. Plugins can add some.
- **Plugin**: defines actions. Has a short name (logs, and the sidebar if the long one does not
  fit; only lower case letters and hyphens, as `msft-dns`) and a long name (everywhere else), and at most one tag that claims hosts.
- **Workflow**: ordered plugin actions on one or more hosts.
- **Audit log**: changes to Majakka and sign-ins. **Activity log**: actions on hosts.
  Entries are named `<area>.<verb>` (`host.add`), and those of plugins
  `<plugin short name>.<action short name>` (`apt.check`). Keep both parts short and
  readable, and add core ones to `core/logbook.py`.

## Core vs modular

The user decides whether each feature is **core** (`src/majakka/core/`) or
**modular** (a plugin in `src/majakka/plugins/<id>/` or an external package). A **core
plugin** (`tier=CORE`, such as apt) ships with Majakka and can be disabled, not removed.
Ask if it isn't stated. Rules:
- Plugins import only from `majakka.core.plugins` and `majakka.core.models`
  (the public plugin API). That includes core plugins: they get nothing that an external
  plugin could not use. If one needs more, ask whether to open up the API for all.
- A new *kind* of extension point (a capability protocol) is a core change.
  Implementations of it are modular.
- A breaking change to the plugin API requires bumping `PLUGIN_API_VERSION`
  and a CHANGELOG note.

## Page titles

A page below another one has a link back and a title: `Hosts › Host web-01`. If it is about one of many things, the
title is the kind of thing and then its name, in the theme colour. Use `crumbs(title, href, label, name=...)`, and in
plugins `PageSpec(title=..., about=...)`. Never put the name in the title itself.

## Links to other sites

Every link to something outside Majakka opens in a new tab and has the external link icon after its text, as large as the
text and in its colour. `majakka.css` and `majakka.js` do both by the address of the link: never add an icon by hand. Still
write `target="_blank" rel="noopener"` in templates. A link with only an icon has no second one, and needs an `aria-label`. If a link
has more in it than its text, give the text the class `external`. Only the version and majakka.dev at the bottom of the
sidebar have no icon (class `no-external`), as the user decided: do not add more exceptions without asking.

## Host details

The settings that a plugin has for one host go in the **Host details** drawer (`/hosts/<id>/details?plugin=<id>`,
`web/host_details_routes.py`): `DrawerSpec(host_settings=True)`, opened with `host_href()`. Never make a page or another drawer
for them. The drawer also has what is known about the host, what it is contained in, and what it contains, and only the settings of the
plugin that it is opened from, never those of others. Tables and other data about a host go on the page that
the plugin has for each host: `PanelSpec(per_host=True)`. What Majakka itself keeps for a host, such as its address and login, is changed
only in the host settings drawer. Every group in both drawers can be folded.

## Docs to keep current

- Every bundled plugin has a `README.md` in its folder, and an `author`, a `source_url` and a
  `homepage` (the website or repository of the tool it works with) in its manifest.
  Update the README when what the plugin does changes.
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
protected router, where reads need read-only and changes need operator. What changes Majakka itself, or something for
all users, needs administrator: `require_page(Role.ADMINISTRATOR)`, or `dependencies=ADMIN` in the API.
Plugin routers get the same check automatically. Every HTML form posts a
`csrf` field. See `docs/authentication.md`.

## Dev host

Deploy and test on the dev host with `scripts/deploy-dev.sh [up|test|build|logs|ps|down]`.
`build` builds the image and runs the SAML tests inside it (they need native xmlsec).
The script reads its SSH host from the untracked `deploy/dev-host.env`,
which should reference an `~/.ssh/config` alias (with `ProxyJump` if there is a jump host).
On a dev host reachable only through a shell, run it there in a clone with `--local`: no sync,
no SSH. Never write the host's name or address in tracked files, commit messages, or PR descriptions.

## Commands

```sh
pip install -e ".[dev]"
pytest -q
ruff check . && ruff format .
mypy
majakka plugins       # list discovered plugins and load errors
majakka plugin-manifest <folder>  # write and check the manifest.json that a plugin needs to be imported
```

## Contributing with others

Several people work on Majakka at once.
- New plugins and features go on a feature branch (`feat/<name>`) with a pull request.
- Before every commit, run `ruff check . && ruff format --check . && mypy`, and the tests you
  touched. CI runs all of them, and pytest, on every push and pull request.
- After a change to the dependencies in `pyproject.toml`, run `uv lock` and commit `uv.lock`: CI and
  the image install exactly what it has, and fail if it does not fit.
- Before merging, check that `gh pr checks` is green, and fetch main: if someone else has
  merged, take the next free `__version__`, and keep their CHANGELOG section below yours.
- `.github/CODEOWNERS` lists the files that steer CI, the hooks and every contributor's Claude
  (this file, `.claude/`, `scripts/claude_hooks/`, the secret guards) and the plugin API. A pull
  request that changes them needs the maintainer's review: never weaken a guard to get a commit
  through. Human contributors read the same rules in `CONTRIBUTING.md`; keep the two in step.
- The hooks in `.claude/settings.json` run ruff on each Python file you edit, and say at the
  start of a session if this clone lacks the pre-commit hooks or ruff. Pass that on to the user.
