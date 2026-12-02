import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type Note, type NoteBrief, type NoteInsights, type PlanItem } from "../api";
import { ago } from "../components/bits";
import { clashText, dayName, hm, isoDay } from "../plan";

// Notes, full screen like a chat app: a narrow list of notes on the left (title and a short
// summary), the open note filling the rest, and "Ezra's take" under it: the summary, the
// dates it found and whether they're in the planner, conflicts with the plan, and related
// notes. Notes and the planner are one system: a dated line becomes a plan with one click,
// and the plan item links back here. Everything typed is kept exactly as written and shown
// as text, never as HTML. Edits save on their own after a short pause.

type Say = (t: { lines: { text: string; warn?: boolean }[]; undo?: () => void }) => void;
type Draft = { id: string | null; title: string; text: string };

const SAVE_AFTER_MS = 700;
const SHOW_KEY = "ezra.notes.insights";

const when = (i: Pick<PlanItem, "date" | "start">, today: string) =>
  [i.date ? dayName(i.date, today) : "", hm(i.start)].filter(Boolean).join(" ");

export function NotesView({ tick, say, openId }: { tick: number; say: Say; openId?: string }) {
  const today = isoDay(new Date());
  const [notes, setNotes] = useState<Note[] | null>(null);
  const [briefs, setBriefs] = useState<Map<string, NoteBrief>>(new Map());
  const [error, setError] = useState("");
  const [q, setQ] = useState("");
  const [cur, setCur] = useState<string | null>(openId ?? null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(!!openId); // small screens: list or note
  const [local, setLocal] = useState(0);
  const saveTimer = useRef<number | undefined>(undefined);
  const creating = useRef(false); // a new note is being created: don't create it twice
  const titleRef = useRef<HTMLInputElement>(null);
  const reload = () => setLocal((n) => n + 1);

  useEffect(() => { if (openId) { setCur(openId); setOpen(true); } }, [openId]);

  useEffect(() => {
    Promise.all([api.notes(), api.noteBriefs()])
      .then(([n, b]) => { setNotes(n); setBriefs(new Map(b.map((x) => [x.id, x]))); setError(""); })
      .catch((e) => setError(String(e).replace(/^Error: /, "")));
  }, [tick, local]);

  const list = notes ?? [];
  const note = list.find((n) => n.id === cur) ?? null;

  // Pick the first note when nothing is open, and keep the editor in step with the server
  // unless the user has unsaved typing.
  useEffect(() => {
    if (notes === null) return;
    if (draft?.id === null) return; // a new, unsaved note
    if (!cur || !notes.some((n) => n.id === cur)) {
      const first = notes[0];
      setCur(first?.id ?? null);
      if (!first) setDraft(null);
      return;
    }
    if (!dirty && note && (draft?.id !== note.id || draft.title !== note.title || draft.text !== note.text)) {
      setDraft({ id: note.id, title: note.title, text: note.text });
    }
  }, [notes, cur]); // eslint-disable-line react-hooks/exhaustive-deps

  const save = useCallback(async (d: Draft) => {
    if (!d.text.trim()) return; // a note needs some text; the server refuses a blank one
    setSaving(true);
    try {
      if (d.id === null) {
        if (creating.current) return;
        creating.current = true;
        const made = await api.noteAdd(d.text, d.title).finally(() => { creating.current = false; });
        setDraft((now) => (now && now.id === null ? { ...now, id: made.id } : now));
        setCur(made.id);
        history.replaceState(null, "", `#/notes/${made.id}`);
      } else {
        await api.noteUpdate(d.id, { title: d.title, text: d.text });
      }
      setDirty(false); setError(""); reload();
    } catch (e) { setError(String(e).replace(/^Error: /, "")); }
    finally { setSaving(false); }
  }, []);

  function edit(changes: Partial<Draft>) {
    if (!draft) return;
    const next = { ...draft, ...changes };
    setDraft(next); setDirty(true);
    window.clearTimeout(saveTimer.current);
    saveTimer.current = window.setTimeout(() => save(next), SAVE_AFTER_MS);
  }
  useEffect(() => () => window.clearTimeout(saveTimer.current), []);

  function flush() {
    if (dirty && draft) { window.clearTimeout(saveTimer.current); save(draft); }
  }

  function pick(id: string) {
    flush();
    setDirty(false); setCur(id); setOpen(true);
    const n = list.find((x) => x.id === id);
    if (n) setDraft({ id: n.id, title: n.title, text: n.text });
    history.replaceState(null, "", `#/notes/${id}`);
  }

  function newNote() {
    flush();
    setQ(""); setCur(null); setOpen(true); setDirty(false);
    setDraft({ id: null, title: "", text: "" });
    window.setTimeout(() => titleRef.current?.focus(), 0);
  }

  async function remove() {
    if (!draft) return;
    window.clearTimeout(saveTimer.current);
    if (draft.id === null) { setDraft(null); setOpen(false); reload(); return; }
    const gone = list.find((n) => n.id === draft.id);
    try {
      await api.noteRemove(draft.id);
      setDraft(null); setCur(null); setDirty(false); setOpen(false); reload();
      say({ lines: [{ text: "Note deleted. Its plans stay in the planner." }],
            undo: gone ? async () => { const back = await api.noteAdd(gone.text, gone.title); setCur(back.id); reload(); } : undefined });
    } catch (e) { setError(String(e)); }
  }

  const shown = useMemo(() => {
    const term = q.trim().toLowerCase();
    return term ? list.filter((n) => `${n.title} ${n.text}`.toLowerCase().includes(term)) : list;
  }, [list, q]);

  return (
    <div className={`notebook ${open ? "open" : ""}`}>
      <aside className="nb-list" aria-label="Notes">
        <div className="nb-top">
          <h1 className="nb-h">Notes</h1>
          <a className="pill" href="#/plan">‹ Planner</a>
        </div>
        <div className="nb-search">
          <label htmlFor="note-search" className="sr-only">Search notes</label>
          <input id="note-search" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search notes" autoComplete="off" />
          <button className="nb-new" onClick={newNote} aria-label="New note" title="New note">
            <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden><path d="M12 5v14M5 12h14" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" /></svg>
          </button>
        </div>
        {notes === null && !error && <div className="skeleton-list nb-skel" aria-busy="true"><i /><i /><i /></div>}
        <ul className="nb-items">
          {draft?.id === null && (
            <li><button className="ni on" aria-current="true"><span className="ni-row"><b>{draft.title || "New note"}</b><span className="caption">Now</span></span>
              <span className="ni-sum">{draft.text ? "Saves when you pause" : "Start typing"}</span></button></li>
          )}
          {shown.map((n) => {
            const b = briefs.get(n.id);
            const on = n.id === cur && draft?.id !== null;
            return (
              <li key={n.id}>
                <button className={`ni ${on ? "on" : ""}`} aria-current={on || undefined} onClick={() => pick(n.id)} data-testid="note">
                  <span className="ni-row"><b>{n.title || firstLine(n.text)}</b><span className="caption">{ago(n.updated_at)}</span></span>
                  <span className="ni-sum" data-testid="note-summary">{b?.summary || b?.preview || ""}</span>
                  {b && (b.in_plan > 0 || b.to_add > 0 || b.conflicts > 0 || n.source !== "you") && (
                    <span className="ni-tags">
                      {b.in_plan > 0 && <span className="tg tg-plan">{b.in_plan} in plan</span>}
                      {b.to_add > 0 && <span className="tg">{b.to_add} to add</span>}
                      {b.conflicts > 0 && <span className="tg tg-warn">⚠ {b.conflicts}</span>}
                      {n.source !== "you" && <span className="tg">{n.source === "clicker" ? "Clicker" : "Ezra"}</span>}
                    </span>
                  )}
                </button>
              </li>
            );
          })}
          {notes !== null && !shown.length && draft?.id !== null && (
            <li className="empty nb-empty">{q ? "No notes match." : "No notes yet. Press + to write one."}</li>
          )}
        </ul>
      </aside>

      <section className="nb-editor" aria-label="Note">
        {error && <p className="error nb-error" role="alert">{error}</p>}
        {!draft ? (
          <p className="empty nb-pick">{notes?.length ? "Pick a note, or start a new one." : "Write your first note with +."}</p>
        ) : (
          <>
            <div className="nb-doc">
              <div className="nb-page">
                <div className="nb-meta">
                  <button className="pill nb-back" onClick={() => { flush(); setOpen(false); }}>‹ Notes</button>
                  <span className="caption">
                    {saving ? "Saving…" : dirty ? "Edited" : note ? `Saved ${ago(note.updated_at)}` : "New note"}
                    {note && note.source !== "you" ? ` · from ${note.source === "clicker" ? "Clicker" : "Ezra"}` : ""}
                  </span>
                  <button className="icon-btn" onClick={remove} aria-label="Delete note" title="Delete note">
                    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
                  </button>
                </div>
                <label htmlFor="note-title" className="sr-only">Title</label>
                <input id="note-title" ref={titleRef} className="nb-title" value={draft.title} placeholder="Title"
                       onChange={(e) => edit({ title: e.target.value })} onBlur={flush} autoComplete="off" />
                <label htmlFor="note-body" className="sr-only">Note</label>
                <textarea id="note-body" className="nb-body" value={draft.text} placeholder="Write anything. Lines with a day, like “physio Thursday 5pm”, can go straight into your plan."
                          onChange={(e) => edit({ text: e.target.value })} onBlur={flush}
                          onKeyDown={(e) => { if (e.key === "s" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); flush(); } }} />
              </div>
            </div>
            {draft.id && <Insights noteId={draft.id} tick={tick} version={note?.updated_at ?? ""} today={today}
                                   say={say} openNote={pick} changed={reload} />}
          </>
        )}
      </section>
    </div>
  );
}

