"""Target kinds: what a target can be, and the settings each kind asks for.

Part of the public plugin API. A plugin lists its own kinds in
``PluginManifest.target_kinds``. Core draws the form, checks the input, encrypts
the secrets and hands the result to plugins as ``target.settings`` and
``target.secret_refs``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

KindId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
FieldName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class FieldType(StrEnum):
    TEXT = "text"
    NUMBER = "number"  # a whole number
    BOOL = "bool"
    SELECT = "select"
    # Secrets are stored encrypted and never shown again.
    SECRET = "secret"  # noqa: S105 - a type, not a password
    SECRET_TEXT = "secret_text"  # noqa: S105 - more than one line
    SSH_KEY = "ssh_key"  # a private key, checked when it is entered


SECRET_TYPES = frozenset({FieldType.SECRET, FieldType.SECRET_TEXT, FieldType.SSH_KEY})


class KindField(BaseModel):
    """One setting of a kind."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: FieldName
    label: str
    type: FieldType = FieldType.TEXT
    help: str = ""
    placeholder: str = ""
    required: bool = False
    default: str | int | bool | None = None
    choices: dict[str, str] = Field(default_factory=dict)  # SELECT: value -> label
    min: int | None = None  # NUMBER
    max: int | None = None
    # Only asked for (and required) when earlier SELECT fields have these values.
    when: dict[str, str] = Field(default_factory=dict)

    @property
    def is_secret(self) -> bool:
        return self.type in SECRET_TYPES

    @model_validator(mode="after")
    def _consistent(self) -> KindField:
        if (self.type is FieldType.SELECT) != bool(self.choices):
            raise ValueError(f"{self.name}: choices belong to a select field, which needs them")
        if self.type is FieldType.SELECT and self.default not in (None, *self.choices):
            raise ValueError(f"{self.name}: the default is not one of the choices")
        if self.is_secret and self.default is not None:
            raise ValueError(f"{self.name}: a secret cannot have a default")
        return self


class TargetKindSpec(BaseModel):
    """A kind of target. Declared in ``PluginManifest.target_kinds``.

    Core fills ``target.connection`` from the fields named ``username``, ``port``
    and ``auth``, and the first secret in use. A kind with transport "ssh" that
    uses those names works with ``ctx.transports``, like Linux.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: KindId
    label: str
    description: str = ""
    transport: str = Field(default="api", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    fields: list[KindField] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> TargetKindSpec:
        seen: dict[str, KindField] = {}
        for f in self.fields:
            if f.name in seen:
                raise ValueError(f"field {f.name} is declared twice")
            for name, value in f.when.items():
                if name not in seen or value not in seen[name].choices:
                    raise ValueError(f"{f.name}: 'when' needs a choice of an earlier select field")
            seen[f.name] = f
        return self


LINUX = TargetKindSpec(
    id="linux",
    label="Linux",
    description="Majakka signs in over SSH.",
    transport="ssh",
    fields=[
        KindField(name="username", label="SSH username", required=True),
        KindField(
            name="auth",
            label="Sign in with",
            type=FieldType.SELECT,
            choices={"key": "SSH key", "password": "Password"},
            default="key",
            required=True,
        ),
        KindField(
            name="port", label="SSH port", type=FieldType.NUMBER, default=22, min=1, max=65535
        ),
        KindField(
            name="ssh_key",
            label="SSH private key",
            type=FieldType.SSH_KEY,
            required=True,
            when={"auth": "key"},
            placeholder="Paste the whole private key file",
            help="Without a passphrase.",
        ),
        KindField(
            name="password",
            label="SSH password",
            type=FieldType.SECRET,
            required=True,
            when={"auth": "password"},
            help="Also used for sudo.",
        ),
        KindField(
            name="account_password",
            label="Account password",
            type=FieldType.SECRET,
            when={"auth": "key"},
            help="Only if sudo asks for it.",
        ),
        # Named after the exception, so that leaving it out means "check".
        KindField(
            name="skip_host_key_check",
            label="Don't check the SSH host key",
            type=FieldType.BOOL,
            default=False,
            help="Not recommended: another machine at this address could get the password.",
        ),
    ],
)

WINDOWS = TargetKindSpec(
    id="windows",
    label="Windows",
    description="Majakka signs in over WinRM.",
    transport="winrm",
    fields=[
        KindField(
            name="username",
            label="Username",
            required=True,
            placeholder="EXAMPLE\\majakka",
            help="A local or domain account that may use remote management.",
        ),
        KindField(name="password", label="Password", type=FieldType.SECRET, required=True),
        KindField(
            name="protocol",
            label="Connection",
            type=FieldType.SELECT,
            choices={
                "http": "HTTP, encrypted by Windows (5985)",
                "https": "HTTPS (5986)",
                "https_unverified": "HTTPS, any certificate (5986)",
            },
            default="http",
            help="HTTP is what Windows Server has on by default.",
        ),
    ],
)

CORE_KINDS = {k.id: k for k in (LINUX, WINDOWS)}
