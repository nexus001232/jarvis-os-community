"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { read, RequestError, write } from "../lib/api";
import type { Briefing, ExecutionInventory, Job, Reads, Reminder, Task } from "../lib/api";
import { displayTime, jobStatus, matchesSearch, taipeiInput, taipeiTimestamp } from "../lib/presentation";

const sections = ["Overview", "Tasks", "Reminders", "Jobs", "Briefings", "Executions"] as const;
type Section = typeof sections[number];
const resources = ["tasks", "reminders", "jobs", "briefing", "health", "executions"] as const;
type Resource = typeof resources[number];
type Data = Pick<Reads, Resource>;
type Failures = Partial<Record<Resource, string>>;
type Editor = { kind: "task" | "reminder" } | { kind: "reschedule" | "complete"; task: Task }
  | { kind: "cancel"; reminder: Reminder };

const labels: Record<string, string> = {
  open: "Open", queued: "Queued", running: "Running", completed: "Completed",
  canceled: "Canceled", failed: "Failed", delivery_uncertain: "Delivery uncertain", enabled: "Enabled",
  disabled: "Disabled",
  accepted: "Accepted", returned: "Returned", rejected: "Rejected", blocked: "Blocked",
  pending: "Pending", historical: "Historical",
};
const approvalLabels: Record<string, string> = {
  approved: "Approved",
  pending_review: "Pending review",
  rejected: "Rejected",
  blocked: "Blocked",
  pending_reconciliation: "Pending reconciliation",
  failed: "Failed",
  historical_ineligible: "Historical (ineligible)",
};
const failureText: Record<string, string> = {
  lease_expired: "The worker lease expired.",
  handler_error: "Job preparation failed.",
  execution_timeout: "The execution deadline passed.",
  invalid_payload: "The stored job payload was invalid.",
  briefing_expired: "The scheduled briefing day passed.",
  delivery_rejected: "The delivery provider rejected the message.",
  delivery_uncertain: "Delivery could not be confirmed. Check Telegram before resending.",
  rate_limited: "The delivery provider rate-limited the request.",
};
const copy: Record<Section, string> = {
  Overview: "Task workload, upcoming reminders, and background activity.",
  Tasks: "Manage your task list and deadlines.",
  Reminders: "Schedule and manage reminders delivered to your private Telegram chat.",
  Jobs: "Review recent worker executions and delivery outcomes.",
  Briefings: "Configure your daily task summary in Asia/Taipei.",
  Executions: "Read-only audit of bridge execution receipts, review states, and artifact integrity.",
};

function message(error: unknown) {
  return error instanceof RequestError ? error.message : "The request could not be completed.";
}

function Badge({ state }: { state: string }) {
  return <span className={`badge state-${state}`}><i aria-hidden="true" />{labels[state]}</span>;
}

function Stamp({ value }: { value: string | null }) {
  return value ? <time dateTime={value}>{displayTime(value)}</time> : <span className="muted">—</span>;
}

function Panel({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return <section className="panel"><div className="panel-head"><h2>{title}</h2>{aside}</div>{children}</section>;
}

function ResourceView({ value, error, children }: { value: unknown; error?: string; children: ReactNode }) {
  if (error) return <p className="notice danger" role="alert">{error}</p>;
  if (value === undefined) return <p className="empty" role="status">Loading…</p>;
  return children;
}

function Modal({ title, onClose, onSubmit, busy, error, action, destructive, children }: {
  title: string; onClose: () => void; onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  busy: boolean; error: string; action: string; destructive?: boolean; children: ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    const opener = document.activeElement;
    element?.showModal();
    return () => {
      element?.close();
      // Check focus after React removes the dialog and any changed table rows.
      queueMicrotask(() => {
        if (element?.isConnected || document.activeElement !== document.body) return;
        const target = opener instanceof HTMLElement && opener !== document.body && opener.isConnected
          ? opener : document.getElementById("main");
        target?.focus();
      });
    };
  }, []);
  useEffect(() => {
    if (!error || busy) return;
    const target = dialog.current?.querySelector<HTMLElement>("input, textarea")
      ?? dialog.current?.querySelector<HTMLElement>("button[type=submit]");
    target?.focus();
  }, [busy, error]);
  return <dialog ref={dialog} aria-labelledby="dialog-title"
    onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}>
    <form onSubmit={onSubmit}>
      <h2 id="dialog-title">{title}</h2>
      <fieldset disabled={busy}>{children}</fieldset>
      {error && <p className="notice danger" role="alert">{error}</p>}
      <div className="actions">
        <button type="button" onClick={onClose} disabled={busy}>Back</button>
        <button type="submit" className={destructive ? "destructive" : "primary"} disabled={busy}>
          {busy ? "Saving…" : action}
        </button>
      </div>
    </form>
  </dialog>;
}

