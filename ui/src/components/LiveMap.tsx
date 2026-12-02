import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { api, usd, type EzraEvent, type MapData, type MapNode } from "../api";
import { modelName, taskName } from "../humanize";

// The live map: the model in the middle with a thin ring showing how full its last
// request was, the agents on an inner ring and the tools on an outer ring. A line lights
// up (lime, with a small travelling dot) while that agent or tool is busy; idle lines stay
// faint. Built only from /api/map, which reads recorded events, so drawing it costs nothing.

const W = 720, H = 420, CX = 360, CY = 236;
const R_AGENT = 130, R_TOOL = 212, CORE = 46;
const NODE_R = { agent: 19, tool: 16 } as const;

// Angles in degrees, clockwise from the right. Agents follow the pipeline clockwise from the
// upper left; tools sit in the gaps between them, leaving the bottom open.
const ANGLE: Record<string, number> = {
  intake: -120, planner: -60, builder: 0, tester: 60, guardian: 120, learner: 180,
  images: -150, web: -90, memory: -30, files: 30, sandbox: 150,
};

// 24x24 line icons, one per node.
const ICON: Record<string, string> = {
  intake: "M4 13l2-7h12l2 7v6H4zM4 13h5l1 2h4l1-2h5",
  planner: "M9 4L4 6v14l5-2 6 2 5-2V4l-5 2zM9 4v14M15 6v14",
  builder: "M9 7l-5 5 5 5M15 7l5 5-5 5",
  tester: "M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3M7.5 15h9",
  guardian: "M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z",
  learner: "M9 18h6M10 21h4M12 3a6 6 0 0 0-4 10.5c.7.7 1 1.5 1 2.5h6c0-1 .3-1.8 1-2.5A6 6 0 0 0 12 3z",
  web: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c2.4 2.5 3.6 5.5 3.6 9s-1.2 6.5-3.6 9c-2.4-2.5-3.6-5.5-3.6-9S9.6 5.5 12 3z",
  images: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15.5 8.5h.01",
  memory: "M7 3.5h10a1 1 0 0 1 1 1V21l-6-4-6 4V4.5a1 1 0 0 1 1-1z",
  files: "M6 3h8l4 4v14H6zM14 3v4h4M9 13h6M9 17h6",
  sandbox: "M4 5h16v14H4zM7.5 9.5l3 2.5-3 2.5M12.5 15h4",
};

/** 12400 -> "12.4k" */
export function compactNum(n: number): string {
  if (n < 1000) return String(Math.round(n));
  if (n < 1_000_000) return `${(n / 1000).toFixed(1).replace(/\.0$/, "")}k`;
  return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
}

function pos(angle: number, r: number) {
  const a = (angle * Math.PI) / 180;
  return { x: CX + r * Math.cos(a), y: CY + r * Math.sin(a) };
}

function usePrefersReducedMotion() {
  const q = "(prefers-reduced-motion: reduce)";
  const [reduce, setReduce] = useState(() => window.matchMedia(q).matches);
  useEffect(() => {
    const m = window.matchMedia(q);
    const on = () => setReduce(m.matches);
    m.addEventListener("change", on);
    return () => m.removeEventListener("change", on);
  }, []);
  return reduce;
}

/** Fetches /api/map, refreshing (at most twice a second) when a live event arrives for the
 *  task, and every 1.5 s while something is active so the glow fades on time. */
function useMap(taskId: string | undefined, events: EzraEvent[]) {
  const [data, setData] = useState<MapData | null>(null);
  const [error, setError] = useState("");
  const lastAt = useRef(0);
  const pending = useRef<number | undefined>(undefined);
  const seq = useRef(0);
  const seen = useRef<number | null>(null);
  const loadRef = useRef<() => void>(() => undefined);

  loadRef.current = () => {
    const wait = 500 - (Date.now() - lastAt.current);
    if (wait > 0) {
      if (pending.current === undefined) {
        pending.current = window.setTimeout(() => { pending.current = undefined; loadRef.current(); }, wait);
      }
      return;
    }
    lastAt.current = Date.now();
    const mine = ++seq.current;
    api.map(taskId)
      .then((d) => { if (mine === seq.current) { setData(d); setError(""); } })
      .catch((e) => { if (mine === seq.current) setError(String(e).replace(/^Error: /, "")); });
  };

  useEffect(() => {
    setData(null);
    lastAt.current = 0;
    loadRef.current();
  }, [taskId]);

  useEffect(() => () => window.clearTimeout(pending.current), []);

  useEffect(() => {
    const last = events.length ? events[events.length - 1].id : 0;
    if (seen.current === null) { seen.current = last; return; }
    const fresh = events.filter((e) => e.id > (seen.current ?? 0));
    seen.current = Math.max(seen.current, last);
    if (fresh.some((e) => (taskId ? e.task_id === taskId : e.task_id != null))) loadRef.current();
  }, [events, taskId]);

  const anyActive = !!data?.nodes.some((n) => n.active);
  useEffect(() => {
    if (!anyActive) return;
    const id = window.setInterval(() => loadRef.current(), 1500);
    return () => window.clearInterval(id);
  }, [anyActive]);

  return { data, error };
}

