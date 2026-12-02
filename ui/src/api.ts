// Thin client for the local Ezra API (src/ezra/api.py). The UI holds no logic of its own.

export type Verdict = "PASS" | "REVISE" | "HOLD" | "ESCALATE";

export interface Status {
  spent_today_usd: number;
  daily_limit_usd: number;
  task_limit_usd: number;
  pending_approvals: number;
  last_event_id: number;
  running: string[];
}

export interface Job {
  task_id: string;
  action: string;
  state: "running" | "finished" | "failed";
  outcome: string | null;
  error: string | null;
}

export interface TaskSummary {
  task_id: string;
  created_at: string;
  status: string;
  description: string;
  title: string | null;
  spend_usd: number;
  verdict: Verdict | null;
  job: Job | null;
}

export interface Criterion {
  id: string;
  text: string;
  severity: string;
  verification: string;
}

export interface Invocation {
  invocation_id: string;
  operation_id: string;
  model_id: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_creation_tokens: number;
  actual_cost_usd: number | null;
  latency_ms: number;
  prompt_version: string;
  context: { label: string; chars: number; sha: string }[];
  response_hash: string | null;
}

export interface TraceRow {
  at: string;
  step: string;
  kind: string;
  detail: string;
  data: Record<string, unknown>;
  invocation: Invocation | null;
}

export interface Review {
  verdict: Verdict;
  matched_rule: number;
  tier: string;
  summary: string;
  criteria_results: { criterion_id: string; status: string; evidence: string }[];
  findings: { severity: string; code: string; message: string }[];
  required_corrections: string[];
}

export interface AgentInfo {
  id: string;
  name: string;
  department: string;
  role: string;
  can: string[];
  cannot: string[];
  operations: { operation: string; model: string; effort: string; calls: number;
                cost_usd: number; latency_ms: number; prompt_versions: string[] }[];
  calls: number;
  cost_usd: number;
  cache_share: number;
  last_at: string | null;
  tasks: number;
  verdicts?: Record<string, number>;
  tier1_only?: number;
  plans?: number;
  adjudications?: number;
  runs?: number;
  revisions?: number;
  routed?: number;
  lessons_active?: number;
  lessons_total?: number;
  learned_from?: number;
  memory?: string;
}

export interface BoardRow {
  task_id: string;
  title: string | null;
  description: string;
  task_status: string;
  verdict: string | null;
  state: "working" | "done" | "needs_attention" | "waiting" | "not_needed";
  cost_usd: number;
  model: string | null;
  last_kind: string | null;
  last_data: Record<string, unknown>;
  last_detail: string | null;
  last_at: string | null;
}

