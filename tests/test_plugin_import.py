"""Importing plugins from a file or GitHub, and removing them."""

from __future__ import annotations

import gzip
import io
import json
import re
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from, drawer_get, drawer_post
from majakka.cli import _plugin_manifest
from majakka.config import Settings
from majakka.core import plugin_package
from majakka.core.github import GitHub, GitHubError, GitHubLink, parse_link
from majakka.core.plugin_package import (
    PackageError,
    check_package,
    find_package,
    read_archive,
    read_manifest,
    write_manifest,
)
from majakka.core.plugin_updates import is_newer
from majakka.core.plugins import PLUGIN_API_VERSION, DataPoint, PluginManifest
from majakka.core.plugins.manager import PluginManager
from majakka.main import create_app

REPO = Path(__file__).parents[1]
COMMIT = "a" * 40
MAJOR, MINOR = PLUGIN_API_VERSION.split(".")

CODE = """
from majakka.core.plugins import ActionSpec, InputField, Plugin, PluginManifest

from .words import WORD


class Demo(Plugin):
    manifest = PluginManifest(
        id="demo", short_name="demo", long_name="Demo", version="{version}", author="Someone",
        homepage="https://example.com", icon="<path d='M4 4h16'/>", capabilities=["dns"],
        api_version="{api}", uses_hosts=True, default_tag="web", enriches=["updates"],
        actions=[ActionSpec(short_name="greet", name="Greet everyone", workflow=True)],
        settings=[InputField(name="key", label="API key", type="secret")],
    )

    async def setup(self):
        {setup}

    async def run_action(self, action, host, inputs):
        return WORD


PLUGIN = Demo
"""


def manifest(**changes: Any) -> dict[str, Any]:
    return {
        "id": "demo",
        "short_name": "demo",
        "long_name": "Demo",
        "version": "1.0",
        "author": "Someone",
        "homepage": "https://example.com",
        "icon": "<path d='M4 4h16'/>",
        "capabilities": ["dns"],
        "api_version": PLUGIN_API_VERSION,
        "uses_hosts": True,
        "default_tag": "web",
        "enriches": ["updates"],
        "actions": [{"short_name": "greet", "name": "Greet everyone", "workflow": True}],
        "settings": [{"name": "key", "label": "API key", "type": "secret"}],
    } | changes


def package(version: str = "1.0", setup: str = "pass", **changes: Any) -> dict[str, bytes]:
    code = CODE.format(version=version, api=PLUGIN_API_VERSION, setup=setup)
    return {
        "__init__.py": code.encode(),
        "words.py": f"WORD = {version!r}\n".encode(),
        "manifest.json": json.dumps(manifest(version=version, **changes)).encode(),
    }


