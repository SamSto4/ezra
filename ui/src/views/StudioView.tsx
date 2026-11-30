import { useEffect, useRef, useState, type CSSProperties } from "react";
import { api, type Note, type PlanClash, type PlanItem } from "../api";
import { ago, useFresh } from "../components/bits";
import { addDays, clashText, dayName, greeting, hours, isoDay, localDate, when } from "../plan";

// Notes & Planner: where Ezra Studio opens. A yellow header, a white sheet with the
// "Tell Ezra" box, then the plan (list + week) or the notes. Everything shown is exactly
// what was entered; all text is rendered as text, never as HTML.

type Toast = { id: number; lines: { text: string; warn?: boolean }[]; undo?: () => void };

export function StudioView({ tab, tick }: { tab: "plan" | "notes"; tick: number }) {
  const today = isoDay(new Date());
  const [toast, setToast] = useState<Toast | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const say = (t: Omit<Toast, "id">) => {
    window.clearTimeout(timer.current);
    setToast({ ...t, id: Date.now() });
    timer.current = window.setTimeout(() => setToast(null), t.undo ? 8000 : 6000);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);

  return (
    <>
      <section className="hero-band">
        <div className="hero-inner">
          <div>
            <p className="caption">{localDate(today).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}</p>
            <h1 className="h1">{greeting()}</h1>
          </div>
          <span className="profile" aria-hidden>
            <svg viewBox="0 0 24 24" width="22" height="22"><path d="M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM4 21a8 8 0 0 1 16 0" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>
          </span>
        </div>
      </section>

      <div className="sheet">
        <div className="sheet-inner">
          <nav className="subtabs" aria-label="Notes & Planner">
            <a href="#/plan" className={tab === "plan" ? "on" : ""} aria-current={tab === "plan" ? "page" : undefined}>Planner</a>
            <a href="#/notes" className={tab === "notes" ? "on" : ""} aria-current={tab === "notes" ? "page" : undefined}>Notes</a>
          </nav>
          {tab === "plan" ? <Planner today={today} tick={tick} say={say} /> : <Notes tick={tick} say={say} />}
        </div>
      </div>

      <div className="toast-slot" aria-live="polite" aria-atomic="true">
        {toast && (
          <div className="bubble-ezra toast" key={toast.id} role="status">
            {toast.lines.map((l, k) => <p key={k} className={l.warn ? "warn-text" : ""}>{l.warn ? "⚠ " : ""}{l.text}</p>)}
            <div className="toast-actions">
              {toast.undo && <button className="chip chip-ink" onClick={() => { toast.undo?.(); setToast(null); }}>Undo</button>}
              <button className="chip" onClick={() => setToast(null)} aria-label="Dismiss">Close</button>
            </div>
          </div>
        )}
      </div>
    </>
  );
}

// ---------------------------------------------------------------- Planner

