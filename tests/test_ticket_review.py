import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))

import ticket_review


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.run = "12345678-1234-1234-1234-123456789abc"
        self.folder = {"path": f"/scratch/{self.run}", "workspace": "workspace", "host": "host"}
        self.job = {
            "run_id": self.run, "issue_id": "issue", "project_id": "project", "issue": "WORK-42",
            "workspace": "workspace", "host": "host", "status": "completed", "issue_state": "completed",
            "paths": [self.folder["path"]],
        }
        self.snapshot = {"available": True, "complete": True, "observed_at": 1000, "now": 1001}

    def resolve(self, folder=None, runs=None, receipts=(), **snapshot):
        return ticket_review.resolve(
            self.folder if folder is None else folder, [self.job] if runs is None else runs,
            receipts, dict(self.snapshot, **snapshot),
        )

    def test_exact_scoped_id(self):
        self.assertEqual(self.resolve()["confidence"], "confirmed")
        self.assertTrue(self.resolve()["completion"])

    def test_filename_hint_and_reused_labels(self):
        folder = dict(self.folder, path="/scratch/WORK-42-bundle", issue_hint="WORK-42", run_id="")
        self.assertEqual(self.resolve(folder)["confidence"], "suggested")
        other = dict(self.job, project_id="other", issue_id="other")
        self.assertEqual(self.resolve(folder, [self.job, other])["confidence"], "conflicting")

    def test_closed_issue_with_writer(self):
        result = self.resolve(runs=[dict(self.job, status="running")])
        self.assertIn("active_run", result["holds"])
        self.assertFalse(result["completion"])

    def test_blocked_issue_and_unavailable_snapshot(self):
        self.assertIn("issue_open", self.resolve(runs=[dict(self.job, issue_state="blocked")])["holds"])
        self.assertFalse(self.resolve(available=False)["completion"])
        self.assertFalse(self.resolve(complete=False)["completion"])

    def test_stale_receipt(self):
        folder = dict(self.folder, path="/scratch/receipt")
        receipt = dict(self.job, path=folder["path"], trusted=True, observed_at=1)
        result = self.resolve(folder, [], [receipt])
        self.assertIn("stale_receipt", result["holds"])
        self.assertFalse(result["completion"])
