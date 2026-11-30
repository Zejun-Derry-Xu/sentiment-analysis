"""Scale classifier replicas with the queue backlog (Compose, Docker Engine API).

Compose creates every replica up front (`scale: MAX` in compose.autoscale.yaml).
This service only starts, pauses, unpauses and stops those containers, and only
for the three services below in its own Compose project.

Warm mode (default) keeps spare replicas loaded and paused: a paused container
uses no CPU and resumes in about a second. AUTOSCALE_WARM=0 stops spares
instead, so every scale-up is a real cold start (model loads from disk).

Workers learn which replicas may take jobs from autoscale_settings.active, so a
replica is taken out of rotation, drained, and only then paused.
"""

import logging
import math
import os
import signal
import threading
import time
from dataclasses import dataclass, field

import httpx
from psycopg.types.json import Jsonb

from .db import initialize, transaction

log = logging.getLogger("campus.autoscaler")
STOP = threading.Event()
SERVICES = {"worker", "sentiment", "sentiment-worker"}
TICK = float(os.getenv("AUTOSCALE_TICK_SECONDS", "2"))
DRAIN = float(os.getenv("AUTOSCALE_DRAIN_SECONDS", "3"))
WARM = os.getenv("AUTOSCALE_WARM", "1") != "0"


@dataclass
class Rule:
    minimum: int = 1
    maximum: int = 4
    per_replica: int = 20
    cooldown: float = 30
    step: float = 15


@dataclass
class PoolState:
    desired: int = 1
    last_busy: float = 0
    last_down: float = 0


def decide(rule, state, backlog, enabled, now):
    """Return the new desired replica count; updates state in place.

    Scale up at once; scale down one replica at a time, only after the backlog
    has been empty for `cooldown` seconds, at most every `step` seconds.
    Disabled means fixed at the minimum (the "no autoscaling" baseline).
    """
    if not enabled:
        state.desired = rule.minimum
        return state.desired
    target = min(rule.maximum, max(rule.minimum, math.ceil(backlog / rule.per_replica)))
    if backlog > 0:
        state.last_busy = now
    if target > state.desired:
        state.desired = target
    elif (
        backlog == 0
        and state.desired > rule.minimum
        and now - state.last_busy >= rule.cooldown
        and now - state.last_down >= rule.step
    ):
        state.desired -= 1
        state.last_down = now
    return state.desired


def rule_from_env(prefix, default_max):
    env = lambda k, d: os.getenv(f"{prefix}_{k}", d)
    return Rule(
        minimum=1,
        maximum=int(env("MAX", str(default_max))),
        per_replica=int(env("PER_REPLICA", "20")),
        cooldown=float(os.getenv("AUTOSCALE_COOLDOWN_SECONDS", "30")),
        step=float(os.getenv("AUTOSCALE_STEP_SECONDS", "15")),
    )


class Docker:
    def __init__(self, socket="/var/run/docker.sock"):
        self.http = httpx.Client(
            transport=httpx.HTTPTransport(uds=socket), base_url="http://docker", timeout=40
        )
        me = self.http.get(f"/containers/{os.environ['HOSTNAME']}/json").json()
        self.project = me["Config"]["Labels"]["com.docker.compose.project"]

    def containers(self):
        import json

        filters = json.dumps({"label": [f"com.docker.compose.project={self.project}"]})
        rows = self.http.get("/containers/json", params={"all": 1, "filters": filters}).json()
        out = {name: [] for name in SERVICES}
        for row in rows:
            service = row["Labels"].get("com.docker.compose.service")
            if service in SERVICES:
                out[service].append(
                    {
                        "id": row["Id"],
                        "host": row["Id"][:12],
                        "name": row["Names"][0].lstrip("/"),
                        "state": row["State"],
                        # Compose waits for "(healthy)" on `up`; a replica paused while its
                        # healthcheck still says "starting" makes `up` report a failure.
                        "healthy": "(health" not in row.get("Status", "") or "(healthy)" in row["Status"],
                        "number": int(row["Labels"].get("com.docker.compose.container-number", 0)),
                    }
                )
        for items in out.values():
            items.sort(key=lambda c: c["number"])
        return out

    def act(self, container, action):
        assert action in ("start", "stop", "pause", "unpause")
        params = {"t": 30} if action == "stop" else None
        r = self.http.post(f"/containers/{container['id']}/{action}", params=params)
        if r.status_code not in (204, 304):
            log.warning("docker_%s_failed %s %s", action, container["name"], r.text[:200])
        else:
            log.info("docker_%s %s", action, container["name"])


@dataclass
class Pool:
    name: str
    rule: Rule
    services: tuple
    state: PoolState = field(default_factory=PoolState)
    active: dict = field(default_factory=dict)  # service -> set of container ids
    draining: dict = field(default_factory=dict)  # container id -> (container, since)


