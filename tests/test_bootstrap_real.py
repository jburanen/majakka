"""Service accounts on real, throwaway machines. Skipped unless they are given:

MAJAKKA_TEST_MACHINES='[{"os_type": "linux", "address": "...", "username": "...",
  "password": "..."}]'

Creates, changes and leaves behind an account: never use a machine that matters.
scripts/test-bootstrap.sh starts containers for it.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
import spnego
from fastapi.testclient import TestClient

from majakka.core.runtime import Runtime

MACHINES: list[dict[str, Any]] = json.loads(os.environ.get("MAJAKKA_TEST_MACHINES", "[]"))
pytestmark = pytest.mark.skipif(not MACHINES, reason="no machines given")


@pytest.fixture(autouse=True)
def scan_only_this_machine() -> None:
    """In place of the one in conftest.py: these machines are there to be scanned."""


@pytest.fixture(autouse=True)
def remote_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sign in to WinRM with Python's own NTLM, as on Linux, also when this runs on
    Windows. Windows' own NTLM recognizes a connection to the same machine, and
    Windows refuses those to accounts that are not administrators (CVE-2019-0543)."""
    real = spnego.client

    def client(*args: Any, options: Any = spnego.NegotiateOptions.none, **kwargs: Any) -> Any:
        if kwargs.get("protocol") == "negotiate":  # not the calls it makes itself
            options |= spnego.NegotiateOptions.use_negotiate
        return real(*args, options=options, **kwargs)

    monkeypatch.setattr(spnego, "client", client)
    monkeypatch.setenv("NETBIOS_COMPUTER_NAME", "MAJAKKA")


@pytest.mark.parametrize("m", MACHINES, ids=lambda m: m["address"])
def test_bootstrap(client: TestClient, m: dict[str, Any]) -> None:
    c = client
    rt: Runtime = c.app.state.runtime  # type: ignore[attr-defined]
    host = {"id": "m", "name": "m", "address": m["address"], "os_type": m["os_type"], "ping": False}
    r = c.post("/api/hosts", json={**host, "credentials_later": True})
    assert r.status_code == 201, r.text
    if m["os_type"] == "linux":
        offered = c.post("/api/hosts/m/host-keys/scan").json()
        keys = [k["public_key"] for k in offered]
        assert c.put("/api/hosts/m/host-keys", json={"keys": keys}).status_code == 204

    def bootstrap(**change: Any) -> Any:
        body = {
            "account": "majakka-test",
            "administrator": True,
            "admin_username": m["username"],
            "admin_password": m.get("password", ""),
            "admin_ssh_key": m.get("ssh_key", ""),
            "install_sudo": True,  # has no effect if it is there
            **change,
        }
        return c.post("/api/hosts/m/bootstrap", json=body)

    def run(command: str, *, sudo: bool = False) -> Any:
        async def connected() -> Any:
            async with await rt.transports.open(rt.inventory.get("m")) as t:  # type: ignore[arg-type]
                return await t.run(command, sudo=sudo)

        return c.portal.call(connected)  # type: ignore[union-attr]

    if m.get("password"):
        assert "refused" in bootstrap(admin_password="wrong").text
    if m.get("no_sudo"):
        assert "sudo is not installed" in bootstrap(install_sudo=False).text
    # A new account without administrator access, then one that has it.
    r = bootstrap(account="majakka-low", administrator=False)
    assert r.status_code == 200, r.text
    r = bootstrap()
    assert r.status_code == 200, r.text
    first = dict(r.json()["secret_refs"])
    before = {name: rt.secrets.get(ref).reveal() for name, ref in first.items()}
    r = bootstrap()
    assert r.status_code == 422 and "already an account" in r.text

    if m["os_type"] == "linux":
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
    if m["os_type"] == "linux":
        assert run("wc -l < .ssh/authorized_keys").stdout.strip() == "1"
        assert not run("id -u", sudo=True).ok
    else:
        # PowerShell carries on after such an error, so the exit status says nothing.
        protected = run("Get-ChildItem C:\\Windows\\System32\\config")
        assert not protected.stdout and "denied" in protected.stderr
        return
    # Not every image has both.
    present = [name for name in ("sshd", "nobody") if run(f"id -u {name}").ok]
    assert present
    for system in present:
        r = bootstrap(account=system, take_over=True)
        assert r.status_code == 422 and "Choose another name" in r.text
