"""Workflows: what plugins offer, saving, the editor, and running the steps."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import csrf_from, drawer_get
from majakka.core.models import Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    FieldType,
    InputField,
    Plugin,
    PluginManifest,
)
from majakka.core.plugins.manager import LoadedPlugin

EVIL = "</script><script>alert(1)</script>"


ICON = "<path d='M4 4h16'/>"


class LabPlugin(Plugin):
    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon=ICON,
        capabilities=["networking"],
        id="lab_tools",
        short_name="lab",
        long_name="Lab tools",
        version="1",
        uses_hosts=True,
        default_tag="apt",  # the tag of t1
        actions=[
            ActionSpec(
                short_name="rename",
                name="Rename",
                description=EVIL,
                uses_hosts=True,
                workflow=True,
                timeout_seconds=1,
                inputs=[
                    InputField(name="domain", label="Domain", required=True),
                    InputField(name="ttl", label="TTL", type=FieldType.NUMBER, min=1, max=99),
                ],
            ),
            ActionSpec(
                short_name="announce",
                name="Announce",
                workflow=True,
                inputs=[InputField(name="domain", label="Domain", required=True)],
            ),
            ActionSpec(short_name="hidden", name="Not for workflows"),
        ],
    )

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, dict[str, Any]]] = []

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        self.calls.append((action, host.id if host else None, inputs))
        if inputs["domain"] == "broken":
            raise RuntimeError("no route")
        if inputs["domain"] == "refused":
            return ActionResult(ok=False, message="Refused.")
        if inputs["domain"] == "slow":
            await asyncio.sleep(30)
        return ActionResult(message="Done.", output="<b>log</b>")


@pytest.fixture
def lab(client: TestClient) -> LabPlugin:
    plugin = LabPlugin()
    _rt(client).plugins.plugins["lab_tools"] = LoadedPlugin(plugin, "test")
    return plugin


def _rt(c: TestClient) -> Any:
    return c.app.state.runtime  # type: ignore[attr-defined]


def _step(action: str = "rename", hosts: tuple[str, ...] = ("t1",), **inputs: Any) -> Any:
    chosen = list(hosts) if action == "rename" else []
    given = inputs or {"domain": "example.lan"}
    return {"plugin": "lab_tools", "action": action, "hosts": chosen, "inputs": given}


def _create(c: TestClient, *steps: Any, name: str = "Move") -> str:
    r = c.post("/api/workflows", json={"name": name, "steps": list(steps)})
    assert r.status_code == 201, r.text
    return r.json()["id"]  # type: ignore[no-any-return]


def _run(c: TestClient, workflow_id: str) -> dict[str, Any]:
    r = c.post(f"/api/workflows/{workflow_id}/run")
    assert r.status_code == 202

    async def settle() -> None:
        for task in list(_rt(c).jobs._tasks):
            await task

    c.portal.call(settle)  # type: ignore[union-attr]
    return c.get(f"/api/jobs/{r.json()['job_id']}").json()  # type: ignore[no-any-return]


def _log(c: TestClient, log: str, area: str) -> list[dict[str, Any]]:
    return c.get(f"/api/{log}", params={"area": area}).json()["entries"]  # type: ignore[no-any-return]


def test_plugins_advertise_actions(client: TestClient, lab: LabPlugin) -> None:
    found = {a["label"]: a for a in client.get("/api/actions").json()}
    assert {"apt.check", "apt.install", "lab.rename", "lab.announce"} <= found.keys()
    assert "apt.search" not in found  # only for its page
    assert [i["name"] for i in found["lab.rename"]["inputs"]] == ["domain", "ttl"]


def test_create_change_delete(client: TestClient, lab: LabPlugin) -> None:
    c = client
    made = _create(c, _step(domain="example.lan", ttl="5"), _step("announce"))
    path = f"/api/workflows/{made}"
    steps = c.get(path).json()["steps"]
    assert steps[0]["inputs"] == {"domain": "example.lan", "ttl": 5}
    body = {"name": "Move it", "steps": [steps[1]]}
    assert c.put(path, json=body).json()["steps"] == [steps[1]]
    assert c.put(path, json=body).status_code == 200  # no change, so no entry
    assert "Move it" in c.get("/workflows").text
    assert c.delete(path).status_code == 204
    assert c.get(path).status_code == c.delete(path).status_code == 404
    assert c.post(f"{path}/run").status_code == c.put(path, json=body).status_code == 404
    assert [(e["action"], e["detail"]) for e in _log(c, "audit", "workflow")] == [
        ("workflow.delete", {}),
        ("workflow.edit", {"changed": ["name", "steps"], "steps": ["lab_tools.announce"]}),
        ("workflow.add", {"steps": ["lab_tools.rename", "lab_tools.announce"]}),
    ]


@pytest.mark.parametrize(
    ("step", "problem"),
    [
        (None, "at least 1"),
        ({**_step(), "plugin": "nope"}, "no enabled plugin"),
        ({**_step(), "action": "hidden"}, "no enabled plugin"),
        (_step(hosts=()), "at least one host"),
        (_step(hosts=("gone",)), "does not exist"),
        (_step(hosts=("web",)), "web is not used by the plugin"),
        ({**_step("announce"), "hosts": ["t1"]}, "does not use hosts"),
        (_step(ttl=5), "Domain: enter a value"),
        (_step(domain="x", ttl=100), "from 1 to 99"),
        (_step(domain="x", other="y"), "no setting other"),
    ],
)
def test_bad_steps_are_refused(client: TestClient, lab: LabPlugin, step: Any, problem: str) -> None:
    host = {"name": "web", "address": "192.0.2.9", "os_type": "linux", "ping": False}
    client.post("/api/hosts", json={**host, "credentials_later": True})
    r = client.post("/api/workflows", json={"name": "x", "steps": [step] if step else []})
    assert r.status_code == 422 and problem in r.text
    assert client.get("/api/workflows").json() == []


def test_steps_run_in_order_and_are_logged(client: TestClient, lab: LabPlugin) -> None:
    c = client
    job = _run(c, _create(c, _step(domain="a", ttl=5), _step("announce", domain="b")))
    assert lab.calls == [
        ("rename", "t1", {"domain": "a", "ttl": 5}),
        ("announce", None, {"domain": "b"}),
    ]
    assert (job["status"], job["kind"], job["requested_by"]) == (
        "succeeded",
        "workflow.run",
        "admin",
    )
    assert [s["status"] for s in job["results"]["steps"]] == ["succeeded", "succeeded"]
    announce, rename = _log(c, "activity", "lab")
    assert (rename["action"], rename["host_id"], rename["actor"]) == ("lab.rename", "t1", "admin")
    assert rename["detail"] == {"domain": "a", "ttl": 5, "result": "Done."}
    assert (announce["action"], announce["host_id"]) == ("lab.announce", None)
    started = _log(c, "activity", "workflow")[0]
    assert (started["subject"], started["job_id"]) == ("Move", job["id"])
    page = c.get(f"/jobs/{job['id']}").text
    assert "Workflow: Move" in page and "t1.example.lan" in page and "lab.rename" in page
    assert "&lt;b&gt;log" in page and "<b>log" not in page
    assert "Workflow: Move" in c.get("/dashboard/panels/_core/job_list").text
    assert "Workflow: Move" in c.get("/dashboard/panels/_core/jobs").text


@pytest.mark.parametrize(
    ("domain", "message"),
    [("broken", "no route"), ("refused", "Refused."), ("slow", "took too long")],
)
def test_the_rest_is_skipped_after_a_failure(
    client: TestClient, lab: LabPlugin, domain: str, message: str
) -> None:
    c = client
    job = _run(c, _create(c, _step("announce"), _step(domain=domain), _step("announce")))
    steps = job["results"]["steps"]
    assert [s["status"] for s in steps] == ["succeeded", "failed", "skipped"]
    assert job["status"] == "partial" and len(lab.calls) == 2
    assert message in steps[1]["hosts"]["t1"]["message"]
    failed = _log(c, "activity", "lab")[0]
    assert (failed["action"], failed["outcome"]) == ("lab.rename", "failure")
    assert c.get(f"/jobs/{job['id']}").status_code == 200
    assert _run(c, _create(c, _step(domain=domain)))["status"] == "failed"


def test_a_plugin_never_gets_a_host_it_no_longer_uses(client: TestClient, lab: LabPlugin) -> None:
    c = client
    workflow = _create(c, _step())
    c.put("/api/plugins/lab_tools/tag", json={"tag": None})
    job = _run(c, workflow)
    assert job["status"] == "failed" and lab.calls == []
    assert "not set to use this host" in job["results"]["steps"][0]["hosts"]["t1"]["message"]


def test_steps_of_a_plugin_that_is_off_stay(client: TestClient, lab: LabPlugin) -> None:
    c = client
    workflow = _create(c, _step())
    steps = c.get(f"/api/workflows/{workflow}").json()["steps"]
    del _rt(c).plugins.plugins["lab_tools"]
    assert "lab_tools.rename (not available)" in c.get("/workflows").text
    assert drawer_get(c, f"/workflows/{workflow}/edit").status_code == 200
    body = {"name": "Renamed", "steps": steps}
    assert c.put(f"/api/workflows/{workflow}", json=body).status_code == 200
    job = _run(c, workflow)
    assert job["status"] == "failed"
    assert "No enabled plugin offers" in job["results"]["steps"][0]["hosts"]["t1"]["message"]


# ------------------------------------------------------------------ pages
def _data(page: str) -> Any:
    match = re.search(r'id="workflow-data">(.*?)</script>', page, re.DOTALL)
    assert match
    return json.loads(match[1])


def test_editor(client: TestClient, lab: LabPlugin) -> None:
    c = client
    page = drawer_get(c, "/workflows/new").text
    assert "<script>alert" not in page
    # A browser that goes there gets the drawer over the page.
    r = c.get("/workflows/new", follow_redirects=False)
    assert r.headers["location"] == "/workflows?drawer=%2Fworkflows%2Fnew"
    data = _data(page)
    assert data["hosts"]["lab_tools"] == [{"id": "t1", "name": "t1.example.lan"}]
    assert next(a for a in data["actions"] if a["label"] == "lab.rename")["description"] == EVIL

    def post(path: str, steps: str) -> Any:
        form = {"csrf": csrf_from(c, "/workflows"), "name": "Nightly", "steps": steps}
        return c.post(path, data=form)

    assert "Add at least one action." in post("/workflows/new", "[]").text
    for nonsense in ("", "{}", "[1]"):
        assert "could not be read" in post("/workflows/new", nonsense).text
    r = post("/workflows/new", json.dumps([_step(ttl=5)]))
    assert r.status_code == 400 and "Step 1: Domain: enter a value" in r.text
    assert _data(r.text)["steps"] == [_step(ttl=5)]  # what was entered stays
    assert "Saved Nightly." in post("/workflows/new", json.dumps([_step()])).text
    made = c.get("/api/workflows").json()[0]["id"]
    edit = f"/workflows/{made}/edit"
    assert _data(drawer_get(c, edit).text)["steps"] == [{**_step(), "backup": ""}]
    assert "Saved Nightly." in post(edit, json.dumps([_step("announce")])).text
    assert c.post(f"/workflows/{made}/run").status_code == 400  # no CSRF
    token = {"csrf": csrf_from(c, "/workflows")}
    r = c.post(f"/workflows/{made}/run", data=token, follow_redirects=False)
    assert r.headers["location"].startswith("/jobs/")
    assert "Deleted Nightly." in c.post(f"/workflows/{made}/delete", data=token).text
    assert c.get(edit).status_code == 404


def test_readers_can_only_look(reader_client: TestClient) -> None:
    c = reader_client
    page = c.get("/workflows")
    assert page.status_code == 200 and "/workflows/new" not in page.text
    assert c.get("/api/workflows").status_code == c.get("/api/actions").status_code == 200
    assert c.get("/workflows/new").status_code == 403
    assert (
        c.post("/workflows/x/run").status_code == c.post("/api/workflows/x/run").status_code == 403
    )
    assert c.post("/api/workflows", json={"name": "x", "steps": []}).status_code == 403