function nodeSentence(n: MapNode): string {
  const parts = [`${n.label}: ${n.does}.`];
  if (n.active) parts.push("Busy right now.");
  if (!n.calls) { if (!n.active) parts.push("Not used yet for this request."); }
  else {
    parts.push(`Used ${n.calls} time${n.calls === 1 ? "" : "s"}.`);
    if (n.input_tokens || n.output_tokens)
      parts.push(`${n.input_tokens.toLocaleString()} tokens in, ${n.output_tokens.toLocaleString()} out.`);
    if (n.cost_usd) parts.push(`Cost ${usd(n.cost_usd)}.`);
  }
  return parts.join(" ");
}

export function LiveMap({ taskId, events, compact, selected, onPick, showTitle = true }: {
  taskId?: string; events: EzraEvent[]; compact?: boolean;
  selected?: string; onPick?: (nodeId: string) => void; showTitle?: boolean;
}) {
  const { data, error } = useMap(taskId, events);
  const reduce = usePrefersReducedMotion();
  const [tip, setTip] = useState<string | null>(null);

  if (!data) {
    return (
      <div className={`lm ${compact ? "compact" : ""}`}>
        {error ? <p className="error small">{error}</p>
          : <div className="lm-skeleton skeleton" aria-busy="true" aria-label="Loading the live map" />}
      </div>
    );
  }

  const nodes = data.nodes.filter((n) => ANGLE[n.id] !== undefined);
  const anyActive = nodes.some((n) => n.active);
  const pct = Math.max(0, Math.min(100, data.centre.context_pct || 0));
  const circ = 2 * Math.PI * CORE;
  const model = modelName(data.centre.model) || "No model yet";
  const tipNode = nodes.find((n) => n.id === tip);
  const tipPos = tipNode ? pos(ANGLE[tipNode.id], tipNode.kind === "agent" ? R_AGENT : R_TOOL) : null;
  const total = data.totals.input_tokens + data.totals.output_tokens;

  const place = (n: MapNode) => pos(ANGLE[n.id], n.kind === "agent" ? R_AGENT : R_TOOL);
  const line = (n: MapNode) => {
    const p = place(n);
    const a = (ANGLE[n.id] * Math.PI) / 180;
    const r0 = CORE + 7, r1 = Math.hypot(p.x - CX, p.y - CY) - NODE_R[n.kind] - 5;
    return `M${(CX + r0 * Math.cos(a)).toFixed(1)},${(CY + r0 * Math.sin(a)).toFixed(1)} `
      + `L${(CX + r1 * Math.cos(a)).toFixed(1)},${(CY + r1 * Math.sin(a)).toFixed(1)}`;
  };

  return (
    <div className={`lm ${compact ? "compact" : ""}`}>
      {showTitle && (
        <div className="lm-head">
          {data.task_id && data.title
            ? <a className="lm-title clip" href={`#/task/${data.task_id}`}>{taskName(data.title, data.title)}</a>
            : <span className="lm-title clip">{data.task_id ? "Your latest request" : "Nothing yet"}</span>}
          <span className={`status ${anyActive ? "live" : ""}`}><i />{anyActive ? "Working now" : "Quiet"}</span>
        </div>
      )}
      <div className="lm-stage">
        <svg viewBox={`0 0 ${W} ${H}`} className="lm-svg" role="group"
             aria-label={`Live map${data.title ? ` for ${data.title}` : ""}. Ezra in the middle, running on ${model}, `
               + `with its last request using ${pct}% of the context. Agents on the inner ring, tools on the outer ring.`}>
          <circle cx={CX} cy={CY} r={R_AGENT} className="lm-orbit" />
          <circle cx={CX} cy={CY} r={R_TOOL} className="lm-orbit faint" />

          {nodes.map((n) => {
            const d = line(n);
            return (
              <g key={`l-${n.id}`}>
                <path d={d} className={`lm-line ${n.active ? "on" : n.calls ? "used" : ""}`} />
                {n.active && !reduce && (
                  <circle r="3" className="lm-dot">
                    <animateMotion dur="1.4s" repeatCount="indefinite" path={d} />
                  </circle>
                )}
              </g>
            );
          })}

          <g className={`lm-core ${anyActive ? "on" : ""}`}>
            <circle cx={CX} cy={CY} r={CORE} className="lm-core-track" />
            <circle cx={CX} cy={CY} r={CORE} className={`lm-core-fill ${pct > 80 ? "hot" : ""}`}
                    strokeDasharray={`${(pct / 100) * circ} ${circ}`}
                    transform={`rotate(-90 ${CX} ${CY})`} />
            <text x={CX} y={CY - 8} className="lm-core-name">EZRA</text>
            <text x={CX} y={CY + 13} className="lm-core-pct">{data.centre.model ? `${Math.round(pct)}%` : "0%"}</text>
            <text x={CX} y={CY + CORE + 20} className="lm-core-model">{model}</text>
            <title>{`Context: ${data.centre.context_tokens.toLocaleString()} of ${data.centre.context_window.toLocaleString()} tokens on the last request`}</title>
          </g>

          {nodes.map((n) => {
            const p = place(n);
            const r = NODE_R[n.kind];
            const s = (r * 1.05) / 12; // icon scale: 24-unit icons inside the circle
            const pickable = !!onPick && n.kind === "agent";
            const tokens = n.input_tokens + n.output_tokens;
            const onKey = (e: KeyboardEvent<SVGGElement>) => {
              if (pickable && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); onPick?.(n.id); }
              if (e.key === "Escape") setTip(null);
            };
            return (
              <g key={n.id} tabIndex={0} role={pickable ? "button" : "img"} aria-label={nodeSentence(n)}
                 aria-pressed={pickable ? selected === n.id : undefined}
                 className={`lm-node ${n.kind} ${n.active ? "on" : ""} ${n.calls ? "used" : ""} ${selected === n.id ? "sel" : ""} ${pickable ? "pick" : ""}`}
                 onMouseEnter={() => setTip(n.id)} onMouseLeave={() => setTip((t) => (t === n.id ? null : t))}
                 onFocus={() => setTip(n.id)} onBlur={() => setTip((t) => (t === n.id ? null : t))}
                 onClick={pickable ? () => onPick?.(n.id) : undefined} onKeyDown={onKey}>
                <circle cx={p.x} cy={p.y} r={r + 8} className="lm-hit" />
                <circle cx={p.x} cy={p.y} r={r} className="lm-disc" />
                <path d={ICON[n.id]} className="lm-icon"
                      transform={`translate(${(p.x - 12 * s).toFixed(1)} ${(p.y - 12 * s).toFixed(1)}) scale(${s.toFixed(3)})`} />
                <text x={p.x} y={p.y + r + 15} className="lm-label">{n.label}</text>
                {!!n.calls && !compact && (
                  <text x={p.x} y={p.y + r + 29} className="lm-nums">
                    {tokens ? `${n.calls} · ${compactNum(tokens)}` : String(n.calls)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>

        {tipNode && tipPos && (
          <div className={`lm-tip ${tipPos.y < CY - 20 ? "below" : ""}`} role="tooltip"
               style={{ left: `${(tipPos.x / W) * 100}%`, top: `${(tipPos.y / H) * 100}%` }}>
            <strong>{tipNode.label}</strong>
            <span>{tipNode.does}</span>
            {tipNode.calls
              ? <span className="mono">
                  {tipNode.calls} call{tipNode.calls === 1 ? "" : "s"}
                  {tipNode.input_tokens || tipNode.output_tokens
                    ? ` · ${compactNum(tipNode.input_tokens)} in · ${compactNum(tipNode.output_tokens)} out` : ""}
                  {tipNode.cost_usd ? ` · ${usd(tipNode.cost_usd)}` : ""}
                </span>
              : !tipNode.active && <span className="mono muted">Not used yet</span>}
            {tipNode.active && <span className="lm-tip-live">Busy right now</span>}
          </div>
        )}
      </div>

      <p className="lm-foot mono muted">
        {data.task_id
          ? <>{data.totals.calls} model call{data.totals.calls === 1 ? "" : "s"} · {compactNum(total)} tokens · {usd(data.totals.cost_usd)}</>
          : "Ask Ezra something and you'll see who helps here."}
      </p>
    </div>
  );
}
