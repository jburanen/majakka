"""OS types: what a host can be, and the settings each one asks for.

Part of the public plugin API. A plugin lists its own types in
``PluginManifest.os_types``. Core draws the form, checks the input, encrypts
the secrets and hands the result to plugins as ``host.settings`` and
``host.secret_refs``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from majakka.core.plugins.fields import FieldType, InputField, check_fields
from majakka.core.plugins.icons import Logo

# What the settings are called that a service account brings with it.
_ACCOUNT_FIELDS = {
    "linux": ("ssh", {"username", "auth", "ssh_key", "password", "account_password"}),
    "windows": ("winrm", {"username", "password"}),
}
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
    # Majakka can create its own account on it, the way it does on Linux or Windows. Needs the
    # transport of that type, and its fields for the login: start with ``[*LINUX.fields, ...]``.
    service_account: Literal["linux", "windows"] | None = None
    fields: list[InputField] = Field(default_factory=list)
    # How Majakka finds out the name and version of the OS, if /etc/os-release or Windows itself
    # does not say it right. A command for the shell of the host, without sudo, that prints lines
    # like in os-release: NAME="Proxmox VE" and VERSION_ID="9.1.2". Core runs it along with its
    # own check of the host, and tells everyone the result: host.facts["os"]. It changes nothing.
    read_os: str = ""
    # Shown with the OS of these hosts: SVG shapes on a 24x24 grid, filled, in colours like #1793d1.
    # Use currentColor for what is black or white, so that it shows on every theme. Without a logo,
    # Majakka goes by the name of the OS, for those that it knows.
    logo: Logo = ""

    @model_validator(mode="after")
    def _consistent(self) -> OSTypeSpec:
        check_fields(self.fields)
        if self.read_os and self.transport not in ("ssh", "winrm"):
            raise ValueError("read_os needs the transport ssh or winrm")
        if self.service_account:
            transport, names = _ACCOUNT_FIELDS[self.service_account]
            if self.transport != transport or not names <= {f.name for f in self.fields}:
                raise ValueError(
                    f"service_account={self.service_account} needs the transport {transport} "
                    f"and the fields {sorted(names)}"
                )
        return self


LINUX = OSTypeSpec(
    id="linux",
    label="Linux",
    description="Majakka signs in over SSH.",
    transport="ssh",
    service_account="linux",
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
    service_account="windows",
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
