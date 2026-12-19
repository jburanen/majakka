"""OS types: what a host can be, and the settings each one asks for.

Part of the public plugin API. A plugin lists its own types in
``PluginManifest.os_types``. Core draws the form, checks the input, encrypts
the secrets and hands the result to plugins as ``host.settings`` and
``host.secret_refs``.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from majakka.core.plugins.fields import FieldType, InputField, check_fields

OSTypeId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]


class OSTypeSpec(BaseModel):
    """A type of host, usually an operating system. Declared in ``PluginManifest.os_types``.

    Core fills ``host.connection`` from the fields named ``username``, ``port``
    and ``auth``, and the first secret in use. A type with transport "ssh" that
    uses those names works with ``ctx.transports``, like Linux.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: OSTypeId
    label: str
    description: str = ""
    transport: str = Field(default="api", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    fields: list[InputField] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> OSTypeSpec:
        check_fields(self.fields)
        return self


LINUX = OSTypeSpec(
    id="linux",
    label="Linux",
    description="Majakka signs in over SSH.",
    transport="ssh",
    fields=[
        InputField(name="username", label="SSH username", required=True),
        InputField(
            name="auth",
            label="Sign in with",
            type=FieldType.SELECT,
            choices={"key": "SSH key", "password": "Password"},
            default="key",
            required=True,
        ),
        InputField(
            name="port", label="SSH port", type=FieldType.NUMBER, default=22, min=1, max=65535
        ),
        InputField(
            name="ssh_key",
            label="SSH private key",
            type=FieldType.SSH_KEY,
            required=True,
            when={"auth": "key"},
            placeholder="Paste the whole private key file",
            help="Without a passphrase.",
        ),
        InputField(
            name="password",
            label="SSH password",
            type=FieldType.SECRET,
            required=True,
            when={"auth": "password"},
            help="Also used for sudo.",
        ),
        InputField(
            name="account_password",
            label="Account password",
            type=FieldType.SECRET,
            when={"auth": "key"},
            help="Only if sudo asks for it.",
        ),
        # Named after the exception, so that leaving it out means "check".
        InputField(
            name="skip_host_key_check",
            label="Don't check the SSH host key",
            type=FieldType.BOOL,
            default=False,
            help="Not recommended: another machine at this address could get the password.",
        ),
    ],
)

WINDOWS = OSTypeSpec(
    id="windows",
    label="Windows",
    description="Majakka signs in over WinRM.",
    transport="winrm",
    fields=[
        InputField(
            name="username",
            label="Username",
            required=True,
            placeholder="EXAMPLE\\majakka",
            help="A local or domain account that may use remote management.",
        ),
        InputField(name="password", label="Password", type=FieldType.SECRET, required=True),
        InputField(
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

CORE_OS_TYPES = {k.id: k for k in (LINUX, WINDOWS)}
