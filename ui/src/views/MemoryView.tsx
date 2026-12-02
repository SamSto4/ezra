import { useEffect, useState } from "react";
import { api, type MemoryFact, type MemoryHistoryRow, type MemoryView as MemoryData } from "../api";
import { ago, Eyebrow, Meter, Panel } from "../components/bits";

const MAX_FACT = 500;

const SOURCE: Record<string, string> = {
  ui: "Added by you here", ezra: "Saved by Ezra when you asked", cli: "Added by you in the terminal",
  mac: "Added from the Mac app",
};
const ACTION: Record<string, string> = { saved: "Saved", edited: "Changed", forgotten: "Forgotten" };
const sourceWord = (s: string) => SOURCE[s] ?? `From ${s}`;
const errText = (e: unknown) => String(e).replace(/^Error: /, "");

// Everything Ezra keeps between requests, in three drawers. Only Facts are edited here;
// Lessons and History have their own pages.
export function MemoryView({ tick, onChange }: { tick: number; onChange: () => void }) {
  const [data, setData] = useState<MemoryData | null>(null);
  const [error, setError] = useState("");
  const [draft, setDraft] = useState("");
  const [adding, setAdding] = useState(false);
  const [addNote, setAddNote] = useState("");
  const [showForgotten, setShowForgotten] = useState(false);

  const load = () => api.memory().then((d) => { setData(d); setError(""); }).catch((e) => setError(errText(e)));
  useEffect(() => { load(); }, [tick]);

  const active = (data?.facts ?? []).filter((f) => f.active).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  const forgotten = (data?.facts ?? []).filter((f) => !f.active).sort((a, b) => b.updated_at.localeCompare(a.updated_at));
  const inContext = new Set(data?.in_context ?? []);
  const leftOut = active.filter((f) => !inContext.has(f.memory_id)).length;

  async function add() {
    const text = draft.trim();
    if (!text || adding) return;
    setAdding(true); setAddNote("");
    try {
      const known = new Set(active.map((f) => f.memory_id));
      const row = await api.remember(text);
      setDraft("");
      setAddNote(known.has(row.memory_id) ? "Ezra already remembers that, so nothing new was added." : "Saved. Ezra will use it from your next request.");
      await load(); onChange();
    } catch (e) { setAddNote(""); setError(errText(e)); }
    finally { setAdding(false); }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <Eyebrow dot={active.length ? "var(--primary)" : "var(--muted)"}>
            {active.length ? `Ezra remembers ${active.length} thing${active.length === 1 ? "" : "s"} about you` : "Nothing remembered yet"}
          </Eyebrow>
          <h1 className="page-title">Memory</h1>
          <p className="page-sub">Ezra keeps three kinds of memory. Here is what each one holds and where to find it.</p>
        </div>
      </div>

      <div className="drawers">
        <div className="drawer on">
          <Eyebrow dot="var(--primary)">Facts</Eyebrow>
          <p>Things you asked Ezra to remember about you. You can change or remove them on this page.</p>
          <span className="muted small">{active.length} kept</span>
        </div>
        <a className="drawer" href="#/lessons">
          <Eyebrow dot="var(--success)">Lessons</Eyebrow>
          <p>What Ezra learned from finished tasks, so the agents do better next time.</p>
          <span className="muted small">{data ? `${data.lessons_active} in use` : "…"} · Open lessons →</span>
        </a>
        <a className="drawer" href="#/tasks">
          <Eyebrow dot="var(--muted)">History</Eyebrow>
          <p>Every task Ezra has worked on, with each step it took along the way.</p>
          <span className="muted small">Open tasks →</span>
        </a>
      </div>

      {error && <p className="error" role="alert" style={{ marginBottom: 12 }}>{error}</p>}

      <Panel title="Add something to remember" flat>
        <form className="fact-form" onSubmit={(e) => { e.preventDefault(); add(); }}>
          <label htmlFor="fact-new" className="sr-only">Something for Ezra to remember</label>
          <textarea id="fact-new" className="fact-input" rows={2} maxLength={MAX_FACT} value={draft}
                    placeholder="For example: I prefer short answers, and I work in British English."
                    onChange={(e) => { setDraft(e.target.value); setAddNote(""); }}
                    onKeyDown={(e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); add(); } }} />
          <div className="fact-form-row">
            <span className="mono muted">{draft.length} / {MAX_FACT}</span>
            {addNote && <span className="small dim" role="status">{addNote}</span>}
            <button className="btn primary" type="submit" disabled={adding || !draft.trim()}>
              {adding ? "Saving…" : "Remember this"}</button>
          </div>
        </form>
        <p className="muted small" style={{ marginTop: 10 }}>
          You can also just tell Ezra on Home, like "remember that my project uses tabs".
        </p>
        {data && (
          <div style={{ marginTop: 16 }}>
            <Meter value={data.block_chars} max={Math.max(1, data.max_block_chars)}
                   label={<span className="muted">Memory sent with each request</span>}
                   right={<span className="mono">{data.block_chars.toLocaleString()} / {data.max_block_chars.toLocaleString()} characters</span>} />
            <p className="muted small" style={{ marginTop: 8 }}>
              {leftOut
                ? `${leftOut} older fact${leftOut === 1 ? " doesn't" : "s don't"} fit right now, so ${leftOut === 1 ? "it stays" : "they stay"} saved but ${leftOut === 1 ? "isn't" : "aren't"} sent. The ones used most recently go first.`
                : "Ezra reads these with every request, so keep each one short."}
            </p>
          </div>
        )}
      </Panel>

      <Panel title="What Ezra remembers" body={false} style={{ marginTop: 16 }}
             right={<span className="muted small">{active.length} fact{active.length === 1 ? "" : "s"}</span>}>
        {data === null && !error && <div className="skeleton" style={{ minHeight: 120 }} aria-busy="true" />}
        {data !== null && !active.length && (
          <p className="dim" style={{ padding: 20 }}>Nothing yet. Add something above, or ask Ezra to remember it.</p>
        )}
        <ul className="fact-list">
          {active.map((f) => (
            <FactRow key={f.memory_id} fact={f} inContext={inContext.has(f.memory_id)}
                     onSaved={() => { load(); onChange(); }} />
          ))}
        </ul>
      </Panel>

      {!!forgotten.length && (
        <div style={{ marginTop: 20 }}>
          <button className="link small" onClick={() => setShowForgotten((v) => !v)} aria-expanded={showForgotten}>
            {showForgotten ? "Hide" : "Show"} {forgotten.length} forgotten fact{forgotten.length === 1 ? "" : "s"}
          </button>
          {showForgotten && (
            <Panel body={false} style={{ marginTop: 12 }}>
              <p className="muted small" style={{ padding: "14px 20px 0" }}>
                Ezra no longer uses these. They're kept here so you can see what changed.
              </p>
              <ul className="fact-list">
                {forgotten.map((f) => <FactRow key={f.memory_id} fact={f} inContext={false} onSaved={load} />)}
              </ul>
            </Panel>
          )}
        </div>
      )}
    </>
  );
}

