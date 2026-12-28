"""Notifications: the rules on Settings, what each user chooses, the events of core, and the Email
(SMTP) plugin, with an SMTP server that only remembers what it was given."""

from __future__ import annotations

import asyncio
import re
import smtplib
import ssl
from email.message import EmailMessage
from functools import partial
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import READER_PASSWORD, csrf_from, login
from majakka.core.models import Event, Host, Urgency
from majakka.core.notifications import Notifications
from majakka.core.organization import MailDomains
from majakka.core.plugins import EventSpec, NotifierSpec, PluginManifest
from majakka.core.transport import smtp as smtp_transport
from majakka.core.transport.https import CertificateError

ICON = "<path d='M4 4h16'/>"


class Sent:
    """What the SMTP server was given, in place of the network."""

    def __init__(self) -> None:
        self.mails: list[dict[str, Any]] = []
        self.refuse: Exception | None = None

    def __call__(
        self,
        message: EmailMessage,
        to: list[str],
        host: str,
        port: int,
        mode: smtp_transport.SmtpSecurity,
        username: str,
        password: str,
        context: ssl.SSLContext,
    ) -> None:
        if self.refuse:
            raise self.refuse
        self.mails.append(
            {
                "message": message,
                "to": to,
                "server": (host, port, mode, username, password),
                # Only a trusted certificate turns off the check of the name.
                "pinned": not context.check_hostname,
            }
        )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    fake = Sent()
    monkeypatch.setattr(smtp_transport, "_send", fake)
    return fake


def _rt(c: TestClient) -> Any:
    return c.app.state.runtime  # type: ignore[attr-defined]


def _service(c: TestClient) -> Notifications:
    return _rt(c).notifications  # type: ignore[no-any-return]


def _set_up_email(c: TestClient) -> None:
    options = _rt(c).plugin_options
    values = {"server": "mail.example.lan", "sender": "majakka@example.lan", "username": "mk"}
    c.portal.call(options.update, "smtp", values)  # type: ignore[union-attr]
    c.portal.call(options.save_secret, "smtp", "password", "s3cret")  # type: ignore[union-attr]


def _settle(c: TestClient) -> None:
    """Wait for the notifications that are being sent."""

    async def settle() -> None:
        await asyncio.sleep(0)
        while tasks := list(_service(c)._tasks):
            await asyncio.gather(*tasks)
            await asyncio.sleep(0)  # for the callbacks that take finished ones away

    c.portal.call(settle)  # type: ignore[union-attr]


def _publish(c: TestClient, event: Event) -> None:
    c.portal.call(_rt(c).events.publish, event)  # type: ignore[union-attr]
    _settle(c)


def _add_rule(
    c: TestClient, events: list[str], to: str = "ops@example.lan", plugins: list[str] | None = None
) -> Any:
    data: dict[str, Any] = {
        "csrf": csrf_from(c, "/settings/notifications"),
        "events": events,
        "notifier": "smtp",
        "to": to,
    }
    if plugins is not None:
        data["plugins"] = plugins  # the buttons that are on: "all", or plugin ids
    return c.post("/settings/notifications/rules/new", data=data)


def _order(page: str) -> list[str]:
    return re.findall(r"<legend>([^<]+)</legend>", page)


def _add_my_rule(
    c: TestClient, events: list[str], plugins: list[str] | None = None, only_mine: bool = False
) -> Any:
    data: dict[str, Any] = {
        "csrf": csrf_from(c, "/account/notifications"),
        "events": events,
        "notifier": "smtp",
        "from": "me" if only_mine else "all",
        "plugins": plugins or ["all"],
    }
    return c.post("/account/notifications/rules/new", data=data)


def _set_email(c: TestClient, email: str) -> None:
    data = {"csrf": csrf_from(c, "/account/profile"), "display_name": "", "email": email}
    assert c.post("/account/profile", data=data).status_code == 200


