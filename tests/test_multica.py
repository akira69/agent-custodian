"""Disposable enrollment only. No Multica installation or live task access."""
import json
import os
from unittest.mock import patch

from test_agent_cleanup import OLD, Fixture, cleanup
from test_run_archive import ArchiveFixture

inventory = cleanup.inventory
run_archive = cleanup.run_archive


def enroll(state, *paths):
    file = state / "multica/roots.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    rows = [[str(p), p.stat().st_dev, p.stat().st_ino] for p in paths]
    (state / "multica-required.json").write_text(json.dumps(rows), encoding="utf-8")
    file.write_text(json.dumps(rows), encoding="utf-8")
    return file


class Protection(Fixture):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state/agent-cleanup"
        self.root = self.dev / "R"
        self.task = self.root / "Mixed"
        self.task.mkdir(parents=True)
        self.other = self.dev / "R-other"
        self.other.mkdir()

    def test_stale_apply_and_quarantine(self):
        target = self.task / "old.zip"
        target.write_bytes(b"local")
        os.utime(target, (OLD, OLD))
        result = self.cli("scan", "--root", str(self.task), "--only", "archives", "--min-size", "0", "--json")
        self.assertEqual(len(json.loads(result.stdout)["items"]), 1)
        enroll(self.state, self.root, self.task)
        for args in ((), ("--force",), ("--quarantine",)):
            self.assertNotEqual(self.cli("apply", "1", *args, check=False).returncode, 0)
            self.assertEqual(target.read_bytes(), b"local")
        self.assertFalse((self.state / "recovery").exists())

    def test_lost_enrollment_cannot_revive_stale_plan(self):
        target = self.task / "old.zip"
        target.write_bytes(b"keep")
        os.utime(target, (OLD, OLD))
        self.cli("scan", "--root", str(self.task), "--only", "archives", "--min-size", "0", "--json")
        file = enroll(self.state, self.root)
        file.parent.rename(self.state / "moved")
        self.assertNotEqual(self.cli("apply", "1", check=False).returncode, 0)
        self.assertEqual(target.read_bytes(), b"keep")

    def test_inconsistent_or_missing_anchor(self):
        enroll(self.state, self.root)
        marker = self.state / "multica-required.json"
        marker.write_text("[]")
        with self.assertRaises(ValueError):
            inventory.guard_multica(self.state, self.other)
        marker.unlink()
        with self.assertRaises(ValueError):
            inventory.guard_multica(self.state, self.other)

    def test_ordinary_prefix_sibling(self):
        target = self.other / "old.zip"
        target.write_bytes(b"ordinary")
        os.utime(target, (OLD, OLD))
        enroll(self.state, self.root)
        self.cli("scan", "--root", str(self.other), "--only", "archives", "--min-size", "0", "--json")
        self.assertEqual(self.cli("apply", "1").returncode, 0)
        self.assertFalse(target.exists())

    def test_native_aliases_and_enclosing_removal(self):
        # Check case and Unicode aliases and Windows junctions.
        accent = self.task / "café"
        accent.mkdir()
        enroll(self.state, accent)
        alias = self.tmp / "alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.root), str(alias))
        else:
            alias.symlink_to(self.root, target_is_directory=True)
        paths = [alias / "Mixed", self.root, self.task, accent, accent / "missing"]
        for spelling in (self.root / "mIXED", self.task / "cafe\u0301"):
            if spelling.exists():
                paths.append(spelling)
        with patch.object(cleanup, "STATE_DIR", self.state):
            for path in paths:
                with self.subTest(path=path), self.assertRaises(ValueError):
                    cleanup.safe_rmtree(path)
        self.assertTrue(accent.is_dir())

    def test_replaced_or_unavailable_enrollment(self):
        file = enroll(self.state, self.task)
        self.task.rename(self.root / "gone")
        with self.assertRaises(ValueError):
            inventory.guard_multica(self.state, self.other)
        self.task.mkdir()
        with self.assertRaises(ValueError):
            inventory.guard_multica(self.state, self.other)
        for value in ("[]", "{}", "partial", '[["relative",1,2]]'):
            file.write_text(value)
            with self.assertRaises(ValueError):
                inventory.guard_multica(self.state, self.other)
        file.unlink()
        # Windows rejects an inaccessible path during the reparse check.
        with self.assertRaises(ValueError if os.name == "nt" else FileNotFoundError):
            inventory.guard_multica(self.state, self.other)

    def test_task_metadata_never_releases_root(self):
        # Four pages refer to the same local workspace.
        enroll(self.state, self.root)
        report = self.state / "multica/tasks.json"
        for status in ("completed", "queued", None):
            if status:
                rows = [{"path": str(self.task), "status": "completed"} for _ in range(682)]
                rows[0]["status"] = status
                report.write_text(json.dumps([rows[i:i+200] for i in range(0, 682, 200)]))
            else:
                report.unlink()
            with self.assertRaises(ValueError):
                inventory.guard_multica(self.state, self.task)

    def test_late_enrollment_before_unlink(self):
        path = self.task / "draft"
        path.write_bytes(b"local")
        check = cleanup.check_removal_path

        def late(target):
            enroll(self.state, self.root)
            return check(target)

        with patch.object(cleanup, "STATE_DIR", self.state), patch.object(cleanup, "check_removal_path", late), \
                self.assertRaises(ValueError):
            cleanup.safe_rmtree(path)
        self.assertEqual(path.read_bytes(), b"local")


class ArchiveProtection(ArchiveFixture):
    def test_source_and_destination(self):
        self.third_run()
        enroll(self.state, self.old)
        self.move()
        self.assertTrue(self.old.exists())
        enroll(self.state, self.dest)
        self.assertEqual(self.move(), 1)
        self.assertFalse(list(self.dest.iterdir()))
        self.assertTrue(self.old.exists())

    def test_after_publication(self):
        self.third_run()
        remove = run_archive.remove_verified

        def late(entries, *, state):
            enroll(state, self.old)
            remove(entries, state=state)

        with patch.object(run_archive, "remove_verified", late):
            self.assertEqual(self.move(), 1)
        self.assertTrue(list(self.dest.glob("*/receipt.json")))
        self.assertEqual((self.old / "log.txt").read_text(), "hello")
        self.assertTrue((self.old / ".archive-ready").exists())
