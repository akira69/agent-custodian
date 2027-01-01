"""Synthetic worker roots and disposable, local repositories only."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import checkout_evidence as evidence
import multica_live
import queue_git
import queue_worker
import worker_roots


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux worker descriptors")
class Checkout(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1").start()
        patch.object(worker_roots.LinuxProbe, "mount_id", return_value=1).start()
        self.roots = []
        for volume in ("one", "two"):
            path = self.root / volume
            path.mkdir()
            fd = os.open(path, os.O_PATH | os.O_DIRECTORY)
            self.addCleanup(os.close, fd)
            st = os.fstat(fd)
            self.roots.append(dict(fd=fd, root=str(path), volume=volume, role="scratch",
                                   filesystem_id=volume, identity=[1, st.st_dev, st.st_ino]))
        self.a = self.root / "one/A"
        self.b = self.root / "two/B"
        self.c = self.root / "two/C"
        self.a.mkdir()
        git(self.a, "init", "-q", "-b", "main")
        git(self.a, "config", "user.name", "Fixture")
        git(self.a, "config", "user.email", "test@example.org")
        (self.a / "file").write_text("tracked")
        (self.a / ".gitignore").write_text("ignored\n")
        git(self.a, "add", ".")
        git(self.a, "commit", "-qm", "initial")
        self.tip = git(self.a, "rev-parse", "HEAD")
        self.profile = dict(_worker_roots=self.roots, _multica_live=True, _scan_cache={})
        self.activity = Mock(return_value=[])

    def job(self, path):
        return dict(run_id=path.name, issue_id="issue", project_id="project",
                    status="completed", issue_state="completed", reasons=[],
                    lifecycle={key: not value[0] for key, value in multica_live.FLAGS.items()},
                    paths=[multica_live._bind(str(path), self.roots)])

    def scan(self, *paths):
        jobs = [self.job(p) for p in paths]
        results = evidence.inspect(jobs, queue_git.WorkerGit(self.profile), self.activity)
        return {Path(row["path"]).name: row for row in results.values()}

    def test_limit_reason(self):
        jobs = [self.job(self.a)]
        with patch.object(evidence, "MAX_ENTRIES", 1, create=True):
            rows = evidence.inspect(jobs, queue_git.WorkerGit(self.profile), self.activity)
        self.assertFalse(rows)
        self.assertTrue(jobs[0]["incomplete"])
        self.assertIn("too large", " ".join(jobs[0]["reasons"]))
        self.activity.assert_not_called()

    def test_transitive_alternate(self):
        git(self.root, "clone", "-q", "--shared", str(self.a), str(self.b))
        git(self.root, "clone", "-q", "--shared", str(self.b), str(self.c))
        for path in [self.b, self.c]:
            git(path, "remote", "remove", "origin")
        rows = self.scan(self.a, self.b, self.c)

        def providers(name):
            return {Path(p).name for p in rows[name]["providers"]}

        self.assertEqual(providers("C"), {"A", "B"})
        self.assertEqual(rows["C"]["local"]["tip"], self.tip)
        self.assertIn(self.tip, rows["C"]["objects"])
        self.assertIn(str(self.c), rows["A"]["consumers"])
        self.assertIn("alternate", " ".join(rows["A"]["reasons"]))
        self.assertFalse(rows["C"]["local"]["independent"])

    def test_equal_head(self):
        shutil.copytree(self.a, self.b)
        git(self.a, "update-ref", "refs/custom/rescue", self.tip)
        (self.a / "file").write_text("changed")
        (self.a / "ignored").write_text("keep")
        oid = git(self.a, "hash-object", "-w", "ignored")
        rows = self.scan(self.a, self.b)
        self.assertEqual(rows["A"]["local"]["tip"], rows["B"]["local"]["tip"])
        reasons = rows["A"]["reasons"]
        for expected in ("custom ref refs/custom/rescue", "unstaged file", "ignored ignored",
                         "dangling object " + oid):
            self.assertTrue(any(expected in r for r in reasons), (expected, reasons))
        self.assertNotEqual(rows["A"]["proof_id"], rows["B"]["proof_id"])

    def test_checkpoint_only(self):
        git(self.a, "commit", "-q", "--allow-empty", "-m", "second")
        head = git(self.a, "rev-parse", "HEAD")
        git(self.a, "remote", "add", "origin", "https://github.com/team/fixture.git")
        self.profile.update(_github=True, github_repositories=["team/fixture"])
        live = dict(default="main", branches={"main": {"tip": self.tip}, "save": {"tip": head}})
        with patch.object(queue_git.queue_github, "inventory", return_value=live) as remote:
            row = self.scan(self.a)["A"]
            remote.assert_called_once_with("team/fixture")
        self.assertTrue(row["checkpoints"]["save"]["contains"])
        self.assertFalse(row["remote_default"]["contains"])
        self.assertIn(head, row["remote_default"]["missing"])
        self.assertFalse(row["archive"]["verified"])

    def test_no_permission(self):
        git(self.a, "remote", "add", "origin", "https://github.com/team/fixture.git")
        with patch.object(queue_git.queue_github, "inventory") as remote:
            for enabled, names in [(False, ["team/fixture"]), (True, ["other/repo"])]:
                self.profile.update(_github=enabled, github_repositories=names)
                self.assertIsNone(self.scan(self.a)["A"]["remote_default"]["contains"])
            remote.assert_not_called()

    def test_held_or_conflicting_jobs_are_not_opened(self):
        for reason in ["retry", "app_owned", "queued_writer", "missing_project_id"]:
            job = self.job(self.a)
            job["reasons"] = [reason]
            with patch.object(os, "listdir", side_effect=AssertionError):
                self.assertEqual(evidence.inspect([job], queue_git.WorkerGit(self.profile), self.activity), {})
        nested = self.a / "nested"
        nested.mkdir()
        with patch.object(os, "listdir", side_effect=AssertionError):
            self.assertEqual(self.scan(self.a, nested), {})

    def test_worktree_and_nested_clone(self):
        git(self.a, "worktree", "add", "-q", "-b", "linked", str(self.b))
        git(self.a, "clone", "-q", "--no-local", str(self.a), "nested")
        rows = self.scan(self.a, self.b)
        self.assertIn(str(self.a), rows["B"]["providers"])
        self.assertIn(str(self.b), rows["A"]["consumers"])
        self.assertIn(str(self.a), rows["nested"]["providers"])
        self.assertIn("nested", " ".join(rows["A"]["reasons"]))

    def test_status_and_locks(self):
        (self.a / "file").write_text("stage")
        git(self.a, "add", "file")
        (self.a / "file").chmod(0o755)
        (self.a / "new").write_text("untracked")
        (self.a / ".keep").touch()
        (self.a / ".git/index.lock").touch()
        self.activity.return_value = ["open handle"]
        row = self.scan(self.a)["A"]
        for reason in ("staged file", "unstaged file", "untracked new", ".keep", "index.lock", "open handle"):
            self.assertIn(reason, " ".join(row["reasons"]))
        self.assertTrue(row["files"]["file"]["tracked"])

    def test_no_traversal_after_redirect_or_mount_change(self):
        (self.a / "link").symlink_to(self.root)
        with patch.object(queue_git.WorkerGit, "read", side_effect=AssertionError):
            row = self.scan(self.a)["A"]
            self.assertIn("link", " ".join(row["reasons"]))
            with patch.object(worker_roots.LinuxProbe, "mount_id", side_effect=lambda fd:
                              2 if Path(os.readlink(f"/proc/self/fd/{fd}")).name == ".git" else 1):
                row = self.scan(self.a)["A"]
                self.assertIn(".git", " ".join(row["reasons"]))

    def test_missing_head_and_unknown_provider(self):
        git(self.root, "init", "-q", str(self.b))
        (self.a / ".git/objects/info/alternates").write_text("/unverified/objects\n")
        rows = self.scan(self.a, self.b)
        self.assertIn("HEAD", " ".join(rows["B"]["reasons"]))
        self.assertIn("alternate", " ".join(rows["A"]["reasons"]))

    def test_worker_rows_are_compact_and_read_only(self):
        job = self.job(self.a)
        source = dict(jobs=[job], revision="fixed", errors=[])
        with patch.object(multica_live, "collect", return_value=source), patch.object(
                queue_worker, "activity", return_value=[]):
            run, row = queue_worker.scan(self.profile)
        self.assertEqual(run["kind"], "worker-run")
        self.assertEqual(row["kind"], "worker-checkout")
        self.assertNotIn("files", row)
        self.assertNotIn("objects", row)
        self.assertEqual(row["action"], "")
        self.assertEqual(row["savings"], 0)
        self.assertIn(row["identity"], self.profile["_scan_cache"]["checkouts"])

    def test_sibling_evidence_and_shared_output(self):
        wrapper = self.a.parent / "job"
        wrapper.mkdir()
        self.a = self.a.rename(wrapper / "A")
        (self.a.parent / "delivery.txt").write_text("outcome")
        os.link(self.a / "file", self.a.parent / "shared")
        row = self.scan(wrapper)["A"]
        self.assertIn("delivery.txt", " ".join(row["reasons"]))
        self.assertIn("hard link", " ".join(row["reasons"]))
        self.assertFalse(row["local"]["independent"])

    def test_stash_reflog_and_hidden_changes_are_read_only(self):
        shutil.copytree(self.a, self.b)
        (self.a / "file").write_text("local")
        git(self.a, "stash", "push", "-q")
        git(self.a, "update-index", "--assume-unchanged", "file")
        (self.a / "file").write_text("changed")
        index = self.a / ".git/index"
        before = index.stat().st_ctime_ns
        row = self.scan(self.a, self.b)["A"]
        self.assertEqual(index.stat().st_ctime_ns, before)
        for reason in ("reflogs differ", "stash ", "unstaged file", "index differs"):
            self.assertIn(reason, " ".join(row["reasons"]))

    def test_unsafe_config_or_partial_history_blocks_plumbing(self):
        git(self.a, "config", "include.path", "/unverified/config")
        shutil.copytree(self.a, self.b)
        git(self.b, "config", "--unset", "include.path")
        (self.b / ".git/shallow").write_text(self.tip + "\n")
        rows = self.scan(self.a, self.b)
        self.assertTrue(rows["A"]["incomplete"])
        self.assertIn("shallow", " ".join(rows["B"]["reasons"]))
        self.assertFalse(rows["B"]["local"]["independent"])

    def test_path_replaced_before_git(self):
        def swap(path):
            self.a.rename(self.b)
            self.a.symlink_to(self.b)
            return []

        self.activity.side_effect = swap
        with patch.object(queue_git.WorkerGit, "read", side_effect=AssertionError):
            self.assertTrue(self.scan(self.a)["A"]["incomplete"])

    def test_same_binding_two_jobs_or_missing_ownership(self):
        job = self.job(self.a)
        with patch.object(os, "listdir", side_effect=AssertionError):
            self.assertFalse(evidence.inspect([job, dict(job)], queue_git.WorkerGit(self.profile), self.activity))
            job = self.job(self.a)
            del job["lifecycle"]["ownership_released"]
            self.assertFalse(evidence.inspect([job], queue_git.WorkerGit(self.profile), self.activity))
            self.assertTrue(job["reasons"])

    def test_unknown_remote_tip_has_no_guessed_containment(self):
        git(self.a, "remote", "add", "origin", "https://github.com/team/fixture.git")
        self.profile.update(_github=True, github_repositories=["team/fixture"])
        live = dict(default="main", branches={"main": {"tip": "b" * 40}})
        with patch.object(queue_git.queue_github, "inventory", return_value=live):
            row = self.scan(self.a)["A"]
        self.assertIsNone(row["remote_default"]["contains"])
        self.assertIn("unavailable", " ".join(row["reasons"]))

    def test_local_only_ref_with_merged_head(self):
        git(self.a, "checkout", "-qb", "rescue")
        git(self.a, "commit", "-q", "--allow-empty", "-m", "only here")
        unique = git(self.a, "rev-parse", "HEAD")
        git(self.a, "checkout", "-q", "main")
        git(self.a, "remote", "add", "origin", "https://github.com/team/fixture.git")
        self.profile.update(_github=True, github_repositories=["team/fixture"])
        live = dict(default="main", branches={"main": {"tip": self.tip}})
        with patch.object(queue_git.queue_github, "inventory", return_value=live):
            row = self.scan(self.a)["A"]
        self.assertTrue(row["remote_default"]["contains"])
        self.assertIn(unique, row["remote_default"]["missing"])
        self.assertIn("refs/heads/rescue", " ".join(row["reasons"]))

    def test_relative_alternate_and_local_edit(self):
        git(self.root, "clone", "-q", "--shared", str(self.a), str(self.b))
        git(self.b, "remote", "remove", "origin")
        objects = self.b / ".git/objects"
        (objects / "info/alternates").write_text(os.path.relpath(self.a / ".git/objects", objects) + "\n")
        (self.b / "file").write_text("diff")
        git(self.b, "update-ref", "refs/custom/save", self.tip)
        rows = self.scan(self.b, self.a)
        self.assertIn(str(self.a), rows["B"]["providers"])
        self.assertIn("unstaged file", " ".join(rows["B"]["reasons"]))
        self.assertIn("custom ref refs/custom/save", " ".join(rows["B"]["reasons"]))

    def test_stable_proof_and_moved_checkout(self):
        first = self.scan(self.a)["A"]
        second = self.scan(self.a)["A"]
        self.assertTrue(first["local"]["independent"])
        self.assertEqual(first["proof_id"], second["proof_id"])
        self.assertFalse(first["reasons"])
        (self.a / "file").chmod(0o755)
        self.assertNotEqual(first["proof_id"], self.scan(self.a)["A"]["proof_id"])

    def test_submodule_gitlink_held(self):
        git(self.a, "update-index", "--add", "--cacheinfo", f"160000,{self.tip},module")
        row = self.scan(self.a)["A"]
        self.assertIn("submodule module", " ".join(row["reasons"]))

    def test_git_never_follows_config_replacement(self):
        def replace(path):
            config = path / ".git/config"
            config.rename(self.root / "other")
            config.symlink_to(self.root / "other")
            return []

        self.activity.side_effect = replace
        with patch.object(queue_git.WorkerGit, "read", side_effect=AssertionError):
            self.assertTrue(self.scan(self.a)["A"]["incomplete"])

    def test_unreported_borrower_holds_provider_without_entering_it(self):
        git(self.root, "clone", "-q", "--shared", str(self.a), str(self.b))
        original = os.listdir

        def guarded(directory):
            # Checking the enrolled container is allowed. B has no release.
            self.assertFalse(Path(directory).resolve().is_relative_to(self.b))
            return original(directory)

        with patch.object(os, "listdir", side_effect=guarded):
            rows = self.scan(self.a)
        self.assertEqual(set(rows), {"A"})
        self.assertTrue(rows["A"]["incomplete"])
        self.assertIn("unreported", " ".join(rows["A"]["reasons"]))
        self.assertIn(str(self.b.parent), " ".join(rows["A"]["reasons"]))

    def test_nested_checkout_missing_git_directory_never_inherits_parent(self):
        for name in ("objects", "refs"):
            with self.subTest(name=name):
                child = self.a / name
                git(self.a, "init", "-q", "-b", "main", name)
                (child / ".git" / name).rename(self.root / name)
                row = self.scan(self.a)[name]
                self.assertTrue(row["incomplete"])
                self.assertIsNone(row["local"]["tip"])
                self.assertEqual(row["objects"], [])
                self.assertIn(str(child / ".git" / name), " ".join(row["reasons"]))

    def test_git_plumbing_refuses_ancestor_discovery(self):
        child = self.a / "child"
        child.mkdir()
        fd = os.open(child, os.O_PATH | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with self.assertRaises(ValueError):
            queue_git.WorkerGit(self.profile).read(fd, "rev-parse", "--verify", "HEAD")
