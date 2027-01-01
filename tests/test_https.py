"""Majakka's own HTTPS: importing a certificate, serving with it, and sending people on to it."""

from __future__ import annotations

import datetime as dt
import hashlib
import socket
import ssl
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, csrf_from, login
from majakka.config import Settings
from majakka.core.auth.models import Role
from majakka.core.tls import read_identity
from majakka.core.transport import HttpsApi
from majakka.main import create_app

PAGE = "/settings/https"
PASSPHRASE = "correct-horse"


def _issue(
    name: str = "majakka.example.lan", signer: Any = None, days: int = 90, key: Any = None
) -> tuple[Any, Any]:
    key = key or ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(signer[0].subject if signer else subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=100))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(signer[1] if signer else key, hashes.SHA256())
    )
    return cert, key


def _pem(cert: Any) -> bytes:
    data: bytes = cert.public_bytes(ser.Encoding.PEM)
    return data


def _key(key: Any, passphrase: str = "") -> bytes:
    how = ser.BestAvailableEncryption(passphrase.encode()) if passphrase else ser.NoEncryption()
    data: bytes = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, how)
    return data


@pytest.fixture
def tls_settings(settings: Settings) -> Settings:
    with socket.create_server(("127.0.0.1", 0)) as s:
        settings.tls_port = s.getsockname()[1]
    settings.host = "127.0.0.1"
    return settings


@pytest.fixture
def client(tls_settings: Settings, client: TestClient) -> TestClient:
    return client


def _tls(c: TestClient) -> Any:
    return c.app.state.runtime.tls  # type: ignore[attr-defined]


def _import(c: TestClient, pair: tuple[Any, Any], **more: str) -> Any:
    pasted = {"certificate": _pem(pair[0]).decode(), "key": _key(pair[1]).decode()}
    return c.post(PAGE, data=_csrf(c) | pasted | more)


