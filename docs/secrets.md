# Secrets and private data

Majakka is built to be published openly. Every value specific to an
environment stays out of git.

## What never goes in the repository

- Passwords, API tokens, SSH private keys, certificates
- Real inventories, hostnames, IP addresses, internal domains, usernames
- The identity of the dev host
- `.env`, `config/*.yaml` (other than `*.example.yaml`), `docker-compose.yml`, `secrets/`

The tracked example files use placeholders only: `*.example.lan`, the RFC 5737
range `192.0.2.0/24`, and `CHANGEME`.

## How secrets reach the app

Config and inventory files point to a secret by **name** (`credential_ref`).
At runtime `SecretStore` looks the name up in two places, in this order:

1. The file `/run/secrets/<name>`. Docker Compose secrets are mounted here
   read-only from `./secrets/<name>` next to your `docker-compose.yml`.
2. The environment variable `MAJAKKA_SECRET_<NAME>`.

Secret values are wrapped in `SecretValue`, which redacts itself when printed.
They are never logged, never returned by the API, and never stored in the database.

| Secret name         | Contents |
|---------------------|----------|
| `ssh_key_lab`       | Private SSH key used to reach targets (`chmod 600`) |
| `postgres_password` | Only needed with the `postgres` compose profile |
| `proxmox_api_token` | Example API token for a future plugin |

SSH host keys are checked against `/config/known_hosts`. If that file is
missing, SSH connections are refused. Verification is never switched off.

## Guardrails

| Layer | What it does |
|-------|--------------|
| `.gitignore` | Ignores env files, secrets, keys, real configs, compose overrides and data |
| `.dockerignore` | Keeps the same files out of image build contexts |
| pre-commit `gitleaks` | Scans staged changes for generic secrets |
| pre-commit `majakka-private-strings` | Rejects forbidden file types. Also rejects any string listed in your **untracked** `.git-blocklist` (dev hostnames, lab subnets, usernames) |
| CI `gitleaks` | Scans the full history on every push and PR |
| `.claude/settings.json` + `.claudeignore` | Stop Claude Code from reading secret files |

### One-time setup per clone

```sh
pip install pre-commit
pre-commit install
cp .git-blocklist.example .git-blocklist   # then list your real hostnames, IPs, domains
```

### If something leaks

1. Rotate the credential at once. Treat it as compromised.
2. Purge it from history with `git filter-repo`, then force-push. Do this
   before the repo is ever made public.
3. Add the value or pattern to `.git-blocklist` so it can't come back.
