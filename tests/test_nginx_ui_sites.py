"""Certificates and new sites of the Nginx UI plugin, against the same small server."""

from __future__ import annotations

import asyncio
import re
import threading
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.serialization import pkcs12
from fastapi.testclient import TestClient

from majakka.config import Settings
from majakka.core.plugins import CertificateError, SocketRefusedError
from majakka.core.transport.https import HttpsApi
from majakka.plugins.nginx_ui import certs, rules, sites
from test_https import _issue, _key, _pem
from test_nginx_ui import SHOP, FakeNginxUi, _panel, _plugin, _press, _run, web

__all__ = ["web"]
CA = _issue("Our CA", days=900)
LAB, LAB_KEY = _issue("*.example.lan", CA)
STAR = _pem(LAB) + _key(LAB_KEY)
RULE = "internal-or-auth.conf"


# ------------------------------------------------------------------ uploads
def test_reads_what_people_upload() -> None:
    der = LAB.public_bytes(ser.Encoding.DER)
    box = pkcs12.serialize_key_and_certificates(
        b"x", LAB_KEY, LAB, [CA[0]], ser.BestAvailableEncryption(b"open sesame")
    )
    for files, password in (
        ([STAR], ""),
        ([_key(LAB_KEY), _pem(CA[0]) + _pem(LAB)], ""),
        ([_pem(LAB), _key(LAB_KEY, "open sesame")], "open sesame"),
        ([der, _key(LAB_KEY)], ""),
        ([box], "open sesame"),
    ):
        pair = certs.read_upload(files, password)
        assert pair.names == ["*.example.lan"]
        assert pair.chain == _pem(LAB).decode()  # its own, and not the one browsers have
        key = ser.load_pem_private_key(pair.key.encode(), None)  # without its password
        assert key.public_key() == LAB_KEY.public_key() and "PRIVATE" not in repr(pair)
    assert not certs.read_upload([STAR]).signed
    assert certs.read_upload([STAR, _pem(CA[0])]).signed


def test_the_chain_is_put_in_order() -> None:
    middle = _issue("Middle", CA)
    leaf, key = _issue("www.example.com", middle)
    files = [_pem(CA[0]) + _pem(middle[0]), _pem(leaf), _key(key)]
    assert certs.read_upload(files).chain == (_pem(leaf) + _pem(middle[0])).decode()


