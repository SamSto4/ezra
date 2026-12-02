import { useEffect, useRef, useState, type CSSProperties } from "react";
import { api, type CalendarStatus, type NoteSuggestion, type PlanClash, type PlanItem } from "../api";
import { useFresh } from "../components/bits";
import { addDays, clashText, dayName, greeting, hours, isoDay, localDate, when } from "../plan";
import { NotesView } from "./NotesView";

// Notes & Planner: where Ezra Studio opens. The Planner: a yellow header, a white sheet with
// the "Tell Ezra" box, then the plan (list + week) and what Ezra found in your notes. Notes:
// full screen (NotesView). Everything shown is exactly what was entered; all text is
// rendered as text, never as HTML.

type Toast = { id: number; lines: { text: string; warn?: boolean }[]; undo?: () => void };

export function StudioView({ tab, tick, noteId }: { tab: "plan" | "notes"; tick: number; noteId?: string }) {
  const today = isoDay(new Date());
  const [toast, setToast] = useState<Toast | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const say = (t: Omit<Toast, "id">) => {
    window.clearTimeout(timer.current);
    setToast({ ...t, id: Date.now() });
    timer.current = window.setTimeout(() => setToast(null), t.undo ? 8000 : 6000);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const toastSlot = (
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
  );

  if (tab === "notes") return <><NotesView tick={tick} say={say} openId={noteId} />{toastSlot}</>;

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
            <a href="#/plan" className="on" aria-current="page">Planner</a>
            <a href="#/notes">Notes</a>
          </nav>
          <Planner today={today} tick={tick} say={say} />
        </div>
      </div>

      {toastSlot}
    </>
  );
}

// ---------------------------------------------------------------- Planner

