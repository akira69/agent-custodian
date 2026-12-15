"""Disposable regression fixtures for audit, fetch and rescue failures."""
import json
import os
import subprocess
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from test_agent_cleanup import OLD, Fixture, cleanup


class ApplyGuards(Fixture):
    def archives(self):
        paths = [self.dev / name for name in ("a.zip", "b.zip")]
        for path in paths:
            path.write_bytes(b"keep")
            os.utime(path, (OLD, OLD))
        self.assertEqual(len(self.scan("--only", "archives")), 2)
        self.log = self.tmp / "state/agent-cleanup/history.jsonl"
        return paths

    def test_unsafe_log(self):
        paths = self.archives()
        outside = self.tmp / "outside"
        outside.write_bytes(b"untouched")
        os.link(outside, self.log)
        self.assertEqual(self.cli("apply", "--dry-run", "1").returncode, 0)
        self.assertNotEqual(self.cli("apply", "1", check=False).returncode, 0)
        self.assertEqual(outside.read_bytes(), b"untouched")
        self.assertTrue(all(p.read_bytes() == b"keep" for p in paths))

    @unittest.skipIf(os.name == "nt", "POSIX modes and symlinks")
    def test_public_and_symlink_logs(self):
        paths = self.archives()
        self.log.touch()
        self.log.chmod(0o644)
        self.assertNotEqual(self.cli("apply", "1", check=False).returncode, 0)
        self.log.unlink()
        self.log.symlink_to(self.tmp / "missing")
        self.assertNotEqual(self.cli("apply", "1", check=False).returncode, 0)
        self.assertFalse(self.log.exists())
        self.assertTrue(all(p.exists() for p in paths))

    def test_unavailable_log(self):
        paths = self.archives()
        self.log.mkdir()
        self.assertNotEqual(self.cli("apply", "1", check=False).returncode, 0)
        self.assertTrue(all(p.exists() for p in paths))

    def test_successful_log(self):
        paths = self.archives()
        for number in ("1", "2"):
            self.assertEqual(self.cli("apply", number).returncode, 0)
        self.assertFalse(any(p.exists() for p in paths))
        self.assertEqual([json.loads(s)["ok"] for s in self.log.read_text().splitlines()], [True, True])
        if os.name != "nt":
            self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)

    def test_late_audit_failure_stops_batch(self):
        paths = self.archives()
        output = StringIO()
        with patch.dict(os.environ, self.env, clear=True), patch.object(cleanup, "STATE_DIR", self.log.parent), \
                patch.object(cleanup, "LOG_FILE", self.log), redirect_stdout(output), \
                patch.object(os, "fsync", side_effect=OSError("disk full")):
            status = cleanup.main(["apply", "--plan", self.plan_id, "1", "2"])
        self.assertEqual(status, 1)
        self.assertIn("audit", output.getvalue())
        self.assertIn("applied", output.getvalue())
        self.assertEqual(sum(p.exists() for p in paths), 1)

    @unittest.skipIf(os.name == "nt", "POSIX rename of an open file")
    def test_log_swap_never_appends_to_replacement(self):
        paths = self.archives()
        original = cleanup.execute_measured

        def swap(*args):
            result = original(*args)
            self.log.rename(self.log.with_suffix(".saved"))
            self.log.write_bytes(b"replacement")
            return result

        with patch.dict(os.environ, self.env, clear=True), patch.object(cleanup, "STATE_DIR", self.log.parent), \
                patch.object(cleanup, "LOG_FILE", self.log), patch.object(cleanup, "execute_measured", swap):
            status = cleanup.main(["apply", "--plan", self.plan_id, "1", "2"])
        self.assertEqual(status, 1)
        self.assertEqual(self.log.read_bytes(), b"replacement")
        self.assertEqual(sum(p.exists() for p in paths), 1)

    def test_fetch_failure(self):
        good = self.dev / "good"
        self.sh("git", "clone", "-q", str(self.origin), str(good))
        for repo in (good, self.repo):
            self.git("branch", "merged", cwd=repo)
        self.git("remote", "set-url", "origin", str(self.tmp / "missing"))
        result = self.cli("scan", "--root", str(self.dev), "--fetch", "--only", "git", "--json")
        self.assertIn("incomplete", result.stderr)
        rows = json.loads(result.stdout)["items"]
        self.assertEqual(self.find(rows, "repo", str(self.repo))["class"], "SKIP")
        self.assertEqual(self.find(rows, "branch", "merged")["repo"], str(good))

    def test_timeout(self):
        output = StringIO()
        original = cleanup.run_archive.run_tool

        def timeout(args, **kwargs):
            if "fetch" in args:
                raise subprocess.TimeoutExpired(args, 120)
            return original(args, **kwargs)

        with patch.dict(os.environ, self.env, clear=True), redirect_stdout(output), \
                patch.object(cleanup, "STATE_DIR", self.tmp / "state/agent-cleanup"), \
                patch.object(cleanup.run_archive, "run_tool", timeout):
            cleanup.main(["scan", "--repo", str(self.repo), "--only", "git", "--fetch", "--json"])
        rows = json.loads(output.getvalue())["items"]
        self.assertIn("incomplete", self.find(rows, "repo", str(self.repo))["note"])

    def check_pin(self, detached):
        wt = self.worktree("task", "topic")
        if detached:
            self.git("checkout", "--detach", "-q", cwd=wt)
        self.commit(wt, "work", "unique", old=True)
        tip = self.git("rev-parse", "HEAD", cwd=wt).strip()
        if not detached:
            self.git("merge", "--squash", "topic")
            self.git("commit", "-qm", "combined")
            self.git("push", "-q", "origin", "main")
        self.age(wt)
        prefix = "task" if detached else "branches/topic"
        ref = f"refs/agent-cleanup/{prefix}-{tip[:10]}"
        pin = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", ref, pin)
        row = self.find(self.scan("--only", "git"), "worktree", str(wt))
        self.assertEqual(self.cli("apply", str(row["id"])).returncode, 1)
        self.assertEqual(self.git("rev-parse", ref).strip(), pin)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=wt).strip(), tip)
        self.assertEqual((wt / "work").read_text(), "unique")
        self.git("update-ref", ref, tip, pin)
        row = self.find(self.scan("--only", "git"), "worktree", str(wt))
        self.assertEqual(self.cli("apply", str(row["id"])).returncode, 0)
        self.assertFalse(wt.exists())
        self.assertEqual(self.git("rev-parse", ref).strip(), tip)

    def test_branch_pin(self):
        self.check_pin(False)

    def test_detached_pin(self):
        self.check_pin(True)
