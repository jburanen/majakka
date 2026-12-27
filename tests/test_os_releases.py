"""Newer major versions of the OS of hosts."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.access import os_edition
from majakka.core.os_releases import KEY, end_of_support, newer, read_ends, read_releases


def _entry(cycle: str, day: str, latest: str = "") -> dict[str, Any]:
    return {"cycle": cycle, "releaseDate": day, "latest": latest or cycle}


LISTS: dict[str, Any] = {
    "ubuntu": [
        _entry("28.04", "2028-04-20"),
        _entry("26.10", "2026-10-15"),
        _entry("26.04", "2026-04-23", "26.04.1"),
        _entry("24.04", "2024-04-25", "24.04.5"),
        _entry("22.04", "2022-04-21", "22.04.5"),
    ],
    "debian": [_entry("13", "2025-08-09"), _entry("12", "2023-06-10")],
    "fedora": [_entry("46", "2027-04-20"), _entry("45", "2026-11-03")],
    "proxmox-ve": [_entry("9", "2025-08-05"), _entry("8", "2023-06-22")],
    "windows": [
        _entry("11-26h2-w", "2026-09-29"),
        _entry("11-26h1-e", "2026-02-10"),
        _entry("11-24h2-iot-lts", "2024-10-01"),
        _entry("10-22h2", "2022-10-18"),
    ],
    "windows-server": [
        _entry("2025", "2024-11-01"),
        _entry("23h2-ac", "2023-10-24"),
        _entry("2004-sac", "2020-05-27"),
        _entry("2012-R2", "2013-11-25"),
    ],
}
TODAY = date(2026, 12, 26)


@pytest.mark.parametrize(
    ("os", "text"),
    [
        ("Ubuntu 22.04", "Ubuntu 26.04 LTS is available. Upgrade to Ubuntu 24.04 LTS first"),
        ("Ubuntu 24.04", "Ubuntu 26.04 LTS is available"),
        ("Ubuntu 26.04", ""),  # 26.10 is not LTS
        ("Ubuntu 25.10", "Ubuntu 26.10 is available"),
        ("Debian 12", "Debian 13 is available"),
        ("Debian 13", ""),
        ("Fedora Linux 45", ""),  # the next is not released yet
        ("Proxmox VE 8.4.1", "Proxmox VE 9 is available"),
        ("Proxmox VE 9.3.1", ""),
        ("Windows 11 24H2", "Windows 11 26H2 is available"),
        ("Windows 11 26H1", ""),
        ("Windows 11 26H2", ""),
        ("Windows 10 22H2", "Windows 11 26H2 is available"),
        ("Server 2022 21H2", "Server 2025 is available"),
        ("Server 2012 R2", "Server 2025 is available"),
        ("Server 2025 24H2", ""),
        ("Arch Linux", ""),
        ("", ""),
    ],
)
def test_newer_versions(os: str, text: str) -> None:
    releases = {p: read_releases(p, entries) for p, entries in LISTS.items()}
    assert newer(os, releases, TODAY) == text


def test_an_lts_version_counts_from_its_first_point_release() -> None:
    early = {"ubuntu": read_releases("ubuntu", [_entry("26.04", "2026-04-23"), LISTS["ubuntu"][3]])}
    assert newer("Ubuntu 24.04", early, TODAY) == ""


@pytest.mark.parametrize("wrong", [{}, [], ["x"], [_entry("13", "soon")]])
def test_a_wrong_list_is_refused(wrong: Any) -> None:
    with pytest.raises(ValueError):
        read_releases("debian", wrong)


@pytest.mark.parametrize(
    ("os", "edition", "end"),
    [
        ("Ubuntu 22.04", "", "2027-06-01"),
        ("Ubuntu 24.04", "", None),
        ("Windows 11 24H2", "Pro", "2026-10-13"),
        ("Windows 11 24H2", "Enterprise", "2027-10-12"),
        ("Windows 11 24H2", "Enterprise LTSC", None),
        ("Windows 11 24H2", "", None),
        ("Windows 10 22H2", "Home", "2025-10-14"),
        ("Server 2012 R2", "Standard", "2023-10-10"),
        ("Proxmox VE 9.3.1", "", None),
        ("Arch Linux", "", None),
    ],
)
def test_when_support_ends(os: str, edition: str, end: str | None) -> None:
    lists: dict[str, list[dict[str, Any]]] = {
        "ubuntu": [{"cycle": "22.04", "eol": "2027-06-01", "extendedSupport": "2032-04-21"}],
        "windows": [
            {"cycle": "11-24h2-e", "eol": "2027-10-12"},
            {"cycle": "11-24h2-w", "eol": "2026-10-13"},
            {"cycle": "11-24h2-e-lts", "eol": "2029-10-09"},
            {"cycle": "10-22h2", "eol": "2025-10-14"},
        ],
        "windows-server": [{"cycle": "2012-r2", "eol": "2023-10-10"}],
        "proxmox-ve": [{"cycle": "9", "eol": False}],
    }
    found = end_of_support(os, edition, {p: read_ends(p, e) for p, e in lists.items()})
    assert (found and found.isoformat()) == end


def test_editions_of_windows() -> None:
    assert os_edition("CAPTION='Microsoft Windows 11 Pro'") == "Pro"
    assert os_edition("CAPTION='Microsoft Windows Server 2012 R2 Standard'") == "Standard"
    assert os_edition('NAME="Ubuntu"') == ""


def test_hosts_page_and_setting(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    rt = client.app.state.runtime  # type: ignore[attr-defined]
    names = ["Ubuntu 24.04", "Debian 13", "Arch Linux"]
    monkeypatch.setattr(rt.access, "os", lambda host: names[0])
    monkeypatch.setattr(rt.os_releases, "_names", lambda: names)
    asked: list[str] = []

    async def fetch(product: str) -> Any:
        asked.append(product)
        if product == "debian":
            raise httpx.ConnectError("no internet")
        ends = (datetime.now(UTC).date() + timedelta(days=300)).isoformat()
        return [
            e | {"eol": ends if e["cycle"] == "24.04" else "2099-01-01"} for e in LISTS[product]
        ]

    monkeypatch.setattr("majakka.core.os_releases.fetch", fetch)
    assert "os-upgrade" not in client.get("/hosts").text
    client.portal.call(rt.os_releases.refresh)  # type: ignore[union-attr]
    client.portal.call(rt.os_releases.refresh)  # type: ignore[union-attr]
    assert asked == ["debian", "ubuntu"]  # nothing is asked again so soon
    kept = client.portal.call(rt.db.get_setting, KEY)  # type: ignore[union-attr]
    assert list(kept) == ["ubuntu"]
    assert 'title="Ubuntu 26.04 LTS is available"' in client.get("/hosts").text
    assert client.get("/api/hosts").json()[0]["os_upgrade"] == "Ubuntu 26.04 LTS is available"

    page = client.get("/hosts").text
    soon = datetime.now(UTC).date() + timedelta(days=300)
    assert f">EoS {soon:%y-%b}</small>" in page and "os-upgrade ending" in page
    assert client.get("/api/hosts").json()[0]["os_support_ends"] == soon.isoformat()
    monkeypatch.setattr(rt.access, "os", lambda host: "Ubuntu 22.04")
    assert (
        "os-upgrade ending" not in client.get("/hosts").text
        and "EoS" not in client.get("/hosts").text
    )
    monkeypatch.setattr(rt.access, "os", lambda host: names[0])

    def save(value: str) -> int:
        data = {"os_releases": value, "csrf": csrf_from(client, "/settings/general")}
        return client.post("/settings/general", data=data).status_code

    assert save("off") == 200 and rt.system.os_releases is False
    assert "os-upgrade" not in client.get("/hosts").text
    rt.os_releases._read_at.clear()
    client.portal.call(rt.os_releases.refresh)  # type: ignore[union-attr]
    assert len(asked) == 2
    assert save("") == 200 and rt.system.os_releases is False  # not sent: as it is
    assert save("perhaps") == 400
    assert save("on") == 200 and "os-upgrade" in client.get("/hosts").text