# ------------------------------------------------------------------ the Email plugin
def test_email_is_a_notifier_that_sends_through_core(client: TestClient, sent: Sent) -> None:
    page = client.get("/settings/notifications").text
    assert "Email" in page and "/plugins/smtp/settings" in page
    # Not set up yet: the test says what is missing.
    data = {"csrf": csrf_from(client, "/settings/notifications"), "notifier": "smtp"}
    r = client.post("/settings/notifications/test", data=data | {"to": "me@example.lan"})
    assert r.status_code == 400 and "Email is not set up yet" in r.text
    _set_up_email(client)
    r = client.post("/settings/notifications/test", data=data | {"to": "me@example.lan"})
    assert "Test sent." in r.text, r.text
    (mail,) = sent.mails
    assert mail["to"] == ["me@example.lan"]
    # STARTTLS on 587 at first, with the password from the vault.
    assert mail["server"] == ("mail.example.lan", 587, "starttls", "mk", "s3cret")
    message = mail["message"]
    assert message["Subject"] == "Test notification from Majakka"
    assert message["From"] == "Majakka <majakka@example.lan>"
    assert message["To"] == "undisclosed-recipients:;"  # nobody sees who else gets it
    assert message["Auto-Submitted"] == "auto-generated"
    assert "sent this test from Majakka" in message.get_content()
    assert "Last sent" in client.get("/settings/notifications").text
    entries = client.get("/api/audit", params={"area": "notify"}).json()["entries"]
    assert [(e["action"], e["outcome"]) for e in entries][:2] == [
        ("notify.test", "success"),
        ("notify.test", "failure"),
    ]


def test_the_smtp_transport_says_what_went_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    async def send(**kw: Any) -> None:
        await smtp_transport.send_mail(EmailMessage(), ["a@example.lan"], **kw)

    def run(**kw: Any) -> None:
        asyncio.run(send(**kw))

    with pytest.raises(ValueError, match="only sent encrypted"):
        run(host="mail.example.lan", port=25, security="none", username="u", password="p")
    with pytest.raises(ValueError, match="name and port"):
        run(host="", port=25)

    def refuse(error: Exception) -> None:
        def _send(*args: Any) -> None:
            raise error

        monkeypatch.setattr(smtp_transport, "_send", _send)

    refuse(smtplib.SMTPAuthenticationError(535, b"no"))
    with pytest.raises(ValueError, match="refused the username or password"):
        run(host="mail.example.lan", port=587)
    import ssl

    refuse(ssl.SSLCertVerificationError("bad"))
    with pytest.raises(CertificateError, match="not have a certificate that is trusted"):
        run(host="mail.example.lan", port=587)
    refuse(ConnectionRefusedError("refused"))
    with pytest.raises(ConnectionError, match=r"Cannot send through mail\.example\.lan:587"):
        run(host="mail.example.lan", port=587)


def test_starttls_comes_before_the_login(monkeypatch: pytest.MonkeyPatch) -> None:
    done: list[str] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            done.append(f"connect {host}:{port}")

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *exc: object) -> None:
            done.append("quit")

        def starttls(self, context: Any) -> None:
            done.append("starttls")

        def login(self, user: str, password: str) -> None:
            done.append(f"login {user}")

        def send_message(self, message: EmailMessage, to_addrs: list[str]) -> None:
            done.append(f"send {','.join(to_addrs)}")

    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    message = EmailMessage()
    asyncio.run(
        smtp_transport.send_mail(
            message,
            ["a@example.lan"],
            host="mail.example.lan",
            port=587,
            username="u",
            password="p",
        )
    )
    assert done == [
        "connect mail.example.lan:587",
        "starttls",
        "login u",
        "send a@example.lan",
        "quit",
    ]


