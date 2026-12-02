import { useEffect, useRef, useState, type DragEvent } from "react";
import { api, usd, type AskResult, type EzraEvent, type TaskSummary } from "../api";
import { Eyebrow, Panel, Star } from "../components/bits";
import { LiveMap } from "../components/LiveMap";
import { taskName, taskSummary } from "../humanize";
import { imageFiles, MAX_IMAGES, prepareImage, type PreparedImage } from "../imageUpload";
import { busyAgents } from "./AgentsView";

interface Turn { request: string; images?: string[]; result?: AskResult; error?: string; started?: boolean }

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

// Real routes only (D-011: a panel appears only when the department behind it exists).
const QUICK = [
  { label: "Build something", sub: "Code Joe plans it, Builder and Tester make it, Guardian checks it.",
    hint: "Describe what to build or fix: what it should do, and how you'll know it works…" },
  { label: "Ask a question", sub: "A direct answer from Ezra. No task, no code.",
    hint: "Ask Ezra anything…" },
];

export function Home({ tasks, onChange, events }: {
  tasks: TaskSummary[]; onChange: () => void; tick: number; events: EzraEvent[]; cacheSaved: number | null;
}) {
  const working = busyAgents(events);
  const [text, setText] = useState("");
  // A starter card only changes the hint in the empty box; it never types words for you.
  const [hint, setHint] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [turns, setTurns] = useState<Turn[]>([]);
  const input = useRef<HTMLTextAreaElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const [images, setImages] = useState<PreparedImage[]>([]);
  const [imageNote, setImageNote] = useState("");
  const [preparing, setPreparing] = useState(0);
  const [dragging, setDragging] = useState(false);
  const drags = useRef(0);
  const slots = useRef(0); // pictures added or being prepared, so a burst can't go past the limit
  slots.current = images.length + preparing;

  /** Shrinks and adds pictures, up to MAX_IMAGES, with a friendly note for any left out. */
  async function addFiles(files: File[], skipped = 0) {
    const notes: string[] = [];
    if (skipped) notes.push(skipped === 1 ? "That file isn't a picture, so it was left out."
      : `${skipped} files aren't pictures, so they were left out.`);
    const room = Math.max(0, MAX_IMAGES - slots.current);
    if (files.length > room) notes.push(`You can add up to ${MAX_IMAGES} pictures to one request.`);
    const take = files.slice(0, room);
    setPreparing((n) => n + take.length);
    slots.current += take.length;
    for (const f of take) { // one at a time, so pictures keep the order you chose them in
      try { const img = await prepareImage(f); setImages((list) => [...list, img].slice(0, MAX_IMAGES)); }
      catch (e) { notes.push(String(e).replace(/^Error: /, "")); }
      finally { setPreparing((n) => n - 1); }
    }
    setImageNote(notes.join(" "));
  }
  const removeImage = (key: string) => { setImages((list) => list.filter((i) => i.key !== key)); setImageNote(""); };

  function onDrop(e: DragEvent) {
    if (!e.dataTransfer.types.includes("Files")) return;
    e.preventDefault();
    drags.current = 0; setDragging(false);
    const all = Array.from(e.dataTransfer.files);
    const pics = imageFiles(e.dataTransfer.files);
    addFiles(pics, all.length - pics.length);
    input.current?.focus();
  }
  const dragProps = {
    onDragEnter: (e: DragEvent) => { if (e.dataTransfer.types.includes("Files")) { drags.current++; setDragging(true); } },
    onDragLeave: () => { drags.current = Math.max(0, drags.current - 1); if (!drags.current) setDragging(false); },
    onDragOver: (e: DragEvent) => { if (e.dataTransfer.types.includes("Files")) e.preventDefault(); },
    onDrop,
  };

  // ⌘K / Ctrl+K focuses the ask bar from anywhere on the page.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); input.current?.focus(); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [turns]);
  // Grow the textarea with its content.
  useEffect(() => {
    const el = input.current; if (!el) return;
    el.style.height = "";
    if (text.includes("\n") || el.scrollHeight > el.clientHeight + 2) el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [text]);

  const update = (i: number, patch: Partial<Turn>) =>
    setTurns((t) => t.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  async function send() {
    const request = text.trim();
    if (!request || busy || preparing) return;
    const i = turns.length;
    const sending = images;
    setBusy(true); setText(""); setImages([]); setImageNote("");
    setTurns((t) => [...t, { request, images: sending.map((im) => im.url) }]);
    try {
      update(i, { result: await api.ask(request, sending.map(({ base64, media_type }) => ({ base64, media_type }))) });
      onChange();
    }
    catch (e) { update(i, { error: String(e).replace(/^Error: /, "") }); }
    finally { setBusy(false); }
  }
  async function run(i: number, taskId: string) {
    try { await api.run(taskId); update(i, { started: true }); onChange(); }
    catch (e) { update(i, { error: String(e).replace(/^Error: /, "") }); }
  }


  return (
    <div className="home-drop" {...dragProps}>
      {dragging && <div className="drop-veil" aria-hidden><span>Drop pictures here to add them to your request</span></div>}
      <div className="hero">
        <Eyebrow>Ezra</Eyebrow>
        <h1 className="hello">{greeting()}<em>.</em></h1>
        <p className="page-sub" style={{ fontSize: 16 }}>What should your agents work on? Ask below, or pick up where they left off.</p>
      </div>

      {!turns.length && <Inbox tasks={tasks} onChange={onChange} working={working.size > 0} />}

      {!turns.length && (
        <div className="quick">
          {QUICK.map((q) => (
            <button key={q.label} className="quick-card" onClick={() => { setText(""); setHint(q.hint); input.current?.focus(); }}>
              <strong>{q.label}</strong>
              <span className="muted small">{q.sub}</span>
            </button>
          ))}
        </div>
      )}

      <div className="conversation">
        {turns.map((t, i) => (
          <div key={i} className="fresh" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
            <div className="bubble-user">
              {!!t.images?.length && (
                <span className="bubble-images">
                  {t.images.map((u, k) => <img key={k} src={u} alt={`Picture ${k + 1} you attached`} />)}
                </span>
              )}
              {t.request}
            </div>
            <div className="reply">
              <Star size={24} />
              <div style={{ minWidth: 0 }}>
                {!t.result && !t.error && <div className="thinking"><i />Ezra is reading your request…</div>}
                {t.error && <p className="error">{t.error}</p>}
                {t.result?.route === "direct" && <p className="answer">{t.result.answer}</p>}
                {t.result?.route === "memory" && <MemoryReply result={t.result} />}
                {t.result?.route === "unsupported" && (
                  <p className="answer">Ezra can't do this yet: {t.result.unsupported_reason}</p>
                )}
                {t.result?.route === "code" && t.result.task && (
                  <Panel eyebrow={<Eyebrow dot="var(--a-intake)">New task · {t.result.task.acceptance_criteria.length} criteria</Eyebrow>}
                         title={t.result.title} flat>
                    <p className="dim">{t.result.task.description}</p>
                    <ul className="criteria compact" style={{ margin: "12px 0" }}>
                      {t.result.task.acceptance_criteria.map((c) => (
                        <li key={c.id}>
                          <span className="mono muted">{c.id}</span>
                          <span className={`sev ${c.severity}`}>{c.severity}</span>
                          <span>{c.text}</span>
                        </li>
                      ))}
                    </ul>
                    <div className="actions">
                      {t.started
                        ? <a className="btn primary" href={`#/task/${t.result.task.task_id}`}>Watch the agents →</a>
                        : <button className="btn primary" onClick={() => run(i, t.result!.task!.task_id)}>Run with Code Joe</button>}
                      <a className="btn ghost" href={`#/task/${t.result.task.task_id}`}>Open task</a>
                    </div>
                  </Panel>
                )}
                {t.result && <p className="mono muted" style={{ marginTop: 8 }}>intake · {usd(t.result.cost_usd)}</p>}
              </div>
            </div>
          </div>
        ))}
        <div ref={end} />
      </div>

      <Panel flat className="home-map" title="Live map"
             right={<span className="muted small">Who is helping with your latest request</span>}>
        <LiveMap events={events} compact />
      </Panel>

      <form className={`ask ${images.length || preparing || imageNote ? "ask-has-media" : ""} ${dragging ? "ask-drop" : ""}`}
            onSubmit={(e) => { e.preventDefault(); send(); }}>
        {(!!images.length || !!preparing || !!imageNote) && (
          <div className="ask-media">
            {!!(images.length || preparing) && (
              <ul className="ask-thumbs" aria-label="Pictures to send">
                {images.map((im, k) => (
                  <li key={im.key} className="ask-thumb">
                    <img src={im.url} alt={`Picture ${k + 1}: ${im.name}`} />
                    <button type="button" className="ask-thumb-x" onClick={() => removeImage(im.key)}
                            aria-label={`Remove picture ${k + 1}`}>×</button>
                  </li>
                ))}
                {Array.from({ length: preparing }, (_, k) => (
                  <li key={`p${k}`} className="ask-thumb loading" aria-label="Getting a picture ready" />
                ))}
              </ul>
            )}
            {imageNote && <p className="ask-note small" role="alert">{imageNote}</p>}
          </div>
        )}
        <input ref={picker} type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden
               onChange={(e) => {
                 const files = imageFiles(e.target.files);
                 const all = e.target.files?.length ?? 0;
                 addFiles(files, all - files.length);
                 e.target.value = "";
               }} />
        <button type="button" className="ask-add" onClick={() => picker.current?.click()}
                disabled={images.length + preparing >= MAX_IMAGES}
                aria-label="Add a picture" title={`Add a picture (up to ${MAX_IMAGES})`}>
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden>
            <path d="M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15.5 8.5h.01" fill="none" stroke="currentColor"
                  strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
        <label htmlFor="ask" className="sr-only">Ask Ezra</label>
        <textarea id="ask" ref={input} value={text} rows={1} placeholder={hint ?? "Ask Ezra anything, or describe a change…"}
                  enterKeyHint="send" aria-describedby="ask-hint"
                  onChange={(e) => setText(e.target.value)}
                  onPaste={(e) => {
                    const pics = imageFiles(e.clipboardData.items);
                    if (pics.length) { e.preventDefault(); addFiles(pics); }
                  }}
                  onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
        <span className="kbd" aria-hidden>⌘K</span>
        <button className="send" type="submit" disabled={busy || !!preparing || !text.trim()} aria-label={busy ? "Sending" : "Send"}>
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden>
            <path d="M5 12h14M13 6l6 6-6 6" fill="none" stroke="currentColor" strokeWidth="2.2"
                  strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
        <p id="ask-hint" className="ask-hint">
          Paste, drop or add up to {MAX_IMAGES} pictures. If you include a link, Ezra opens the page and reads it too.
        </p>
      </form>
    </div>
  );
}

/** What Ezra saved or forgot when you asked it to remember something. */
function MemoryReply({ result }: { result: AskResult }) {
  const saved = result.remembered ?? [];
  const gone = result.forgotten ?? [];
  return (
    <div className="memory-reply">
      {result.answer && <p className="answer">{result.answer}</p>}
      {!!saved.length && (
        <ul className="memory-saved">
          {saved.map((f) => <li key={f.memory_id}><span className="muted">Saved to memory:</span> {f.text}</li>)}
        </ul>
      )}
      {!!gone.length && (
        <p className="dim small">Forgot {gone.length} thing{gone.length === 1 ? "" : "s"} you asked Ezra to let go of.</p>
      )}
      <a className="small" href="#/memory">See everything Ezra remembers →</a>
    </div>
  );
}


/** What needs you, what's ready to start, and what's in progress: things you can act on. */
function Inbox({ tasks, onChange, working }: { tasks: TaskSummary[]; onChange: () => void; working: boolean }) {
  const needs = tasks.filter((t) => t.status === "held" || t.status === "escalated");
  const ready = tasks.filter((t) => t.status === "created");
  const going = tasks.filter((t) => t.status === "running" || t.status === "in_review");
  const [err, setErr] = useState("");
  async function start(id: string) {
    try { await api.run(id); onChange(); } catch (e) { setErr(String(e).replace(/^Error: /, "")); }
  }
  const row = (t: TaskSummary, action: React.ReactNode) => (
    <li key={t.task_id} className="inbox-row">
      <a href={`#/task/${t.task_id}`} className="inbox-text">
        <span className="task-name">{taskName(t.title, t.description)}</span>
        <span className="task-sub">{taskSummary(t.description, t.status, t.verdict)}</span>
      </a>
      {action}
    </li>
  );
  return (
    <div className="inbox">
      {err && <p className="error">{err}</p>}
      {!!needs.length && (
        <Panel title="Needs you" body={false} eyebrow={<Eyebrow dot="var(--warn)">{needs.length} waiting</Eyebrow>}>
          <ul className="inbox-list">{needs.map((t) => row(t, t.status === "held"
            ? <a className="btn primary" href="#/approvals">Answer</a>
            : <a className="btn" href={`#/task/${t.task_id}`}>Take a look</a>))}</ul>
        </Panel>
      )}
      {!!ready.length && (
        <Panel title="Ready to start" body={false}>
          <ul className="inbox-list">{ready.map((t) => row(t, <button className="btn primary" onClick={() => start(t.task_id)}>Start</button>))}</ul>
        </Panel>
      )}
      {!!going.length && (
        <Panel title="In progress" body={false} eyebrow={working ? <Eyebrow dot="var(--accent)">Agents are working</Eyebrow> : undefined}>
          <ul className="inbox-list">{going.map((t) => row(t, <a className="btn ghost" href={`#/task/${t.task_id}`}>Watch</a>))}</ul>
        </Panel>
      )}
      {!needs.length && !ready.length && !going.length && (
        <Panel>
          <p className="dim">Nothing needs you, and nobody's busy. Ask for something below to get your agents going.</p>
        </Panel>
      )}
    </div>
  );
}
