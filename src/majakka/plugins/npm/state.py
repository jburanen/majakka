"""State that is read from an Nginx Proxy Manager instance and cached between reads."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator


class ProxyHost(BaseModel):
    """One proxy host as the NPM API returns it."""

    model_config = ConfigDict(extra="ignore")

    id: int
    domain_names: list[str] = []
    forward_host: str = ""
    forward_port: int = 80
    forward_scheme: str = "http"
    enabled: int = 1  # NPM uses 0/1, not bool
    ssl_forced: int = 0
    certificate_id: int = 0  # 0 = no certificate

    @property
    def is_enabled(self) -> bool:
        return self.enabled == 1

    @property
    def has_ssl(self) -> bool:
        return self.certificate_id > 0

    @property
    def primary_domain(self) -> str:
        return self.domain_names[0] if self.domain_names else f"host-{self.id}"

    @property
    def forward_target(self) -> str:
        return f"{self.forward_scheme}://{self.forward_host}:{self.forward_port}"


class Certificate(BaseModel):
    """An SSL certificate managed by NPM."""

    model_config = ConfigDict(extra="ignore")

    id: int
    provider: str = "other"  # "letsencrypt" or "other"
    nice_name: str = ""
    domain_names: list[str] = []
    expires_on: datetime | None = None

    @field_validator("expires_on", mode="before")
    @classmethod
    def _coerce_expires(cls, v: Any) -> Any:
        # NPM can return "0000-00-00 00:00:00" for certificates with no known expiry.
        if isinstance(v, str) and (v.startswith("0000") or not v.strip()):
            return None
        return v

    @property
    def primary_domain(self) -> str:
        return self.domain_names[0] if self.domain_names else self.nice_name or f"cert-{self.id}"

    @property
    def provider_label(self) -> str:
        if self.provider == "letsencrypt":
            return "Let's Encrypt"
        return self.nice_name or "Custom"


class HostState(BaseModel):
    """What was last read from one NPM host."""

    address: str
    read_at: datetime
    proxy_hosts: list[ProxyHost] = []
    certificates: list[Certificate] = []
