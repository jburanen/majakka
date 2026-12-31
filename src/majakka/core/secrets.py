"""Secret resolution.

Config, inventory and database records only ever contain secret *references*
(names). Values are resolved at runtime from, in order:

  1. A file ``<secrets_dir>/<name>`` (Docker/compose secrets, mounted read-only)
  2. An encrypted vault in ``<data_dir>`` (secrets entered in the web UI or API):
     ``vault/`` for login methods, ``host-vault/`` for hosts
  3. An environment variable ``MAJAKKA_SECRET_<NAME>`` (upper-cased)

Vault entries are encrypted with a key derived from the master key
(see :func:`load_master_key`).

The secret settings of plugins are elsewhere: in ``plugin-vault/<plugin id>/``, each plugin with a
key of its own, see :class:`PluginSecrets`. Nothing above reaches them, and a plugin only gets its
own. Secret values are never logged, never returned
by the API, and never stored in the database.
"""

from __future__ import annotations

import base64
import contextlib
import os
import re
import secrets as pysecrets
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from majakka.log import get_logger

_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
MASTER_KEY_SECRET = "majakka_secret_key"  # noqa: S105 - a secret name
OLD_VAULT = "target-vault"  # before 0.1.11, with entries named target.<id>.<field>
HOST_VAULT = "host-vault"
HOST_PREFIX = "host."  # vault entries of hosts: host.<id>.<field>
PLUGIN_VAULT = "plugin-vault"
# A secret name that starts with one of these is never looked up: it would pass for a plugin secret.
PLUGIN_PREFIXES = ("plugin.", "plugin-vault")
_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")  # as PluginManifest.id
log = get_logger(__name__)


class SecretNotFoundError(KeyError):
    pass


