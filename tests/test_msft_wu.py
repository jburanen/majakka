"""The Windows Update plugin, with a host that answers as the scripts in state.py do."""

from __future__ import annotations

import base64
import html
import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import Response

import majakka.plugins.msft_wu as msft_wu
from conftest import csrf_from
from majakka.core.auth.models import Principal, Role
from majakka.core.models import Host
from majakka.core.plugins import PluginTier
from majakka.core.runtime import Runtime
from majakka.core.transport import CommandResult
from majakka.core.transport.https import ApiResponse
from majakka.plugins.msft_wu import MsftWuPlugin, cves
from majakka.plugins.msft_wu.state import (
    READ,
    RESTART,
    SECURITY_CLASS,
    START,
    WATCH,
    Schedule,
    criteria,
    schedule,
    update_ids,
)

HOST = {
    "id": "win1",
    "name": "win1",
    "address": "192.0.2.80",
    "os_type": "windows",
    "ping": False,
    "tags": ["msft-wu"],
    "settings": {"username": "EXAMPLE\\majakka", "password": "windows-password"},
}
CU = "11111111-2222-3333-4444-555555555555"
DEFENDER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
DRIVER = "99999999-8888-7777-6666-555555555555"
UPDATE_CLASS = "cd5ffd1e-e932-4e3a-bf74-18bf0b1bbd83"
DEFINITION_CLASS = "e0789628-ce08-4437-be74-2495b842f43b"


def _update(id: str, title: str, kb: str, **more: Any) -> dict[str, Any]:
    return {
        "id": id.upper(),  # as Windows gives it
        "revision": 200,
        "title": title,
        "kb": [kb] if kb else [],
        "msrc": "",
        "classes": [UPDATE_CLASS],
        "products": ["Windows Server 2025"],
        "cves": [],
        "info": [],
        "size": 512 * 1024 * 1024,
        "reboot": 0,
        "downloaded": False,
        "released": "2026-12-09T00:00:00.0000000Z",
        **more,
    }


class Windows:
    """The host."""

    def __init__(self) -> None:
        self.updates = [
            _update(
                CU,
                "2026-12 Cumulative Update for Microsoft server operating system",
                "KB5099999",
                msrc="Critical",
                classes=[SECURITY_CLASS],
                cves=["CVE-2026-0001", "CVE-2026-0002"],
                info=["https://support.microsoft.com/help/5099999"],
                reboot=1,
            ),
            _update(
                DEFENDER, "Security Intelligence Update", "KB2267602", classes=[DEFINITION_CLASS]
            ),
        ]
        self.drivers = [_update(DRIVER, "Intel - Net - 1.2.3", "", classes=[])]
        self.policy: dict[str, Any] = {"off": 0, "options": 4, "day": 2, "hour": 3}
        self.reboot = False
        self.asked: list[dict[str, Any]] = []  # what each script was given
        self.task: dict[str, Any] | None = None  # what the task was given
        self.fails = ""  # the task, with this error
        self.restarted = False

    async def __aenter__(self) -> Windows:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def run(self, command: str, *, timeout: float = 300, sudo: bool = False) -> CommandResult:
        found = re.match(r"\$given = '([A-Za-z0-9+/=]*)'\n", command)
        assert found, command[:200]
        asked = json.loads(base64.b64decode(found[1]))
        self.asked.append(asked)
        if command.endswith(READ):
            shown = self.updates + (
                self.drivers if "Type='Software'" not in asked["criteria"] else []
            )
            answers: list[dict[str, Any]] = [{"update": u} for u in shown]
            answers += [{"hotfix": ["KB5088888", "Security Update", "2026-11-12"]}]
            answers += [
                {
                    "host": {
                        "reboot": self.reboot,
                        "source": "Windows Update",
                        "installed": "2026-11-12T03:10:00.0000000Z",
                        "policy": self.policy,
                        "local": None,
                        "now": "2026-12-21T10:00:00.0000000-06:00",
                    }
                }
            ]
        elif command.endswith(START):
            script = base64.b64decode(asked["encoded"]).decode("utf-16-le")
            inner = re.match(r"\$given = '([A-Za-z0-9+/=]*)'\n", script)
            assert inner
            self.task = json.loads(base64.b64decode(inner[1]))
            answers = []
        elif command.endswith(WATCH):
            answers = [{"state": self._finish(), "running": False}]
        else:
            assert command.endswith(RESTART)
            self.restarted = True
            answers = []
        return CommandResult(0, "\n".join(json.dumps(a) for a in [*answers, {"done": True}]), "")

    def _finish(self) -> dict[str, Any]:
        """What the task writes when it is done: it installs what it was given."""
        assert self.task
        if self.fails:
            return {"run": self.task["run"], "step": "failed", "error": self.fails}
        ids = self.task["ids"]
        done = [u for u in self.updates if u["id"].lower() in ids]
        self.updates = [u for u in self.updates if u not in done]
        self.reboot = any(u["reboot"] for u in done)
        results = [
            {"id": u["id"].lower(), "title": u["title"], "code": 2, "hresult": 0} for u in done
        ]
        return {"run": self.task["run"], "step": "done", "updates": results, "reboot": self.reboot}