def _served(port: int) -> str:
    """The SHA-256 of the certificate that a new connection gets."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as s,
        context.wrap_socket(s) as t,
    ):
        return hashlib.sha256(t.getpeercert(binary_form=True) or b"").hexdigest()


def _digest(cert: Any) -> str:
    return hashlib.sha256(cert.public_bytes(ser.Encoding.DER)).hexdigest()


@pytest.fixture
def browser(client: TestClient) -> Iterator[httpx.Client]:
    """Over real HTTPS, to the app that ``client`` runs."""
    address = f"https://127.0.0.1:{_tls(client).port}"
    with httpx.Client(base_url=address, verify=False, trust_env=False) as c:
        yield c


# ------------------------------------------------------------------ reading certificates
def test_reads_what_people_have() -> None:
    authority = _issue("Lab CA")
    middle = _issue("Lab Sub CA", authority)
    cert, key = _issue(signer=middle)
    unrelated = _issue("other")[0]
    # In any order, with one that does not belong to it.
    mixed = _pem(authority[0]) + _pem(unrelated) + _pem(middle[0]) + _pem(cert)
    found = read_identity(mixed, _key(key))
    assert found.chain.encode() == _pem(cert) + _pem(middle[0]) + _pem(authority[0])
    assert found.names == ("majakka.example.lan",) and "Lab Sub CA" in found.issuer
    assert _key(key).decode() not in repr(found)
    one_file = read_identity(_pem(cert) + _key(key, PASSPHRASE), b"", PASSPHRASE)
    assert one_file.key.encode() == _key(key)
    pfx = pkcs12.serialize_key_and_certificates(
        b"majakka", key, cert, [middle[0]], ser.BestAvailableEncryption(PASSPHRASE.encode())
    )
    assert read_identity(pfx, b"", PASSPHRASE).chain.encode() == _pem(cert) + _pem(middle[0])
    with pytest.raises(ValueError, match="opens with this passphrase"):
        read_identity(pfx, b"", "wrong")


def test_refuses_what_does_not_work() -> None:
    cert, key = _issue()
    for args, message in (
        ((b"",), "Choose or paste a certificate"),
        ((b"nonsense",), "neither PEM nor"),
        ((_key(key),), "no certificate in PEM"),
        ((_pem(cert),), "private key of the certificate too"),
        ((_pem(cert), _key(_issue()[1])), "does not belong"),
        ((_pem(cert), _key(key, PASSPHRASE)), "Enter the passphrase"),
        ((_pem(cert), _key(key, PASSPHRASE), "wrong"), "passphrase is wrong"),
        ((_pem(cert), _key(key), PASSPHRASE), "has no passphrase"),
        ((b"x" * 300_000,), "too large"),
    ):
        with pytest.raises(ValueError, match=message):
            read_identity(*args)
    weak = _issue(key=rsa.generate_private_key(65537, 1024))
    with pytest.raises(ValueError, match="cannot be used for HTTPS"):
        read_identity(_pem(weak[0]), _key(weak[1]))


# ------------------------------------------------------------------ serving
def test_import_replace_and_delete(
    client: TestClient, tls_settings: Settings, browser: httpx.Client
) -> None:
    port = _tls(client).port
    assert "only serves plain HTTP" in client.get(PAGE).text
    first = _issue()
    page = _import(client, first)
    assert "Certificate saved." in page.text and "majakka.example.lan" in page.text
    assert browser.get("/api/health").status_code == 200
    # Another kind of key, over a connection that is still open: only the new one is served.
    second = _issue("new.example.lan", key=rsa.generate_private_key(65537, 2048))
    assert _served(port) == _digest(first[0])
    assert "new.example.lan" in _import(client, second).text
    assert _served(port) == _digest(second[0])
    # The key is only on disk encrypted, and never shown or logged.
    secret = _key(second[1]).decode()
    middle = secret.splitlines()[3]
    assert middle not in client.get(PAGE).text
    entries = client.get("/api/audit", params={"area": "settings"}).json()["entries"]
    assert entries[0]["subject"] == "HTTPS certificate" and middle not in str(entries)
    for path in tls_settings.data_dir.rglob("*"):
        assert not path.is_file() or middle.encode() not in path.read_bytes()
    assert "Certificate deleted" in client.post(PAGE + "/delete", data=_csrf(client)).text
    with pytest.raises(httpx.HTTPError):
        for _ in range(100):  # it stops right after the answer
            httpx.get(f"https://127.0.0.1:{port}/api/health", verify=False, trust_env=False)
    # And again, on the same port.
    _import(client, first)
    assert _served(port) == _digest(first[0])


def _csrf(c: TestClient) -> dict[str, str]:
    return {"csrf": csrf_from(c, PAGE)}


def test_uploads_and_a_restart(client: TestClient, tls_settings: Settings) -> None:
    cert, key = _issue()
    files = {"certificate_file": ("c.pem", _pem(cert)), "key_file": ("k.pem", _key(key))}
    assert "Certificate saved." in client.post(PAGE, data=_csrf(client), files=files).text
    with socket.create_server(("127.0.0.1", 0)) as s:  # the first one still has the other
        tls_settings.tls_port = s.getsockname()[1]
    with TestClient(create_app(tls_settings)) as again:
        assert _served(_tls(again).port) == _digest(cert)


def test_a_wrong_one_changes_nothing(client: TestClient) -> None:
    good = _issue()
    _import(client, good)
    r = _import(client, _issue(days=-1))
    assert r.status_code == 400 and "not today" in r.text
    r = _import(client, (_issue()[0], good[1]))
    assert r.status_code == 400 and "does not belong" in r.text
    assert _served(_tls(client).port) == _digest(good[0])


def test_sign_in_and_cookies(client: TestClient, browser: httpx.Client) -> None:
    _import(client, _issue())
    token = csrf_from(browser, "/login")  # type: ignore[arg-type]
    data = {"username": "admin", "password": ADMIN_PASSWORD, "csrf": token, "next": "/"}
    r = browser.post("/login", data=data)
    assert r.status_code == 303 and "; secure" in r.headers["set-cookie"].lower()
    assert "Dashboard" in browser.get("/").text
    # Plain HTTP still works next to it.
    assert "; secure" not in client.get("/").headers["set-cookie"].lower()


def test_send_people_on_to_https(client: TestClient, browser: httpx.Client) -> None:
    _import(client, _issue())
    r = client.post(PAGE + "/redirect", data=_csrf(client) | {"redirect": "on"})
    assert r.status_code == 400 and "over HTTPS first" in r.text
    login(browser, "admin", ADMIN_PASSWORD)  # type: ignore[arg-type]
    data = {"csrf": csrf_from(browser, PAGE), "redirect": "on"}  # type: ignore[arg-type]
    assert browser.post(PAGE + "/redirect", data=data).status_code == 303
    r = client.get("/hosts?q=a%20b", follow_redirects=False)
    port = _tls(client).port
    assert r.status_code == 308
    assert r.headers["location"] == f"https://127.0.0.1:{port}/hosts?q=a%20b"
    assert client.get("/api/health", follow_redirects=False).status_code == 200
    # A proxy that is trusted got it over https already.
    proxied = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.5"}
    client.portal.call(_save_proxies, client)  # type: ignore[union-attr]
    assert client.get("/login", headers=proxied, follow_redirects=False).status_code != 308
    # Without a certificate there is nowhere to go.
    assert browser.post(PAGE + "/delete", data=data).status_code == 303
    assert client.get("/login", follow_redirects=False).status_code != 308


def test_says_that_a_proxy_serves_https(client: TestClient) -> None:
    proxied = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.5"}
    already, untrusted = "You already use Majakka over HTTPS", "does not trust that proxy"
    assert already not in client.get(PAGE).text
    page = client.get(PAGE, headers=proxied).text
    assert already in page and untrusted in page
    client.portal.call(_save_proxies, client)  # type: ignore[union-attr]
    page = client.get(PAGE, headers=proxied | {"Host": "majakka.example.lan"}).text
    assert f"{already}</span>, at https://majakka.example.lan" in page and untrusted not in page


async def _save_proxies(c: TestClient) -> None:
    proxies = c.app.state.runtime.proxies  # type: ignore[attr-defined]
    proxies.trusts = lambda peer: True  # "testclient" is no address


# ------------------------------------------------------------------ files from .env
def test_files_from_the_environment(
    tls_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cert_file, key_file = tmp_path / "fullchain", tmp_path / "privkey"
    first, second = _issue(), _issue("renewed.example.lan")
    cert_file.write_bytes(_pem(first[0]))
    key_file.write_bytes(_key(first[1]))
    monkeypatch.setenv("MAJAKKA_TLS_CERT_FILE", str(cert_file))
    monkeypatch.setenv("MAJAKKA_TLS_KEY_FILE", str(key_file))
    found = Settings()
    assert found.tls_cert_file == str(cert_file)
    tls_settings.tls_cert_file, tls_settings.tls_key_file = found.tls_cert_file, found.tls_key_file
    with TestClient(create_app(tls_settings)) as c:
        tls = _tls(c)
        assert _served(tls.port) == _digest(first[0])
        # Half of a renewal: the old one stays.
        cert_file.write_bytes(_pem(second[0]))
        c.portal.call(tls.reload)  # type: ignore[union-attr]
        assert "does not belong" in tls.error and _served(tls.port) == _digest(first[0])
        key_file.write_bytes(_key(second[1]))
        c.portal.call(tls.reload)  # type: ignore[union-attr]
        assert tls.error == "" and _served(tls.port) == _digest(second[0])

        async def prepare() -> None:
            auth = c.app.state.runtime.auth  # type: ignore[attr-defined]
            await auth.create_local_user(
                "admin", ADMIN_PASSWORD, Role.ADMINISTRATOR, break_glass=True
            )
            await auth.complete_setup()

        c.portal.call(prepare)  # type: ignore[union-attr]
        login(c, "admin", ADMIN_PASSWORD)
        page = c.get(PAGE).text
        assert "cannot be changed here" in page and "settings-form" not in page
        r = c.post(PAGE, data={"csrf": csrf_from(c, "/"), "certificate": _pem(first[0]).decode()})
        assert r.status_code == 400
        r = c.post(PAGE + "/delete", data={"csrf": csrf_from(c, "/")})
        assert r.status_code == 400 and "change it there" in r.text


def test_starts_without_https_if_it_cannot(
    tls_settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls_settings.tls_cert_file = str(tmp_path / "missing")
    with TestClient(create_app(tls_settings)) as c:
        assert c.get("/api/health").status_code == 200
        assert "Cannot read" in _tls(c).error and not _tls(c).listening


def test_a_port_in_use(client: TestClient) -> None:
    with socket.create_server(("127.0.0.1", _tls(client).port)):
        r = _import(client, _issue())
        assert "cannot be used" in r.text and not _tls(client).listening


async def test_plain_http_reads_no_certificate_authorities(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[Any] = []

    class Client(httpx.AsyncClient):
        def __init__(self, **kw: Any) -> None:
            given.append(kw["verify"])
            super().__init__(**kw)

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    async with HttpsApi("127.0.0.1", 80, tls=False), HttpsApi("127.0.0.1", 443):
        plain, https = given
    assert isinstance(plain, ssl.SSLContext) and plain.cert_store_stats()["x509_ca"] == 0
    for context in (plain, https):  # should it ever be used, it still checks
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


async def test_sends_files_and_keeps_an_answer_as_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=b"PK\x03\x04\xff")

    class Client(httpx.AsyncClient):
        def __init__(self, **kw: Any) -> None:
            super().__init__(**kw, transport=httpx.MockTransport(answer))

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    async with HttpsApi("192.0.2.5", 443) as api:
        r = await api.request("POST", "/upload", files={"certificate": ("site.pem", b"data")})
    assert r.content == b"PK\x03\x04\xff"
    assert seen[0].headers["content-type"].startswith("multipart/form-data")
    assert b'name="certificate"; filename="site.pem"' in seen[0].read()
