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

Hosts, config files and database records point to a secret by
**name** (for example `credential_ref`). At runtime `SecretStore` looks the
name up in this order:

1. The file `/run/secrets/<name>`. Docker Compose secrets are mounted here
   read-only from `./secrets/<name>` next to your `docker-compose.yml`.
2. An **encrypted vault**, for secrets typed into the web UI or sent to the API.
   Each one is encrypted with a key derived from the master key. There are four:
   - `/data/vault/` holds those of login methods, such as an OIDC client
     secret. Only the auth service can read it. Plugins can't.
   - `/data/host-vault/` holds the SSH keys and passwords of hosts. Plugins
     can read it, because they work with the hosts. Deleting a host, or
     switching it to another way to sign in, deletes the secret.
   - `/data/plugin-vault/<plugin id>/` holds the secret settings of plugins, such
     as an API key, with a key for each plugin. Only that plugin can read them:
     not other plugins, and not through any secret name, Docker secret or
     variable. A plugin that is removed leaves its folder behind; delete it by
     hand if you want.
   - `/data/tls-vault/` holds the certificate for HTTPS and its private key, if they
     were imported in the web UI. Only core reads it, and no secret name leads to it.
3. The environment variable `MAJAKKA_SECRET_<NAME>`.

Secret values are wrapped in `SecretValue`, which redacts itself when printed.
They are never logged, never returned by the API, never shown again in the UI,
and never stored in the database. Local-user passwords are stored only as
Argon2id hashes.

To use a Docker secret instead of typing the value, enter `secret:<name>` in the
field. The master key is refused. For the credentials of a host, only administrators can choose a Docker secret:
whoever chooses one also decides which machine gets it. Operators can change such a host, and it keeps its secret.

Saved credentials belong to the machine that they were entered for. If you change the address or port of a host, or turn
off the check of its host key or certificate, enter them again.

### Master key

`majakka_secret_key` signs session cookies and encrypts the vault. Provide it
as a Docker secret (preferred) or through `MAJAKKA_SECRET_KEY`. It must be at
least 32 characters:

```sh
openssl rand -base64 48 > secrets/majakka_secret_key && chmod 600 secrets/majakka_secret_key
```

In the container, Majakka runs as the user 10001, and Compose keeps the owner of the files. Give them to that user, so that
only it can read them: `sudo chown 10001 secrets/*`. A file that `docker-compose.yml` lists has to exist: remove the entries of
those that you do not use.

If you provide neither, Majakka generates one into `/data/.secret_key` and
logs a warning. That works, but the key then sits in the same volume as the
data it protects. **Back the key up separately.** If it is lost or changed,
vault secrets can't be decrypted and everyone has to sign in again.

| Secret name         | Contents |
|---------------------|----------|
| `majakka_secret_key` | Master key: session signing and vault encryption |
| `majakka_tls_cert`, `majakka_tls_key` | Optional: HTTPS by Majakka itself, with `MAJAKKA_TLS_CERT_FILE` and `MAJAKKA_TLS_KEY_FILE` set to their paths in `/run/secrets/` |
| `ssh_key_lab`       | Optional: an SSH key for hosts, entered there as `secret:ssh_key_lab` |
| `postgres_password` | Only needed with the `postgres` compose profile |
| `proxmox_api_token` | Optional: an API token for a Proxmox host, entered there as `secret:proxmox_api_token`. Without it, [the plugin](../src/majakka/plugins/proxmox/README.md) creates one |

### Service accounts

Majakka can create its own account on a Linux, Windows or Proxmox host. You enter an
administrator's login for it. Majakka:

1. connects with that login. For SSH, the host key must be trusted first, also if
   checking is off for the host.
2. creates the account with a generated password of 32 characters, and on Linux an
   Ed25519 key. It only continues with an existing account if you allow that. System
   accounts, built-in accounts and the administrator's own are refused.
3. gives it administrator access if you chose that (selected by default for Linux): a rule in
   `/etc/sudoers.d/majakka-<name>`, or the local Administrators group. sudo still
   asks for the password, so the SSH key alone does not give root access. If sudo is missing,
   as on Proxmox VE, Majakka installs it with apt, but only if you allow that.
4. signs in with the new account to check it, and saves its secrets in the host vault.

The administrator's password and key are only kept in memory until then. They are not
stored or logged, and secrets are not put on command lines. The activity log has the name
of the new account and whether it got administrator access.

Requirements on Windows: WinRM is on, which is the default on Windows Server, for HTTP on port 5985. Windows
encrypts what is sent over it. To turn it on elsewhere, run `Enable-PSRemoting -SkipNetworkProfileCheck -Force` in
PowerShell as an administrator. HTTPS (port 5986) needs a certificate and a listener too: the page where you create the
account has the commands, and opens them if Majakka cannot connect. Domain
controllers have no local accounts. For administrator access, remote sign-ins of local
administrators must be allowed (`LocalAccountTokenFilterPolicy`). Majakka does not
change this setting, but says so if it is in the way.

### Domain accounts on Windows

In place of a new local account, a Windows host can use an account that is in the domain already. Create it in Active
Directory first. Then choose **Use a domain account** where you set up the account of the host. With the login of a
temporary administrator of that machine, Majakka:

1. adds the domain account to the local group Remote Management Users
2. signs in with it. If that fails, it takes it out of the group again.
3. adds it to the local Administrators group, if you chose that, and checks that it works.

Majakka changes nothing in Active Directory. If the account has its rights already, for example by a Group Policy or on
a domain controller, leave the temporary administrator empty.

Majakka reads the domain of each Windows host along with its other checks. It offers the domain accounts it uses for
other hosts that, by their address, are in the same domain. For an address without a domain, such as an IP address, it
offers all of them. If you use a temporary administrator, Majakka checks the domain on the machine before it signs in
with the account.

If the account has access to a new host already, choose it under **Use an existing account** when you add the host. No
password is needed. Majakka signs in on that host with the account at once, so only add machines that you trust: one that
someone else controls could try to guess the password from that sign-in.

If you change the password in the domain, enter the new one under **Settings → Host credentials**. Majakka tries it on
one host, and if that works, saves it for all hosts with that account. If the host refuses it, nothing changes: a wrong
password on all hosts could lock the account. Hosts whose password is a Docker secret are left alone. Majakka never
changes the password in the domain itself.

Each host has its own encrypted copy of the password. One account for many hosts also means that its password gives access to all of them, which is not so for local accounts.

### SSH host keys

Majakka only connects over SSH if the machine presents a host key you trust:

- **Accept it in the web UI.** When you add a host, Majakka fetches its key and
  shows the fingerprint. Compare it with the machine, then accept it. If a key
  changes, connections are refused until you accept the new one on the host's key
  page: follow the link in the **Host key** column, or **Advanced** on the host.
- **Import it** on the same page, from `known_hosts` or `ssh-keyscan` output. The API
  can also import for many hosts at once (`POST /api/host-keys/import`).
- **List it in `/config/known_hosts`.** This file is optional, and Majakka only
  reads it.

Keys from the first two are stored in the database, per address and port, and
are used instead of the file for that address. They are deleted when the host is
deleted or gets another address, unless another host has the same one. A key marked `@revoked` in the
file is always refused. Host keys are public, so they are not encrypted.

Checking can be turned off for a single host. Anyone who can answer at that
address can then receive its password and commands, so avoid it. The audit log
records this, and every key that is accepted, imported or deleted.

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