function FactRow({ fact, inContext, onSaved }: { fact: MemoryFact; inContext: boolean; onSaved: () => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(fact.text);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [history, setHistory] = useState<MemoryHistoryRow[] | null>(null);
  const [showHistory, setShowHistory] = useState(false);
  const live = !!fact.active;

  useEffect(() => { if (!editing) setText(fact.text); }, [fact.text, editing]);
  useEffect(() => {
    if (!showHistory) return;
    api.memoryHistory(fact.memory_id).then(setHistory).catch((e) => setError(errText(e)));
  }, [showHistory, fact.memory_id, fact.version]);

  async function save() {
    const next = text.trim();
    if (!next || busy) return;
    if (next === fact.text) { setEditing(false); return; }
    setBusy(true); setError("");
    try { await api.editMemory(fact.memory_id, next); setEditing(false); onSaved(); }
    catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  }
  async function forget() {
    if (!confirm("Forget this? Ezra stops using it right away. You'll still see it under forgotten facts.")) return;
    setBusy(true); setError("");
    try { await api.forgetMemory(fact.memory_id); onSaved(); }
    catch (e) { setError(errText(e)); }
    finally { setBusy(false); }
  }

  return (
    <li className={`fact-row ${live ? "" : "gone"}`}>
      {editing ? (
        <div className="fact-edit">
          <label htmlFor={`fact-${fact.memory_id}`} className="sr-only">Change this fact</label>
          <textarea id={`fact-${fact.memory_id}`} className="fact-input" rows={2} maxLength={MAX_FACT} value={text} autoFocus
                    onChange={(e) => setText(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") { setEditing(false); setText(fact.text); setError(""); }
                      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save(); }
                    }} />
          <div className="fact-form-row">
            <span className="mono muted">{text.length} / {MAX_FACT}</span>
            <button className="btn ghost" type="button" onClick={() => { setEditing(false); setText(fact.text); setError(""); }}>Cancel</button>
            <button className="btn primary" type="button" onClick={save} disabled={busy || !text.trim()}>
              {busy ? "Saving…" : "Save"}</button>
          </div>
        </div>
      ) : (
        <div className="fact-main">
          <p className="fact-text">{fact.text}</p>
          <div className="fact-meta">
            {inContext && <span className="badge fact-badge" title="Sent to Ezra with every request">Sent with each request</span>}
            <span className="muted small">{sourceWord(fact.source)} · {live ? "saved" : "forgotten"} {ago(live ? fact.created_at : fact.updated_at)}
              {live && fact.version > 1 ? ` · changed ${ago(fact.updated_at)}` : ""}
              {live && fact.last_used_at ? ` · last used ${ago(fact.last_used_at)}` : ""}</span>
          </div>
        </div>
      )}
      {!editing && (
        <div className="fact-actions">
          {live && <button className="btn ghost" onClick={() => { setEditing(true); setError(""); }} disabled={busy}>Edit</button>}
          {live && <button className="btn ghost" onClick={forget} disabled={busy}>Forget</button>}
          <button className="link small" onClick={() => setShowHistory((v) => !v)} aria-expanded={showHistory}>
            {showHistory ? "Hide history" : "History"}</button>
        </div>
      )}
      {error && <p className="error small fact-error" role="alert">{error}</p>}
      {showHistory && (
        <ol className="fact-history">
          {history === null && <li className="muted small">Loading…</li>}
          {history?.map((h) => (
            <li key={h.version}>
              <span className="mono muted">v{h.version}</span>
              <span className="small"><b>{ACTION[h.action] ?? h.action}</b> · {sourceWord(h.source)} · {ago(h.created_at)}</span>
              <span className="small dim">{h.text}</span>
            </li>
          ))}
        </ol>
      )}
    </li>
  );
}
