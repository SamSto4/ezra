import type { Space } from "../App";
import type { Status } from "../api";
import { Wordmark } from "./bits";

const TABS: { space: Space; label: string; href: string }[] = [
  { space: "studio", label: "Notes & Planner", href: "#/plan" },
  { space: "agents", label: "Agents", href: "#/overview" },
];

// The one bar across the top: wordmark, the two spaces, and a quiet status dot.
export function TopNav({ space, status, online }: { space: Space; status: Status | null; online: boolean }) {
  const busy = status?.running.length ?? 0;
  const waiting = status?.pending_approvals ?? 0;
  const state = !online ? "Offline" : busy ? `Working on ${busy}` : "Ready";
  return (
    <header className="topnav">
      <a className="topnav-brand" href="#/plan" aria-label="Ezra, Notes & Planner"><Wordmark /></a>
      <nav className="tabs" aria-label="Spaces">
        {TABS.map((t) => (
          <a key={t.space} href={t.href} className={`tab ${space === t.space ? "on" : ""}`}
             aria-current={space === t.space ? "page" : undefined}>
            {t.label}
            {t.space === "agents" && waiting > 0 && (
              <span className="tab-count" aria-label={`${waiting} waiting for you`}>{waiting}</span>
            )}
          </a>
        ))}
      </nav>
      <span className={`topnav-status ${!online ? "bad" : busy ? "live" : "ok"}`} role="status" title={state}>
        <i aria-hidden /> <span className="topnav-status-text">{state}</span>
      </span>
    </header>
  );
}
