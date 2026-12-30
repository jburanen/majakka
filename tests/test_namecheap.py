"""The Namecheap plugin, against a fake Namecheap that answers as the API documentation shows.

The most important thing tested here: setHosts replaces ALL records of a domain, so every change
must send every other record too, unchanged, and must write nothing when that is not certain.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from xml.sax.saxutils import quoteattr

import pytest
from fastapi.testclient import TestClient
from httpx import Response

import majakka.plugins.namecheap as namecheap_plugin
from conftest import csrf_from, drawer_get
from majakka.config import Settings
from majakka.core.models import HealthStatus
from majakka.core.plugins import Button, Chart, Table, Text
from majakka.core.runtime import Runtime
from majakka.core.secrets import (
    PLUGIN_VAULT,
    PluginSecrets,
    SecretNotFoundError,
    SecretStore,
    check_reference,
)
from majakka.core.transport import TransportFactory
from majakka.core.transport.https import ApiResponse
from majakka.plugins.namecheap import NamecheapPlugin, api, compare, pages, records
from majakka.plugins.namecheap.api import (
    ApiError,
    Client,
    Credentials,
    Domain,
    Host,
    Limiter,
)
from majakka.plugins.namecheap.records import Edit, Unsafe, change, fingerprint, key, new_record

KEY = "CHANGEME-namecheap-test-key"
IP = "203.0.113.7"
NS = {
    "https": ' xmlns="https://api.namecheap.com/xml.response"',
    "http": ' xmlns="http://api.namecheap.com/xml.response"',
    "none": "",
}


def _answer(body: str, ns: str = "http", status: str = "OK", errors: str = "") -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8"?>\n<ApiResponse{NS[ns]} Status="{status}">'
        f"<Errors>{errors}</Errors><RequestedCommand>x</RequestedCommand>"
        f'<CommandResponse Type="x">{body}</CommandResponse><Server>S</Server></ApiResponse>'
    )


def _host_xml(n: int, h: Host) -> str:
    return (
        f'<host HostId="{n}" Name={quoteattr(h.name)} Type="{h.type}" '
        f'Address={quoteattr(h.address)} MXPref="{h.mxpref}" TTL="{h.ttl}" IsActive="true" />'
    )


class Namecheap:
    """The API of Namecheap, with one account."""

    def __init__(self) -> None:
        self.domains: dict[str, list[Host]] = {
            "example.com": [
                Host(name="@", type="A", address="192.0.2.10", ttl=1800),
                Host(name="www", type="CNAME", address="example.com.", ttl=1800),
                Host(name="@", type="TXT", address="v=spf1 include:_spf.example.net ~all"),
                Host(name="@", type="CAA", address='0 issue "letsencrypt.org"'),
                Host(name="old", type="URL301", address="https://www.example.com/new"),
            ],
            "example.co.uk": [Host(name="@", type="A", address="192.0.2.20")],
        }
        self.our_dns = {"example.com": True, "example.co.uk": False}
        self.lapsing: set[str] = set()  # domains without auto-renew
        self.email_type: dict[str, str | None] = {"example.com": None, "example.co.uk": None}
        self.calls: list[dict[str, str]] = []
        self.error: tuple[int, str] | None = None  # answer every call with this
        self.lose_on_write = ""  # a name: setHosts "forgets" that record
        self.change_after_reads: int | None = None  # someone else changes a record after n reads
        self.reads = 0

    def commands(self, name: str) -> list[dict[str, str]]:
        return [c for c in self.calls if c["Command"] == name]

    def answer(self, data: dict[str, str]) -> str:
        self.calls.append(dict(data))
        if self.error:
            number, text = self.error
            return _answer("", status="ERROR", errors=f'<Error Number="{number}">{text}</Error>')
        if data["ApiKey"] != KEY:
            error = '<Error Number="1050900">Unknown error when validating APIuser</Error>'
            return _answer("", status="ERROR", errors=error)
        command = data["Command"]
        if command == "namecheap.domains.getList":
            items = "".join(
                f'<Domain ID="{n}" Name="{d}" User="u" Created="02/15/2016" Expires="02/15/2030" '
                f'IsExpired="false" IsLocked="false" '
                f'AutoRenew="{str(d not in self.lapsing).lower()}" WhoisGuard="ENABLED" '
                f'IsPremium="false" IsOurDNS="{str(self.our_dns[d]).lower()}"/>'
                for n, d in enumerate(self.domains)
            )
            paging = f"<Paging><TotalItems>{len(self.domains)}</TotalItems></Paging>"
            return _answer(f"<DomainGetListResult>{items}</DomainGetListResult>{paging}")
        domain = f"{data.get('SLD')}.{data.get('TLD')}"
        if command == "namecheap.domains.getInfo":
            body = (
                f'<DomainGetInfoResult Status="Ok" DomainName="{data["DomainName"]}">'
                '<Modificationrights All="true" /></DomainGetInfoResult>'
            )
            return _answer(body, ns="none")
        if domain not in self.domains:
            return _answer(
                "", status="ERROR", errors='<Error Number="2019166">Domain not found</Error>'
            )
        if command == "namecheap.domains.dns.getHosts":
            self.reads += 1
            if self.change_after_reads is not None and self.reads > self.change_after_reads:
                self.domains[domain][0] = Host(name="@", type="A", address="192.0.2.99")
            hosts = "".join(_host_xml(n, h) for n, h in enumerate(self.domains[domain], start=1))
            email = self.email_type[domain]
            more = f' EmailType="{email}"' if email else ""
            our = str(self.our_dns[domain]).lower()
            body = (
                f'<DomainDNSGetHostsResult Domain="{domain}" IsUsingOurDNS="{our}"{more}>'
                f"{hosts}</DomainDNSGetHostsResult>"
            )
            return _answer(body, ns="http")
        if command == "namecheap.domains.dns.setHosts":
            written, n = [], 1
            while f"HostName{n}" in data:
                written.append(
                    Host(
                        name=data[f"HostName{n}"],
                        type=data[f"RecordType{n}"],
                        address=data[f"Address{n}"],
                        mxpref=int(data[f"MXPref{n}"]),
                        ttl=int(data[f"TTL{n}"]),
                    )
                )
                n += 1
            self.domains[domain] = [h for h in written if h.name != self.lose_on_write]
            if "EmailType" in data:
                self.email_type[domain] = data["EmailType"]
            body = f'<DomainDNSSetHostsResult Domain="{domain}" IsSuccess="true" />'
            return _answer(body, ns="https")
        raise AssertionError(f"unexpected command {command}")


class FakeHttp:
    def __init__(self, nc: Namecheap, name: str) -> None:
        self.nc, self.name = nc, name

    async def __aenter__(self) -> FakeHttp:
        return self

    async def __aexit__(self, *exc: object) -> None:
        pass

    async def request(
        self, method: str, path: str, *, data: dict[str, str], timeout: float
    ) -> ApiResponse:
        assert (method, path) == ("POST", "/xml.response")
        assert self.name in api.HOSTS.values()
        return ApiResponse(200, "OK", self.nc.answer(data))


def _client(nc: Namecheap, key_: str = KEY) -> Client:
    return Client(
        Credentials("tester", key_, IP, "sandbox"), lambda name: FakeHttp(nc, name), Limiter()
    )


@pytest.fixture
def nc() -> Namecheap:
    return Namecheap()


# ------------------------------------------------------------------ the XML
@pytest.mark.parametrize("ns", ["https", "http", "none"])
def test_namespaces_do_not_matter(ns: str) -> None:
    root = api.parse(_answer('<DomainDNSSetHostsResult IsSuccess="true" />', ns=ns))
    assert root.find("CommandResponse/DomainDNSSetHostsResult") is not None


def test_a_document_type_is_refused() -> None:
    bomb = '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol">]><ApiResponse/>'
    with pytest.raises(ApiError, match="document type"):
        api.parse(bomb)


def test_unknown_parts_of_the_records_make_them_unusable() -> None:
    root = api.parse(
        _answer(
            '<DomainDNSGetHostsResult IsUsingOurDNS="true">'
            '<Host Name="@" Type="A" Address="192.0.2.1"/><Surprise/></DomainDNSGetHostsResult>'
        )
    )
    with pytest.raises(ApiError, match="unknown part"):
        api.hosts_of(root.find("CommandResponse/DomainDNSGetHostsResult"))  # type: ignore[arg-type]


async def test_reads_records_and_domains(nc: Namecheap) -> None:
    client = _client(nc)
    found = await client.hosts("example.com")
    assert found.our_dns and len(found.hosts) == 5
    assert found.hosts[3].address == '0 issue "letsencrypt.org"'
    domains = await client.domains()
    assert [(d.name, d.our_dns) for d in domains] == [
        ("example.com", True),
        ("example.co.uk", False),
    ]
    sld = nc.commands("namecheap.domains.dns.getHosts")[0]
    assert (sld["SLD"], sld["TLD"], sld["ApiUser"], sld["UserName"], sld["ClientIp"]) == (
        "example",
        "com",
        "tester",
        "tester",
        IP,
    )


async def test_the_key_never_shows_in_errors(nc: Namecheap) -> None:
    nc.error = (1011150, f"Invalid request IP: 198.51.100.4 (key {KEY})")
    with pytest.raises(ApiError) as caught:
        await _client(nc).domains()
    assert KEY not in str(caught.value) and caught.value.is_auth
    assert caught.value.address() == "198.51.100.4"
    assert "whitelisted" in caught.value.advice()


async def test_too_many_logins_stops_all_calls(nc: Namecheap) -> None:
    nc.error = (1017411, "Too many login attempts")
    client = _client(nc)
    with pytest.raises(ApiError):
        await client.domains()
    nc.error = None
    with pytest.raises(ApiError, match="no calls"):
        await client.domains()
    assert len(nc.calls) == 1


# ------------------------------------------------------------------ what users enter
def test_values_are_checked_and_written_as_namecheap_wants() -> None:
    caa = new_record(
        "example.com", name="", type_="CAA", value="letsencrypt.org", caa_tag="issuewild"
    )
    assert (caa.name, caa.address, caa.ttl) == ("@", '0 issuewild "letsencrypt.org"', 1800)
    www = new_record("example.com", name="WWW.example.com", type_="CNAME", value="Host.Example.NET")
    assert (www.name, www.address) == ("www", "host.example.net")
    mx = new_record(
        "example.com", name="@", type_="MX", value="mail.example.com", mxpref=5, ttl=300
    )
    assert (mx.mxpref, mx.ttl) == (5, 300)
    for type_, value in [
        ("A", "2001:db8::1"),
        ("AAAA", "192.0.2.1"),
        ("URL301", "example.com"),
        ("CAA", 'a"b'),
    ]:
        with pytest.raises(ValueError):
            new_record("example.com", name="x", type_=type_, value=value, caa_tag="issue")
    with pytest.raises(ValueError, match="TTL"):
        new_record("example.com", name="x", type_="A", value="192.0.2.1", ttl=30)
    with pytest.raises(ValueError, match="Name"):
        new_record("example.com", name="bad name", type_="A", value="192.0.2.1")


# ------------------------------------------------------------------ changing safely
def _sent(nc: Namecheap) -> list[tuple[str, str, str, str, str]]:
    """The records in the last setHosts, as Namecheap got them."""
    data, out, n = nc.commands("namecheap.domains.dns.setHosts")[-1], [], 1
    while f"HostName{n}" in data:
        out.append(
            tuple(data[f"{p}{n}"] for p in ("HostName", "RecordType", "Address", "MXPref", "TTL"))
        )
        n += 1
    return out  # type: ignore[return-value]


async def test_adding_sends_every_other_record_unchanged(nc: Namecheap) -> None:
    before = list(nc.domains["example.com"])
    new = new_record("example.com", name="api", type_="A", value="192.0.2.30")
    done = await change(_client(nc), "example.com", Edit("add", new=new), chosen_mail="NONE")
    sent = _sent(nc)
    assert len(sent) == len(before) + 1
    for h in before:  # all of them, exactly as they were read
        assert (h.name, h.type, h.address, str(h.mxpref), str(h.ttl)) in sent
    assert sent[-1][:3] == ("api", "A", "192.0.2.30")
    assert "EmailType" not in nc.commands("namecheap.domains.dns.setHosts")[-1]
    assert "Before:" in done.output() and "api\t1800\tA\t192.0.2.30" in done.output()


async def test_editing_and_removing_touch_only_those(nc: Namecheap) -> None:
    client = _client(nc)
    hosts = (await client.hosts("example.com")).hosts
    www = next(h for h in hosts if h.name == "www")
    new = new_record("example.com", name="www", type_="CNAME", value="other.example.net")
    await change(client, "example.com", Edit("edit", old=(key(www),), new=new), chosen_mail="NONE")
    names = [h.address for h in nc.domains["example.com"]]
    assert "other.example.net" in names and "example.com." not in names and len(names) == 5
    hosts = (await client.hosts("example.com")).hosts
    gone = [key(h) for h in hosts if h.type in ("TXT", "URL301")]
    await change(client, "example.com", Edit("remove", old=tuple(gone)), chosen_mail="NONE")
    assert sorted(h.type for h in nc.domains["example.com"]) == ["A", "CAA", "CNAME"]


async def test_nothing_is_written_if_the_records_changed_meanwhile(nc: Namecheap) -> None:
    client = _client(nc)
    seen = fingerprint(await client.hosts("example.com"))
    nc.domains["example.com"].append(Host(name="new", type="A", address="192.0.2.40"))
    new = new_record("example.com", name="api", type_="A", value="192.0.2.30")
    with pytest.raises(ValueError, match="changed since"):
        await change(client, "example.com", Edit("add", new=new), expected=seen, chosen_mail="NONE")
    assert not nc.commands("namecheap.domains.dns.setHosts")


async def test_nothing_is_written_for_other_dns_or_unknown_types(nc: Namecheap) -> None:
    client = _client(nc)
    new = new_record("example.co.uk", name="api", type_="A", value="192.0.2.30")
    with pytest.raises(ValueError, match="does not use Namecheap"):
        await change(client, "example.co.uk", Edit("add", new=new), chosen_mail="NONE")
    nc.domains["example.com"].append(Host(name="x", type="SRV", address="0 5 5060 sip.example.com"))
    new = new_record("example.com", name="api", type_="A", value="192.0.2.30")
    with pytest.raises(Unsafe, match="SRV"):
        await change(client, "example.com", Edit("add", new=new), chosen_mail="NONE")
    assert not nc.commands("namecheap.domains.dns.setHosts")


async def test_a_result_that_is_not_what_was_written_fails(nc: Namecheap) -> None:
    nc.lose_on_write = "old"
    new = new_record("example.com", name="api", type_="A", value="192.0.2.30")
    with pytest.raises(Unsafe, match="Missing: old") as caught:
        await change(_client(nc), "example.com", Edit("add", new=new), chosen_mail="NONE")
    assert "Before:" in str(caught.value)  # the job's output, to put it back by hand


async def test_the_mail_setting_is_kept_or_asked_for(nc: Namecheap) -> None:
    client = _client(nc)
    new = new_record("example.com", name="api", type_="A", value="192.0.2.30")
    with pytest.raises(ValueError, match="Mail"):
        await change(client, "example.com", Edit("add", new=new))
    assert not nc.commands("namecheap.domains.dns.setHosts")
    await change(client, "example.com", Edit("add", new=new), chosen_mail="FWD")
    assert nc.commands("namecheap.domains.dns.setHosts")[-1]["EmailType"] == "FWD"
    mx = new_record("example.com", name="@", type_="MX", value="mail.example.com", mxpref=10)
    with pytest.raises(ValueError, match="first MX"):
        await change(client, "example.com", Edit("add", new=mx), chosen_mail="FWD")
    await change(client, "example.com", Edit("add", new=mx), chosen_mail="FWD", switch_mail=True)
    assert nc.commands("namecheap.domains.dns.setHosts")[-1]["EmailType"] == "MX"
    # Namecheap says it: that counts, whatever was chosen.
    nc.email_type["example.com"] = "MX"
    txt = new_record("example.com", name="_acme-challenge", type_="TXT", value="token")
    await change(client, "example.com", Edit("add", new=txt), chosen_mail="FWD")
    assert nc.commands("namecheap.domains.dns.setHosts")[-1]["EmailType"] == "MX"


def test_duplicates_and_missing_records_are_refused() -> None:
    a = Host(name="@", type="A", address="192.0.2.1")
    with pytest.raises(ValueError, match="already"):
        records.apply([a], Edit("add", new=Host(name="@", type="A", address="192.0.2.1", ttl=60)))
    with pytest.raises(ValueError, match="no longer there"):
        records.apply(
            [a], Edit("remove", old=(key(Host(name="@", type="A", address="192.0.2.2")),))
        )


# ------------------------------------------------------------------ core: transport and vault
def test_open_web_api_only_takes_public_names(tmp_path: Path) -> None:
    factory = TransportFactory(SecretStore(tmp_path))
    assert factory.open_web_api("api.namecheap.com") is not None
    for bad in (
        "192.0.2.1",
        "[2001:db8::1]",
        "localhost",
        "nas.lan",
        "router.home.arpa",
        "x.local",
        "a..b",
    ):
        with pytest.raises(ValueError):
            factory.open_web_api(bad)


def test_plugin_secrets_are_their_own(tmp_path: Path) -> None:
    master = b"m" * 40
    vault = tmp_path / PLUGIN_VAULT
    mine, other = PluginSecrets(vault, master, "namecheap"), PluginSecrets(vault, master, "other")
    mine.put("api_key", KEY)
    assert mine.get("api_key").reveal() == KEY  # type: ignore[union-attr]
    assert other.get("api_key") is None
    # Copied into the folder of another plugin, it cannot be read there.
    (vault / "other").mkdir()
    (vault / "other" / "api_key.enc").write_bytes(
        (vault / "namecheap" / "api_key.enc").read_bytes()
    )
    with pytest.raises(ValueError, match="cannot be decrypted"):
        other.get("api_key")
    # The store that plugins and hosts use never reaches them, by any name.
    store = SecretStore(tmp_path)
    for name in ("plugin.namecheap.api_key", "plugin-vault", "PLUGIN.x"):
        with pytest.raises(SecretNotFoundError):
            store.get(name)
        with pytest.raises(ValueError):
            check_reference(name)


# ------------------------------------------------------------------ the plugin in Majakka
def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined,no-any-return]


def _call(client: TestClient, function: Any, *args: Any) -> Any:
    return client.portal.call(function, *args)  # type: ignore[union-attr]


def _plugin(client: TestClient) -> NamecheapPlugin:
    plugin = _rt(client).plugins.get("namecheap")
    assert isinstance(plugin, NamecheapPlugin)
    return plugin


@pytest.fixture
def namecheap(
    setup_client: TestClient, nc: Namecheap, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Namecheap]:
    monkeypatch.setattr(
        _rt(setup_client).transports, "open_web_api", lambda name, **_: FakeHttp(nc, name)
    )
    yield nc


def _press(client: TestClient, panel: str, action: str, **params: str) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    at = "drawers" if action in ("connect", "add", "edit", "mail") else "dashboard/panels"
    r: Response = client.post(f"/{at}/namecheap/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    return r.json()


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/namecheap/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _drawer(client: TestClient, drawer: str, status: int = 200, **view: str) -> str:
    r = drawer_get(client, f"/drawers/namecheap/{drawer}?{urlencode(view)}")
    assert r.status_code == status, r.text
    return r.text


def _settle(client: TestClient) -> None:
    async def settle() -> None:
        for task in [*_rt(client).jobs._tasks, *_plugin(client)._reading.values()]:
            await task

    _call(client, settle)


def _job(client: TestClient, body: dict[str, Any]) -> dict[str, Any]:
    assert body["ok"], body
    _settle(client)
    (step,) = client.get(f"/api/jobs/{body['toast']['job']}").json()["results"]["steps"]
    return step["outcome"]  # type: ignore[no-any-return]


def _connect(client: TestClient, key_: str = KEY) -> Any:
    return _press(
        client,
        "connect",
        "connect",
        username="tester",
        api_key=key_,
        environment="sandbox",
        client_ip=IP,
    )


def test_setup_saves_the_key_where_only_the_plugin_reads_it(
    client: TestClient, namecheap: Namecheap, settings: Settings
) -> None:
    assert "Set up the Namecheap API" in _panel(client, "domains")
    assert _connect(client)["ok"]
    rt = _rt(client)
    assert rt.plugin_options.secret("namecheap", "api_key").reveal() == KEY  # type: ignore[union-attr]
    # Not in the database, the API, the audit log or the activity log.
    db = (settings.data_dir / "test.db").read_bytes()
    assert KEY.encode() not in db
    assert KEY not in client.get("/api/plugins").text
    assert (settings.data_dir / PLUGIN_VAULT / "namecheap" / "api_key.enc").is_file()
    # Another plugin cannot ask for it.
    with pytest.raises(ValueError):
        rt.plugin_options.secret("msft_dns", "api_key")
    # The settings page says it is set, and never shows it.
    page = client.get("/plugins/namecheap/settings").text
    assert KEY not in page and "Set. Leave empty to keep it" in page
    # Saving the page without it keeps it; Clear removes it.
    token = csrf_from(client, "/plugins/namecheap/settings")
    form = {
        "csrf": token,
        "options": "yes",
        "option-username": "tester",
        "option-environment": "sandbox",
        "option-client_ip": IP,
        "option-api_key": "",
    }
    assert (
        client.post("/plugins/namecheap/settings", data=form, follow_redirects=False).status_code
        == 303
    )
    assert rt.plugin_options.secret("namecheap", "api_key") is not None
    form["clear-api_key"] = "on"
    client.post("/plugins/namecheap/settings", data=form, follow_redirects=False)
    assert rt.plugin_options.secret("namecheap", "api_key") is None


def test_test_shows_the_address_to_whitelist(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    namecheap.error = (1011150, "Invalid request IP: 198.51.100.4")
    body = _press(client, "connect", "test")
    assert not body["ok"] and "198.51.100.4" in body["toast"]["message"]
    assert "Use 198.51.100.4" in _panel(client, "connect")
    assert _press(client, "connect", "use_ip", ip="198.51.100.4")["ok"]
    assert _rt(client).plugin_options.values("namecheap")["client_ip"] == "198.51.100.4"
    namecheap.error = None
    body = _press(client, "connect", "test")
    assert body["ok"] and "2 domains, 1 of them" in body["toast"]["message"]


def test_wrong_key_pauses_reading_by_itself(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client, "wrong" * 4)
    assert not _press(client, "connect", "test")["ok"]
    calls = len(namecheap.calls)
    _panel(client, "domains")
    _settle(client)
    assert len(namecheap.calls) == calls  # no new sign-in attempts by itself
    assert "refused the credentials" in _panel(client, "account")


def test_records_page_and_a_change_as_a_job(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    _panel(client, "records", domain="example.com")
    _settle(client)
    page = _panel(client, "records", domain="example.com")
    assert "letsencrypt.org" in page and "Redirect (301)" in page
    _press(client, "mail", "mail", domain="example.com", email_type="NONE")
    plugin = _plugin(client)
    fp = fingerprint(plugin._records["example.com"][0])
    body = _press(
        client,
        "add_record",
        "add",
        domain="example.com",
        expected=fp,
        type="TXT",
        hostname="_acme-challenge",
        value="abc123",
        ttl="60",
    )
    result = _job(client, body)
    assert result["ok"], result
    assert len(namecheap.domains["example.com"]) == 6
    assert "Before:" in result["output"]
    # The page is from before that change: its fingerprint no longer fits.
    body = _press(
        client,
        "add_record",
        "add",
        domain="example.com",
        expected=fp,
        type="A",
        hostname="x",
        value="192.0.2.50",
    )
    result = _job(client, body)
    assert not result["ok"] and "changed since" in result["message"]
    assert len(namecheap.domains["example.com"]) == 6
    # Other DNS: read-only.
    _panel(client, "records", domain="example.co.uk")
    _settle(client)
    assert "only shown here" in _drawer(client, "add_record", 404, domain="example.co.uk")


def test_panels_opened_before_the_read_load_again_until_it_is_done(
    client: TestClient, namecheap: Namecheap
) -> None:
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    _settle(client)  # the domains, not yet their records
    plugin = _plugin(client)
    plugin._records.pop("example.com", None)
    plugin._tried.pop("example.com", None)
    page = _panel(client, "records", domain="example.com")  # starts reading them
    assert "records of example.com" in page and "data-reload" in page
    _settle(client)
    page = _panel(client, "records", domain="example.com")
    assert "letsencrypt.org" in page and "data-reload" not in page


def test_a_record_is_changed_in_its_drawer(client: TestClient, namecheap: Namecheap) -> None:
    """It reads the records first, if they are not there yet."""
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    _settle(client)
    plugin = _plugin(client)
    for drawer in ("add_record", "mail"):
        plugin._records.pop("example.com", None)
        plugin._tried.pop("example.com", None)
        assert "example.com" in _drawer(client, drawer, domain="example.com")
    assert "example.com" in plugin._records
    [first, *_] = plugin._records["example.com"][0].hosts
    page = _drawer(client, "record", domain="example.com", record=key(first))
    assert 'value="' in page and first.name in page
    assert "no longer there" in _drawer(client, "record", 404, domain="example.com", record="x")


def test_a_workflow_step_removes_one_record(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    plugin = _plugin(client)
    _call(client, plugin.ctx.store.set, "mail:example.com", "NONE")
    result = _call(
        client,
        plugin.run_action,
        "remove",
        None,
        {
            "domain": "example.com",
            "type": "TXT",
            "hostname": "@",
            "value": "v=spf1 include:_spf.example.net ~all",
        },
    )
    assert result.ok, result
    assert [h.type for h in namecheap.domains["example.com"]] == ["A", "CNAME", "CAA", "URL301"]
    result = _call(
        client,
        plugin.run_action,
        "remove",
        None,
        {"domain": "example.com", "type": "TXT", "hostname": "@", "value": "nope"},
    )
    assert not result.ok and "Nothing was changed" in result.message


def test_the_example_is_a_list() -> None:
    found = compare.listed("example.com", namecheap_plugin._EXAMPLE)
    assert {r[1] for r in found} == {"A", "CNAME", "TXT", "MX", "CAA"}
    assert ("@", "CAA", '0 issue "letsencrypt.org"') in found


def test_looking_at_records(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    plugin = _plugin(client)

    def run(action: str, domain: str = "example.com", **inputs: Any) -> Any:
        return _call(client, plugin.run_action, action, None, {"domain": domain, **inputs})

    namecheap.domains["example.com"].append(
        Host(name="@", type="MX", address="Mail.example.com.", mxpref=5)
    )
    r = run("read_records")
    assert r.ok and r.output.splitlines() == [
        "@ A 192.0.2.10",
        '@ CAA 0 issue "letsencrypt.org"',
        "@ MX 5 mail.example.com",
        "@ TXT v=spf1 include:_spf.example.net ~all",
        "old URL301 https://www.example.com/new",
        "www CNAME example.com",
    ]
    for type_, value in (
        ("A", ""),
        ("A", "192.0.2.10"),
        ("MX", "5 mail.example.com"),
        ("CAA", "0 issue letsencrypt.org"),
    ):
        assert run("check_record", type=type_, hostname="@", value=value).output == "present"
    r = run("check_record", type="MX", hostname="@", value="10 mail.example.com", must=False)
    assert r.ok and r.output == "missing" and "It has 5 mail.example.com." in r.message
    assert not run("check_record", type="A", hostname="nope").ok
    # What is read can be the list.
    everything = run("read_records").output
    assert run("compare_records", records=everything, exact=True).output == "same"
    r = run("compare_records", records="www A 192.0.2.1", exact=False)
    assert not r.ok and r.output == "Missing: www A 192.0.2.1"
    # Its records are at another provider, which is not the same as missing.
    r = run("check_record", "example.co.uk", type="A", hostname="nope", must=False)
    assert not r.ok and "does not use Namecheap" in r.message and r.answer is None
    assert run("check_record", type="A", hostname="nope").answer is False
    assert run("check_record", type="A", hostname="@").answer is True
    assert not namecheap.commands("namecheap.domains.dns.setHosts")


def test_secret_fields_only_in_forms_and_settings() -> None:
    from majakka.core.plugins import Button, FieldType, Filters, Form, InputField, PluginManifest

    secret = InputField(name="api_key", label="Key", type=FieldType.SECRET)
    Form(fields=[secret], button=Button(action="x", label="Save"))
    with pytest.raises(ValueError, match="secrets"):
        Filters(fields=[secret])
    long = InputField(name="cert", label="Cert", type=FieldType.SECRET_TEXT)
    with pytest.raises(ValueError, match="secrets"):
        Form(fields=[long], button=Button(action="x", label="Save"))
    base: dict[str, Any] = {"id": "demo", "short_name": "demo", "long_name": "Demo", "version": "1"}
    base["capabilities"] = ["dns"]
    base["icon"] = '<path d="M4 4h16"/>'
    PluginManifest(**base, author="Someone", homepage="https://example.com", settings=[secret])
    key_ = InputField(name="ssh", label="Key", type=FieldType.SSH_KEY)
    with pytest.raises(ValueError, match="SSH keys"):
        PluginManifest(**base, author="Someone", homepage="https://example.com", settings=[key_])


def test_the_settings_api_never_takes_a_secret(client: TestClient, namecheap: Namecheap) -> None:
    r = client.put("/api/plugins/namecheap/settings", json={"settings": {"api_key": KEY}})
    assert r.status_code >= 400
    assert _rt(client).plugin_options.secret("namecheap", "api_key") is None


# ------------------------------------------------------------------ expiring domains
def test_expiring_is_a_ring_of_all_domains() -> None:
    today = date(2026, 12, 22)

    def domain(name: str, days: int, renew: bool = False, expired: bool = False) -> Domain:
        return Domain(
            name=name, expires=today + timedelta(days=days), auto_renew=renew, expired=expired
        )

    found = [
        domain("soon.example", 30),
        domain("today.example", 0),
        domain("later.example", 90),
        domain("renews.example", 5, renew=True),
        domain("far.example", 91),
        domain("gone.example", -1, expired=True),
    ]
    ring = pages.expiring(found, today, busy=False).blocks[0]
    assert isinstance(ring, Chart) and ring.kind == "ring"
    assert ring.labels == ["Within 30 days", "31-90 days", "91+ days", "Auto-renew"]
    assert ring.colors == ["red", "orange", "yellow", "green"]
    # soon, today and gone; later; far; renews: every domain, in one part each
    assert list(ring.series[0].values) == [3, 1, 1, 1]
    empty = pages.expiring([], today, busy=False).blocks[0]
    assert isinstance(empty, Text)


def test_expiring_panel_on_the_page(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    page = _panel(client, "expiring")
    assert "Within 30 days" in page and "31-90 days" in page


def test_refresh_is_next_to_the_search_with_its_time(
    client: TestClient, namecheap: Namecheap
) -> None:
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    _settle(client)
    page = _panel(client, "domains")
    tools = page.split('<div class="table-tools">', 1)[1].split("</div>", 1)[0]
    assert 'data-action="read"' in tools
    # The button and when, for the script to show beside the title: not in the tools.
    assert "Refreshed" not in tools and "<span hidden data-title-tool><button" in tools
    holder = tools.split("<span hidden data-title-tool>", 1)[1].split("</span>", 1)[0]
    assert 'data-action="read"' in holder and "<time datetime=" in holder


def test_account_panel_has_a_setup_button(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    page = _panel(client, "account")
    assert "Majakka's address" not in page and IP not in page
    assert 'class="status ok" role="img" title="Set"' in page
    setup = page.split('data-action="setup"', 1)[0].rsplit("<button", 1)[1]
    assert "secondary" not in setup
    assert _press(client, "account", "setup")["href"] == "/plugins/namecheap/pages/setup"


def test_domains_count_records_by_type(client: TestClient, namecheap: Namecheap) -> None:
    hosts = [
        Host(name="@", type="A", address="192.0.2.1"),
        Host(name="www", type="CNAME", address="example.com."),
        Host(name="@", type="AAAA", address="2001:db8::1"),
        Host(name="old", type="URL301", address="https://example.com/"),
    ]
    assert pages.count_types(hosts) == {
        "A": 1,
        "CNAME": 1,
        "TXT": 0,
        "MX": 0,
        "CAA": 0,
        "Other": 2,
    }
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    _panel(client, "records", domain="example.com")
    _settle(client)
    page = _panel(client, "domains")
    assert page.count('data-group="Records"') == 6


def test_auto_renew_is_a_check_or_a_cross() -> None:
    found = [
        Domain(name="renews.example", auto_renew=True),
        Domain(name="lapses.example", auto_renew=False),
    ]
    table = pages.domains(found, {}, None, "", busy=False, today=date(2026, 12, 22)).blocks[-1]
    assert isinstance(table, Table)
    column = table.columns.index("Auto-renew")
    cells = [row[column] for row in table.rows]
    assert [(c.icon, c.status) for c in cells] == [  # type: ignore[union-attr]
        (True, HealthStatus.OK),
        (True, HealthStatus.CRITICAL),
    ]


def test_each_domain_can_be_read_again() -> None:
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    found = [Domain(name="a.example"), Domain(name="b.example")]
    read = {"a.example": now - timedelta(hours=3)}
    table = pages.domains(
        found, {}, None, "", busy=False, today=now.date(), records_read=read, now=now
    ).blocks[-1]
    assert isinstance(table, Table) and table.columns[-1] == ""
    (a, *_, button_a), (b, *_, button_b) = table.rows
    assert (a.hint, b.hint) == ("Refreshed 3h ago", "")  # type: ignore[union-attr]
    assert isinstance(button_a, Button) and isinstance(button_b, Button)
    assert (button_a.action, button_a.params) == ("read", {"domain": "a.example"})
    assert button_a.last == read["a.example"] and button_b.last is None
    assert [pages.ago(now - timedelta(minutes=m), now) for m in (0, 5, 90, 3000)] == [
        "just now",
        "5m ago",
        "1h ago",
        "2d ago",
    ]


def test_a_domain_can_be_a_favorite(client: TestClient, namecheap: Namecheap) -> None:
    _connect(client)
    assert _press(client, "connect", "test")["ok"]

    def stars() -> list[str]:
        page = _panel(client, "domains")
        return re.findall(r'class="star" data-favorite="([^"]+)" aria-pressed="(\w+)"', page)

    first, last = (name for name, _ in stars())
    table = re.findall(r'data-table-id="([^"]+)"', _panel(client, "domains"))[0]
    data = {"csrf": csrf_from(client, "/hosts"), "table": table, "key": last, "on": "1"}
    assert client.post("/tables/favorite", data=data).status_code == 204
    assert stars() == [(last, "true"), (first, "false")]


def test_a_part_of_the_ring_filters_the_domains() -> None:
    today = date(2026, 12, 22)
    found = [
        Domain(name="soon.example", expires=today + timedelta(days=10)),
        Domain(name="far.example", expires=today + timedelta(days=200)),
        Domain(name="renews.example", expires=today + timedelta(days=10), auto_renew=True),
    ]
    ring = pages.expiring(found, today, busy=False).blocks[0]
    assert isinstance(ring, Chart)
    assert (ring.filter, ring.keys) == ("due", ["soon", "later", "far", "renews"])

    def names(due: str) -> list[str]:
        table = pages.domains(found, {}, None, "", busy=False, today=today, due=due).blocks[-1]
        assert isinstance(table, Table)
        return [str(table.keys[n]) for n in range(len(table.rows))]  # type: ignore[index]

    assert sorted(names("")) == ["far.example", "renews.example", "soon.example"]
    assert names("soon") == ["soon.example"]
    assert names("renews") == ["renews.example"]
    assert names("later") == []
    assert sorted(names("gone")) == sorted(names(""))  # not a part: all


def test_the_domains_panel_follows_the_ring(client: TestClient, namecheap: Namecheap) -> None:
    namecheap.lapsing.add("example.com")  # expires in 2030: more than 90 days
    _connect(client)
    assert _press(client, "connect", "test")["ok"]
    page = _panel(client, "domains", due="far")
    assert 'data-favorite="example.com"' in page and "example.co.uk" not in page
    assert "No domains in this part" in _panel(client, "domains", due="soon")
