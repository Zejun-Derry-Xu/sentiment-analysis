from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb
import numpy as np
import pytest
from app.main import app
from app.db import connect
from app.worker import claim, execute, recover
from app.model import score_logits
from app.metrics import calculate_metrics
from app.config import LABELS


class GoodEngine:
    def predict(self, text):
        logits = np.full(28, -10.0)
        logits[LABELS.index("joy")] = 2
        logits[LABELS.index("gratitude")] = 1
        return {
            **score_logits(logits),
            "inference_ms": 12.5,
            "token_count": 10,
            "truncated": False,
            "rss_mb": 400.0,
            "cpu_percent": 110.0,
        }


class BrokenEngine:
    def predict(self, text):
        raise RuntimeError("simulated inference failure")


def test_session_and_validation(client):
    assert client.get("/api/session").json()["username"] == "Alex"
    assert (
        client.post(
            "/api/session", json={"username": "   ", "password": "123456"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/session", json={"username": "x" * 33, "password": "123456"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/comments",
            json={
                "event_id": "spring-sounds",
                "text": " \u200b\u200d ",
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/comments",
            json={
                "event_id": "spring-sounds",
                "text": "x" * 2001,
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/comments",
            json={
                "event_id": "missing",
                "text": "Good",
                "idempotency_key": str(uuid4()),
            },
        ).status_code
        == 404
    )
    assert client.get("/api/comments/not-a-uuid").status_code == 422
    assert client.get("/api/comments?label=missing").status_code == 422
    assert client.get("/api/comments?after=2026-01-01T00:00:00").status_code == 422
    assert (
        client.post(
            "/api/comments", json={}, headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert client.delete("/api/session").status_code == 204
    assert client.get("/api/comments?mine=true").status_code == 401


def test_save_idempotency_and_account_identity(client):
    body = {
        "event_id": "spring-sounds",
        "text": "Great concert!",
        "idempotency_key": str(uuid4()),
    }
    one = client.post("/api/comments", json=body).json()
    assert one["status"] == "pending" and one["analysis"] is None
    assert client.post("/api/comments", json=body).json()["id"] == one["id"]
    assert (
        client.post("/api/comments", json={**body, "text": "Different"}).status_code
        == 409
    )
    with TestClient(app) as other:
        assert (
            other.post(
                "/api/register", json={"username": "aLEX", "password": "1"}
            ).status_code
            == 409
        )
        assert (
            other.post(
                "/api/session", json={"username": "Alex", "password": "wrong"}
            ).status_code
            == 401
        )
        assert (
            other.post(
                "/api/register", json={"username": "Other", "password": "1"}
            ).status_code
            == 201
        )
        assert other.get("/api/comments?mine=true").json()["total"] == 0
        assert other.get("/api/comments").json()["total"] == 1
        assert (
            other.put(
                f"/api/comments/{one['id']}/handling", json={"status": "viewed"}
            ).status_code
            == 403
        )
        assert other.post(f"/api/comments/{one['id']}/retry").status_code == 403
        assert other.get("/api/stats").status_code == 403
        assert (
            other.post(
                "/api/events", json={"title": "X", "description": "Y"}
            ).status_code
            == 403
        )
        signed_in = other.post(
            "/api/session", json={"username": "alex", "password": "123456"}
        )
        assert signed_in.json()["role"] == "admin"
        assert "password_hash" not in signed_in.json()
        assert (
            other.get("/api/comments?mine=true").json()["items"][0]["id"] == one["id"]
        )
    assert client.get("/api/comments?mine=true").json()["total"] == 1


def test_analysis_review_filters_and_immutability(client, new_comment, runtime):
    job = claim()
    execute(job, GoodEngine(), runtime)
    cid = new_comment["id"]
    original = client.get("/api/comments/" + cid).json()
    assert original["status"] == "completed"
    assert original["analysis"]["labels"] == ["gratitude", "joy"]
    assert client.get("/api/comments?label=joy&status=completed").json()["total"] == 1
    assert client.get("/api/comments?event_id=night-run").json()["total"] == 0
    assert (
        client.put(f"/api/comments/{cid}/favorite", json={"value": True}).status_code
        == 404
    )
    assert "favorite" not in original
    assert "favorites" not in client.get("/api/stats").json()
    assert (
        client.put(
            f"/api/comments/{cid}/handling", json={"status": "processed"}
        ).status_code
        == 200
    )
    assert client.get("/api/comments?handling=processed").json()["total"] == 1
    assert (
        client.post(
            f"/api/comments/{cid}/corrections",
            json={"labels": ["approval"], "reason": "Human review"},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/comments/{cid}/corrections",
            json={"labels": [], "reason": "No emotion expressed"},
        ).status_code
        == 201
    )
    detail = client.get("/api/comments/" + cid).json()
    assert detail["analysis"] == original["analysis"]
    assert (
        len(detail["correction_history"]) == 2 and detail["correction"]["labels"] == []
    )
    # The latest edit replaces the model labels in filters and statistics.
    assert client.get("/api/comments?label=joy").json()["total"] == 0
    assert client.get("/api/stats").json()["emotions"] == []
    assert (
        client.post(
            f"/api/comments/{cid}/corrections", json={"labels": ["approval"]}
        ).status_code
        == 201
    )
    assert client.get("/api/comments?label=approval").json()["total"] == 1
    assert client.get("/api/comments?label=gratitude").json()["total"] == 0
    assert {
        r["label"]: r["count"] for r in client.get("/api/stats").json()["emotions"]
    } == {"approval": 1}
    assert len(detail["handling_history"]) == 1
    assert (
        client.post(
            f"/api/comments/{cid}/corrections",
            json={"labels": ["fake"], "reason": "Invalid"},
        ).status_code
        == 422
    )
    assert client.post(f"/api/comments/{cid}/retry").status_code == 409
    with TestClient(app) as other:
        assert (
            other.post(
                "/api/register", json={"username": "Jordan", "password": "123456"}
            ).status_code
            == 201
        )
        assert (
            other.post(
                f"/api/comments/{cid}/corrections",
                json={"labels": ["joy"], "reason": "Another public review"},
            ).status_code
            == 403
        )


def test_author_can_edit_own_post_emotion(client, runtime):
    with TestClient(app) as author:
        assert (
            author.post(
                "/api/register", json={"username": "Sam", "password": "123456"}
            ).status_code
            == 201
        )
        cid = author.post(
            "/api/comments",
            json={
                "event_id": "spring-sounds",
                "text": "The queue was long but the music was great.",
                "idempotency_key": str(uuid4()),
            },
        ).json()["id"]
        execute(claim(), GoodEngine(), runtime)
        assert (
            author.post(
                f"/api/comments/{cid}/corrections", json={"labels": ["admiration"]}
            ).status_code
            == 201
        )
        mine = author.get("/api/comments/" + cid).json()
        assert mine["correction"]["labels"] == ["admiration"]
        assert mine["analysis"]["labels"] == ["gratitude", "joy"]
        assert "correction_history" not in mine
    # The administrator can still edit any post afterwards.
    assert (
        client.post(
            f"/api/comments/{cid}/corrections",
            json={"labels": ["joy"], "reason": "Admin fix"},
        ).status_code
        == 201
    )
    assert client.get("/api/comments?label=joy").json()["total"] == 1
    assert client.get("/api/comments?label=admiration").json()["total"] == 0


def test_failure_preserves_comment_and_retry_history(client, new_comment, runtime):
    cid = new_comment["id"]
    assert (
        client.post(
            f"/api/comments/{cid}/corrections",
            json={"labels": [], "reason": "Too early"},
        ).status_code
        == 409
    )
    for _ in range(3):
        job = claim()
        assert job is not None
        execute(job, BrokenEngine(), runtime)
        with connect() as c:
            c.execute("UPDATE jobs SET available_at=now() WHERE status='pending'")
    failed = client.get("/api/comments/" + cid).json()
    assert failed["status"] == "failed" and failed["text"] == new_comment["text"]
    assert len(failed["attempts"]) == 3
    assert client.post(f"/api/comments/{cid}/retry").status_code == 202
    assert client.post(f"/api/comments/{cid}/retry").status_code == 409
    execute(claim(), GoodEngine(), runtime)
    final = client.get("/api/comments/" + cid).json()
    assert final["status"] == "completed" and len(final["attempts"]) == 4


def test_exclusive_claim_and_lease_recovery(client, new_comment, runtime):
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = list(pool.map(lambda _: claim(), range(2)))
    claimed = [j for j in jobs if j]
    assert len(claimed) == 1
    with connect() as c:
        c.execute("UPDATE jobs SET lease_until=now()-interval '1 second'")
    assert recover() == 1
    assert (
        client.get("/api/comments/" + new_comment["id"]).json()["status"] == "pending"
    )
    job = claim()
    with connect() as c:
        c.execute("UPDATE jobs SET lease_until=now()-interval '1 second',attempts=3")
    recover()
    assert client.get("/api/comments/" + new_comment["id"]).json()["status"] == "failed"


def test_sigmoid_once_strict_threshold_and_multilabel():
    r = score_logits(np.zeros(28))
    assert r["labels"] == [] and r["top_score"] == 0.5
    x = np.full(28, -10.0)
    x[0] = 2.0
    x[1] = 1.0
    r = score_logits(x)
    assert r["scores"]["admiration"] == pytest.approx(0.88079707798)
    assert r["labels"] == ["admiration", "amusement"]
    assert "neutral" not in r["labels"]
    with pytest.raises(ValueError):
        score_logits([1, 2])
    with pytest.raises(ValueError):
        score_logits([float("nan")] * 28)


def test_metrics_include_all_28_classes_and_exact_match():
    y = np.zeros((2, 28), int)
    p = np.zeros((2, 28), float)
    y[0, 15] = y[0, 17] = y[1, 27] = 1
    p[0, 17] = p[1, 27] = 0.9
    m = calculate_metrics(y, p)
    assert m["micro_f1"] == pytest.approx(0.8)
    assert m["macro_f1"] == pytest.approx(2 / 28)
    assert m["exact_match_accuracy"] == 0.5
    assert len(m["per_label"]) == 28 and m["per_label"][16]["support"] == 0
    assert m["per_label"][16]["f1"] == 0


def test_benchmark_isolation_and_readiness(client, runtime):
    assert len(client.get("/api/events").json()) == 4
    r = client.post(
        "/api/comments",
        json={
            "event_id": "benchmark",
            "text": "Thanks!",
            "idempotency_key": str(uuid4()),
        },
        headers={"X-Load-Demo-Code": "test-load-code"},
    )
    assert r.status_code == 202
    assert client.get("/api/comments").json()["total"] == 0
    assert client.get("/api/stats").json()["total"] == 0
    assert client.get("/ready").status_code == 200
    with connect() as c:
        c.execute("UPDATE runtimes SET heartbeat=now()-interval '1 minute'")
    assert client.get("/ready").status_code == 503


def test_published_fixed_128_padding_and_truncation_are_overridden(tmp_path):
    from tokenizers import Tokenizer, models, pre_tokenizers, processors
    from app.model import load_tokenizers

    t = Tokenizer(
        models.WordLevel(
            {"[UNK]": 0, "<pad>": 1, "<s>": 2, "</s>": 3, "hello": 4}, unk_token="[UNK]"
        )
    )
    t.pre_tokenizer = pre_tokenizers.Whitespace()
    t.post_processor = processors.TemplateProcessing(
        single="<s> $A </s>", special_tokens=[("<s>", 2), ("</s>", 3)]
    )
    t.enable_padding(length=128, pad_id=1, pad_token="<pad>")
    t.enable_truncation(max_length=128)
    path = tmp_path / "tokenizer.json"
    t.save(str(path))
    configured, unbounded = load_tokenizers(path)
    short = configured.encode("hello")
    assert len(short.ids) == 3 and short.attention_mask == [1, 1, 1]
    middle = configured.encode(" ".join(["hello"] * 150))
    assert len(middle.ids) == 152
    long = configured.encode(" ".join(["hello"] * 600))
    assert len(long.ids) == 512 and long.ids[-1] == 3
    assert len(unbounded.encode(" ".join(["hello"] * 600)).ids) == 602


def test_anonymous_comment_privacy_and_history(client):
    key = str(uuid4())
    body = {"event_id": "campus-community", "text": "The study spaces are helpful.",
            "idempotency_key": key, "is_anonymous": True}
    response = client.post("/api/comments", json=body)
    assert response.status_code == 202
    own = response.json()
    assert own["username"] == "Anonymous"
    assert own["user_id"] == client.get("/api/session").json()["id"]
    assert own["id"] in [x["id"] for x in client.get("/api/comments?mine=true").json()["items"]]
    assert client.post("/api/comments", json=body).json()["id"] == own["id"]
    assert client.post("/api/comments", json={**body, "is_anonymous": False}).status_code == 409
    with TestClient(app) as reader:
        assert reader.post("/api/register", json={"username": "Reader", "password": "123456"}).status_code == 201
        for item in [reader.get(f"/api/comments/{own['id']}").json(),
                     reader.get("/api/comments").json()["items"][0]]:
            assert item["username"] == "Anonymous"
            assert item["user_id"] is None
            assert item["is_anonymous"] is True
    with connect() as c:
        stored = c.execute("SELECT user_id,is_anonymous FROM comments WHERE id=%s", (own["id"],)).fetchone()
    assert str(stored["user_id"]) == own["user_id"]
    assert stored["is_anonymous"] is True


def test_home_comment_filters_use_post_dates(client):
    old = client.post("/api/comments", json={"event_id": "campus-community", "text": "A quiet study space.", "idempotency_key": str(uuid4())}).json()
    new = client.post("/api/comments", json={"event_id": "campus-makers", "text": "Great food options.", "idempotency_key": str(uuid4())}).json()
    with connect() as c:
        c.execute("UPDATE comments SET created_at='2026-01-01T12:00:00Z' WHERE id=%s", (old["id"],))
        c.execute("UPDATE comments SET created_at='2026-02-01T12:00:00Z' WHERE id=%s", (new["id"],))
    result = client.get("/api/comments", params={"event_ids": "campus-community,campus-makers"}).json()
    assert [item["id"] for item in result["items"]] == [new["id"], old["id"]]
    for board, expected in [("campus-community", old), ("campus-makers", new)]:
        result = client.get("/api/comments", params={"event_ids": board}).json()
        assert [item["id"] for item in result["items"]] == [expected["id"]]
    result = client.get("/api/comments", params={"event_ids": "campus-community,campus-makers", "after": "2026-02-01T00:00:00Z", "before": "2026-02-01T23:59:59.999Z"}).json()
    assert [item["id"] for item in result["items"]] == [new["id"]]
    result = client.get("/api/comments", params={"search": "quiet"}).json()
    assert [item["id"] for item in result["items"]] == [old["id"]]