export interface Lesson {
  lesson_id: string;
  operation: string;
  project: string | null;
  kind: "strategy" | "pitfall" | "check";
  trigger: string;
  text: string;
  evidence: string[];
  source: string;
  status: "active" | "retired";
  helpful: number;
  harmful: number;
  uses: number;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface SystemInfo {
  routing_version: string;
  routing: { operation: string; model: string; effort: string; agent: string | null }[];
  limits: Record<string, number>;
  prices: Record<string, { input: number; output: number; cache_read: number; cache_write: number }>;
  verdict_rules: { rule: number; verdict: string; when: string }[];
  decisions: { id: string; title: string; status: string }[];
  cache_saved_usd: number;
  config_dir: string;
}

export interface Approval {
  approval_id: string;
  task_id: string | null;
  kind: string;
  status: string;
  summary: string;
  created_at: string;
}

export interface TaskDetail {
  task: { task_id: string; description: string; acceptance_criteria: Criterion[];
          constraints: string[]; budget: { task_limit_usd: number } };
  status: string;
  title: string | null;
  verdict: Verdict | null;
  spend_usd: number;
  calls: number;
  rows: TraceRow[];
  totals: { operation: string; calls: number; input_tokens: number; output_tokens: number;
            cache_read_tokens: number; cache_creation_tokens: number; cost_usd: number;
            latency_ms: number }[];
  reviews: Review[];
  approvals: Approval[];
  job: Job | null;
}

export interface AskResult {
  route: "direct" | "code" | "unsupported" | "memory";
  answer: string | null;
  unsupported_reason: string | null;
  title: string | null;
  task: { task_id: string; description: string; acceptance_criteria: Criterion[] } | null;
  remembered?: MemoryFact[];
  forgotten?: string[];
  request_id?: string;
  cost_usd: number;
}

export type PlanKind = "event" | "task" | "reminder";

export interface PlanItem {
  id: string;
  kind: PlanKind;
  title: string;
  date: string | null;   // "2026-12-01", local
  start: string | null;  // "16:00:00", local
  end: string | null;
  done: boolean;
  source: "you" | "ezra" | "clicker" | "google"; // google: read from Google Calendar, read-only
  note: string;
  note_id?: string | null; // the Studio note it came from
  created_at: string;
  updated_at: string;
}

export interface PlanClash {
  first: PlanItem;
  second: PlanItem;
  date: string;
  start: string;  // the overlap window
  end: string;
  assumed_end: string[];  // ids of items whose end was assumed (no end time given)
}

export interface CalendarStatus { connected: boolean; error: string; count: number }

export interface PlanSaved { item: PlanItem; clashes: PlanClash[] }

export interface Note {
  id: string;
  title: string;
  text: string;
  source: "you" | "ezra" | "clicker";
  summary?: string;      // Ezra's short version, made when asked
  summary_of?: string;
  dismissed?: string[];
  created_at: string;
  updated_at: string;
}

/** What the notes list shows for one note (src/ezra/planner/notes.py). */
export interface NoteBrief {
  id: string;
  preview: string;
  summary: string;   // "" unless made and still up to date
  in_plan: number;
  to_add: number;
  conflicts: number;
}

export interface NoteInsights extends NoteBrief {
  summary_stale: boolean;
  found: { key: string; line: string; item: PlanItem; linked: PlanItem | null }[];
  moves: { key: string; line: string; wanted: PlanItem; item: PlanItem }[];
  clashes: ({ key: string } & PlanClash)[];
  related: { id: string; title: string; preview: string; shared: string[] }[];
}

/** "Found in your notes", for the Planner. */
export type NoteSuggestion =
  | { kind: "add"; note_id: string; note_title: string; key: string; line: string; item: PlanItem }
  | { kind: "move"; note_id: string; note_title: string; key: string; line: string; wanted: PlanItem; item: PlanItem };

/** One picture sent with a request: base64 without the data: prefix. */
export interface AskImage {
  base64: string;
  media_type: "image/png" | "image/jpeg" | "image/webp" | "image/gif";
}

/** A fact the user asked Ezra to remember (src/ezra/memory.py). */
export interface MemoryFact {
  memory_id: string;
  text: string;
  source: string;
  active: number; // 1 or 0
  version: number;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
}

export interface MemoryView {
  facts: MemoryFact[];
  in_context: string[];
  block_chars: number;
  max_block_chars: number;
  lessons_active: number;
}

export interface MemoryHistoryRow {
  version: number;
  action: "saved" | "edited" | "forgotten" | string;
  text: string;
  source: string;
  created_at: string;
}

/** The live map (src/ezra/agent_map.py). */
export interface MapNode {
  id: string;
  kind: "agent" | "tool";
  label: string;
  does: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
  active: boolean;
  last_at: string | null;
}

export interface MapData {
  task_id: string | null;
  title: string | null;
  centre: { model: string | null; context_tokens: number; context_window: number; context_pct: number };
  nodes: MapNode[];
  totals: { calls: number; input_tokens: number; output_tokens: number; cost_usd: number };
  last_event_id: number;
}

export interface EzraEvent {
  id: number;
  task_id: string | null;
  at: string;
  kind: string;
  data: Record<string, unknown>;
}

async function call<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    // Required on every write: other websites can't send it (see api.py).
    headers: { "Content-Type": "application/json", "X-Ezra-Client": "ui", ...init?.headers },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = body.detail;
    throw new Error(typeof d === "string" ? d : d?.hold?.summary ?? `HTTP ${res.status}`);
  }
  return body as T;
}

const post = <T>(path: string, body?: unknown) =>
  call<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });

export const api = {
  status: () => call<Status>("/api/status"),
  tasks: () => call<TaskSummary[]>("/api/tasks"),
  task: (id: string) => call<TaskDetail>(`/api/tasks/${id}`),
  text: (sha: string) => call<{ text: string }>(`/api/texts/${sha}`),
  approvals: () => call<Approval[]>("/api/approvals"),
  agents: () => call<AgentInfo[]>("/api/agents"),
  board: () => call<Record<string, BoardRow[]>>("/api/agents/board"),
  system: () => call<SystemInfo>("/api/system"),
  diff: (id: string) => call<{ branch: string; diff: string; truncated?: boolean; note?: string }>(`/api/tasks/${id}/diff`),
  ask: (request: string, images: AskImage[] = []) =>
    post<AskResult>("/api/ask", images.length ? { request, images } : { request }),
  map: (taskId?: string | null) =>
    call<MapData>(taskId ? `/api/map?task_id=${encodeURIComponent(taskId)}` : "/api/map"),
  memory: () => call<MemoryView>("/api/memory"),
  memoryHistory: (id: string) => call<MemoryHistoryRow[]>(`/api/memory/${encodeURIComponent(id)}/history`),
  remember: (text: string) => post<MemoryFact>("/api/memory", { text }),
  editMemory: (id: string, text: string) => post<MemoryFact>(`/api/memory/${encodeURIComponent(id)}`, { text }),
  forgetMemory: (id: string) => post<{ forgotten: string }>(`/api/memory/${encodeURIComponent(id)}/forget`),
  run: (id: string, cap?: number, memory?: string) =>
    post<Job>(`/api/tasks/${id}/run`, cap || memory ? { task_budget_usd: cap ?? null, memory: memory ?? null } : undefined),
  learn: (id: string) => post<Job>(`/api/tasks/${id}/learn`),
  lessons: () => call<Lesson[]>("/api/lessons"),
  retireLesson: (id: string) => post<Lesson>(`/api/lessons/${id}/retire`),
  resume: (id: string) => post<Job>(`/api/tasks/${id}/resume`),
  review: (id: string) => post<Job>(`/api/tasks/${id}/review`),
  abandon: (id: string) => post<unknown>(`/api/tasks/${id}/abandon`),
  plan: (start: string, days: number) =>
    call<{ items: PlanItem[]; clashes: PlanClash[]; calendar?: CalendarStatus }>(`/api/plan?start=${start}&days=${days}`),
  planClashes: () => call<PlanClash[]>("/api/plan/clashes"),
  notes: () => call<Note[]>("/api/notes"),
  noteAdd: (text: string, title = "") => post<Note>("/api/notes", { text, title }),
  noteUpdate: (id: string, changes: { title?: string; text?: string }) =>
    call<Note>(`/api/notes/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),
  noteBriefs: () => call<NoteBrief[]>("/api/notes/brief"),
  noteInsights: (id: string) => call<NoteInsights>(`/api/notes/${id}/insights`),
  noteToPlan: (id: string, key: string) => post<PlanSaved>(`/api/notes/${id}/plan`, { key }),
  noteMovesPlan: (id: string, key: string) => post<PlanSaved>(`/api/notes/${id}/move`, { key }),
  noteDismiss: (id: string, key: string) => post<Note>(`/api/notes/${id}/dismiss`, { key }),
  noteSummarize: (id: string) => post<{ note: Note; cost_usd: number }>(`/api/notes/${id}/summarize`),
  planFromNotes: () => call<NoteSuggestion[]>("/api/plan/from-notes"),
  noteRemove: (id: string) => call<{ removed: Note }>(`/api/notes/${id}`, { method: "DELETE" }),
  planAdd: (body: { text: string } | Partial<PlanItem>) => post<PlanSaved>("/api/plan", body),
  planUpdate: (id: string, changes: Partial<PlanItem>) =>
    call<PlanSaved>(`/api/plan/${id}`, { method: "PATCH", body: JSON.stringify(changes) }),
  planRemove: (id: string) => call<{ removed: PlanItem }>(`/api/plan/${id}`, { method: "DELETE" }),
  answer: (approvalId: string, approved: boolean, extendUsd?: number) =>
    post<Job>(`/api/approvals/${approvalId}`, { approved, extend_usd: extendUsd ?? null }),
};

/** Live events from the server (SSE). Returns a function that closes the stream. */
export function subscribe(onEvent: (e: EzraEvent) => void, after = 0): () => void {
  const src = new EventSource(`/api/events/stream?after=${after}`);
  src.onmessage = (m) => onEvent(JSON.parse(m.data));
  return () => src.close();
}

export const usd = (n: number | null | undefined, digits = 4) =>
  n == null ? "—" : `$${n.toFixed(digits)}`;
