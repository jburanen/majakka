"""The logos of operating systems."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter, ValidationError

from majakka.core import os_logos
from majakka.core.os_logos import logo_for
from majakka.core.plugins import OSTypeSpec
from majakka.core.plugins.icons import Logo

FILES = sorted(p.stem for p in Path(os_logos.__file__).parent.glob("*.svg"))


def test_every_logo_is_used_and_safe() -> None:
    assert FILES == sorted(set(os_logos._LOGOS.values()))
    for name in os_logos._LOGOS:
        TypeAdapter(Logo).validate_python(logo_for(name))


@pytest.mark.parametrize(
    ("os", "file"),
    [
        ("Windows Server 2025", "windows"),
        ("Windows 11 26H2", "windows"),
        ("Ubuntu 24.04", "ubuntu"),
        ("Red Hat Enterprise Linux 9.4", "redhat"),
        ("openSUSE Leap 15.6", "opensuse"),
        ("SLES 15.6", "suse"),
        ("Linux Mint 22", "linuxmint"),
        ("Linux", "linux"),
    ],
)
def test_logo_by_name(os: str, file: str) -> None:
    assert logo_for(os) == os_logos._read(file) != ""


def test_logo_of_an_os_type(client: TestClient) -> None:
    types = client.app.state.runtime.inventory.os_types  # type: ignore[attr-defined]
    assert "#E57000" in types.logo("proxmox", "Proxmox VE 9.1.2") and not logo_for("Proxmox VE")
    assert types.logo("linux", "Something 1") == logo_for("Linux")  # one that is not known
    assert types.logo("linux", "") == logo_for("Linux")  # not read yet
    assert types.logo("gone", "") == ""


@pytest.mark.parametrize(
    "logo",
    ['<path fill="url(#a)" d=""/>', '<path fill="red" d=""/>', "<script/>", '<path onclick="x"/>'],
)
def test_bad_logos(logo: str) -> None:
    with pytest.raises(ValidationError):
        OSTypeSpec(id="nas", label="NAS", logo=logo)


def test_hosts_page_shows_them(client: TestClient) -> None:
    host = {"name": "win", "address": "192.0.2.4", "os_type": "windows", "ping": False}
    made = client.post("/api/hosts", json={**host, "credentials_later": True})
    assert made.status_code == 201
    page = client.get("/hosts").text
    assert logo_for("Windows") in page and "Add Host</a>" in page