@pytest.mark.parametrize(
    ("files", "password", "why"),
    [
        ([_pem(LAB)], "", "no private key"),
        ([_key(LAB_KEY)], "", "no certificate"),
        ([_pem(LAB), _key(CA[1])], "", "does not belong"),
        ([_pem(LAB), _key(LAB_KEY, "open sesame")], "", "has a password"),
        ([_pem(LAB), _key(LAB_KEY, "open sesame")], "wrong", "is wrong"),
        ([b"\x00rubbish"], "", "no certificate or key"),
        ([b"x" * 300_000], "", "too large"),
    ],
)
def test_uploads_that_are_refused(files: list[bytes], password: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        certs.read_upload(files, password)
    old, key = _issue(days=-1)
    with pytest.raises(ValueError, match="ended"):
        certs.read_upload([_pem(old), _key(key)])


def test_names_that_a_certificate_is_for() -> None:
    have = ["*.example.lan", "www.example.com"]
    names = ["a.example.lan", "a.b.example.lan", "example.lan", "WWW.example.com", "*.example.lan"]
    assert certs.uncovered(have, names) == ["a.b.example.lan", "example.lan"]
    assert certs.same_file("/etc/nginx/ssl/a/x.cer", "ssl/a/x.cer")
    assert not certs.same_file("/etc/nginx/ssl/a/x.cer", "a/ssl/x.cer")


# ------------------------------------------------------------------ certificates
def test_lists_certificates_and_the_sites_that_use_them(
    client: TestClient, web: FakeNginxUi
) -> None:
    text = SHOP.replace("ssl;", "ssl;\n    ssl_certificate ssl/1/fullchain.cer;")
    web.files[0]["sites-available/shop"] = text
    web.cert(name="Lab wildcard")  # Nginx UI does not say that shop uses it
    web.cert(name="Forgotten")
    web.cert(name="A stream", used_by=[{"kind": "stream", "name": "mail", "status": "enabled"}])
    web.cert(name="wiki", auto_cert=1, used_by=[{"kind": "site", "name": "wiki"}])
    web.cert(name="Old", certificate_info={"not_after": "2020-01-01T00:00:00Z"})
    assert _run(client, "list").ok
    page = _panel(client, "certificates")
    rows = {
        n: next(r for r in page.split("<tr") if f">{n}</a>" in r)
        for n in ("Lab wildcard", "Forgotten", "A stream", "wiki", "Old")
    }
    assert "2099" in rows["Lab wildcard"] and "*.example.lan" in rows["Lab wildcard"]
    assert ">shop<" in rows["Lab wildcard"] and "No site" not in rows["Lab wildcard"]
    assert "No site" in rows["Forgotten"] and "M12 4l9 16H3z" in rows["Forgotten"]
    assert "mail (stream)" in rows["A stream"] and "No site" not in rows["A stream"]
    assert "Encrypt" in rows["wiki"] and ">wiki<" in rows["wiki"]
    assert "Ended" in rows["Old"]
    only = _panel(client, "certificates", certs="unused")
    assert ">Forgotten</a>" in only and ">wiki</a>" not in only
    # An older Nginx UI does not say what uses them: that is no reason to warn, or to delete.
    del web.certs[0][2]["renewal_method"]
    assert _run(client, "list").ok
    row = next(r for r in _panel(client, "certificates").split("<tr") if ">Forgotten</a>" in r)
    assert "No site" not in row and "Not known" in row
    said = _press(client, "certificates", "delete_certificate", certificate="main/2")
    assert not said["ok"] and 2 in web.certs[0]


def test_adds_replaces_renames_and_deletes_one(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    assert not _press(client, "add_certificate", "add_certificate", cert_name="Lab")["ok"]
    both = {"cert_name": "Lab wildcard", "on_0": "true", "on_7": "true"}
    said = _press(client, "add_certificate", "add_certificate", [STAR], **both)
    assert said["ok"] and "who signed it" in said["toast"]["message"]
    for node in (0, 7):
        assert "PRIVATE KEY" in web.files[node]["ssl/lab-wildcard/private.key"]
    said = _press(client, "add_certificate", "add_certificate", [STAR], **both)
    assert not said["ok"] and "already" in said["toast"]["message"]
    page = _panel(client, "certificate", certificate="main/1")
    assert "Also on edge" in page and "PRIVATE" not in page

    # shop uses it, for a name that the next one is not for.
    lan = SHOP.replace("shop.example.com", "shop.example.lan")
    line = "ssl;\n    ssl_certificate /etc/nginx/ssl/lab-wildcard/fullchain.cer;"
    web.files[0]["sites-available/shop"] = lan.replace("ssl;", line)
    assert _run(client, "list").ok
    other, key = _issue("other.example.lan", CA)
    files = [_pem(other), _key(key), _pem(CA[0])]
    where = {"certificate": "main/1"}
    asked = _press(client, "certificate", "replace_certificate", files, **where)
    assert "shop.example.lan" in asked["ask"]["text"]
    more = where | {"on_7": "true", "confirmed": "true"}
    assert _press(client, "certificate", "replace_certificate", files, **more)["ok"]
    for node in (0, 7):
        assert web.files[node]["ssl/lab-wildcard/fullchain.cer"] == _pem(other).decode()
    assert [p for _, p, _ in web.asked].count("/api/nginx/reload") == 2

    assert not _press(client, "certificates", "delete_certificate", **where)["ok"]
    assert _press(client, "certificate", "rename_certificate", cert_name="Lab 2", **where)["ok"]
    assert web.certs[0][1]["name"] == "Lab 2"
    web.files[0]["sites-available/shop"] = SHOP
    assert _press(client, "certificates", "delete_certificate", **where)["ok"]
    assert not web.certs[0]


def test_no_trace_of_a_certificate_that_could_not_be_written(
    client: TestClient, web: FakeNginxUi
) -> None:
    assert _run(client, "list").ok
    web.refuse = "disk full"
    given = {"cert_name": "Lab", "on_0": "true"}
    said = _press(client, "add_certificate", "add_certificate", [STAR], **given)
    assert not said["ok"] and "disk full" in said["toast"]["message"] and not web.certs[0]


def test_one_that_renews_itself_is_not_replaced(client: TestClient, web: FakeNginxUi) -> None:
    web.cert(auto_cert=1, challenge_method="http01", state="failed", last_error="no answer")
    assert _run(client, "list").ok
    page = _panel(client, "certificate", certificate="main/1")
    assert "no answer" in page and 'type="file"' not in page
    where = {"certificate": "main/1"}
    assert not _press(client, "certificate", "replace_certificate", [STAR], **where)["ok"]


# ------------------------------------------------------------------ the text of a site
GIVEN = {"domains": "app.example.com", "upstream": "192.0.2.10:8080", "rule": RULE}


@pytest.mark.parametrize(
    ("more", "why"),
    [
        ({"domains": "bad_name; return 200"}, "not a name"),
        ({"domains": ""}, "at least one"),
        ({"name": "../x"}, "has a name"),
        ({"upstream": "http://192.0.2.1/path"}, "path"),
        ({"upstream": "http://a;b"}, "not a name|Enter where"),
        ({"kind": "files", "root": "/etc/nginx"}, "system"),
        ({"kind": "files", "root": "/srv/a b"}, "full path"),
        ({"kind": "redirect", "target": "https://app.example.com/x"}, "itself"),
        ({"kind": "redirect", "target": "https://a.example.com/$x;"}, "where visitors go"),
        ({"max_body": "1g"}, "number"),
        ({"kind": "x"}, "Choose"),
    ],
)
def test_sites_that_are_refused(more: dict[str, str], why: str) -> None:
    with pytest.raises(ValueError, match=why):
        sites.check(GIVEN | more)


def test_a_site_gets_https_and_keeps_its_rule() -> None:
    rule = rules.Rule(kind="any", file="/etc/nginx/.htpasswd")
    plain = sites.render(sites.check(GIVEN), ["80", "[::]:80"], rule, 9180)
    text = sites.secure(plain, "/c.cer", "/k.key", True)
    http, https = [p for p in rules.parts(text, [RULE]) if "." not in p.at]
    assert http.redirect and not http.rule and https.rule == RULE
    assert https.listen == "443 ssl, [::]:443 ssl" and https.certificates == ["/c.cer"]
    assert text.count("allow all;") == 2  # Let's Encrypt gets in at both
    # Another certificate only replaces the paths.
    other = sites.secure(text, "/d.cer", "/d.key", True)
    assert other == text.replace("/c.cer", "/d.cer").replace("/k.key", "/d.key")
    # Without sending visitors on, HTTP stays as it was.
    assert sites.secure(plain, "/c.cer", "/k.key", False).startswith(plain.rstrip())
    with pytest.raises(ValueError, match="port 8080"):
        sites.secure(plain.replace("listen 80;", "listen 8080;"), "/c", "/k", True)


def test_lets_encrypt_gets_an_answer() -> None:
    text = (
        "server {\n    listen 80;\n    server_name a.example.com;\n    return 301 https://b;\n}\n"
    )
    new = sites.with_challenge(text, 9180)
    assert sites.challenged(new) and not sites.challenged(text)
    assert "location / {\n        return 301 https://b;\n    }" in new
    assert sites.with_challenge(new, 9180) == new
    limited = text.replace("return 301 https://b;", "deny 192.0.2.1;")
    assert "allow all; # access-gate:acme" in sites.with_challenge(limited, 9180)
    with pytest.raises(ValueError, match="before Let's Encrypt"):
        sites.with_challenge(text.replace("return", "if ($a) { return 1; } return"), 9180)


# ------------------------------------------------------------------ adding a site
def _steps(client: TestClient, **given: str) -> dict[str, str]:
    """Through the steps, as the browser does: each sends on what the last one gave."""
    view: dict[str, str] = {"server": "main", "step": "0"}
    for names in (("domains", "name", "kind", "upstream", "target"), ("rule", "max_body")):
        said = _press(
            client, "add_site", "next", **view, **{k: v for k, v in given.items() if k in names}
        )
        assert said["ok"], said
        view = said["view"]
        assert "could not be loaded" not in _panel(client, "add_site", **view)
    return view


def test_adds_a_site_with_the_wildcard_certificate(client: TestClient, web: FakeNginxUi) -> None:
    web.cert(name="Lab wildcard")
    assert _run(client, "list").ok
    view = _steps(client, domains="app.example.lan", upstream="192.0.2.10:8080", rule=RULE)
    page = _panel(client, "add_site", **view)
    assert (
        "Lab wildcard, until 2099-01-02" in page and "is not supported on internal domains" in page
    )
    assert "Encrypt, on port 80" not in page  # Let's Encrypt cannot
    said = _press(client, "add_site", "add_site", **view, https="have:1", redirect="true")
    assert said["ok"] and "site=main%2Fapp.example.lan" in said["href"]
    text = web.files[0]["sites-available/app.example.lan"]
    assert "ssl_certificate /etc/nginx/ssl/1/fullchain.cer;" in text and "acme" not in text
    assert web.status["app.example.lan"] == "enabled" and "return 301 https://$host" in text
    assert "HTTPS" in _panel(client, "site", site="main/app.example.lan")
    page = _panel(client, "certificates")
    assert ">app.example.lan<" in page and "No site" not in page
    # Its name is taken now.
    said = _press(client, "add_site", "next", **view)
    assert not said["ok"]


def test_websockets_and_the_redirect_can_be_turned_off(
    client: TestClient, web: FakeNginxUi
) -> None:
    assert _run(client, "list").ok
    given = {"server": "main", "domains": "app.example.lan", "upstream": "192.0.2.10:8080"}
    page = _panel(client, "add_site", **given, step="1")
    pair = re.findall(r'<input type="radio"[^>]*data-field="websockets"[^>]*>', page)
    assert ["checked" in x for x in pair] == [True, False]
    assert page.index('value="false"') < page.index('data-action="next"')
    for on in ("true", "false"):
        said = _press(client, "add_site", "next", **given, step="1", websockets=on)
        assert said["view"]["websockets"] == on
    back = _panel(client, "add_site", **(said["view"] | {"step": "1"}))
    assert re.search(r'value="false" data-field="websockets" checked', back)
    web.cert()
    assert _run(client, "list").ok
    page = _panel(client, "add_site", **said["view"])
    assert page.index('value="false" data-field="redirect"') < page.index('data-action="add_site"')
    given = said["view"] | {"https": "have:1", "redirect": "false"}
    assert _press(client, "add_site", "add_site", **given)["ok"]
    text = web.files[0]["sites-available/app.example.lan"]
    assert "Upgrade" not in text and "443 ssl" in text and "return 301" not in text


def test_offers_my_own_certificate_for_names_that_it_is_not_for(
    client: TestClient, web: FakeNginxUi
) -> None:
    web.cert(name="Lab wildcard")
    web.cert(name="Another site", auto_cert=1, challenge_method="http01")
    assert _run(client, "list").ok
    view = _steps(client, domains="app.example.org", upstream="192.0.2.10:8080")
    page = _panel(client, "add_site", **view)
    assert "Lab wildcard, until 2099-01-02 (not for these names)" in page
    assert "Another site" not in page
    assert re.search(r'value="dns:3" selected', page)  # what works comes first
    given = view | {"https": "have:1", "redirect": "true"}
    asked = _press(client, "add_site", "add_site", **given)
    assert "not for app.example.org" in asked["ask"]["text"] and "app.example.org" not in web.status
    assert _press(client, "add_site", "add_site", **given, confirmed="true")["ok"]
    assert "ssl/1/fullchain.cer" in web.files[0]["sites-available/app.example.org"]
    # The same on the page of a site that is there.
    where = {"site": "main/wiki", "https": "have:1", "redirect": "true"}
    assert "Use it anyway" in _press(client, "site", "secure", **where)["ask"]["text"]
    assert _press(client, "site", "secure", **where, confirmed="true")["ok"]
    assert "ssl/1/fullchain.cer" in web.files[0]["sites-available/wiki"]
    assert 'value="have:1" selected' in _panel(client, "site", site="main/wiki")


def test_shows_the_steps_that_are_done(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    assert "Step 2 of 3" not in _panel(client, "add_site")
    view = _steps(client, domains="app.example.org", upstream="192.0.2.10:8080", rule=RULE)
    page = _panel(client, "add_site", **view)
    assert "✓ Step 1 of 3: Site" in page
    for label, text in {
        "Where it runs": "192.0.2.10:8080",
        "Name of the site in Nginx UI": "app.example.org",
        "Who gets in": "internal-or-auth",
        "Largest upload in MB": "What nginx allows",
        "Websockets": "Enabled",
    }.items():
        assert f'<span class="help">{label}:</span> {text}</p>' in page, label
    assert "Folder:" not in page
    assert 'data-field="domains"' not in page and 'data-field="https"' in page
    back = _press(client, "add_site", "back", **view)["view"]
    page = _panel(client, "add_site", **back)
    assert "Step 3 of 3" not in page and 'data-field="rule"' in page
    # Each type has other fields.
    for kind, more in (
        ("files", {"root": "/var/www/app"}),
        ("redirect", {"target": "https://www.example.com"}),
    ):
        given = {"domains": "app.example.org", "kind": kind, "step": "2"} | more
        page = _panel(client, "add_site", **given)
        assert next(iter(more.values())) in page and "Where it runs" not in page


def test_adds_a_site_with_an_uploaded_certificate(
    client: TestClient, web: FakeNginxUi, settings: Settings
) -> None:
    assert _run(client, "list").ok
    view = _steps(client, domains="app.example.lan", upstream="192.0.2.10:8080")
    given = view | {"https": "upload", "cert_name": "Lab", "redirect": "true"}
    assert "Choose the files" in _press(client, "add_site", "add_site", **given)["toast"]["message"]
    other, key = _issue("other.example.lan", CA)
    said = _press(client, "add_site", "add_site", [_pem(other), _key(key)], **given)
    assert not said["ok"] and "is not for app.example.lan" in said["toast"]["message"]
    assert not web.certs[0]
    assert _press(client, "add_site", "add_site", [STAR], **given)["ok"]
    assert "ssl/lab/fullchain.cer" in web.files[0]["sites-available/app.example.lan"]
    # Nothing of the key is kept.
    body = b"".join(_key(LAB_KEY).splitlines()[1:-1])[:40]
    kept = [f for f in settings.data_dir.rglob("*") if f.is_file()]
    assert kept and not any(b"PRIVATE KEY" in d or body in d for d in map(Path.read_bytes, kept))


def test_gets_a_certificate_for_a_new_site(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    view = _steps(client, domains="app.example.com", upstream="192.0.2.10:8080", rule=RULE)
    assert "Encrypt, on port 80" in _panel(client, "add_site", **view)
    assert _press(client, "add_site", "add_site", **view, https="http", redirect="true")["ok"]
    order = web.ordered[0]
    assert order["challenge_method"] == "http01" and order["server_name"] == ["app.example.com"]
    text = web.files[0]["sites-available/app.example.com"]
    assert "app.example.com_2048/fullchain.cer" in text and text.count("proxy_pass http://127") == 2
    assert text.index("return 301 https://$host") < text.index("listen 443 ssl")
    # With a DNS record it has HTTPS from the start.
    view = _steps(client, domains="*.example.org", upstream="192.0.2.10:8080")
    page = _panel(client, "add_site", **view)
    assert "Our DNS" in page and "Encrypt, on port 80" not in page
    web.asked.clear()
    assert _press(client, "add_site", "add_site", **view, https="dns:3", redirect="true")["ok"]
    assert web.ordered[1]["dns_credential_id"] == 3 and web.ordered[1]["site"] == "example.org"
    made = [b["content"] for m, p, b in web.asked if (m, p) == ("POST", "/api/sites/example.org")]
    assert len(made) == 1 and "listen 443 ssl;" in made[0] and "acme" not in made[0]


def test_a_site_without_a_certificate_stays_and_can_try_again(
    client: TestClient, web: FakeNginxUi
) -> None:
    assert _run(client, "list").ok
    view = _steps(client, domains="app.example.com", upstream="192.0.2.10:8080")
    web.issues = "Port %{x} is closed"
    assert _press(client, "add_site", "add_site", **view, https="http", redirect="true")["ok"]
    assert web.status["app.example.com"] == "enabled"
    where = {"site": "main/app.example.com"}
    page = _panel(client, "site", **where)
    assert "only with HTTP" in page and "Look at port 80" in page and "Turn on HTTPS" in page
    web.issues = ""
    assert _press(client, "site", "secure", **where, https="http", redirect="true")["ok"]
    assert "listen 443 ssl;" in web.files[0]["sites-available/app.example.com"]
    page = _panel(client, "site", **where)
    assert "only with HTTP" not in page and "Use this certificate" in page


def test_a_site_that_nginx_refuses_is_gone(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    view = _steps(client, domains="app.example.com", upstream="nowhere:80", max_body="50")
    web.refuse = "host not found in upstream"
    _press(client, "add_site", "add_site", **view, https="")
    assert "app.example.com" not in web.status
    page = _panel(client, "site", site="main/app.example.com")
    assert "host not found" in page and "Back to the form" in page
    said = _press(client, "site", "try_again", site="main/app.example.com")
    assert said["href"].endswith("retry=main%2Fapp.example.com")
    again = _panel(client, "add_site", retry="main/app.example.com")
    assert "Step 3 of 3: HTTPS" in again and "nowhere" in again


def test_what_cannot_be_added(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    base = {"server": "main", "step": "0", "upstream": "192.0.2.10:8080"}
    for more, why in (
        ({"domains": "wiki.example.com"}, "of the site wiki already"),
        ({"domains": "x.example.com", "name": "Shop"}, "a site Shop already"),
        ({"domains": "x.example.com", "server": "gone"}, "server that is there"),
        ({"domains": "x.example.com", "rule": "nope"}, "rule that is there"),
    ):
        said = _press(client, "add_site", "next", **(base | more))
        assert not said["ok"] and why in said["toast"]["message"], said
    for https in ("have:9", "dns:9", "x"):
        given = base | {"domains": "x.example.com", "https": https}
        assert not _press(client, "add_site", "add_site", **given)["ok"]
    given = base | {"domains": "x.example.lan", "https": "http"}
    assert "internal domains" in _press(client, "add_site", "add_site", **given)["toast"]["message"]
    assert set(web.status) == {"shop", "wiki", "old"}


# ------------------------------------------------------------------ HTTPS for a site that is there
def test_puts_a_site_back_if_there_is_no_certificate(client: TestClient, web: FakeNginxUi) -> None:
    assert _run(client, "list").ok
    before = web.files[0]["sites-available/wiki"]
    web.issues = "refused"
    given = {"site": "main/wiki", "https": "http", "redirect": "true"}
    _press(client, "site", "secure", **given)
    saved = [b["content"] for m, p, b in web.asked if (m, p) == ("POST", "/api/sites/wiki")]
    assert "allow all; # access-gate:acme" in saved[0]  # it has a rule
    assert web.files[0]["sites-available/wiki"] == before
    assert "refused" in _panel(client, "site", site="main/wiki")
    web.issues = ""
    _press(client, "site", "secure", **given)
    text = web.files[0]["sites-available/wiki"]
    assert "wiki_2048/fullchain.cer" in text and text.count("internal-or-auth") == 1


# ------------------------------------------------------------------ the WebSocket of the plugin API
def test_a_websocket_with_the_headers_of_the_api(web: FakeNginxUi) -> None:
    port = int(web.url.rpartition(":")[2])

    async def talk(token: str) -> list[str]:
        headers = {"Authorization": f"Bearer {token}"}
        async with (
            HttpsApi("127.0.0.1", port, headers=headers, tls=False) as http,
            http.open_socket("/api/domain/x/cert") as socket,
        ):
            await socket.send('{"server_name": ["x"], "challenge_method": "http01"}')
            return [m async for m in socket]

    assert len(asyncio.run(talk("write-token"))) == 2
    with pytest.raises(SocketRefusedError) as refused:
        asyncio.run(talk("other"))
    assert refused.value.status == 403


def test_a_websocket_does_not_follow_a_redirect_and_checks_the_certificate(tmp_path: Any) -> None:
    import http.server
    import ssl

    hits: list[str] = []

    class Away(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_: Any) -> None: ...

    cert, key = _issue("127.0.0.1")
    (tmp_path / "both").write_bytes(_pem(cert) + _key(key))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "both")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Away)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    async def talk(trusted: bytes) -> None:
        async with (
            HttpsApi("127.0.0.1", server.server_port, certificate=trusted.decode()) as http_,
            http_.open_socket("/a"),
        ):
            pass

    try:
        with pytest.raises(SocketRefusedError) as refused:
            asyncio.run(talk(_pem(cert)))
        assert refused.value.status == 302 and hits == ["/a"]
        with pytest.raises(CertificateError):
            asyncio.run(talk(_pem(_issue("127.0.0.1")[0])))
        assert hits == ["/a"]
    finally:
        server.shutdown()
        server.server_close()


def test_a_certificate_is_for_the_name_of_its_subject_too(
    client: TestClient, web: FakeNginxUi
) -> None:
    """Nginx UI does not repeat that one in the list of the others."""
    info = {
        "subject_name": "*.example.lan",
        "subject_alt_names": ["*.example.dmz", "*.example.iot"],
        "not_after": "2099-01-02T03:04:05Z",
    }
    web.cert(name="Three", certificate_info=info)
    web.cert(name="Words", certificate_info=info | {"subject_name": "Our web server"})
    assert _run(client, "list").ok
    three, words = (
        next(c for c in _plugin(client)._last.certificates if c.name == n)
        for n in ("Three", "Words")
    )
    assert three.names == ["*.example.lan", "*.example.dmz", "*.example.iot"]
    assert three.covers(["test.example.lan", "a.example.iot"])
    assert words.names == ["*.example.dmz", "*.example.iot"]