def pack(files: dict[str, bytes], folder: str = "demo/") -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{folder}{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def said(call: Callable[[], object]) -> str:
    with pytest.raises(PackageError) as caught:
        call()
    return "\n".join(f"{p.text} {p.fix}" for p in caught.value.problems)


# ------------------------------------------------------------------ the archive
@pytest.mark.parametrize("name", ["../evil.py", "/etc/evil", "a/../../b", "a\\b", "c:evil"])
def test_unsafe_paths(name: str) -> None:
    assert "unsafe path" in said(lambda: read_archive(pack({name: b""}, "")))


def test_not_an_archive_or_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    whole = pack(package())
    for data in (b"", b"PK\x03\x04zip", whole[: len(whole) // 2], gzip.compress(b"x" * 2000)):
        assert "not a complete .tgz" in said(lambda data=data: read_archive(data))
    monkeypatch.setattr(plugin_package, "MAX_UNPACKED", 1_000_000)
    bomb = gzip.compress(b"\0" * 5_000_000)
    assert len(bomb) < 10_000
    assert "unpacks to more than 1 MB" in said(lambda: read_archive(bomb))
    monkeypatch.setattr(plugin_package, "MAX_FILES", 2)
    assert "more than 2 files" in said(lambda: read_archive(whole))


def test_links_only_matter_in_the_plugin() -> None:
    def with_link(name: str) -> bytes:
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as tar:
            for path, data in package().items():
                info = tarfile.TarInfo(f"demo/{path}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            link = tarfile.TarInfo(name)
            link.type, link.linkname = tarfile.SYMTYPE, "/run/secrets/majakka_secret_key"
            tar.addfile(link)
        return out.getvalue()

    assert "words.py" in find_package(read_archive(with_link("docs/link")))[1]
    assert "is a link" in said(lambda: find_package(read_archive(with_link("demo/key.txt"))))


def test_which_plugin_it_is() -> None:
    files = {f"repo/{n}": d for n, d in package().items()}
    files["repo/__pycache__/words.cpython-312.pyc"] = b""
    name, found = find_package(read_archive(pack(files, "")))
    assert name == "repo" and sorted(found) == ["__init__.py", "manifest.json", "words.py"]
    two = {f"{f}/{n}": d for f in ("one", "two") for n, d in package().items()}
    assert "more than one plugin: one, two" in said(
        lambda: find_package(read_archive(pack(two, "")))
    )
    assert find_package(read_archive(pack(two, "")), "two")[0] == "two"
    assert "not there" in said(lambda: find_package(read_archive(pack(two, "")), "three"))
    without = package()
    del without["manifest.json"]
    text = said(lambda: find_package(read_archive(pack(without))))
    assert "'demo' has no manifest.json" in text and "majakka plugin-manifest" in text
    assert "no plugin in it" in said(lambda: find_package(read_archive(pack({"a.txt": b""}))))


# ------------------------------------------------------------------ the checks
def test_a_good_package() -> None:
    found = check_package(package())
    assert found.manifest.enriches == [DataPoint.UPDATES]


@pytest.mark.parametrize(
    ("code", "problem"),
    [
        ("from majakka.core.runtime import Runtime", "majakka.core.runtime.Runtime, which is not"),
        ("import majakka", "not part of the plugin API"),
        ("from majakka.core import secrets", "majakka.core.secrets, which is not part"),
        ("from majakka.core.plugins import Nothing", "which does not have it"),
        ("import socket", "ctx.transports"),
        ("from urllib import request", "ctx.transports"),
        ("def f():\n    import subprocess", "line 2: it imports subprocess"),
        ("import not_a_package.x", "needs the Python package not_a_package"),
        ("import demo.words", "Use a relative import"),
        ("from .gone import x", ".gone, which is not in the package"),
        ("from ...up import x", "outside of its package"),
        ("def f(:", "not valid Python"),
    ],
)
def test_code_that_does_not_comply(code: str, problem: str) -> None:
    text = said(lambda: check_package({**package(), "extra.py": code.encode()}, "demo"))
    assert problem in text and "extra.py" in text


@pytest.mark.parametrize(
    "code",
    [
        "import json, yaml, pydantic\nfrom fastapi import APIRouter",
        "from majakka.core import models\nimport majakka.core.plugins as p",
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import not_a_package",
        "try:\n    import not_a_package\nexcept ImportError:\n    pass",
        "from . import words\nfrom .words import WORD",
        "from urllib.parse import quote",
    ],
)
def test_code_that_complies(code: str) -> None:
    check_package({**package(), "extra.py": code.encode()}, "demo")


def test_every_problem_is_said_at_once() -> None:
    files = package(notifier={"label": "Demo"}, lists=[{"id": "all", "name": "All"}])
    files["__init__.py"] = files["__init__.py"].replace(b"run_action", b"run_it")
    files["extra.py"] = b"import socket"
    files["fast.so"] = b"\x7fELF"
    text = said(lambda: check_package(files))
    for part in ("run_action()", "deliver()", "list_values()", "socket", "compiled code"):
        assert part in text


def test_plugin_that_is_not_there() -> None:
    files = package()
    files["__init__.py"] = files["__init__.py"].replace(b"PLUGIN = Demo", b"")
    assert "does not define PLUGIN" in said(lambda: check_package(files))


def test_methods_that_are_inherited() -> None:
    files = package()
    files["base.py"] = (
        b"from majakka.core.plugins import Plugin\n"
        b"class Base(Plugin):\n    async def run_action(self, action, host, inputs): ...\n"
    )
    code = files["__init__.py"].replace(b"run_action", b"other").replace(b"(Plugin)", b"(Base)")
    files["__init__.py"] = b"from .base import Base\n" + code
    check_package(files)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"api_version": None}, "does not say which plugin API"),
        ({"api_version": f"{int(MAJOR) + 1}.0"}, "Update Majakka first"),
        ({"api_version": f"{MAJOR}.{int(MINOR) + 1}"}, "Update Majakka first"),
        ({"api_version": f"{int(MAJOR) - 1}.0"}, "updated by its author"),
        ({"icon": "<script/>"}, "icon: the icon cannot have <script>"),
        ({"homepage": "javascript:alert(1)"}, "homepage"),
        ({"capabilities": []}, "capabilities"),
        ({"id": "import"}, "reserved"),
        ({"short_name": "host"}, "already in use"),
    ],
)
def test_a_manifest_that_does_not_comply(changes: dict[str, Any], problem: str) -> None:
    assert problem in said(lambda: check_package(package(**changes)))


