"""Settings > Organization: the default look, the logo, and where email notifications may go."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import READER_PASSWORD, csrf_from, login
from majakka.core.organization import MailDomains, check_domains, check_logo

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    b'<rect width="10" height="5"/></svg>'
)


def _org(client: TestClient) -> Any:
    return client.app.state.runtime.organization  # type: ignore[attr-defined]


def test_checks() -> None:
    assert check_domains(" Example.LAN, @lab.example.lan  example.lan,") == [
        "example.lan",
        "lab.example.lan",
    ]
    for wrong in ("", ",", "example", "exa mple.lan!", "-a.lan"):
        with pytest.raises(ValueError):
            check_domains(wrong)
    assert check_logo(SVG) == "image/svg+xml" and check_logo(PNG) == "image/png"
    for wrong in (b"<svg><script>x</script></svg>", b"GIF", b"\0" * 10):
        with pytest.raises(ValueError):
            check_logo(wrong)


def test_email_domains(client: TestClient) -> None:
    org = _org(client)
    assert org.email_allowed("a@anything.example") and org.allowed_text() == ""
    org.mail_mode = MailDomains.SERVED
    org._address = lambda: "https://majakka.example.lan:8443"
    assert org.served_domain == "example.lan"
    assert org.email_allowed("a@example.lan") and org.email_allowed("a@lab.example.lan")
    assert not org.email_allowed("a@lan") and not org.email_allowed("a@badexample.lan")
    for address, domain in (("http://example.lan", "example.lan"), ("http://192.0.2.7", "")):
        org._address = lambda a=address: a
        assert org.served_domain == domain
    assert not org.email_allowed("a@example.lan")  # no domain to serve on: none
    org.mail_mode, org.mail_domains = MailDomains.SPECIFIED, ["example.lan"]
    assert org.email_allowed("a@EXAMPLE.lan") and org.email_allowed("a@mail.example.lan")
    assert not org.email_allowed("a@badexample.lan") and not org.email_allowed("nobody")


def test_page_saves_the_choice(client: TestClient) -> None:
    page = client.get("/settings/organization").text
    assert 'name="mail_mode" value="any" checked' in page
    assert 'data-show-when=\'{"mail_mode": "specified"}\'' in page
    csrf = csrf_from(client, "/settings/organization")
    form = {"csrf": csrf, "default_mode": "dark", "default_accent": "#f5b841"}
    bad = client.post("/settings/organization", data={**form, "mail_mode": "specified"})
    assert bad.status_code == 400 and "at least one email domain" in bad.text
    client.post(
        "/settings/organization",
        data={**form, "mail_mode": "specified", "mail_domains": "example.lan, lab.example.lan"},
    )
    org = _org(client)
    assert (org.mail_mode, org.mail_domains) == ("specified", ["example.lan", "lab.example.lan"])
    # Another choice keeps the list, for later.
    client.post("/settings/organization", data={**form, "mail_mode": "any"})
    assert (org.mail_mode, org.mail_domains) == ("any", ["example.lan", "lab.example.lan"])
    client.post(
        "/settings/organization",
        data={**form, "mail_mode": "specified", "mail_domains": "example.lan"},
    )
    # Users can only enter an address there.
    refused = client.post("/account/profile", data={"csrf": csrf, "email": "me@elsewhere.lan"})
    assert refused.status_code == 400 and "example.lan" in refused.text
    ok = client.post("/account/profile", data={"csrf": csrf, "email": "me@example.lan"})
    assert ok.url.path == "/account/profile" and ok.status_code == 200


def test_logo(client: TestClient) -> None:
    csrf = csrf_from(client, "/settings/organization")
    assert 'class="org-logo"' not in client.get("/hosts").text
    files = {"file": ("logo.svg", SVG, "image/svg+xml")}
    saved = client.post("/settings/organization/logo", data={"csrf": csrf}, files=files)
    assert "Logo saved." in saved.text
    assert '<img class="org-logo" src="/org/logo?v=' in client.get("/hosts").text
    served = client.get("/org/logo")
    assert served.content == SVG and served.headers["content-type"] == "image/svg+xml"
    assert "sandbox" in served.headers["content-security-policy"]
    bad = {"file": ("x.svg", b"<svg onload='x'/>", "image/svg+xml")}
    assert (
        "cannot run scripts"
        in client.post("/settings/organization/logo", data={"csrf": csrf}, files=bad).text
    )
    login(client, "reader", READER_PASSWORD)
    assert client.get("/org/logo").status_code == 200  # everyone sees it
    assert client.get("/settings/organization").status_code == 403
    r = client.post(
        "/settings/organization/logo/delete", data={"csrf": csrf_from(client, "/hosts")}
    )
    assert r.status_code == 403