function Planner({ today, tick, say }: { today: string; tick: number; say: (t: Omit<Toast, "id">) => void }) {
  const [items, setItems] = useState<PlanItem[] | null>(null);
  const [clashes, setClashes] = useState<PlanClash[]>([]);
  const [error, setError] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [mobileView, setMobileView] = useState<"list" | "week">("list");
  const [local, setLocal] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const fresh = useFresh();

  useEffect(() => {
    Promise.all([api.plan(today, 30), api.planClashes()])
      .then(([p, c]) => { setItems(p.items); setClashes(c); setError(""); })
      .catch((e) => setError(String(e).replace(/^Error: /, "")));
  }, [today, tick, local]);
  const reload = () => setLocal((n) => n + 1);

  async function add() {
    const phrase = text.trim();
    if (!phrase || busy) return;
    setBusy(true); setError("");
    try {
      const saved = await api.planAdd({ text: phrase });
      setText("");
      say({ lines: [{ text: `Added: ${saved.item.title}, ${when(saved.item, today)}` },
                    ...saved.clashes.map((c) => ({ text: clashText(c, saved.item.id), warn: true }))] });
      reload();
    } catch (e) { setError(String(e).replace(/^Error: /, "")); }
    finally { setBusy(false); input.current?.focus(); }
  }

  async function toggle(i: PlanItem) {
    try { await api.planUpdate(i.id, { done: !i.done }); reload(); } catch (e) { setError(String(e)); }
  }

  async function remove(i: PlanItem) {
    try {
      await api.planRemove(i.id);
      reload();
      say({ lines: [{ text: `Deleted: ${i.title}` }], undo: async () => {
        const { kind, title, date, start, end, note, source, done } = i;
        const back = await api.planAdd({ kind, title, date, start, end, note, source });
        if (done) await api.planUpdate(back.item.id, { done: true });
        reload();
      } });
    } catch (e) { setError(String(e)); }
  }

  const list = items ?? [];
  const clashIds = new Map<string, PlanClash[]>();
  for (const c of clashes) for (const x of [c.first, c.second]) clashIds.set(x.id, [...(clashIds.get(x.id) ?? []), c]);
  const newIds = fresh(list.map((i) => i.id));

  return (
    <>
      <form className="message-input" onSubmit={(e) => { e.preventDefault(); add(); }}>
        <label htmlFor="tell-ezra" className="sr-only">Tell Ezra</label>
        <input id="tell-ezra" ref={input} value={text} onChange={(e) => setText(e.target.value)} disabled={busy}
               autoComplete="off" enterKeyHint="send" placeholder="Tell Ezra… “dentist Tuesday at 4pm”" />
        <button className="send" disabled={busy || !text.trim()} aria-label={busy ? "Adding" : "Add to plan"}>
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden><path d="M5 12h14M13 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </button>
      </form>
      {error && <p className="error" role="alert">{error}</p>}

      {!!clashes.length && (
        <div className="clash-banner" role="alert">
          <strong>{clashes.length === 1 ? "A clash" : `${clashes.length} clashes`}</strong>
          <ul>{clashes.map((c, k) => <li key={k}><span className="caption">{dayName(c.date, today)}</span> {clashText(c)}</li>)}</ul>
        </div>
      )}

      <QuickStarts focusAdd={() => input.current?.focus()} />

      <div className="view-toggle" role="group" aria-label="Show">
        {(["list", "week"] as const).map((v) => (
          <button key={v} className={mobileView === v ? "on" : ""} aria-pressed={mobileView === v} onClick={() => setMobileView(v)}>
            {v === "list" ? "List" : "Week"}
          </button>
        ))}
      </div>

      <div className={`plan-body show-${mobileView}`}>
        <section className="plan-list" aria-labelledby="upcoming-h">
          <h2 id="upcoming-h" className="section-label">Today & upcoming</h2>
          {items === null && !error && <div className="skeleton-list" aria-busy="true"><i /><i /><i /></div>}
          {items !== null && !list.length && <p className="empty">Nothing planned yet. Tell Ezra something above.</p>}
          <PlanGroups items={list} today={today} clashIds={clashIds} newIds={newIds} toggle={toggle} remove={remove} />
        </section>
        <section className="week" aria-labelledby="week-h">
          <h2 id="week-h" className="section-label">This week</h2>
          <Week items={list} today={today} clashIds={clashIds} />
        </section>
      </div>
    </>
  );
}

