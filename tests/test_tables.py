"""The columns of tables: defaults, and what each user chose."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import UTC, datetime
from html import unescape
from time import monotonic
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError

from conftest import ADMIN_PASSWORD, READER_PASSWORD, csrf_from, login
from majakka.core.models import HealthStatus
from majakka.core.plugins import Button, Cell, FieldType, Form, InputField, Table
from majakka.web import WEB_DIR
from majakka.web.tables import MAX_PLACE, column_groups, column_looks, table_columns, table_page


def _save(c: TestClient, table: str, columns: object, order: object = ()) -> Response:
    data = {"csrf": csrf_from(c, "/hosts"), "table": table, "columns": json.dumps(columns)}
    return c.post("/tables/columns", data=data | {"order": json.dumps(order)})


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
    shares = Table(columns=["Used"], rows=[[Cell(text="79%")], [Cell(text="302%", color="red")]])
    assert column_looks(shares) == ["center"]
    page = client.get("/dashboard/panels/_core/hosts").text
    assert '<th class="center" data-column="Hosts"' in page and '<td class="center">1</td>' in page


def test_sort_by_any_column() -> None:
    def dot(status: HealthStatus) -> Cell:
        return Cell(text="x", status=status, dot=True)

    def order(cells: list[Any], sort: str, **view: str) -> str:
        rows = [[n, c] for n, c in zip("abcd", cells, strict=True)]
        table = Table(columns=["Name", "It"], rows=rows)
        return "".join(str(r[0]) for _, r in table_page(table, 0, {"sort.0": sort} | view).rows)

    assert order([10, 9, None, 1.5], "+It") == "dbac"
    assert order([10, 9, None, 1.5], "-It") == "abdc"  # empty ones stay last
    assert order(["v1.10", "V1.9", "", "v2"], "+It") == "badc"
    assert order(["b", 2, "a", Cell(text="1", href="/x")], "+It") == "dbca"
    states = [HealthStatus.CRITICAL, HealthStatus.OK, HealthStatus.WARNING, HealthStatus.UNKNOWN]
    assert order([dot(s) for s in states], "+It") == "bdca"
    # Within one status, the colour of a dot says how severe it is.
    colors = [
        Cell(text="x", status=HealthStatus.CRITICAL, dot=True, color=c)
        for c in ("orange", "red", "grey", None)
    ]
    assert order(colors, "-It") == "bacd"
    with pytest.raises(ValueError, match="only a dot"):
        Cell(text="x", status=HealthStatus.OK, color="red")
    times = [datetime(2026, 5, 2), datetime(2026, 5, 1, tzinfo=UTC), None, datetime(2025, 1, 1)]
    assert order(times, "+It") == "dbac"
    assert order(["1" * 5000, "b", "a", "c"], "+It") == "acbd"
    assert order([2, 1, 2, 1], "+It") == "bdac" and order([2, 1, 2, 1], "-It") == "acbd"
    for wrong in ("", "It", "+", "+Nope", "*It"):
        assert order([2, 1, 4, 3], wrong) == "abcd"


def test_a_table_can_be_sorted_by_a_column_at_first() -> None:
    table = Table(columns=["Name", "It"], rows=[["a", 2], ["b", 1], ["c", 3]], sort="-It")
    assert [r[0] for _, r in table_page(table, 0, {}).rows] == ["c", "a", "b"]
    assert table_page(table, 0, {}).sort == "-It"
    chosen = table_page(table, 0, {"sort.0": "+Name"})  # what users choose comes first
    assert [r[0] for _, r in chosen.rows] == ["a", "b", "c"]
    assert [r[0] for _, r in table_page(table, 0, {}, saved_sort="+It").rows] == ["b", "a", "c"]
    for wrong in ("It", "+Nope", "*It"):
        with pytest.raises(ValidationError, match="sort"):
            Table(columns=["Name", "It"], rows=[], sort=wrong)


def test_the_filters_of_a_table_are_on_or_off_or_a_menu() -> None:
    on = InputField(name="running", label="Running", type=FieldType.BOOL, default=True)
    menu = InputField(name="only", label="Show", type=FieldType.SELECT, choices={"": "A"})
    assert Table(columns=["A"], rows=[], filters=[on, menu]).filters == [on, menu]
    with pytest.raises(ValidationError, match="BOOL or SELECT"):
        Table(columns=["A"], rows=[], filters=[InputField(name="q", label="Q")])


def test_a_form_has_more_buttons_or_is_sent_at_once() -> None:
    name = InputField(name="name", label="Name")
    update = Button(action="rename", label="Update", primary=True)
    restart = Button(action="rename", label="Update and Restart", outline=True)
    assert Form(fields=[name], button=update, more=[restart]).more == [restart]
    assert Form(fields=[name], button=update, instant=True).instant
    with pytest.raises(ValidationError, match="no more buttons"):
        Form(fields=[name], button=update, more=[restart], instant=True)
    with pytest.raises(ValidationError, match="same name"):
        clash = Button(action="rename", label="Again", params={"name": "x"})
        Form(fields=[name], button=update, more=[clash])
    with pytest.raises(ValidationError, match="outlined"):
        Button(action="a", label="A", outline=True, primary=True)


def test_a_second_line_can_open() -> None:
    assert Cell(text="Public", mark="globe").mark == "globe"
    with pytest.raises(ValueError):
        Cell(text="Public", mark="globe", status=HealthStatus.OK)
    assert Cell(text="web", below="A long finding", below_wraps=True).below_wraps
    for bad in ({"below_wraps": True}, {"below": "a", "below_more": "b", "below_wraps": True}):
        with pytest.raises(ValidationError, match="below_wraps"):
            Cell(text="web", **bad)


def test_a_diff_lines_up_both_texts() -> None:
    from majakka.web.diff import diff_rows

    before = "\n".join(f"l{i}" for i in range(20))
    after = before.replace("l3", "L3").replace("l15\n", "") + "\nnew"
    rows = diff_rows(before, after, None)
    kinds = [r.kind for r in rows]
    assert kinds.count("same") == 18 and "gap" not in kinds  # whole texts
    changed = next(r for r in rows if r.kind == "changed")
    assert (changed.left_no, changed.left, changed.right_no, changed.right) == (4, "l3", 4, "L3")
    removed = next(r for r in rows if r.kind == "removed")
    assert (removed.left_no, removed.left, removed.right_no) == (16, "l15", None)
    assert rows[-1].kind == "added" and rows[-1].right == "new"
    # With context, unchanged runs between changes are folded into one row.
    folded = diff_rows(before, after, 3)
    gap = next(r for r in folded if r.kind == "gap")
    assert gap.hidden == 5 and len(folded) < len(rows)


def test_a_long_diff_is_quick_and_complete() -> None:
    from majakka.web.diff import diff_rows

    lines = [x for i in range(4000) for x in (f"interface {i}", " switchport", " no shutdown", "!")]
    after = list(lines)
    after[8001:8002] = [" switchport mode trunk", " mtu 9000"]
    del after[12000:12004]
    after.insert(0, "new")
    start = monotonic()
    rows = diff_rows("\n".join(lines), "\n".join(after), None)
    assert monotonic() - start < 3  # compared line by line, it takes much longer
    assert [r.left for r in rows if r.left_no] == lines
    assert [r.right for r in rows if r.right_no] == after
    assert all(r.left == r.right for r in rows if r.kind == "same")
    assert Counter(r.kind for r in rows) == {"same": 15995, "added": 2, "changed": 1, "removed": 4}
    # Without a line that is only there once, and with the order turned around.
    for a, b in ((["x", "y"] * 1100, ["y", "x"] * 1100), (lines, lines[::-1][:2500])):
        rows = diff_rows("\n".join(a), "\n".join(b), None)
        assert [r.left for r in rows if r.left_no] == a
        assert [r.right for r in rows if r.right_no] == b


def test_sorting_comes_before_the_pages(client: TestClient) -> None:
    rows = [[i, f"row {i}"] for i in range(30)]
    table = Table(columns=["No", "Name"], rows=rows, page_size=10, search=True)
    page = table_page(table, 0, {"sort.0": "-Name", "page.0": "2"})
    assert page.sort == "-Name" and page.rows[0][1][0] == 19
    url = "/dashboard/panels/_core/hosts"
    assert client.get(url).text.count("aria-sort") == 1  # the only row is in any order
    for sign, name in (("+", "ascending"), ("-", "descending")):
        html = client.get(url, params={"sort.0": f"{sign}Hosts"}).text
        assert re.findall(r'data-column="(\w+)"[^>]* aria-sort="(\w+)"', html) == [("Hosts", name)]


def test_the_arrow_shows_the_order_of_the_plugin() -> None:
    def usual(*columns: list[Any], unseen: tuple[str, ...] = ()) -> tuple[str, str]:
        titles = [f"C{i}" for i in range(len(columns))]
        rows = [list(r) for r in zip(*columns, strict=True)]
        page = table_page(Table(columns=titles, rows=rows), 0, {}, unseen)
        return page.sort, "".join(str(r[-1]) for _, r in page.rows)

    letters = ["a", "b", "c"]
    assert usual([3, 1, 2], letters) == ("+C1", "abc")
    assert usual([1, 2, 3], letters)[0] == "+C1"  # names before numbers
    assert usual([1, 2, 3], letters, unseen=("C1",))[0] == "+C0"
    assert usual([9, 5, 1], ["b", "c", "a"])[0] == "-C0"
    times = [datetime(2026, 5, d, tzinfo=UTC) for d in (3, 2, 1)]
    assert usual(letters, times)[0] == "-C1"
    assert usual(["x", "x", "x"], [2, 3, 1], ["b", "c", "a"]) == ("", "bca")  # left alone
    assert usual(["x"], [1])[0] == "+C0"
    assert usual(["h1", "h10", "h9"], [1, 2, 3]) == ("+C0", "132")  # as after a click


def test_groups_of_columns() -> None:
    groups = {"Security": ["B", "C"], "Versions": ["D"]}
    table = Table(
        columns=["A", "B", "C", "D", ""], rows=[["a", "b", "c", "d", None]], groups=groups
    )
    assert column_looks(table) == ["", "group group-a", "group group-a", "group group-b", "fixed"]
    assert column_groups(table) == ["", "Security", "Security", "Versions", ""]
    for wrong in ({"X": ["Z"]}, {"X": ["A"], "Y": ["A"]}, {"": ["A"]}, {"X": []}, {"X": [""]}):
        with pytest.raises(ValidationError):
            Table(columns=["A", ""], rows=[], groups=wrong)


def test_a_plugin_defines_the_defaults() -> None:
    assert Table(columns=["A", "B"], rows=[], hidden=["B"]).hidden == ["B"]
    for columns, hidden in ((["A"], ["B"]), (["A", "B"], ["A", "B"]), (["A", ""], [""])):
        with pytest.raises(ValidationError):
            Table(columns=columns, rows=[], hidden=hidden)


def test_actions_of_plugins_are_hidden(client: TestClient) -> None:
    page = client.get("/plugins").text
    assert _classes(page, "plugins") == "hide-8"
    assert "with apt over SSH" in page and "apt.check" in page
    assert _save(client, "plugins", {"Actions": True, "Version": False}).status_code == 204
    assert _classes(client.get("/plugins").text, "plugins") == "hide-5"
    assert _save(client, "plugins", {}).status_code == 204
    assert _classes(client.get("/plugins").text, "plugins") == "hide-8"


def test_tables_of_panels(client: TestClient) -> None:
    url = "/dashboard/panels/_core/hosts"
    page = client.get(url).text
    assert _classes(page, "_core/hosts/0") == "" and "data-choose-columns" in page
    assert _save(client, "_core/hosts/0", {"Hosts": False}).status_code == 204
    assert _classes(client.get(url).text, "_core/hosts/0") == "hide-2"


def test_the_order_of_columns(client: TestClient) -> None:
    """The browser moves the cells: see arrange() in majakka.js."""

    def order(url: str) -> list[str] | None:
        found = re.search(r'data-order="([^"]*)"', client.get(url).text)
        return json.loads(unescape(found[1])) if found else None

    panel = "/dashboard/panels/_core/hosts"
    for table, url in (("plugins", "/plugins"), ("_core/hosts/0", panel)):
        assert order(url) is None
        assert _save(client, table, {}, ["Version", 'A "b"']).status_code == 204
        assert order(url) == ["Version", 'A "b"']
        assert _save(client, table, {"Name": False}, []).status_code == 204
        assert order(url) is None
        assert _save(client, table, {}, ["Version"]).status_code == 204
        assert _save(client, table, {}).status_code == 204  # all as usual
        assert order(url) is None
    for wrong in ({"a": 1}, [""], ["x"] * 101, [1]):
        assert _save(client, "plugins", {}, wrong).status_code == 400


def _sort(c: TestClient, table: str, sort: str) -> int:
    data = {"csrf": csrf_from(c, "/hosts"), "table": table, "sort": sort}
    return c.post("/tables/sort", data=data).status_code


def test_the_sort_is_kept(client: TestClient, reader_client: TestClient) -> None:
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    panel, table = "/dashboard/panels/_core/hosts", "_core/hosts/0"

    def arrows(**view: str) -> list[tuple[str, str]]:
        page = client.get(panel, params={k.replace("__", "."): v for k, v in view.items()}).text
        return re.findall(r'data-column="([^"]+)"[^>]* aria-sort="(\w+)"', page)

    assert _sort(client, table, "-Hosts") == 204 and _sort(client, "hosts", '-A "b"') == 204
    assert _save(client, table, {"OS type": True}, ["Hosts"]).status_code == 204  # not undone
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert arrows() == [("Hosts", "descending")]
    assert arrows(sort__0="+Hosts") == [("Hosts", "ascending")]  # what was clicked just now
    assert 'data-sorted="-A &#34;b&#34;"' in client.get("/hosts").text  # for majakka.js
    data = {"csrf": csrf_from(client, "/hosts"), "table": table, "columns": "{}", "reset": "yes"}
    assert client.post("/tables/columns", data=data).status_code == 204
    assert arrows() != [("Hosts", "descending")]
    for wrong in ("", "Hosts", "+", "+" + "x" * 201):
        assert _sort(client, table, wrong) == 400
    assert _sort(client, "A b", "+x") == 400
    client.cookies.clear()
    login(client, "reader", READER_PASSWORD)
    assert "data-sorted" not in client.get("/hosts").text  # each for themselves
    assert _sort(client, "hosts", "+OS") == 204


def test_every_table_has_the_button(client: TestClient) -> None:
    for path in ("/hosts", "/plugins", "/logs", "/settings/auth", "/plugins/apt/settings"):
        page = client.get(path).text
        assert page.count("<table") == page.count(" data-choose-columns") > 0, path
        assert page.count("<table") == page.count("<table data-table-id="), path
        titles = re.findall(r"<th[^>]* data-column=[^>]*>(.{20})", page)
        assert titles and all(t.startswith("<button type=") for t in titles), path


def test_readers_choose_too(reader_client: TestClient) -> None:
    assert _save(reader_client, "hosts", {"Tags": False}).status_code == 204
    # After the star, Status, and the columns of the data of apt: Patches, Crit, High and Reboot.
    # Ping, Login and Host key are hidden at first.
    assert _classes(reader_client.get("/hosts").text, "hosts") == "hide-8 hide-9 hide-10 hide-14"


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


# ------------------------------------------------------------------ favorites
def _favorite(c: TestClient, table: str, key: str, on: bool = True) -> int:
    data = {"csrf": csrf_from(c, "/hosts"), "table": table, "key": key, "on": "1" if on else "0"}
    return c.post("/tables/favorite", data=data).status_code


def test_favorites_stay_on_top_in_the_order_of_the_sort() -> None:
    names = ["delta", "alpha", "echo", "charlie", "bravo"]
    table = Table(columns=["Name"], rows=[[n] for n in names], keys=names, favorites=True)

    def order(sort: str, favorites: tuple[str, ...]) -> list[str | None]:
        page = table_page(table, 0, {"sort.0": sort}, favorites=favorites)
        return [key for key, _ in page.rows]

    assert order("+Name", ("echo", "bravo")) == ["bravo", "echo", "alpha", "charlie", "delta"]
    assert order("-Name", ("echo", "bravo")) == ["echo", "bravo", "delta", "charlie", "alpha"]
    assert order("+Name", ("gone",)) == ["alpha", "bravo", "charlie", "delta", "echo"]
    plain = Table(columns=["Name"], rows=[[n] for n in names], keys=names)
    page = table_page(plain, 0, {"sort.0": "+Name"}, favorites=("echo",))
    assert page.rows[0][0] == "alpha" and not page.favorites  # only if the table asks for it
    with pytest.raises(ValidationError, match="favorites if they have keys"):
        Table(columns=["Name"], rows=[["a"]], favorites=True)


def test_favorites_are_kept_for_each_user(client: TestClient) -> None:
    from test_hosts import WEB01

    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert client.post("/api/hosts", json=WEB01 | {"name": "zulu"}).status_code == 201

    def names() -> list[str]:
        page = client.get("/hosts").text
        return re.findall(r'<button type="button" class="star" data-favorite="([^"]+)"', page)

    assert names() == ["t1", "zulu"]
    assert _favorite(client, "hosts", "zulu") == 204
    page = client.get("/hosts").text
    assert names() == ["zulu", "t1"]  # at the top
    assert "<tr data-favorite>" in page and 'aria-pressed="true"' in page
    assert _favorite(client, "hosts", "zulu", on=False) == 204
    assert names() == ["t1", "zulu"]
    assert _favorite(client, "hosts", "") == 400
    assert _favorite(client, "A b", "zulu") == 400


def test_a_reader_has_favorites_of_their_own(client: TestClient, reader_client: TestClient) -> None:
    client.cookies.clear()
    login(client, "admin", ADMIN_PASSWORD)
    assert _favorite(client, "hosts", "t1") == 204
    client.cookies.clear()
    login(client, "reader", READER_PASSWORD)
    assert "data-favorite>" not in client.get("/hosts").text
    assert _favorite(client, "hosts", "t1") == 204
    assert "<tr data-favorite>" in client.get("/hosts").text
