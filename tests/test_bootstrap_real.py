"""Service accounts on real, throwaway machines. Skipped unless they are given:

MAJAKKA_TEST_MACHINES='[{"kind": "linux", "address": "...", "username": "...", "password": "..."}]'

Creates, changes and leaves behind an account: never use a machine that matters.
scripts/test-bootstrap.sh starts containers for it.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from fastapi.testclient import TestClient

from majakka.core.runtime import Runtime

MACHINES: list[dict[str, str]] = json.loads(os.environ.get("MAJAKKA_TEST_MACHINES", "[]"))
pytestmark = pytest.mark.skipif(not MACHINES, reason="no machines given")


@pytest.mark.parametrize("m", MACHINES, ids=lambda m: m["address"])
def test_bootstrap(client: TestClient, m: dict[str, str]) -> None:
    c = client
    rt: Runtime = c.app.state.runtime  # type: ignore[attr-defined]
    target = {"id": "m", "name": "m", "address": m["address"], "kind": m["kind"], "ping": False}
    r = c.post("/api/targets", json={**target, "credentials_later": True})
    assert r.status_code == 201, r.text
    if m["kind"] == "linux":
        offered = c.post("/api/targets/m/host-keys/scan").json()
        keys = [k["public_key"] for k in offered]
        assert c.put("/api/targets/m/host-keys", json={"keys": keys}).status_code == 204

    def bootstrap(**change: Any) -> Any:
        body = {
            "account": "majakka-test",
            "administrator": True,
            "admin_username": m["username"],
            "admin_password": m.get("password", ""),
            "admin_ssh_key": m.get("ssh_key", ""),
            **change,
        }
        return c.post("/api/targets/m/bootstrap", json=body)

    def run(command: str, *, sudo: bool = False) -> Any:
        async def connected() -> Any:
            async with await rt.transports.open(rt.inventory.get("m")) as t:  # type: ignore[arg-type]
                return await t.run(command, sudo=sudo)

        return c.portal.call(connected)  # type: ignore[union-attr]

    if m.get("password"):
        assert "refused" in bootstrap(admin_password="wrong").text
    r = bootstrap()
    assert r.status_code == 200, r.text
    first = dict(r.json()["secret_refs"])
    before = {name: rt.secrets.get(ref).reveal() for name, ref in first.items()}
    r = bootstrap()
    assert r.status_code == 422 and "already an account" in r.text

    if m["kind"] == "linux":
        assert run("id -un").stdout.strip() == "majakka-test"
        assert run("id -u; cat", sudo=True).stdout.strip() == "0"  # stdin is empty
        assert run("stat -c %a .ssh .ssh/authorized_keys").stdout.split() == ["700", "600"]
    else:
        assert run("whoami").stdout.strip().lower().endswith("\\majakka-test")
        assert run("cmd /c exit 3").exit_status == 3
        assert run("'ok'").exit_status == 0

    # Again, without administrator access: the new login replaces the old one.
    r = bootstrap(take_over=True, administrator=False)
    assert r.status_code == 200, r.text
    after = {name: rt.secrets.get(ref).reveal() for name, ref in r.json()["secret_refs"].items()}
    assert all(before[name] != after[name] for name in before)
    if m["kind"] == "linux":
        assert run("wc -l < .ssh/authorized_keys").stdout.strip() == "1"
        assert not run("id -u", sudo=True).ok
    else:
        assert run("Get-Content C:\\Windows\\System32\\config\\SAM").exit_status != 0
        return
    # Not every image has both.
    present = [name for name in ("sshd", "nobody") if run(f"id -u {name}").ok]
    assert present
    for system in present:
        r = bootstrap(account=system, take_over=True)
        assert r.status_code == 422 and "Choose another name" in r.text
