"""State that is read from an Nginx Proxy Manager instance and cached between reads.

Only what the tables show: no configuration, users or passwords.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from .editing import address_of, nginx_problem

# How long before expiry to consider a certificate "expiring soon".
EXPIRY_SOON = timedelta(days=30)
Health = Literal["ok", "soon", "ended", "unknown"]


class ProxyHost(BaseModel):
    """One proxy host as the NPM API returns it."""

    model_config = ConfigDict(extra="ignore")

    id: int
    domain_names: list[str] = []
    forward_host: str = ""
    forward_port: int = 80
    forward_scheme: str = "http"
    enabled: int = 1  # 0/1 in older versions, and a bool in newer ones
    ssl_forced: int = 0
    certificate_id: int = 0  # 0 = no certificate
    access_list_id: int = 0  # 0 = everyone gets in
    problem: str = ""  # why nginx does not use it

    @field_validator("certificate_id", "access_list_id", mode="before")
    @classmethod
    def _none_is_0(cls, v: Any) -> Any:
        return 0 if v is None else v

    @classmethod
    def read(cls, raw: dict[str, Any]) -> ProxyHost:
        return cls.model_validate({**raw, "problem": nginx_problem(raw)})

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
        return address_of(self.model_dump())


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
    def name(self) -> str:
        return self.nice_name or self.primary_domain

    @property
    def is_letsencrypt(self) -> bool:
        return self.provider == "letsencrypt"

    @property
    def expires(self) -> datetime | None:
        at = self.expires_on
        return at if at is None or at.tzinfo else at.replace(tzinfo=UTC)

    def health(self, now: datetime) -> Health:
        if self.expires is None:
            return "unknown"
        if self.expires <= now:
            return "ended"
        return "soon" if self.expires < now + EXPIRY_SOON else "ok"


class AccessList(BaseModel):
    """Who gets in to the proxy hosts that use it."""

    id: int
    name: str = ""
    satisfy_any: bool = False
    users: int = 0  # how many
    rules: int = 0

    @classmethod
    def read(cls, raw: dict[str, Any]) -> AccessList:
        return cls(
            id=raw["id"],
            name=str(raw.get("name") or f"List {raw['id']}"),
            satisfy_any=bool(raw.get("satisfy_any")),
            users=len(raw.get("items") or []),
            rules=len(raw.get("clients") or []),
        )


class HostState(BaseModel):
    """What was last read from one NPM host."""

    address: str
    read_at: datetime
    proxy_hosts: list[ProxyHost] = []
    certificates: list[Certificate] = []
    access_lists: list[AccessList] = []