# ------------------------------------------------------------------ rules
def test_rules_send_events_to_their_addresses(client: TestClient, sent: Sent) -> None:
    _set_up_email(client)
    assert "Rule saved." in _add_rule(client, ["job.failed", "host.down"]).text
    page = client.get("/settings/notifications").text
    assert "A job failed" in page and "ops@example.lan" in page
    (rule,) = _service(client).rules
    _publish(
        client,
        Event(
            type="job.failed",
            source="core",
            data={"title": "Job failed: Check for updates", "link": "/jobs/abc"},
        ),
    )
    (mail,) = sent.mails
    assert mail["to"] == ["ops@example.lan"]
    assert mail["message"]["Subject"] == "Warning: Job failed: Check for updates"
    body = mail["message"].get_content()
    assert "/jobs/abc" in body and body.count("http") == 1  # a full address to the job
    # Events that no rule has are not sent, nor unknown ones.
    _publish(client, Event(type="job.succeeded", source="core", data={"title": "x"}))
    _publish(client, Event(type="made.up", source="core", data={"title": "x"}))
    assert len(sent.mails) == 1
    # Changed: it stays on. Its box in the list turns it off, and then nothing is sent.
    data = {
        "csrf": csrf_from(client, "/settings/notifications"),
        "events": ["job.failed"],
        "notifier": "smtp",
        "to": "ops@example.lan",
    }
    assert "Rule saved." in client.post(f"/settings/notifications/rules/{rule.id}", data=data).text
    assert _service(client).rules[0].enabled
    assert ">On<" not in client.get(f"/settings/notifications/rules/{rule.id}").text
    assert (
        'name="enabled" data-send aria-label="Enabled" checked'
        in client.get("/settings/notifications").text
    )
    data = {"csrf": csrf_from(client, "/settings/notifications")}  # unticked: no "enabled"
    r = client.post(f"/settings/notifications/rules/{rule.id}/enabled", data=data)
    assert "Rule turned off." in r.text and not _service(client).rules[0].enabled
    _publish(client, Event(type="job.failed", source="core", data={"title": "x"}))
    assert len(sent.mails) == 1
    data = {"csrf": csrf_from(client, "/settings/notifications")}
    client.post(f"/settings/notifications/rules/{rule.id}/delete", data=data)
    assert _service(client).rules == []
    entries = client.get("/api/audit", params={"area": "notify"}).json()["entries"]
    assert [e["action"] for e in entries] == [
        "notify.delete",
        "notify.edit",
        "notify.edit",
        "notify.add",
    ]


def test_rules_and_users_choose_plugins(client: TestClient, sent: Sent) -> None:
    _set_up_email(client)
    # Only jobs that ran actions of apt, and nothing of Majakka itself.
    assert "Rule saved." in _add_rule(client, ["job.failed", "host.down"], plugins=["apt"]).text
    assert _service(client).rules[0].plugins == ["apt"]
    page = client.get("/settings/notifications").text
    assert "Apt Packages" in page  # in the Plugins column, by its name
    rule_page = client.get(f"/settings/notifications/rules/{_service(client).rules[0].id}").text
    assert 'name="plugins" value="core"' in rule_page and 'value="apt" checked' in rule_page
    assert 'value="all" checked' not in rule_page
    # What, Plugins, Delivery, in that order; only users' own rules choose whose events.
    assert _order(rule_page) == ["What", "Plugins", "Delivery"]
    assert 'name="from"' not in rule_page
    failed = {"title": "Job failed: x"}
    _publish(client, Event(type="job.failed", source="core", data=failed | {"plugins": ["docker"]}))
    _publish(client, Event(type="host.down", source="core", data={"title": "web-01 is down"}))
    assert sent.mails == []
    _publish(client, Event(type="job.failed", source="core", data=failed | {"plugins": ["apt"]}))
    assert len(sent.mails) == 1
    # All with others, as without the page's script, or none: all of them.
    assert "Rule saved." in _add_rule(client, ["job.failed"], plugins=["all", "apt"]).text
    assert "Rule saved." in _add_rule(client, ["job.succeeded"], plugins=[]).text
    assert [r.plugins for r in _service(client).rules[1:]] == [[], []]
    for rule in _service(client).rules[1:]:
        client.post(
            f"/settings/notifications/rules/{rule.id}/delete",
            data={"csrf": csrf_from(client, "/settings/notifications")},
        )
    # Users choose too: here only Majakka itself.
    _set_email(client, "admin@example.lan")
    assert "Rule saved." in _add_my_rule(client, ["host.down", "job.failed"], ["core"]).text
    my_page = client.get("/account/notifications/rules/new").text
    assert _order(my_page) == ["What", "Plugins", "Delivery"]
    assert 'name="from" value="all" checked' in my_page
    sent.mails.clear()
    _publish(client, Event(type="host.down", source="core", data={"title": "web-01 is down"}))
    _publish(client, Event(type="job.failed", source="core", data=failed | {"plugins": ["docker"]}))
    assert [m["to"] for m in sent.mails] == [["admin@example.lan"]]