def test_manifests_of_all_plugins_survive_the_file() -> None:
    manager = PluginManager(None)
    manager.discover()
    assert len(manager.found) > 10
    for found in manager.found.values():
        assert read_manifest(write_manifest(found.manifest).encode()) == found.manifest


def test_the_template_can_be_imported(tmp_path: Path, capsys: Any) -> None:
    folder = REPO / "examples" / "plugin-template" / "majakka_example"
    assert _plugin_manifest(folder, check=True) == 0, capsys.readouterr().err
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "__init__.py").write_text(
        (folder / "__init__.py").read_text(encoding="utf-8") + "\nimport socket\n", encoding="utf-8"
    )
    assert _plugin_manifest(tmp_path / "bad", check=True) == 1
    assert _plugin_manifest(tmp_path / "bad", check=False) == 1
    assert "ctx.transports" in capsys.readouterr().err
    assert (tmp_path / "bad" / "manifest.json").is_file()


# ------------------------------------------------------------------ GitHub
@pytest.mark.parametrize(
    ("link", "found"),
    [
        ("https://github.com/o/r", GitHubLink("o", "r")),
        ("github.com/o/r.git", GitHubLink("o", "r")),
        ("https://github.com/o/r/tree/feat/a/dir", GitHubLink("o", "r", ("feat", "a", "dir"))),
        ("https://github.com/o/r/releases/tag/v1", GitHubLink("o", "r", ("v1",), True)),
        ("https://github.com/o/r/commit/abc", GitHubLink("o", "r", ("abc",), True)),
    ],
)
def test_links(link: str, found: GitHubLink) -> None:
    assert parse_link(link) == found


@pytest.mark.parametrize(
    "link",
    [
        "",
        "http://github.com/o/r",
        "https://github.com.example.com/o/r",
        "https://github.com@example.com/o/r",
        "https://user:pw@github.com/o/r",
        "https://github.com:444/o/r",
        "https://github.com:x/o/r",
        "https://192.0.2.1/o/r",
        "https://github.com/o",
        "https://github.com/o/..",
        "https://github.com/o/r/tree/%2e%2e/x",
        "https://github.com/o/r/issues/1",
    ],
)
def test_links_that_are_refused(link: str) -> None:
    with pytest.raises(GitHubError):
        parse_link(link)


def github(archive: bytes, refs: tuple[str, ...] = ("HEAD",), asked: Any = None) -> GitHub:
    def answer(request: httpx.Request) -> httpx.Response:
        if asked is not None:
            asked.append(str(request.url))
        path = request.url.path
        if request.url.host == "codeload.github.com":
            assert path == f"/o/r/tar.gz/{COMMIT}"
            return httpx.Response(200, stream=httpx.ByteStream(archive))
        if path == "/repos/o/r":
            return httpx.Response(200, json={})
        if path == "/repos/o/moved/commits/HEAD":
            return httpx.Response(302, headers={"Location": "https://192.0.2.1/"})
        if path == "/repos/o/busy/commits/HEAD":
            return httpx.Response(403)
        ref = path.removeprefix("/repos/o/r/commits/")
        return httpx.Response(200, text=COMMIT) if ref in refs else httpx.Response(404)

    return GitHub(httpx.MockTransport(answer))


async def test_branches_with_a_slash_and_folders() -> None:
    link = parse_link("https://github.com/o/r/tree/feat/a/plugins/demo")
    found = await github(b"x", ("feat/a",)).download(link, 100)
    assert (found.ref, found.folder, found.commit) == ("feat/a", "plugins/demo", COMMIT)