class SecretValue:
    """Wrapper that prevents accidental printing/logging of a secret."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "SecretValue('********')"

    __str__ = __repr__


def _check_name(name: str) -> None:
    if not _NAME_RE.match(name):
        raise ValueError("invalid secret name")


def check_reference(name: str) -> None:
    """Check a secret name that a user entered. The master key is off limits: as
    the password of a host it would be sent to that host."""
    _check_name(name)
    if name.lower() in (MASTER_KEY_SECRET, "key"):  # "key": MAJAKKA_SECRET_KEY
        raise ValueError("the master key cannot be used as a credential")
    if name.lower().startswith(HOST_PREFIX):
        raise ValueError("the credentials of another host cannot be used")
    if name.lower().startswith(PLUGIN_PREFIXES):
        raise ValueError("the settings of plugins cannot be used as credentials")


def load_master_key(secrets_dir: Path, data_dir: Path) -> bytes:
    """Return the master key material.

    Sources, in order: Docker secret ``majakka_secret_key``, the environment
    variable ``MAJAKKA_SECRET_KEY``, then ``<data_dir>/.secret_key``. If none
    exists, a key is generated into ``<data_dir>/.secret_key`` with a warning:
    a key stored next to the data it protects only guards against leaks of
    the database or vault files alone.
    """
    docker = secrets_dir / MASTER_KEY_SECRET
    if docker.is_file():
        value = docker.read_text(encoding="utf-8").strip()
    else:
        value = os.environ.get("MAJAKKA_SECRET_KEY", "").strip()
    if not value:
        key_file = data_dir / ".secret_key"
        if key_file.is_file():
            value = key_file.read_text(encoding="utf-8").strip()
        else:
            data_dir.mkdir(parents=True, exist_ok=True)
            value = pysecrets.token_urlsafe(48)
            # Never readable for others, not even for a moment.
            made = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with open(made, "w", encoding="utf-8") as f:
                f.write(value + "\n")
            log.warning(
                "secrets.generated_master_key",
                hint="Provide MAJAKKA_SECRET_KEY or the majakka_secret_key Docker secret "
                "and keep it out of the data volume backups.",
            )
    if len(value) < 32:
        raise ValueError("master key must be at least 32 characters")
    return value.encode()


def derive_key(master: bytes, purpose: str) -> bytes:
    """Derive an independent 32-byte key for one purpose (vault, sessions, ...)."""
    return HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=f"majakka:{purpose}".encode()
    ).derive(master)


class SecretVault:
    """Encrypted, writable secret storage for values entered through the web UI."""

    def __init__(self, directory: Path, master_key: bytes, purpose: str = "vault") -> None:
        self._dir = directory
        self._fernet = Fernet(base64.urlsafe_b64encode(derive_key(master_key, purpose)))

    def _path(self, name: str) -> Path:
        _check_name(name)
        return self._dir / f"{name}.enc"

    def put(self, name: str, value: str) -> None:
        path = self._path(name)
        self._dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self._dir, 0o700)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(self._fernet.encrypt(value.encode()))
        os.chmod(tmp, 0o600)
        tmp.replace(path)

    def get(self, name: str) -> SecretValue | None:
        path = self._path(name)
        if not path.is_file():
            return None
        try:
            return SecretValue(self._fernet.decrypt(path.read_bytes()).decode())
        except InvalidToken as exc:
            raise ValueError(
                f"vault entry {name!r} cannot be decrypted (master key changed?)"
            ) from exc

    def delete(self, name: str) -> None:
        self._path(name).unlink(missing_ok=True)

    def has(self, name: str) -> bool:
        return self._path(name).is_file()

    def clear(self) -> None:
        """Delete every entry."""
        for path in self._dir.glob("*.enc"):
            path.unlink(missing_ok=True)


class PluginSecrets:
    """The secret settings of one plugin, such as an API key. Each plugin has a directory and a
    key of its own, so an entry copied to another plugin cannot be read there. Core gives each
    plugin only the one with its own id, and checks the names against its manifest."""

    def __init__(self, directory: Path, master_key: bytes, plugin_id: str) -> None:
        if not _PLUGIN_ID_RE.match(plugin_id):
            raise ValueError("invalid plugin id")
        self.plugin_id = plugin_id
        self._vault = SecretVault(directory / plugin_id, master_key, f"plugin-vault:{plugin_id}")

    def get(self, name: str) -> SecretValue | None:
        return self._vault.get(name)

    def put(self, name: str, value: str) -> None:
        self._vault.put(name, value)

    def delete(self, name: str) -> None:
        self._vault.delete(name)

    def has(self, name: str) -> bool:
        return self._vault.has(name)

    def clear(self) -> None:
        self._vault.clear()


def move_old_vault(data_dir: Path) -> None:
    """Hosts were called targets before 0.1.11. Migration 0008 renames the references
    in the database. Safe to repeat if it was interrupted."""
    old, new = data_dir / OLD_VAULT, data_dir / HOST_VAULT
    if not old.is_dir():
        return
    new.mkdir(parents=True, exist_ok=True)
    os.chmod(new, 0o700)
    for path in old.glob("target.*.enc"):
        path.replace(new / f"{HOST_PREFIX}{path.name.removeprefix('target.')}")
    with contextlib.suppress(OSError):  # something else is in it: leave that alone
        old.rmdir()
    log.info("secrets.vault_moved", old=OLD_VAULT, new=HOST_VAULT)


class SecretStore:
    def __init__(self, secrets_dir: Path, vault: SecretVault | None = None) -> None:
        self._dir = secrets_dir
        self.vault = vault

    def get(self, name: str) -> SecretValue:
        _check_name(name)
        if name.lower().startswith(PLUGIN_PREFIXES):
            # By no route: a Docker secret or a variable with such a name would pass for one.
            raise SecretNotFoundError(name)
        path = self._dir / name
        if path.is_file():
            return SecretValue(path.read_text(encoding="utf-8").rstrip("\n"))
        if self.vault is not None:
            value = self.vault.get(name)
            if value is not None:
                return value
        env_val = os.environ.get(
            f"MAJAKKA_SECRET_{name.upper().replace('-', '_').replace('.', '_')}"
        )
        if env_val is not None:
            return SecretValue(env_val)
        raise SecretNotFoundError(name)

    def path(self, name: str) -> Path:
        """Return the on-disk path of a file-based secret (e.g. an SSH key)."""
        _check_name(name)
        path = self._dir / name
        if not path.is_file():
            raise SecretNotFoundError(name)
        return path

    def exists(self, name: str) -> bool:
        try:
            self.get(name)
        except (SecretNotFoundError, ValueError):
            return False
        return True
