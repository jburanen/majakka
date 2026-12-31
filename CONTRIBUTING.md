# Contributing to Majakka

Thanks for helping. Majakka holds credentials that can change many machines, so a few
rules are strict. They are the same ones that [CLAUDE.md](CLAUDE.md) gives Claude Code.

## Set up your clone

Follow [docs/development.md](docs/development.md#local-setup). In short:

```sh
pip install -e ".[dev]"
pre-commit install
cp .git-blocklist.example .git-blocklist   # then list your own private names
```

`pre-commit install` is needed once in every clone. Without it, nothing checks your
commits for secrets or private names before CI does.

## Never commit private data

- No secrets, tokens, keys or passwords, and no real hostnames, IP addresses, internal
  domains or usernames. In code, tests, docs and screenshots use `example.lan`,
  `192.0.2.0/24` (RFC 5737) and `CHANGEME`.
- Put your own private names in `.git-blocklist` (never committed). The pre-commit hook
  then refuses any commit that contains one.
- Never use `git add -f` or `git commit --no-verify`. If a hook blocks a commit, fix the
  content.
- Set your git email to your GitHub noreply address
  (`git config user.email <id>+<login>@users.noreply.github.com`) if you don't want your
  own address in the public history.

## Make a change

1. Open an issue first for anything large, such as a new plugin or a change to the plugin
   API, so we can agree on core vs plugin before you write it.
2. Work on a branch: `feat/<name>`, `fix/<name>` or `docs/<name>`.
3. Before each commit run `ruff check . && ruff format --check . && mypy` and the tests you
   touched. CI also runs gitleaks, the full test suite and a Docker build. After a change to the
   dependencies in `pyproject.toml`, run `uv lock` and commit `uv.lock` too.
4. A functional change raises the third number of `__version__` in
   `src/majakka/__init__.py` and gets a [CHANGELOG.md](CHANGELOG.md) entry tagged `[core]`
   or `[modular:<id>]`. A changed plugin raises its manifest version and updates its
   README. Looks, wording and docs need no version.
5. Open a pull request and fill in the checklist. Pull requests are squash-merged and the
   branch is deleted afterwards.

Before merging, fetch `main`: if someone else merged first, take the next free version and
keep their CHANGELOG section below yours.

## Test on your dev host

CI runs lint, types, the test suite and the SAML tests in the built image on every push. Use
your own dev host for what CI cannot cover: real apt and a running stack.
`scripts/deploy-dev.sh` does this. Your dev host's name and address go only in
`~/.ssh/config` and the untracked `deploy/dev-host.env`, never in a tracked file.

- **Reachable over SSH**, directly or through a jump host with `ProxyJump`: run
  `scripts/deploy-dev.sh test|build|up` from your clone. It syncs your working tree, so you
  can test before you commit.
- **Reachable only through a shell on a jump host:** clone the repository on the dev host,
  `git pull` the branch you want to test, and run `scripts/deploy-dev.sh --local test|build|up`
  there.

See [docs/development.md](docs/development.md#dev-host-behind-a-jump-host) for the setup.

## Plugins

Plugins import only from `majakka.core.plugins` and `majakka.core.models`. See
[docs/plugins.md](docs/plugins.md) and the [plugin template](examples/plugin-template/).

The settings that a plugin has for one host go in the **Host details** drawer, and its tables about a host on its page for that host: see
[Host details](docs/plugins.md#host-details).

Every link to another site opens in a new tab and has the external link icon after its text. That happens by itself, see
[Web UI](docs/architecture.md#web-ui): never add the icon by hand.

## Files that need the maintainer's review

[.github/CODEOWNERS](.github/CODEOWNERS) lists them: the Claude Code settings and hooks,
the leak guards, CI, build files, the plugin API, authentication, and the code for secrets and connections. Changes there are
welcome, but they are reviewed with extra care, because they affect every contributor.

## Security issues

Don't open a public issue. See [SECURITY.md](SECURITY.md).

## Using Claude Code

The repository is set up for it: [CLAUDE.md](CLAUDE.md) holds the project rules, and
`.claude/settings.json` blocks reading secret files and bypassing the hooks. Personal
settings go in `.claude/settings.local.json`, which git ignores.