@pytest.mark.parametrize(
    ("link", "limit", "problem"),
    [
        ("github.com/o/none", 100, "no public repository"),
        ("github.com/o/r/tree/gone", 100, "no branch, tag or commit 'gone'"),
        ("github.com/o/busy", 100, "60 an hour"),
        ("github.com/o/moved", 100, "another site"),
        ("github.com/o/r", 3, "larger than"),
    ],
)
async def test_what_github_refuses(link: str, limit: int, problem: str) -> None:
    asked: list[str] = []
    with pytest.raises(GitHubError, match=problem):
        await github(b"xxxx", asked=asked).download(parse_link(link), limit)
    assert not any("192.0.2.1" in a for a in asked)


# ------------------------------------------------------------------ in the web UI
def runtime(client: TestClient) -> Any:
    return client.app.state.runtime  # type: ignore[attr-defined]


def send(client: TestClient, data: bytes | None = None, link: str = "") -> Any:
    files = {"file": ("demo.tgz", data, "application/gzip")} if data else None
    form = {"csrf": csrf_from(client, "/plugins"), "link": link}
    return client.post("/plugins/import", data=form, files=files, headers={"X-Majakka-Drawer": "1"})


def confirm(client: TestClient, address: str) -> Any:
    return client.post(
        address,
        data={"csrf": csrf_from(client, "/plugins")},
        headers={"X-Majakka-Drawer": "1"},
    )


def install(client: TestClient, files: dict[str, bytes]) -> Any:
    checked = send(client, pack(files))
    assert checked.status_code == 200, checked.text
    return confirm(client, checked.json()["drawer"])


def left(client: TestClient) -> list[str]:
    folder = runtime(client).settings.data_dir / "plugins"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def audited(client: TestClient, action: str) -> list[tuple[str, dict[str, Any]]]:
    async def read() -> Any:
        from sqlalchemy import select

        from majakka.core.db import AuditRecord

        async with runtime(client).db.session() as s:
            found = await s.scalars(select(AuditRecord).where(AuditRecord.action == action))
            return [(r.outcome, r.detail) for r in found]

    return client.portal.call(read)  # type: ignore[union-attr, no-any-return]


def test_the_drawer_shows_everything_before_any_code_runs(client: TestClient) -> None:
    assert 'href="/plugins/import"' in client.get("/plugins").text
    assert "From a file" in drawer_get(client, "/plugins/import").text
    files = package()
    # It would be noticed at once if this ran.
    files["words.py"] = b"import sys\nsys.modules['demo_ran'] = sys\nWORD = 'x'\n"
    address = send(client, pack(files)).json()["drawer"]
    page = drawer_get(client, address).text
    for part in (
        "Demo",
        "Someone",
        "dns",
        "Manages DNS zones",
        "Updates that can be installed",
        "Greet everyone",
        "in workflows",
        "API key",
        "secret",
        "demo.tgz",
        "web",
    ):
        assert part in page
    assert "demo_ran" not in sys.modules and left(client) == []
    assert "demo" not in runtime(client).plugins.found
    try:
        assert confirm(client, address).json() == {"done": True}
        assert "demo_ran" in sys.modules
    finally:
        sys.modules.pop("demo_ran", None)
    assert left(client) == ["demo"]
    assert "Remove Demo, imported from demo.tgz" in client.get("/plugins").text
    [(outcome, detail)] = audited(client, "plugin.import")
    assert outcome == "success" and detail == {"new": "1.0", "source": "demo.tgz"}


def test_problems_stay_in_the_drawer(client: TestClient) -> None:
    bad = send(client, pack({**package(), "x.py": b"import socket\nimport nope_nope"}))
    assert bad.status_code == 400
    assert "2 problems" in bad.text and "ctx.transports" in bad.text and "nope_nope" in bad.text
    assert "one of the two" in send(client).text
    assert "one of the two" in send(client, b"x", "github.com/o/r").text
    assert "not a link" in send(client, link="https://example.com/o/r").text
    assert left(client) == []


def test_only_administrators(operator_client: TestClient) -> None:
    assert "/plugins/import" not in operator_client.get("/plugins").text
    assert operator_client.get("/plugins/import").status_code == 403
    assert send(operator_client, pack(package())).status_code == 403
    assert confirm(operator_client, "/plugins/import/x").status_code == 403
    assert confirm(operator_client, "/plugins/apt/remove").status_code == 403


