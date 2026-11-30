from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from app import scaling
from app import sentiment_worker as sw
from app.autoscaler import PoolState, Rule, decide
from app.db import connect
from app.load_monitor import clear_pending_runs, finalize_runs
from app.main import app
from app.worker import claim, execute
from test_platform import GoodEngine

RUNS = "/api/admin/load-runs"


def test_scale_up_at_once_and_down_slowly():
    rule = Rule(minimum=1, maximum=4, per_replica=20, cooldown=30, step=15)
    state = PoolState()
    assert decide(rule, state, 0, True, 0) == 1
    assert decide(rule, state, 300, True, 1) == 4  # capped at max, immediately
    assert decide(rule, state, 10, True, 5) == 4  # still busy: hold
    assert decide(rule, state, 0, True, 20) == 4  # idle, but cooldown not over
    assert decide(rule, state, 0, True, 36) == 3  # 30 s after last busy tick
    assert decide(rule, state, 0, True, 40) == 3  # one step at a time
    assert decide(rule, state, 0, True, 51) == 2
    assert decide(rule, state, 0, True, 66) == 1
    assert decide(rule, state, 0, True, 200) == 1  # never below the minimum
    assert decide(rule, state, 41, True, 201) == 3
    assert decide(rule, state, 300, False, 202) == 1  # off: fixed baseline


def manage(active):
    with connect() as c:
        c.execute(
            "UPDATE autoscale_settings SET active=%s,heartbeat=now()", (Jsonb(active),)
        )
    scaling._cache["at"] = 0


def test_helpers_only_claim_when_active(client, new_comment, monkeypatch):
    scaling._cache["at"] = 0
    assert scaling.may_claim("emotion")  # no autoscaler: everyone works
    monkeypatch.setattr(scaling, "HOST", "helper-a")
    manage({"emotion": ["primary-1"]})
    assert not scaling.may_claim("emotion")
    manage({"emotion": ["primary-1", "helper-a"]})
    assert scaling.may_claim("emotion")
    with connect() as c:
        c.execute("UPDATE autoscale_settings SET heartbeat=now()-interval '1 minute'")
    scaling._cache["at"] = 0
    assert scaling.may_claim("emotion")  # stale autoscaler: fall back to working
    # Helpers use claim(kind="comment"), so evaluations stay with the primary.
    with connect() as c:
        c.execute(
            "INSERT INTO jobs(id,kind,payload) VALUES (%s,'evaluation','{\"run_id\":\"x\"}')",
            (uuid4(),),
        )
        c.execute("UPDATE jobs SET created_at=now()-interval '1 hour' WHERE kind='evaluation'")
    assert claim(kind="comment")["kind"] == "comment"
    assert claim(kind="comment") is None


def test_sentiment_skips_unreachable_replica_without_spending_attempts(
    client, new_comment
):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if request.url.host == "down":
            raise httpx.ConnectError("refused", request=request)
        if request.url.path == "/metadata":
            return httpx.Response(
                200, json={"revision": sw.REVISION, "device": "cpu", "runtime_id": "m-up"}
            )
        return httpx.Response(
            200,
            json={
                "label": "positive",
                "scores": {"negative": 0.05, "neutral": 0.15, "positive": 0.8},
                "inference_ms": 20.0,
                "queue_ms": 0.1,
                "token_count": 8,
                "rss_mb": 800,
                "runtime_id": "m-up",
            },
        )

    manage({"sentiment_worker": [scaling.HOST], "sentiment_urls": ["http://down:8000", "http://up:8000"]})
    replicas = sw.Replicas("http://sentiment:8000", client=httpx.Client(transport=httpx.MockTransport(respond)))
    job = sw.claim()
    sw.execute(job, replicas)
    note = client.get("/api/comments/" + new_comment["id"]).json()
    assert note["sentiment_status"] == "completed"
    assert any("down" in u for u in calls) and any(u.endswith("up:8000/predict") for u in calls)
    with connect() as c:
        row = c.execute("SELECT attempts FROM sentiment_jobs").fetchone()
        runtime = c.execute(
            "SELECT r.metadata->>'url' AS url FROM sentiment_analyses a JOIN sentiment_runtimes r ON r.id=a.runtime_id"
        ).fetchone()
    assert row["attempts"] == 1 and runtime["url"] == "http://up:8000"


def test_surge_size_summary_survives_clear(client, runtime):
    assert client.post(RUNS, json={"size": 50}).status_code == 422
    run = client.post(RUNS, json={"size": 300})
    assert run.status_code == 201 and run.json()["size"] == 300
    assert run.json()["mode"] == "baseline"
    endpoint = RUNS + "/" + run.json()["id"]
    assert client.post(endpoint + "/samples/301").status_code == 422
    for n in (1, 2, 300):
        assert client.post(endpoint + f"/samples/{n}").status_code == 202
    assert client.get(endpoint).json()["target"] == 300
    while job := claim():
        execute(job, GoodEngine(), runtime)
    from test_sentiment import service

    while job := sw.claim():
        sw.execute(job, service(rid=None))
    with connect() as c:
        c.execute("UPDATE load_runs SET expires_at=now()-interval '1 second'")
    assert finalize_runs() == 1
    assert client.delete(endpoint).status_code == 202
    clear_pending_runs()
    assert client.get(endpoint).json()["phase"] == "cleared"
    saved = client.get(RUNS + "/summaries").json()
    assert len(saved) == 1
    summary = saved[0]["summary"]
    assert summary["size"] == 300 and summary["completed"] == 3
    assert len(summary["bars"]) == 3 and summary["colors"]["green"] == 3
    with TestClient(app) as student:
        student.post("/api/register", json={"username": "Viewer", "password": "1"})
        assert student.get(RUNS + "/summaries").status_code == 403


