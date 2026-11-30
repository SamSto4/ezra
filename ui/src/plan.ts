// Date and wording helpers for the Planner. Pure functions: no fetching, no state.
import type { PlanClash, PlanItem } from "./api";

const pad = (n: number) => String(n).padStart(2, "0");

/** A local date as "2026-12-01" (the format the API stores). */
export const isoDay = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

/** "2026-12-01" as a local Date (never parsed as UTC). */
export const localDate = (iso: string) => { const [y, m, d] = iso.split("-").map(Number); return new Date(y, m - 1, d); };

export const addDays = (iso: string, n: number) => { const d = localDate(iso); d.setDate(d.getDate() + n); return isoDay(d); };

/** "16:00:00" -> "16:00" */
export const hm = (t: string | null) => (t ? t.slice(0, 5) : "");

export function dayName(iso: string, today: string): string {
  const diff = Math.round((localDate(iso).getTime() - localDate(today).getTime()) / 86_400_000);
  if (diff === 0) return "Today";
  if (diff === 1) return "Tomorrow";
  return localDate(iso).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}

export function hours(i: Pick<PlanItem, "start" | "end">): string {
  if (!i.start) return "";
  return i.end ? `${hm(i.start)}–${hm(i.end)}` : hm(i.start);
}

/** "Today 16:00", "Tue 1 Dec", or "No date". */
export function when(i: PlanItem, today: string): string {
  if (!i.date) return "No date";
  return [dayName(i.date, today), hours(i)].filter(Boolean).join(" ");
}

/** One plain sentence about a clash, from the point of view of `about` if given. */
export function clashText(c: PlanClash, about?: string): string {
  const window = `${hm(c.start)}–${hm(c.end)}`;
  const assumed = c.assumed_end.length
    ? ` (${[c.first, c.second].filter((x) => c.assumed_end.includes(x.id)).map((x) => x.title).join(" and ")} has no end time, so it counts as an hour)`
    : "";
  const other = about === c.first.id ? c.second : about === c.second.id ? c.first : null;
  return other ? `Overlaps ${other.title}, ${window}${assumed}`
    : `${c.first.title} and ${c.second.title} overlap, ${window}${assumed}`;
}

export function greeting(now = new Date()): string {
  const h = now.getHours();
  return h < 12 ? "Good morning." : h < 18 ? "Good afternoon." : "Good evening.";
}
