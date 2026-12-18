from fastapi.testclient import TestClient


def test_health(client: TestClient) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_bundled_plugins_load(client: TestClient) -> None:
    body = client.get("/api/plugins").json()
    ids = {p["id"] for p in body["loaded"]}
    assert {"static_inventory", "apt"} <= ids
    caps = {p["id"]: set(p["capabilities"]) for p in body["loaded"]}
    assert "inventory_source" in caps["static_inventory"]
    assert "patch_provider" in caps["apt"]
    assert body["errors"] == []


def test_static_inventory(client: TestClient) -> None:
    targets = client.get("/api/targets").json()
    assert [t["id"] for t in targets] == ["t1"]
    assert targets[0]["connection"]["username"] == "tester"


def test_index_page(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Majakka" in r.text
