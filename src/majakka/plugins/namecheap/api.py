"""The Namecheap XML API: the calls, what they answer, and what their errors mean.

Every call is an HTTP POST to ``/xml.response`` with the global parameters ApiUser, ApiKey,
UserName, ClientIp and Command. The answer is XML: ``<ApiResponse Status="OK">`` with a
``<CommandResponse>``, or ``Status="ERROR"`` with ``<Errors><Error Number="...">``. The examples in
the documentation use three different namespaces, or none, so namespaces are ignored.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Protocol
from xml.etree import ElementTree as ET

from pydantic import BaseModel

HOSTS = {"production": "api.namecheap.com", "sandbox": "api.sandbox.namecheap.com"}
ENVIRONMENTS = {"sandbox": "Sandbox (for testing)", "production": "Production"}
PATH = "/xml.response"
# Where people sign in, for the steps of the setup.
SITES = {"production": "https://www.namecheap.com", "sandbox": "https://www.sandbox.namecheap.com"}
API_ACCESS = {
    "production": "https://ap.www.namecheap.com/settings/tools/apiaccess/",
    "sandbox": "https://ap.www.sandbox.namecheap.com/settings/tools/apiaccess/",
}
TIMEOUT = 30  # seconds for one call
PAGE_SIZE = 100  # domains.getList allows 10 to 100
MAX_PAGES = 100  # 10 000 domains
# The documentation gives no limits, so stay well below what an API like this allows.
CALLS = 20  # in
WINDOW = 60  # seconds
LOCKED_OUT = 30 * 60  # seconds without calls after "too many login attempts"
MAX_USER = 20  # ApiUser and UserName
MAX_KEY = 50
MAX_SLD, MAX_TLD = 70, 10

# Global errors, from the documentation of the global parameters.
IP_NOT_ALLOWED = {1011150, 1017150, 1017105}
WRONG_LOGIN = {1010102, 1011102, 1050900, 1016103, 1019103}
ACCOUNT_LOCKED = {1017101, 1017103, 1017410}
TOO_MANY_LOGINS = 1017411
OUR_MISTAKE = {1010101, 1010104, 1010105, 1011105, 1030408}  # a parameter is missing
AUTH = IP_NOT_ALLOWED | WRONG_LOGIN | ACCOUNT_LOCKED | OUR_MISTAKE | {TOO_MANY_LOGINS}
# Those of the commands used here.
NOT_IN_ACCOUNT = {2019166, 2016166, 4011103}
NO_EDIT_RIGHTS = 2030166
NOT_OUR_DNS = 2030288
TOO_MANY_RECORDS = {3013288, 4013288}
THEIR_PROBLEM = {4022288, 4023330, 3031510, 3050900, 5050900, 5050169, 5019169, 3011288}

# Never the address that the internet sees: private, shared (CGNAT), loopback and link-local.
_LOCAL_NETWORKS = [
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "224.0.0.0/3",
    )
]
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


class ApiError(Exception):
    """What Namecheap answered, or why there was no usable answer. The text never has the key."""

    def __init__(self, text: str, number: int | None = None) -> None:
        super().__init__(text)
        self.number = number

    @property
    def is_auth(self) -> bool:
        """About the credentials or the address: trying again does not help."""
        return self.number in AUTH

    def address(self) -> str | None:
        """The IPv4 address that Namecheap names in the message, if any."""
        for found in _IPV4.findall(str(self)):
            try:
                if ipaddress.ip_address(found).version == 4:
                    return str(found)
            except ValueError:
                continue
        return None

    def advice(self) -> str:
        """What to do about it, for people."""
        n = self.number
        if n in IP_NOT_ALLOWED:
            return (
                "Namecheap does not accept calls from Majakka's address. Check that the public "
                "IPv4 address in the setup is right, and that it is whitelisted at Namecheap."
            )
        if n in WRONG_LOGIN:
            return "Check the username and the API key, and that API access is on at Namecheap."
        if n in ACCOUNT_LOCKED:
            return "The Namecheap account is disabled or locked. Contact Namecheap."
        if n == TOO_MANY_LOGINS:
            return (
                "Namecheap saw too many failed sign-ins. Majakka makes no calls for 30 minutes. "
                "Check the credentials meanwhile."
            )
        if n in OUR_MISTAKE:
            return "Majakka sent a request that Namecheap could not use. This is a bug in Majakka."
        if n in NOT_IN_ACCOUNT:
            return "The domain is not in this Namecheap account."
        if n == NO_EDIT_RIGHTS:
            return "This account may not change the domain."
        if n == NOT_OUR_DNS:
            return "The domain does not use Namecheap's DNS servers, so its records are elsewhere."
        if n in TOO_MANY_RECORDS:
            return "Namecheap refuses that many records for one domain."
        if n in THEIR_PROBLEM:
            return "A problem at Namecheap. Try again later."
        return ""


@dataclass(frozen=True, slots=True)
class Credentials:
    username: str
    key: str = field(repr=False)
    client_ip: str
    environment: str = "sandbox"

    @property
    def host(self) -> str:
        return HOSTS[self.environment]

    def same_as(self, other: Credentials | None) -> bool:
        return other is not None and (
            self.username,
            self.key,
            self.client_ip,
            self.environment,
        ) == (other.username, other.key, other.client_ip, other.environment)


def check_username(value: str) -> str:
    value = value.strip()
    if not value or len(value) > MAX_USER or not re.fullmatch(r"[A-Za-z0-9._-]+", value):
        raise ValueError(f"Username: up to {MAX_USER} letters, digits, dots, - and _.")
    return value


def check_ip(value: str) -> str:
    """A public IPv4 address. Raises ValueError with a message."""
    value = value.strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise ValueError("Public IP: enter an IPv4 address, such as 192.0.2.10.") from None
    if address.version != 4:
        raise ValueError("Public IP: Namecheap only takes IPv4 addresses.")
    if any(address in n for n in _LOCAL_NETWORKS):
        raise ValueError(
            "Public IP: that is a private address. Enter the one that Majakka's calls come "
            "from on the internet."
        )
    return value


def split_domain(domain: str) -> tuple[str, str]:
    """SLD and TLD, for the domain as domains.getList names it: example.co.uk is example and
    co.uk. Raises ValueError."""
    sld, _, tld = domain.strip().lower().partition(".")
    if not sld or not tld or len(sld) > MAX_SLD or len(tld) > MAX_TLD:
        raise ValueError(f"Not a domain that Namecheap can have: {domain[:100]}")
    return sld, tld


# ------------------------------------------------------------------ XML
def _local(tag: str) -> str:
    return tag.rpartition("}")[2]


def parse(text: str) -> ET.Element:
    """The ApiResponse, without namespaces. Raises ApiError."""
    head = text[:2000].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in text.upper():
        raise ApiError("Namecheap's answer has a document type, which Majakka does not read.")
    try:
        # Only after refusing DOCTYPE and ENTITY above: no entities, so no XML bombs.
        root = ET.fromstring(text)  # noqa: S314
    except ET.ParseError:
        raise ApiError("Namecheap's answer is not XML that Majakka can read.") from None
    for element in root.iter():
        element.tag = _local(element.tag)
    if root.tag != "ApiResponse":
        raise ApiError("Namecheap's answer is not an ApiResponse.")
    return root


def _errors(root: ET.Element) -> ApiError | None:
    if (root.get("Status") or "").upper() == "OK":
        return None
    errors = root.find("Errors")
    first = errors.find("Error") if errors is not None else None
    if first is None:
        return ApiError("Namecheap answered with an error, but did not say which.")
    number = first.get("Number", "")
    text = " ".join((first.text or "").split())[:500]
    return ApiError(text or "No message.", int(number) if number.isdecimal() else None)


def _true(value: str | None) -> bool:
    return (value or "").strip().lower() == "true"


def _date(value: str | None) -> date | None:
    try:
        return datetime.strptime((value or "").strip(), "%m/%d/%Y").date()
    except ValueError:
        return None


# ------------------------------------------------------------------ what is read
class Domain(BaseModel):
    name: str
    expires: date | None = None
    expired: bool = False
    locked: bool = False
    auto_renew: bool = False
    our_dns: bool = True  # IsOurDNS: Namecheap BasicDNS or PremiumDNS


class Host(BaseModel):
    """A DNS record, as getHosts names it. ``extra``: the other attributes, as they were read."""

    host_id: str = ""
    name: str
    type: str
    address: str
    mxpref: int = 10
    ttl: int = 1800
    extra: dict[str, str] = {}


class HostList(BaseModel):
    domain: str
    our_dns: bool
    email_type: str | None = None  # not in the documentation, but read if it is there
    hosts: list[Host]
    attributes: dict[str, str] = {}  # of DomainDNSGetHostsResult


class DomainInfo(BaseModel):
    status: str = ""  # OK, Locked or Expired
    can_modify: bool = True


_HOST_KEYS = {"HostId", "Name", "Type", "Address", "MXPref", "TTL"}


def _number(value: str | None, name: str, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    if not value.strip().isdecimal():
        raise ApiError(f"Namecheap's answer has a {name} that is not a number: {value[:20]!r}.")
    return int(value)


def hosts_of(result: ET.Element) -> HostList:
    """The records in a DomainDNSGetHostsResult. Raises ApiError if anything in it is not what
    Majakka knows: writing would then risk losing what it did not understand."""
    hosts: list[Host] = []
    for child in result:
        if child.tag.lower() != "host":
            raise ApiError(f"Namecheap's answer has an unknown part: {child.tag[:40]}.")
        a = child.attrib
        if not a.get("Name") or not a.get("Type") or a.get("Address") is None:
            raise ApiError("Namecheap's answer has a record without a name, type or value.")
        hosts.append(
            Host(
                host_id=a.get("HostId", ""),
                name=a["Name"],
                type=a["Type"].upper(),
                address=a["Address"],
                mxpref=_number(a.get("MXPref"), "MXPref", 10),
                ttl=_number(a.get("TTL"), "TTL", 1800),
                extra={k: v for k, v in a.items() if k not in _HOST_KEYS},
            )
        )
    attributes = dict(result.attrib)
    email = attributes.get("EmailType", "").strip().upper() or None
    return HostList(
        domain=attributes.get("Domain", ""),
        our_dns=_true(attributes.get("IsUsingOurDNS")),
        email_type=email,
        hosts=hosts,
        attributes=attributes,
    )


# ------------------------------------------------------------------ the client
class Http(Protocol):
    """What ctx.transports.open_web_api() gives."""

    async def __aenter__(self) -> Any: ...

    async def __aexit__(self, *exc: object) -> None: ...


class Limiter:
    """No more than CALLS calls in WINDOW seconds, and none at all for a while after Namecheap
    saw too many failed sign-ins."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._calls: list[float] = []
        self._lock = asyncio.Lock()
        self.locked_until = 0.0

    def lock_out(self) -> None:
        self.locked_until = self._clock() + LOCKED_OUT

    def minutes_left(self) -> int:
        return max(0, round((self.locked_until - self._clock()) / 60))

    async def wait(self) -> None:
        if self._clock() < self.locked_until:
            raise ApiError(
                f"Majakka makes no calls to Namecheap for {self.minutes_left()} more minutes, "
                "after too many failed sign-ins.",
                TOO_MANY_LOGINS,
            )
        async with self._lock:
            while True:
                now = self._clock()
                self._calls = [t for t in self._calls if now - t < WINDOW]
                if len(self._calls) < CALLS:
                    self._calls.append(now)
                    return
                await asyncio.sleep(WINDOW - (now - self._calls[0]) + 0.1)


