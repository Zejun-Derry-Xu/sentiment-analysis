import React, { useEffect, useState } from "react";

type PoolStat = { running: number; desired: number; max: number; backlog: number };
type Pools = { emotion?: PoolStat; sentiment?: PoolStat };
type Status = {
  enabled: boolean;
  running: boolean;
  pools: Pools;
  samples: { at: string; pools: Pools }[];
  events: { at: string; pool: string; action: string; replicas: number; backlog: number }[];
};
type Bar = { first: number; last: number; ms: number | null };
type Summary = {
  size: number;
  mode: "baseline" | "autoscale";
  completed: number;
  failed: number;
  wall_s: number;
  p50_ms: number | null;
  p95_ms: number | null;
  colors: { green: number; yellow: number; red: number };
  peak: { emotion: number; sentiment: number };
  bars: Bar[];
};
type SavedRun = {
  id: string;
  created_at: string;
  size: number;
  mode: Summary["mode"];
  summary: Summary;
};

const EXCELLENT = 2500;
const TOLERABLE = 6000;
const seconds = (ms: number | null) =>
  ms === null ? "–" : (ms / 1000).toFixed(1) + " s";

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  const body = await r.json();
  if (!r.ok)
    throw new Error(
      typeof body.detail === "string" ? body.detail : `Request failed (${r.status}).`,
    );
  return body;
}

const waiting = (p: Pools) => (p.emotion?.backlog ?? 0) + (p.sentiment?.backlog ?? 0);

function ReplicaChart({ samples }: { samples: Status["samples"] }) {
  if (samples.length < 2) return null;
  const t0 = new Date(samples[0].at).getTime();
  const span = Math.max(1, new Date(samples.at(-1)!.at).getTime() - t0);
  const maxReplicas = Math.max(
    1,
    ...samples.flatMap((s) => [s.pools.emotion?.max ?? 1, s.pools.sentiment?.max ?? 1]),
  );
  const maxBacklog = Math.max(1, ...samples.map((s) => waiting(s.pools)));
  const left = 40, right = 920, top = 16, bottom = 200;
  const x = (at: string) => left + ((new Date(at).getTime() - t0) / span) * (right - left);
  const yr = (n: number) => bottom - (n / maxReplicas) * (bottom - top);
  const yb = (n: number) => bottom - (n / maxBacklog) * (bottom - top);
  const step = (pick: (s: Status["samples"][number]) => number, y: (n: number) => number) =>
    samples
      .map((s, i) => {
        const px = x(s.at), py = y(pick(s));
        return i === 0 ? `M ${px} ${py}` : `L ${px} ${y(pick(samples[i - 1]))} L ${px} ${py}`;
      })
      .join(" ");
  return (
    <div className="latency-scroll">
      <svg viewBox="0 0 960 215" className="latency-chart" role="img"
        aria-label="Workers and waiting posts over the last five minutes">
        {Array.from({ length: maxReplicas + 1 }, (_, n) => (
          <g key={n}>
            <line x1={left} x2={right} y1={yr(n)} y2={yr(n)} className="latency-grid" />
            <text x={left - 8} y={yr(n) + 4} textAnchor="end">{n}</text>
          </g>
        ))}
        <path d={`M ${left} ${top} V ${bottom} H ${right}`} className="latency-axis" />
        <path d={step((s) => waiting(s.pools), yb)} fill="none" stroke="#bc3336" strokeWidth="1.5" strokeDasharray="4 3" />
        <path d={step((s) => s.pools.emotion?.running ?? 0, yr)} fill="none" stroke="#285c93" strokeWidth="3" />
        <path d={step((s) => s.pools.sentiment?.running ?? 0, yr)} fill="none" stroke="#276d58" strokeWidth="3" />
      </svg>
      <p className="latency-legend">
        <span><i className="latency-dot" style={{ background: "#285c93" }} />Emotion workers</span>
        <span><i className="latency-dot" style={{ background: "#276d58" }} />Sentiment workers</span>
        <span><i className="latency-dot red" />Posts waiting</span>
      </p>
    </div>
  );
}

export function AutoscalePanel() {
  const [status, setStatus] = useState<Status | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    const refresh = () =>
      call<Status>("/api/admin/autoscaler")
        .then((s) => active && setStatus(s))
        .catch((e) => active && setError((e as Error).message));
    void refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, []);
  async function toggle(enabled: boolean) {
    setError("");
    try {
      setStatus(await call<Status>("/api/admin/autoscaler", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled }),
      }));
    } catch (e) {
      setError((e as Error).message);
    }
  }
  if (!status || !status.running) return null;
  const pool = (p?: PoolStat) => (p ? `${p.running} / ${p.max}` : "–");
  return (
    <section className="distribution-panel" aria-label="Autoscaling">
      <div className="autoscale-head">
        <h2>Autoscaling</h2>
        <button
          className={status.enabled ? "primary" : "text-button"}
          aria-pressed={status.enabled}
          onClick={() => void toggle(!status.enabled)}
        >
          {status.enabled ? "ON" : "OFF"}
        </button>
      </div>
      <section className="monitor-metrics" aria-label="Replica metrics">
        {[
          ["Emotion workers", pool(status.pools.emotion)],
          ["Sentiment workers", pool(status.pools.sentiment)],
          ["Posts waiting", waiting(status.pools)],
        ].map(([label, value]) => (
          <div className="distribution-panel" key={label}>
            <span>{label}</span>
            <strong>{value}</strong>
          </div>
        ))}
      </section>
      <ReplicaChart samples={status.samples} />
      {error && <p className="error" role="alert">{error}</p>}
    </section>
  );
}