def test_only_who_sent_it_can_confirm_it(client: TestClient) -> None:
    token = send(client, pack(package())).json()["drawer"].rsplit("/", 1)[1]
    service = runtime(client).plugin_import
    assert service.waiting(token, "someone-else") is None
    assert "no longer has this plugin" in drawer_get(client, "/plugins/import/other").text
    assert confirm(client, "/plugins/import/other").status_code == 400
    csrf = client.post(f"/plugins/import/{token}", data={"csrf": "wrong"})
    assert csrf.status_code == 400 and left(client) == []


def test_from_github(client: TestClient) -> None:
    files = {f"plugins/demo/{n}": d for n, d in package().items()}
    runtime(client).plugin_import.github = github(pack(files, f"r-{COMMIT}/"))
    address = send(client, link="https://github.com/o/r").json()["drawer"]
    assert "https://github.com/o/r" in (page := drawer_get(client, address).text)
    assert COMMIT[:12] in page
    assert confirm(client, address).json() == {"done": True}
    assert "demo" in runtime(client).plugins.plugins
    assert audited(client, "plugin.import")[0][1]["commit"] == COMMIT


def test_another_version_and_one_that_fails(client: TestClient) -> None:
    install(client, package())
    rt = runtime(client)
    address = send(client, pack(package("2.0"))).json()["drawer"]
    assert "1.0 &#8627; <strong>2.0</strong>" in drawer_get(client, address).text
    assert confirm(client, address).json() == {"done": True}

    def word() -> Any:
        return client.portal.call(  # type: ignore[union-attr]
            rt.plugins.plugins["demo"].instance.run_action, "greet", None, {}
        )

    assert word() == "2.0"  # its other modules are new too
    failed = install(client, package("3.0", setup="raise RuntimeError('no way')"))
    assert failed.status_code == 400
    assert "no way" in failed.text and "The version from before is back" in failed.text
    assert word() == "2.0" and left(client) == ["demo"]
    assert rt.plugins.found["demo"].manifest.version == "2.0" and not rt.plugins.errors
    assert audited(client, "plugin.import")[-1][0] == "failure"


@pytest.mark.parametrize("setup", ["raise RuntimeError('no')", "raise SystemExit(3)"])
def test_a_first_import_that_fails_leaves_nothing(client: TestClient, setup: str) -> None:
    if "SystemExit" in setup:  # at import, where it would stop Majakka
        files = package()
        files["words.py"] = b"raise SystemExit(3)\nWORD = ''\n"
    else:
        files = package(setup=setup)
    assert "did not load" in install(client, files).text
    rt = runtime(client)
    assert left(client) == [] and "demo" not in rt.plugins.found and not rt.plugins.errors
    assert not [m for m in sys.modules if m.startswith("majakka_imported_demo")]


def test_a_manifest_that_says_something_else(client: TestClient) -> None:
    lying = package(enriches=[], actions=manifest()["actions"])
    failed = install(client, lying)
    assert "does not say the same" in failed.text and "enriches" in failed.text
    assert left(client) == []


def test_clashes(client: TestClient) -> None:
    taken = send(client, pack(package(id="apt")))
    assert "is that of" in taken.text and "another id" in taken.text
    short = send(client, pack(package(short_name="apt")))
    assert "same short name" in short.text and "Disable the other plugin first" in short.text
    needs = send(client, pack(package(requires=["nothing_here"])))
    assert "Missing required plugins" in needs.text


def test_a_disabled_plugin_stays_disabled(client: TestClient) -> None:
    install(client, package())
    rt = runtime(client)
    client.portal.call(rt.plugin_switch.set, "demo", False)  # type: ignore[union-attr]
    assert install(client, package("2.0")).json() == {"done": True}
    assert "demo" not in rt.plugins.plugins
    assert rt.plugins.found["demo"].manifest.version == "2.0"
    client.portal.call(rt.plugin_switch.set, "demo", True)  # type: ignore[union-attr]
    assert "demo" in rt.plugins.plugins


def test_removing(client: TestClient) -> None:
    install(client, package())
    rt = runtime(client)
    call = client.portal.call  # type: ignore[union-attr]
    call(rt.plugin_options.save_secret, "demo", "key", "s3cret")
    call(rt.plugins.plugins["demo"].instance.ctx.store.set, "a", 1)
    assert list(rt.settings.data_dir.rglob("key.enc"))
    data = {"csrf": csrf_from(client, "/plugins")}
    assert client.post("/plugins/demo/remove", data=data).status_code == 200
    assert "demo" not in rt.plugins.found and left(client) == []
    assert not list(rt.settings.data_dir.rglob("key.enc"))
    refused = client.post("/plugins/apt/remove", data=data)
    assert "apt" in rt.plugins.found and "Only imported plugins" in refused.text
    install(client, package())  # as new
    assert rt.plugin_options.secrets_set("demo") == set()
    assert call(rt.plugins.plugins["demo"].instance.ctx.store.keys) == []


