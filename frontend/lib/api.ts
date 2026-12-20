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

export type Reads = {
  session: { authenticated: boolean; synthetic?: boolean };
  tasks: Task[];
  reminders: Reminder[];
  jobs: Job[];
  briefing: Briefing;
  health: Health;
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