def test_jobs_say_whose_actions_they_ran() -> None:
    from majakka.core.db import JobRecord
    from majakka.core.jobs import _plugins_of

    run = JobRecord(kind="plugin.run", params={"steps": [{"plugin": "docker"}]})
    flow = JobRecord(
        kind="workflow.run", params={"steps": [{"plugin": "apt"}, {"plugin": "docker"}]}
    )
    assert _plugins_of(run) == ["docker"]
    assert _plugins_of(flow) == ["apt", "docker"]
    assert _plugins_of(JobRecord(kind="patch.check", params={})) == ["core"]


# ------------------------------------------------------------------ a self-signed mail server
CERT = """-----BEGIN CERTIFICATE-----
MIIBszCCAVmgAwIBAgIUBI7N6ZXmZHuqB0T2oQnTpYMvwkAwCgYIKoZIzj0EAwIw
FzEVMBMGA1UEAwwMbWFpbC5leGFtcGxlMB4XDTI2MDEwMTAwMDAwMFoXDTM2MDEw
MTAwMDAwMFowFzEVMBMGA1UEAwwMbWFpbC5leGFtcGxlMFkwEwYHKoZIzj0CAQYI
KoZIzj0DAQcDQgAE
-----END CERTIFICATE-----"""


def test_a_pasted_certificate_is_made_pem_again() -> None:
    from majakka.plugins.smtp import pem

    one_line = " ".join(CERT.splitlines())  # as a one-line field would keep it
    assert pem(one_line) == pem(CERT)
    assert pem(CERT).splitlines()[1] == CERT.splitlines()[1]  # type: ignore[union-attr]
    assert pem("  ") is None
    with pytest.raises(ValueError, match="not a certificate in PEM"):
        pem("hello")