class Client:
    """The calls that the plugin makes. ``open_api`` is ctx.transports.open_web_api."""

    def __init__(
        self, credentials: Credentials, open_api: Callable[..., Any], limiter: Limiter
    ) -> None:
        self.credentials = credentials
        self._open = open_api
        self._limiter = limiter

    def _clean(self, text: str) -> str:
        key = self.credentials.key
        return text.replace(key, "********") if key else text

    async def call(self, command: str, params: Mapping[str, str] | None = None) -> ET.Element:
        """The CommandResponse. Raises ApiError, or ConnectionError without an answer."""
        await self._limiter.wait()
        c = self.credentials
        data = {
            "ApiUser": c.username,
            "ApiKey": c.key,
            "UserName": c.username,
            "ClientIp": c.client_ip,
            "Command": command,
            **(params or {}),
        }
        try:
            async with self._open(c.host) as http:
                answer = await http.request("POST", PATH, data=data, timeout=TIMEOUT)
        except ConnectionError as exc:
            raise ConnectionError(self._clean(str(exc))) from None
        if not answer.ok:
            raise ApiError(f"Namecheap answered HTTP {answer.status} {answer.reason[:80]}.")
        root = parse(answer.text)
        if error := _errors(root):
            error = ApiError(self._clean(str(error)), error.number)
            if error.number == TOO_MANY_LOGINS:
                self._limiter.lock_out()
            raise error
        found = root.find("CommandResponse")
        if found is None:
            raise ApiError("Namecheap's answer has no CommandResponse.")
        return found

    async def domains(self) -> list[Domain]:
        found: list[Domain] = []
        for page in range(1, MAX_PAGES + 1):
            response = await self.call(
                "namecheap.domains.getList",
                {"Page": str(page), "PageSize": str(PAGE_SIZE), "SortBy": "NAME"},
            )
            result = response.find("DomainGetListResult")
            if result is None:
                raise ApiError("Namecheap's answer has no list of domains.")
            batch = [
                Domain(
                    name=d.get("Name", "").lower(),
                    expires=_date(d.get("Expires")),
                    expired=_true(d.get("IsExpired")),
                    locked=_true(d.get("IsLocked")),
                    auto_renew=_true(d.get("AutoRenew")),
                    our_dns=_true(d.get("IsOurDNS")),
                )
                for d in result.findall("Domain")
                if d.get("Name")
            ]
            found += batch
            total = (response.findtext("Paging/TotalItems") or "").strip()
            done = len(found) >= int(total) if total.isdecimal() else len(batch) < PAGE_SIZE
            if done or not batch:
                break
        return found

    async def hosts(self, domain: str) -> HostList:
        sld, tld = split_domain(domain)
        response = await self.call("namecheap.domains.dns.getHosts", {"SLD": sld, "TLD": tld})
        result = response.find("DomainDNSGetHostsResult")
        if result is None:
            raise ApiError("Namecheap's answer has no records.")
        return hosts_of(result)

    async def set_hosts(self, domain: str, hosts: list[Host], email_type: str | None) -> None:
        """Replaces ALL records of the domain with these: Namecheap deletes the others."""
        sld, tld = split_domain(domain)
        params = {"SLD": sld, "TLD": tld}
        for n, h in enumerate(hosts, start=1):
            params |= {
                f"HostName{n}": h.name,
                f"RecordType{n}": h.type,
                f"Address{n}": h.address,
                f"MXPref{n}": str(h.mxpref),
                f"TTL{n}": str(h.ttl),
            }
        if email_type:
            params["EmailType"] = email_type
        response = await self.call("namecheap.domains.dns.setHosts", params)
        result = response.find("DomainDNSSetHostsResult")
        if result is None or not _true(result.get("IsSuccess")):
            raise ApiError("Namecheap did not say that the records were saved.")

    async def info(self, domain: str) -> DomainInfo:
        response = await self.call("namecheap.domains.getInfo", {"DomainName": domain})
        result = response.find("DomainGetInfoResult")
        if result is None:
            raise ApiError("Namecheap's answer has no information about the domain.")
        rights = result.find("Modificationrights")
        if rights is None:  # the same, in other capitals
            rights = next((e for e in result if e.tag.lower() == "modificationrights"), None)
        return DomainInfo(
            status=result.get("Status", ""),
            can_modify=rights is None or _true(rights.get("All")),
        )
