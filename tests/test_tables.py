"""The columns of tables: defaults, and what each user chose."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError

from conftest import csrf_from
from majakka.core.models import HealthStatus
from majakka.core.plugins import Cell, Table
from majakka.web import WEB_DIR
from majakka.web.tables import MAX_PLACE, column_looks, table_columns


def _save(c: TestClient, table: str, columns: object) -> Response:
    data = {"csrf": csrf_from(c, "/hosts"), "table": table, "columns": json.dumps(columns)}
    return c.post("/tables/columns", data=data)


def _classes(page: str, table: str) -> str:
    found = re.search(rf'<table data-table-id="{table}"[^>]* class="([^"]*)"', page)
    assert found, f"no table {table}"
    return found[1]


def _shown(*args: object) -> list[str]:
    return [c.title for c in table_columns(*args) if c.shown]  # type: ignore[arg-type]


def test_which_columns_are_shown() -> None:
    columns = ["Name", ["Ping", "mark"], "Notes", ""]
    assert _shown(columns, ["Notes"], {}) == ["Name", "Ping", ""]
    assert _shown(columns, ["Notes"], {"Notes": True, "Ping": False}) == ["Name", "Notes", ""]
    # Never an empty table, for example after a plugin renamed the other columns.
    assert _shown(columns, ["Notes"], {"Name": False, "Ping": False}) == ["Name", "Ping", ""]
    assert [c.place for c in table_columns(columns, [], {}, 1)] == [2, 3, 4, 5]
    css = (WEB_DIR / "static" / "majakka.css").read_text(encoding="utf-8")
    assert f":nth-child({MAX_PLACE})" in css and f":nth-child({MAX_PLACE + 1})" not in css


def test_numbers_and_circles_are_centered(client: TestClient) -> None:
    dot = Cell(text="Up", status=HealthStatus.OK, dot=True)
    status = Cell(text="Up", status=HealthStatus.OK)
    rows = [["a", 1, dot, status, None, "1"], ["b", None, dot, status, None, 2]]
    table = Table(columns=["Name", "No", "State", "Text", "Empty", "Mixed"], rows=rows)
    assert column_looks(table) == ["", "center", "center", "", "", ""]
    page = client.get("/dashboard/panels/_core/hosts").text
    assert '<th class="center" data-column="Hosts"' in page and '<td class="center">1</td>' in page


def test_a_plugin_defines_the_defaults() -> None:
    assert Table(columns=["A", "B"], rows=[], hidden=["B"]).hidden == ["B"]
    for columns, hidden in ((["A"], ["B"]), (["A", "B"], ["A", "B"]), (["A", ""], [""])):
        with pytest.raises(ValidationError):
            Table(columns=columns, rows=[], hidden=hidden)


def test_descriptions_and_actions_of_plugins_are_hidden(client: TestClient) -> None:
    page = client.get("/plugins").text
    assert _classes(page, "plugins") == "hide-4 hide-8"
    assert "with apt over SSH" in page and "apt.check" in page
    assert _save(client, "plugins", {"Description": True, "Version": False}).status_code == 204
    assert _classes(client.get("/plugins").text, "plugins") == "hide-5 hide-8"
    assert _save(client, "plugins", {}).status_code == 204
    assert _classes(client.get("/plugins").text, "plugins") == "hide-4 hide-8"


def test_tables_of_panels(client: TestClient) -> None:
    url = "/dashboard/panels/_core/hosts"
    page = client.get(url).text
    assert _classes(page, "_core/hosts/0") == "" and "data-choose-columns" in page
    assert _save(client, "_core/hosts/0", {"Hosts": False}).status_code == 204
    assert _classes(client.get(url).text, "_core/hosts/0") == "hide-2"


def test_every_table_has_the_button(client: TestClient) -> None:
    for path in ("/hosts", "/plugins", "/audit", "/settings/auth", "/plugins/apt/settings"):
        page = client.get(path).text
        assert page.count("<table") == page.count(" data-choose-columns") > 0, path
        assert page.count("<table") == page.count("<table data-table-id="), path


def test_readers_choose_too(reader_client: TestClient) -> None:
    assert _save(reader_client, "hosts", {"Tags": False}).status_code == 204
    assert _classes(reader_client.get("/hosts").text, "hosts") == "hide-8"


def test_columns_are_checked(client: TestClient) -> None:
    for table, columns in (
        ("", {}),
        ("A b", {"x": True}),
        ("hosts", ["x"]),
        ("hosts", {"": True}),
        ("hosts", {str(i): True for i in range(101)}),
    ):
        assert _save(client, table, columns).status_code == 400
    data = {"table": "hosts", "columns": "{}"}
    assert client.post("/tables/columns", data=data).status_code in (400, 403)
