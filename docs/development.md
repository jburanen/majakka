# Development

## Local setup

The rules for contributors are in [CONTRIBUTING.md](../CONTRIBUTING.md).

```sh
python3.12 -m venv .venv
. .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pre-commit install
cp .git-blocklist.example .git-blocklist   # list your real private strings
pytest -q -n 8                  # on 8 processor cores at once; without -n, one test at a time
```

`pre-commit install` is needed once in every clone: git does not install hooks by itself.
Without it, commits are not checked for secrets, private names or ruff problems, and CI is the
first to notice.

`tests/test_direct_uploads_browser.py` runs in a real browser, without a window. It uses the Chrome or Edge that is
installed, and is skipped if there is none, except in CI.

### Checks that run by themselves

- **On every commit**, with the pre-commit hooks: secret scanning, the private-string guard
  (with your `.git-blocklist`), ruff and ruff-format.
- **In VS Code**: open the folder and install the recommended extensions
  (`.vscode/extensions.json`). The Ruff extension fixes and formats Python files on save.
- **With Claude Code**: the hooks in `.claude/settings.json` run ruff on each Python file
  Claude edits, and tell Claude at the start of a session if the pre-commit hooks, ruff or the
  blocklist are missing. They use the `.venv` of the project if there is one.
- **In CI**, on every push and pull request: gitleaks, the check for files that must stay private,
  ruff, mypy, pytest, a Docker build, and the SAML tests in that image.

### Dependencies

