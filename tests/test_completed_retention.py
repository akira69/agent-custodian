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
