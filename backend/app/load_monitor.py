"""Bounded load runs on the live comment and inference pipeline."""

import asyncio
import logging
import os
import math
import secrets
from datetime import datetime, timezone
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .db import transaction

log = logging.getLogger(__name__)
SIZE = 100  # default run size; surge runs may use 300 or 1000
MAX_SIZE = 1000
COOLDOWN_SECONDS = 20
EXCELLENT_MS, TOLERABLE_MS = 2500, 6000
BARS = 100
COMPLETION_SQL = """
    SELECT s.sample,c.id AS comment_id,c.status AS emotion_status,c.sentiment_status,
        CASE WHEN e.finished IS NOT NULL AND t.finished IS NOT NULL THEN
         EXTRACT(EPOCH FROM (GREATEST(e.finished,t.finished)-c.created_at))*1000
        END::double precision AS completion_ms,
        GREATEST(e.finished,t.finished) AS finished_at
    FROM load_samples s LEFT JOIN comments c ON c.id=s.comment_id
    LEFT JOIN LATERAL (SELECT max(finished_at) FILTER(WHERE status='completed') AS finished
        FROM analyses WHERE comment_id=c.id) e ON true
    LEFT JOIN LATERAL (SELECT max(finished_at) FILTER(WHERE status='completed') AS finished
        FROM sentiment_analyses WHERE comment_id=c.id) t ON true
    WHERE s.run_id=%s ORDER BY s.sample
"""
TEXTS = (
    "The performances were wonderful! Thank you for organizing the campus concert.",
    "I was disappointed by the long line, but the student actors were amazing.",
    "The campus event starts at six in the student union.",
    "The volunteers were helpful, but the confusing signs made us miss the first session.",
)


def check_code(code):
    expected = os.getenv("LOAD_DEMO_CODE", "")
    if not expected:
        raise HTTPException(503, "Load demo is disabled on this deployment.")
    if not secrets.compare_digest((code or "").encode(), expected.encode()):
        raise HTTPException(403, "Incorrect load demo code.")


def demo_enabled():
    return os.getenv("LOAD_DEMO_ENABLED", "true").lower() == "true"


def require_demo_enabled():
    if not demo_enabled():
        raise HTTPException(503, "Load demo is disabled on this deployment.")


def percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def summarize(run, rows, samples):
    """Condense a finished run into what the comparison view needs.

    Bars follow submission order; each bar is one group of consecutive posts
    (at most BARS bars) and shows that group's p95 completion time.
    """
    times = [r["completion_ms"] for r in rows]
    done = [t for t in times if t is not None]
    finished = [r["finished_at"] for r in rows if r["finished_at"]]
    per = max(1, math.ceil(len(times) / BARS))
    bars = []
    for i in range(0, len(times), per):
        group = [t for t in times[i : i + per] if t is not None]
        bars.append(
            {"first": i + 1, "last": min(i + per, len(times)), "ms": percentile(group, 0.95)}
        )
    end = max(finished) if finished else run["created_at"]
    timeline = [
        {
            "t": (x["at"] - run["created_at"]).total_seconds(),
            **{
                pool: {k: v[k] for k in ("running", "backlog")}
                for pool, v in x["pools"].items()
            },
        }
        for x in samples
    ]
    return {
        "size": run["size"],
        "mode": run["mode"],
        "completed": len(done),
        "failed": len(times) - len(done),
        "wall_s": (end - run["created_at"]).total_seconds(),
        "p50_ms": percentile(done, 0.5),
        "p95_ms": percentile(done, 0.95),
        "colors": {
            "green": sum(t <= EXCELLENT_MS for t in done),
            "yellow": sum(EXCELLENT_MS < t <= TOLERABLE_MS for t in done),
            "red": sum(t > TOLERABLE_MS for t in done),
        },
        "peak": {
            pool: max((x[pool]["running"] for x in timeline if pool in x), default=1)
            for pool in ("emotion", "sentiment")
        },
        "bars": bars,
        "timeline": timeline,
    }


def store_summary(c, run):
    rows = c.execute(COMPLETION_SQL, (run["id"],)).fetchall()
    finished = [r["finished_at"] for r in rows if r["finished_at"]]
    end = max(finished) if finished else run["created_at"]
    samples = c.execute(
        "SELECT at,pools FROM autoscale_samples WHERE at BETWEEN %s AND %s ORDER BY at",
        (run["created_at"], end),
    ).fetchall()
    c.execute(
        "UPDATE load_runs SET summary=%s WHERE id=%s",
        (Jsonb(summarize(run, rows, samples)), run["id"]),
    )


def finalize_runs():
    """Store a summary once every post in a run has both results (or the run is over)."""
    with transaction() as c:
        runs = c.execute("""
            SELECT * FROM load_runs r WHERE summary IS NULL AND phase<>'cleared'
            AND EXISTS (SELECT 1 FROM load_samples s WHERE s.run_id=r.id AND s.comment_id IS NOT NULL)
            AND NOT EXISTS (
                SELECT 1 FROM comments c WHERE c.load_run_id=r.id AND
                (c.status IN ('pending','processing') OR c.sentiment_status IN ('pending','processing')))
            AND ((SELECT count(*) FROM load_samples s WHERE s.run_id=r.id AND s.comment_id IS NOT NULL)>=r.size
                 OR r.expires_at<=clock_timestamp() OR r.phase='clearing')
            FOR UPDATE SKIP LOCKED
        """).fetchall()
        for run in runs:
            store_summary(c, run)
    return len(runs)


