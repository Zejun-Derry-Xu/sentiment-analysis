"""Shared view of the autoscaler's decisions, read by worker replicas.

Without a live autoscaler (heartbeat older than STALE seconds) every replica works
and the sentiment worker talks to SENTIMENT_URL, which is the plain Compose setup.
"""

import os
import socket
import time

from .db import transaction

STALE = 15
HOST = os.getenv("HOSTNAME") or socket.gethostname()
_cache = {"at": 0.0, "state": None}


def state(ttl=1.0):
    """Return {"emotion": [...hosts], "sentiment": [...urls]} or None when unmanaged."""
    now = time.monotonic()
    if now - _cache["at"] > ttl:
        try:
            with transaction() as c:
                row = c.execute(
                    "SELECT active FROM autoscale_settings WHERE heartbeat > now() - make_interval(secs => %s)",
                    (STALE,),
                ).fetchone()
            _cache["state"] = row["active"] if row else None
        except Exception:
            _cache["state"] = None
        _cache["at"] = now
    return _cache["state"]


def may_claim(pool):
    managed = state()
    return managed is None or HOST in managed.get(pool, [])


def sentiment_urls(default):
    managed = state()
    urls = managed.get("sentiment_urls") if managed else None
    return urls or [default]