class Autoscaler:
    def __init__(self, docker):
        self.docker = docker
        self.probe = httpx.Client(timeout=1.5)
        self.pools = [
            Pool("emotion", rule_from_env("EMOTION", 4), ("worker",)),
            Pool("sentiment", rule_from_env("SENTIMENT", 4), ("sentiment", "sentiment-worker")),
        ]
        self.last_prune = 0.0

    def ready(self, service, c, helpers):
        if c["state"] != "running":
            return False
        if service == "worker":
            return c["host"] in helpers
        if service == "sentiment":
            try:
                return self.probe.get(f"http://{c['name']}:8000/health").json().get("ready") is True
            except Exception:
                return False
        return True

    def shelve(self, c):
        self.docker.act(c, "pause" if WARM else "stop")

    def tick(self):
        now = time.monotonic()
        containers = self.docker.containers()
        with transaction() as db:
            enabled = db.execute("SELECT enabled FROM autoscale_settings").fetchone()["enabled"]
            backlog = {
                "emotion": db.execute(
                    "SELECT count(*) AS n FROM jobs WHERE kind='comment' AND status IN ('pending','processing')"
                ).fetchone()["n"],
                "sentiment": db.execute(
                    "SELECT count(*) AS n FROM sentiment_jobs WHERE status IN ('pending','processing')"
                ).fetchone()["n"],
            }
            runtimes = db.execute(
                "SELECT metadata->>'host' AS host, metadata->>'role' AS role, heartbeat > now()-interval '30 seconds' AS live FROM runtimes WHERE metadata ? 'host'"
            ).fetchall()
        helpers = {r["host"] for r in runtimes}
        primaries = {r["host"] for r in runtimes if r["role"] == "primary" and r["live"]}
        report = {}
        for pool in self.pools:
            before = pool.state.desired
            desired = decide(pool.rule, pool.state, backlog[pool.name], enabled, now)
            for service in pool.services:
                self.reconcile(pool, service, containers[service], desired, primaries, helpers, now)
            running = len(pool.active.get(pool.services[0], ()))
            report[pool.name] = {
                "running": running,
                "desired": desired,
                "max": pool.rule.maximum,
                "backlog": backlog[pool.name],
            }
            if desired != before:
                with transaction() as db:
                    db.execute(
                        "INSERT INTO autoscale_events(pool,action,replicas,backlog) VALUES (%s,%s,%s,%s)",
                        (pool.name, "up" if desired > before else "down", desired, backlog[pool.name]),
                    )
        by_id = {c["id"]: c for items in containers.values() for c in items}
        emotion, sentiment = self.pools
        active = {
            "emotion": [by_id[i]["host"] for i in emotion.active.get("worker", ()) if i in by_id],
            "sentiment_worker": [
                by_id[i]["host"] for i in sentiment.active.get("sentiment-worker", ()) if i in by_id
            ],
            "sentiment_urls": [
                f"http://{by_id[i]['name']}:8000" for i in sentiment.active.get("sentiment", ()) if i in by_id
            ],
        }
        with transaction() as db:
            db.execute(
                "UPDATE autoscale_settings SET active=%s,heartbeat=now()", (Jsonb(active),)
            )
            db.execute("INSERT INTO autoscale_samples(pools) VALUES (%s)", (Jsonb(report),))
            if now - self.last_prune > 60:
                db.execute("DELETE FROM autoscale_samples WHERE at < now()-interval '1 hour'")
                db.execute("DELETE FROM autoscale_events WHERE at < now()-interval '1 day'")
                self.last_prune = now
        return report

    def reconcile(self, pool, service, items, desired, primaries, helpers, now):
        active = pool.active.setdefault(service, set())
        present = {c["id"]: c for c in items}
        active &= {i for i, c in present.items() if c["state"] == "running"}
        primary = {c["id"] for c in items if service == "worker" and c["host"] in primaries}
        active |= primary  # the primary emotion worker is never taken out of rotation
        # Finish draining: pause/stop replicas that left rotation DRAIN seconds ago.
        for cid, (c, since) in list(pool.draining.items()):
            if c["service"] != service:
                continue  # the sentiment pool drains two services; handle each in its own pass
            if cid not in present or present[cid]["state"] != "running":
                pool.draining.pop(cid)
            elif now - since >= DRAIN:
                self.shelve(present[cid])
                pool.draining.pop(cid)
        # Scale down: take the newest non-primary replica out of rotation.
        while len(active) > desired:
            if service == "worker" and not primaries:
                break  # never risk pausing the primary (it holds the lock and runs evaluations)
            spare = [i for i in active if i not in primary]
            if not spare:
                break
            victim = max(spare, key=lambda i: present[i]["number"])
            active.discard(victim)
            pool.draining[victim] = ({**present[victim], "service": service}, now)
        # Scale up: resume paused replicas first, then start stopped ones.
        if len(active) < desired:
            for c in items:
                if len(active) >= desired:
                    break
                if c["id"] in active or c["id"] in pool.draining:
                    continue
                if c["state"] == "paused":
                    self.docker.act(c, "unpause")
                    c["state"] = "running"
                elif c["state"] in ("exited", "created"):
                    self.docker.act(c, "start")
                    continue  # cold start: joins once the model has loaded
                if self.ready(service, c, helpers):
                    active.add(c["id"])
        # Spares that are running but not needed: shelve once loaded (warm) or now (cold).
        for c in items:
            if (
                c["state"] == "running"
                and c["id"] not in active
                and c["id"] not in pool.draining
                and c["id"] not in primary
                and c.get("healthy", True)
                and (not WARM or self.ready(service, c, helpers))
                and len(active) >= desired
            ):
                if service == "worker" and not primaries:
                    continue  # wait until we know which emotion worker is primary
                self.shelve(c)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    initialize()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: STOP.set())
    scaler = Autoscaler(Docker())
    log.info("autoscaler_ready project=%s warm=%s", scaler.docker.project, WARM)
    while not STOP.is_set():
        started = time.monotonic()
        try:
            scaler.tick()
        except Exception:
            log.exception("autoscale_tick_failed")
        STOP.wait(max(0.2, TICK - (time.monotonic() - started)))


if __name__ == "__main__":
    main()
