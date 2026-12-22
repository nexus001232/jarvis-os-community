"""Read-only execution inventory stores for the Control Center API."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Protocol


_STATUS_APPROVAL = {
    "Accepted": "approved",
    "Returned": "pending_review",
    "Rejected": "rejected",
    "Blocked": "blocked",
    "Failed": "failed",
    "Pending": "pending_reconciliation",
    "Historical": "historical_ineligible",
}


class ExecutionStore(Protocol):
    def snapshot(self) -> dict: ...


def _trust_anchor_present(root: Path) -> bool:
    allowed = root / ".cloudroom" / "bridge-allowed-signers"
    try:
        for location, valid_type in ((allowed.parent, stat.S_ISDIR), (allowed, stat.S_ISREG)):
            info = location.lstat()
            if not valid_type(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                return False
    except OSError:
        return False
    return True


def _verify_artifact(root: Path, evidence_dir: Path, artifact_path: object, expected_sha256: object) -> bool | None:
    if not isinstance(artifact_path, str) or not artifact_path.strip():
        return None
    if not isinstance(expected_sha256, str) or not expected_sha256.strip():
        return None
    rel = Path(artifact_path)
    if rel.is_absolute() or ".." in rel.parts:
        return False
    try:
        ev_resolved = evidence_dir.resolve()
        candidate = (root / rel).resolve()
        if not candidate.is_relative_to(ev_resolved) or candidate == ev_resolved:
            return False
        if not candidate.is_file():
            return False
        digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
    except OSError:
        return False
    return digest == expected_sha256


class FilesystemExecutionStore:
    """Strictly read-only reader for BR-1 bridge evidence directories."""

    def __init__(self, root: Path | None = None):
        self.root = root

    def snapshot(self) -> dict:
        if self.root is None:
            return {
                "execution_mode": "actual",
                "live_dispatch_enabled": False,
                "trust_anchor_present": False,
                "source_label": "No execution workspace configured",
                "records": [],
            }

        evidence_dir = self.root / "evidence"
        records: list[dict] = []
        seen_tasks: set[str] = set()

        if evidence_dir.is_dir():
            for proof_path in sorted(evidence_dir.glob("*-proof.json")):
                stem_task = proof_path.name[: -len("-proof.json")].upper()
                try:
                    raw = json.loads(proof_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    seen_tasks.add(stem_task)
                    records.append(self._malformed_record(stem_task, "Malformed receipt JSON"))
                    continue

                if not isinstance(raw, dict):
                    seen_tasks.add(stem_task)
                    records.append(self._malformed_record(stem_task, "Malformed receipt JSON"))
                    continue

                task_id = str(raw.get("task_id") or stem_task).upper()
                seen_tasks.add(task_id)
                seen_tasks.add(stem_task)

                reviews = raw.get("reviews")
                if not isinstance(reviews, list):
                    status = "Historical"
                    approval_state = "historical_ineligible"
                    reviews_count = 0
                else:
                    raw_status = raw.get("status")
                    status = raw_status if raw_status in _STATUS_APPROVAL else "Blocked"
                    approval_state = _STATUS_APPROVAL[status]
                    reviews_count = len(reviews)

                artifact_path = raw.get("artifact_path")
                artifact_sha256 = raw.get("artifact_sha256")
                records.append({
                    "task_id": task_id,
                    "objective": raw.get("objective") or "",
                    "status": status,
                    "approval_state": approval_state,
                    "execution_mode": "actual",
                    "child_thread_id": raw.get("child_thread_id"),
                    "provider": raw.get("provider"),
                    "model": raw.get("model"),
                    "artifact_path": artifact_path,
                    "artifact_sha256": artifact_sha256,
                    "artifact_verified": _verify_artifact(self.root, evidence_dir, artifact_path, artifact_sha256),
                    "shared_sandbox": raw.get("shared_sandbox"),
                    "reviews_count": reviews_count,
                    "delivery_problem": raw.get("delivery_problem") or "",
                    "started_at": raw.get("started_at"),
                    "finished_at": raw.get("finished_at"),
                })

            pending_paths = sorted(
                list(evidence_dir.glob("*.request.json")) + list(evidence_dir.glob("*-dispatch.json")),
                key=lambda item: item.name,
            )
            for res_path in pending_paths:
                if res_path.name.endswith(".request.json"):
                    stem_task = res_path.name[: -len(".request.json")].upper()
                else:
                    stem_task = res_path.name[: -len("-dispatch.json")].upper()
                if stem_task in seen_tasks:
                    continue
                try:
                    raw = json.loads(res_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    seen_tasks.add(stem_task)
                    records.append(self._malformed_record(stem_task, "Malformed reservation JSON"))
                    continue
                if not isinstance(raw, dict):
                    continue
                task_id = str(raw.get("task_id") or stem_task).upper()
                if task_id in seen_tasks:
                    continue
                seen_tasks.add(task_id)
                seen_tasks.add(stem_task)
                records.append({
                    "task_id": task_id,
                    "objective": raw.get("objective") or "",
                    "status": "Pending",
                    "approval_state": "pending_reconciliation",
                    "execution_mode": "actual",
                    "child_thread_id": None,
                    "provider": raw.get("provider"),
                    "model": raw.get("model"),
                    "artifact_path": None,
                    "artifact_sha256": None,
                    "artifact_verified": None,
                    "shared_sandbox": raw.get("shared_sandbox"),
                    "reviews_count": 0,
                    "delivery_problem": "Pending spawn confirmation; reconcile before retry.",
                    "started_at": raw.get("started_at"),
                    "finished_at": None,
                })

        records.sort(key=lambda item: item["task_id"])
        return {
            "execution_mode": "actual",
            "live_dispatch_enabled": False,
            "trust_anchor_present": _trust_anchor_present(self.root),
            "source_label": f"Local bridge workspace ({self.root.name})",
            "records": records,
        }

    @staticmethod
    def _malformed_record(task_id: str, problem: str) -> dict:
        return {
            "task_id": task_id,
            "objective": "",
            "status": "Blocked",
            "approval_state": "blocked",
            "execution_mode": "actual",
            "child_thread_id": None,
            "provider": None,
            "model": None,
            "artifact_path": None,
            "artifact_sha256": None,
            "artifact_verified": None,
            "shared_sandbox": None,
            "reviews_count": 0,
            "delivery_problem": problem,
            "started_at": None,
            "finished_at": None,
        }


class SimulatedExecutionStore:
    """Synthetic execution fixture store for browser demos and offline UI QA."""

    def snapshot(self) -> dict:
        return {
            "execution_mode": "simulated",
            "live_dispatch_enabled": False,
            "trust_anchor_present": False,
            "source_label": "Simulated fixture store",
            "records": [
                {
                    "task_id": "SIM-1",
                    "objective": "Verify offline schema migration contract",
                    "status": "Accepted",
                    "approval_state": "approved",
                    "execution_mode": "simulated",
                    "child_thread_id": "sim-run-001",
                    "provider": "acp-antigravity",
                    "model": "gemini-4-carbon",
                    "artifact_path": "evidence/sim-1-return.md",
                    "artifact_sha256": "a" * 64,
                    "artifact_verified": True,
                    "shared_sandbox": False,
                    "reviews_count": 1,
                    "delivery_problem": "",
                    "started_at": "2026-12-05T00:30:00+00:00",
                    "finished_at": "2026-12-05T00:32:00+00:00",
                },
                {
                    "task_id": "SIM-2",
                    "objective": "Audit read-only CLI help output",
                    "status": "Returned",
                    "approval_state": "pending_review",
                    "execution_mode": "simulated",
                    "child_thread_id": "sim-run-002",
                    "provider": "acp-antigravity",
                    "model": "gemini-4-carbon",
                    "artifact_path": "evidence/sim-2-return.md",
                    "artifact_sha256": "b" * 64,
                    "artifact_verified": True,
                    "shared_sandbox": False,
                    "reviews_count": 0,
                    "delivery_problem": "",
                    "started_at": "2026-12-05T00:40:00+00:00",
                    "finished_at": "2026-12-05T00:41:30+00:00",
                },
                {
                    "task_id": "SIM-3",
                    "objective": "Inspect tampered artifact digest handling",
                    "status": "Blocked",
                    "approval_state": "blocked",
                    "execution_mode": "simulated",
                    "child_thread_id": "sim-run-003",
                    "provider": "acp-antigravity",
                    "model": "gemini-4-carbon",
                    "artifact_path": "evidence/sim-3-return.md",
                    "artifact_sha256": "c" * 64,
                    "artifact_verified": False,
                    "shared_sandbox": False,
                    "reviews_count": 1,
                    "delivery_problem": "Artifact SHA-256 mismatch detected in simulation.",
                    "started_at": "2026-12-05T00:45:00+00:00",
                    "finished_at": "2026-12-05T00:47:00+00:00",
                },
                {
                    "task_id": "SIM-4",
                    "objective": "Reconcile interrupted spawn confirmation",
                    "status": "Pending",
                    "approval_state": "pending_reconciliation",
                    "execution_mode": "simulated",
                    "child_thread_id": None,
                    "provider": "acp-antigravity",
                    "model": "gemini-4-carbon",
                    "artifact_path": None,
                    "artifact_sha256": None,
                    "artifact_verified": None,
                    "shared_sandbox": False,
                    "reviews_count": 0,
                    "delivery_problem": "Pending spawn confirmation; reconcile before retry.",
                    "started_at": "2026-12-05T00:55:00+00:00",
                    "finished_at": None,
                },
            ],
        }