class Scores:
    """cve.org and the NVD."""

    def __init__(self, host: Host, **_: Any) -> None:
        self.name = host.connection.address

    async def __aenter__(self) -> Scores:
        return self

    async def __aexit__(self, *exc: object) -> None: ...

    async def request(self, method: str, path: str, *, params: Any = None) -> ApiResponse:
        cve = params["cveId"] if params else path.rpartition("/")[2]
        body: Any = {"containers": {"cna": {}}}
        if self.name == cves.NVD:
            metric = {"type": "Primary", "cvssData": {"version": "3.1", "baseScore": 7.5}}
            body = {"vulnerabilities": [{"cve": {"metrics": {"cvssMetricV31": [metric]}}}]}
        elif cve == "CVE-2026-0002":
            body = {"containers": {"cna": {"metrics": [{"cvssV3_1": {"baseScore": 9.8}}]}}}
        return ApiResponse(200, "OK", json.dumps(body))


def _rt(client: TestClient) -> Runtime:
    return client.app.state.runtime  # type: ignore[attr-defined,no-any-return]


def _plugin(client: TestClient) -> MsftWuPlugin:
    plugin = _rt(client).plugins.get("msft_wu")
    assert isinstance(plugin, MsftWuPlugin)
    return plugin


def _call(client: TestClient, function: Any, *args: Any) -> Any:
    return client.portal.call(function, *args)  # type: ignore[union-attr]


