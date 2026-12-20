import assert from "node:assert/strict";
import test from "node:test";
import { forward } from "../lib/gateway.ts";
import { displayTime, jobStatus, matchesSearch, taipeiInput, taipeiTimestamp } from "../lib/presentation.ts";

const origin = "http://127.0.0.1:3000";
const host = "127.0.0.1:3000";
function request(method, route, headers = {}, body) {
  return new Request(`${origin}/api/${route}`, { method, headers: { host, ...headers }, body });
}

test("Taipei presentation and input conversion are independent of browser timezone", () => {
  assert.equal(displayTime("2026-12-05T18:05:00Z"), "6 Dec 2026, 02:05");
  assert.equal(taipeiInput("2026-12-05T18:05:00Z"), "2026-12-06T02:05");
  assert.equal(taipeiTimestamp("2026-12-06T02:05"), "2026-12-06T02:05+08:00");
  assert.equal(taipeiTimestamp(""), null);
});

test("local search and delivery-uncertain status preserve worker semantics", () => {
  assert.ok(matchesSearch("  verify TLS ", "Verify TLS"));
  assert.ok(!matchesSearch("mount", "Verify TLS", null));
  assert.equal(jobStatus({ last_error: "delivery_uncertain", state: "failed" }), "delivery_uncertain");
  assert.equal(jobStatus({ last_error: "rate_limited", state: "queued" }), "queued");
});

test("gateway rejects host rewrites, cross-origin writes, and path traversal", async () => {
  const deny = () => assert.fail("rejected request reached upstream");
  assert.equal((await forward(request("GET", "tasks", { host: "other.invalid" }), ["tasks"], deny)).status, 403);
  assert.equal((await forward(request("GET", "tasks", { "sec-fetch-site": "same-site" }), ["tasks"], deny)).status, 403);
  assert.equal((await forward(request("POST", "tasks"), ["tasks"], deny)).status, 403);
  assert.equal((await forward(request("POST", "tasks", { origin: "http://127.0.0.1:3001" }), ["tasks"], deny)).status, 403);
  assert.equal((await forward(request("GET", "tasks"), ["../tasks"], deny)).status, 404);
});

test("gateway forwards the authenticated response without caching and limits write payloads", async () => {
  const session = "jarvis_dashboard_session=" + "a".repeat(64);
  const options = { origin, "content-type": "application/json", cookie: session + "; other_app=fixture",
    "x-forwarded-for": "attacker.invalid" };
  const body = JSON.stringify({ title: "Fixture" });
  const response = await forward(request("POST", "tasks", options, body), ["tasks"], (url, init) => {
    assert.equal(url, "http://127.0.0.1:8765/tasks");
    assert.equal(init.headers.get("Cookie"), session);
    assert.equal(init.headers.get("X-Forwarded-For"), null);
    assert.equal(init.body, body);
    return Response.json({ error: "Task not found." }, { status: 404 });
  });
  assert.equal(response.status, 404);
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.deepEqual(await response.json(), { error: "Task not found." });
  const invalid = await forward(request("POST", "tasks", options, "x".repeat(8193)), ["tasks"],
    () => assert.fail("oversized request reached upstream"));
  assert.equal(invalid.status, 413);
  const missing = await forward(request("GET", "health"), ["health"], () => { throw Error("private"); });
  assert.equal(missing.status, 503);
  assert.deepEqual(await missing.json(), { error: "The local Python API is unavailable." });
});

test("gateway drops ambiguous and malformed dashboard session cookies", async () => {
  const session = "jarvis_dashboard_session=" + "a".repeat(64);
  for (const cookie of [session + "; " + session, "jarvis_dashboard_session=invalid"]) {
    await forward(request("GET", "tasks", { cookie }), ["tasks"], (_url, init) => {
      assert.equal(init.headers.get("Cookie"), null);
      return Response.json({}, { status: 401 });
    });
  }
});