const firstLine = (t: string) => t.split("\n").find((l) => l.trim())?.trim().slice(0, 60) || "Untitled";

function Insights({ noteId, tick, version, today, say, openNote, changed }: {
  noteId: string; tick: number; version: string; today: string; say: Say;
  openNote: (id: string) => void; changed: () => void;
}) {
  const [show, setShow] = useState(() => localStorage.getItem(SHOW_KEY) !== "hide");
  const [r, setR] = useState<NoteInsights | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [local, setLocal] = useState(0);

  useEffect(() => {
    api.noteInsights(noteId).then((x) => { setR(x); setError(""); }).catch((e) => setError(String(e).replace(/^Error: /, "")));
  }, [noteId, tick, version, local]);

  function toggle() {
    setShow((s) => { localStorage.setItem(SHOW_KEY, s ? "hide" : "show"); return !s; });
  }

  async function act(label: string, fn: () => Promise<void>) {
    setBusy(label); setError("");
    try { await fn(); setLocal((n) => n + 1); changed(); }
    catch (e) { setError(String(e).replace(/^Error: /, "")); }
    finally { setBusy(""); }
  }

  const add = (key: string) => act(key, async () => {
    const saved = await api.noteToPlan(noteId, key);
    say({ lines: [{ text: `Added to planner: ${saved.item.title}, ${when(saved.item, today)}` },
                  ...saved.clashes.map((c) => ({ text: clashText(c, saved.item.id), warn: true }))],
          undo: async () => { await api.planRemove(saved.item.id); setLocal((n) => n + 1); changed(); } });
  });
  const move = (key: string, before: PlanItem) => act(key, async () => {
    const saved = await api.noteMovesPlan(noteId, key);
    say({ lines: [{ text: `${saved.item.title} moved to ${when(saved.item, today)}.` },
                  ...saved.clashes.map((c) => ({ text: clashText(c, saved.item.id), warn: true }))],
          undo: async () => {
            await api.planUpdate(before.id, { date: before.date, start: before.start, end: before.end, note_id: before.note_id ?? null });
            setLocal((n) => n + 1); changed();
          } });
  });
  const dismiss = (key: string) => act(key, async () => { await api.noteDismiss(noteId, key); });
  const summarize = () => act("summary", async () => {
    const out = await api.noteSummarize(noteId);
    say({ lines: [{ text: `Summary written ($${out.cost_usd.toFixed(3)}).` }] });
  });

  return (
    <section className="nb-ins" aria-labelledby="ins-h">
      <div className="nb-ins-h">
        <h2 id="ins-h">Ezra’s take</h2>
        <button className="pill" onClick={toggle} aria-expanded={show}>{show ? "Hide" : "Show"}</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {show && r && (
        <div className="nb-ins-grid">
          <div className="ins-box">
            <p className="ins-label">Summary</p>
            {r.summary ? <p className="ins-text" data-testid="ins-summary">{r.summary}</p>
              : <p className="ins-text muted">{r.summary_stale ? "The note changed since its last summary." : "No summary yet."}</p>}
            <button className="mini mini-indigo" onClick={summarize} disabled={!!busy}
                    title="One short model call, about $0.002">
              {busy === "summary" ? "Summarising…" : r.summary ? "Summarise again" : "Summarise"}
            </button>
          </div>
          <div className="ins-box">
            <p className="ins-label">In your plan</p>
            {!r.found.length && !r.moves.length ? <p className="ins-text muted">No days or times found.</p> : (
              <ul className="ins-list">
                {r.found.map((f) => (
                  <li key={f.key} data-testid="ins-found">
                    <span><b>{f.item.title}</b> <span className="muted">{when(f.item, today)}</span></span>
                    {f.linked ? <span className="ok">✓ In planner</span> : (
                      <span className="ins-acts">
                        <button className="mini mini-yellow" onClick={() => add(f.key)} disabled={!!busy}>{busy === f.key ? "Adding…" : "Add to planner"}</button>
                        <button className="mini" onClick={() => dismiss(f.key)} disabled={!!busy} title="Don't suggest this again">Not a plan</button>
                      </span>
                    )}
                  </li>
                ))}
                {r.moves.map((m) => <li key={m.key}><span><b>{m.item.title}</b> <span className="muted">planner says {when(m.item, today)}</span></span></li>)}
              </ul>
            )}
          </div>
          <div className="ins-box">
            <p className="ins-label">Conflicts</p>
            {!r.moves.length && !r.clashes.length ? <p className="ok">No conflicts</p> : (
              <ul className="ins-list">
                {r.moves.map((m) => (
                  <li key={m.key}>
                    <span className="warn-text">⚠ Note says {m.wanted.title} is {when(m.wanted, today)}. Planner has {when(m.item, today)}.</span>
                    <span className="ins-acts">
                      <button className="mini mini-ink" onClick={() => move(m.key, m.item)} disabled={!!busy}>{busy === m.key ? "Updating…" : "Update planner"}</button>
                      <button className="mini" onClick={() => dismiss(m.key)} disabled={!!busy}>Keep plan</button>
                    </span>
                  </li>
                ))}
                {r.clashes.map((c, k) => (
                  <li key={`${c.key}-${k}`} className="warn-text">⚠ {clashText(c)}, {dayName(c.date, today)}</li>
                ))}
              </ul>
            )}
          </div>
          <div className="ins-box">
            <p className="ins-label">Related notes</p>
            {!r.related.length ? <p className="ins-text muted">Nothing related yet.</p> : (
              <div className="rel">
                {r.related.map((x) => (
                  <button key={x.id} onClick={() => openNote(x.id)} title={`Shares: ${x.shared.join(", ")}`}>
                    {x.title || x.preview.slice(0, 24) || "Untitled"} · {x.shared[0]}
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