function PlanGroups({ items, today, clashIds, newIds, toggle, remove }: {
  items: PlanItem[]; today: string; clashIds: Map<string, PlanClash[]>; newIds: Set<string>;
  toggle: (i: PlanItem) => void; remove: (i: PlanItem) => void;
}) {
  const groups: { key: string; label: string; items: PlanItem[] }[] = [];
  for (const i of items) {
    const key = i.date ?? "none";
    let g = groups[groups.length - 1];
    if (!g || g.key !== key) { g = { key, label: i.date ? dayName(i.date, today) : "No date", items: [] }; groups.push(g); }
    g.items.push(i);
  }
  return (
    <>
      {groups.map((g) => (
        <div key={g.key} className="plan-group">
          <h3 className="group-label">{g.label}</h3>
          <ul className="rows">
            {g.items.map((i, n) => {
              const mine = clashIds.get(i.id) ?? [];
              return (
                <li key={i.id} data-testid="plan-item"
                    className={`row ${i.done ? "done" : ""} ${mine.length ? "clash" : ""} ${newIds.has(i.id) ? "fresh" : ""}`}
                    style={{ "--i": n } as CSSProperties}>
                  <button className="check" role="checkbox" aria-checked={i.done}
                          aria-label={`Done: ${i.title}`} onClick={() => toggle(i)}>
                    <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
                  </button>
                  <div className="row-main">
                    <span className="row-title" data-testid="plan-title">{i.title}</span>
                    <span className="row-meta">
                      {hours(i) && <span className="time" data-testid="plan-time">{hours(i)}</span>}
                      {i.kind !== "event" && <span className="kind">{i.kind}</span>}
                      {i.source !== "you" && <span>from {i.source === "clicker" ? "Clicker" : "Ezra"}</span>}
                      {mine.length > 0 && <span className="warn-text">⚠ clash</span>}
                    </span>
                  </div>
                  <button className="icon-btn" aria-label={`Delete ${i.title}`} title="Delete" onClick={() => remove(i)}>
                    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </>
  );
}

function Week({ items, today, clashIds }: { items: PlanItem[]; today: string; clashIds: Map<string, PlanClash[]> }) {
  const days = Array.from({ length: 7 }, (_, n) => addDays(today, n));
  return (
    <ol className="week-grid">
      {days.map((d) => {
        const mine = items.filter((i) => i.date === d);
        const date = localDate(d);
        return (
          <li key={d} className={`week-day ${d === today ? "today" : ""}`} data-testid="week-day">
            <p className="week-head">
              <span className="caption">{date.toLocaleDateString([], { weekday: "short" })}</span>
              <span className="week-num">{date.getDate()}</span>
            </p>
            <ul>
              {mine.map((i) => (
                <li key={i.id} className={`week-item ${i.done ? "done" : ""} ${clashIds.has(i.id) ? "clash" : ""}`}>
                  {hours(i) && <span className="time">{hours(i).split("–")[0]}</span>}
                  <span className="week-title">{i.title}</span>
                </li>
              ))}
              {!mine.length && <li className="week-free" aria-label="Nothing planned">·</li>}
            </ul>
          </li>
        );
      })}
    </ol>
  );
}

function QuickStarts({ focusAdd }: { focusAdd: () => void }) {
  return (
    <section className="quick-starts" aria-labelledby="qs-h">
      <h2 id="qs-h" className="section-label">Quick starts</h2>
      <div className="qs-grid">
        <button className="qs qs-ink" onClick={focusAdd}><strong>Plan something</strong><span>Type it like you'd say it</span></button>
        <a className="qs qs-indigo" href="#/notes"><strong>Write a note</strong><span>Kept exactly as written</span></a>
        <a className="qs qs-butter" href="#/overview"><strong>Ask your agents</strong><span>Build or fix code</span></a>
        <div className="qs qs-mist" aria-disabled="true"><strong>Fitness</strong><span>Coming soon</span></div>
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- Notes

function Notes({ tick, say }: { tick: number; say: (t: Omit<Toast, "id">) => void }) {
  const [notes, setNotes] = useState<Note[] | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [local, setLocal] = useState(0);
  const fresh = useFresh();

  useEffect(() => {
    api.notes().then((n) => { setNotes(n); setError(""); }).catch((e) => setError(String(e).replace(/^Error: /, "")));
  }, [tick, local]);
  const reload = () => setLocal((n) => n + 1);

  async function save() {
    if (!text.trim() || busy) return;
    setBusy(true); setError("");
    try { await api.noteAdd(text); setText(""); say({ lines: [{ text: "Note saved." }] }); reload(); }
    catch (e) { setError(String(e).replace(/^Error: /, "")); }
    finally { setBusy(false); }
  }

  async function remove(n: Note) {
    try {
      await api.noteRemove(n.id); reload();
      say({ lines: [{ text: "Note deleted." }], undo: async () => { await api.noteAdd(n.text, n.title); reload(); } });
    } catch (e) { setError(String(e)); }
  }

  const list = notes ?? [];
  const newIds = fresh(list.map((n) => n.id));
  return (
    <>
      <form className="note-compose" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <label htmlFor="note-text" className="sr-only">New note</label>
        <textarea id="note-text" value={text} onChange={(e) => setText(e.target.value)} rows={4}
                  placeholder="Write a note…"
                  onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save(); } }} />
        <div className="note-actions">
          <button type="button" className="btn soft" disabled title="Coming soon">Summarize (soon)</button>
          <button className="btn primary" disabled={busy || !text.trim()}>{busy ? "Saving…" : "Save note"}</button>
        </div>
      </form>
      {error && <p className="error" role="alert">{error}</p>}
      <h2 className="section-label">Notes</h2>
      {notes === null && !error && <div className="skeleton-list" aria-busy="true"><i /><i /></div>}
      {notes !== null && !list.length && <p className="empty">No notes yet.</p>}
      <ul className="note-list">
        {list.map((n, k) => (
          <li key={n.id} className={`note ${newIds.has(n.id) ? "fresh" : ""}`} style={{ "--i": k } as CSSProperties} data-testid="note">
            {n.title && <h3 className="note-title">{n.title}</h3>}
            <p className="note-text" data-testid="note-text">{n.text}</p>
            <div className="note-foot">
              <span className="caption">{ago(n.created_at)}{n.source !== "you" ? ` · from ${n.source === "clicker" ? "Clicker" : "Ezra"}` : ""}</span>
              <button className="icon-btn" aria-label="Delete note" title="Delete" onClick={() => remove(n)}>
                <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
              </button>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
