"""The settings of the signed-in user: profile, picture, look and what Majakka keeps about them."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, login
from majakka.core.auth.models import Principal, Role
from majakka.core.profiles import check_avatar, check_email
from majakka.core.system import NUMBER_FORMATS
from majakka.web import templates

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
SSO = Principal(
    username="alice",
    display_name="Alice Example",
    email="alice@example.lan",
    role=Role.READ_ONLY,
    provider="oidc:1",
    provider_name="Example SSO",
)


def _rt(client: TestClient) -> Any:
    return client.app.state.runtime  # type: ignore[attr-defined]


def _call(client: TestClient, fn: Any, *args: Any) -> Any:
    return client.portal.call(fn, *args)  # type: ignore[union-attr]


def test_checks() -> None:
    assert check_email(" a@b.example.lan ") == "a@b.example.lan" and check_email("") == ""
    for wrong in ("a", "a@b", "a b@c.lan", "a@@b.lan"):
        with pytest.raises(ValueError):
            check_email(wrong)
    assert check_avatar(PNG) == "image/png"
    assert check_avatar(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"
    for wrong in (b"", b"<svg onload=x>", b"\x89PNG" + b"\0" * 600_000):
        with pytest.raises(ValueError):
            check_avatar(wrong)


def test_sidebar_name_opens_the_user_settings(reader_client: TestClient) -> None:
    page = reader_client.get("/hosts").text
    assert 'class="who-link" href="/account"' in page
    mine = reader_client.get("/account")
    assert mine.url.path == "/account/profile" and "<h1>User settings</h1>" in mine.text
    menu = mine.text.split('class="settings-nav"')[1].split("</nav>")[0]
    for path in ("/account/profile", "/account/personalization", "/account/data"):
        assert f'href="{path}"' in menu
    assert 'aria-current="page"' in mine.text.split('class="who-link"')[1].split(">")[0]


def test_profile_overrides_what_sign_in_tells(reader_client: TestClient) -> None:
    client = reader_client
    csrf = csrf_from(client, "/account/profile")
    bad = client.post("/account/profile", data={"csrf": csrf, "email": "nope"})
    assert bad.status_code == 400 and "Enter an email address" in bad.text
    form = {"csrf": csrf, "display_name": "  Rita  Reader ", "email": "rita@example.lan"}
    assert client.post("/account/profile", data=form).url.path == "/account/profile"
    page = client.get("/hosts").text
    assert ">Rita Reader</span>" in page and 'data-short="Rita"' in page
    assert 'value="rita@example.lan"' in client.get("/account/profile").text
    # Empty: what sign-in tells again.
    client.post("/account/profile", data={"csrf": csrf, "display_name": "", "email": ""})
    assert "Rita Reader" not in client.get("/hosts").text
    audit = _call(client, _rt(client).audit.entries)
    edits = [e for e in audit if e.action == "account.edit"]
    assert edits and all("rita@" not in str(e.detail) + str(e.subject) for e in edits)


def test_learned_at_sign_in_and_kept_only_if_wanted(client: TestClient) -> None:
    profiles = _rt(client).profiles
    _call(client, profiles.learn, SSO)
    learned = _call(client, profiles.learned, SSO.key)
    assert learned["email"] == "alice@example.lan" and learned["display_name"] == "Alice Example"
    mine = _call(client, profiles.of, SSO)
    assert (mine.name, mine.email) == ("Alice Example", "alice@example.lan")
    # The user's own value wins, and turning keeping off forgets what was learned.
    _call(client, profiles.save, SSO, "Al", "", False)
    mine = _call(client, profiles.of, SSO)
    assert (mine.name, mine.email) == ("Al", "alice@example.lan")  # the email: from the session
    assert _call(client, profiles.learned, SSO.key) == {}
    _call(client, profiles.learn, SSO)
    assert _call(client, profiles.learned, SSO.key) == {}
    # Deleting everything keeps that choice, or the next sign-in would learn again.
    _call(client, profiles.forget, SSO.key)
    _call(client, profiles.learn, SSO)
    assert _call(client, profiles.learned, SSO.key) == {}
    assert not _call(client, profiles.of, SSO).keep_learned


def test_local_sign_in_learns_nothing_new(client: TestClient) -> None:
    # A local account tells no email, and its name is its username: nothing is kept.
    assert _call(client, _rt(client).profiles.stored, "local/admin") == []


def test_avatar(client: TestClient) -> None:
    csrf = csrf_from(client, "/account/profile")
    assert client.get("/account/avatar").status_code == 404
    wrong = client.post(
        "/account/avatar",
        data={"csrf": csrf},
        files={"file": ("x.svg", b"<svg/>", "image/svg+xml")},
    )
    assert "Upload a PNG" in wrong.text
    saved = client.post(
        "/account/avatar", data={"csrf": csrf}, files={"file": ("me.png", PNG, "image/png")}
    )
    assert saved.status_code == 200 and "Picture saved." in saved.text
    assert '<img class="avatar" src="/account/avatar?v=' in client.get("/hosts").text
    served = client.get("/account/avatar")
    assert served.content == PNG and served.headers["content-type"] == "image/png"
    assert served.headers["x-content-type-options"] == "nosniff"
    # Each user sees their own only.
    login(client, "reader", READER_PASSWORD)
    assert client.get("/account/avatar").status_code == 404
    login(client, "admin", ADMIN_PASSWORD)
    csrf = csrf_from(client, "/account/profile")
    client.post("/account/avatar/delete", data={"csrf": csrf})
    assert client.get("/account/avatar").status_code == 404


def test_data_lists_and_forgets(client: TestClient) -> None:
    csrf = csrf_from(client, "/account/data")
    assert "Nothing." in client.get("/account/data").text
    client.post("/account/profile", data={"csrf": csrf, "email": "admin@example.lan"})
    client.post(
        "/account/personalization", data={"csrf": csrf, "mode": "light", "accent": "#4c8dff"}
    )
    files = {"file": ("me.png", PNG, "image/png")}
    client.post("/account/avatar", data={"csrf": csrf}, files=files)
    page = client.get("/account/data").text
    for label in ("Your profile", "Your picture", "Your look"):
        assert label in page
    assert "admin@example.lan" in page
    client.post("/account/data/look/delete", data={"csrf": csrf})
    page = client.get("/account/data").text
    assert "Your look" not in page and "Your profile" in page
    assert client.post("/account/data/nope/delete", data={"csrf": csrf}).status_code == 404
    client.post("/account/data/delete", data={"csrf": csrf})
    assert "Nothing." in client.get("/account/data").text
    assert client.get("/account/avatar").status_code == 404
    audit = _call(client, _rt(client).audit.entries)
    assert any(e.action == "account.forget" and e.subject == "everything" for e in audit)


def test_date_and_time_format(client: TestClient) -> None:
    page = "/account/personalization"
    assert 'data-date-format="iso" data-clock="24"' in client.get("/hosts").text
    csrf, look = csrf_from(client, page), _rt(client).system.default_look
    form = {"csrf": csrf, "mode": look.mode, "accent": look.accent}
    saved = client.post(page, data={**form, "date_format": "dots", "clock": "12"})
    assert 'value="dots" selected' in saved.text and 'value="12" selected' in saved.text
    assert 'data-date-format="dots" data-clock="12"' in client.get("/hosts").text
    assert "Use the default look" not in saved.text  # the look still follows the default
    for wrong in ({"date_format": "nope"}, {"clock": "13"}):
        assert client.post(page, data={**form, **wrong}).status_code == 400
    # Each user has their own.
    login(client, "reader", READER_PASSWORD)
    assert 'data-date-format="iso" data-clock="24"' in client.get("/hosts").text
    login(client, "admin", ADMIN_PASSWORD)
    csrf = csrf_from(client, "/account/data")
    assert "Your formats" in client.get("/account/data").text
    client.post("/account/data/times/delete", data={"csrf": csrf})
    assert "Nothing." in client.get("/account/data").text
    assert 'data-date-format="iso" data-clock="24"' in client.get("/hosts").text


def test_number_format(client: TestClient) -> None:
    page = "/account/personalization"
    assert 'data-group="," data-decimal="."' in client.get("/hosts").text
    csrf, look = csrf_from(client, page), _rt(client).system.default_look
    form = {"csrf": csrf, "mode": look.mode, "accent": look.accent}
    saved = client.post(page, data={**form, "number_format": "dot"})
    assert '<option value="dot" selected>1.234.567,89</option>' in saved.text
    assert 'data-group="." data-decimal=","' in client.get("/hosts").text
    assert re.search(r"[0-9],[0-9] [kKM]i?B", client.get("/logs").text)  # the sizes on disk
    assert client.post(page, data={**form, "number_format": "nope"}).status_code == 400
    # A form without it, such as an older page that is still open, keeps it.
    assert '<option value="dot" selected>' in client.post(page, data=form).text
    login(client, "reader", READER_PASSWORD)
    assert 'data-group="," data-decimal="."' in client.get("/hosts").text
    login(client, "admin", ADMIN_PASSWORD)
    csrf = csrf_from(client, "/account/data")
    assert "Your formats" in client.get("/account/data").text
    client.post("/account/data/times/delete", data={"csrf": csrf})
    assert "Nothing." in client.get("/account/data").text
    assert 'data-group="," data-decimal="."' in client.get("/hosts").text


def test_numbers_as_the_user_reads_them() -> None:
    def show(expression: str, name: str) -> str:
        template = templates.env.from_string("{{ " + expression + " }}")
        return template.render(numbers=NUMBER_FORMATS[name])

    written = {name: show("1234567.5 | number", name) for name in NUMBER_FORMATS}
    assert written == {
        "comma": "1,234,567.5",
        "dot": "1.234.567,5",
        "space": "1\u202f234\u202f567,5",
        "apostrophe": "1\u2019234\u2019567.5",
        "none": "1234567.5",
    }
    assert show("8080 | number(group=false)", "dot") == "8080"  # a port
    assert show("9.5 | number(group=false)", "dot") == "9,5"
    assert show("'1.2.3' | number", "dot") == "1.2.3"  # text, such as a version
    assert show("1536 | size", "dot") == "1,5 KiB"
    assert templates.env.from_string("{{ 1234 | number }}").render() == "1,234"