`uv.lock` has the exact version and hash of every Python package. CI and the Docker image install
those. After a change to the dependencies in `pyproject.toml`, run `uv lock`
([uv](https://docs.astral.sh/uv/), `pip install uv`) and commit both files. `uv lock --upgrade`
takes the newest versions. Dependabot opens pull requests for new versions, and for the digests of
the images in the `Dockerfile` and the actions in CI. What compiles lxml and xmlsec in the image,
such as setuptools and the Debian packages, is not locked.

ruff is pinned to one version in `pyproject.toml` and `.pre-commit-config.yaml`, so that all
of these agree. A test fails if the two differ: update both together.

Run locally with a config in development mode:

```sh
export MAJAKKA_ENV=development MAJAKKA_CONFIG_FILE=./config/majakka.yaml \
       MAJAKKA_DATA_DIR=./data MAJAKKA_SECRETS_DIR=./secrets \
       MAJAKKA_DATABASE_URL=sqlite+aiosqlite:///./data/majakka.db
majakka serve
```

## Build the image from source

The example compose file runs the released image. To build your own, in a clone of the repository:

```sh
cp deploy/docker-compose.example.yml docker-compose.yml   # then uncomment build: in it
cp env.example .env                                       # then set MAJAKKA_IMAGE=majakka:dev
mkdir -p secrets
openssl rand -base64 48 > secrets/majakka_secret_key
chmod 600 secrets/* && sudo chown 10001 secrets/*
docker compose build --build-arg COMMIT="$(git rev-parse HEAD)" && docker compose up -d
```

`COMMIT` is the build number that the sidebar shows below the version, and that a click copies. Released images have none.

Set `MAJAKKA_BASE_URL` in `.env` too, as in the [quick start](../README.md#quick-start-docker-compose). The first build takes
some minutes, because it compiles lxml and xmlsec.

## Database changes

Majakka upgrades its database with [Alembic](https://alembic.sqlalchemy.org/)
migrations at startup. When you change a model in `core/db.py`:

1. Create a migration against a scratch database at the current schema:
   ```sh
   export MAJAKKA_DATABASE_URL=sqlite+aiosqlite:///./scratch.db
   alembic upgrade head
   alembic revision --autogenerate --rev-id 0003 -m "what changed"
   ```
2. Rename the new file in `core/migrations/versions/` to match the others
   (`v0003_what_changed.py`) and review it. Autogenerate sees a renamed column as
   a drop and an add, which would lose its data.
3. Run `pytest`. A test fails if the models and migrations disagree.

Never edit a migration that has been released. Back up `/data` before upgrading
an install you care about: an older Majakka refuses to start on a newer database.

## Dev host workflow

The dev host is a Docker host reached over SSH. Its identity lives only in
untracked files.

1. Add a host alias to `~/.ssh/config` (outside the repo):
   ```
   Host majakka-dev
       HostName <real hostname>
       User <user>
       IdentityFile ~/.ssh/<key>
   ```
2. `cp deploy/dev-host.env.example deploy/dev-host.env` and set `DEV_SSH_HOST=majakka-dev`.
3. Set up the dev host once, in `$DEV_DEPLOY_DIR`. Create `.env`,
   `docker-compose.yml`, `config/` and `secrets/` from the examples, and turn on
   [building from source](#build-the-image-from-source). These files are created on the host and are never synced from your workstation.
4. Deploy and test:
   ```sh
   scripts/deploy-dev.sh up     # sync tracked files, build and start
   scripts/deploy-dev.sh test   # ruff + pytest in a throwaway container
   scripts/deploy-dev.sh apt    # the apt plugin with real apt, in throwaway containers
   scripts/deploy-dev.sh nginx  # the nginx plugin with real nginx, in a throwaway container
   # The same with nginx in containers: as root, on a machine to throw away that runs Docker.
   MAJAKKA_TEST_NGINX_DOCKER=1 pytest -q tests/test_nginx_docker_real.py
   scripts/deploy-dev.sh logs
   ```

`deploy-dev.sh` ships only the files git would track (`git ls-files -co
--exclude-standard`), so ignored local secrets never leave your machine.

### Dev host behind a jump host

Each contributor uses their own dev host. If you can reach yours only through a
jump host, pick one of these.

**ProxyJump (preferred).** If the jump host lets SSH through, put the jump in
`~/.ssh/config` and nothing else changes. `deploy-dev.sh` still syncs your
working tree, so you can test changes before you commit them:

```
Host lab-jump
    HostName jump.example.lan
    User CHANGEME

Host majakka-dev
    HostName 192.0.2.10
    User CHANGEME
    ProxyJump lab-jump
```

Every action opens a few SSH connections, each through the jump. On Linux and
macOS, `ControlMaster auto`, `ControlPath ~/.ssh/cm-%r@%h:%p` and
`ControlPersist 10m` on `majakka-dev` reuse one connection. Windows OpenSSH
does not support them.

**`--local` on the dev host.** If the jump host only gives you a shell, work
from a clone on the dev host itself. The dev host needs Docker and outbound
access to GitHub.

1. Clone the repository on the dev host. The clone is the deploy directory:
   create `.env`, `docker-compose.yml`, `config/` and `secrets/` in it from
   the examples, once, and turn on
   [building from source](#build-the-image-from-source). Git ignores them, so pulls never touch them.
2. Bring in the commits to test, then run the same actions with `--local`:
   ```sh
   git fetch && git switch <branch> && git pull --ff-only   # or main
   scripts/deploy-dev.sh --local test    # lint, types and pytest
   scripts/deploy-dev.sh --local build   # image, plus the SAML tests
   scripts/deploy-dev.sh --local up      # build and start the stack
   ```

With `--local`, nothing is synced and no SSH is used: the actions run in the
clone. `deploy/dev-host.env` is optional there, and only `DEV_COMPOSE_PROJECT`
is read from it. You can only test what you have pushed, so push work in
progress to your feature branch first. Never commit the files you created on
the dev host.

Either way, a redeploy stops any job that is running, so check the Jobs page
before you run `up`.

### Factory reset

To start over at the first-run wizard, run this on the Docker host, in the
deploy directory:

```sh
bash scripts/factory-reset.sh        # asks first; --yes skips the question
```

It deletes all Majakka data (users, login methods, the secret vault, job
history), restarts Majakka and prints the new setup token. `.env`, `config/`,
`plugins/` and `secrets/` are kept. There is no undo.

## Screenshots

The pictures in the README come from `scripts/readme_screenshots.py`. It runs Majakka on this machine with a
made-up lab: hosts in `example.lan` and `192.0.2.0/24`, and a Proxmox VE, all answered by the fakes of the tests.
Nothing goes to the network, and nothing of your own Majakka is used. Microsoft Edge takes the pictures.

```sh
pip install -e ".[dev,screenshots]"
pytest scripts/readme_screenshots.py   # writes docs/screenshots/*.png
```

Run it again after a change to how a page looks, and look at the pictures before you commit them.

## Versions

Every functional change (feature, fix, changed behavior) raises the third number
of `__version__` in `src/majakka/__init__.py` and gets a section in
[CHANGELOG.md](../CHANGELOG.md). Cosmetic changes (looks, wording, docs) don't.

Roadmap versions are milestones. The second number goes up, and the third goes
back to 0, only when every item of that milestone is complete: releases stay on
0.5.x until all v0.6 items are done, then 0.6.0 follows.

## Release flow

1. Merge the version to release to `main`, and wait until CI is green there.
2. Create a release with the tag `vX.Y.Z`, the same as `__version__`. While Majakka is a beta, mark it as a pre-release:
   ```sh
   gh release create vX.Y.Z --target main --prerelease --title "vX.Y.Z (beta)" --notes "..."
   ```
3. The tag starts `.github/workflows/release.yml`. It checks that the tag fits the version and is on `main`, builds the
   image, tests it, and pushes it to `ghcr.io/jburanen/majakka` as `vX.Y.Z` and `latest`.
