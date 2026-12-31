"""Limits and checks that apply to every request."""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.secrets import load_master_key
from majakka.web import WEB_DIR
from majakka.web.request_checks import ANYONE, SIGNED_IN

CHANGE = "/api/plugins/apt/enabled"


def _chunks(size: int, read: list[int]) -> Iterator[bytes]:
    """A body that does not say how long it is."""
    for _ in range(size // 100_000):
        read.append(100_000)
        yield b"x" * 100_000


@pytest.mark.parametrize("path", ["/login", "/api/workflows", "/setup"])
def test_large_requests_are_refused_before_sign_in(setup_client: TestClient, path: str) -> None:
    form = {"content-type": "application/x-www-form-urlencoded"}
    kind = {"content-type": "application/json"} if path.startswith("/api") else form
    body = b"a=" + b"x" * (ANYONE + 1)
    r = setup_client.post(path, content=body, headers=kind, follow_redirects=False)
    assert r.status_code == 413
    r = setup_client.post(
        path, content=_chunks(ANYONE * 3, []), headers=kind, follow_redirects=False
    )
    assert r.status_code == 413


def test_uploads_need_sign_in_first(setup_client: TestClient) -> None:
    files = {"file": ("x.zip", b"x" * (ANYONE * 2))}
    r = setup_client.post("/plugins/import", files=files, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")


def test_pages_take_more_after_sign_in(client: TestClient) -> None:
    csrf = csrf_from(client, "/account")
    for size, status in ((ANYONE * 3, 303), (SIGNED_IN + 1, 413)):
        r = client.post(
            "/account/avatar",
            data={"csrf": csrf},
            files={"picture": ("x.png", b"x" * size)},
            follow_redirects=False,
        )
        assert r.status_code == status


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),  # a program
        ({"sec-fetch-site": "same-origin"}, 200),
        ({"sec-fetch-site": "none"}, 200),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"origin": "http://testserver"}, 200),
        ({"origin": "http://testserver:80"}, 200),
        ({"origin": "https://majakka.example.lan"}, 200),  # the saved address
        ({"origin": "http://testserver:8081"}, 403),
        ({"origin": "http://other.example.lan"}, 403),
        ({"origin": "null"}, 403),
        ({"origin": "http://[bad"}, 403),
    ],
)
def test_changes_from_other_sites_are_refused(
    client: TestClient, headers: dict[str, str], status: int
) -> None:
    client.app.state.runtime.auth.public_url = "https://majakka.example.lan"  # type: ignore[attr-defined]
    assert client.put(CHANGE, json={"enabled": True}, headers=headers).status_code == status
    assert client.get("/api/hosts", headers=headers).status_code == 200


def test_the_api_description_needs_sign_in(setup_client: TestClient) -> None:
    assert setup_client.get("/openapi.json").status_code == 401
    r = setup_client.get("/docs", follow_redirects=False)
    assert r.headers["location"].startswith("/login")
    assert setup_client.get("/redoc").status_code == 404


def test_the_api_page(reader_client: TestClient) -> None:
    r = reader_client.get("/docs")
    assert r.text.count("integrity=") == 2
    scripts = _policy(r.headers["content-security-policy"], "script-src")
    assert scripts == "script-src 'self' https://cdn.jsdelivr.net"


def _policy(value: str, name: str) -> str:
    return next(p for p in value.split("; ") if p.startswith(f"{name} "))


def test_pages_only_run_their_own_scripts(client: TestClient) -> None:
    for path in ("/", "/hosts", "/login"):
        sent = client.get(path).headers["content-security-policy"]
        assert _policy(sent, "script-src") == "script-src 'self'"


def test_templates_have_no_inline_scripts() -> None:
    for file in (WEB_DIR / "templates").rglob("*.html"):
        text = file.read_text(encoding="utf-8")
        assert not re.search(r"\son[a-z]+=[\"']", text, re.IGNORECASE), file.name
        for tag in re.findall(r"<script[^>]*>", text, re.IGNORECASE):
            assert "src=" in tag or "application/json" in tag, file.name


@pytest.mark.parametrize("limit", ["-1", "0"])
def test_a_limit_is_a_limit(client: TestClient, limit: str) -> None:
    assert client.get(f"/api/jobs?limit={limit}").status_code == 422


def test_the_generated_key_is_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MAJAKKA_SECRET_KEY", raising=False)
    key = load_master_key(tmp_path / "none", tmp_path)
    assert load_master_key(tmp_path / "none", tmp_path) == key
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / ".secret_key").stat().st_mode) == 0o600