def test_email_trusts_the_certificate_in_its_settings(
    client: TestClient, sent: Sent, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    _set_up_email(client)
    # A real one, made here: Python checks it when the context is made.
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mail.example.lan")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    text = cert.public_bytes(serialization.Encoding.PEM).decode()
    # The settings page has a box of lines for it, which keeps the line breaks.
    page = client.get("/plugins/smtp/settings").text
    assert "<textarea" in page and 'rows="6"' in page
    options = _rt(client).plugin_options
    client.portal.call(options.update, "smtp", {"certificate": text})  # type: ignore[union-attr]
    assert options.values("smtp")["certificate"] == text.strip()
    data = {"csrf": csrf_from(client, "/settings/notifications"), "notifier": "smtp"}
    r = client.post("/settings/notifications/test", data=data | {"to": "me@example.lan"})
    assert "Test sent." in r.text, r.text
    assert sent.mails[0]["pinned"]
    # A server with another certificate: the message says which setting to look at.
    sent.refuse = ssl.SSLCertVerificationError("bad")
    r = client.post("/settings/notifications/test", data=data | {"to": "me@example.lan"})
    assert "does not have the trusted certificate" in r.text
    client.portal.call(options.update, "smtp", {"certificate": ""})  # type: ignore[union-attr]
    r = client.post("/settings/notifications/test", data=data | {"to": "me@example.lan"})
    assert "paste it under Trusted certificate" in r.text


def test_rules_check_what_was_entered(client: TestClient) -> None:
    r = _add_rule(client, [])
    assert r.status_code == 400 and "Choose at least one event." in r.text
    r = _add_rule(client, ["job.failed"], to="not an address")
    assert r.status_code == 400 and "Not an email address" in r.text
    r = _add_rule(client, ["job.failed"], to="")
    assert "Enter at least one email address." in r.text
    # Only to the domains that the organization allows.
    org = _rt(client).organization
    org.mail_mode, org.mail_domains = MailDomains.SPECIFIED, ["example.lan"]
    r = _add_rule(client, ["job.failed"], to="someone@elsewhere.example")
    assert r.status_code == 400 and "may not go to someone@elsewhere.example" in r.text
    assert "Rule saved." in _add_rule(client, ["job.failed"], to="ops@lab.example.lan").text


def test_reading_users_cannot_change_rules(reader_client: TestClient) -> None:
    assert reader_client.get("/settings/notifications").status_code == 403


# ------------------------------------------------------------------ what users choose
def test_users_choose_their_own_notifications(setup_client: TestClient, sent: Sent) -> None:
    c = setup_client
    login(c, "reader", READER_PASSWORD)
    page = c.get("/account/notifications/rules/new").text
    assert "Your profile has no email address." in page
    assert ">Where<" not in c.get("/account/notifications").text
    # Failed sign-ins are only for those who can change things.
    assert "A job failed" in page and "A sign-in failed" not in page
    _set_email(c, "reader@example.lan")
    assert "Rule saved." in _add_my_rule(c, ["job.failed", "auth.failed"]).text
    mine = c.portal.call(_service(c).subscription, "local/reader")  # type: ignore[union-attr]
    (rule,) = mine.rules
    assert rule.events == ["job.failed"]  # not what their role may not get
    assert "Your notifications" in c.get("/account/data").text
    page = c.get("/account/notifications").text
    assert "A job failed" in page and "All users" in page  # in the list of their rules
    r = _add_my_rule(c, ["auth.failed"])
    assert r.status_code == 400 and "Choose at least one event." in r.text
    _set_up_email(c)
    _publish(c, Event(type="job.failed", source="core", data={"title": "Job failed: x"}))
    (mail,) = sent.mails
    assert mail["to"] == ["reader@example.lan"]
    # A disabled account gets nothing.
    auth = _rt(c).auth
    c.portal.call(partial(auth.update_local_user, "reader", disabled=True))  # type: ignore[union-attr]
    _publish(c, Event(type="job.failed", source="core", data={"title": "Job failed: y"}))
    assert len(sent.mails) == 1


def test_users_take_only_their_own_events(client: TestClient, sent: Sent) -> None:
    _set_up_email(client)
    _set_email(client, "admin@example.lan")
    events = ["job.failed", "host.down"]
    assert "Rule saved." in _add_my_rule(client, events, only_mine=True).text
    (rule,) = client.portal.call(_service(client).subscription, "local/admin").rules  # type: ignore[union-attr]
    assert rule.only_mine
    assert "Only me" in client.get("/account/notifications").text
    assert 'value="me" checked' in client.get(f"/account/notifications/rules/{rule.id}").text
    failed = {"title": "Job failed: x"}
    _publish(client, Event(type="job.failed", source="core", data=failed | {"by": "someone"}))
    assert sent.mails == []
    _publish(client, Event(type="job.failed", source="core", data=failed | {"by": "admin"}))
    # No one makes a host stop answering: it comes either way.
    _publish(client, Event(type="host.down", source="core", data={"title": "web-01 is down"}))
    assert len(sent.mails) == 2
    # Their own Enabled box, and delete.
    data = {"csrf": csrf_from(client, "/account/notifications")}
    r = client.post(f"/account/notifications/rules/{rule.id}/enabled", data=data)
    assert "Rule turned off." in r.text
    _publish(client, Event(type="host.down", source="core", data={"title": "web-01 is down"}))
    assert len(sent.mails) == 2
    client.post(f"/account/notifications/rules/{rule.id}/delete", data=data)
    assert client.portal.call(_service(client).subscription, "local/admin").rules == []  # type: ignore[union-attr]
    entries = client.get("/api/audit", params={"area": "notify"}).json()["entries"]
    actions = [e["action"] for e in entries]
    assert actions[:3] == ["notify.unsubscribe", "notify.subscribe", "notify.subscribe"]


# ------------------------------------------------------------------ core's events
def test_failed_sign_ins_are_events(setup_client: TestClient, sent: Sent) -> None:
    c = setup_client
    login(c, "admin", "correct-horse-battery")
    _set_up_email(c)
    assert "Rule saved." in _add_rule(c, ["auth.failed"]).text
    c.post("/logout", data={"csrf": csrf_from(c, "/")})
    for _ in range(3):
        token = csrf_from(c, "/login")
        c.post("/login", data={"username": "admin", "password": "wrong", "csrf": token})
    _settle(c)
    # At most every ten minutes from the same address.
    (mail,) = sent.mails
    assert mail["message"]["Subject"] == "Warning: Sign-in failed for admin"


def test_hosts_that_stop_answering_are_events(client: TestClient) -> None:
    from majakka.core import ping as ping_module
    from majakka.core.events import EventBus
    from majakka.core.ping import PingMonitor

    bus = EventBus()
    seen: list[Event] = []

    async def collect(event: Event) -> None:
        seen.append(event)

    bus.subscribe("host.", collect)
    answers = iter([1.0, None, None, 2.0])

    async def fake_ping(address: str) -> tuple[float | None, str]:
        return next(answers), ""

    host = Host.model_validate(
        {"id": "h1", "name": "web-01", "connection": {"address": "192.0.2.10"}, "ping": True}
    )
    monitor = PingMonitor(_rt(client).inventory, events=bus)
    original = ping_module.ping
    ping_module.ping = fake_ping  # type: ignore[assignment]
    try:
        for _ in range(4):
            client.portal.call(monitor._check, host)  # type: ignore[union-attr]
    finally:
        ping_module.ping = original
    # Up, down (an event), still down (none), up again (an event).
    assert [(e.type, e.data["title"]) for e in seen] == [
        ("host.down", "web-01 does not answer pings"),
        ("host.up", "web-01 answers pings again"),
    ]


# ------------------------------------------------------------------ the plugin API
def test_plugins_declare_their_events_and_notifiers() -> None:
    base: dict[str, Any] = {
        "author": "Someone",
        "homepage": "https://example.com",
        "icon": ICON,
        "version": "1",
        "id": "demo",
        "long_name": "Demo",
    }
    base["capabilities"] = ["dns"]
    PluginManifest(
        **base,
        short_name="demo",
        events=[EventSpec(type="demo.happened", label="It happened", urgency=Urgency.WARNING)],
    )
    with pytest.raises(ValueError, match="start with the short name"):
        PluginManifest(**base, short_name="demo", events=[EventSpec(type="apt.x", label="x")])
    assert NotifierSpec(label="Chat", address="none").personal is False  # type: ignore[arg-type]


def test_users_send_their_own_rules_where_they_like(client: TestClient, sent: Sent) -> None:
    _set_up_email(client)
    _set_email(client, "admin@example.lan")
    page = client.get("/account/notifications/rules/new").text
    assert 'type="email" name="address" value="admin@example.lan"' in page  # the profile's
    # The address in their profile follows it: kept as none.
    data = {
        "csrf": csrf_from(client, "/account/notifications"),
        "events": ["host.down"],
        "notifier": "smtp",
        "address": "admin@example.lan",
        "plugins": ["all"],
    }
    assert "Rule saved." in client.post("/account/notifications/rules/new", data=data).text
    (rule,) = client.portal.call(_service(client).subscription, "local/admin").rules  # type: ignore[union-attr]
    assert rule.address == ""
    # Another address: kept, and sent to.
    data["address"] = "pager@example.lan"
    r = client.post(f"/account/notifications/rules/{rule.id}", data=data)
    assert "Rule saved." in r.text and "pager@example.lan" in r.text
    _publish(client, Event(type="host.down", source="core", data={"title": "web-01 is down"}))
    assert [m["to"] for m in sent.mails] == [["pager@example.lan"]]
    for wrong, said in (("not an address", "Not an email address"), ("a@x.lan, b@x.lan", "one")):
        r = client.post(f"/account/notifications/rules/{rule.id}", data=data | {"address": wrong})
        assert r.status_code == 400 and said in r.text
    # The test button sends to what is in the box, and keeps the page as it was, not saved.
    sent.mails.clear()
    test = data | {"address": "other@example.lan", "events": []}
    r = client.post(f"/account/notifications/rules/{rule.id}/test", data=test)
    assert "Test sent to other@example.lan." in r.text and 'value="other@example.lan"' in r.text
    assert [m["to"] for m in sent.mails] == [["other@example.lan"]]
    (rule,) = client.portal.call(_service(client).subscription, "local/admin").rules  # type: ignore[union-attr]
    assert rule.address == "pager@example.lan"
    # Also from a rule not saved yet, and to the profile's with the box empty.
    r = client.post("/account/notifications/rules/new/test", data=data | {"address": ""})
    assert "Test sent to admin@example.lan." in r.text


def test_the_pages_say_where_notifications_may_go(client: TestClient) -> None:
    page = client.get("/settings/notifications").text
    assert "To any address" in page and 'href="/settings/organization"' in page
    mine = client.get("/account/notifications/rules/new").text
    assert "Notifications may go to any address." in mine
    org = _rt(client).organization
    org.mail_mode, org.mail_domains = MailDomains.SPECIFIED, ["example.lan"]
    page = client.get("/settings/notifications").text
    assert "Only to addresses at example.lan" in page
    mine = client.get("/account/notifications/rules/new").text
    assert "Notifications may go only to addresses at example.lan" in mine
