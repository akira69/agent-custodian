"""Closed histories alone cannot turn graph allocations into recommendations."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import queue_worker


class WorkerLinks(unittest.TestCase):
    def correlate(self, graphs, jobs, retired=(), activity=None):
        self.assertTrue(hasattr(queue_worker, "correlate"), "Missing worker correlation")
        return queue_worker.correlate(graphs, jobs, retired, activity)

    def test_exact_retirement_match(self):
        graphs = [{"id": str(i), "checkout": f"/fixture/work/{i}"} for i in range(47)]
        jobs = [{"run_id": f"fixture-run-{i}", "status": "completed", "issue_status": "closed",
                 "paths": [{"path": f"/fixture/work/{i}"}]} for i in range(25)]
        claimed = [dict(jobs[0], retired_root="/fixture/work", checkout=graphs[0]["checkout"])]
        matching = self.correlate(graphs, jobs, claimed, lambda _: [])
        self.assertEqual(len(matching), 47)
        self.assertTrue(all(not r["run_id"] for r in matching.values()))
        self.assertIn("missing_trusted_retirement", matching["0"]["reason_codes"])

    def test_same_issue_different_run(self):
        graph = {"id": "1", "checkout": "/fixture/issue-1", "issue_id": "same", "run_id": "first"}
        job = {"run_id": "second", "issue_id": "same", "status": "completed", "issue_status": "closed"}
        row = self.correlate([graph], [job], activity=lambda _: [])["1"]
        self.assertEqual(row["run_id"], "")
        self.assertIn("missing_trusted_retirement", row["reason_codes"])

    def test_job_reactivated(self):
        graph = {"id": "1", "checkout": "/fixture/old"}
        job = {"run_id": "first", "paths": [{"path": "/fixture/old"}], "status": "running"}
        row = self.correlate([graph], [job], activity=lambda _: ["active checkout"])["1"]
        self.assertIn("activity_unverified_or_present", row["reason_codes"])

    def test_denied_process_scan(self):
        def denied(_):
            raise PermissionError("denied")
        row = self.correlate([{"id": "1", "checkout": "/fixture/old"}], [], activity=denied)["1"]
        self.assertIn("activity_unverified_or_present", row["reason_codes"])
