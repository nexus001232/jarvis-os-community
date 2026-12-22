export type Task = { id: string; title: string; created_at: string; due_at: string | null; completed_at: string | null };
export type JobState = "queued" | "running" | "completed" | "failed" | "canceled";
export type Job = {
  id: string;
  kind: "reminder" | "morning_briefing";
  state: JobState;
  scheduled_at: string;
  attempts: number;
  last_error: string | null;
};
export type Reminder = Job & { text: string };
export type Briefing = { local_time: string | null; next_at: string | null };
export type Health = { database: "reachable" | "unavailable"; last_successful_job_at: string | null };
export type ExecutionMode = "actual" | "simulated";
export type ExecutionRecord = {
  task_id: string;
  objective: string;
  status: "Accepted" | "Returned" | "Rejected" | "Blocked" | "Pending" | "Failed" | "Historical";
  approval_state: "approved" | "pending_review" | "rejected" | "blocked" | "pending_reconciliation" | "failed" | "historical_ineligible";
  execution_mode: ExecutionMode;
  child_thread_id: string | null;
  provider: string | null;
  model: string | null;
  artifact_path: string | null;
  artifact_sha256: string | null;
  artifact_verified: boolean | null;
  shared_sandbox: boolean | null;
  reviews_count: number;
  delivery_problem: string;
  started_at: string | null;
  finished_at: string | null;
};
export type ExecutionInventory = {
  execution_mode: ExecutionMode;
  live_dispatch_enabled: boolean;
  trust_anchor_present: boolean;
  source_label: string;
  records: ExecutionRecord[];
};

export type Reads = {
  session: { authenticated: boolean; synthetic?: boolean };
  tasks: Task[];
  reminders: Reminder[];
  jobs: Job[];
  briefing: Briefing;
  health: Health;
  executions: ExecutionInventory;
};
type Writes = {
  "session/login": { key: string };
  "session/logout": Record<string, never>;
  tasks: { title: string; due_at: string | null };
  "tasks/complete": { id: string };
  "tasks/reschedule": { id: string; due_at: string };
  reminders: { text: string; scheduled_at: string };
  "reminders/cancel": { id: string };
  briefing: { value: string };
};
type WriteResults = {
  "session/login": Reads["session"];
  "session/logout": Reads["session"];
  tasks: Task;
  "tasks/complete": Task;
  "tasks/reschedule": Task;
  reminders: Reminder;
  "reminders/cancel": { canceled: boolean };
  briefing: Briefing;
};

export class RequestError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(route: string, body?: object): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/${route}`, {
      credentials: "same-origin", cache: "no-store",
      ...(body && {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      }),
    });
  } catch {
    throw new RequestError(503, "The dashboard could not reach the API.");
  }
  const result = await response.json().catch(() => null);
  if (!response.ok || result === null) {
    throw new RequestError(response.status, typeof result?.error === "string"
      ? result.error : "The API returned an unexpected response.");
  }
  return result;
}

export function read<K extends keyof Reads>(route: K): Promise<Reads[K]> {
  return request(route);
}

export function write<K extends keyof Writes>(route: K, body: Writes[K]): Promise<WriteResults[K]> {
  return request(route, body);
}