function TaskTable({ tasks, edit }: { tasks: Task[]; edit: (editor: Editor) => void }) {
  if (!tasks.length) return <p className="empty">No tasks match this view.</p>;
  return <table><thead><tr><th scope="col">Task</th><th scope="col">Status</th><th scope="col">Due · Taipei</th>
    <th scope="col">Actions</th></tr></thead><tbody>
    {tasks.map((task) => <tr key={task.id}>
      <td data-label="Task" className="record-name">{task.title}</td>
      <td data-label="Status"><Badge state={task.completed_at ? "completed" : "open"} /></td>
      <td data-label="Due"><Stamp value={task.due_at} /></td>
      <td data-label="Actions">{task.completed_at ? <span className="muted">—</span> :
        <div className="row-actions">
          <button aria-label={`Complete ${task.title}`} onClick={() => edit({ kind: "complete", task })}>Complete</button>
          <button aria-label={`Reschedule ${task.title}`} onClick={() => edit({ kind: "reschedule", task })}>Reschedule</button>
        </div>}</td>
    </tr>)}
  </tbody></table>;
}

function ReminderTable({ reminders, edit }: { reminders: Reminder[]; edit?: (editor: Editor) => void }) {
  if (!reminders.length) return <p className="empty">No upcoming reminders match this view.</p>;
  return <table><thead><tr><th scope="col">Reminder</th><th scope="col">Status</th><th scope="col">Scheduled · Taipei</th>
    {edit && <th scope="col">Actions</th>}</tr></thead><tbody>
    {reminders.map((reminder) => <tr key={reminder.id}>
      <td data-label="Reminder" className="record-name">{reminder.text}</td>
      <td data-label="Status"><Badge state={jobStatus(reminder)} /></td>
      <td data-label="Scheduled"><Stamp value={reminder.scheduled_at} /></td>
      {edit && <td data-label="Actions">{reminder.state === "queued" ?
        <button aria-label={`Cancel reminder: ${reminder.text}`} onClick={() => edit({ kind: "cancel", reminder })}>Cancel reminder</button>
        : <span className="muted">—</span>}</td>}
    </tr>)}
  </tbody></table>;
}

function JobTimeline({ jobs, demo }: { jobs: Job[]; demo: boolean }) {
  if (!jobs.length) return <p className="empty">No jobs match this view.</p>;
  return <ol className="timeline">
    {jobs.map((job) => <li key={job.id}>
      <div className="job-line"><strong>{job.kind === "reminder" ? "Reminder" : "Morning briefing"}</strong>
        <Badge state={jobStatus(job)} /></div>
      <div className="job-meta"><span>Scheduled <Stamp value={job.scheduled_at} /></span>
        <span>{job.attempts} {job.attempts === 1 ? "attempt" : "attempts"}</span>
        <code title={job.id}>{job.id.slice(0, 8)}</code></div>
      {job.last_error && <p className="job-error">{demo && job.last_error === "delivery_uncertain" ? "Delivery could not be confirmed in this simulation." : failureText[job.last_error] ?? "The worker reported an error."}</p>}
    </li>)}
  </ol>;
}

function artifactIntegrity(verified: boolean | null, artifactPath: string | null) {
  if (verified === true) return { state: "completed", text: "Verified" };
  if (verified === false) return { state: "failed", text: "Mismatch" };
  if (artifactPath) return { state: "queued", text: "Missing" };
  return null;
}

