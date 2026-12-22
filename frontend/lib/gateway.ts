const DASHBOARD_HOST = "127.0.0.1:3000";
const ORIGIN = `http://${DASHBOARD_HOST}`;
const PYTHON_API = "http://127.0.0.1:8765";
const MAX_BODY_BYTES = 8192;

const readRoutes = new Set(["session", "tasks", "reminders", "jobs", "briefing", "health", "executions"]);
const writeRoutes = new Set(["session/login", "session/logout", "tasks", "tasks/complete",
  "tasks/reschedule", "reminders", "reminders/cancel", "briefing"]);

function error(status: number, message: string) {
  return Response.json({ error: message }, { status, headers: { "Cache-Control": "no-store" } });
}

async function boundedBody(stream: ReadableStream<Uint8Array> | null) {
  if (!stream) return "";
  const reader = stream.getReader();
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let bytes = 0;
  let text = "";
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) return text + decoder.decode();
      bytes += chunk.value.byteLength;
      if (bytes > MAX_BODY_BYTES) {
        void reader.cancel().catch(() => {});
        return null;
      }
      text += decoder.decode(chunk.value, { stream: true });
    }
  } finally {
    reader.releaseLock();
  }
}

export async function forward(request: Request, segments: string[], upstream = fetch) {
  const origin = request.headers.get("origin");
  const fetchSite = request.headers.get("sec-fetch-site");
  const write = request.method === "POST";
  if (request.headers.get("host") !== DASHBOARD_HOST
      || (fetchSite && fetchSite !== "same-origin" && fetchSite !== "none")
      || (origin !== null && origin !== ORIGIN)
      || (write && origin !== ORIGIN)) {
    return error(403, "Invalid request origin or host.");
  }

  const path = segments.join("/");
  if (segments.some((part) => !/^[a-z]+$/.test(part))
      || !(write ? writeRoutes : readRoutes).has(path)) {
    return error(404, "Endpoint not found.");
  }

  const headers = new Headers({ "X-Jarvis-Request": "1" });
  const cookies = (request.headers.get("cookie") ?? "").split(";").map((cookie) => cookie.trim());
  const sessionCookies = cookies.filter((cookie) => cookie.startsWith("jarvis_dashboard_session="));
  if (sessionCookies.length === 1 && /^jarvis_dashboard_session=[0-9a-f]{64}$/.test(sessionCookies[0])) {
    headers.set("Cookie", sessionCookies[0]);
  }
  let body: string | undefined;
  if (write) {
    const contentType = request.headers.get("content-type")?.split(";")[0].trim();
    if (contentType !== "application/json") return error(415, "Send an application/json request.");
    try {
      const payload = await boundedBody(request.body);
      if (payload === null) return error(413, "Request is too large.");
      body = payload;
    } catch {
      return error(400, "Invalid request body.");
    }
    headers.set("Origin", ORIGIN);
    headers.set("Content-Type", "application/json");
  }

  try {
    const response = await upstream(`${PYTHON_API}/${path}`, {
      method: request.method, headers, body, cache: "no-store",
      redirect: "error", signal: AbortSignal.timeout(15_000),
    });
    // Only forward the API's JSON and session cookie.
    const output = new Headers({ "Content-Type": "application/json", "Cache-Control": "no-store" });
    const session = response.headers.get("set-cookie");
    if (session) output.set("Set-Cookie", session);
    return new Response(response.body, { status: response.status, headers: output });
  } catch {
    return error(503, "The local Python API is unavailable.");
  }
}
