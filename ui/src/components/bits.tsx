import { useRef, type CSSProperties, type ReactNode } from "react";
import type { Verdict } from "../api";

/** Ezra's app icon: a serif "e" on yellow with hand-drawn corners (Ezra Design Board). */
export function Star({ size = 28 }: { size?: number }) {
  return <span className="app-mark" style={{ "--mark": `${size}px` } as CSSProperties} aria-hidden>e</span>;
}

/** The lowercase "ezra" wordmark. */
export function Wordmark() {
  return <span className="wordmark">ezra</span>;
}

const VERDICT_WORD: Record<string, string> = {
  PASS: "Approved", REVISE: "Sent back", HOLD: "Paused", ESCALATE: "Needs you",
};
const VERDICT_CLASS: Record<string, string> = { PASS: "ok", REVISE: "warn", HOLD: "warn", ESCALATE: "bad" };

export function VerdictBadge({ verdict }: { verdict: Verdict | string | null }) {
  if (!verdict) return <span className="badge">Not reviewed</span>;
  return <span className={`badge ${VERDICT_CLASS[verdict] ?? ""}`} title={`Guardian's verdict: ${verdict}`}>
    {VERDICT_WORD[verdict] ?? verdict}</span>;
}

const STATUS_WORD: Record<string, string> = {
  created: "Ready to start", running: "Working", in_review: "Waiting for review",
  held: "Waiting on you", done: "Done", escalated: "Needs you", failed: "Stopped",
};
const STATUS_CLASS: Record<string, string> = {
  done: "ok", running: "live", held: "warn", in_review: "live", escalated: "bad", failed: "bad",
  created: "",
};

export function StatusDot({ status }: { status: string }) {
  return (
    <span className={`status ${STATUS_CLASS[status] ?? ""}`}>
      <i />{STATUS_WORD[status] ?? status}
    </span>
  );
}

export function Eyebrow({ children, dot }: { children: ReactNode; dot?: string }) {
  return <span className="eyebrow" style={dot ? ({ "--dot": dot } as CSSProperties) : undefined}>{children}</span>;
}

export function Meter({ value, max, label, right }:
  { value: number; max: number; label: ReactNode; right?: ReactNode }) {
  const share = Math.max(0, Math.min(1, value / max));
  return (
    <div className="meter">
      <div className="meter-label"><span>{label}</span>{right}</div>
      <div className="meter-track" role="meter" aria-valuemin={0} aria-valuemax={max} aria-valuenow={value}>
        <div className={`meter-fill ${share > 0.8 ? "hot" : ""}`} style={{ transform: `scaleX(${share})` }} />
      </div>
    </div>
  );
}

export function Panel({ title, eyebrow, right, children, className = "", id, flat, style, body = true }: {
  title?: ReactNode; eyebrow?: ReactNode; right?: ReactNode; children: ReactNode; className?: string;
  id?: string; flat?: boolean; style?: CSSProperties; body?: boolean;
}) {
  return (
    <section id={id} className={`panel ${className}`} style={style}>
      {(title || right || eyebrow) && (
        <header className={`panel-head ${flat ? "flat" : ""}`}>
          <div>
            {eyebrow && <div style={{ marginBottom: title ? 8 : 0 }}>{eyebrow}</div>}
            {title && <h3 className="section-title">{title}</h3>}
          </div>
          {right}
        </header>
      )}
      {body ? <div className="panel-body">{children}</div> : children}
    </section>
  );
}

export const ago = (iso: string) => {
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
};

export const clock = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23" });

/** Remembers which keys were already on screen, so only genuinely new rows animate in
 *  (never on every refresh, and never on first load). */
export function useFresh() {
  const seen = useRef<Set<string> | null>(null);
  return (keys: string[]) => {
    const first = seen.current === null;
    const prev = seen.current ?? new Set<string>();
    const fresh = new Set(first ? [] : keys.filter((k) => !prev.has(k)));
    seen.current = new Set(keys);
    return fresh;
  };
}
