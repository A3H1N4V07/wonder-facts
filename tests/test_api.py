from fastapi.testclient import TestClient

from wonderfacts.api import app


async def test_api(cat):   # the fixture empties the tables
    with TestClient(app) as c:
        assert c.get("/healthz").json() == {"ok": True} and "Wonder Facts" in c.get("/").text
        r = c.get("/api/facts", params={"topic": "wombat", "reader": "a"})
        assert r.json()["status"] == "preparing" and "dur=" in r.headers["server-timing"]
        assert c.get("/api/facts", params={"topic": "porn", "reader": "a"}).json()["status"] == "not_suitable"
        assert c.get("/api/facts", params={"topic": "x", "reader": "a", "age": "3"}).status_code == 422
        run = c.post("/api/runs", json={"topic": "octopus"})
        assert run.status_code == 202 and c.get(f"/api/runs/{run.json()['id']}").json()["status"] == "queued"
        assert c.post("/api/facts/1/pull", json={"reason": "wrong"}).status_code == 403
        assert c.post("/api/facts/1/pull", json={"reason": "wrong"}, headers={"X-Admin-Token": "test-token"}).status_code == 404
        assert c.get("/api/facts/99/audit").status_code == 404
