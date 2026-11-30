import React, { useEffect, useState } from "react";
import "./hoya-wall.css";
export type WallCategory = "All" | "Campus" | "Free Food" | "Activities" | "Academics";
type Board = { id: string; title: string; description: string; category: string; comment_count: number };
type Post = { id: string; event_id: string; event_title: string; username: string; text: string; created_at: string; is_anonymous: boolean };
function boardCategory(board: Board): WallCategory {
  if (board.id === "campus-community") return "Campus";
  if (board.id === "campus-makers" || /food/i.test(board.category)) return "Free Food";
  if (board.id === "night-run" || /academic|dsan/i.test(board.category)) return "Academics";
  if (/campus.*community/i.test(board.category)) return "Campus";
  return "Activities";
}
const categories = [
  { category: "Campus", title: "Campus", headline: <>OUR CAMPUS.<br />OUR COMMUNITY.</>, copy: "Share everyday campus life, student resources, and ideas for a better Georgetown community.", aside: "A little help from a fellow Hoya.", icon: "⌂" },
  { category: "Free Food", title: "Free Food Radar", headline: <>GOOD FOOD.<br />ZERO DOLLARS.</>, copy: "Free bites on campus and around Georgetown. Find out where, when, and what you need to claim them.", aside: "Will walk for free food.", icon: "✳" },
  { category: "Activities", title: "Activities", headline: <>GOT<br />PLANS?</>, copy: "Find campus events, club meetups, and something to do beyond your usual routine.", aside: "Your group chat needs a plan.", icon: "✦" },
  { category: "Academics", title: "Academics & Beyond", headline: <>WHAT’S<br />NEXT?</>, copy: "Explore courses, short-term study abroad programs, academic events, and advice from fellow Hoyas.", aside: "Before you register, ask a Hoya.", icon: "↗" },
] as const;
export function PosterPreview() {
  return <div className="poster-preview" aria-label="A little preview of the wall">
    <div className="preview-flyer preview-food"><span>FREE FOOD RADAR</span><strong>GOOD FOOD.<br />ZERO<br />DOLLARS.</strong><div className="pizza-doodle" aria-hidden="true">△<i>• •<br /> •</i></div><small>Big appetite. Student budget.</small><div className="mini-tears">TAKE A BITE · TAKE A BITE</div></div>
    <div className="preview-flyer preview-plans"><span>ACTIVITIES / ON THE HILLTOP</span><strong>GOT<br />PLANS?</strong><div className="star-doodle" aria-hidden="true">✳</div><small>Something beyond your usual routine.</small></div>
    <div className="preview-flyer preview-next"><span>ACADEMICS & BEYOND</span><strong>WHAT’S<br />NEXT?</strong><small>A little curiosity goes a long way. ↗</small></div>
    <span className="sticky sticky-saxa">Hoya Saxa!</span><span className="sticky sticky-walk">Worth the walk?</span><span className="sticky sticky-friend">Bring a friend.</span>
  </div>;
}


