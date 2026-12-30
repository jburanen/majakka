"""Workflows: what plugins offer, saving, the editor, and running the steps."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from conftest import IN_DRAWER, csrf_from, drawer_get
from majakka.core.jobs import workflow_chain
from majakka.core.models import Event, Host
from majakka.core.plugins import (
    ActionResult,
    ActionSpec,
    FieldType,
    InputField,
    ListSpec,
    Plugin,
    PluginManifest,
    Suggest,
    Suggestion,
)
from majakka.core.plugins.manager import LoadedPlugin
from majakka.core.workflow_spec import IfStep
from majakka.web.workflow_diagram import INLINE_H, INLINE_W, MAX_LINES, flow, inline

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
        lists=[ListSpec(id="rules", name="Rules", description="Who gets in.")],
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
                inputs=[
                    InputField(name="domain", label="Domain", required=True),
                    InputField(name="loud", label="Loud", type=FieldType.BOOL),
                    InputField(name="place", label="Place", suggest=Suggest.PLUGIN),
                    InputField(name="hostname", label="Name"),
                ],
            ),
            ActionSpec(short_name="hidden", name="Not for workflows"),
            ActionSpec(
                short_name="look",
                name="Look for a name",
                workflow=True,
                reads_only=True,
                answers="a name is there",
                fails_with="must",
                inputs=[
                    InputField(name="domain", label="Domain", required=True),
                    InputField(name="must", label="Must", type=FieldType.BOOL, default=True),
                ],
            ),
            ActionSpec(
                short_name="look_at",
                name="Look on a host",
                uses_hosts=True,
                workflow=True,
                reads_only=True,
                answers="a file is there",
                inputs=[InputField(name="domain", label="Domain", required=True)],
            ),
        ],
    )

    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None, dict[str, Any]]] = []
        self.rules = ["inside", "everyone"]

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
        if action.startswith("look"):
            there = {"there": True, "gone": False}.get(inputs["domain"])
            ok = there is not False or not inputs.get("must", False)
            return ActionResult(ok=ok, message=f"Looked for {inputs['domain']}.", answer=there)
        return ActionResult(message="Done.", output="<b>log</b>")

    async def list_values(self, list_id: str) -> list[Suggestion]:
        if "broken" in self.rules:
            raise RuntimeError("oops")
        return [Suggestion(value=r, label=f"<{r}>") for r in self.rules]

    async def suggestions(self, action: str, field: str, hosts: Any) -> list[Suggestion]:
        if self.calls:
            raise RuntimeError("oops")
        return [Suggestion(value="here"), Suggestion(value="here"), Suggestion(value="there")]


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


def _saved(id: str = "s1", **more: Any) -> dict[str, Any]:
    return {"kind": "action", "id": id, "on_failure": "stop", "backup": "", **_step(), **more}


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
    page = c.get("/workflows/new", follow_redirects=False).text  # a page, not a drawer
    assert "<script>alert" not in page and 'id="sidebar"' in page
    data = _data(page)
    assert data["hosts"]["lab_tools"] == ["t1"]
    (known,) = data["all_hosts"]
    assert (known["id"], known["name"], known["window"]) == ("t1", "t1.example.lan", False)
    assert known["tags"] and "lab_tools" in known["plugins"] and known["os_type"] == "linux"
    assert data["host_plugins"]["lab_tools"] == "Lab tools" and data["os_types"]["linux"]
    assert next(a for a in data["actions"] if a["label"] == "lab.rename")["description"] == EVIL

    def post(path: str, steps: str) -> Any:
        form = {"csrf": csrf_from(c, "/workflows"), "name": "Nightly", "steps": steps}
        return c.post(path, data=form)

    assert 'data-icon="plugin:lab_tools"' in page and data["name"] == ""
    assert "Add at least one action." in post("/workflows/new", "[]").text
    empty = {"kind": "group", "match": "any", "conditions": []}
    for condition in (empty, {**empty, "conditions": [empty]}):
        r = post("/workflows/new", json.dumps([_if() | {"condition": condition}]))
        assert "add at least one condition" in r.text
        assert _data(r.text)["name"] == "Nightly"
    for nonsense in ("", "{}", "[1]"):
        assert "could not be read" in post("/workflows/new", nonsense).text
    r = post("/workflows/new", json.dumps([_step(ttl=5)]))
    assert r.status_code == 400 and "Step 1: Domain: enter a value" in r.text
    assert _data(r.text)["steps"] == [_step(ttl=5)]  # what was entered stays
    assert "Saved Nightly." in post("/workflows/new", json.dumps([_step()])).text
    made = c.get("/api/workflows").json()[0]["id"]
    edit = f"/workflows/{made}/edit"
    page = c.get(edit).text
    assert _data(page)["steps"] == [_saved()] and '<span class="name">Nightly</span>' in page
    assert "Saved Nightly." in post(edit, json.dumps([_step("announce")])).text
    assert c.post(f"/workflows/{made}/run").status_code == 400  # no CSRF
    token = {"csrf": csrf_from(c, "/workflows")}
    r = c.post(f"/workflows/{made}/run", data=token, follow_redirects=False)
    assert r.headers["location"].startswith("/jobs/")
    assert "Deleted Nightly." in c.post(f"/workflows/{made}/delete", data=token).text
    assert c.get(edit).status_code == 404


def test_a_description_has_lines(client: TestClient, lab: LabPlugin) -> None:
    text = "\r\n".join(["x" * 99] * 10)  # 999 characters, as a browser counts them
    form = {"name": "Long", "description": text, "steps": json.dumps([_step()])}
    r = client.post("/workflows/new", data=form | {"csrf": csrf_from(client, "/workflows")})
    assert "Saved Long." in r.text
    assert client.get("/api/workflows").json()[0]["description"] == text.replace("\r", "")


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


# ------------------------------------------------------------------ variables
def _made(c: TestClient, steps: list[Any], **more: Any) -> Any:
    return c.post("/api/workflows", json={"name": "Flow", "steps": steps, **more})


def _start(c: TestClient, workflow_id: str, **variables: Any) -> Any:
    """The job, or the answer if it did not start."""
    r = c.post(f"/api/workflows/{workflow_id}/run", json={"variables": variables})
    if r.status_code != 202:
        return r
    _settle(c)
    return c.get(f"/api/jobs/{r.json()['job_id']}").json()


def _settle(c: TestClient) -> None:
    async def settle() -> None:
        while tasks := list(_rt(c).jobs._tasks):
            await asyncio.gather(*tasks)

    c.portal.call(settle)  # type: ignore[union-attr]


def _if(*conditions: Any, match: str = "all", then: Any = (), otherwise: Any = ()) -> Any:
    group = {"match": match, "conditions": list(conditions)}
    return {"kind": "if", "condition": group, "then": list(then), "otherwise": list(otherwise)}


def _is(left: str, right: str = "", op: str = "eq") -> Any:
    return {"left": left, "op": op, "right": right}


def test_variables_fill_in_the_inputs(client: TestClient, lab: LabPlugin) -> None:
    c = client
    variables = [
        {"name": "zone", "value": "example.lan"},
        {"name": "ttl", "type": "number", "ask": True},
        {"name": "loud", "type": "bool", "value": True},
        {"name": "servers", "type": "hosts", "ask": True, "value": ["t1"]},
        {"name": "new", "type": "host", "ask": True, "required": False},
    ]
    steps = [
        _step(hosts=("{{servers}}",), domain="www.{{ zone }}", ttl="{{ttl}}"),
        _step("announce", domain="{{this}}"),
    ]
    r = _made(c, steps, variables=variables)
    assert r.status_code == 422 and "Step 2: there is no variable this." in r.text
    steps[1]["inputs"] = {
        "domain": "{{new.address}}/{{new}}",
        "loud": "{{loud}}",
        "place": "{{new}}",
    }
    r = _made(c, [*steps, _step(domain="{{this_host.address}}")], variables=variables)
    assert r.status_code == 201, r.text
    made = r.json()["id"]
    # They stay as they were entered.
    assert r.json()["steps"][0]["inputs"] == {"domain": "www.{{ zone }}", "ttl": "{{ttl}}"}

    assert "ttl: enter a value" in _start(c, made).text
    assert "a whole number" in _start(c, made, ttl="soon").text
    assert "does not exist" in _start(c, made, ttl=5, new="gone").text
    assert "does not ask for zone" in _start(c, made, ttl=5, zone="other.lan").text
    assert lab.calls == []
    job = _start(c, made, ttl="7", new="t1")
    assert job["status"] == "succeeded", job
    assert lab.calls == [
        ("rename", "t1", {"domain": "www.example.lan", "ttl": 7}),
        (
            "announce",
            None,
            {"domain": "192.0.2.1/t1.example.lan", "loud": True, "place": "t1.example.lan"},
        ),
        ("rename", "t1", {"domain": "192.0.2.1"}),
    ]
    assert job["params"]["hosts"] == ["t1"]
    assert job["params"]["variables"]["servers"] == "t1.example.lan"
    page = c.get(f"/jobs/{job['id']}").text
    assert "www.example.lan" in page and "{{ zone }}" not in page
    # A limit of the field that only the run can hurt: the step says so.
    job = _start(c, made, ttl=500)
    assert "from 1 to 99" in job["results"]["steps"][0]["hosts"]["t1"]["message"]


def _rule(**more: Any) -> Any:
    return {"name": "rule", "type": "select", "source": "lab_tools.rules", **more}


def test_a_plugin_provides_a_list(client: TestClient, lab: LabPlugin) -> None:
    c = client
    steps = [_step("announce", domain="{{rule}}")]
    made = _made(c, steps, variables=[_rule(ask=True)]).json()
    (variable,) = made["variables"]
    assert variable["source"] == "lab_tools.rules" and variable["choices"] == []  # not stored
    (offered,) = [x for x in _editor_lists(c, made["id"]) if x["source"] == "lab_tools.rules"]
    assert offered["name"] == "Lab tools: Rules"
    assert [v["value"] for v in offered["values"]] == ["inside", "everyone"]
    form = drawer_get(c, f"/workflows/{made['id']}/run").text
    assert '<option value="inside">inside (&lt;inside&gt;)</option>' in form
    assert "is not in the list" in _start(c, made["id"], rule="later").text
    lab.rules.append("later")  # each run uses what is in it then
    assert _start(c, made["id"], rule="later")["status"] == "succeeded"
    assert lab.calls[-1][2]["domain"] == "later"
    data = {"csrf": csrf_from(c, "/workflows"), "v.rule": "nope"}
    r = c.post(f"/workflows/{made['id']}/run", data=data, headers=IN_DRAWER)
    assert r.status_code == 400 and "nope is not in the list" in r.text
    lab.rules.append("broken")
    assert "not available now" in _start(c, made["id"], rule="inside").text
    assert "not available now" in drawer_get(c, f"/workflows/{made['id']}/run").text


def _editor_lists(c: TestClient, workflow_id: str) -> Any:
    return _data(c.get(f"/workflows/{workflow_id}/edit").text)["lists"]


def test_bad_lists_are_refused(client: TestClient, lab: LabPlugin) -> None:
    def said(**more: Any) -> str:
        return str(_made(client, [_step()], variables=[_rule(**more)]).text)

    assert "is not in the list" in said(value="nope")
    assert "no enabled plugin has the list lab_tools.nope" in said(
        source="lab_tools.nope", ask=True
    )
    assert "has choices of its own" in said(choices=["a"], ask=True)
    assert "only a list has them" in said(type="text", ask=True)
    assert _made(client, [_step()], variables=[_rule(value="inside")]).status_code < 300


def test_a_value_is_never_read_as_a_reference(client: TestClient, lab: LabPlugin) -> None:
    variables = [{"name": "a", "ask": True}, {"name": "b", "value": "secret-ish"}]
    made = _made(client, [_step("announce", domain="{{a}}")], variables=variables).json()["id"]
    _start(client, made, a="{{b}}")
    assert lab.calls == [("announce", None, {"domain": "{{b}}"})]
    # Nor is anything in the jobs that plugins start.
    lab.calls.clear()

    async def start() -> None:
        await _rt(client).jobs.start_action("lab_tools", "announce", (), {"domain": "{{x}}"})

    client.portal.call(start)  # type: ignore[union-attr]
    _settle(client)
    assert lab.calls == [("announce", None, {"domain": "{{x}}"})]


@pytest.mark.parametrize(
    ("variables", "inputs", "problem"),
    [
        ([{"name": "x"}], {}, "Variable x: enter a value"),
        ([{"name": "x", "value": 1}, {"name": "x", "value": 2}], {}, "two variables"),
        ([{"name": "this_host", "value": "x"}], {}, "Majakka uses itself"),
        ([{"name": "Upper", "value": "x"}], {}, "pattern"),
        ([{"name": "x", "type": "select", "value": "a"}], {}, "needs choices"),
        ([{"name": "x", "type": "select", "choices": ["b"], "value": "a"}], {}, "from the list"),
        ([{"name": "x", "type": "host", "value": "gone"}], {}, "does not exist"),
        ([{"name": "x", "value": "y"}], {"loud": "{{x}}"}, "a yes or no"),
        ([{"name": "x", "value": "y"}], {"place": "{{x.address}}"}, "has no address"),
        ([], {"place": "{{this_host.name}}"}, "only for actions that run on hosts"),
        ([{"name": "x", "ask": True, "required": False}], {"domain": "{{y}}"}, "no variable y"),
    ],
)
def test_bad_variables_are_refused(
    client: TestClient, lab: LabPlugin, variables: Any, inputs: Any, problem: str
) -> None:
    r = _made(client, [_step("announce", **{"domain": "a", **inputs})], variables=variables)
    assert r.status_code == 422 and problem in r.text


def test_a_static_value_is_checked_with_the_step(client: TestClient, lab: LabPlugin) -> None:
    c = client
    ttl = {"name": "ttl", "type": "number", "value": 5}
    steps = [_step(domain="a", ttl="{{ttl}}")]
    made = _made(c, steps, variables=[ttl]).json()
    body = {k: v for k, v in made.items() if k != "id"}
    body["variables"][0]["value"] = 500  # the step itself did not change
    r = c.put(f"/api/workflows/{made['id']}", json=body)
    assert r.status_code == 422 and "from 1 to 99" in r.text
    body["variables"] = []
    r = c.put(f"/api/workflows/{made['id']}", json=body)
    assert r.status_code == 422 and "no variable ttl" in r.text


# ------------------------------------------------------------------ conditions
def _look(domain: str, *hosts: str, **more: Any) -> Any:
    action = "look_at" if hosts else "look"
    here = {"plugin": "lab_tools", "action": action, "hosts": list(hosts)}
    return {"kind": "check", **here, "inputs": {"domain": domain}, **more}


@pytest.mark.parametrize(
    ("conditions", "match", "expected"),
    [
        ([_look("there")], "all", "yes"),
        ([_look("gone")], "all", "no"),  # and the step does not fail
        ([_look("gone")], "none", "yes"),
        ([_look("gone"), _look("there")], "any", "yes"),
        ([_look("{{zone}}")], "all", "yes"),
        ([_look("there", "t1")], "all", "yes"),
        ([_look("gone", "{{servers}}")], "all", "no"),
        # What is certain already is not looked up.
        ([_is("zone", "x"), _look("broken")], "all", "no"),
        ([{"match": "any", "conditions": [_look("there"), _look("broken")]}], "all", "yes"),
    ],
)
def test_a_plugin_answers_a_condition(
    client: TestClient, lab: LabPlugin, conditions: Any, match: str, expected: str
) -> None:
    variables = [
        {"name": "zone", "value": "there"},
        {"name": "servers", "type": "hosts", "value": ["t1"]},
    ]
    step = _if(*conditions, match=match, then=[_announce("yes")], otherwise=[_announce("no")])
    r = _made(client, [step], variables=variables)
    assert r.status_code == 201, r.text
    job = _start(client, r.json()["id"])
    assert job["status"] == "succeeded", job
    assert [i["domain"] for a, _, i in lab.calls if a == "announce"] == [expected]
    assert not any(i["domain"] == "broken" for _, _, i in lab.calls)


@pytest.mark.parametrize("domain", ["unknown", "broken", "refused"])
@pytest.mark.parametrize("match", ["all", "none"])
def test_no_answer_is_neither_yes_nor_no(
    client: TestClient, lab: LabPlugin, domain: str, match: str
) -> None:
    step = _if(_look(domain), match=match, then=[_announce("yes")], otherwise=[_announce("no")])
    job = _start(client, _made(client, [step, _announce("after")]).json()["id"])
    said = job["results"]["steps"][0]
    assert job["status"] == "failed" and said["status"] == "failed"
    assert f"Could not find out if a name is there ({domain})" in said["outcome"]["message"]
    assert [a for a, _, _ in lab.calls] == ["look"]


def test_a_check_in_the_job_and_the_editor(client: TestClient, lab: LabPlugin) -> None:
    c = client
    made = _made(c, [_if(_look("gone", "t1"), _look("gone"), match="any")]).json()
    # Whether "no" is a mistake is not a question here.
    assert made["steps"][0]["condition"]["conditions"][1] == _look("gone")
    job = _start(c, made["id"])
    outcome = job["results"]["steps"][0]["outcome"]
    assert outcome["message"] == "No: a file is there (gone) or a name is there (gone)"
    assert outcome["output"] == "t1.example.lan: Looked for gone.\nLooked for gone."
    assert job["params"]["hosts"] == ["t1"]
    log = c.get("/api/activity").json()["entries"]
    assert {"lab.look", "lab.look_at"} <= {e["action"] for e in log}
    data = _data(c.get(f"/workflows/{made['id']}/edit").text)
    assert data["steps"] == made["steps"]
    found = {a["short_name"]: (a["answers"], a["fails_with"]) for a in data["actions"]}
    assert found["look"] == ("a name is there", "must") and found["rename"] == ("", "")


def test_the_table_shows_the_plugins(client: TestClient, lab: LabPlugin) -> None:
    c = client
    icon = '<a href="/plugins/apt" title="Apt Packages">'
    made = _made(c, [_if(_look("gone"))]).json()
    page = c.get("/workflows").text
    assert '<span title="Lab tools">' in page and icon not in page
    del _rt(c).plugins.plugins["lab_tools"]  # as for hosts: not one that is off
    assert made["id"] in (page := c.get("/workflows").text) and "Lab tools" not in page


@pytest.mark.parametrize(
    ("condition", "problem"),
    [
        (_look("x", action="announce"), "no enabled plugin can check lab_tools.announce"),
        (_look("x", plugin="gone"), "no enabled plugin can check gone.look"),
        (_look(""), "Domain"),
        (_look("{{nope}}"), "no variable nope"),
        (_look("x", "nope"), "does not exist"),
        (_look("x", action="look_at"), "at least one host"),
        (_look("x", more=1), "Extra inputs"),
    ],
)
def test_bad_checks_are_refused(
    client: TestClient, lab: LabPlugin, condition: Any, problem: str
) -> None:
    r = _made(client, [_if(condition)])
    assert r.status_code == 422 and problem in r.text, r.text


def test_what_an_action_with_an_answer_needs() -> None:
    switch = [InputField(name="must", label="Must", type=FieldType.BOOL)]
    for given in (
        {"workflow": True, "answers": "x"},
        {"reads_only": True, "answers": "x"},
        {"workflow": True, "reads_only": True, "inputs": switch, "fails_with": "must"},
        {"workflow": True, "reads_only": True, "answers": "x", "fails_with": "must"},
    ):
        with pytest.raises(ValueError, match="answers"):
            ActionSpec(short_name="a", name="A", **given)


def _announce(domain: str, **more: Any) -> Any:
    return {**_step("announce", domain=domain), **more}


@pytest.mark.parametrize(
    ("group", "holds"),
    [
        ([_is("size", "Large")], True),
        ([_is("size", "small")], False),
        ([_is("size", "small", "ne"), _is("n", "5", "ge"), _is("n", "6", "lt")], True),
        ([_is("n", "5", "gt")], False),
        ([_is("n", "5", "le")], True),
        ([_is("on", "yes"), _is("on", "true")], True),
        ([_is("nothing", op="empty"), _is("n", op="not_empty")], True),
        ([_is("on_hosts", "t1.example.lan", "contains")], True),
        ([_is("on_hosts", "t1", "contains")], False),  # the whole name of one of them
        ([_is("size", "arg", "contains"), _is("size", "x", "not_contains")], True),
        ([_is("size", "{{size}}")], True),
        ([{"match": "none", "conditions": [_is("n", "1"), _is("n", "2")]}], True),
        ([{"match": "none", "conditions": [_is("n", "1"), _is("n", "5")]}], False),
        ([{"match": "any", "conditions": [_is("n", "1"), _is("n", "5")]}, _is("on", "no")], False),
    ],
)
def test_conditions(client: TestClient, lab: LabPlugin, group: Any, holds: bool) -> None:
    variables = [
        {"name": "size", "value": "large"},
        {"name": "n", "type": "number", "value": 5},
        {"name": "on", "type": "bool", "value": True},
        {"name": "on_hosts", "type": "hosts", "value": ["t1"]},
        {"name": "nothing", "ask": True, "required": False},
    ]
    flow = [_if(*group, then=[_announce("yes")], otherwise=[_announce("no")]), _announce("after")]
    r = _made(client, flow, variables=variables)
    assert r.status_code == 201, r.text
    job = _start(client, r.json()["id"])
    assert [x[2]["domain"] for x in lab.calls] == ["yes" if holds else "no", "after"]
    assert job["status"] == "succeeded"
    ran, skipped = ("succeeded", "skipped") if holds else ("skipped", "succeeded")
    assert [s["status"] for s in job["results"]["steps"]] == [
        "succeeded",
        ran,
        skipped,
        "succeeded",
    ]
    page = client.get(f"/jobs/{job['id']}")
    assert ("Yes: " if holds else "No: ") in page.text and "otherwise" in page.text


def test_a_condition_on_what_came_of_a_step(client: TestClient, lab: LabPlugin) -> None:
    c = client
    flow = [
        _announce("broken", id="s7", on_failure="continue"),
        _if(
            _is("steps.s7.status", "failed"),
            _is("steps.s7.message", "no route", "contains"),
            then=[_if(_is("steps.s7.output", op="empty"), then=[_announce("fix")])],
            otherwise=[_announce("fine")],
        ),
        _announce("refused"),
        _announce("never"),
    ]
    made = _made(c, flow).json()
    assert [s["id"] for s in made["steps"]] == ["s7", "s1", "s5", "s6"]
    job = _start(c, made["id"])
    assert [x[2]["domain"] for x in lab.calls] == ["broken", "fix", "refused"]
    assert job["status"] == "partial"
    names = [f.what for f in _failures(c, job["id"])]
    assert names == ["Announce", "Announce"]
    assert c.get("/").status_code == c.get("/workflows").status_code == 200


def _failures(c: TestClient, job_id: str) -> Any:
    from majakka.core.db import JobRecord
    from majakka.core.job_results import failures, patched

    async def read() -> Any:
        async with _rt(c).db.session() as s:
            job = await s.get(JobRecord, job_id)
            assert list(patched(job, lambda *_: None)) == []
            return failures(job)

    return c.portal.call(read)  # type: ignore[union-attr]


def test_a_comparison_that_makes_no_sense_fails(client: TestClient, lab: LabPlugin) -> None:
    variables = [{"name": "x", "value": "many"}]
    flow = [_if(_is("x", "5", "gt"), then=[_announce("a")], otherwise=[_announce("b")])]
    job = _start(client, _made(client, flow, variables=variables).json()["id"])
    assert job["status"] == "failed" and lab.calls == []
    assert "many is not a number" in job["results"]["steps"][0]["outcome"]["message"]


@pytest.mark.parametrize(
    ("flow", "problem"),
    [
        ([_if(_is("steps.s2.status", "failed")), _announce("a", id="s2")], "does not come before"),
        ([_announce("a", id="s2"), _if(_is("steps.s2.colour", "x"))], "has no colour"),
        ([_if(_is("", "x"))], "choose what to compare"),
        ([_if(_is("x", "x"))], "no variable x"),
        ([_if()], "at least 1"),
        ([_announce("a", id="s2"), _announce("b", id="s2")], "same id"),
        ([_announce("a", id="x")], "pattern"),
        ([_announce("a")] * 60 + [_if(_is("x"), then=[_announce("a")] * 60)], "at most 100"),
    ],
)
def test_bad_conditions_are_refused(
    client: TestClient, lab: LabPlugin, flow: Any, problem: str
) -> None:
    r = _made(client, flow)
    assert r.status_code == 422 and problem in r.text, r.text


def test_not_too_deep(client: TestClient, lab: LabPlugin) -> None:
    step, group = _announce("a"), _is("x", "x")
    for _ in range(6):
        step = _if(_is("x", "x"), then=[step])
        group = {"match": "all", "conditions": [group]}
    variables = [{"name": "x", "value": "x"}]
    assert "in each other" in _made(client, [step], variables=variables).text
    assert "in each other" in _made(client, [_if(group)], variables=variables).text


# ------------------------------------------------------------------ triggers
def _jobs(c: TestClient) -> Any:
    _settle(c)
    return c.get("/api/jobs").json()


def test_a_schedule_starts_it(client: TestClient, lab: LabPlugin) -> None:
    c = client
    schedule = {"kind": "schedule", "cron": "0 3 * * *"}
    r = _made(c, [_announce("a")], triggers=[{**schedule, "cron": "* * * * *"}])
    assert r.status_code == 422 and "15 minutes" in r.text
    asks = [{"name": "x", "ask": True}]
    r = _made(c, [_announce("a")], variables=asks, triggers=[schedule])
    assert "nobody is there to enter x" in r.text
    off = {**schedule, "enabled": False}
    assert _made(c, [_announce("off")], triggers=[off]).status_code == 201
    made = _made(c, [_announce("a")], triggers=[schedule]).json()["id"]
    triggers = _rt(c).workflow_triggers

    def due(since: datetime, until: datetime) -> None:
        c.portal.call(triggers.due, since, until)  # type: ignore[union-attr]

    three = datetime(2030, 1, 5, 3, tzinfo=UTC)
    due(three - timedelta(minutes=2), three - timedelta(minutes=1))
    assert _jobs(c) == []
    due(three - timedelta(minutes=1), three)
    (job,) = _jobs(c)
    assert (job["requested_by"], job["params"]["trigger"]) == ("system", "Schedule 0 3 * * *")
    assert "Schedule 0 3 * * *" in c.get(f"/jobs/{job['id']}").text
    # Not while it still runs, and not after it is deleted.
    _rt(c).jobs._workflows[made] += 1
    due(three - timedelta(minutes=1), three)
    assert len(_jobs(c)) == 1
    _rt(c).jobs._workflows[made] -= 1
    page = c.get("/workflows").text
    assert "0 3 * * *" in page and "Next: " in page
    c.delete(f"/api/workflows/{made}")
    due(three - timedelta(minutes=1), three)
    assert len(_jobs(c)) == 1


def test_an_event_starts_it(client: TestClient, lab: LabPlugin) -> None:
    c = client
    host = {"name": "server", "type": "host", "ask": True}
    down = {"kind": "event", "event": "host.down", "host_variable": "server"}
    flow = [_announce("{{server.address}}")]
    for wrong in ({"event": "nope"}, {"event": "auth.failed"}, {"host_variable": "x"}):
        r = _made(c, flow, variables=[host], triggers=[down | wrong])
        assert r.status_code == 422 and "Trigger: " in r.text
    assert _made(c, flow, variables=[host], triggers=[down]).status_code == 201

    def publish(host_id: str | None, type: str = "host.down") -> None:
        event = Event(type=type, source="core", host_id=host_id)
        c.portal.call(_rt(c).events.publish, event)  # type: ignore[union-attr]

    publish(None)
    publish("t1", "host.up")
    assert _jobs(c) == []
    publish("t1")
    publish("t1")  # it comes and goes: once is enough for now
    (job,) = _jobs(c)
    assert lab.calls == [("announce", None, {"domain": "192.0.2.1"})]
    assert job["params"]["trigger"] == "Event: A host stopped answering pings"
    assert _log(c, "activity", "lab")[0]["actor"] == "system"


@pytest.mark.parametrize(
    ("hosts", "starts"),
    [
        ({}, True),
        ({"tags": ["APT", "other"]}, True),
        ({"tags": ["other"]}, False),
        ({"names": ["T1.*"]}, True),
        ({"names": ["t?.example.lan"]}, True),
        ({"names": ["t1"]}, False),
        ({"plugins": ["lab_tools"]}, True),
        ({"plugins": ["docker"]}, False),
        ({"os_types": ["linux"], "tags": ["apt"]}, True),
        ({"os_types": ["windows"], "tags": ["apt"]}, False),  # each kind has to fit
    ],
)
def test_an_event_is_for_some_hosts(
    client: TestClient, lab: LabPlugin, hosts: Any, starts: bool
) -> None:
    c = client
    trigger = {"kind": "event", "event": "host.maintenance", "hosts": hosts}
    assert _made(c, [_announce("a")], triggers=[trigger]).status_code == 201

    def publish(host_id: str | None) -> None:
        event = Event(type="host.maintenance", source="core", host_id=host_id)
        c.portal.call(_rt(c).events.publish, event)  # type: ignore[union-attr]

    publish("gone")
    if hosts:
        publish(None)
        assert _jobs(c) == []
    before = len(_jobs(c))
    publish("t1")
    assert len(_jobs(c)) - before == starts


def test_a_workflow_does_not_start_itself(client: TestClient, lab: LabPlugin) -> None:
    c = client
    after = [{"kind": "event", "event": "job.succeeded"}]
    first = _made(c, [_announce("a")], triggers=after).json()["id"]
    _made(c, [_announce("b")], triggers=after)
    _start(c, first)
    # The second one runs after the first, but the first not after the second.
    assert [x[2]["domain"] for x in lab.calls] == ["a", "b"] and len(_jobs(c)) == 2
    assert workflow_chain.get() == ()


# ------------------------------------------------------------------ backups
class BackupPlugin(Plugin):
    """Backs up its own hosts, and installs updates on them."""

    manifest = PluginManifest(
        author="Someone",
        homepage="https://example.com",
        icon=ICON,
        capabilities=["backup"],
        id="safe",
        short_name="safe",
        long_name="Safe",
        version="1",
        uses_hosts=True,
        default_tag="apt",
        actions=[
            ActionSpec(
                short_name="save", name="Save", uses_hosts=True, workflow=True, backs_up=True
            ),
            ActionSpec(
                short_name="update", name="Update", uses_hosts=True, workflow=True, patches=True
            ),
        ],
    )

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.before = False
        self.works = True

    def backs_up_before_updates(self) -> bool:
        return self.before

    async def run_action(
        self, action: str, host: Host | None, inputs: dict[str, Any]
    ) -> ActionResult:
        self.calls.append(action)
        return ActionResult(ok=action == "update" or self.works, message=f"Did {action}.")


@pytest.fixture
def safe(client: TestClient) -> BackupPlugin:
    plugin = BackupPlugin()
    _rt(client).plugins.plugins["safe"] = LoadedPlugin(plugin, "test")
    return plugin


def _update(**more: Any) -> Any:
    return {"plugin": "safe", "action": "update", "hosts": ["t1"], **more}


def test_backups_on_the_host_before_updates(client: TestClient, safe: BackupPlugin) -> None:
    c = client

    def run(*steps: Any) -> Any:
        safe.calls.clear()
        return _start(c, _made(c, list(steps)).json()["id"])

    assert _rt(c).jobs.backs_up() is False
    run(_update())
    assert safe.calls == ["update"]
    job = run(_update(backup="yes"), _update(backup="yes"))
    assert safe.calls == ["save", "update", "update"]  # once for each job
    assert job["results"]["steps"][0]["hosts"]["t1"]["backup"] == "Did save."
    safe.before = True
    assert _rt(c).jobs.backs_up() is True
    run(_update())
    assert safe.calls == ["save", "update"]
    run(_update(backup="no"))
    assert safe.calls == ["update"]
    safe.works = False
    job = run(_update())
    said = job["results"]["steps"][0]["hosts"]["t1"]["message"]
    assert safe.calls == ["save"] and "Safe could not make a backup first" in said


def test_a_step_that_backs_up(client: TestClient, safe: BackupPlugin) -> None:
    c = client
    hosts = [{"name": "servers", "type": "hosts", "value": ["t1"]}]
    backup = {"kind": "backup", "hosts": ["{{servers}}"]}
    safe.before = True
    made = _made(c, [backup, _update()], variables=hosts).json()["id"]
    job = _start(c, made)
    assert safe.calls == ["save", "update"]  # the updates need no second one
    assert job["results"]["steps"][0]["hosts"]["t1"]["message"] == "Safe: Did save."
    assert "Back up hosts" in c.get(f"/jobs/{job['id']}").text
    assert [e["action"] for e in _log(c, "activity", "safe")] == ["safe.update", "safe.save"]
    safe.works = False
    job = _start(c, made)
    assert job["status"] == "failed" and safe.calls[2:] == ["save"]
    del _rt(c).plugins.plugins["safe"]
    job = _start(c, made)
    assert "No plugin can back up" in job["results"]["steps"][0]["hosts"]["t1"]["message"]
    assert _made(c, [{"kind": "backup", "hosts": []}]).status_code == 422


def test_the_table_shows_plugins_with_their_hosts(client: TestClient, lab: LabPlugin) -> None:
    check = {"plugin": "apt", "action": "check", "hosts": ["t1"]}
    _made(client, [check, _if(_look("gone"))])
    page = client.get("/workflows").text
    cell = page.split('<div class="plugin-hosts">')[1].split("</td>")[0]
    with_hosts, alone = cell.split('<div class="plugin-icons">')
    assert "Apt Packages" in with_hosts and "t1.example.lan" in with_hosts
    assert "Lab tools" in alone and "Apt" not in alone
    assert '<span class="muted">on</span>' in with_hosts
    assert alone.startswith('<span class="muted">and</span>')
    assert "Manually" in page and "Next: " not in page


def test_many_steps_open_in_a_drawer(client: TestClient, lab: LabPlugin) -> None:
    c = client
    few = _made(c, [_announce("a")]).json()["id"]
    fork = _if(_look("gone"), _is("steps.s1.status", "failed"), then=[_announce("a")])
    fork["otherwise"] = [_step()]
    many = _made(c, [_announce("a"), fork, fork]).json()["id"]
    page = c.get("/workflows").text
    assert page.count('<div class="flow">') == 1 and f'href="/workflows/{few}/steps"' in page
    assert f'href="/workflows/{many}/steps"' in page and "7 steps</span></a>" in page
    drawer = drawer_get(c, f"/workflows/{many}/steps").text
    assert drawer.count('class="node"') == 7 and "A dashed line" in drawer
    assert 'title="2. If lab.look and status of step 1 is failed"' in drawer
    r = c.get(f"/workflows/{many}/steps", follow_redirects=False)
    assert r.headers["location"].startswith("/workflows?drawer=")


def test_workflows_can_be_searched_and_filtered(client: TestClient, lab: LabPlugin) -> None:
    c = client
    apt = {"plugin": "apt", "action": "check", "hosts": ["t1"]}
    _made(c, [_if(_look("gone"), then=[apt])])
    page = c.get("/workflows").text
    assert "data-search-rows" in page and 'data-sources="apt lab_tools "' in page
    assert 'data-words="If lab.look apt.check Apt Packages Lab tools"' in page
    buttons = page.split("data-source-rows")[1].split("</div>")[0]
    assert 'value="apt"' in buttons and 'value="lab_tools"' in buttons
    assert "docker" not in buttons  # no workflow uses it


def test_steps_are_drawn_as_they_fit() -> None:
    def drawn(*labels: str) -> bool | None:
        found = inline(labels, str)
        assert found is None or (found.width <= INLINE_W and found.height <= INLINE_H)
        return found and found.vertical

    assert drawn("apt.check", "apt.apply") is False
    assert drawn("windows-dns.add_an_entry", "nginx-ui.add_a_site") is True
    assert drawn(*["apt.check"] * 5) is None
    (box,) = flow(["word " * 100], str, vertical=True).boxes
    assert len(box.lines) == MAX_LINES and box.lines[-1].endswith("…") and box.h > 90


def test_steps_are_drawn_with_branches() -> None:
    def fork(*then: Any, otherwise: tuple[Any, ...] = ()) -> Any:
        return IfStep.model_construct(kind="if", then=list(then), otherwise=list(otherwise))

    def label(step: Any) -> str:
        return step if isinstance(step, str) else "If"

    steps = [fork("a", "b"), fork("c", otherwise=("d",)), "e"]
    drawn = flow(steps, label)
    boxes = {b.label[3:]: b for b in drawn.boxes}
    first, second = drawn.boxes[0], drawn.boxes[3]
    assert [b.label[:2] for b in drawn.boxes] == [f"{n}." for n in range(1, 8)]
    assert first.x < boxes["a"].x < boxes["b"].x < second.x < boxes["c"].x < boxes["e"].x
    assert boxes["c"].x == boxes["d"].x and boxes["d"].y > boxes["c"].y
    into = [(a.x, a.otherwise) for a in drawn.arrows]
    assert sorted(o for x, o in into if x == second.x) == [False, True]  # after b, and around it
    assert len([x for x, _ in into if x == boxes["e"].x]) == 2 and len(into) == 8
    down = flow(steps, label, vertical=True)
    boxes = {b.label[3:]: b for b in down.boxes}
    assert [b.label for b in down.boxes] == [b.label for b in drawn.boxes]
    assert boxes["a"].y < boxes["b"].y < boxes["c"].y == boxes["d"].y < boxes["e"].y
    assert boxes["a"].x == boxes["c"].x == boxes["e"].x and len(down.arrows) == 8
    assert boxes["c"].x + boxes["c"].w < boxes["d"].x and down.height > down.width


# ------------------------------------------------------------------ the form before a run
def test_the_form_before_a_run(client: TestClient, lab: LabPlugin) -> None:
    c = client
    variables = [
        {"name": "place", "label": "Which place", "ask": True},
        {"name": "size", "type": "select", "choices": ["s", "l"], "ask": True, "value": "l"},
        {"name": "loud", "type": "bool", "ask": True, "value": True},
        {"name": "servers", "type": "hosts", "ask": True, "required": False},
        {"name": "fixed", "value": "not-asked"},
    ]
    flow = [_announce("{{fixed}}-{{size}}", inputs={"domain": "{{size}}", "place": "{{place}}"})]
    made = _made(c, flow, variables=variables).json()["id"]
    page = c.get("/workflows").text
    assert f'href="/workflows/{made}/run"' in page
    path = f"/workflows/{made}/run"
    r = c.get(path, follow_redirects=False)
    assert r.headers["location"].startswith("/workflows?drawer=")
    form = drawer_get(c, path).text
    assert "Which place" in form and "not-asked" not in form and "data-suggest=" in form
    assert "<option selected>l</option>" in form and "t1.example.lan" in form
    token = {"csrf": csrf_from(c, "/workflows")}
    r = c.post(path, data=token, headers=IN_DRAWER)
    assert r.status_code == 400 and "Which place: enter a value" in r.text and lab.calls == []
    given = token | {"v.place": "here", "v.size": "s", "v.servers": ["t1"]}
    r = c.post(path, data=given, headers=IN_DRAWER)
    assert r.json() == {"done": True}
    _settle(c)
    assert lab.calls == [("announce", None, {"domain": "s", "place": "here"})]
    assert "loud: no" in re.sub("<[^>]+>", "", c.get(f"/jobs/{_jobs(c)[0]['id']}").text)


def test_suggestions(client: TestClient, lab: LabPlugin) -> None:
    c = client

    def ask(field: str, plugin: str = "lab_tools") -> Any:
        query = {"plugin": plugin, "action": "announce", "field": field, "host": ["t1"]}
        r = c.get("/workflows/suggestions", params=query)
        assert r.status_code == 200
        return [s["value"] for s in r.json()]

    assert ask("place") == ["here", "there"]
    assert ask("hostname") == ["t1.example.lan"]  # by its usual name
    assert ask("domain") == ask("nope") == ask("place", "nope") == []
    lab.calls.append(("", None, {}))
    assert ask("place") == []  # the plugin fails: users can still type


def test_readers_do_not_get_the_run_form(reader_client: TestClient) -> None:
    c = reader_client
    assert c.get("/workflows/x/run").status_code == 403
    query = {"plugin": "a", "action": "b", "field": "c"}
    assert c.get("/workflows/suggestions", params=query).status_code == 403
