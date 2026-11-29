#!/usr/bin/env python3
"""One-command surge test for the autoscaling demo (standard library only).

    python3 scripts/autoscale-demo.py --url http://localhost:5180            # autoscaling on
    python3 scripts/autoscale-demo.py --url http://localhost:5180 --baseline # one replica each
    python3 scripts/autoscale-demo.py --url https://<host> --size 300 --clear

Asks for the admin password, sends the posts with 32 parallel requests, prints a
status line every 2 seconds, and ends with a summary. The run's result is also
kept on the Performance Monitor page under "Compare runs".
"""

import argparse
import getpass
import http.cookiejar
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def client(base):
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with opener.open(req, timeout=30) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            detail = e.read().decode()[:300]
            raise SystemExit(f"{method} {path} failed ({e.code}): {detail}")

    return call


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", required=True, help="site root, e.g. http://localhost:5180")
    p.add_argument("--user", default="admin")
    p.add_argument("--size", type=int, default=300, choices=(100, 300, 1000))
    p.add_argument("--baseline", action="store_true", help="turn autoscaling off for this run")
    p.add_argument("--clear", action="store_true", help="delete the test posts afterwards")
    args = p.parse_args()
    call = client(args.url.rstrip("/"))
    password = os.getenv("DEMO_ADMIN_PASSWORD") or getpass.getpass(f"Password for {args.user}: ")
    call("POST", "/api/session", {"username": args.user, "password": password})

    scaler = call("GET", "/api/admin/autoscaler")
    if not scaler["running"] and not args.baseline:
        print("Note: the autoscaler is not running here, so this run uses one replica each.")
    if scaler["running"]:
        call("PUT", "/api/admin/autoscaler", {"enabled": not args.baseline})
        time.sleep(3 if args.baseline else 0)  # let spare replicas pause before a baseline
    run = call("POST", "/api/admin/load-runs", {"size": args.size})
    mode = "without autoscaling" if args.baseline else "with autoscaling"
    print(f"Run {run['id'][:8]} · {args.size} posts · {mode}")

    started = time.monotonic()
    sent = [0]
    lock = threading.Lock()

    def send(n):
        call("POST", f"/api/admin/load-runs/{run['id']}/samples/{n}")
        with lock:
            sent[0] += 1

    pool = ThreadPoolExecutor(max_workers=32)
    futures = [pool.submit(send, n) for n in range(1, args.size + 1)]
    peak = {"emotion": 1, "sentiment": 1}
    while True:
        time.sleep(2)
        detail = call("GET", f"/api/admin/load-runs/{run['id']}")
        rows = detail["samples"]
        done = sum(
            r["emotion_status"] == "completed" and r["sentiment_status"] == "completed" for r in rows
        )
        failed = sum("failed" in (r["emotion_status"], r["sentiment_status"]) for r in rows)
        pools = call("GET", "/api/admin/autoscaler").get("pools") or {}
        for name in peak:
            if name in pools:
                peak[name] = max(peak[name], pools[name]["running"])
        e, s = pools.get("emotion", {}), pools.get("sentiment", {})
        elapsed = time.monotonic() - started
        print(
            f"t={elapsed:4.0f}s  sent {sent[0]:>4}/{args.size}  done {done:>4}  "
            f"waiting e={e.get('backlog', '-')} s={s.get('backlog', '-')}  "
            f"replicas emotion {e.get('running', 1)}/{e.get('max', 1)} "
            f"sentiment {s.get('running', 1)}/{s.get('max', 1)}  "
            f"{done / max(elapsed, 0.1):5.1f} posts/s"
        )
        if all(f.done() for f in futures) and done + failed >= args.size:
            break
    pool.shutdown()
    times = sorted(r["completion_ms"] for r in rows if r["completion_ms"] is not None)
    p95 = times[max(0, int(0.95 * len(times)) - 1)] / 1000 if times else 0
    red = sum(t > 6000 for t in times)
    print("\nSummary")
    print(f"  mode            {mode}")
    print(f"  all results in  {time.monotonic() - started:.1f} s")
    print(f"  p95 wait        {p95:.1f} s per post")
    print(f"  red (> 6 s)     {red}/{len(times)}")
    print(f"  peak replicas   emotion {peak['emotion']} · sentiment {peak['sentiment']}")
    print(f"  failed          {failed}")
    if args.clear:
        time.sleep(3)  # give the server a moment to store the run summary
        call("DELETE", f"/api/admin/load-runs/{run['id']}")
        print("  test posts are being cleared; the summary stays in Compare runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