def clear_pending_runs():
    with transaction() as c:
        runs = c.execute(
            "SELECT * FROM load_runs WHERE phase='clearing' FOR UPDATE SKIP LOCKED"
        ).fetchall()
        for run in runs:
            params = (run["id"],)
            for table in ("jobs", "sentiment_jobs"):
                c.execute(
                    f"""
                    UPDATE {table} SET status='failed',lease_until=NULL
                    WHERE status='pending' AND comment_id IN
                      (SELECT id FROM comments WHERE load_run_id=%s)
                """,
                    params,
                )
            active = any(
                c.execute(
                    f"""
                    SELECT 1 FROM {table} j JOIN comments c ON c.id=j.comment_id
                    WHERE c.load_run_id=%s AND j.status IN ('pending','processing') LIMIT 1
                """,
                    params,
                ).fetchone()
                for table in ("jobs", "sentiment_jobs")
            )
            if active:
                continue
            if run["summary"] is None and c.execute(
                "SELECT 1 FROM load_samples WHERE run_id=%s AND comment_id IS NOT NULL LIMIT 1",
                params,
            ).fetchone():
                store_summary(c, run)  # keep the result after the posts are deleted
            for table in (
                "load_samples",
                "analyses",
                "sentiment_analyses",
                "jobs",
                "sentiment_jobs",
            ):
                field = "run_id" if table == "load_samples" else "comment_id"
                scope = (
                    "%s"
                    if table == "load_samples"
                    else "SELECT id FROM comments WHERE load_run_id=%s"
                )
                c.execute(f"DELETE FROM {table} WHERE {field} IN ({scope})", params)
            c.execute("DELETE FROM comments WHERE load_run_id=%s", params)
            c.execute(
                "UPDATE load_runs SET phase='cleared',cleared_at=now() WHERE id=%s",
                params,
            )


async def cleanup_loop():
    while True:
        await asyncio.sleep(2)
        try:
            await asyncio.to_thread(finalize_runs)
            await asyncio.to_thread(clear_pending_runs)
        except Exception:
            log.exception("load_demo_cleanup_failed")


class StartRun(BaseModel):
    size: Literal[100, 300, 1000] = SIZE


def current_mode(c):
    row = c.execute(
        "SELECT enabled FROM autoscale_settings WHERE heartbeat > now()-interval '15 seconds'"
    ).fetchone()
    return "autoscale" if row and row["enabled"] else "baseline"


class HttpSample(BaseModel):
    sample: int = Field(ge=1, le=MAX_SIZE)
    http_ms: float = Field(ge=0, le=120_000)
    error: str | None = Field(default=None, pattern="^(timeout|request_failed)$")