def test_after_a_restart(client: TestClient, settings: Settings) -> None:
    install(client, package())
    folder = settings.data_dir / "plugins"
    # Two imports that were interrupted: one of a new plugin, one over another version.
    (folder / "half").mkdir()
    (folder / "half" / "__init__.py").write_text("raise SystemExit(1)")
    (folder / ".importing-half").touch()
    (folder / "demo").replace(folder / ".before-demo")
    (folder / "demo").mkdir()
    (folder / "demo" / "__init__.py").write_text("raise SystemExit(1)")
    (folder / ".importing-demo").touch()
    (folder / ".new-other").mkdir()
    with TestClient(create_app(settings)) as again:
        rt = runtime(again)
        assert "demo" in rt.plugins.plugins and left(again) == ["demo"]
        assert rt.plugin_import.origin("demo").source == "demo.tgz"


def test_the_csrf_helper_follows_the_drawer(client: TestClient) -> None:
    """As a browser does it: the answer of the first step is the address of the second."""
    data = {"csrf": csrf_from(client, "/plugins"), "link": ""}
    files = {"file": ("demo.tgz", pack(package()), "application/gzip")}
    page = drawer_post(client, "/plugins/import", data, files=files)
    assert "Import plugin" in page.text and isinstance(
        runtime(client).plugin_import.problems(PluginManifest(**manifest())), list
    )


# ------------------------------------------------------------------ updates
class Repo:
    """A repository on GitHub that changes. ``heads`` and ``tags``: name -> commit."""

    def __init__(self) -> None:
        self.heads: dict[str, str] = {}
        self.tags: dict[str, str] = {}
        self.latest = ""  # release
        self.archives: dict[str, bytes] = {}
        self.down = False
        self.asked: list[str] = []
        self.github = GitHub(httpx.MockTransport(self._answer))

    def push(self, commit: str, files: dict[str, bytes], branch: str = "main") -> None:
        self.heads[branch] = commit * 40
        self.archives[commit * 40] = pack(files, f"r-{commit}/demo/")

    def _answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.asked.append(path)
        if self.down:
            return httpx.Response(403)
        if request.url.host == "codeload.github.com":
            data = self.archives[path.rsplit("/", 1)[1]]
            return httpx.Response(200, stream=httpx.ByteStream(data))
        path = path.removeprefix("/repos/o/r/")
        if path == "releases/latest" and self.latest:
            return httpx.Response(200, json={"tag_name": self.latest})
        if path.startswith("git/ref/heads/"):
            known = path.removeprefix("git/ref/heads/") in self.heads
            return httpx.Response(200 if known else 404, json={})
        ref = path.removeprefix("commits/")
        every = {"HEAD": self.heads.get("main", ""), **self.heads, **self.tags}
        every |= {c: c for c in self.archives}
        return httpx.Response(200, text=every[ref]) if ref in every else httpx.Response(404)


@pytest.fixture
def repo(client: TestClient) -> Repo:
    found = Repo()
    found.push("a", package())
    runtime(client).plugin_import.github = found.github
    return found


def import_link(client: TestClient, rest: str = "") -> None:
    address = send(client, link=f"https://github.com/o/r{rest}").json()["drawer"]
    assert confirm(client, address).json() == {"done": True}


def look(client: TestClient) -> str:
    data = {"csrf": csrf_from(client, "/plugins")}
    return client.post("/plugins/import/updates", data=data).text


UPDATE = "/plugins/import/updates/demo"


@pytest.mark.parametrize(
    ("new", "old", "newer"),
    [
        ("1.10", "1.9", True),
        ("1.0", "1", False),
        ("v2", "1.5", True),
        ("1.0", "1.1", False),
        ("1.0-b2", "1.0-b1", True),
        ("1.0-b1", "1.0-b1", False),
    ],
)
def test_which_version_is_newer(new: str, old: str, newer: bool) -> None:
    assert is_newer(new, old) is newer


