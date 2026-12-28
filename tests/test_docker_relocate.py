"""Moving a compose project to the preferred folder: what is refused, the steps of the job and how
it goes back, and the scripts in a real shell."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from majakka.core.transport.base import CommandResult
from majakka.plugins.docker import relocate
from majakka.plugins.docker.compose import ComposeError
from majakka.plugins.docker.state import HostSettings, HostState, Project
from test_docker import WHERE, FakeDocker, _edit, _panel, _plugin, _press, _save, _settle, _t1
from test_docker import docker as docker
from test_docker import no_registry as no_registry

OLD, NEW, SHOP = "/opt/web", "/srv/stacks/web", "/srv/stacks/shop"
TO = HostSettings(preferred="/srv/stacks")


def _state(*projects: Project) -> HostState:
    return HostState(address="x", read_at=datetime.now(UTC), projects=list(projects))


def test_where_a_project_should_go() -> None:
    web = Project(path=f"{OLD}/compose.yaml", files=[f"{OLD}/compose.yaml"], docker_name="shop")
    assert relocate.destination(web, HostSettings()) == ""
    assert relocate.destination(web, HostSettings(preferred="/opt/")) == ""  # there already
    assert relocate.check(web, _state(web), TO) == NEW
    after = relocate.moved(web, NEW)
    # With the name it runs as: its volumes are named after that.
    assert after.compose_args() == f"-f {NEW}/compose.yaml -p shop"
    # A project that was moved there and does not run is found by its file.
    assert TO.folders_to_read == ["/opt", "/srv", "/srv/stacks"]

    def refused(project: Project, says: str, *others: Project, **settings: Any) -> None:
        wanted = TO.model_copy(update=settings)
        with pytest.raises(ComposeError, match=says):
            relocate.check(project, _state(project, *others), wanted)

    assert relocate.check(web, _state(web), TO, "shop 1".replace(" ", "-")) == "/srv/stacks/shop-1"
    for bad in ("../x", "a/b", ".hidden", "a b", "-x"):
        with pytest.raises(ComposeError, match="folder name"):
            relocate.check(web, _state(web), TO, bad)

    refused(web, "Set the preferred", preferred="")
    refused(web, "already", preferred="/opt")
    refused(web, "is inside", preferred="/opt/web/stacks")
    refused(web, "Another project", Project(path=f"{OLD}/more/compose.yaml"))
    refused(Project(path="/opt/compose.yaml"), "folder of its own")
    refused(Project(path="/data/x/compose.yaml"), "holds projects", folders="/data/x")
    refused(web.model_copy(update={"files": [web.path, "/etc/o.yaml"]}), "also uses /etc/o.yaml")


def test_only_whole_paths_are_moved_in_the_configuration() -> None:
    before = {"a": [f"{OLD}/data", OLD, "/opt/website", 1], "b": f"x{OLD}"}
    assert relocate.as_moved(before, OLD, NEW) == {
        "a": [f"{NEW}/data", NEW, "/opt/website", 1],
        "b": f"x{OLD}",
    }


def test_containers_that_use_the_folder_too() -> None:
    web = Project(path=f"{OLD}/compose.yaml", docker_name="web")
    text = f'web\t/web-1\t"{OLD}/data" \n\t/backup\t"{OLD}/data" \nx\t/x\t"/opt/website" \n'
    assert relocate.other_users(text, web) == ["backup"]


# ------------------------------------------------------------------ the job
class Moving(FakeDocker):
    """With the steps of a move, of which some can go wrong."""

    checked = "ok"
    fails = ""  # a part of the command that does
    lost = ""  # not empty: the host does not answer then
    data = f"{OLD}/data"  # as compose resolves it before the move, and after it:
    data_after = f"{NEW}/data"

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        if self.fails and self.fails in command:
            self.ran.append(command)
            if self.lost:
                raise TimeoutError
            return CommandResult(1, "it broke", "")
        if "config --format json 2>/dev/null" in command and "echo @@" not in command:
            self.ran.append(command)
            there = next((n for n in (NEW, SHOP) if n in command), "")
            data = self.data_after.replace(NEW, there) if there else self.data
            file = self.files.get(f"{there or OLD}/compose.yaml", "")
            written = re.search(r"^name: (.+)$", file, re.MULTILINE)
            # As compose does: -p, or else the file, or else the folder.
            given = re.search(r" -p (\S+)", command)
            name = given[1] if given else written[1] if written else (there or OLD).split("/")[-1]
            config = {"name": name, "services": {"web": {"source": data}}}
            return CommandResult(0, json.dumps(config), "")
        if 'mv -T "$old" "$new"' in command and SHOP in command:
            self.files[f"{SHOP}/compose.yaml"] = self.files[f"{OLD}/compose.yaml"]
        if "echo @@ok" in command:
            assert sudo
            self.ran.append(command)
            return CommandResult(0, f"@@{self.checked}\n", "")
        if command.startswith("ids=$(docker ps -aq --no-trunc) || exit 1"):
            return CommandResult(0, "", "")
        return await super().run(command, timeout=timeout, sudo=sudo)


@pytest.fixture
def moving(
    client: TestClient, docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Any, list[str]]]:
    """Run the job, and return its result with the steps it took."""
    fake = Moving()
    plugin = _plugin(client)

    async def open_(_: Any) -> FakeDocker:
        return fake

    monkeypatch.setattr(plugin.ctx.transports, "open", open_)
    saved = _press(client, "host", "host_settings", host="t1", preferred="/srv/stacks")
    assert saved["ok"]
    _settle(client)

    def run(folder: str = "", **change: str) -> tuple[Any, list[str]]:
        for name, value in change.items():
            setattr(fake, name, value)
        fake.ran.clear()
        inputs = {"project": WHERE["path"], "folder": folder}
        result = client.portal.call(  # type: ignore[union-attr]
            plugin.run_action, "relocate", _t1(client), inputs
        )
        steps = {
            "p web down": "down",
            "p web up -d": "up",
            'mv -T "$old" "$new"': "move",
            'if [ ! -d "$old" ]; then mv -T "$new" "$old"': "undo",
            '[ -d "$old" ] || mv -T "$new" "$old"': "return",
            '&& if [ -d "$old" ]': "finish",
        }
        found = [
            name + (" new" if f"-f {NEW}" in c or f"-f {SHOP}" in c else "")
            for c in fake.ran
            for part, name in steps.items()
            if part in c
        ]
        return result, found

    run.fake = fake  # type: ignore[attr-defined]
    return run


def test_a_project_is_moved(client: TestClient, moving: Any) -> None:
    page = _panel(client, "project", **WHERE)
    if "Move to" not in page:  # it was read for the first time
        page = _panel(client, "project", **WHERE)
    result, steps = moving()
    assert result.ok and result.message.endswith(f"to {NEW}.")
    assert steps == ["down", "move", "up new", "finish"]


def test_a_new_folder_name_keeps_the_name_of_the_project(moving: Any) -> None:
    file = f"{SHOP}/compose.yaml"
    # It fails after the name was written: the file goes back as it was.
    result, steps = moving("shop", fails=f"-f {file} -p web up")
    assert not result.ok and steps[-3:] == ["down new", "undo", "up"]
    assert moving.fake.files[file] == moving.fake.files[f"{OLD}/compose.yaml"]
    result, steps = moving("shop", fails="")
    assert result.ok and result.message == (
        f"Moved web to {SHOP}. Its compose file now has the name web, so it keeps its volumes."
    )
    assert steps == ["down", "move", "up new", "finish"]
    assert "\nname: web\n" in moving.fake.files[file]
    result, _ = moving("no/such")
    assert not result.ok and "folder name" in result.message


def test_the_button_moves_it(client: TestClient, moving: Any) -> None:
    from test_docker import _open_project

    _open_project(client)
    note = "Not in the preferred project folder, /srv/stacks"
    assert note in _panel(client, "projects")
    page = _panel(client, "project", **WHERE)
    assert "not in the preferred folder /srv/stacks" in page
    form = _edit(client)
    assert "Move to /srv/stacks/" in form and 'value="web"' in form
    ask = _save(client, move="true", folder="web")["ask"]
    assert "It stops while it is moved" in ask["text"] and ask["changes"]  # as the file now says
    assert _save(client, move="true", folder="../x")["errors"].keys() == {"folder"}
    assert _save(client, move="true", name="shop")["errors"].keys() == {"name"}
    body = _save(client, move="true", folder="web", confirmed="true")
    assert body["ok"] and body["toast"]["job"] and body["href"] == "/plugins/docker"
    _settle(client)
    assert _press(client, "host", "host_settings", host="t1", preferred="")["ok"]
    _settle(client)
    _open_project(client)
    assert "Move to" not in _edit(client)
    assert "Not in the preferred" not in _panel(client, "projects")


def test_it_goes_back_when_something_fails(moving: Any) -> None:
    result, steps = moving(fails='mv -T "$old" "$new"')
    assert not result.ok and "could not be moved" in result.message
    assert steps == ["down", "move", "return", "up"]  # which does nothing if it is there
    result, steps = moving(lost="yes")  # not known how far it got
    assert not result.ok and "did not answer in time" in result.message
    assert steps == ["down", "move", "return", "up"]
    result, steps = moving(fails=f"-f {NEW}/compose.yaml -p web up", lost="")
    assert not result.ok and "did not start in the new folder" in result.message
    assert "as it was" in result.message
    assert steps == ["down", "move", "up new", "down new", "undo", "up"]
    # A path that does not move along, such as ../shared.
    result, steps = moving(fails="", data="/opt/shared", data_after="/srv/stacks/shared")
    assert not result.ok and "outside its folder" in result.message
    assert steps == ["down", "move", "down new", "undo", "up"]
    # A full path into the old folder.
    result, steps = moving(data=f"{OLD}/data", data_after=f"{OLD}/data")
    assert not result.ok and steps[-2:] == ["undo", "up"]


def test_nothing_stops_when_it_cannot_be_moved(moving: Any) -> None:
    for problem in relocate.PROBLEMS:
        result, steps = moving(checked=problem)
        assert not result.ok and steps == [], problem
    result, steps = moving(checked="ok", fails="config --format json 2>/dev/null")
    assert not result.ok and "Compose does not accept" in result.message and steps == []


# ------------------------------------------------------------------ the scripts themselves
def _sh(script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=30)


@pytest.mark.skipif(sys.platform != "linux", reason="needs a Linux shell with GNU tools")
@pytest.mark.parametrize("copied", [False, True])
def test_the_scripts(tmp_path: Path, copied: bool) -> None:
    old, new = tmp_path / "it's here" / "web app", tmp_path / "new stacks" / "web app"
    old.mkdir(parents=True)
    (old / "compose.yaml").write_text("x")
    (old / ".env").write_text("y")
    a, b = str(old), str(new)
    # On one file system it is renamed. For the other way, pretend that there are two.
    two = 'stat() { case "$3" in *"new stacks"*) echo 2;; *) echo 1;; esac; }; ' if copied else ""

    assert _sh(relocate.check_command(a, b)).stdout == "@@ok\n"
    for undone in (True, False):
        done = _sh(two + relocate.move_command(a, b))
        assert done.returncode == 0, done.stderr
        assert (new / ".env").read_text() == "y" and old.exists() is copied
        assert not Path(b + relocate.COPY).exists()
        if undone:
            assert _sh(relocate.undo_command(a, b)).returncode == 0
            assert (old / ".env").read_text() == "y" and not new.exists()
    if not copied:
        assert _sh(relocate.return_command(a, b)).returncode == 0 and old.exists()
        assert _sh(relocate.return_command(a, b)).returncode == 0 and old.exists()
        assert _sh(relocate.move_command(a, b)).returncode == 0
    assert _sh(relocate.finish_command(a, b)).returncode == 0
    assert (new / "compose.yaml").exists() and not old.exists()

    assert _sh(relocate.check_command(a, b)).stdout == "@@missing\n"
    old.mkdir()
    assert _sh(relocate.check_command(a, b)).stdout == "@@taken\n"
    # What is there already is never touched.
    assert _sh(relocate.move_command(a, b)).returncode != 0
    assert (new / "compose.yaml").exists() and old.exists()
    link = tmp_path / "link"
    link.symlink_to(old)
    assert _sh(relocate.check_command(str(link), b + "2")).stdout == "@@link\n"
    assert _sh(relocate.check_command("/proc", b + "2")).stdout == "@@mount\n"
    assert _sh(relocate.check_command("/", b + "2")).stdout in ("@@mount\n", "@@inner\n")
    assert _sh(relocate.check_command("/root", b + "2")).stdout in ("@@home\n", "@@missing\n")


def test_the_type_of_a_project_moves_with_it(client: TestClient, moving: Any) -> None:
    assert _save(client, type="build")["ok"]
    result, _ = moving()
    assert result.ok
    kinds = client.portal.call(_plugin(client)._kinds)  # type: ignore[union-attr]
    assert kinds == {"t1": {f"{NEW}/compose.yaml": "build"}}