def routes(admin_user, save_comment):
    router = APIRouter(
        prefix="/api/admin/load-runs", dependencies=[Depends(admin_user)]
    )

    @router.get("")
    def list_runs():
        with transaction() as c:
            runs = c.execute("""
                SELECT id,created_at,expires_at,phase,size,mode FROM load_runs
                WHERE phase<>'cleared' ORDER BY created_at DESC LIMIT 20
            """).fetchall()
            cooldown = c.execute(
                """
                SELECT max(created_at + make_interval(secs => %s)) AS until FROM load_runs
                WHERE created_at > clock_timestamp()-make_interval(secs => %s)
            """,
                (COOLDOWN_SECONDS, COOLDOWN_SECONDS),
            ).fetchone()["until"]
        return {"enabled": demo_enabled(), "cooldown_until": cooldown, "runs": runs}

    @router.get("/summaries")
    def summaries():
        """Finished runs kept for the comparison view, including cleared ones."""
        with transaction() as c:
            return c.execute("""
                SELECT id,created_at,size,mode,phase,summary FROM load_runs
                WHERE summary IS NOT NULL ORDER BY created_at DESC LIMIT 40
            """).fetchall()

    @router.post("", status_code=201)
    def start(body: StartRun | None = None):
        size = (body or StartRun()).size
        require_demo_enabled()
        with transaction() as c:
            c.execute("SELECT pg_advisory_xact_lock(715805)")
            if c.execute(
                """
                SELECT 1 FROM load_runs r WHERE
                    r.created_at > clock_timestamp()-make_interval(secs => %s)
                    OR r.phase='clearing'
                    OR (r.phase='open' AND EXISTS (
                        SELECT 1 FROM comments c WHERE c.load_run_id=r.id AND
                        (c.status IN ('pending','processing') OR c.sentiment_status IN ('pending','processing'))
                    ))
                LIMIT 1
            """,
                (COOLDOWN_SECONDS,),
            ).fetchone():
                raise HTTPException(
                    409,
                    "A run is still active or just finished. Wait a few seconds before starting another.",
                )
            c.execute(
                "DELETE FROM load_runs WHERE phase='cleared' AND summary IS NULL AND cleared_at < now()-interval '1 day'"
            )
            return c.execute(
                "INSERT INTO load_runs(id,size,mode) VALUES (%s,%s,%s) RETURNING *",
                (uuid4(), size, current_mode(c)),
            ).fetchone()

    def get_run(c, run_id, lock=""):
        row = c.execute(
            "SELECT * FROM load_runs WHERE id=%s" + lock, (run_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Load run not found.")
        return row

    @router.post("/{run_id}/samples/{sample}", status_code=202)
    def submit_sample(
        run_id: UUID,
        sample: int,
        user=Depends(admin_user),
    ):
        require_demo_enabled()
        started = perf_counter()
        with transaction() as c:
            run = get_run(c, run_id, lock=" FOR SHARE")
            if not 1 <= sample <= run["size"]:
                raise HTTPException(
                    422, f"Sample must be between 1 and {run['size']}."
                )
            if run["phase"] != "open" or run["expires_at"] <= datetime.now(
                timezone.utc
            ):
                raise HTTPException(409, "This run no longer accepts samples.")
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"{run_id}:{sample}",),
            )
            existing = c.execute(
                "SELECT comment_id FROM load_samples WHERE run_id=%s AND sample=%s",
                (run_id, sample),
            ).fetchone()
            if existing and existing["comment_id"]:
                return {"sample": sample, "comment_id": existing["comment_id"]}
            cid = save_comment(
                c,
                "benchmark",
                user["id"],
                TEXTS[(sample - 1) % len(TEXTS)],
                uuid5(run_id, str(sample)),
                run_id,
            )
            c.execute(
                """
                INSERT INTO load_samples(run_id,sample,comment_id) VALUES (%s,%s,%s)
                ON CONFLICT(run_id,sample) DO UPDATE SET comment_id=excluded.comment_id
            """,
                (run_id, sample, cid),
            )
        return {
            "sample": sample,
            "comment_id": cid,
            "server_submit_ms": (perf_counter() - started) * 1000,
        }

    @router.put("/{run_id}/measurements")
    def record(
        run_id: UUID,
        samples: list[HttpSample],
    ):
        require_demo_enabled()
        with transaction() as c:
            run = get_run(c, run_id, lock=" FOR SHARE")
            if len(samples) > run["size"] or any(
                item.sample > run["size"] for item in samples
            ):
                raise HTTPException(422, "Too many measurements.")
            if run["phase"] != "open" or run["expires_at"] <= datetime.now(
                timezone.utc
            ):
                raise HTTPException(409, "This run no longer accepts measurements.")
            for item in samples:
                c.execute(
                    """
                    INSERT INTO load_samples(run_id,sample,http_ms,submit_error) VALUES (%s,%s,%s,%s)
                    ON CONFLICT(run_id,sample) DO UPDATE SET http_ms=excluded.http_ms,submit_error=excluded.submit_error
                """,
                    (run_id, item.sample, item.http_ms, item.error),
                )
        return {"recorded": len(samples)}

    @router.get("/{run_id}")
    def detail(run_id: UUID):
        with transaction() as c:
            run = get_run(c, run_id)
            rows = c.execute(
                """
                SELECT s.sample,s.http_ms,s.submit_error,c.id AS comment_id,c.created_at,
                       c.status AS emotion_status,c.sentiment_status,e.attempts AS emotion,t.attempts AS sentiment,
                       CASE WHEN e.finished IS NOT NULL AND t.finished IS NOT NULL THEN
                        EXTRACT(EPOCH FROM (GREATEST(e.finished,t.finished)-c.created_at))*1000
                       END::double precision AS completion_ms
                FROM load_samples s LEFT JOIN comments c ON c.id=s.comment_id
                LEFT JOIN LATERAL (
                    SELECT json_agg(a ORDER BY a.started_at) AS attempts,
                        max(finished_at) FILTER(WHERE status='completed') AS finished FROM
                    (SELECT started_at,finished_at,status,queue_ms,inference_ms FROM analyses
                     WHERE comment_id=c.id) a
                ) e ON true
                LEFT JOIN LATERAL (
                    SELECT json_agg(a ORDER BY a.started_at) AS attempts,
                        max(finished_at) FILTER(WHERE status='completed') AS finished FROM
                    (SELECT started_at,finished_at,status,queue_ms,inference_ms,service_queue_ms FROM sentiment_analyses
                     WHERE comment_id=c.id) a
                ) t ON true
                WHERE s.run_id=%s ORDER BY s.sample
            """,
                (run_id,),
            ).fetchall()
        return {**run, "samples": rows, "target": run["size"]}

    @router.delete("/{run_id}", status_code=202)
    def clear(run_id: UUID):
        with transaction() as c:
            run = get_run(c, run_id, lock=" FOR UPDATE")
            if run["phase"] == "open":
                c.execute(
                    "UPDATE load_runs SET phase='clearing' WHERE id=%s", (run_id,)
                )
                return {"phase": "clearing"}
            return {"phase": run["phase"]}

    return router