def test_an_update_from_the_default_branch(client: TestClient, repo: Repo) -> None:
    assert "/plugins/import/updates" not in client.get("/plugins").text  # nothing to look at
    import_link(client)
    assert "up to date" in look(client) and UPDATE not in client.get("/plugins").text
    repo.push("b", package())
    assert "the version is still 1.0" in look(client)
    repo.push("c", package("1.1"))
    page = look(client)
    assert "Demo 1.1 is available" in page and "&#8627; 1.1" in page and UPDATE in page
    asked = len(repo.asked)
    look(client)
    assert len(repo.asked) == asked + 1  # the same commit is not downloaded again

    review = drawer_get(client, UPDATE).text
    assert "Update to 1.1" in review and "1.0 &#8627; <strong>1.1</strong>" in review
    rt = runtime(client)
    assert rt.plugins.found["demo"].manifest.version == "1.0"  # until it is confirmed
    address = re.search(r'action="(/plugins/import/[^"]+)"', review)
    assert address and confirm(client, address[1]).json() == {"done": True}
    assert rt.plugins.found["demo"].manifest.version == "1.1"
    assert rt.plugin_import.origin("demo").commit == "c" * 40
    assert UPDATE not in client.get("/plugins").text
    assert "no update" in drawer_get(client, UPDATE).text


def test_an_update_that_does_not_fit(client: TestClient, repo: Repo) -> None:
    import_link(client, "/tree/main/demo")
    repo.push("b", package("2.0", api_version=f"{MAJOR}.{int(MINOR) + 1}"))
    page = look(client)
    assert "Demo 2.0 cannot be installed yet" in page and "Update Majakka first" in page
    review = drawer_get(client, UPDATE)
    assert "Update Majakka first" in review.text and "Update to" not in review.text
    repo.push("c", package("2.0", id="other"))
    assert "&#39;other&#39;" in look(client)
    assert "&#39;other&#39;" in drawer_get(client, UPDATE).text
    repo.push("d", {"__init__.py": b"", "manifest.json": b"["})
    assert "cannot be imported" in look(client)


def test_releases_tags_and_commits(client: TestClient, repo: Repo) -> None:
    repo.tags["v1"] = "a" * 40
    import_link(client, "/releases/tag/v1")
    repo.push("b", package("1.1"))
    assert "stays at v1" in look(client)  # the branch is not what was asked for
    repo.tags["v1.1"], repo.latest = "b" * 40, "v1.1"
    assert "Demo 1.1 is available" in look(client)
    assert "v1.1, commit" in drawer_get(client, UPDATE).text

    import_link(client, f"/commit/{'a' * 40}")
    assert "No update for Demo" in look(client)


def test_github_that_does_not_answer(client: TestClient, repo: Repo) -> None:
    import_link(client)
    repo.push("b", package("1.1"))
    look(client)
    repo.down = True
    page = look(client)
    assert "could not be checked" in page and UPDATE in page  # what was known stays
    assert "60 an hour" in drawer_get(client, UPDATE).text


def test_looking_by_itself(client: TestClient, repo: Repo) -> None:
    import_link(client)
    updates, call = runtime(client).plugin_updates, client.portal.call  # type: ignore[union-attr]

    def due() -> int:
        async def check() -> int:
            return len(await updates.check(only_due=True))

        return call(check)  # type: ignore[no-any-return]

    assert due() == 1 and due() == 0  # once a day
    system = runtime(client).system
    for value, on in (("off", False), ("", False), ("on", True)):  # "": not sent, as it is
        data = {"plugin_updates": value, "csrf": csrf_from(client, "/settings/general")}
        assert client.post("/settings/general", data=data).status_code == 200
        assert system.plugin_updates is on and updates._enabled() is on


def test_a_plugin_from_a_file_has_no_updates(client: TestClient) -> None:
    install(client, package())
    assert "/plugins/import/updates" not in client.get("/plugins").text
    assert "no update" in drawer_get(client, UPDATE).text
    assert drawer_get(client, "/plugins/import/updates/apt").status_code == 404


def test_only_administrators_update(operator_client: TestClient) -> None:
    assert drawer_get(operator_client, UPDATE).status_code == 403
    data = {"csrf": csrf_from(operator_client, "/plugins")}
    assert operator_client.post("/plugins/import/updates", data=data).status_code == 403
