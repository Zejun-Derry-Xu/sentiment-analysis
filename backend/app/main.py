import asyncio
import hashlib
import json
from pathlib import Path
import os
import re
import secrets
import unicodedata
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID, uuid4
from fastapi import FastAPI, Request, Response, HTTPException, Depends, Header, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from psycopg.types.json import Jsonb
from .db import transaction as connect, initialize, enqueue, enqueue_sentiment
from .load_monitor import check_code, cleanup_loop, routes as monitor_routes
from .autoscale_api import routes as autoscale_routes
from .topic_summary import monitor_routes as summary_monitor_routes
from .topic_summary import routes as summary_routes
from .accounts import DEMO_ACCOUNTS, create_account, verify_password
from .config import LABELS, MODEL_REV, MODEL_REPO, DATA_REV, REPORT_DIR


@asynccontextmanager
async def lifespan(app):
    initialize()
    cleanup = asyncio.create_task(cleanup_loop())
    try:
        yield
    finally:
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup


app = FastAPI(
    title="Campus Forum · Emotion and Sentiment",
    version="0.1.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url="/api/openapi.json",
)


@app.middleware("http")
async def origin_check(request: Request, call_next):
    origins = os.getenv(
        "APP_ORIGINS", "http://localhost:5180,http://127.0.0.1:5180"
    ).split(",")
    if (
        request.method not in ("GET", "HEAD", "OPTIONS")
        and request.headers.get("origin")
        and request.headers["origin"] not in origins
    ):
        return JSONResponse({"detail": "Untrusted request origin"}, status_code=403)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # Never reflect submitted credentials (including invalid ones) in responses.
    return JSONResponse(
        {"detail": [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]},
        status_code=422,
    )


@app.exception_handler(Exception)
async def internal_error(request: Request, exc: Exception):
    import logging

    logging.getLogger("campus.api").exception(
        "request_failed method=%s path=%s",
        request.method,
        request.url.path,
        exc_info=exc,
    )
    return JSONResponse(
        {"detail": "Unable to complete this request. Please try again."},
        status_code=500,
    )


def session_user(request: Request):
    token = request.cookies.get("campus_session", "")
    if not token:
        raise HTTPException(401, "Sign in to continue.")
    with connect() as c:
        user = c.execute(
            "SELECT u.id,u.username,u.role FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=%s AND s.expires_at>now() AND u.password_hash IS NOT NULL",
            (hashlib.sha256(token.encode()).hexdigest(),),
        ).fetchone()
    if not user:
        raise HTTPException(401, "Your session expired. Please sign in again.")
    return user


def admin_user(user=Depends(session_user)):
    if user["role"] != "admin":
        raise HTTPException(403, "Administrator access required.")
    return user


def clean_text(v):
    v = v.strip()
    if not any(
        not x.isspace() and unicodedata.category(x) not in {"Cf", "Cc"} for x in v
    ) or any(ord(x) < 32 and x not in "\n\t\r" for x in v):
        raise ValueError("Enter valid text.")
    return v


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_name(cls, v):
        v = clean_text(v)
        if not re.fullmatch(r"[\w .-]+", v):
            raise ValueError(
                "Names may contain letters, numbers, spaces, dots, underscores, and hyphens."
            )
        return v


class NewComment(BaseModel):
    event_id: str = Field(max_length=50)
    text: str = Field(min_length=1, max_length=2000)
    idempotency_key: UUID
    is_anonymous: bool = False

    @field_validator("text")
    @classmethod
    def validate_text(cls, v):
        return clean_text(v)


class Handling(BaseModel):
    status: Literal["unread", "viewed", "processed"]


class Correction(BaseModel):
    labels: list[str] = Field(max_length=28)
    reason: str = Field(default="", max_length=500)

    @field_validator("labels")
    @classmethod
    def valid_labels(cls, v):
        if len(set(v)) != len(v) or any(x not in LABELS for x in v):
            raise ValueError(
                "Choose distinct labels from the supported emotion labels."
            )
        return v

    @field_validator("reason")
    @classmethod
    def valid_reason(cls, v):
        return clean_text(v) if v.strip() else ""


