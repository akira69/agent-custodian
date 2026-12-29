"""Advisory projection over real scans and synthetic volume observations."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"
sys.path.insert(0, str(SCRIPTS))


class StorageReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "workspace"
        self.root.mkdir()

    def command(self, *args, json_output=True):
        result = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS / "agent_cleanup.py"), "queue", *args,
             *(["--json"] if json_output else [])],
            cwd=self.home,
            env=dict(os.environ, HOME=str(self.home), XDG_STATE_HOME=str(self.home / "state")),
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout) if json_output else result.stdout

    def scan_both(self, roots):
        profile = self.home / "profile.json"
        profile.write_text(json.dumps({"version": 1, "roots": list(map(str, roots)), "min_bytes": 1}))
        profile.chmod(0o600)
        space = self.command("space", "--min-size", "1", *[arg for p in roots for arg in ("--root", str(p))])
        scan = self.command("scan", "--profile", str(profile))
        return space, scan

    @unittest.skipUnless(os.name == "posix", "POSIX file allocation")
    def test_shared_inode_once(self):
        file = self.root / "asset"
        file.write_bytes(b"x" * 4096)
        os.link(file, self.root / "other")
        for report in self.scan_both([self.root]):
            with self.subTest(mode="space" if report.get("space") else "scan"):
                volume, = report.get("storage_review", {}).get("volumes", [])
                self.assertEqual(volume["allocated_bytes"], file.stat().st_blocks * 512)
                self.assertEqual(volume["shared_bytes"], file.stat().st_blocks * 512)
                self.assertEqual(report["totals"]["savings"], 0)

    @unittest.skipUnless(os.name == "posix", "POSIX file allocation")
    def test_overlapping_roots(self):
        nested = self.root / "project"
        nested.mkdir()
        file = nested / "one"
        file.write_bytes(b"payload")
        for report in self.scan_both([self.root, nested]):
            rows = report.get("storage_review", {}).get("rows", [])
            measured = [r for r in rows if r["allocated_bytes"]]
            self.assertEqual([(r["project"], r["allocated_bytes"]) for r in measured],
                             [(str(nested), file.stat().st_blocks * 512)])

    @unittest.skipUnless(os.name == "posix", "POSIX file allocation")
    def test_enrolled_root_inside_cache_keeps_separate_allocation(self):
        cache = self.root / ".cache"
        nested = cache / "pip" / "enrolled"
        nested.mkdir(parents=True)
        file = nested / "unique"
        file.write_bytes(b"project data")
        for report in self.scan_both([cache, cache / "pip", nested]):
            rows = report["storage_review"]["rows"]
            self.assertEqual(sum(r["allocated_bytes"] for r in rows), file.stat().st_blocks * 512)
            measured, = [r for r in rows if r["allocated_bytes"]]
            self.assertEqual((measured["path"], measured["project"]), (str(nested), str(nested)))

    def test_volume_pressure(self):
        try:
            import storage_review
        except ImportError:
            self.fail("Storage review projection unavailable")
        items = [
            {"id": "a", "kind": "storage", "path": "/one", "volume": "one", "status": "investigate"},
            {"id": "b", "kind": "storage", "path": "/two", "volume": "two", "status": "investigate"},
            {"id": "c", "kind": "storage", "path": "/three", "volume": "three", "status": "investigate"},
        ]
        result = storage_review.build(
            {"items": items}, {}, {"usage": {"one": {"free": 50, "capacity": 100},
                                            "two": {"free": 5, "capacity": 100}}}
        )
        self.assertEqual([r["finding_id"] for r in result["rows"]], ["b", "a", "c"])

    def test_partial_zero_actions(self):
        report = self.command("space", "--root", str(self.root / "absent"))
        self.assertTrue(report["partial"])
        self.assertFalse(any(r["action"] or r["savings"] for r in report["items"]))
        row, = report.get("storage_review", {}).get("rows", [])
        self.assertEqual(row["disposition"], "hold")
        self.assertIsNone(row["estimated_bytes"])

    @unittest.skipUnless(os.name == "posix", "POSIX file allocation")
    def test_duplicate_release_bytes_are_visible_without_recovery(self):
        for name in ("first.bin", "second.bin"):
            (self.root / name).write_bytes(b"unique fixture payload")
        space, scan = self.scan_both([self.root])
        ids = []
        for report in (space, scan):
            duplicate, = [i for i in report["items"] if i["kind"] == "duplicate"]
            self.assertGreater(duplicate["duplicate_bytes"], 0)
            self.assertEqual(report["totals"]["savings"], 0)
            projection = report.get("storage_review", {})
            row, = [r for r in projection.get("rows", []) if r["finding_id"] == duplicate["id"]]
            self.assertEqual(row["allocated_bytes"], 0)
            self.assertEqual(row["estimated_bytes"], 0)
            ids.append(duplicate["id"])
        self.assertEqual(*ids)
        terminal = self.command("space", "--root", str(self.root), "--min-size", "1", json_output=False)
        self.assertIn(ids[0], terminal)
        volume = space["storage_review"]["volumes"][0]["filesystem_id"]
        filtered = self.command("space", "--root", str(self.root), "--min-size", "1", "--volume", volume)
        self.assertEqual(filtered["selected_volume"], volume)
        self.assertEqual(len(filtered["storage_review"]["volumes"]), 1)