function ExecutionView({ inventory }: { inventory: ExecutionInventory }) {
  const isSimulated = inventory.execution_mode === "simulated";
  const banner = isSimulated
    ? "Simulated execution records · Fictional data · No live dispatch"
    : inventory.trust_anchor_present
      ? "Actual execution records · Trust anchor present · Read-only view"
      : "Actual execution records · Read-only · Live dispatch disabled (operator trust anchor required)";
  return <>
    <p className={`notice ${isSimulated ? "warning" : "info"}`} role="status">{banner}</p>
    {!inventory.records.length ? <p className="empty">No execution records found in {inventory.source_label}.</p> :
      <table><thead><tr>
        <th scope="col">Task</th>
        <th scope="col">Mode</th>
        <th scope="col">Status</th>
        <th scope="col">Approval</th>
        <th scope="col">Artifact</th>
        <th scope="col">Child thread</th>
      </tr></thead><tbody>
        {inventory.records.map((record) => {
          const integrity = artifactIntegrity(record.artifact_verified, record.artifact_path);
          return <tr key={record.task_id}>
            <td data-label="Task" className="record-name">
              <div><code>{record.task_id}</code>{record.objective ? ` · ${record.objective}` : ""}</div>
              {record.delivery_problem && <div className="exec-note">{record.delivery_problem}</div>}
            </td>
            <td data-label="Mode">
              <span className={`badge mode-${record.execution_mode}`}>
                <i aria-hidden="true" />{record.execution_mode === "actual" ? "Actual" : "Simulated"}
              </span>
            </td>
            <td data-label="Status"><Badge state={record.status.toLowerCase()} /></td>
            <td data-label="Approval">{approvalLabels[record.approval_state] ?? record.approval_state}</td>
            <td data-label="Artifact">
              {integrity ? <span className={`badge state-${integrity.state}`}><i aria-hidden="true" />{integrity.text}</span>
                : <span className="muted">—</span>}
            </td>
            <td data-label="Child thread">
              {record.child_thread_id ? <code className="exec-thread">{record.child_thread_id}</code> : <span className="muted">—</span>}
            </td>
          </tr>;
        })}
      </tbody></table>}
  </>;
}

function signOutError(error: unknown) {
  return error instanceof RequestError && error.status === 401;
}