function RunBars({ run, top, title }: { run: SavedRun; top: number; title: string }) {
  const bars = run.summary.bars;
  const left = 56, right = 470, ceil = 16, bottom = 250;
  const width = (right - left) / Math.max(1, bars.length);
  const y = (ms: number) => bottom - (Math.min(ms, top) / top) * (bottom - ceil);
  const ticks = Array.from({ length: 5 }, (_, i) => (top / 4) * i);
  return (
    <figure className="distribution-panel compare-run">
      <figcaption>
        <strong>{title}</strong>
      </figcaption>
      <svg viewBox="0 0 490 260" className="latency-chart compare-chart" role="img"
        aria-label={`${title}: completion time per group of posts, in submission order`}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={left} x2={right} y1={y(t)} y2={y(t)} className="latency-grid" />
            <text x={left - 6} y={y(t) + 4} textAnchor="end">{Math.round(t / 1000)} s</text>
          </g>
        ))}
        <path d={`M ${left} ${ceil} V ${bottom} H ${right}`} className="latency-axis" />
        {bars.map((b, i) => (
          <rect
            key={b.first}
            x={left + i * width + width * 0.08}
            y={b.ms === null ? bottom : y(b.ms)}
            width={width * 0.84}
            height={b.ms === null ? 0 : Math.max(1.5, bottom - y(b.ms))}
            className={b.ms === null ? "" : b.ms > TOLERABLE ? "latency-red" : b.ms > EXCELLENT ? "latency-yellow" : "latency-green"}
          >
            <title>Posts {b.first}–{b.last} · p95 {seconds(b.ms)}</title>
          </rect>
        ))}
      </svg>
    </figure>
  );
}

export function CompareRuns({ refreshKey }: { refreshKey: string }) {
  const [runs, setRuns] = useState<SavedRun[]>([]);
  useEffect(() => {
    // Summaries are written a moment after a run finishes, so keep checking.
    const load = () =>
      call<SavedRun[]>("/api/admin/load-runs/summaries").then(setRuns).catch(() => {});
    void load();
    const timer = window.setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [refreshKey]);
  // Latest surge run of each kind (runs arrive newest first).
  const pick = (mode: SavedRun["mode"]) =>
    runs.find((r) => r.mode === mode && r.size >= 300) ?? runs.find((r) => r.mode === mode);
  const a = pick("baseline");
  const b = pick("autoscale");
  if (!a || !b)
    return (
      <section className="distribution-panel" aria-label="Compare runs">
        <h2>Without vs with autoscaling</h2>
        <p className="muted">Run one stress test with autoscaling OFF and one with it ON.</p>
      </section>
    );
  const top = Math.max(TOLERABLE * 1.25, ...[a, b].flatMap((r) => r.summary.bars.map((x) => x.ms ?? 0))) * 1.05;
  const share = (r: SavedRun, c: keyof Summary["colors"]) =>
    Math.round((100 * r.summary.colors[c]) / Math.max(1, r.summary.completed)) + "%";
  const rows: [string, (r: SavedRun) => React.ReactNode][] = [
    ["Total time", (r) => r.summary.wall_s.toFixed(1) + " s"],
    ["Slowest 5% wait", (r) => seconds(r.summary.p95_ms)],
    ["Red posts", (r) => share(r, "red")],
  ];
  return (
    <section className="distribution-panel" aria-label="Compare runs">
      <h2>Without vs with autoscaling</h2>
      <p className="latency-legend">
        <span><i className="latency-dot green" />≤ 2.5 s</span>
        <span><i className="latency-dot yellow" />≤ 6 s</span>
        <span><i className="latency-dot red" />&gt; 6 s</span>
      </p>
      <div className="compare-grid">
        <RunBars run={a} top={top} title="OFF" />
        <RunBars run={b} top={top} title="ON" />
      </div>
      <table className="compare-table">
        <thead><tr><th /><th>OFF</th><th>ON</th></tr></thead>
        <tbody>
          {rows.map(([label, value]) => (
            <tr key={label}><th scope="row">{label}</th><td>{value(a)}</td><td>{value(b)}</td></tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