function Planner({ today, tick, say }: { today: string; tick: number; say: (t: Omit<Toast, "id">) => void }) {
  const [items, setItems] = useState<PlanItem[] | null>(null);
  const [clashes, setClashes] = useState<PlanClash[]>([]);
  const [found, setFound] = useState<NoteSuggestion[]>([]);
  const [calendar, setCalendar] = useState<CalendarStatus | null>(null);
  const [noteTitles, setNoteTitles] = useState<Map<string, string>>(new Map());
  const [error, setError] = useState("");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [mobileView, setMobileView] = useState<"list" | "week">("list");
  const [local, setLocal] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const fresh = useFresh();

  useEffect(() => {
    Promise.all([api.plan(today, 30), api.planClashes()])
      .then(([p, c]) => { setItems(p.items); setClashes(c); setCalendar(p.calendar ?? null); setError(""); })
      .catch((e) => setError(String(e).replace(/^Error: /, "")));
    // Notes feed the plan; if this part fails the plan still shows.
    Promise.all([api.planFromNotes(), api.notes()])
      .then(([f, n]) => { setFound(f); setNoteTitles(new Map(n.map((x) => [x.id, x.title || x.text.split("\n")[0].slice(0, 40)]))); })
      .catch(() => setFound([]));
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

  async function fromNote(s: NoteSuggestion) {
    try {
      if (s.kind === "add") {
        const saved = await api.noteToPlan(s.note_id, s.key);
        say({ lines: [{ text: `Added: ${saved.item.title}, ${when(saved.item, today)}` },
                      ...saved.clashes.map((c) => ({ text: clashText(c, saved.item.id), warn: true }))],
              undo: async () => { await api.planRemove(saved.item.id); reload(); } });
      } else {
        const before = s.item;
        const saved = await api.noteMovesPlan(s.note_id, s.key);
        say({ lines: [{ text: `${saved.item.title} moved to ${when(saved.item, today)}.` },
                      ...saved.clashes.map((c) => ({ text: clashText(c, saved.item.id), warn: true }))],
              undo: async () => {
                await api.planUpdate(before.id, { date: before.date, start: before.start, end: before.end, note_id: before.note_id ?? null });
                reload();
              } });
      }
      reload();
    } catch (e) { setError(String(e).replace(/^Error: /, "")); reload(); }
  }

  async function skip(s: NoteSuggestion) {
    try { await api.noteDismiss(s.note_id, s.key); reload(); } catch (e) { setError(String(e)); }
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
          {calendar?.error && <p className="caption warn-text cal-note" role="status">{calendar.error}</p>}
          {calendar?.connected && !calendar.error && <p className="caption cal-note">Includes your Google Calendar</p>}
          <PlanGroups items={list} today={today} clashIds={clashIds} newIds={newIds} toggle={toggle} remove={remove} noteTitles={noteTitles} />
          {!!found.length && <FoundInNotes found={found} today={today} act={fromNote} skip={skip} />}
        </section>
        <section className="week" aria-labelledby="week-h">
          <h2 id="week-h" className="section-label">This week</h2>
          <Week items={list} today={today} clashIds={clashIds} />
        </section>
      </div>
    </>
  );
}

function PlanGroups({ items, today, clashIds, newIds, toggle, remove, noteTitles }: {
  items: PlanItem[]; today: string; clashIds: Map<string, PlanClash[]>; newIds: Set<string>;
  toggle: (i: PlanItem) => void; remove: (i: PlanItem) => void; noteTitles: Map<string, string>;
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
              const google = i.source === "google";
              return (
                <li key={i.id} data-testid="plan-item"
                    className={`row ${i.done ? "done" : ""} ${mine.length ? "clash" : ""} ${newIds.has(i.id) ? "fresh" : ""} ${google ? "gcal" : ""}`}
                    style={{ "--i": n } as CSSProperties}>
                  {google ? <span className="gcal-mark" aria-hidden title="Google Calendar" /> : (
                  <button className="check" role="checkbox" aria-checked={i.done}
                          aria-label={`Done: ${i.title}`} onClick={() => toggle(i)}>
                    <svg viewBox="0 0 16 16" width="13" height="13" aria-hidden><path d="M3.5 8.5l3 3 6-7" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>
                  </button>)}
                  <div className="row-main">
                    <span className="row-title" data-testid="plan-title">{i.title}</span>
                    <span className="row-meta">
                      {hours(i) && <span className="time" data-testid="plan-time">{hours(i)}</span>}
                      {i.kind !== "event" && <span className="kind">{i.kind}</span>}
                      {i.source !== "you" && <span>{google ? "Google Calendar" : `from ${i.source === "clicker" ? "Clicker" : "Ezra"}`}</span>}
                      {i.note_id && noteTitles.has(i.note_id) && (
                        <a className="note-link" href={`#/notes/${i.note_id}`}>Note: {noteTitles.get(i.note_id)}</a>
                      )}
                      {mine.length > 0 && <span className="warn-text">⚠ clash</span>}
                    </span>
                  </div>
                  {google ? <span /> : (
                  <button className="icon-btn" aria-label={`Delete ${i.title}`} title="Delete" onClick={() => remove(i)}>
                    <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
                  </button>)}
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
                <li key={i.id} className={`week-item ${i.done ? "done" : ""} ${clashIds.has(i.id) ? "clash" : ""} ${i.source === "google" ? "gcal" : ""}`}>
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

function FoundInNotes({ found, today, act, skip }: {
  found: NoteSuggestion[]; today: string; act: (s: NoteSuggestion) => void; skip: (s: NoteSuggestion) => void;
}) {
  return (
    <section className="found" aria-labelledby="found-h">
      <h2 id="found-h" className="section-label">Found in your notes</h2>
      <ul className="found-list">
        {found.map((s) => (
          <li key={`${s.note_id}-${s.key}`} className="found-row" data-testid="found-row">
            <span className="found-text">
              {s.kind === "add" ? (
                <><b>{s.item.title}</b> <span className="muted">{when(s.item, today)}</span></>
              ) : (
                <><b>{s.item.title}</b> <span className="warn-text">· note says {when(s.wanted, today)}, planner has {when(s.item, today)}</span></>
              )}
            </span>
            <a className="note-link" href={`#/notes/${s.note_id}`}>{s.note_title || "Note"}</a>
            <span className="found-acts">
              <button className={`mini ${s.kind === "add" ? "mini-yellow" : "mini-ink"}`} onClick={() => act(s)}>
                {s.kind === "add" ? "Add" : "Update plan"}
              </button>
              <button className="mini" onClick={() => skip(s)} aria-label={`Don't suggest ${s.item.title} again`}>Skip</button>
            </span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function QuickStarts({ focusAdd }: { focusAdd: () => void }) {
  return (
    <section className="quick-starts" aria-labelledby="qs-h">
      <h2 id="qs-h" className="section-label">Quick starts</h2>
      <div className="qs-grid">
        <button className="qs qs-ink" onClick={focusAdd}><strong>Plan something</strong><span>Type it like you'd say it</span></button>
        <a className="qs qs-indigo" href="#/notes"><strong>Write a note</strong><span>Dates in it reach your plan</span></a>
        <a className="qs qs-butter" href="#/overview"><strong>Ask your agents</strong><span>Build or fix code</span></a>
        <div className="qs qs-mist" aria-disabled="true"><strong>Fitness</strong><span>Coming soon</span></div>
      </div>
    </section>
  );
}
