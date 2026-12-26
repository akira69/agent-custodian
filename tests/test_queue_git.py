"""Private Git fixtures with simulated GitHub transport and ownership changes."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/cleanup/scripts"))
import agent_cleanup
import queue_core
import run_archive

import queue_git


def git(repo, *args):
    return subprocess.check_output(
        ["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull, *args], text=True
    ).strip()


def finding(rows, name="done", kind="local-branch"):
    (row,) = [item for item in rows if item["name"] == name and item["kind"] == kind]
    return row


def branch(name, tip, protected=False):
    return {"name": name, "commit": {"sha": tip}, "protected": protected}


class GitQueue(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.state = self.root / "private"
        self.queue = self.state / "queue" / "profile"
        for directory in (self.state, self.queue.parent, self.queue):
            directory.mkdir(mode=0o700)
        for hook in (
            patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1"),
            patch.object(agent_cleanup, "STATE_DIR", self.state),
            patch.object(agent_cleanup, "protected_paths", return_value={self.state}),
        ):
            hook.start()
            self.addCleanup(hook.stop)
        git(self.root, "init", "-q", "-b", "main", "repo")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "test@example.org")
        (self.repo / ".gitignore").write_text("ignored\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-qm", "first")
        self.tip = git(self.repo, "rev-parse", "HEAD")
        git(self.repo, "branch", "done")
        self.base = self.commit()
        self.profile = {
            "_state": str(self.queue),
            "_github": False,
            "_remote": False,
            "roots": [str(self.repo)],
            "repositories": [str(self.repo)],
            "bases": {str(self.repo): "main"},
            "protected_branches": [],
            "protected_paths": [],
            "managed_roots": [],
            "github_repositories": [],
            "task_roots": [],
        }
        self.network = []
        self.before_push = None
        self.bare = self.root / "remote.git"
        self.tool = run_archive.run_tool
        hook = patch.object(run_archive, "run_tool", side_effect=self.transport)
        hook.start()
        self.addCleanup(hook.stop)

    def commit(self):
        git(self.repo, "commit", "--allow-empty", "-qm", "change " + git(self.repo, "branch", "--show-current"))
        return git(self.repo, "rev-parse", "HEAD")

    def github(self):
        git(self.repo, "remote", "add", "origin", "https://github.com/ORG/project.git")
        self.profile.update(_github=True, _remote=True, github_repositories=["org/Project"])
        self.info = {
            "fork": False,
            "id": 7,
            "full_name": "Org/Project",
            "default_branch": "main",
            "permissions": {"push": True},
        }
        self.branches = [branch("main", self.base, True), branch("done", self.tip)]
        self.rules = []
        self.prs = []
        self.extra = {}

    def transport(self, args, **kwargs):
        if args[0] == "gh":
            self.network.append(args)
            self.assertEqual(args[1], "api")
            self.assertIn("github.com", args)
            url = urlsplit(next(a for a in args if a.lstrip("/").startswith("repos/")))
            self.assertTrue(url.path.lstrip("/").lower().startswith("repos/org/project"))
            key = url.path.lstrip("/")[len("repos/org/project") :].lstrip("/")
            params = parse_qs(url.query)
            page = int(params.get("page", ["1"])[0])
            value = self.extra.get(
                (key, page),
                {
                    "": self.info,
                    "branches": self.branches,
                    "pulls": self.prs,
                    "rulesets": self.rules,
                }.get(key),
            )
            if key == "pulls":
                self.assertEqual(params["state"], ["all"])
            if isinstance(value, list):
                self.assertEqual(params["per_page"], ["100"])
                value = value[(page - 1) * 100 : page * 100]
            if isinstance(value, subprocess.CompletedProcess):
                return value
            if value is None:
                return subprocess.CompletedProcess(args, 1, b"", b"private access failure")
            return subprocess.CompletedProcess(args, 0, json.dumps(value).encode(), b"")
        if args[0] == "git" and ("push" in args or "fetch" in args):
            self.assertTrue(self.bare.exists(), "unexpected network operation")
            self.assertTrue(any(a.lower() == "https://github.com/org/project.git" for a in args))
            if "push" in args and self.before_push:
                self.before_push()
            args = [str(self.bare) if a.startswith("https://") else a for a in args]
        return self.tool(args, **kwargs)

    def scan(self):
        rows = queue_git.scan(self.profile, github=self.profile["_github"])
        for row in rows:
            queue_core._finding("git", row, self.profile)
        return rows

    def test_auto_delete_setting_is_advisory_and_per_repository(self):
        self.github()
        self.profile["github_repositories"].append("Org/PROJECT")
        self.assertFalse(any(r["kind"] == "github-auto-delete" for r in queue_git.scan(self.profile)))
        self.assertFalse(self.network)
        for value, status in [(False, "investigate"), (True, "keep"), ("false", "unknown"), (None, "unknown")]:
            with self.subTest(value=value):
                if value is None:
                    self.info.pop("delete_branch_on_merge")
                else:
                    self.info["delete_branch_on_merge"] = value
                rows = self.scan()
                setting, = [r for r in rows if r["kind"] == "github-auto-delete"]
                self.assertEqual(setting["project"], "org/project")
                self.assertEqual(setting["status"], status)
                self.assertIs(setting["delete_branch_on_merge"], value if type(value) is bool else None)
                self.assertEqual((setting["action"], setting["savings"]), ("", 0))
                self.assertEqual(finding(rows, kind="remote-branch")["action"], "remove-remote" if os.name == "posix" else "")

    def review(self, operation, **options):
        path = self.root / "review.json"
        if not path.exists():
            config = {k: v for k, v in self.profile.items() if not k.startswith("_")}
            queue_core._write(path, dict(version=1, **config))
            self.profile["_state"] = str(self.state / "queue" / queue_core._digest(str(path))[:24])
        opts = SimpleNamespace(operation=operation, profile=path, github=False, remote=False, **options)
        result = queue_core.run(opts, self.state)
        self.assertFalse(result.get("partial") or result.get("failed"), result.get("sources", result))
        return result

    def checkout(self):
        linked = self.root / "trees" / "checkout"
        git(self.repo, "worktree", "add", "-q", str(linked), "done")
        self.profile["roots"].append(str(linked.parent))
        return linked

    def complete_checkout(self):
        row = finding(self.review("scan")["items"], kind="worktree")
        self.review("complete", ids=[row["id"]])
        return finding(self.review("scan")["items"], kind="worktree")

    def pull(self, name="done", state="closed", merged=True, owner="Org/Project", base="main", tip=None):
        return {
            "number": 5,
            "html_url": "https://github.com/Org/Project/pull/5",
            "state": state,
            "draft": state == "open",
            "merged_at": "2025-04-05T13:42:00Z" if merged else None,
            "merge_commit_sha": self.base if merged else None,
            "head": {"ref": name, "sha": tip or self.tip, "repo": {"full_name": owner}},
            "base": {"ref": base, "repo": {"full_name": "Org/Project"}},
        }

    def test_review_never_mutates_and_local_restore_requires_absence(self):
        git(self.repo, "config", "branch.done.remote", ".")
        git(self.repo, "config", "branch.done.merge", "refs/heads/main")
        before = git(self.repo, "show-ref")
        row = finding(self.scan())
        self.assertEqual((row["ahead"], row["behind"], row["savings"]), (0, 1, 0))
        if os.name != "posix":
            self.assertFalse(row["action"])
            queued = finding(self.review("scan")["items"])
            self.assertFalse(queued["action"])
            with self.assertRaises(ValueError):
                self.review("preview", ids=[queued["id"]], action="remove-local")
            self.assertEqual(git(self.repo, "show-ref"), before)
            return
        self.assertEqual(row["action"], "remove-local")
        self.assertEqual(git(self.repo, "show-ref"), before)
        self.assertEqual(self.network, [])
        result = queue_git.apply(row, self.profile)
        self.assertEqual(git(self.repo, "rev-parse", result["rescue"]), self.tip)
        self.assertNotIn("refs/heads/done", git(self.repo, "show-ref"))
        restore = finding(self.scan(), kind="restore-local")
        self.assertEqual(restore["tracking"]["remote"], ".")
        git(self.repo, "branch", "done")
        with self.assertRaises(ValueError):
            queue_git.apply(restore, self.profile)
        git(self.repo, "update-ref", "-d", "refs/heads/done")
        queue_git.apply(finding(self.scan(), kind="restore-local"), self.profile)
        self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)

    def test_stale_target_and_tip_and_forged_row_refused(self):
        row = finding(self.scan())
        for stale in (dict(row, name="main"), dict(row, tip=self.base)):
            with self.assertRaises(ValueError):
                queue_git.apply(stale, self.profile)
        self.commit()
        with self.assertRaises(ValueError):
            queue_git.apply(row, self.profile)
        self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)

    def test_named_holds_and_operations(self):
        self.profile["protected_branches"] = ["pin/*"]
        names = ["Release/2", "backup-test", "recovery/x", "dev", "pin/topic", "prod"]
        for name in names:
            git(self.repo, "branch", name)
        rows = self.scan()
        for name in names + ["main"]:
            self.assertEqual(finding(rows, name)["status"], "keep")
        (self.repo / ".git/rebase-merge").mkdir()
        self.assertFalse(finding(self.scan())["action"])

    @unittest.skipUnless(os.name == "posix", "Git mutation requires verified POSIX ownership")
    def test_repository_markers_hold_branches_and_invalidate_preview(self):
        row = finding(self.review("scan")["items"])
        selection = dict(ids=[row["id"]], action="remove-local")
        digest = self.review("preview", **selection)["digest"]
        for marker in (".pending", ".pin"):
            with self.subTest(marker=marker):
                hold = self.repo / marker
                hold.touch()
                self.assertFalse(finding(self.scan())["action"])
                with self.assertRaises(ValueError):
                    self.review("apply", approve=digest, **selection)
                with self.assertRaises(ValueError):
                    queue_git.apply(row, self.profile)
                self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)
                hold.unlink()

    @patch.object(run_archive, "idle", return_value=True)
    def test_checkout_requires_parent_root_even_inside_authorized_repository(self, _):
        linked = self.repo / "checkout"
        git(self.repo, "worktree", "add", "-q", str(linked), "done")
        for roots in ([], [str(linked)], [str(self.repo), str(linked)]):
            with self.subTest(roots=roots):
                self.profile["roots"] = roots
                row = finding(self.scan(), kind="worktree")
                self.assertFalse(row.get("owner_eligible"))
                self.assertFalse(row["action"])
                if os.name == "posix":
                    self.assertIn("parent", row["reason"].lower())

    @patch.object(run_archive, "idle", return_value=True)
    def test_checkout_must_preserve_nested_scan_roots(self, _):
        linked = self.checkout()
        self.profile["generated_roots"] = [str(linked)]
        self.assertFalse(finding(self.scan(), kind="worktree").get("owner_eligible"))

    @patch.object(run_archive, "idle", return_value=True)
    @unittest.skipUnless(os.name == "posix", "Git mutation requires verified POSIX ownership")
    def test_fresh_queue_quarantine_rescan_and_restore(self, _):
        linked = self.checkout()
        row = self.complete_checkout()
        for action in ("remove-worktree", "restore-worktree"):
            selection = dict(ids=[row["id"]], action=action)
            digest = self.review("preview", **selection)["digest"]
            if action == "remove-worktree":
                self.assertFalse((self.state / "host-id").exists())
            self.review("apply", approve=digest, **selection)
            self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)
            if action == "remove-worktree":
                self.assertFalse(linked.exists())
                (row,) = [r for r in self.review("scan")["items"] if r["action"] == "restore-worktree"]
        self.assertEqual(git(linked, "rev-parse", "HEAD"), self.tip)

    @patch.object(run_archive, "idle", return_value=True)
    @unittest.skipUnless(os.name == "posix", "Git mutation requires verified POSIX ownership")
    def test_external_link_blocks_completed_checkout_after_preview(self, _):
        linked = self.checkout()
        other = self.root / "outputs"
        other.mkdir()
        self.profile["generated_roots"] = [str(other)]
        row = self.complete_checkout()
        selection = dict(ids=[row["id"]], action="remove-worktree")
        digest = self.review("preview", **selection)["digest"]
        (other / "depends-on").symlink_to(linked / ".gitignore")
        self.assertFalse(finding(self.scan(), kind="worktree")["action"])
        with self.assertRaises(ValueError):
            self.review("apply", approve=digest, **selection)
        with self.assertRaises(ValueError):
            queue_git.apply(row, self.profile)
        self.assertTrue(linked.is_dir())

    def test_symlink_alias_deduplicated_and_checked_out_branch_kept(self):
        alias = self.root / "alias"
        alias.symlink_to(self.repo, target_is_directory=True)
        self.profile["repositories"].append(str(alias))
        linked = self.checkout()
        checked_out = finding(self.scan())
        self.assertFalse(checked_out["action"])
        if os.name == "posix":
            self.assertEqual(checked_out["status"], "keep")
        self.profile["repositories"].remove(str(alias))
        for name in ("ignored", ".active", "dirty"):
            (linked / name).touch()
            row = finding(self.scan(), kind="worktree")
            self.assertFalse(row.get("owner_eligible"))
            if name != ".active" and os.name == "posix":
                self.assertIn("ignored", row["reason"])
            (linked / name).unlink()
        self.profile["managed_roots"].append(str(linked))
        self.assertFalse(finding(self.scan(), kind="worktree").get("owner_eligible"))

    @unittest.skipUnless(os.name == "posix", "Personal Git owner completion needs POSIX identity")
    def test_personal_worktree_requires_completion_and_quarantine_retains_branch(self):
        linked = self.checkout()
        with patch.object(run_archive, "idle", return_value=True):
            row = finding(self.scan(), kind="worktree")
            self.assertTrue(row["owner_eligible"])
            self.assertFalse(row["action"])
            queue_core._write(self.queue / "completed.json", {str(linked): {"evidence": queue_core._owner(row)}})
            approved = finding(self.scan(), kind="worktree")
            self.assertEqual(approved["action"], "remove-worktree")
            with patch.object(run_archive, "idle", return_value=False):
                self.assertFalse(finding(self.scan(), kind="worktree")["action"])
            queue_git.apply(approved, self.profile)
        self.assertFalse(linked.exists())
        self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)
        self.assertTrue(list((self.state / "recovery").glob("*/manifest.json")))

    def test_github_opt_in_identity_divergence_and_fork(self):
        self.github()
        self.profile["_github"] = False
        self.assertFalse(finding(self.scan())["action"])
        self.assertFalse(self.network)
        self.profile["_github"] = True
        self.prs = [self.pull(owner="fork/project", state="open", merged=False)]
        rows = self.scan()
        self.assertFalse(finding(rows)["action"])
        self.assertFalse(finding(rows, kind="remote-branch")["action"])
        self.prs = []
        self.branches[1] = branch("done", self.base)
        self.assertFalse(any(r["action"] for r in self.scan()))
        self.info["full_name"] = "fork/project"
        self.assertTrue(any(r.get("incomplete") for r in self.scan()))

    def test_pagination_local_only_remote_only_and_unrepresented(self):
        self.github()
        self.branches = [self.branches[0]] + [branch(f"release/{i}", self.tip) for i in range(99)]
        self.branches.append(branch("other", self.tip))
        rows = self.scan()
        self.assertEqual(finding(rows)["pair"], "local-only")
        self.assertEqual(finding(rows, "other", "remote-branch")["action"], "remove-remote" if os.name == "posix" else "")
        self.profile.update(repositories=[], roots=[])
        rows = self.scan()
        self.assertFalse(finding(rows, "other", "remote-branch")["action"])
        self.extra["branches", 2] = None
        self.assertTrue(any(r.get("incomplete") for r in self.scan()))

    def test_policy_or_pagination_failure_blocks_local_side(self):
        self.github()
        for key in ["rulesets", "pulls", "branches"]:
            self.extra = {(key, 1): None}
            rows = self.scan()
            self.assertFalse(finding(rows)["action"])
            self.assertTrue(any(r.get("incomplete") for r in rows))
            self.assertNotIn("private access failure", str(rows))

    def test_protection_rules_and_draft_base_or_head(self):
        self.github()
        self.branches[1]["protected"] = True
        self.assertFalse(any(r["action"] for r in self.scan()))
        self.branches[1]["protected"] = False
        self.rules = [{"id": 3, "target": "branch", "enforcement": "active"}]
        self.extra["rules/branches/done", 1] = [{"type": "deletion"}]
        self.assertFalse(any(r["action"] for r in self.scan()))
        self.rules = []
        for name, base in (("stack", "done"), ("done", "main")):
            self.prs = [self.pull(name, "open", False, base=base)]
            self.assertFalse(any(r["action"] for r in self.scan()))

    def test_squash_requires_exact_repository_head_target_and_reachable_merge(self):
        self.github()
        git(self.repo, "switch", "-q", "done")
        self.tip = self.commit()
        git(self.repo, "switch", "-q", "main")
        self.branches[1] = branch("done", self.tip)
        for pr in [
            self.pull(owner="fork/project"),
            self.pull(merged=False),
            self.pull(base="another"),
            self.pull(tip=self.base),
            dict(self.pull(), merge_commit_sha=self.tip),
        ]:
            self.prs = [pr]
            self.assertFalse(any(r["action"] for r in self.scan()), pr)
        self.prs = [self.pull()]
        row = finding(self.scan())
        self.assertEqual(row["action"], "remove-local" if os.name == "posix" else "")
        self.assertIn("PR merged", row["history"])
        self.assertEqual(row["ahead"], 1)

    def test_duplicate_clone_blocks_remote_removal(self):
        self.github()
        clone = self.root / "other"
        git(self.root, "clone", "-q", str(self.repo), str(clone))
        git(clone, "remote", "set-url", "origin", "git@github.com:org/PROJECT.git")
        self.profile["roots"].append(str(clone))
        self.assertFalse(any(r["action"] for r in self.scan()))

    @unittest.skipUnless(os.name == "posix", "Git mutation requires verified POSIX ownership")
    def test_remote_lease_race_and_restore(self):
        self.github()
        git(self.root, "clone", "--bare", "-q", str(self.repo), str(self.bare))
        git(self.repo, "branch", "-D", "done")
        self.profile["_remote"] = False
        self.assertFalse(finding(self.scan(), kind="remote-branch")["action"])
        self.profile["_remote"] = True
        row = finding(self.scan(), kind="remote-branch")
        self.before_push = lambda: git(self.bare, "update-ref", "refs/heads/done", self.base)
        with self.assertRaises(ValueError):
            queue_git.apply(row, self.profile)
        self.assertEqual(git(self.bare, "rev-parse", "done"), self.base)
        self.before_push = None
        git(self.bare, "update-ref", "refs/heads/done", self.tip)
        queue_git.apply(row, self.profile)
        self.assertNotIn("refs/heads/done", git(self.bare, "show-ref"))
        self.branches.pop()
        restores = [r for r in self.scan() if r["action"] == "restore-remote"]
        self.assertEqual(len(restores), 1)
        self.profile["_remote"] = False
        with self.assertRaises(ValueError):
            queue_git.apply(restores[0], self.profile)
        self.profile["_remote"] = True
        queue_git.apply(restores[0], self.profile)
        self.assertEqual(git(self.bare, "rev-parse", "done"), self.tip)

    def test_ambiguous_second_clone_and_hidden_push_rewrite_block_both_sides(self):
        self.github()
        git(self.repo, "config", "url.https://other.invalid/.pushInsteadOf", "https://github.com/org/")
        self.assertFalse(any(r["action"] for r in self.scan()))
        git(self.repo, "config", "--unset", "url.https://other.invalid/.pushInsteadOf")
        self.assertEqual(bool(finding(self.scan())["action"]), os.name == "posix")
        clone = self.root / "second"
        git(self.root, "clone", "-q", str(self.repo), str(clone))
        git(clone, "remote", "add", "upstream", "https://github.com/org/project")
        self.profile["roots"].append(str(clone))
        self.assertFalse(any(r["action"] for r in self.scan()))

    def test_untrusted_local_credential_helper_never_authorizes_transport(self):
        self.github()
        git(self.repo, "config", "credential.helper", "!exit 1")
        self.assertFalse(finding(self.scan(), kind="remote-branch")["action"])

    def test_stale_cache_and_missing_pr_page_explain_holds(self):
        self.github()
        git(self.repo, "update-ref", "refs/remotes/origin/done", self.base)
        stale = finding(self.scan())
        self.assertFalse(stale["action"])
        if os.name == "posix":
            self.assertEqual(stale["status"], "unknown")
        else:
            self.assertIn(stale["status"], ("keep", "unknown"))
        self.prs = [dict(self.pull(), number=i + 1) for i in range(100)]
        self.extra["pulls", 2] = None
        self.assertTrue(any(r.get("incomplete") for r in self.scan()))

    def test_held_branch_still_explains_counts_and_raw_live_identity(self):
        self.github()
        self.branches[1]["protected"] = True
        held = finding(self.scan())
        self.assertEqual((held["status"], held["ahead"], held["behind"]), ("keep", 0, 1))
        self.branches[1]["protected"] = False
        row = finding(self.scan())
        git(self.repo, "remote", "set-url", "origin", "git@github.com:org/project.git")
        with self.assertRaises(ValueError):
            queue_git.apply(row, self.profile)

    def test_unavailable_owner_or_unregistered_git_pointer_never_proves_completion(self):
        linked = self.checkout()
        with patch.object(run_archive, "idle", return_value=True):
            approved = finding(self.scan(), kind="worktree")
            if os.name != "posix":
                self.assertFalse(approved["action"])
                with self.assertRaises(ValueError):
                    queue_core._owner(approved)
                return
            queue_core._write(
                self.queue / "completed.json", {str(linked): {"evidence": queue_core._owner(approved)}}
            )
            self.assertTrue(finding(self.scan(), kind="worktree")["action"])
            (linked / ".git").write_text("gitdir: /nonexistent/unregistered\n")
            self.assertFalse(finding(self.scan(), kind="worktree")["action"])

    @unittest.skipUnless(os.name == "posix", "Git mutation requires verified POSIX ownership")
    def test_remote_only_missing_object_is_fetched_only_by_authorized_removal(self):
        self.github()
        git(self.root, "clone", "--bare", "-q", str(self.repo), str(self.bare))
        git(self.repo, "update-ref", "-d", "refs/heads/done")
        tree = git(self.bare, "rev-parse", "main^{tree}")
        git(self.bare, "config", "user.name", "Fixture")
        git(self.bare, "config", "user.email", "test@example.org")
        remote = git(self.bare, "commit-tree", tree, "-p", self.tip, "-m", "other commit")
        git(self.bare, "update-ref", "refs/heads/done", remote)
        self.branches[1] = branch("done", remote)
        self.prs = [self.pull(tip=remote)]
        self.extra[f"compare/{self.base}...{remote}", 1] = {
            "status": "diverged",
            "ahead_by": 1,
            "behind_by": 1,
            "base_commit": {"sha": self.base},
        }
        row = finding(self.scan(), kind="remote-branch")
        self.assertEqual(row["action"], "remove-remote")
        self.assertEqual(git(self.repo, "rev-parse", "--disambiguate=" + remote), "")
        result = queue_git.apply(row, self.profile)
        self.assertEqual(git(self.repo, "rev-parse", result["rescue"]), remote)
        self.assertNotIn("refs/heads/done", git(self.bare, "show-ref"))

    def test_private_ruleset_plan_denial_preserves_inventory_without_authorizing_actions(self):
        self.github()
        self.branches.append(branch("remote-topic", self.tip))
        self.prs = [self.pull()]
        denial = b'{"message":"Upgrade to GitHub Pro or make this repository public to enable this feature."}'
        self.extra["rulesets", 1] = subprocess.CompletedProcess([], 1, denial, b"gh: Upgrade (HTTP 403)")
        rows = self.scan()
        self.assertFalse(any(r["action"] or r.get("incomplete") for r in rows))
        local = finding(rows)
        self.assertIn("policy", local["reason"])
        self.assertEqual(local["pulls"][0]["number"], 5)
        remote = finding(rows, "remote-topic", "remote-branch")
        self.assertEqual(remote["status"], "unknown")
        self.assertIn("Contained", remote["history"])
        self.extra["rulesets", 1] = subprocess.CompletedProcess([], 1, denial, b"gh: denied (HTTP 500)")
        self.assertTrue(any(r.get("incomplete") for r in self.scan()))

    def test_live_upstream_matching_cached_ref_is_eligible(self):
        self.github()
        git(self.repo, "config", "branch.done.remote", "origin")
        git(self.repo, "config", "branch.done.merge", "refs/heads/done")
        git(self.repo, "update-ref", "refs/remotes/origin/done", self.tip)
        self.prs = [self.pull()]
        row = finding(self.scan())
        self.assertEqual(row["action"], "remove-local" if os.name == "posix" else "")
        self.assertIn("PR merged", row["history"])

    def test_replaced_rescue_commit_cannot_allow_deletion(self):
        row = finding(self.scan())
        write = queue_core._write

        def change_rescue_after_check(path, data):
            write(path, data)
            if path.name.startswith("branch-"):
                ref = git(self.repo, "for-each-ref", "--format=%(refname)", "refs/agent-cleanup/rescue")
                git(self.repo, "update-ref", ref, self.base)

        with (
            patch.object(queue_core, "_write", side_effect=change_rescue_after_check),
            self.assertRaises(ValueError),
        ):
            queue_git.apply(row, self.profile)
        self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)

    def test_hidden_local_dependency_and_ref_case_collisions(self):
        self.github()
        git(self.repo, "branch", "consumer")
        git(self.repo, "config", "branch.consumer.remote", ".")
        git(self.repo, "config", "branch.consumer.merge", "refs/heads/done")
        self.assertFalse(finding(self.scan())["action"])
        self.branches.append(branch("DONE", self.tip))
        self.assertFalse(finding(self.scan(), "DONE", "remote-branch")["action"])

    def test_fork_checks_upstream_open_heads_across_authorized_repositories(self):
        self.github()
        parent = {"id": 9, "full_name": "parent/project"}
        self.info.update(fork=True, parent=parent, source=parent)
        self.assertFalse(finding(self.scan())["action"])
        self.profile["github_repositories"].append("parent/project")
        pr = self.pull(state="open", merged=False)
        pr["base"]["repo"] = parent
        source = queue_git.queue_github._get

        def api(project, path=""):
            if project == "parent/project":
                if not path:
                    return dict(self.info, **parent, fork=False)
                if path.startswith("/pulls"):
                    return [pr]
            return source("org/project", path)

        with patch.object(queue_git.queue_github, "_get", side_effect=api):
            rows = self.scan()
        local = finding(rows)
        self.assertFalse(local["action"])
        self.assertIn("parent/project/pull/5", local["pulls"][0]["url"])
        self.assertFalse(any(r.get("incomplete") for r in rows))

    def test_held_remote_history_uses_live_compare_and_explains_failure(self):
        self.github()
        self.profile.update(repositories=[], roots=[])
        self.branches[1]["protected"] = True
        row = finding(self.scan(), kind="remote-branch")
        self.assertIn("unavailable", row.get("history", "").lower())
        self.extra[f"compare/{self.base}...{self.tip}", 1] = {
            "status": "behind",
            "ahead_by": 0,
            "behind_by": 1,
            "base_commit": {"sha": self.base},
        }
        row = finding(self.scan(), kind="remote-branch")
        self.assertFalse(row["action"])
        self.assertEqual((row["ahead"], row["behind"]), (0, 1))

    def test_late_transport_change_blocks_remote_after_last_api_call(self):
        self.github()
        git(self.root, "clone", "--bare", "-q", str(self.repo), str(self.bare))
        row = finding(self.scan(), kind="remote-branch")
        source = queue_git.queue_github._pulls

        def change_on_rescan(project):
            result = source(project)
            if list(self.queue.glob("branch-*.json")):
                git(self.repo, "config", "credential.helper", "!exit 1")
            return result

        with (
            patch.object(queue_git.queue_github, "_pulls", side_effect=change_on_rescan),
            self.assertRaises(ValueError),
        ):
            queue_git.apply(row, self.profile)
        self.assertEqual(git(self.bare, "rev-parse", "done"), self.tip)

    @unittest.skipUnless(os.name == "posix", "Git mutation requires verified POSIX ownership")
    def test_restore_rechecks_counterpart_target_and_policy(self):
        self.github()
        queue_git.apply(finding(self.scan()), self.profile)
        restore = finding(self.scan(), kind="restore-local")
        self.branches[1]["protected"] = True
        self.assertFalse(any(r["action"] == "restore-local" for r in self.scan()))
        self.branches[1]["protected"] = False
        self.branches[1] = branch("done", self.base)
        with self.assertRaises(ValueError):
            queue_git.apply(restore, self.profile)
        self.branches[1] = branch("done", self.tip)
        self.branches[0] = branch("main", self.tip, True)
        with self.assertRaises(ValueError):
            queue_git.apply(restore, self.profile)
        self.branches[0] = branch("main", self.base, True)
        self.commit()
        with self.assertRaises(ValueError):
            queue_git.apply(restore, self.profile)
        self.assertNotIn("refs/heads/done", git(self.repo, "show-ref"))

    @unittest.skipUnless(os.name == "posix", "Branch restoration requires POSIX ownership")
    def test_restore_rechecks_git_directory_owner(self):
        queue_git.apply(finding(self.scan()), self.profile)
        restore = finding(self.scan(), kind="restore-local")
        original_stat = Path.stat

        def other_owner(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)
            if path != self.repo / ".git":
                return info
            fields = list(info)
            fields[stat.ST_UID] += 1
            return os.stat_result(fields)

        # Keep the caller and the private rescue receipt owner unchanged.
        with patch.object(Path, "stat", other_owner):
            self.assertFalse(any(r["action"] == "restore-local" for r in self.scan()))
            with self.assertRaises(ValueError):
                queue_git.apply(restore, self.profile)
        self.assertNotIn("refs/heads/done", git(self.repo, "show-ref"))
        queue_git.apply(restore, self.profile)
        self.assertEqual(git(self.repo, "rev-parse", "done"), self.tip)

    @unittest.skipUnless(os.name == "posix", "Branch removal preview requires POSIX ownership")
    def test_installed_queue_matches_source_scan_and_preview_without_changing_repo(self):
        project = Path(__file__).resolve().parents[1]
        env = dict(
            HOME=str(self.root), USERPROFILE=str(self.root), PATH=os.environ["PATH"], GIT_CONFIG_NOSYSTEM="1"
        )
        profile = self.root / "profile.json"
        repo = str(self.repo)
        profile.write_text(json.dumps({"version": 1, "repositories": [repo], "bases": {repo: "main"}}))
        profile.chmod(0o600)

        def run(script, *args):
            return subprocess.check_output(
                [sys.executable, "-s", "-B", script, *args], env=env, cwd=self.root, text=True
            )

        run(project / "scripts/install_shared.py", "--agent", "agents")
        cli = Path("skills/cleanup/scripts/agent_cleanup.py")
        refs = git(self.repo, "show-ref")

        def review(script, name):
            env["XDG_STATE_HOME"] = str(self.root / name)
            args = ["--profile", profile, "--json"]
            scan = json.loads(run(script, "queue", "scan", *args))
            self.assertFalse(scan["partial"])
            row = finding(scan["items"])
            self.assertEqual((row["action"], row["tip"]), ("remove-local", self.tip))
            preview = json.loads(
                run(script, "queue", "preview", *args, "--action", "remove-local", "--id", row["id"])
            )
            self.assertRegex(preview["digest"], r"^[a-f0-9]{64}$")
            self.assertEqual([item["fingerprint"] for item in preview["items"]], [row["fingerprint"]])
            self.assertEqual(git(self.repo, "show-ref"), refs)
            self.assertEqual(git(self.repo, "status", "--porcelain"), "")
            return scan["items"], scan["totals"], preview["items"]

        self.assertEqual(review(project / cli, "source"), review(self.root / ".agents" / cli, "installed"))
