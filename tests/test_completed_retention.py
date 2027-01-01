import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
from completed_retention import retention

DAY = 86400


class Retention(unittest.TestCase):
    def test_boundaries_and_owner_holds(self):
        sample = dict(project_id="project", issue_id="issue", work_type="build",
                      workspace="workspace", completion=True, confidence="confirmed",
                      restore_coverage={"state": "verified_restore", "independent": True})
        rows = [
            dict(sample, path="/r/new", completed_at=8 * DAY),
            dict(sample, path="/r/old", completed_at=2 * DAY),
            dict(sample, path="/r/dirty", completed_at=DAY, holds=["modified"]),
            dict(sample, path="/r/pinned", completed_at=DAY, holds=["pinned"]),
        ]
        self.assertEqual([row["state"] for row in retention(rows, 1, 2, 10 * DAY)],
                         ["keep", "review", "hold", "hold"])
        self.assertEqual(retention(rows, None, None, 10 * DAY), [])
        rows[1]["completed_at"] = rows[0]["completed_at"]
        self.assertEqual([row["state"] for row in retention(rows[:2], 1, 2, 10 * DAY)],
                         ["keep", "keep"])

    def test_worker_ownership_is_preserved_alongside_advisory_age(self):
        import queue_worker
        import ticket_review
        jobs = [dict(runtime_id="r", workspace_id="w", project_id="p", issue_id="i", issue="IT-1",
                     run_id=f"12345678-1234-1234-1234-123456789ab{i}", status="completed",
                     issue_state="completed", completed_at=i * DAY, reasons=[],
                     paths=[dict(path=f"/root/work/run{i}", filesystem_id="vol")])
                for i in (1, 2)]
        data = queue_worker.ticket_observations(
            {"multica_connection": {"runtime_id": "r", "workspace_id": "w"}}, [{"host": "h"}], jobs,
            {"captured_at": 10 * DAY, "revision": "r", "errors": []}, {})
        snapshot = data["ticket_snapshot"]
        snapshot["observations"]["now"] = 10 * DAY
        rows = ticket_review.report(data["ticket_folders"].values(), **snapshot)["rows"]
        preview = retention(rows, 1, 2, 10 * DAY)
        self.assertEqual([r["state"] for r in preview], ["hold", "keep"])
        self.assertIn("archive_review", preview[0]["reasons"])
        self.assertTrue(all("worker_owned" in r["reasons"] for r in preview))
        self.assertTrue(all("worker_owned" in r["holds"] for r in rows))

    def test_count_distinct_runs_and_keep_ties(self):
        sample = dict(project_id="p", issue_id="i", work_type="build", workspace="w",
                      completion=True, confidence="confirmed",
                      restore_coverage={"state": "verified_restore", "independent": True})
        rows = [dict(sample, path=str(i), run_id=run, completed_at=day * DAY)
                for i, (run, day) in enumerate([("a", 8), ("a", 8), ("b", 5), ("c", 5), ("d", 3)])]
        self.assertEqual([r["state"] for r in retention(rows, 2, 1, 10 * DAY)],
                         ["keep", "keep", "keep", "keep", "review"])