export function Dashboard() {
  const [session, setSession] = useState<"checking" | "signed-out" | "active">("checking");
  const [section, setSection] = useState<Section>("Overview");
  const [data, setData] = useState<Partial<Data>>({});
  const [failures, setFailures] = useState<Failures>({});
  const [loading, setLoading] = useState(false);
  const [authError, setAuthError] = useState("");
  const [busy, setBusy] = useState(false);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [formError, setFormError] = useState("");
  const [feedback, setFeedback] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [demo, setDemo] = useState(false);
  const revision = useRef(0);

  const clearSession = useCallback(() => {
    revision.current++;
    setSession("signed-out");
    setData({});
    setFailures({});
    setLoading(false);
    setEditor(null);
    setFeedback("");
    setFormError("");
    setSearch("");
    setFilter("all");
    setSection("Overview");
  }, []);

  const refresh = useCallback(async () => {
    const request = ++revision.current;
    setLoading(true);
    const results = await Promise.allSettled(resources.map((resource) => read(resource)));
    if (revision.current !== request) return;
    if (results.some((result) => result.status === "rejected" && signOutError(result.reason))) {
      clearSession();
      setAuthError("Your session ended. Sign in again.");
      return;
    }
    const values: Partial<Data> = {};
    const errors: Failures = {};
    results.forEach((result, index) => {
      const resource = resources[index];
      if (result.status === "fulfilled") Object.assign(values, { [resource]: result.value });
      else errors[resource] = message(result.reason);
    });
    setData(values);
    setFailures(errors);
    setLoading(false);
  }, [clearSession]);

  useEffect(() => {
    let alive = true;
    read("session").then(info => {
      if (!alive) return;
      setDemo(info.synthetic === true);
      setSession("active");
      void refresh();
    }, (error) => {
      if (!alive) return;
      setSession("signed-out");
      if (!signOutError(error)) setAuthError(message(error));
    });
    return () => { alive = false; };
  }, [refresh]);

  useEffect(() => {
    if (session !== "active") return;
    const channel = new BroadcastChannel("jarvis-session");
    channel.onmessage = clearSession;
    function checkSession() {
      const current = revision.current;
      void read("session").catch((error) => {
        if (current === revision.current && signOutError(error)) clearSession();
      });
    }
    window.addEventListener("focus", checkSession);
    return () => {
      channel.close();
      window.removeEventListener("focus", checkSession);
    };
  }, [session, clearSession]);

  function notifyLogout() {
    const channel = new BroadcastChannel("jarvis-session");
    channel.postMessage("logout");
    channel.close();
  }

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const key = String(new FormData(form).get("key") ?? "");
    form.reset();
    setBusy(true);
    setAuthError("");
    try {
      await write("session/login", { key });
      setDemo((await read("session")).synthetic === true);
      setSession("active");
      await refresh();
    } catch (error) {
      setAuthError(message(error));
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    setBusy(true);
    setFormError("");
    try {
      await write("session/logout", {});
      notifyLogout();
      clearSession();
    } catch (error) {
      if (signOutError(error)) clearSession();
      else setFormError(message(error));
    } finally {
      setBusy(false);
    }
  }

  async function mutate(operation: () => Promise<unknown>, success: string) {
    setBusy(true);
    setFormError("");
    setFeedback("");
    try {
      await operation();
      setFeedback(success);
      await refresh();
      setEditor(null);
    } catch (error) {
      if (signOutError(error)) {
        clearSession();
        setAuthError("Your session ended. Sign in again.");
      } else if ((editor?.kind === "task" || editor?.kind === "reminder") &&
                 error instanceof RequestError && (error.status >= 500 || error.status < 400)) {
        // A stale or capped list cannot prove that the write failed.
        setEditor(null);
        setSearch("");
        setFilter("all");
        setFormError("Save outcome uncertain. Check the record before creating another. The list may be incomplete.");
        await refresh();
      } else setFormError(message(error));
    } finally {
      setBusy(false);
    }
  }

  function saveEditor(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !editor) return;
    const values = new FormData(event.currentTarget);
    const text = (field: string) => String(values.get(field) ?? "");
    const due = taipeiTimestamp(text("when"));
    switch (editor.kind) {
      case "task":
        void mutate(() => write("tasks", { title: text("title"), due_at: due }), "Task created.");
        break;
      case "reminder":
        if (due) void mutate(() => write("reminders", { text: text("text"), scheduled_at: due }), "Reminder scheduled.");
        break;
      case "reschedule":
        if (due) void mutate(() => write("tasks/reschedule", { id: editor.task.id, due_at: due }), "Task rescheduled.");
        break;
      case "complete":
        void mutate(() => write("tasks/complete", { id: editor.task.id }), "Task completed.");
        break;
      case "cancel":
        void mutate(() => write("reminders/cancel", { id: editor.reminder.id }), "Reminder canceled.");
        break;
    }
  }

  function navigate(destination: Section) {
    setSection(destination);
    setSearch("");
    setFilter("all");
    setFeedback("");
    setFormError("");
  }

  function edit(next: Editor) {
    setFormError("");
    setEditor(next);
  }

  if (session !== "active") return <main className="sign-in">
    <div className="sign-in-card panel">
      <Brand />
      <h1>Control Center</h1>
      <p className="muted">Sign in to your local JARVIS workspace.</p>
      {session === "checking" ? <p role="status">Checking session…</p> :
        <form onSubmit={login}>
          <label>Dashboard access key
            <input name="key" type="password" autoComplete="off" required maxLength={64} spellCheck={false} />
          </label>
          {authError && <p role="alert" className="notice danger">{authError}</p>}
          <button className="primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        </form>}
    </div>
  </main>;


  const openCount = data.tasks?.filter((task) => !task.completed_at).length;
  const filterable = section === "Tasks" || section === "Reminders" || section === "Jobs";
  const filters = section === "Tasks" ? ["open", "completed"]
    : section === "Reminders" ? ["queued", "running"]
    : ["queued", "running", "completed", "failed", "delivery_uncertain", "canceled"];
  const taskRows = (data.tasks ?? []).filter((task) => matchesSearch(search, task.title, task.id)
    && (filter === "all" || filter === (task.completed_at ? "completed" : "open")));
  const reminderRows = (data.reminders ?? []).filter((reminder) => matchesSearch(search, reminder.text, reminder.id)
    && (filter === "all" || filter === reminder.state));
  const jobRows = (data.jobs ?? []).filter((job) => matchesSearch(search, job.id, job.kind.replaceAll("_", " "),
    job.last_error?.replaceAll("_", " ") ?? null) && (filter === "all" || filter === jobStatus(job)));

  return <div className="shell">
    <a href="#main" className="skip">Skip to content</a>
    <aside className="sidebar">
      <Brand />
      <nav aria-label="Control Center">
        {sections.map(item => <button
          key={item} aria-current={item === section ? "page" : undefined} onClick={() => navigate(item)}>
          {item}
        </button>)}
      </nav>
      <div className="sidebar-foot"><span className="local-dot" aria-hidden="true" />Local workspace</div>
    </aside>
    <div className="workspace">
      <header className="topbar">
        <span>{demo ? "Demo · Fictional data · No messages sent" : "Control Center"}</span>
        <div><span className="timezone">Asia/Taipei</span>
          <button disabled={loading || busy} onClick={() => void refresh()}>{loading ? "Refreshing…" : "Refresh"}</button>
          <button disabled={busy} onClick={() => void logout()}>Sign out</button>
        </div>
      </header>
      <main id="main" tabIndex={-1}>
        <div className="page-head"><div><h1>{section}</h1><p>{demo && section === "Reminders" ? "Simulated reminders stay in this browser demo." : copy[section]}</p></div>
          {section === "Tasks" && <button className="primary" onClick={() => edit({ kind: "task" })}>New task</button>}
          {section === "Reminders" && <button className="primary" onClick={() => edit({ kind: "reminder" })}>New reminder</button>}
        </div>
        {!editor && feedback && <p className="notice success" role="status">{feedback}</p>}
        {!editor && formError && <p className="notice danger" role="alert">{formError}</p>}
        {filterable && <div className="toolbar">
          <label>Search <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} /></label>
          <label>Status <select value={filter} onChange={(event) => setFilter(event.target.value)}>
            <option value="all">All statuses</option>
            {filters.map((state) => <option key={state} value={state}>{labels[state]}</option>)}
          </select></label>
        </div>}
        {section === "Overview" && <>
          <div className="metrics">
            <Metric label="Open tasks" value={openCount} />
            <Metric label="Completed tasks" value={data.tasks && data.tasks.length - (openCount ?? 0)} />
            <Metric label="Upcoming reminders" value={data.reminders?.length} />
            <Metric label={demo ? "Demo storage" : "Database"} value={data.health?.database === "reachable" ? "Reachable" :
              data.health?.database === "unavailable" ? "Unavailable" : failures.health ? "Unknown" : undefined} />
          </div>
          <div className="overview-grid">
            <Panel title="Upcoming reminders" aside={<button onClick={() => navigate("Reminders")}>View reminders</button>}>
              <ResourceView value={data.reminders} error={failures.reminders}><ReminderTable reminders={(data.reminders ?? []).slice(0, 5)} /></ResourceView>
            </Panel>
            <Panel title="System health">
              <dl className="health">
                <div><dt>Python API</dt><dd>{failures.health ? "Health check failed" : data.health ? "Responding" : "Checking…"}</dd></div>
                <div><dt>{demo ? "Demo storage" : "Database"}</dt><dd>{data.health?.database === "reachable" ? "Reachable" :
                  data.health?.database === "unavailable" ? "Unavailable" : failures.health ? "Unknown" : "Checking…"}</dd></div>
                <div><dt>Last successful job</dt><dd>{data.health?.last_successful_job_at ?
                  <Stamp value={data.health.last_successful_job_at} /> : data.health?.database === "reachable" ? "No completed job recorded" : "Unavailable"}</dd></div>
              </dl>
              {failures.health && <p className="notice danger" role="alert">{failures.health}</p>}
            </Panel>
          </div>
          {failures.tasks && <p className="notice danger" role="alert">{failures.tasks}</p>}
          <Panel title="Recent jobs" aside={<button onClick={() => navigate("Jobs")}>View jobs</button>}>
            <ResourceView value={data.jobs} error={failures.jobs}><JobTimeline demo={demo} jobs={(data.jobs ?? []).slice(0, 5)} /></ResourceView>
          </Panel>
        </>}
        {section === "Tasks" && <Panel title="Task list">
          <ResourceView value={data.tasks} error={failures.tasks}><TaskTable tasks={taskRows} edit={edit} /></ResourceView>
        </Panel>}
        {section === "Reminders" && <Panel title="Active reminders">
          <ResourceView value={data.reminders} error={failures.reminders}><ReminderTable reminders={reminderRows} edit={edit} /></ResourceView>
        </Panel>}
        {section === "Jobs" && <Panel title="Execution timeline">
          <ResourceView value={data.jobs} error={failures.jobs}><JobTimeline demo={demo} jobs={jobRows} /></ResourceView>
        </Panel>}
        {section === "Briefings" && <Panel title="Morning briefing">
          <ResourceView value={data.briefing} error={failures.briefing}>
            {data.briefing && <BriefingForm briefing={data.briefing} busy={busy}
              save={(value) => void mutate(() => write("briefing", { value }),
                value === "off" ? "Briefing disabled." : "Briefing schedule saved.")} />}
          </ResourceView>
        </Panel>}
        {section === "Executions" && <Panel title="Execution records">
          <ResourceView value={data.executions} error={failures.executions}>
            {data.executions && <ExecutionView inventory={data.executions} />}
          </ResourceView>
        </Panel>}
      </main>
    </div>
    {editor && <Modal title={editorTitle(editor)} action={editorAction(editor)} onClose={() => setEditor(null)}
      onSubmit={saveEditor} busy={busy} error={formError} destructive={editor.kind === "cancel"}>
      {editor.kind === "task" && <label>Task title <input name="title" required /></label>}
      {editor.kind === "reminder" && <label>Reminder text <textarea name="text" required /></label>}
      {editor.kind === "complete" && <p>Mark <strong>{editor.task.title}</strong> complete?</p>}
      {editor.kind === "cancel" && <p>Cancel <strong>{editor.reminder.text}</strong>?</p>}
      {editor.kind !== "complete" && editor.kind !== "cancel" && <label>
        {editor.kind === "task" ? "Due time · Taipei (optional)" : "Scheduled time · Taipei"}
        <input type="datetime-local" name="when" required={editor.kind !== "task"}
          defaultValue={editor.kind === "reschedule" ? taipeiInput(editor.task.due_at) : ""} />
      </label>}
    </Modal>}
  </div>;
}

