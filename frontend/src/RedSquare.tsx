import React, { useEffect, useRef, useState } from "react";

type User = { id: string; role: "admin" | "student" };
type Invitation = { id: string; user_id: string; username: string; title: string; description: string; category: string; location: string; starts_at: string; link: string | null };
const kinds = ["Activity", "Social", "Club", "Academic", "Other"] as const;
const paperClasses = ["preview-food", "preview-plans", "preview-next"];
const date = (value: string) => new Date(value).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });

async function request(path: string, init?: RequestInit) {
  const response = await fetch("/api/invitations" + path, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : "Unable to save or load invitations. Please try again.");
  }
  return response.status === 204 ? null : response.json();
}

export function RedSquare({ user, intro, composeRequested, onComposeHandled }: {user: User; intro: React.ReactNode; composeRequested: boolean; onComposeHandled: () => void}) {
  const [featured, setFeatured] = useState<Invitation[]>([]);
  const [items, setItems] = useState<Invitation[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [revision, setRevision] = useState(0);
  const [mode, setMode] = useState<"form" | "detail" | null>(null);
  const [active, setActive] = useState<Invitation | null>(null);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [key, setKey] = useState(() => crypto.randomUUID());
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    let live = true;
    setLoading(true); setLoadError("");
    Promise.all([request("?page_size=3&upcoming=true"), request(`?page=${page}&page_size=12&upcoming=true`)]).then(([top, list]) => {
      if (live) {setFeatured(top.items); setItems(list.items); setTotal(list.total);}
    }).catch(e => {if (live) setLoadError(e.message);}).finally(() => {if (live) setLoading(false);});
    return () => {live = false;};
  }, [page, revision]);
  useEffect(() => {if (mode && !dialog.current?.open) dialog.current?.showModal();}, [mode]);
  function open(next: "form" | "detail", invitation?: Invitation) {
    setError(""); setActive(invitation || null); setMode(next);
    if (next === "form") setKey(crypto.randomUUID());
  }
  useEffect(() => {
    if (composeRequested) {
      setError(""); setActive(null); setKey(crypto.randomUUID()); setMode("form"); onComposeHandled();
    }
  }, [composeRequested, onComposeHandled]);
  async function publish(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true); setError("");
    try {
      const invitation = await request("", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
        title: form.get("title"), description: form.get("description"), category: form.get("category"), location: form.get("location"),
        starts_at: new Date(String(form.get("starts_at"))).toISOString(), link: String(form.get("link") || "").trim() || null, idempotency_key: key,
      })});
      setPage(1); setRevision(r => r + 1); setActive(invitation); setMode("detail"); setNotice("Your invitation is pinned to Digital Red Square.");
    } catch (e) {setError((e as Error).message);} finally {setBusy(false);}
  }
  async function remove(invitation: Invitation) {
    if (!window.confirm("Remove this invitation from Digital Red Square?")) return;
    setBusy(true); setError("");
    try {await request("/" + invitation.id, {method: "DELETE"}); setPage(1); setRevision(r => r + 1); dialog.current?.close(); setActive(null); setNotice("Invitation removed.");}
    catch (e) {setError((e as Error).message);} finally {setBusy(false);}
  }
  return <><section className="wall-hero">{intro}<div className="red-square">
    <div className="red-square-heading"><span className="wall-kicker">DIGITAL RED SQUARE</span><p>Pin an invitation. Bring Hoyas together.</p></div>
    <div className="poster-preview digital-posters" aria-label="Latest three student invitations">
      {featured.map((invitation, index) => <button key={invitation.id} className={`preview-flyer digital-flyer ${paperClasses[index]}`} onClick={() => open("detail", invitation)}>
        <span>{invitation.category} / RED SQUARE</span><strong>{invitation.title}</strong><small>{date(invitation.starts_at)}</small><small>{invitation.location}</small><span className="digital-flyer-by">Pinned by {invitation.username} ↗</span>
      </button>)}
      {!loading && !loadError && featured.length === 0 && <div className="red-square-empty"><span>YOUR INVITATION GOES HERE</span><strong>Meet up.<br />Make plans.</strong><p>No invitations yet. Pin the first one.</p></div>}
      {loading && featured.length === 0 && <p className="red-square-status" role="status">Loading invitations…</p>}
      <span className="sticky sticky-saxa">Hoya Saxa!</span><span className="sticky sticky-friend">See you at Red Square.</span>
    </div>
    {loadError && <p className="wall-filter-error" role="alert">{loadError} <button onClick={() => setRevision(r => r + 1)}>Retry</button></p>}
    </div></section>
    <section className="upcoming-section" id="upcoming-events" aria-labelledby="upcoming-title">
      <div className="upcoming-heading"><h2 id="upcoming-title">Upcoming events</h2><p>Discover student activities and socials, or post your own invitation. Only events that have not started appear here.</p></div>
      {loading && <p role="status">Loading events…</p>}
      {loadError && <p role="alert">{loadError} <button onClick={() => setRevision(r => r + 1)}>Retry</button></p>}
      <div className="upcoming-grid">{items.map(invitation => <button className="invitation-list-item" key={invitation.id} onClick={() => open("detail", invitation)}><span>{invitation.category}</span><strong>{invitation.title}</strong><small>{date(invitation.starts_at)} · {invitation.location}</small><small>By {invitation.username}</small><span>View invitation ↗</span></button>)}</div>
      {!loading && !loadError && total === 0 && <p>No upcoming invitations yet. Use Post an invitation above to start one.</p>}
      {total > 12 && <div className="pagination"><button disabled={loading || page === 1} onClick={() => setPage(p => p - 1)}>← Previous</button><span>{page} / {Math.ceil(total / 12)}</span><button disabled={loading || page * 12 >= total} onClick={() => setPage(p => p + 1)}>Next →</button></div>}
    </section>
    <dialog ref={dialog} className="wall-dialog invitation-dialog" aria-labelledby="invitation-dialog-title" onCancel={e => {if (busy) e.preventDefault();}} onClose={() => {setMode(null); setNotice("");}} onClick={e => {if (e.target === e.currentTarget && !busy) dialog.current?.close();}}>
      <button className="wall-dialog-close" aria-label="Close invitations" disabled={busy} onClick={() => dialog.current?.close()}>×</button>
      <span className="wall-kicker">DIGITAL RED SQUARE</span>
      <h2 id="invitation-dialog-title">{mode === "form" ? "Pin your invitation." : mode === "detail" && active ? active.title : "Invitations on the wall."}</h2>
      {notice && <p role="status">{notice}</p>}{error && <p className="error" role="alert">{error}</p>}
      {mode === "form" && <form className="invitation-form" onSubmit={publish}>
        <p>Invite fellow Hoyas to an activity, social, club meetup, or something new. Your account name appears on your invitation.</p>
        <label>Title<input name="title" required maxLength={100} placeholder="Board games on Friday" /></label>
        <label>Type<select name="category">{kinds.map(kind => <option key={kind}>{kind}</option>)}</select></label>
        <label>Date & time<input name="starts_at" type="datetime-local" required /><small>Use your local time.</small></label>
        <label>Location<input name="location" required maxLength={200} placeholder="Red Square, Georgetown" /></label>
        <label>Invitation details<textarea name="description" required maxLength={2000} rows={5} placeholder="What’s happening? Who’s welcome? Anything to bring?" /></label>
        <label>RSVP or event link (optional)<input name="link" type="url" maxLength={2000} placeholder="https://…" pattern="https?://.*" /></label>
        <button className="wall-button" disabled={busy}>{busy ? "Pinning…" : "Pin invitation +"}</button>
      </form>}
      {mode === "detail" && active && <div className="invitation-detail"><span className="tag">{active.category}</span><p className="invitation-description">{active.description}</p><dl className="flyer-facts"><div><dt>When</dt><dd>{date(active.starts_at)}</dd></div><div><dt>Where</dt><dd>{active.location}</dd></div><div><dt>Posted by</dt><dd>{active.username}</dd></div></dl>{new Date(active.starts_at).getTime() < Date.now() && <p className="muted">This event’s start time has passed.</p>}{active.link && <a className="wall-button" href={active.link} target="_blank" rel="noopener noreferrer">RSVP / event details ↗</a>}<div className="red-square-actions"><button className="text-button" onClick={() => {dialog.current?.close(); document.getElementById("upcoming-events")?.scrollIntoView({behavior: "smooth"});}}>All upcoming events</button>{(active.user_id === user.id || user.role === "admin") && <button className="text-button" disabled={busy} onClick={() => remove(active)}>Remove invitation</button>}</div></div>}

    </dialog>
  </>;
}
