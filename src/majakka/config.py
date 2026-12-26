"""Application settings.

Precedence (highest first):
  1. Environment variables prefixed ``MAJAKKA_`` (nested with ``__``)
  2. The YAML config file at ``MAJAKKA_CONFIG_FILE`` (default /config/majakka.yaml)
  3. Defaults below

Secrets are NEVER read from the YAML file. They are resolved by reference via
:mod:`majakka.core.secrets` from files in ``MAJAKKA_SECRETS_DIR`` (Docker secrets),
the encrypted vault, or environment variables.

Login methods and users are not configured here: the first-run wizard and the
web UI manage them (stored in the database, secrets in the vault).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict


class PluginSettings(BaseModel):
    # Plugin ids to enable. Empty list = enable every discovered plugin.
    enabled: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    # Extra directory scanned for drop-in plugins (mounted volume in Docker).
    directory: Path | None = Path("/plugins")
    # Per-plugin config blocks, keyed by plugin id.
    config: dict[str, dict[str, Any]] = Field(default_factory=dict)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="MAJAKKA_",
        env_nested_delimiter="__",
        extra="ignore",
    )

    env: str = "production"
    host: str = "0.0.0.0"  # noqa: S104 - container listens on all interfaces
    port: int = 8080
    # HTTPS, with a certificate from Settings -> HTTPS or from these PEM files, which then win.
    # The key can be in the same file as the certificate. See core/tls.py.
    tls_port: int = 8443
    tls_cert_file: str = ""
    tls_key_file: str = ""
    base_url: str = "http://localhost:8080"

    config_file: Path = Path("/config/majakka.yaml")
    data_dir: Path = Path("/data")
    secrets_dir: Path = Path("/run/secrets")

    database_url: str = "sqlite+aiosqlite:////data/majakka.db"

    # SSH host-key verification file (mounted, never committed). Required for SSH.
    ssh_known_hosts: Path = Path("/config/known_hosts")
    # Max hosts operated on concurrently by the job engine.
    max_concurrency: int = 5

    # Set on the Settings page since 0.1.6. A value here is taken over once.
    session_hours: int | None = None
    log_level: str | None = None

    plugins: PluginSettings = Field(default_factory=PluginSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, env_settings, YamlConfigSource(settings_cls))


class YamlConfigSource(PydanticBaseSettingsSource):
    """Loads non-secret settings from the YAML config file, if present."""

    def _load(self) -> dict[str, Any]:
        import os

        path = Path(os.environ.get("MAJAKKA_CONFIG_FILE", "/config/majakka.yaml"))
        if not path.is_file():
            return {}
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            raise ValueError(f"{path} must contain a YAML mapping")
        return data

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        return self._load().get(field_name), field_name, False

    def __call__(self) -> dict[str, Any]:
        return self._load()


@lru_cache
def get_settings() -> Settings:
    return Settings()