function Brand() {
  return <div className="brand"><span className="brand-mark" aria-hidden="true">J</span><strong>JARVIS<span> OS</span></strong></div>;
}
function Metric({ label, value }: { label: string; value?: number | string }) {
  return <div className="metric panel"><span>{label}</span><strong>{value ?? "—"}</strong></div>;
}
function editorTitle(editor: Editor) {
  return { task: "New task", reminder: "New reminder", complete: "Complete task",
    reschedule: "Reschedule task", cancel: "Cancel reminder" }[editor.kind];
}
function editorAction(editor: Editor) {
  return { task: "Create task", reminder: "Schedule reminder", complete: "Mark complete",
    reschedule: "Save due time", cancel: "Cancel reminder" }[editor.kind];
}
function BriefingForm({ briefing, busy, save }: { briefing: Briefing; busy: boolean; save: (value: string) => void }) {
  return <form className="briefing" onSubmit={(event) => {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get("time");
    if (typeof value === "string" && value) save(value);
  }}>
    <Badge state={briefing.local_time ? "enabled" : "disabled"} />
    <p>Next execution <Stamp value={briefing.next_at} /></p>
    <label>Delivery time · Taipei
      <input key={briefing.local_time ?? "off"} type="time" name="time" defaultValue={briefing.local_time ?? ""} required />
    </label>
    <div className="row-actions">
      <button className="primary" disabled={busy}>{briefing.local_time ? "Save schedule" : "Enable briefing"}</button>
      {briefing.local_time && <button type="button" disabled={busy} onClick={() => save("off")}>Disable briefing</button>}
    </div>
  </form>;
}
