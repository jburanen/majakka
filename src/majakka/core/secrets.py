"""Secret resolution.

Config and inventory files only ever contain secret *references* (names).
Values are resolved at runtime from, in order:

  1. A file ``<secrets_dir>/<name>`` (Docker/compose secrets, mounted read-only)
  2. An environment variable ``MAJAKKA_SECRET_<NAME>`` (upper-cased)

Secret values are never logged, never returned by the API, and never persisted
to the database. Future backends (Vault, 1Password, Bitwarden) can be added
as plugins implementing a SecretBackend capability.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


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


class SecretStore:
    def __init__(self, secrets_dir: Path) -> None:
        self._dir = secrets_dir

    def get(self, name: str) -> SecretValue:
        if not _NAME_RE.match(name):
            raise ValueError("invalid secret name")
        path = self._dir / name
        if path.is_file():
            return SecretValue(path.read_text(encoding="utf-8").rstrip("\n"))
        env_val = os.environ.get(
            f"MAJAKKA_SECRET_{name.upper().replace('-', '_').replace('.', '_')}"
        )
        if env_val is not None:
            return SecretValue(env_val)
        raise SecretNotFoundError(name)

    def path(self, name: str) -> Path:
        """Return the on-disk path of a file-based secret (e.g. an SSH key)."""
        if not _NAME_RE.match(name):
            raise ValueError("invalid secret name")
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