# A human edit replaces the model's labels everywhere labels are used (display,
# filters, statistics). The model's original output stays in `analyses`.
EDITED_LABELS = "(SELECT r.labels FROM corrections r WHERE r.comment_id=c.id ORDER BY r.created_at DESC LIMIT 1)"

SELECT_COMMENT = """SELECT c.*,u.username,e.title AS event_title,
 (SELECT row_to_json(s) FROM sentiment_analyses s WHERE s.comment_id=c.id AND s.status='completed' ORDER BY s.started_at DESC LIMIT 1) AS sentiment,
 (SELECT row_to_json(a) FROM analyses a WHERE a.comment_id=c.id AND a.status='completed' ORDER BY a.started_at DESC LIMIT 1) AS analysis,
 (SELECT json_build_object('id',r.id,'labels',r.labels,'reason',r.reason,'created_at',r.created_at,'username',ru.username)
  FROM corrections r JOIN users ru ON ru.id=r.user_id WHERE r.comment_id=c.id ORDER BY r.created_at DESC LIMIT 1) AS correction
 FROM comments c JOIN users u ON u.id=c.user_id JOIN events e ON e.id=c.event_id """


def present_comment(row, user_id):
    row = dict(row)
    if row.get("is_anonymous"):
        owner_id = row["user_id"]
        row["username"] = "Anonymous"
        if owner_id != user_id:
            row["user_id"] = None
        if row.get("correction"):
            row["correction"] = {**row["correction"], "username": "Anonymous editor"}
    return row


