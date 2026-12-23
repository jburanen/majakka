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