def test_autoscaler_admin_api(client):
    status = client.get("/api/admin/autoscaler").json()
    assert status["enabled"] is True and status["running"] is False
    assert client.put("/api/admin/autoscaler", json={"enabled": False}).json()["enabled"] is False
    with connect() as c:
        c.execute("UPDATE autoscale_settings SET heartbeat=now()")
    run = client.post(RUNS, json={"size": 100}).json()
    assert run["mode"] == "baseline"
    with TestClient(app) as student:
        student.post("/api/register", json={"username": "Viewer", "password": "1"})
        assert student.get("/api/admin/autoscaler").status_code == 403
        assert student.put("/api/admin/autoscaler", json={"enabled": True}).status_code == 403


class FakeDocker:
    def __init__(self):
        self.calls = []

    def act(self, c, action):
        self.calls.append((c["name"], action))
        c["state"] = {"pause": "paused", "stop": "exited", "unpause": "running", "start": "running"}[action]


def box(service, n, state="running"):
    return {"id": f"{service}-{n}", "host": f"{service}-{n}"[:12], "name": f"{service}-{n}", "state": state, "number": n}


def test_reconcile_drains_both_sentiment_services_and_spares_primary(monkeypatch):
    from app import autoscaler as a

    monkeypatch.setattr(a, "WARM", True)
    scaler = a.Autoscaler.__new__(a.Autoscaler)
    scaler.docker = FakeDocker()
    scaler.ready = lambda service, c, helpers: c["state"] == "running"
    pool = a.Pool("sentiment", Rule(), ("sentiment", "sentiment-worker"))
    models = [box("sentiment", 1), box("sentiment", 2)]
    workers = [box("worker-s", 1), box("worker-s", 2)]
    for service, items in (("sentiment", models), ("sentiment-worker", workers)):
        scaler.reconcile(pool, service, items, 2, set(), set(), 0)
    assert len(pool.active["sentiment"]) == 2 and len(pool.active["sentiment-worker"]) == 2
    for service, items in (("sentiment", models), ("sentiment-worker", workers)):
        scaler.reconcile(pool, service, items, 1, set(), set(), 10)
    assert len(pool.draining) == 2 and not scaler.docker.calls  # out of rotation, not paused yet
    for service, items in (("sentiment", models), ("sentiment-worker", workers)):
        scaler.reconcile(pool, service, items, 1, set(), set(), 11)
    assert not scaler.docker.calls  # still draining (DRAIN = 3 s)
    for service, items in (("sentiment", models), ("sentiment-worker", workers)):
        scaler.reconcile(pool, service, items, 1, set(), set(), 14)
    assert sorted(scaler.docker.calls) == [("sentiment-2", "pause"), ("worker-s-2", "pause")]

    emotion = a.Pool("emotion", Rule(), ("worker",))
    replicas = [box("emotion", 1), box("emotion", 2)]
    primary = {replicas[1]["host"]}
    scaler.docker.calls.clear()
    scaler.reconcile(emotion, "worker", replicas, 2, primary, set(), 0)
    scaler.reconcile(emotion, "worker", replicas, 1, primary, set(), 1)
    scaler.reconcile(emotion, "worker", replicas, 1, primary, set(), 5)
    assert scaler.docker.calls == [("emotion-1", "pause")]  # the helper, never the primary
    scaler.docker.calls.clear()
    replicas[0]["state"] = "running"
    emotion.active["worker"] = {r["id"] for r in replicas}
    scaler.reconcile(emotion, "worker", replicas, 1, set(), set(), 9)  # primary unknown
    assert scaler.docker.calls == [] and len(emotion.active["worker"]) == 2


def test_spare_waits_for_docker_health_before_pausing(monkeypatch):
    from app import autoscaler as a

    monkeypatch.setattr(a, "WARM", True)
    scaler = a.Autoscaler.__new__(a.Autoscaler)
    scaler.docker = FakeDocker()
    scaler.ready = lambda service, c, helpers: True
    pool = a.Pool("sentiment", Rule(), ("sentiment", "sentiment-worker"))
    models = [box("sentiment", 1), {**box("sentiment", 2), "healthy": False}]
    scaler.reconcile(pool, "sentiment", models, 1, set(), set(), 0)
    assert not scaler.docker.calls  # healthcheck still "starting": leave it running
    models[1]["healthy"] = True
    scaler.reconcile(pool, "sentiment", models, 1, set(), set(), 2)
    assert scaler.docker.calls == [("sentiment-2", "pause")]
