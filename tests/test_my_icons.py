from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from
from majakka.core.links import icon_tag
from majakka.core.my_icons import check_svg

SHAPE = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path d="M0 0h24v24z"/></svg>'


@pytest.mark.parametrize(
    "bad",
    [
        '<svg onload="x()"/>',
        "<svg><script>x()</script></svg>",
        '<!DOCTYPE svg [<!ENTITY a "b">]><svg/>',
        '<svg><use href="https://example.com/a.svg#b"/></svg>',
        "<svg><style>@import url(x.css)</style></svg>",
        '<svg><path style="fill: url(https://example.com/x)"/></svg>',
        "<p>not one</p>",
    ],
)
def test_unsafe_svgs_are_refused(bad: str) -> None:
    with pytest.raises(ValueError):
        check_svg(bad)


def test_one_colour_is_drawn_like_text() -> None:
    assert check_svg(SHAPE).mono
    two = '<svg><path fill="#f00"/><path style="fill: #0f0"/></svg>'
    assert not check_svg(two).mono


def test_paste_or_upload_an_icon(client: TestClient) -> None:
    csrf = csrf_from(client, "/hosts")
    r = client.post("/icons/my", data={"csrf": csrf, "svg": SHAPE, "name": "My Router"})
    assert r.status_code == 200, r.text
    answer = r.json()
    assert answer["tag"] == "my-my-router" and answer["mono"] is True
    assert icon_tag("my-my-router") == "my-my-router"
    with pytest.raises(ValueError):
        icon_tag("my-nothing")
    # The same SVG again is the same icon; a file has the name of the file.
    again = client.post("/icons/my", data={"csrf": csrf, "svg": SHAPE}).json()
    assert again["tag"] == "my-my-router"
    other = SHAPE.replace("24v24", "12v12")
    up = client.post(
        "/icons/my",
        data={"csrf": csrf},
        files={"file": ("nas box.svg", other.encode(), "image/svg+xml")},
    )
    assert up.json()["tag"] == "my-nas-box"
    served = client.get("/icons/my/my-router.svg")
    assert served.status_code == 200 and served.text == SHAPE
    assert "sandbox" in served.headers["content-security-policy"]
    assert served.headers["content-type"].startswith("image/svg+xml")
    bad = client.post("/icons/my", data={"csrf": csrf, "svg": "<svg onload='x()'/>"})
    assert bad.status_code == 400 and "scripts" in bad.json()["detail"]


def test_deleting_an_icon_brings_back_the_usual_ones(client: TestClient) -> None:
    from majakka.core.db import LayoutRecord

    rt = client.app.state.runtime  # type: ignore[attr-defined]
    csrf = csrf_from(client, "/settings/personalization")
    r = client.post(
        "/settings/personalization/icons",
        data={"csrf": csrf, "name": "router"},
        files={"file": ("x.svg", SHAPE.encode(), "image/svg+xml")},
    )
    assert r.status_code == 200 and "Icon my-router added." in r.text
    page = client.get("/settings/personalization").text
    assert 'title="my-router"' in page and "/settings/personalization/icons/router/delete" in page
    panel = {
        "panel": "_core/links",
        "id": "a1",
        "icon": "my-router",
        "links": [
            {"url": "https://example.lan", "text": "Lab", "note": "", "icon": "my-router"},
            {"url": "https://example.lan/b", "text": "B", "note": "", "icon": "mdi-router"},
        ],
    }

    async def prepare() -> None:
        async with rt.db.session() as s, s.begin():
            s.add(LayoutRecord(owner="local/someone", page="", panels=[panel], removed=[]))
        await rt.plugin_icons.save("apt", "my-router")

    client.portal.call(prepare)  # type: ignore[union-attr]
    r = client.post("/settings/personalization/icons/router/delete", data={"csrf": csrf})
    assert "Icon my-router deleted. 2 places that used it" in r.text

    async def read() -> list[dict[str, object]]:
        async with rt.db.session() as s:
            rec = await s.get(LayoutRecord, ("local/someone", ""))
            return rec.panels  # type: ignore[no-any-return, union-attr]

    left = client.portal.call(read)[0]  # type: ignore[union-attr]
    assert left["icon"] == "" and [x["icon"] for x in left["links"]] == ["", "mdi-router"]
    assert rt.plugin_icons.name("apt") == "" and rt.my_icons.get("router") is None
    assert client.get("/icons/my/router.svg").status_code == 404


def test_readers_add_icons_but_cannot_delete_them(reader_client: TestClient) -> None:
    csrf = csrf_from(reader_client, "/settings/personalization")
    reader_client.post("/settings/personalization/icons", data={"csrf": csrf, "svg": SHAPE})
    page = reader_client.get("/settings/personalization").text
    assert "/delete" not in page and "Make these the default" not in page
    r = reader_client.post("/settings/personalization/icons/x/delete", data={"csrf": csrf})
    assert r.status_code == 403