def get_comment(c, comment_id, user_id):
    row = c.execute(SELECT_COMMENT + " WHERE c.id=%s", (comment_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Post not found.")
    return present_comment(row, user_id)


@app.get("/health")
def health():
    return {"status": "ok", "version": "0.1.0"}


@app.get("/ready")
def ready():
    with connect() as c:
        runtime = c.execute(
            "SELECT id FROM runtimes WHERE heartbeat>now()-interval '30 seconds' ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
    if not runtime:
        raise HTTPException(503, "The emotion worker is not ready.")
    result = {"database": "ok", "worker": "ready", "runtime_id": runtime["id"]}
    if os.getenv("ENABLE_SENTIMENT", "false").lower() == "true":
        with connect() as c:
            sentiment = c.execute(
                "SELECT id FROM sentiment_runtimes WHERE heartbeat>now()-interval '30 seconds' ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        if not sentiment:
            raise HTTPException(503, "The sentiment worker is not ready.")
        result["sentiment_worker"] = "ready"
        result["sentiment_runtime_id"] = sentiment["id"]
    return result


def start_session(c, request, response, user):
    old = request.cookies.get("campus_session", "")
    if old:
        c.execute(
            "DELETE FROM sessions WHERE token_hash=%s",
            (hashlib.sha256(old.encode()).hexdigest(),),
        )
    token = secrets.token_urlsafe(32)
    c.execute(
        "INSERT INTO sessions VALUES (%s,%s,now()+interval '30 days')",
        (hashlib.sha256(token.encode()).hexdigest(), user["id"]),
    )
    response.set_cookie(
        "campus_session",
        token,
        httponly=True,
        samesite="lax",
        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        max_age=30 * 86400,
    )
    return user


@app.post("/api/register", status_code=201)
def register(body: Login, request: Request, response: Response):
    if body.username.casefold() in DEMO_ACCOUNTS:
        raise HTTPException(409, "This username is reserved.")
    with connect() as c:
        user = create_account(c, body.username, body.password)
        if not user:
            raise HTTPException(409, "This username is already in use.")
        return start_session(c, request, response, user)


@app.post("/api/session")
def login(body: Login, request: Request, response: Response):
    with connect() as c:
        user = c.execute(
            "SELECT id,username,role,password_hash FROM users WHERE login_name=%s",
            (body.username.casefold(),),
        ).fetchone()
        if not verify_password(
            body.password, user.pop("password_hash") if user else None
        ):
            raise HTTPException(401, "Incorrect username or password.")
        return start_session(c, request, response, user)


@app.get("/api/session")
def me(user=Depends(session_user)):
    return user


@app.delete("/api/session", status_code=204)
def logout(request: Request, response: Response):
    token = request.cookies.get("campus_session", "")
    with connect() as c:
        c.execute(
            "DELETE FROM sessions WHERE token_hash=%s",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
    response.delete_cookie("campus_session")


@app.get("/api/events")
def events(user=Depends(session_user)):
    with connect() as c:
        return c.execute(
            "SELECT e.*,count(c.id) AS comment_count FROM events e LEFT JOIN comments c ON c.event_id=e.id WHERE NOT e.is_benchmark GROUP BY e.id ORDER BY starts_at"
        ).fetchall()


class Topic(BaseModel):
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=500)

    @field_validator("title", "description")
    @classmethod
    def validate_text(cls, value):
        return clean_text(value)


@app.post("/api/events", status_code=201)
def create_topic(body: Topic, user=Depends(admin_user)):
    with connect() as c:
        row = c.execute(
            """INSERT INTO events(id,title,category,description,location,starts_at)
            VALUES (%s,%s,'CAMPUS DISCUSSION',%s,'Campus Forum',now()) RETURNING *""",
            (str(uuid4()), body.title, body.description),
        ).fetchone()
        return {**row, "comment_count": 0}


@app.get("/api/model")
def model_info():
    return {
        "repo": MODEL_REPO,
        "revision": MODEL_REV,
        "dataset_revision": DATA_REV,
        "labels": LABELS,
        "threshold": 0.5,
        "comparison": ">",
        "language": "English",
        "mode": "public_demo",
        "max_tokens": 512,
        "topic_summary_enabled": bool(os.getenv("SUMMARY_OLLAMA_URL")),
        "description": "Scores describe emotions expressed in English text, not a person’s mental state. No automatic moderation.",
    }


@app.get("/api/runtime")
def runtime_info():
    with connect() as c:
        return c.execute(
            "SELECT * FROM runtimes ORDER BY started_at DESC LIMIT 1"
        ).fetchone()


@app.get("/api/sentiment/runtime")
def sentiment_runtime_info():
    with connect() as c:
        return c.execute(
            "SELECT * FROM sentiment_runtimes ORDER BY started_at DESC LIMIT 1"
        ).fetchone()


@app.post("/api/comments", status_code=202)
def post_comment(
    body: NewComment,
    user=Depends(session_user),
    x_load_demo_code: str | None = Header(default=None),
):
    if body.event_id == "benchmark":
        admin_user(user)
        check_code(x_load_demo_code)
    with connect() as c:
        if not c.execute(
            "SELECT 1 FROM events WHERE id=%s", (body.event_id,)
        ).fetchone():
            raise HTTPException(404, "Forum board not found.")
        cid = save_comment(
            c, body.event_id, user["id"], body.text, body.idempotency_key, is_anonymous=body.is_anonymous
        )
        return get_comment(c, cid, user["id"])


def save_comment(c, event_id, user_id, body_text, key, load_run_id=None, is_anonymous=False):
    # ON CONFLICT also handles a simultaneous duplicate browser submission.
    row = c.execute(
        "INSERT INTO comments(id,event_id,user_id,text,idempotency_key,load_run_id,is_anonymous) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(user_id,idempotency_key) DO NOTHING RETURNING id",
        (uuid4(), event_id, user_id, body_text, key, load_run_id, is_anonymous),
    ).fetchone()
    if row:
        enqueue(c, "comment", row["id"])
        enqueue_sentiment(c, row["id"])
    else:
        row = c.execute(
            "SELECT id,event_id,text,is_anonymous FROM comments WHERE user_id=%s AND idempotency_key=%s",
            (user_id, key),
        ).fetchone()
        if row["event_id"] != event_id or row["text"] != body_text or row["is_anonymous"] != is_anonymous:
            raise HTTPException(
                409, "This submission key was already used for a different post."
            )
    return row["id"]


def add_date_filters(conditions, params, after, before):
    for value, operator in [(after, ">="), (before, "<=")]:
        if value:
            if value.tzinfo is None:
                raise HTTPException(422, "Dates must include a time zone.")
            conditions.append("c.created_at " + operator + " %s")
            params.append(value)
    if after and before and after > before:
        raise HTTPException(422, "The start date must not be after the end date.")


@app.get("/api/comments")
def comments(
    event_ids: str | None = Query(default=None, max_length=5000),
    search: str | None = Query(default=None, max_length=2000),
    event_id: str | None = None,
    label: str | None = None,
    sentiment: Literal["negative", "neutral", "positive"] | None = None,
    sentiment_status: Literal["pending", "processing", "completed", "failed"]
    | None = None,
    status: Literal["pending", "processing", "completed", "failed"] | None = None,
    handling: Literal["unread", "viewed", "processed"] | None = None,
    after: datetime | None = None,
    before: datetime | None = None,
    mine: bool = False,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    user=Depends(session_user),
):
    conditions = ["NOT e.is_benchmark"]
    params = []
    if event_ids is not None:
        conditions.append("c.event_id = ANY(%s)")
        params.append(event_ids.split(","))
    if search and search.strip():
        conditions.append("strpos(lower(c.text || ' ' || e.title), lower(%s)) > 0")
        params.append(search.strip())

    for col, val in [
        ("c.event_id", event_id),
        ("c.status", status),
        ("c.handling", handling),
    ]:
        if val is not None:
            conditions.append(col + "=%s")
            params.append(val)
    if sentiment_status:
        conditions.append("c.sentiment_status=%s")
        params.append(sentiment_status)
    if sentiment:
        conditions.append(
            "EXISTS(SELECT 1 FROM sentiment_analyses s WHERE s.comment_id=c.id AND s.status='completed' AND s.label=%s)"
        )
        params.append(sentiment)
    if label:
        if label not in LABELS:
            raise HTTPException(422, "Unknown emotion label.")
        conditions.append(
            "EXISTS(SELECT 1 FROM analyses a WHERE a.comment_id=c.id AND a.status='completed' AND COALESCE("
            + EDITED_LABELS
            + ",a.labels) @> %s)"
        )
        params.append(Jsonb([label]))
    add_date_filters(conditions, params, after, before)
    if mine:
        conditions.append("c.user_id=%s")
        params.append(user["id"])
    where = " WHERE " + " AND ".join(conditions)
    with connect() as c:
        total = c.execute(
            "SELECT count(*) AS n FROM comments c JOIN events e ON e.id=c.event_id"
            + where,
            params,
        ).fetchone()["n"]
        items = c.execute(
            SELECT_COMMENT
            + where
            + " ORDER BY c.created_at DESC,c.id DESC LIMIT %s OFFSET %s",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
    return {"items": [present_comment(row, user["id"]) for row in items], "total": total, "page": page, "page_size": page_size}


def scoped_stats(c, after, before, event_id=None):
    conditions = ["NOT e.is_benchmark"]
    params = []
    add_date_filters(conditions, params, after, before)
    if event_id is not None:
        conditions.append("c.event_id=%s")
        params.append(event_id)
    where = " WHERE " + " AND ".join(conditions)
    result = c.execute(
        """SELECT count(*) AS total,
    count(*) FILTER(WHERE c.status='completed' AND c.sentiment_status='completed') AS completed,
    count(*) FILTER(WHERE c.status IN ('pending','processing') OR c.sentiment_status IN ('pending','processing')) AS waiting,
    count(*) FILTER(WHERE c.status='failed' OR c.sentiment_status='failed') AS failed,
    count(*) FILTER(WHERE c.handling='unread') AS unread
    FROM comments c JOIN events e ON e.id=c.event_id """
        + where,
        params,
    ).fetchone()
    counts = c.execute(
        """SELECT s.label,count(*) AS n FROM comments c JOIN events e ON e.id=c.event_id
    JOIN LATERAL (SELECT label FROM sentiment_analyses WHERE comment_id=c.id AND status='completed' ORDER BY started_at DESC LIMIT 1) s ON true
    """
        + where
        + " GROUP BY s.label",
        params,
    ).fetchall()
    result["sentiment"] = {label: 0 for label in ("negative", "neutral", "positive")}
    result["sentiment"].update({r["label"]: r["n"] for r in counts})
    result["sentiment_completed"] = sum(result["sentiment"].values())
    result["emotions"] = c.execute(
        """SELECT label,count(*) AS count FROM comments c JOIN events e ON e.id=c.event_id
    JOIN LATERAL (SELECT labels FROM analyses WHERE comment_id=c.id AND status='completed' ORDER BY started_at DESC LIMIT 1) a ON true
    CROSS JOIN LATERAL jsonb_array_elements_text(COALESCE("""
        + EDITED_LABELS
        + """,a.labels)) AS label"""
        + where
        + " GROUP BY label ORDER BY count(*) DESC,label",
        params,
    ).fetchall()
    return result


@app.get("/api/stats")
def stats(
    after: datetime | None = None,
    before: datetime | None = None,
    event_id: str | None = None,
    include_topics: bool = False,
    user=Depends(admin_user),
):
    with connect() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        result = scoped_stats(c, after, before, event_id)
        if include_topics:
            result["topics"] = {
                row["id"]: scoped_stats(c, after, before, row["id"])
                for row in c.execute("SELECT id FROM events WHERE NOT is_benchmark")
            }
        return result


@app.post("/api/comments/{comment_id}/sentiment/retry", status_code=202)
def retry_sentiment(comment_id: UUID, user=Depends(session_user)):
    with connect() as c:
        row = c.execute(
            "SELECT * FROM comments WHERE id=%s FOR UPDATE", (comment_id,)
        ).fetchone()
        if not row or row["load_run_id"]:
            raise HTTPException(404, "Post not found.")
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            raise HTTPException(
                403, "Only the author or an administrator can retry this post."
            )
        if row["sentiment_status"] != "failed":
            raise HTTPException(409, "Only failed sentiment jobs can be retried.")
        c.execute(
            "UPDATE comments SET sentiment_status='pending',sentiment_error=NULL WHERE id=%s",
            (comment_id,),
        )
        enqueue_sentiment(c, comment_id)
        return get_comment(c, comment_id, user["id"])


@app.get("/api/comments/{comment_id}")
def comment_detail(comment_id: UUID, user=Depends(session_user)):
    with connect() as c:
        row = get_comment(c, comment_id, user["id"])
        if row["load_run_id"] or (
            row["event_id"] == "benchmark" and user["role"] != "admin"
        ):
            raise HTTPException(404, "Post not found.")
        if user["role"] != "admin":
            return row
        row["correction_history"] = c.execute(
            "SELECT r.*,u.username FROM corrections r JOIN users u ON u.id=r.user_id WHERE comment_id=%s ORDER BY created_at DESC",
            (comment_id,),
        ).fetchall()
        row["handling_history"] = c.execute(
            "SELECT h.*,u.username FROM handling_history h JOIN users u ON u.id=h.user_id WHERE comment_id=%s ORDER BY created_at DESC",
            (comment_id,),
        ).fetchall()
        if row.get("is_anonymous"):
            for entry in row["correction_history"]:
                entry["username"] = "Anonymous editor"
                entry["user_id"] = None
        row["attempts"] = c.execute(
            "SELECT id,status,started_at,finished_at,error FROM analyses WHERE comment_id=%s ORDER BY started_at",
            (comment_id,),
        ).fetchall()
        row["sentiment_attempts"] = c.execute(
            "SELECT id,status,started_at,finished_at,error FROM sentiment_analyses WHERE comment_id=%s ORDER BY started_at",
            (comment_id,),
        ).fetchall()
        return row


@app.post("/api/comments/{comment_id}/retry", status_code=202)
def retry(comment_id: UUID, user=Depends(session_user)):
    with connect() as c:
        row = c.execute(
            "SELECT * FROM comments WHERE id=%s FOR UPDATE", (comment_id,)
        ).fetchone()
        if not row or row["load_run_id"]:
            raise HTTPException(404, "Post not found.")
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            raise HTTPException(
                403, "Only the author or an administrator can retry this post."
            )
        if row["status"] != "failed":
            raise HTTPException(409, "Only failed emotion jobs can be retried.")
        c.execute(
            "UPDATE comments SET status='pending',last_error=NULL WHERE id=%s",
            (comment_id,),
        )
        enqueue(c, "comment", comment_id)
        return get_comment(c, comment_id, user["id"])


@app.put("/api/comments/{comment_id}/handling")
def handle(comment_id: UUID, body: Handling, user=Depends(admin_user)):
    with connect() as c:
        row = c.execute(
            "SELECT handling FROM comments WHERE id=%s AND load_run_id IS NULL FOR UPDATE",
            (comment_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Post not found.")
        c.execute(
            "UPDATE comments SET handling=%s WHERE id=%s", (body.status, comment_id)
        )
        c.execute(
            "INSERT INTO handling_history(id,comment_id,user_id,previous_status,new_status) VALUES (%s,%s,%s,%s,%s)",
            (uuid4(), comment_id, user["id"], row["handling"], body.status),
        )
    return {"handling": body.status}


@app.post("/api/comments/{comment_id}/corrections", status_code=201)
def correct(comment_id: UUID, body: Correction, user=Depends(session_user)):
    with connect() as c:
        row = get_comment(c, comment_id, user["id"])
        if row["load_run_id"]:
            raise HTTPException(404, "Post not found.")
        if user["role"] != "admin" and row["user_id"] != user["id"]:
            raise HTTPException(
                403, "Only the author or an administrator can edit the emotion."
            )
        if row["status"] != "completed":
            raise HTTPException(
                409, "Emotion analysis must complete before the emotion can be edited."
            )
        return c.execute(
            "INSERT INTO corrections(id,comment_id,user_id,labels,reason) VALUES (%s,%s,%s,%s,%s) RETURNING *",
            (uuid4(), comment_id, user["id"], Jsonb(body.labels), body.reason),
        ).fetchone()


SENTIMENT_EVALUATION_FILE = (
    Path(__file__).with_name("data") / "sentiment-evaluation.json"
)


@app.get("/api/sentiment/evaluation")
def sentiment_evaluation():
    # Recorded official full-test run; never infer a score from live forum posts.
    return json.loads(SENTIMENT_EVALUATION_FILE.read_text())


@app.get("/api/sentiment/evaluation/download")
def sentiment_evaluation_download():
    return FileResponse(
        SENTIMENT_EVALUATION_FILE,
        media_type="application/json",
        filename="sentiment-official-test-report.json",
    )


@app.get("/api/evaluations")
def evaluations():
    with connect() as c:
        return c.execute(
            "SELECT * FROM evaluations ORDER BY created_at DESC LIMIT 50"
        ).fetchall()


@app.get("/api/evaluations/{run_id}")
def evaluation(run_id: UUID):
    with connect() as c:
        row = c.execute("SELECT * FROM evaluations WHERE id=%s", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Evaluation not found.")
    return row


@app.get("/api/evaluations/{run_id}/files/{filename}")
def evaluation_file(
    run_id: UUID,
    filename: Literal["metrics.json", "predictions.jsonl", "metadata.json"],
):
    run = evaluation(run_id)
    path = REPORT_DIR / "evaluations" / str(run_id) / filename
    if run["status"] != "completed" or not path.is_file():
        raise HTTPException(404, "Evaluation file is not available yet.")
    return FileResponse(path, filename=f"{run_id}-{filename}")


@app.get("/api/benchmarks")
def benchmarks():
    with connect() as c:
        return c.execute(
            "SELECT * FROM benchmarks ORDER BY created_at DESC LIMIT 20"
        ).fetchall()


app.include_router(monitor_routes(admin_user, save_comment))
app.include_router(autoscale_routes(admin_user))
app.include_router(summary_routes(session_user))
app.include_router(summary_monitor_routes(admin_user))


from .invitations import routes as invitation_routes
app.include_router(invitation_routes(session_user))
