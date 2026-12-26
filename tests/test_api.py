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
    assert "majakka.hosts" in caps["static_inventory"]
    assert "patching" in caps["apt"]
    assert body["errors"] == []


def test_capabilities_on_the_plugins_page(client: TestClient) -> None:
    page = client.get("/plugins").text
    assert page.count('data-tag="dns" aria-pressed="false"') == 2  # Windows DNS and Namecheap
    assert "Show only the plugins with majakka.hosts" in page


def test_static_inventory(client: TestClient) -> None:
    hosts = client.get("/api/hosts").json()
    assert [t["id"] for t in hosts] == ["t1"]
    assert hosts[0]["connection"]["username"] == "tester"


def test_index_page(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200
    assert "Majakka" in r.text
