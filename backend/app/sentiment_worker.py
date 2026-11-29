"""Independent durable queue and HTTP client; the resident model lives in sentiment service."""

import logging
import os
import signal
import threading
import time
from uuid import uuid4
import httpx
from psycopg.types.json import Jsonb
from .db import transaction as connect, initialize
from .scaling import HOST, may_claim, sentiment_urls

REVISION = "3216a57f2a0d9c45a2e6c20157c20c49fb4bf9c7"
LABELS = ("negative", "neutral", "positive")
STOP = threading.Event()
RETRIES = 5
log = logging.getLogger("campus.sentiment")


def claim():
    with connect() as c:
        row = c.execute(
            "SELECT * FROM sentiment_jobs WHERE status='pending' AND available_at<=now() ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1"
        ).fetchone()
        if not row:
            return None
        c.execute(
            "UPDATE sentiment_jobs SET status='processing',attempts=attempts+1,lease_until=now()+interval '3 minutes' WHERE id=%s",
            (row["id"],),
        )
        c.execute(
            "UPDATE comments SET sentiment_status='processing',sentiment_error=NULL WHERE id=%s",
            (row["comment_id"],),
        )
        row["attempts"] += 1
        return row


def recover():
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM sentiment_jobs WHERE status='processing' AND lease_until<now() FOR UPDATE SKIP LOCKED"
        ).fetchall()
        for row in rows:
            state = "failed" if row["attempts"] >= 3 else "pending"
            c.execute(
                "UPDATE sentiment_jobs SET status=%s,lease_until=NULL,last_error='Worker interrupted' WHERE id=%s",
                (state, row["id"]),
            )
            c.execute(
                "UPDATE comments SET sentiment_status=%s,sentiment_error='Worker interrupted; retry available' WHERE id=%s",
                (state, row["comment_id"]),
            )
            c.execute(
                "UPDATE sentiment_analyses SET status='failed',finished_at=now(),error='Worker interrupted' WHERE job_id=%s AND status='processing'",
                (row["id"],),
            )
        return len(rows)


def validate_result(result):
    import math

    scores = result["scores"]
    if (
        set(scores) != set(LABELS)
        or any(not math.isfinite(v) or not 0 <= v <= 1 for v in scores.values())
        or abs(sum(scores.values()) - 1) > 1e-5
        or result["label"] != max(scores, key=scores.get)
    ):
        raise ValueError("Invalid sentiment scores")
    return result


class Replicas:
    """Model service replicas this worker talks to, keyed by URL.

    Each replica gets its own sentiment_runtimes row so results record which copy
    of the model produced them. Requests rotate across the URLs the autoscaler
    lists (or SENTIMENT_URL alone when it is not running).
    """

    def __init__(self, default, client=None):
        self.default = default
        self.known = {}
        self.turn = 0
        self.client = client or httpx.Client(timeout=httpx.Timeout(120, connect=2))

    def urls(self):
        return sentiment_urls(self.default)

    def register(self, url):
        response = self.client.get(url + "/metadata")
        response.raise_for_status()
        metadata = response.json()
        assert metadata["revision"] == REVISION and metadata["device"] == "cpu"
        old = self.known.get(url)
        if old and old[0] == metadata["runtime_id"]:
            return old
        runtime_id = uuid4()
        with connect() as c:
            c.execute(
                "INSERT INTO sentiment_runtimes(id,metadata) VALUES (%s,%s)",
                (runtime_id, Jsonb({**metadata, "url": url, "worker_host": HOST})),
            )
        self.known[url] = (metadata["runtime_id"], runtime_id)
        return self.known[url]

    def heartbeat(self):
        reachable = 0
        for url in self.urls():
            try:
                self.register(url)
                reachable += 1
            except Exception:
                log.warning("sentiment_replica_unreachable url=%s", url)
        if not reachable:
            raise RuntimeError("No sentiment replica reachable")
        ids = [v[1] for v in self.known.values()]
        with connect() as c:
            c.execute(
                "UPDATE sentiment_runtimes SET heartbeat=now() WHERE id = ANY(%s)",
                (ids,),
            )

    def predict(self, text):
        """POST to the next replica; move on when one is unreachable."""
        for attempt in range(RETRIES):
            urls = self.urls()
            url = urls[self.turn % len(urls)]
            self.turn += 1
            try:
                model_id, runtime_id = self.known.get(url) or self.register(url)
                response = self.client.post(url + "/predict", json={"text": text})
            except (httpx.TransportError, AssertionError):
                if attempt == RETRIES - 1:
                    raise
                STOP.wait(0.2)
                continue
            response.raise_for_status()
            result = validate_result(response.json())
            if result["runtime_id"] != model_id:
                self.known.pop(url, None)
                raise RuntimeError("Model runtime changed; reconnect required")
            return result, runtime_id
        raise RuntimeError("No sentiment replica reachable")


