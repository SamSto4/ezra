import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api, subscribe, type EzraEvent, type Status, type SystemInfo, type TaskSummary } from "./api";
import { Sidebar } from "./components/Sidebar";
import { TopNav } from "./components/TopNav";
import { Home } from "./views/Home";
import { TaskView } from "./views/TaskView";
import { TasksView } from "./views/TasksView";
import { ApprovalsView } from "./views/ApprovalsView";
import { AgentsView } from "./views/AgentsView";
import { SystemView } from "./views/SystemView";
import { LessonsView } from "./views/LessonsView";
import { StudioView } from "./views/StudioView";
import { MemoryView } from "./views/MemoryView";
import { ActivityPanel } from "./components/ActivityPanel";

// Two spaces in one app. "Notes & Planner" (plan, notes) is where Ezra Studio opens;
// "Agents" holds the coding agents' views, unchanged in behaviour.
export type Route =
  | { view: "plan" }
  | { view: "notes"; id?: string }
  | { view: "overview" }
  | { view: "tasks" }
  | { view: "approvals" }
  | { view: "agents" }
  | { view: "system" }
  | { view: "lessons" }
  | { view: "memory" }
  | { view: "task"; id: string };

export type Space = "studio" | "agents";
export const spaceOf = (r: Route): Space => (r.view === "plan" || r.view === "notes" ? "studio" : "agents");

const SIMPLE = ["plan", "notes", "overview", "tasks", "approvals", "agents", "system", "lessons", "memory"] as const;

export function parseHash(hash = window.location.hash): Route {
  const h = hash.replace(/^#\/?/, "");
  if (h.startsWith("task/")) return { view: "task", id: h.slice(5) };
  if (h.startsWith("notes/")) return { view: "notes", id: decodeURIComponent(h.slice(6)) };
  // "#/home" is what the Mac launcher opens: it lands on Notes & Planner.
  return (SIMPLE as readonly string[]).includes(h) ? { view: h as (typeof SIMPLE)[number] } : { view: "plan" };
}

export function go(route: Route) {
  window.location.hash = route.view === "task" ? `/task/${route.id}`
    : route.view === "notes" && route.id ? `/notes/${route.id}` : `/${route.view}`;
}

export default function App() {
  const [route, setRoute] = useState<Route>(() => parseHash());
  const [status, setStatus] = useState<Status | null>(null);
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [events, setEvents] = useState<EzraEvent[]>([]);
  const [tick, setTick] = useState(0); // bumps on every live event: views refetch
  const [online, setOnline] = useState(true);
  const [system, setSystem] = useState<SystemInfo | null>(null);
  const timer = useRef<number | undefined>(undefined);
  const space = spaceOf(route);

  useEffect(() => {
    // Crossfade between views (View Transitions API), instant where unsupported.
    const onHash = () => {
      const next = parseHash();
      const doc = document as Document & { startViewTransition?: (cb: () => void) => unknown };
      const reduce = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (doc.startViewTransition && !reduce) doc.startViewTransition(() => flushSync(() => setRoute(next)));
      else setRoute(next);
      document.querySelector(".main")?.scrollTo({ top: 0 });
      window.scrollTo({ top: 0 });
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const refresh = useCallback(async () => {
    try {
      const [s, t] = await Promise.all([api.status(), api.tasks()]);
      setStatus(s);
      setTasks(t);
      setOnline(true);
    } catch {
      setOnline(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh, tick]);
  useEffect(() => { api.system().then(setSystem).catch(() => undefined); }, [tick]);

  // One live stream for the whole app. Bursts of events are batched into one refetch.
  useEffect(() => {
    let close: (() => void) | undefined;
    api.status().then((s) => {
      close = subscribe((e) => {
        setEvents((prev) => [...prev.slice(-199), e]);
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => setTick((n) => n + 1), 250);
      }, s.last_event_id);
    }).catch(() => setOnline(false));
    return () => close?.();
  }, []);

  // Jobs started from the UI finish without an event when they fail early; poll gently
  // while anything runs so the page never looks stuck.
  useEffect(() => {
    if (!status?.running.length) return;
    const id = window.setInterval(() => setTick((n) => n + 1), 3000);
    return () => window.clearInterval(id);
  }, [status?.running.length]);

  const bump = () => setTick((n) => n + 1);

  return (
    <div className={`app space-${space} ${route.view === "notes" ? "notes-mode" : ""}`}>
      <a className="skip" href="#content">Skip to content</a>
      <TopNav space={space} status={status} online={online} />
      {space === "studio" ? (
        <main className="studio" id="content">
          <StudioView tab={route.view === "notes" ? "notes" : "plan"} tick={tick}
                      noteId={route.view === "notes" ? route.id : undefined} />
        </main>
      ) : (
        <div className={`shell ${route.view === "agents" ? "wide" : ""}`}>
          <Sidebar route={route} status={status} online={online} />
          <main className="main" id="content"><div className="main-inner">
            {route.view === "overview" && <Home tasks={tasks} onChange={bump} tick={tick} events={events}
                                                 cacheSaved={system?.cache_saved_usd ?? null} />}
            {route.view === "tasks" && <TasksView tasks={tasks} />}
            {route.view === "agents" && <AgentsView tick={tick} events={events} onChange={bump} />}
            {route.view === "system" && <SystemView system={system} status={status} />}
            {route.view === "lessons" && <LessonsView tick={tick} onChange={bump} />}
            {route.view === "memory" && <MemoryView tick={tick} onChange={bump} />}
            {route.view === "approvals" && <ApprovalsView tick={tick} onChange={bump} />}
            {route.view === "task" && <TaskView id={route.id} tick={tick} onChange={bump} system={system} events={events} />}
          </div></main>
          <aside className="rail" hidden={route.view === "agents"}>
            <ActivityPanel events={events} tasks={tasks} />
          </aside>
        </div>
      )}
    </div>
  );
}
