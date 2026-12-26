"""The ntfy plugin, and fetching the certificate of a server into the settings of a plugin."""

from __future__ import annotations

import datetime as dt
import json
import socket
import ssl
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.models import Notification, Urgency
from majakka.core.transport.certificate import fetch_certificate
from majakka.plugins.ntfy import MAX_MESSAGE, compose, server_of


def _certificate(directory: Path) -> tuple[str, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ntfy.example.lan")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    text = cert.public_bytes(serialization.Encoding.PEM).decode()
    secret = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    path = directory / "server.pem"
    path.write_text(text + secret)
    return text, path


class Ntfy:
    """A server with a self-signed certificate that keeps what it was sent."""

    def __init__(self, directory: Path) -> None:
        self.got: list[tuple[str | None, dict[str, Any]]] = []
        self.status = 200
        self.certificate, path = _certificate(directory)
        ntfy = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                ntfy.got.append((self.headers.get("Authorization"), json.loads(body)))
                self.send_response(ntfy.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: Any) -> None: ...

        class Server(HTTPServer):
            def handle_error(self, *args: Any) -> None: ...  # a client that does not trust it

        self.server = Server(("127.0.0.1", 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(path)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_port


@pytest.fixture
def ntfy(tmp_path: Path) -> Iterator[Ntfy]:
    fake = Ntfy(tmp_path)
    thread = threading.Thread(target=fake.server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


def _options(c: TestClient) -> Any:
    return c.app.state.runtime.plugin_options  # type: ignore[attr-defined]


def _set(c: TestClient, **values: Any) -> None:
    c.portal.call(_options(c).update, "ntfy", values)  # type: ignore[union-attr]


def _test(c: TestClient, to: str) -> Any:
    data = {"csrf": csrf_from(c, "/settings/notifications"), "notifier": "ntfy", "to": to}
    return c.post("/settings/notifications/test", data=data)


def _fetch(c: TestClient, plugin: str = "ntfy", **values: str) -> Any:
    data = {f"option-{k}": v for k, v in values.items()}
    data["csrf"] = csrf_from(c, f"/plugins/{plugin}/settings")
    return c.post(f"/plugins/{plugin}/settings/certificate/certificate", data=data)


def _note(**more: Any) -> Notification:
    return Notification(event_type="job.failed", title="Job failed", **more)


# ------------------------------------------------------------------ the plugin
def test_the_address_of_the_server() -> None:
    assert server_of("https://ntfy.sh") == ("ntfy.sh", 443)
    assert server_of(" ntfy.example.lan:8443/ ") == ("ntfy.example.lan", 8443)
    assert server_of("https://192.0.2.4") == ("192.0.2.4", 443)
    with pytest.raises(ValueError, match="needs an https address"):
        server_of("http://ntfy.example.lan")
    for wrong in ("https://ntfy.sh/topic", "https://", "https://a:99999", "https://u:p@ntfy.sh"):
        with pytest.raises(ValueError, match="is not right"):
            server_of(wrong)


def test_the_message() -> None:
    message = compose(_note(body="Why", link="https://m.example.lan/jobs/1"), "lab")
    assert message == {
        "topic": "lab",
        "title": "Job failed",
        "message": "Why",
        "priority": 3,
        "click": "https://m.example.lan/jobs/1",
    }
    critical = compose(_note(urgency=Urgency.CRITICAL), "lab")
    assert (critical["priority"], critical["message"]) == (5, "Job failed") and critical["tags"]
    long = compose(_note(body="ä" * 4000), "lab")["message"]
    assert len(long.encode()) <= MAX_MESSAGE + 3 and long.endswith("ä…")


def test_it_delivers_to_a_server_of_your_own(client: TestClient, ntfy: Ntfy) -> None:
    _set(client, server=f"https://127.0.0.1:{ntfy.port}")
    # Nothing is sent to a server that is not trusted.
    r = _test(client, "lab")
    assert r.status_code == 400 and "does not trust the certificate" in r.text
    assert ntfy.got == []
    _set(client, certificate=ntfy.certificate)
    options = _options(client)
    client.portal.call(options.save_secret, "ntfy", "token", "tk_s3cret")  # type: ignore[union-attr]
    r = _test(client, "lab, ops")
    assert "Test sent." in r.text, r.text
    assert [(login, m["topic"]) for login, m in ntfy.got] == [
        ("Bearer tk_s3cret", "lab"),
        ("Bearer tk_s3cret", "ops"),
    ]
    # A wrong topic does not keep the others from theirs.
    ntfy.got.clear()
    r = _test(client, "no topic, ops")
    assert r.status_code == 400 and "is not a topic of ntfy" in r.text and len(ntfy.got) == 1
    for status, problem in ((403, "may not write"), (429, "limit is reached"), (500, "500")):
        ntfy.status = status
        r = _test(client, "lab")
        assert problem in r.text and "tk_s3cret" not in r.text


def test_users_choose_their_own_topic(client: TestClient) -> None:
    page = client.get("/account/notifications/rules/new").text
    assert "Topic" in page and "anyone who knows the topic can read" in page
    assert "Topic for ntfy" in client.get("/settings/notifications/rules/new").text


# ------------------------------------------------------------------ certificates
def test_fetch_a_certificate_into_the_form(client: TestClient, ntfy: Ntfy) -> None:
    assert 'data-fetch-certificate="certificate"' in client.get("/plugins/ntfy/settings").text
    server = f"https://127.0.0.1:{ntfy.port}"
    found = _fetch(client, server=server).json()
    assert found["ok"] and not found["trusted"] and not found["same"]
    assert found["pem"].split() == ntfy.certificate.split()
    expected = x509.load_pem_x509_certificate(ntfy.certificate.encode())
    assert found["sha256"].replace(":", "").lower() == expected.fingerprint(hashes.SHA256()).hex()
    assert "ntfy.example.lan" in found["subject"]
    assert ntfy.got == []  # nothing was sent
    assert not _options(client).values("ntfy").get("certificate")  # and nothing was saved
    assert _fetch(client, server=server, certificate=ntfy.certificate).json()["same"]


def test_fetching_says_what_went_wrong(client: TestClient) -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    found = _fetch(client, server=f"https://127.0.0.1:{port}").json()
    assert not found["ok"] and "No certificate from 127.0.0.1" in found["message"]
    assert "Enter the mail server first" in _fetch(client, "smtp").json()["message"]
    plain = _fetch(client, "smtp", server="mail.example.lan", security="none").json()
    assert "shows no certificate" in plain["message"]


def test_only_administrators_fetch(operator_client: TestClient) -> None:
    data = {"csrf": csrf_from(operator_client, "/hosts/new")}
    path = "/plugins/ntfy/settings/certificate/certificate"
    assert operator_client.post(path, data=data).status_code == 403


def test_not_for_other_settings(client: TestClient) -> None:
    data = {"csrf": csrf_from(client, "/plugins/ntfy/settings")}
    r = client.post("/plugins/ntfy/settings/certificate/server", data=data)
    assert r.status_code == 404


async def test_from_a_mail_server_that_starts_unencrypted(tmp_path: Path) -> None:
    import asyncio

    text, path = _certificate(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(path)
    said: list[bytes] = []

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            writer.write(b"220 mail\r\n")
            while line := await reader.readline():
                said.append(line.split()[0].upper())
                if said[-1] == b"STARTTLS":
                    writer.write(b"220 go\r\n")
                    await writer.start_tls(context)
                elif said[-1] == b"QUIT":
                    writer.write(b"221 bye\r\n")
                    break
                else:
                    writer.write(b"250-mail\r\n250 STARTTLS\r\n")
        except OSError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    found = await fetch_certificate("127.0.0.1", port, starttls=True)
    server.close()
    assert found.pem.split() == text.split() and not found.trusted
    assert set(said) <= {b"EHLO", b"STARTTLS", b"QUIT"}