export function HoyaWall({ boards, category, setCategory, onDiscuss }: {
  boards: Board[]; category: WallCategory; setCategory: (value: WallCategory) => void; onDiscuss: (id: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [mode, setMode] = useState("latest");
  const [from, setFrom] = useState("");
  const [through, setThrough] = useState("");
  const [page, setPage] = useState(1);
  const [posts, setPosts] = useState<Post[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => { setPage(1); }, [category]);
  const invalid = mode === "range" && Boolean(from && through && from > through);
  const boardIds = boards.filter(b => category === "All" || boardCategory(b) === category).map(b => b.id).sort().join(",");
  function reset() { setQuery(""); setMode("latest"); setFrom(""); setThrough(""); setPage(1); }
  useEffect(() => {
    const controller = new AbortController();
    if (invalid || !boardIds) { setPosts([]); setTotal(0); setLoading(false); return; }
    const params = new URLSearchParams({ page: String(page), page_size: "12", event_ids: boardIds });
    if (query.trim()) params.set("search", query.trim());
    if (mode === "range") {
      if (from) params.set("after", new Date(from + "T00:00:00").toISOString());
      if (through) params.set("before", new Date(through + "T23:59:59.999").toISOString());
    }
    setLoading(true); setError(""); setPosts([]);
    fetch("/api/comments?" + params, { signal: controller.signal }).then(async response => {
      if (!response.ok) throw new Error("Unable to load comments. Please try again.");
      return response.json() as Promise<{items: Post[]; total: number}>;
    }).then(result => { setPosts(result.items); setTotal(result.total); }).catch(e => {
      if (!controller.signal.aborted) setError(e.message);
    }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [boardIds, page, query, mode, from, through, invalid]);
  return <div className="hoya-home">
    <section className="wall-hero">
      <div className="wall-hero-copy"><span className="wall-kicker">GEORGETOWN’S STUDENT POSTER WALL</span>
        <h1>Big things happening.<br /><em>Right around<br className="hero-soft-break" /> the Hilltop.</em></h1>
        <p>Find free food, campus plans, and your next academic adventure—all on one wall.</p>
        <div className="wall-hero-actions"><button className="wall-button" onClick={() => document.getElementById("forum-boards")?.scrollIntoView({ behavior: "smooth" })}>Explore the wall ↗</button></div>
        <span className="hero-footnote">Pinned by Hoyas. For Hoyas. <span aria-hidden="true">〰</span></span>
      </div><PosterPreview />
    </section>

    <section className="wall-board" id="forum-boards" aria-label="Campus discussions">
      <div className="wall-tools">
        <div className="wall-filters" aria-label="Filter discussions">{(["All", "Campus", "Free Food", "Activities", "Academics"] as const).map(c => <button key={c} aria-pressed={category === c} onClick={() => {setCategory(c); setPage(1);}}>{c}</button>)}</div>
        <label className="wall-search"><span aria-hidden="true">⌕</span><input type="search" aria-label="Search comments" placeholder="Search comments…" value={query} onChange={e => {setQuery(e.target.value); setPage(1);}} /></label>
      </div>
      <div className="wall-date-filters" aria-label="Filter by post publication time">
        <label>Posts<select value={mode} onChange={e => {setMode(e.target.value); setPage(1);}}><option value="latest">Latest</option><option value="range">Custom date range</option></select></label>
        {mode === "range" && <><label>From<input type="date" value={from} aria-invalid={invalid} onChange={e => {setFrom(e.target.value); setPage(1);}} /></label><label>Through<input type="date" value={through} aria-invalid={invalid} onChange={e => {setThrough(e.target.value); setPage(1);}} /></label></>}
        <button className="wall-button wall-reset" onClick={reset}>Reset filters</button>
      </div>
      {invalid && <p className="wall-filter-error" role="alert">The end date must be on or after the start date.</p>}
      <div className="wall-columns discussion-categories">{categories.filter(c => category === "All" || category === c.category).map(c => <header key={c.category} className={`category-poster column-${c.category.toLowerCase().replace(" ", "-")}`}>
        <div className="poster-topline"><h3>{c.title}</h3><span aria-hidden="true">{c.icon}</span></div><h4>{c.headline}</h4><p>{c.copy}</p><span className="poster-aside">{c.aside}</span>
        {boards.filter(b => boardCategory(b) === c.category).map(b => <button key={b.id} className="wall-button category-discuss" onClick={() => onDiscuss(b.id)}>{b.title} · Comment ↗</button>)}
      </header>)}</div>
      <p className="wall-filter-note" role="status">{loading ? "Loading comments…" : `${total} comments found · newest first`}</p>
      {error && <p className="wall-filter-error" role="alert">{error}</p>}
      <div className="wall-columns">{posts.map(post => <article className="wall-flyer" key={post.id}><div className="flyer-body">
        <div className="flyer-labels"><span>{post.event_title}</span><span>{post.username}</span></div>
        <p className="wall-comment-text">{post.text}</p><time dateTime={post.created_at}>{new Date(post.created_at).toLocaleString("en-US")}</time>
      </div><div className="tear-actions"><button onClick={() => onDiscuss(post.event_id)}>View discussion ↗</button></div></article>)}</div>
      {!loading && !error && !invalid && posts.length === 0 && <div className="wall-empty"><p>No comments match these filters. Choose a topic above to leave the first comment.</p></div>}
      {total > 12 && <div className="pagination"><button disabled={loading || page <= 1} onClick={() => setPage(p => p - 1)}>← Previous</button><span>{page} / {Math.ceil(total / 12)}</span><button disabled={loading || page * 12 >= total} onClick={() => setPage(p => p + 1)}>Next →</button></div>}
    </section>
  </div>;
}
