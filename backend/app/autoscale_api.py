"""Admin view of the autoscaler. The API only reads its tables; it has no Docker access."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from .db import transaction


class Toggle(BaseModel):
    enabled: bool


def routes(admin_user):
    router = APIRouter(prefix="/api/admin/autoscaler", dependencies=[Depends(admin_user)])

    def snapshot(c):
        settings = c.execute(
            "SELECT enabled,heartbeat,heartbeat > now()-interval '15 seconds' AS live FROM autoscale_settings"
        ).fetchone()
        samples = c.execute(
            "SELECT at,pools FROM autoscale_samples WHERE at > now()-interval '5 minutes' ORDER BY at"
        ).fetchall()
        events = c.execute(
            "SELECT at,pool,action,replicas,backlog FROM autoscale_events ORDER BY at DESC LIMIT 20"
        ).fetchall()
        return {
            "enabled": settings["enabled"],
            "running": bool(settings["live"]),
            "pools": samples[-1]["pools"] if samples and settings["live"] else {},
            "samples": samples,
            "events": events,
        }

    @router.get("")
    def status():
        with transaction() as c:
            return snapshot(c)

    @router.put("")
    def toggle(body: Toggle):
        with transaction() as c:
            c.execute("UPDATE autoscale_settings SET enabled=%s", (body.enabled,))
            return snapshot(c)

    return router
