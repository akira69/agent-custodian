"""Round trips and refusal paths against disposable linked Git checkouts."""
import hashlib
import json
import os
from unittest.mock import patch

from test_agent_cleanup import Fixture, cleanup


class WorktreeRecoveryTests(Fixture):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state/agent-cleanup"
        self.wt = self.worktree("linked tree", "tasks/merged")
        self.commit(self.wt, ".gitignore", "node_modules/\ndist/\n")
        self.git("merge", "--ff-only", "tasks/merged")
        self.git("push", "-q", "origin", "main")
        self.head = self.git("rev-parse", "HEAD").strip()

    def select(self, wt):
        rows = self.scan("--only", "git", "--recent-hours", "0", "--quarantine")
        row = self.find(rows, "worktree", str(wt))
        self.assertIn(row["class"], ("REMOVE", "NEEDS-DECISION"), row)
        return ("apply", "--quarantine", str(row["id"]))

    def save(self, wt):
        args = self.select(wt)
        self.assertEqual(self.cli(*args, "--dry-run").returncode, 0)
        self.assertTrue(wt.exists())
        result = self.cli(*args)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertFalse(wt.exists())
        key = json.loads(self.cli("history", "--kind", "worktree", "--json").stdout)["items"][0]["id"]
        self.assertIn(key, result.stdout)
        self.assertFalse((self.state / "recovery" / key / "payload/.git").exists())
        return key

    def test_file_retention_never_purges_worktree_or_pin(self):
        self.age(self.wt)
        key = self.save(self.wt)
        root = self.state / "recovery"
        (self.state / "retention.json").write_text('{"days": 1}')
        future = cleanup.NOW + 365 * cleanup.DAY
        items, skipped = cleanup.recovery.preview_purge(root, future, lambda _path: False)
        self.assertEqual((items, skipped), ([], []))
        self.assertEqual(self.cli("hold", key, check=False).returncode, 2)
        self.assertTrue((root / key / "payload/README.md").exists())
        self.assertEqual(self.git("rev-parse", "refs/agent-cleanup/recovery/" + key).strip(), self.head)

    def test_registered_and_detached_round_trip(self):
        detached = self.dev / "detached"
        self.git("worktree", "add", "--detach", str(detached))
        self.commit(detached, "local", "unique", old=True)
        for wt, expected in ((self.wt, "tasks/merged"), (detached, "HEAD")):
            ignored = wt / "dist/output"
            ignored.parent.mkdir()
            ignored.write_bytes(b"saved bytes\x00")
            self.age(wt)
            saved_digest = hashlib.sha256(ignored.read_bytes()).digest()
            saved_head = self.git("rev-parse", "HEAD", cwd=wt).strip()
            key = self.save(wt)
            self.assertEqual(self.git("rev-parse", f"refs/agent-cleanup/recovery/{key}").strip(), saved_head)
            self.assertEqual(self.git("rev-parse", "tasks/merged").strip(), self.head)
            self.assertIn("preview", self.cli("restore", key).stdout.lower())
            self.assertFalse(wt.exists())
            self.cli("restore", key, "--apply")
            registered = str(wt) in [w["path"] for w in self.call("a.worktrees(sys.argv[1])", str(self.repo))]
            recovered_head = self.git("rev-parse", "HEAD", cwd=wt).strip()
            ignored_digest = hashlib.sha256(ignored.read_bytes()).digest()
            self.assertEqual((registered, recovered_head, ignored_digest), (True, saved_head, saved_digest))
            self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt).strip(), expected)
            self.assertEqual(self.git("status", "--porcelain", cwd=wt), "")

    def test_occupied_and_advanced_branch_requires_explicit_detached_path(self):
        key = self.save(self.wt)
        other = self.dev / "other"
        self.git("worktree", "add", str(other), "tasks/merged")
        args = ("restore", key, "--apply")
        self.assertEqual(self.cli(*args, check=False).returncode, 2)
        self.commit(other, "new", "newer work")
        new_head = self.git("rev-parse", "HEAD", cwd=other)
        self.git("switch", "--detach", cwd=other)
        for extra in ((), ("--detached",), ("--detached", "--to", str(self.wt)), ("--to", str(other))):
            self.assertEqual(self.cli(*args, *extra, check=False).returncode, 2)
        self.assertFalse(self.wt.exists())
        target = self.dev / "safe"
        self.cli(*args, "--detached", "--to", str(target))
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=target).strip(), "HEAD")
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=target).strip(), self.head)
        self.assertEqual(self.git("rev-parse", "tasks/merged"), new_head)
        self.assertEqual((other / "new").read_text(), "newer work")

    def test_missing_repository_and_changed_ref_never_create_destination(self):
        key = self.save(self.wt)
        moved = self.tmp / "lost"
        self.repo.rename(moved)
        self.assertEqual(self.cli("restore", key, "--apply", check=False).returncode, 2)
        moved.rename(self.repo)
        self.git("update-ref", f"refs/agent-cleanup/recovery/{key}", "HEAD~1")
        self.assertEqual(self.cli("restore", key, "--apply", check=False).returncode, 2)
        self.assertFalse(self.wt.exists())

    def test_worktree_private_refs_are_not_discarded(self):
        self.git("update-ref", "refs/worktree/private", "HEAD", cwd=self.wt)
        rows = self.scan("--only", "git", "--recent-hours", "0", "--quarantine")
        self.assertEqual(self.find(rows, "worktree", str(self.wt))["class"], "SKIP")

    def test_late_change_after_packaging_preserves_original_and_recovery(self):
        self.age(self.wt)
        args = self.select(self.wt)
        root = self.state / "recovery"
        publish = cleanup.recovery.write_record

        def advance(folder, record):
            publish(folder, record)
            if record["state"] == "verified":
                self.commit(self.wt, "new", "later")

        with patch.dict(os.environ, self.env, clear=True), patch.object(cleanup, "STATE_DIR", self.state), \
                patch.object(cleanup, "HOME", self.home), patch.object(cleanup.recovery, "write_record", advance):
            self.assertEqual(cleanup.main([*args, "--plan", self.plan_id]), 1)
        self.assertEqual((self.wt / "new").read_text(), "later")
        record, = json.loads(self.cli("history", "--json").stdout)["items"]
        self.assertEqual(record["state"], "needs-review")
        self.assertEqual((root / record["id"] / "payload/README.md").read_text(), "hello\n")
        self.assertEqual(self.git("rev-parse", "refs/agent-cleanup/recovery/" + record["id"]).strip(), self.head)

    def test_ignored_output_created_during_final_review_survives(self):
        self.age(self.wt)
        args = self.select(self.wt)
        reviewed = cleanup.reviewed
        output = self.wt / "dist/new"

        def write_late(entry, opts, targets):
            current = reviewed(entry, opts, targets)
            if (self.state / "recovery").exists():
                output.parent.mkdir()
                output.write_bytes(b"late")
            return current

        with patch.dict(os.environ, self.env, clear=True), patch.object(cleanup, "STATE_DIR", self.state), \
                patch.object(cleanup, "HOME", self.home), patch.object(cleanup, "reviewed", write_late):
            self.assertEqual(cleanup.main([*args, "--plan", self.plan_id]), 1)
        self.assertEqual(output.read_bytes(), b"late")

    def test_advanced_branch_during_restore_never_receives_old_files(self):
        key = self.save(self.wt)
        root = self.state / "recovery"
        record = cleanup.recovery.load_record(root, key)
        self.commit(self.repo, "new", "later")
        advanced = self.git("rev-parse", "HEAD").strip()

        def advance():
            self.git("update-ref", "refs/heads/tasks/merged", advanced, self.head)

        with patch.dict(os.environ, self.env, clear=True), self.assertRaises(ValueError):
            cleanup.recovery.restore_worktree(record, self.wt, root=root, apply=True, recheck=advance)
        self.assertFalse(self.wt.exists())
        self.assertEqual(self.git("rev-parse", "tasks/merged").strip(), advanced)

    def test_failed_restore_preserves_registered_checkout_and_recovery(self):
        key = self.save(self.wt)
        root = self.state / "recovery"
        record = cleanup.recovery.load_record(root, key)
        with patch.dict(os.environ, self.env, clear=True), patch("shutil.copyfileobj", side_effect=OSError("full")), \
                self.assertRaisesRegex(OSError, "full"):
            cleanup.recovery.restore_worktree(record, self.wt, root=root, apply=True)
        self.assertEqual(cleanup.recovery.load_record(root, key)["state"], "needs-review")
        row, = json.loads(self.cli("history", "--json").stdout)["items"]
        self.assertEqual(row["destination"], str(self.wt))
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.wt).strip(), self.head)
        self.assertEqual((root / key / "payload/README.md").read_text(), "hello\n")
        self.assertEqual(self.git("rev-parse", record["recovery_ref"]).strip(), self.head)

    def test_late_lock_branch_and_ignored_edit_preserve_original(self):
        path = self.wt / "node_modules/disposable"
        path.parent.mkdir()
        path.write_bytes(b"first")
        args = self.select(self.wt)
        with cleanup.recovery.claim(self.state, [self.repo]):
            self.assertNotEqual(self.cli(*args, check=False).returncode, 0)
        stamp = path.stat().st_mtime_ns
        path.write_bytes(b"later")
        os.utime(path, ns=(stamp, stamp))
        self.assertNotEqual(self.cli(*args, check=False).returncode, 0)
        self.assertEqual(path.read_bytes(), b"later")
        args = self.select(self.wt)
        self.git("worktree", "lock", str(self.wt))
        self.assertNotEqual(self.cli(*args, check=False).returncode, 0)
        self.git("worktree", "unlock", str(self.wt))
        self.commit(self.wt, "newer", "preserved")
        self.assertNotEqual(self.cli(*args, check=False).returncode, 0)
        self.assertEqual((self.wt / "newer").read_text(), "preserved")
        self.assertFalse((self.state / "recovery").exists())