@pytest.fixture
def windows(setup_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Windows:
    found = Windows()

    async def open_(_: Any) -> Windows:
        return found

    monkeypatch.setattr(_rt(setup_client).transports, "open", open_)
    monkeypatch.setattr(msft_wu, "POLL", 0)
    monkeypatch.setattr(_rt(setup_client).transports, "open_api", Scores)
    monkeypatch.setattr(cves, "NVD_PAUSE", 0)
    return found


@pytest.fixture
def ready(client: TestClient, windows: Windows) -> TestClient:
    """With the host, after it was read once."""
    r = client.post("/api/hosts", json=HOST)
    assert r.status_code == 201, r.text
    assert _run(client, "list").ok
    return client


def _run(client: TestClient, action: str, /, **inputs: Any) -> Any:
    host = _rt(client).inventory.get("win1")
    return _call(client, _plugin(client).run_action, action, host, inputs)


def _panel(client: TestClient, panel: str, **view: str) -> str:
    r = client.get(f"/dashboard/panels/msft_wu/{panel}", params=view)
    assert r.status_code == 200 and "could not be loaded" not in r.text, r.text
    return r.text


def _text(page: str) -> str:
    return html.unescape(" ".join(re.sub(r"<[^>]+>", " ", page).split()))


def _ring(page: str) -> dict[str, float]:
    found = re.search(r'data-chart="([^"]+)"', page)
    assert found, page
    chart = json.loads(html.unescape(found[1]))
    return dict(zip(chart["keys"], chart["series"][0]["values"], strict=True))


def _press(client: TestClient, panel: str, action: str, /, **params: str) -> Any:
    data = {"csrf": csrf_from(client, "/hosts"), "params": json.dumps(params)}
    r: Response = client.post(f"/dashboard/panels/msft_wu/{panel}/actions/{action}", data=data)
    assert r.status_code == 200, r.text
    return r.json()


def _settle(client: TestClient) -> None:
    async def settle() -> None:
        for task in list(_rt(client).jobs._tasks):
            await task

    _call(client, settle)


# ------------------------------------------------------------------ what is shown
def test_it_is_a_core_plugin(client: TestClient) -> None:
    loaded = _rt(client).plugins.plugins["msft_wu"]
    m = loaded.instance.manifest
    assert loaded.tier is PluginTier.CORE
    assert (m.short_name, m.long_name) == ("msft-wu", "Windows Update")
    page = client.get("/plugins/msft_wu")
    assert page.status_code == 200 and "Windows Update" in page.text
    assert "No hosts to show" in _panel(client, "pending")


def test_the_panels_at_first(ready: TestClient) -> None:
    page = ready.get("/plugins/msft_wu").text.split('id="dashboard"')[1]
    shown = re.findall(r'data-panel="msft_wu/(\w+)"', page)
    assert shown == ["types", "pending", "classes", "updates"]
    # The rings by host and by OS are not there at first, but can be added (PanelSpec.usual).
    user = Principal(username="a", role=Role.READ_ONLY, provider="local")
    available = _rt(ready).dashboard.available(user, "msft_wu")
    assert {"msft_wu/hosts", "msft_wu/systems"} <= set(available)


def test_overview(ready: TestClient) -> None:
    page = _panel(ready, "pending")
    text = _text(page)
    assert "win1 (2 to install)" in text and "Windows Update" in text and "2026-11-12" in text
    # The schedule itself, and when it is next as its tooltip: Majakka counts from now.
    assert "every Monday at 3am (by GPO)" in text
    assert re.search(r'title="Next: in (\d+d \d+h|\d+d|\d+h \d+m|\d+m)"', page)
    updates = _panel(ready, "updates")
    assert ">512 MB</td>" in updates and "(MB)" not in updates  # the unit in each row
    assert 'class="dot color-red" role="img" title="Security updates are pending: the most ' in page
    assert _ring(_panel(ready, "types")) == {
        "critical": 1,
        "important": 0,
        "moderate": 0,
        "low": 0,
        "unknown": 0,
    }
    assert _ring(_panel(ready, "classes")) == {"security": 1, "definition": 1}
    host = _rt(ready).inventory.get("win1")
    assert host
    assert _rt(ready).host_data.values(host) == {
        "updates": 2,
        "reboot": 0,
        "security.critical": 1,
        **{f"security.{w}": 0 for w in ("high", "medium", "low", "unknown")},
    }


def test_updates_link_to_microsoft(ready: TestClient) -> None:
    page = _panel(ready, "updates")
    assert 'href="https://support.microsoft.com/help/5099999"' in page  # title and KB
    assert 'href="https://support.microsoft.com/help/2267602"' in page  # from the KB
    assert "https://msrc.microsoft.com/update-guide/vulnerability/CVE-2026-0002" in page
    assert "Select all security updates" in page
    # The rings and the column Crit filter it.
    assert "Security Intelligence" not in _panel(ready, "updates", severity="critical")
    assert "Cumulative" not in _panel(ready, "updates", type="definition")
    assert "Security Intelligence" not in _panel(ready, "updates", level="critical win1")
    host = _text(_panel(ready, "host", host="win1"))
    assert "Every Monday at 03:00, set by Group Policy" in host
    installed = _panel(ready, "host", host="win1", kind="installed")
    assert 'href="https://support.microsoft.com/help/5088888"' in installed


def test_cve_scores(ready: TestClient) -> None:
    async def scored() -> None:
        task = _plugin(ready)._cves._scoring
        if task:
            await task

    _call(ready, scored)
    page = _panel(ready, "updates")
    # From cve.org, and from the NVD for the one without a score there. The most severe first.
    first, second = page.index(">9.8<"), page.index(">7.5<")
    assert first < second and page.index("CVE-2026-0002") < page.index("CVE-2026-0001")
    assert 'class="pill critical" title="CVSS 3.1: critical"' in page
    url = "/api/plugins/msft_wu/settings"
    assert ready.put(url, json={"settings": {"cves": False}}).status_code == 200
    assert ">9.8<" not in _panel(ready, "updates")


def test_drivers_only_when_asked(ready: TestClient, windows: Windows) -> None:
    assert windows.asked[-1]["criteria"] == criteria(False) and not windows.asked[-1]["online"]
    assert _run(ready, "check").ok and windows.asked[-1]["online"]
    assert "Intel - Net" not in _panel(ready, "updates")


def test_only_windows_hosts(ready: TestClient) -> None:
    linux = {**HOST, "id": "lin1", "name": "lin1", "os_type": "linux", "address": "192.0.2.81"}
    linux["settings"] = {"username": "m", "auth": "password", "password": "x"}
    assert ready.post("/api/hosts", json=linux).status_code == 201
    host = _rt(ready).inventory.get("lin1")
    result = _call(ready, _plugin(ready).run_action, "list", host, {})
    assert not result.ok and "not a Windows host" in result.message
    assert "lin1" not in _panel(ready, "pending")


# ------------------------------------------------------------------ installing
def test_install_all_and_restart(ready: TestClient, windows: Windows) -> None:
    result = _run(ready, "apply", mode="all", allow_reboot=True)
    assert result.ok, result
    assert windows.task and windows.task["ids"] == [CU, DEFENDER] and windows.task["mode"] == "all"
    assert "installed" in result.output and "Restarting." in result.message
    assert windows.restarted
    assert "win1 (0 to install)" in _text(_panel(ready, "pending"))


def test_install_security_only(ready: TestClient, windows: Windows) -> None:
    result = _run(ready, "apply", mode="security")
    assert result.ok and windows.task and windows.task["ids"] == [CU]
    assert "A restart is required." in result.message and not windows.restarted


def test_only_list(ready: TestClient, windows: Windows) -> None:
    result = _run(ready, "apply", packages="KB2267602", dry_run=True)
    assert result.ok and "Security Intelligence Update (KB2267602)" in result.output
    assert windows.task is None


def test_a_failed_task(ready: TestClient, windows: Windows) -> None:
    windows.fails = "0x80240022"
    result = _run(ready, "apply", packages="KB5099999")
    assert not result.ok and "0x80240022" in result.message


def test_install_selected_from_the_table(ready: TestClient, windows: Windows) -> None:
    body = _press(ready, "updates", "apply", host="", mode="all", selected="KB2267602 on win1")
    assert body["ok"], body
    _settle(ready)
    assert windows.task and windows.task["ids"] == [DEFENDER]
    body = _press(ready, "updates", "apply", host="", selected="KB1 on win1")
    assert not body["ok"] and "Not a KB article" in body["toast"]["message"]


# ------------------------------------------------------------------ parts
def test_update_ids() -> None:
    assert update_ids(f"kb5099999, {CU.upper()}\nKB5099999") == ["KB5099999", CU]
    with pytest.raises(ValueError, match="Not a KB"):
        update_ids("KB5099999; Remove-Item")


def test_schedule() -> None:
    now = datetime(2026, 12, 21, 16, 0, tzinfo=UTC)  # a Monday, 10:00 at UTC-6
    weekly = schedule({"options": 4, "day": 2, "hour": 3}, None, "2026-12-21T10:00:00-06:00")
    assert weekly.describe() == "Every Monday at 03:00, set by Group Policy"
    assert weekly.next_install(now) == datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
    daily = Schedule(source="local", level=4, hour=12, offset=-360)
    assert daily.next_install(now) == datetime(2026, 12, 21, 18, 0, tzinfo=UTC)
    # In the third week of the month only: from the 15th to the 21st.
    third = Schedule(source="policy", level=4, day=1, hour=3, weeks=[3])
    assert third.next_install(now) == datetime(2027, 1, 17, 3, 0, tzinfo=UTC)
    # Short, for By Host.
    assert weekly.plan() == "every Monday at 3am" and daily.plan() == "every day at 12pm"
    assert third.plan() == "third Sunday of the month at 3am"
    both = Schedule(level=4, day=0, hour=0, weeks=[1, 3])
    assert both.plan() == "every day of the first and third week of the month at 12am"
    assert (
        Schedule(level=4, day=3, hour=14, weeks=[1]).plan() == "first Tuesday of the month at 2pm"
    )
    off = schedule({"off": 1, "options": 4}, None, None)
    assert off.next_install(now) is None and off.describe() == "Off, set by Group Policy"
    local = schedule({"off": None, "options": None}, {"options": 3}, None)
    assert local.describe() == "Download only, set by the host"
    assert schedule(None, None, None).describe() == "Not set: Windows decides"
