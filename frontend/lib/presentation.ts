import type { Job } from "./api";

const taipei = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Taipei", dateStyle: "medium", timeStyle: "short", hourCycle: "h23",
});

export function displayTime(value: string | null) {
  return value ? taipei.format(new Date(value)) : "—";
}

export function taipeiInput(value: string | null) {
  if (!value) return "";
  // Asia/Taipei's current scheduling offset is UTC+08:00.
  const date = new Date(value);
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date);
  const part = (type: Intl.DateTimeFormatPartTypes) => parts.find((entry) => entry.type === type)?.value;
  return `${part("year")?.padStart(4, "0")}-${part("month")}-${part("day")}T${part("hour")}:${part("minute")}`;
}

export function taipeiTimestamp(input: string) {
  return input ? `${input}+08:00` : null;
}

export function jobStatus(job: Job) {
  return job.last_error === "delivery_uncertain" ? "delivery_uncertain" : job.state;
}

export function matchesSearch(query: string, ...fields: (string | null)[]) {
  const search = query.trim().toLowerCase();
  return !search || fields.some((field) => field?.toLowerCase().includes(search));
}
