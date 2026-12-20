"""Offline tests for execution record stores and GET /executions."""

import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest

from jarvis_os.api import COOKIE, DASHBOARD_ORIGIN, DashboardAPI, DashboardServer, HOST, Session
from jarvis_os.executions import FilesystemExecutionStore, SimulatedExecutionStore
from jarvis_os.jobs import BriefingSchedule, JobService
from jarvis_os.tasks import TaskService


class _StubStore:
    def list(self):
        return []

    def list_jobs(self, user_id, *, reminders_only):
        return []

    def briefing_schedule(self, user_id):
        return BriefingSchedule(None, None)

    def last_successful_completion(self, user_id):
        return None


class ExecutionStoreTest(unittest.TestCase):
    def test_reads_optional_host_int1_proof_readonly(self):
        env_dir = os.environ.get("JARVIS_TEST_EXECUTION_DIR", "").strip()
        if not env_dir:
            self.skipTest("JARVIS_TEST_EXECUTION_DIR not set; skipping optional host fixture check")
        bridge_dir = Path(env_dir)
        if not (bridge_dir / "evidence" / "int-1-proof.json").is_file():
            self.skipTest("INT-1 proof fixture not present under JARVIS_TEST_EXECUTION_DIR")
        snap = FilesystemExecutionStore(bridge_dir).snapshot()
        self.assertEqual(snap["execution_mode"], "actual")
        self.assertFalse(snap["live_dispatch_enabled"])
        by_id = {rec["task_id"]: rec for rec in snap["records"]}
        self.assertIn("INT-1", by_id)
        int1 = by_id["INT-1"]
        self.assertEqual(int1["execution_mode"], "actual")
        self.assertEqual(int1["status"], "Historical")
        self.assertEqual(int1["approval_state"], "historical_ineligible")
        self.assertTrue(int1["artifact_verified"])

    def test_historical_receipt_without_reviews_is_ineligible_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / "evidence"
            evidence.mkdir()
            artifact = evidence / "hist-1-return.md"
            artifact.write_text("# Historical return\n", encoding="utf-8")
            digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
            (evidence / "hist-1-proof.json").write_text(
                json.dumps(
                    {
                        "task_id": "HIST-1",
                        "objective": "Verify historical receipt without review array",
                        "status": "Accepted",
                        "child_thread_id": "hist-run-001",
                        "artifact_path": "evidence/hist-1-return.md",
                        "artifact_sha256": digest,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            snap = FilesystemExecutionStore(root).snapshot()
            self.assertEqual(snap["execution_mode"], "actual")
            self.assertFalse(snap["live_dispatch_enabled"])
            self.assertFalse(snap["trust_anchor_present"])
            by_id = {rec["task_id"]: rec for rec in snap["records"]}
            self.assertIn("HIST-1", by_id)
            hist1 = by_id["HIST-1"]
            self.assertEqual(hist1["execution_mode"], "actual")
            self.assertEqual(hist1["status"], "Historical")
            self.assertEqual(hist1["approval_state"], "historical_ineligible")
            self.assertTrue(hist1["artifact_verified"])
            self.assertEqual(hist1["reviews_count"], 0)

    def test_br1_receipts_tampering_traversal_and_malformed_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            evidence = root / "evidence"
            evidence.mkdir()

            def write_receipt(task_id: str, payload: dict, artifact_text: str | None = None):
                if artifact_text is not None:
                    art = evidence / f"{task_id.lower()}-return.md"
                    art.write_text(artifact_text, encoding="utf-8")
                    payload.setdefault("artifact_path", f"evidence/{task_id.lower()}-return.md")
                    payload.setdefault("artifact_sha256", hashlib.sha256(art.read_bytes()).hexdigest())
                (evidence / f"{task_id.lower()}-proof.json").write_text(
                    json.dumps(payload, indent=2), encoding="utf-8"
                )

            write_receipt(
                "T-1",
                {
                    "task_id": "T-1",
                    "objective": "Accepted",
                    "status": "Accepted",
                    "child_thread_id": "sim-run-101",
                    "reviews": [{"verdict": "pass"}],
                },
                "ok\n",
            )
            write_receipt(
                "T-2",
                {
                    "task_id": "T-2",
                    "objective": "Returned",
                    "status": "Returned",
                    "child_thread_id": "sim-run-102",
                    "reviews": [],
                },
                "ok2\n",
            )
            write_receipt(
                "T-3",
                {
                    "task_id": "T-3",
                    "objective": "Blocked",
                    "status": "Blocked",
                    "child_thread_id": "sim-run-103",
                    "reviews": [],
                    "delivery_problem": "Tampered",
                },
                "orig\n",
            )
            (evidence / "t-3-return.md").write_text("changed\n", encoding="utf-8")
            (evidence / "t-4-proof.json").write_text("{bad json", encoding="utf-8")
            (evidence / "t-5.request.json").write_text(
                json.dumps({"task_id": "T-5", "objective": "Pending"}), encoding="utf-8"
            )

            snap = FilesystemExecutionStore(root).snapshot()
            self.assertEqual(snap["execution_mode"], "actual")
            self.assertFalse(snap["live_dispatch_enabled"])
            self.assertFalse(snap["trust_anchor_present"])

            by_id = {rec["task_id"]: rec for rec in snap["records"]}
            self.assertEqual(
                (by_id["T-1"]["status"], by_id["T-1"]["approval_state"], by_id["T-1"]["artifact_verified"]),
                ("Accepted", "approved", True),
            )
            self.assertEqual(
                (by_id["T-2"]["status"], by_id["T-2"]["approval_state"], by_id["T-2"]["artifact_verified"]),
                ("Returned", "pending_review", True),
            )
            self.assertEqual(
                (by_id["T-3"]["status"], by_id["T-3"]["approval_state"], by_id["T-3"]["artifact_verified"]),
                ("Blocked", "blocked", False),
            )
            self.assertEqual(
                (by_id["T-4"]["status"], by_id["T-4"]["delivery_problem"]),
                ("Blocked", "Malformed receipt JSON"),
            )
            self.assertEqual(
                (by_id["T-5"]["status"], by_id["T-5"]["approval_state"], by_id["T-5"]["artifact_verified"]),
                ("Pending", "pending_reconciliation", None),
            )

    def test_simulated_store_tags_all_records_simulated(self):
        snap = SimulatedExecutionStore().snapshot()
        self.assertEqual(snap["execution_mode"], "simulated")
        self.assertFalse(snap["live_dispatch_enabled"])
        self.assertGreaterEqual(len(snap["records"]), 4)
        self.assertTrue(all(rec["execution_mode"] == "simulated" for rec in snap["records"]))
        child_ids = [rec["child_thread_id"] for rec in snap["records"] if rec["child_thread_id"]]
        self.assertEqual(child_ids, ["sim-run-001", "sim-run-002", "sim-run-003"])


class ExecutionsAPITest(unittest.TestCase):
    def setUp(self):
        self.key = "c" * 64
        store = _StubStore()
        api = DashboardAPI(
            TaskService(store),
            JobService(store, 42),
            Session(self.key),
            executions=SimulatedExecutionStore(),
        )
        self.server = DashboardServer(api, port=0)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def request(self, method: str, path: str, body: dict | None = None, cookie: str | None = None):
        conn = HTTPConnection(HOST, self.port, timeout=3)
        headers = {"Host": f"{HOST}:{self.port}", "X-Jarvis-Request": "1"}
        if cookie:
            headers["Cookie"] = cookie
        payload = None
        if body is not None:
            headers["Origin"] = DASHBOARD_ORIGIN
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode("utf-8")
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = json.loads(resp.read().decode("utf-8"))
        set_cookie = resp.getheader("Set-Cookie")
        conn.close()
        return resp.status, data, set_cookie

    def test_executions_requires_auth_and_returns_snapshot(self):
        status, data, _ = self.request("GET", "/executions")
        self.assertEqual(status, 401)
        self.assertIn("error", data)

        login_status, _body, set_cookie = self.request("POST", "/session/login", {"key": self.key})
        self.assertEqual(login_status, 200)
        cookie_pair = set_cookie.split(";", 1)[0]
        self.assertTrue(cookie_pair.startswith(f"{COOKIE}="))

        status, data, _ = self.request("GET", "/executions", cookie=cookie_pair)
        self.assertEqual(status, 200)
        self.assertEqual(data["execution_mode"], "simulated")
        self.assertFalse(data["live_dispatch_enabled"])
        self.assertIsInstance(data["records"], list)
        self.assertTrue(len(data["records"]) >= 4)


if __name__ == "__main__":
    unittest.main()
