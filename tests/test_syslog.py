"""Sending the logs to a syslog server, over UDP, TCP and TLS, to servers on this machine."""

from __future__ import annotations

import contextlib
import datetime as dt
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.config import Settings
from majakka.core import syslog
from majakka.core.syslog import SyslogSettings, _detail, check
from majakka.core.transport.syslog import format_message
from majakka.main import create_app

PAGE = "/settings/syslog"
RFC5424 = re.compile(
    r"<(\d{1,3})>1 (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z) (\S+) majakka - (\S+) "
    r'\[majakka@32473((?: [a-z]+="(?:[^"\\\]]|\\.)*")*)\] (.*)'
)


def _issue(name: str, signer: Any = None, address: str = "") -> tuple[Any, Any]:
    """A certificate and its key: self-signed, or signed by another such pair."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(signer[0].subject if signer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=signer is None, path_length=None), critical=True)
    )
    if address:
        names = [x509.IPAddress(ipaddress.ip_address(address))]
        builder = builder.add_extension(x509.SubjectAlternativeName(names), critical=False)
    return builder.sign(signer[1] if signer else key, hashes.SHA256()), key


def _pem(cert: Any) -> str:
    text: str = cert.public_bytes(serialization.Encoding.PEM).decode()
    return text


def _context(directory: Path, pair: tuple[Any, Any]) -> ssl.SSLContext:
    secret = pair[1].private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = directory / "server.pem"
    path.write_text(_pem(pair[0]) + secret.decode())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    return context


class Server:
    """Keeps the messages it gets. ``hang_up`` closes each connection after one message."""

    def __init__(self, context: ssl.SSLContext | None = None, port: int = 0) -> None:
        self.got: list[str] = []
        self.hang_up = False
        self.context = context
        self.socket = socket.create_server(("127.0.0.1", port))
        self.port = self.socket.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.socket.accept()
            except OSError:
                return
            threading.Thread(target=self._read, args=(conn,), daemon=True).start()

    def _read(self, conn: socket.socket) -> None:
        try:
            if self.context:
                conn = self.context.wrap_socket(conn, server_side=True)
            with conn, conn.makefile("rb") as f:
                while True:
                    size = b""
                    while (c := f.read(1)) not in (b" ", b""):
                        size += c
                    if not size:
                        return
                    self.got.append(f.read(int(size)).decode())
                    if self.hang_up:
                        return
        except OSError:
            return  # a client that does not trust the certificate

    def close(self) -> None:
        # Linux keeps listening after close() for as long as a thread waits in accept().
        with contextlib.suppress(OSError):  # Windows has no shutdown() for such a socket
            self.socket.shutdown(socket.SHUT_RDWR)
        self.socket.close()


@pytest.fixture
def server() -> Iterator[Server]:
    fake = Server()
    yield fake
    fake.close()


def _wait(what: Callable[[], Any]) -> Any:
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if found := what():
            return found
        time.sleep(0.01)
    raise AssertionError("it did not happen in time")


def _save(c: TestClient, at: int, protocol: str = "tcp", **values: str) -> Any:
    data = {
        "csrf": csrf_from(c, PAGE),
        "enabled": "on",
        "audit": "on",
        "activity": "on",
        "host": "127.0.0.1",
        "port": str(at),
        "protocol": protocol,
        "facility": "16",
        "certificate": "",
    } | values
    return c.post(PAGE, data={k: v for k, v in data.items() if v != "off"})


def _add_host(c: TestClient, name: str) -> None:
    body = {"name": name, "address": "192.0.2.7", "os_type": "linux", "ping": False}
    body |= {"credentials_later": True}
    assert c.post("/api/hosts", json=body).status_code == 201


def _of(server: Server, action: str) -> list[str]:
    return [m for m in list(server.got) if f'action="{action}"' in m]


def _service(c: TestClient) -> Any:
    return c.app.state.runtime.syslog  # type: ignore[attr-defined]


# ------------------------------------------------------------------ format
def test_format_cannot_be_broken_out_of() -> None:
    message = format_message(
        facility=16,
        severity=5,
        at=dt.datetime(2026, 1, 2, 3, 4, 5),  # as SQLite returns it: UTC without a zone
        hostname="host with ä",
        message_id="x" * 40,
        data={"subject": 'a"] b\\\n<13>1 fake'},
        text="line\r\n<13>1 fake\x00",
    ).decode()
    found = RFC5424.fullmatch(message)
    assert found and "\n" not in message and "\x00" not in message
    assert found[1] == "133" and found[2] == "2026-01-02T03:04:05.000000Z"
    assert found[3] == "host_with__" and found[4] == "x" * 32
    assert found[5] == ' subject="a\\"\\] b\\\\ <13>1 fake"'


def test_long_details_stay_json() -> None:
    kept = json.loads(_detail({"output": "ä" * 5000, "exit_code": 1}, 700))
    assert kept == {"output": "(too long)", "exit_code": 1}
    many = _detail({f"key{n}": n for n in range(1000)}, 700)
    assert json.loads(many) == {"truncated": True}


# ------------------------------------------------------------------ sending
def test_both_logs_over_tcp(client: TestClient, server: Server) -> None:
    assert "Settings saved." in _save(client, server.port).text
    _add_host(client, "web-01")
    message = _wait(lambda: _of(server, "host.add"))[0]
    found = RFC5424.fullmatch(message)
    assert found and found[1] == str(16 * 8 + 5) and found[4] == "host.add"
    assert 'log="audit"' in found[5] and 'actor="admin"' in found[5]
    assert 'subject="web-01"' in found[5] and 'outcome="success"' in found[5]
    # The change itself is in it, as the first one.
    assert 'action="settings.edit"' in server.got[0]
    client.post("/api/hosts/refresh")
    activity = _wait(lambda: _of(server, "inventory.refresh"))[0]
    assert 'log="activity"' in activity and activity.startswith("<134>1 ")
    # A failure is a warning.
    data = {"csrf": csrf_from(client, "/login"), "username": "admin", "password": "wrong"}
    client.post("/login", data=data)
    assert _wait(lambda: _of(server, "auth.login"))[0].startswith("<132>1 ")


def test_only_the_chosen_log(client: TestClient, server: Server) -> None:
    _save(client, server.port, activity="off", facility="13")
    client.post("/api/hosts/refresh")
    _add_host(client, "web-01")
    assert _wait(lambda: _of(server, "host.add"))[0].startswith("<109>1 ")
    assert not _of(server, "inventory.refresh")


def test_udp(client: TestClient) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        s.settimeout(10)
        _save(client, s.getsockname()[1], "udp")
        assert RFC5424.fullmatch(s.recv(4096).decode())
        r = client.post(PAGE + "/test", data={"csrf": csrf_from(client, PAGE)})
        assert "UDP does not tell" in r.text
        assert "Test message" in s.recv(4096).decode()


def test_what_waits_is_sent_later_in_order(
    client: TestClient, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syslog, "RETRY_SECONDS", (0.05,))
    port = server.port
    server.close()
    _save(client, port)
    for n in range(3):
        _add_host(client, f"web-{n}")
    _wait(lambda: _service(client).status.error)
    page = client.get(PAGE).text
    assert "Cannot send to 127.0.0.1" in page and "entries wait" in page
    again = Server(port=port)
    try:
        _wait(lambda: len(_of(again, "host.add")) == 3)
        assert [f'subject="web-{n}"' in m for n, m in enumerate(_of(again, "host.add"))] == [
            True,
            True,
            True,
        ]
        _wait(lambda: not _service(client).status.waiting)
        assert _service(client).status.error == ""
    finally:
        again.close()


def test_connects_again_after_the_server_hung_up(client: TestClient, server: Server) -> None:
    server.hang_up = True
    _save(client, server.port)
    _wait(lambda: server.got)
    for n in range(3):
        time.sleep(0.1)  # it closed the connection by now
        _add_host(client, f"web-{n}")
        _wait(lambda n=n: len(_of(server, "host.add")) == n + 1)


def test_the_oldest_are_dropped(
    client: TestClient, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(syslog, "MAX_WAITING", 2)
    server.close()
    _save(client, server.port)
    for n in range(4):
        _add_host(client, f"web-{n}")
    status = _service(client).status
    assert status.waiting == 2 and status.dropped == 3  # with the change of the setting
    assert "dropped since Majakka started" in client.get(PAGE).text


def test_kept_after_a_restart_and_off_again(
    client: TestClient, settings: Settings, server: Server
) -> None:
    _save(client, server.port)
    with TestClient(create_app(settings)) as again:
        assert _service(again).settings.port == server.port
    _save(client, server.port, enabled="off")
    # The server gets to know that it was turned off, and nothing after that.
    assert _wait(lambda: [m for m in server.got if 'new\\": \\"off' in m])
    count = len(server.got)
    _add_host(client, "web-01")
    time.sleep(0.2)
    assert len(server.got) == count


# ------------------------------------------------------------------ TLS
@pytest.mark.parametrize("case", ["own", "authority"])
def test_tls_with_a_trusted_certificate(client: TestClient, tmp_path: Path, case: str) -> None:
    authority = _issue("Lab CA")
    pair = _issue("other.example.lan") if case == "own" else _issue("s", authority, "127.0.0.1")
    tls = Server(_context(tmp_path, pair))
    try:
        trusted = _pem(pair[0] if case == "own" else authority[0])
        assert "Settings saved." in _save(client, tls.port, "tls", certificate=trusted).text
        assert _wait(lambda: _of(tls, "settings.edit"))
    finally:
        tls.close()


@pytest.mark.parametrize("case", ["nothing trusted", "another", "authority, wrong name"])
def test_tls_sends_nothing_to_others(client: TestClient, tmp_path: Path, case: str) -> None:
    authority = _issue("Lab CA")
    tls = Server(_context(tmp_path, _issue("s", authority, "192.0.2.9")))
    trusted = {"nothing trusted": "", "another": _pem(_issue("another")[0])}
    try:
        _save(client, tls.port, "tls", certificate=trusted.get(case, _pem(authority[0])))
        error = _wait(lambda: _service(client).status.error)
        assert "does not have a certificate that is trusted" in error
        r = client.post(PAGE + "/test", data={"csrf": csrf_from(client, PAGE)})
        assert "does not have a certificate that is trusted" in r.text
        assert tls.got == []
    finally:
        tls.close()


def test_fetch_the_certificate(client: TestClient, tmp_path: Path) -> None:
    pair = _issue("syslog.example.lan")
    tls = Server(_context(tmp_path, pair))
    data = {"csrf": csrf_from(client, PAGE), "host": "127.0.0.1", "facility": "16"}
    try:
        found = client.post(
            PAGE + "/certificate/certificate",
            data=data | {"port": str(tls.port), "protocol": "tls"},
        ).json()
        assert found["ok"] and found["pem"] == _pem(pair[0]) and not found["trusted"]
        plain = client.post(PAGE + "/certificate/certificate", data=data | {"protocol": "udp"})
        assert "Only a server with TLS" in plain.json()["message"]
    finally:
        tls.close()


# ------------------------------------------------------------------ settings
@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"host": ""}, "name or address"),
        ({"host": "syslog.example.lan:514"}, "without a port"),
        ({"host": "a b"}, "name or address"),
        ({"port": "70000"}, "from 1 to 65535"),
        ({"port": "x"}, "enter a port"),
        ({"protocol": "smoke"}, "Choose a protocol"),
        ({"facility": "3"}, "Choose a facility"),
        ({"audit": "off", "activity": "off"}, "at least one log"),
        ({"certificate": "nonsense"}, "not a certificate in PEM"),
        (
            {"certificate": "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"},
            "not a certificate in PEM",
        ),
    ],
)
def test_wrong_settings(client: TestClient, values: dict[str, str], message: str) -> None:
    r = _save(client, 514, **values)
    assert r.status_code == 400 and message in r.text
    assert not _service(client).settings.enabled


def test_usual_port_and_addresses() -> None:
    assert check(SyslogSettings(enabled=True, host="[2001:db8::1]")).host == "2001:db8::1"
    assert check(SyslogSettings()).enabled is False  # empty is fine while it is off


def test_an_empty_port_is_the_usual_one(client: TestClient) -> None:
    _save(client, 0, "udp", port="", enabled="off")
    assert _service(client).settings.port == 514