def execute(job, replicas):
    aid = uuid4()
    with connect() as c:
        comment = c.execute(
            "SELECT * FROM comments WHERE id=%s", (job["comment_id"],)
        ).fetchone()
        c.execute(
            "INSERT INTO sentiment_analyses(id,comment_id,job_id,model_revision,queue_ms) VALUES (%s,%s,%s,%s,EXTRACT(EPOCH FROM (now()-%s))*1000)",
            (aid, comment["id"], job["id"], REVISION, job["created_at"]),
        )
    try:
        result, runtime_id = replicas.predict(comment["text"])
        with connect() as c:
            c.execute(
                "UPDATE sentiment_analyses SET status='completed',finished_at=now(),runtime_id=%s,label=%s,scores=%s,inference_ms=%s,service_queue_ms=%s,token_count=%s,rss_mb=%s WHERE id=%s",
                (
                    runtime_id,
                    result["label"],
                    Jsonb(result["scores"]),
                    result["inference_ms"],
                    result["queue_ms"],
                    result["token_count"],
                    result["rss_mb"],
                    aid,
                ),
            )
            c.execute(
                "UPDATE comments SET sentiment_status='completed',sentiment_error=NULL WHERE id=%s",
                (comment["id"],),
            )
            c.execute(
                "UPDATE sentiment_jobs SET status='completed',lease_until=NULL WHERE id=%s",
                (job["id"],),
            )
        log.info(
            "sentiment_completed comment=%s label=%s inference_ms=%.1f",
            comment["id"],
            result["label"],
            result["inference_ms"],
        )
    except Exception:
        log.exception("sentiment_failed job=%s attempt=%s", job["id"], job["attempts"])
        state = "failed" if job["attempts"] >= 3 else "pending"
        with connect() as c:
            c.execute(
                "UPDATE sentiment_analyses SET status='failed',finished_at=now(),error='Inference unavailable; see logs' WHERE id=%s",
                (aid,),
            )
            c.execute(
                "UPDATE sentiment_jobs SET status=%s,lease_until=NULL,available_at=now()+interval '5 seconds',last_error='Inference unavailable' WHERE id=%s",
                (state, job["id"]),
            )
            c.execute(
                "UPDATE comments SET sentiment_status=%s,sentiment_error='Sentiment is temporarily unavailable. Your post is saved and can be retried.' WHERE id=%s",
                (state, comment["id"]),
            )


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    initialize()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: STOP.set())
    # No singleton lock: jobs are claimed with SKIP LOCKED, so replicas can share the queue.
    replicas = Replicas(os.getenv("SENTIMENT_URL", "http://sentiment:8000"))
    tick = 0
    while not STOP.is_set():
        if time.monotonic() - tick > 5:
            recover()
            try:
                replicas.heartbeat()
            except Exception:
                log.exception("sentiment_service_not_ready")
                STOP.wait(3)
                continue
            tick = time.monotonic()
        job = claim() if may_claim("sentiment_worker") else None
        if job:
            execute(job, replicas)
        else:
            STOP.wait(float(os.getenv("WORKER_POLL_SECONDS", "0.05")))

if __name__ == "__main__":
    main()
